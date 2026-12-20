"""持久化转存任务队列（SQLite WAL）：幂等键、失败队列、重启恢复和旧 KV 迁移。

旧版把 pending/history 放在 kv.json。本模块以 SQLite 为持久化账本，同时不改动
KV 中原有 pending/history（继续作为前端与回滚旧版本的兼容镜像）。
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
import threading
import time
import uuid
from pathlib import Path
from typing import Any

from .episodes import ep_spans

TERMINAL = {"done", "failed", "canceled", "rename_failed"}
ACTIVE = {"queued", "submitting", "submitted", "running", "organizing", "paused", "retry_wait",
          "pending", "downloading", "unknown", "uncertain"}
UNCERTAIN = "提交结果待核对，网盘可能已受理。请先检查网盘和离线任务，系统不会自动重发。"


def _idem(series: str, season: Any, key: str) -> str:
    return f"transfer:{series}|{int(season or 1)}|{key}"


def _json_obj(text: Any) -> Any:
    if not text:
        return None
    try:
        return json.loads(text)
    except (TypeError, ValueError):
        return None


class JobStore:
    def __init__(self, path: Path, *, max_attempts: int = 3) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.max_attempts = max(1, max_attempts)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(str(self.path), timeout=15, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA synchronous=NORMAL")
        self._conn.execute("PRAGMA busy_timeout=15000")
        self._conn.execute(
            """
            CREATE TABLE IF NOT EXISTS jobs (
              id TEXT PRIMARY KEY,
              idem_key TEXT NOT NULL UNIQUE,
              tid TEXT DEFAULT '',
              kind TEXT NOT NULL DEFAULT 'transfer',
              state TEXT NOT NULL DEFAULT 'queued',
              priority INTEGER NOT NULL DEFAULT 0,
              payload TEXT NOT NULL DEFAULT '{}',
              attempts INTEGER NOT NULL DEFAULT 0,
              max_attempts INTEGER NOT NULL DEFAULT 3,
              next_run_at REAL NOT NULL DEFAULT 0,
              lease_until REAL NOT NULL DEFAULT 0,
              error TEXT NOT NULL DEFAULT '',
              created_at REAL NOT NULL,
              updated_at REAL NOT NULL,
              finished_at REAL NOT NULL DEFAULT 0
            )
            """
        )
        self._conn.execute("CREATE INDEX IF NOT EXISTS idx_jobs_state ON jobs(state)")
        self._conn.execute("CREATE INDEX IF NOT EXISTS idx_jobs_tid ON jobs(tid)")
        self._conn.execute(
            """
            CREATE TABLE IF NOT EXISTS bg_jobs (
              id TEXT PRIMARY KEY,
              kind TEXT NOT NULL,
              state TEXT NOT NULL DEFAULT 'queued',
              payload TEXT NOT NULL DEFAULT '{}',
              result TEXT NOT NULL DEFAULT '',
              error TEXT NOT NULL DEFAULT '',
              error_kind TEXT NOT NULL DEFAULT '',
              created_at REAL NOT NULL,
              updated_at REAL NOT NULL,
              finished_at REAL NOT NULL DEFAULT 0
            )
            """
        )
        self._conn.execute("CREATE INDEX IF NOT EXISTS idx_bg_jobs_state ON bg_jobs(state, created_at)")
        self._conn.commit()
        self.recover_interrupted()

    @staticmethod
    def _row(row: sqlite3.Row | None) -> dict[str, Any] | None:
        if row is None:
            return None
        out = dict(row)
        try:
            out["entry"] = json.loads(out.get("payload") or "{}")
        except ValueError:
            out["entry"] = {}
        return out

    def recover_interrupted(self, *, startup: bool = False) -> int:
        """独占队列的 Web 实例启动时，旧进程所有未确认的请求都不可直接重发。"""
        now = time.time()
        with self._lock:
            cur = self._conn.execute(
                "UPDATE jobs SET state='uncertain', error=?, updated_at=?, finished_at=0 "
                "WHERE (state='submitting' AND (? OR lease_until < ?)) OR "
                "(state='failed' AND tid='' AND (error LIKE '%提交未确认%' OR error LIKE '%timeout%' "
                "OR error LIKE '%超时%' OR error LIKE '%没有返回任务 ID%'))",
                (UNCERTAIN, now, int(startup), now),
            )
            self._conn.commit()
            return int(cur.rowcount or 0)

    def migrate_entries(self, pending: list[dict[str, Any]], history: list[dict[str, Any]]) -> int:
        """把旧 kv.json 里的 pending/history 幂等导入 SQLite；已有记录不覆盖。"""
        now = time.time()
        added = 0
        with self._lock:
            for bucket, rows in (("pending", pending), ("history", history)):
                for entry in rows:
                    if not isinstance(entry, dict) or not entry.get("title"):
                        continue
                    tid = str(entry.get("tid") or "")
                    key = str(entry.get("key") or self._entry_key(entry))
                    idem = _idem(entry.get("series") or "", entry.get("season"), entry.get("restore_key") or key)
                    exists = self._conn.execute(
                        "SELECT 1 FROM jobs WHERE idem_key=? OR (tid<>'' AND tid=?)", (idem, tid)
                    ).fetchone()
                    if exists:
                        continue
                    state = str(entry.get("state") or ("submitted" if bucket == "pending" else "done"))
                    if state not in ACTIVE and state not in TERMINAL:
                        state = "submitted" if bucket == "pending" else "done"
                    self._conn.execute(
                        "INSERT INTO jobs(id,idem_key,tid,kind,state,priority,payload,attempts,max_attempts,"
                        "created_at,updated_at,finished_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                        (uuid.uuid4().hex, idem, tid, "transfer", state, 0,
                         json.dumps(entry, ensure_ascii=False), 1, self.max_attempts, now, now,
                         now if state in TERMINAL else 0),
                    )
                    added += 1
            self._conn.commit()
        return added

    @staticmethod
    def _entry_key(entry: dict[str, Any]) -> str:
        raw = f"{entry.get('title') or ''}|{entry.get('season') or 1}"
        return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:16]

    @classmethod
    def _as_entry(cls, row: sqlite3.Row) -> dict[str, Any]:
        job = cls._row(row)
        entry = dict(job["entry"])
        entry.update(state=job["state"], job_id=job["id"], tid=job["tid"] or job["id"],
                     attempts=job["attempts"], updated_at=job["updated_at"])
        if job["error"]:
            entry["message"] = job["error"]
        return entry

    def list_active_entries(self) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM jobs WHERE state NOT IN ('done','failed','canceled','rename_failed')"
            ).fetchall()
            return [self._as_entry(r) for r in rows]

    def done_entries(self, series: str, season: int) -> list[dict[str, Any]]:
        # 整理失败也已经下载。按索引前缀取该季的历史，包含超过 KV 保留上限的任务。
        prefix = _idem(series, season, "")
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM jobs WHERE idem_key>=? AND idem_key<? AND state IN ('done','rename_failed') "
                "ORDER BY updated_at DESC", (prefix, prefix[:-1] + "}"),
            ).fetchall()
            return [self._as_entry(r) for r in rows]

    @staticmethod
    def _overlap(entry: dict[str, Any], prior: dict[str, Any]) -> bool:
        # 显式多版本订阅：不同版本允许并行/各自转存；同版本的防重复仍由幂等键负责。
        if entry.get("version_key") and prior.get("version_key") and entry["version_key"] != prior["version_key"]:
            return False
        if entry.get("key") and entry["key"] == prior.get("key"):
            return True
        if entry.get("torrent") and entry["torrent"] in (prior.get("torrent"), prior.get("url")):
            return True
        def spans(e):
            return e.get("refill_episodes") or ep_spans(e.get("title") or "", e.get("season"))[1]
        return bool(set(spans(entry)).intersection(spans(prior)))

    def claim_transfer(self, *, series: str, season: Any, key: str, entry: dict[str, Any],
                       allow_retry: bool = False, priority: int = 10) -> tuple[str | None, dict[str, Any] | None]:
        """原子占用幂等键；重复/已完成返回 (None, existing)。"""
        idem = _idem(series, season, key)
        now = time.time()
        # SELECT + INSERT/UPDATE 必须是同一写事务，Python 锁无法覆盖两个连接。
        with self._lock, self._conn:
            self._conn.execute("BEGIN IMMEDIATE")
            existing = self._row(
                self._conn.execute("SELECT * FROM jobs WHERE idem_key=?", (idem,)).fetchone()
            )
            if existing is not None:
                retryable = allow_retry and existing["state"] in ("failed", "canceled")
                if not retryable:
                    return None, existing
            prefix = _idem(series, season, "")
            for row in self._conn.execute(
                "SELECT * FROM jobs WHERE idem_key>=? AND idem_key<? AND state NOT IN ('failed','canceled')",
                (prefix, prefix[:-1] + "}"),
            ):
                # 不同清晰度等历史版本沿用旧键规则，仅活动任务按集号互斥。
                terminal = row["state"] in TERMINAL
                if terminal and entry.get("refill"):
                    continue
                prior = self._row(row)
                other = prior["entry"]
                if (terminal and other.get("refill") and other.get("key") == entry.get("key")) or (
                    not terminal and self._overlap(entry, other)
                ):
                    return None, prior
            if existing is not None:
                self._conn.execute(
                    "UPDATE jobs SET state='submitting', tid='', payload=?, attempts=attempts+1, next_run_at=0, "
                    "lease_until=?, error='', updated_at=?, finished_at=0 WHERE id=?",
                    (json.dumps(entry, ensure_ascii=False), now + 300, now, existing["id"]),
                )
                return existing["id"], self._row(
                    self._conn.execute("SELECT * FROM jobs WHERE id=?", (existing["id"],)).fetchone()
                )
            job_id = uuid.uuid4().hex
            self._conn.execute(
                "INSERT INTO jobs(id,idem_key,tid,kind,state,priority,payload,attempts,max_attempts,"
                "lease_until,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                (job_id, idem, str(entry.get("tid") or ""), "transfer", "submitting", priority,
                 json.dumps(entry, ensure_ascii=False), 1, self.max_attempts, now + 300, now, now),
            )
            return job_id, self._row(
                self._conn.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
            )

    def mark_submitted(self, job_id: str, *, tid: str, entry: dict[str, Any]) -> None:
        now = time.time()
        with self._lock:
            self._conn.execute(
                "UPDATE jobs SET tid=?, state='submitted', payload=?, lease_until=?, error='', updated_at=? "
                "WHERE id=?",
                (tid, json.dumps(entry, ensure_ascii=False), now + 300, now, job_id),
            )
            self._conn.commit()

    def mark_uncertain(self, job_id: str, entry: dict[str, Any]) -> None:
        with self._lock, self._conn:
            self._conn.execute(
                "UPDATE jobs SET state='uncertain', error=?, payload=?, updated_at=? "
                "WHERE id=? AND state='submitting'",
                (UNCERTAIN, json.dumps(entry, ensure_ascii=False), time.time(), job_id),
            )

    def confirm_file(self, job_id: str, entry: dict[str, Any]) -> bool:
        """仅将仍待核对的记录标为完成，不伪造面板任务号。"""
        now = time.time()
        with self._lock, self._conn:
            cur = self._conn.execute(
                "UPDATE jobs SET state='done', error='', payload=?, updated_at=?, finished_at=? "
                "WHERE id=? AND state='uncertain'",
                (json.dumps(entry, ensure_ascii=False), now, now, job_id),
            )
            return cur.rowcount == 1

    def mark_failed(self, job_id: str, *, error: str, entry: dict[str, Any] | None = None) -> None:
        now = time.time()
        with self._lock:
            if entry is None:
                self._conn.execute(
                    "UPDATE jobs SET state='failed', error=?, updated_at=?, finished_at=? WHERE id=?",
                    ((error or "")[:400], now, now, job_id),
                )
            else:
                self._conn.execute(
                    "UPDATE jobs SET state='failed', error=?, payload=?, updated_at=?, finished_at=? WHERE id=?",
                    ((error or "")[:400], json.dumps(entry, ensure_ascii=False), now, now, job_id),
                )
            self._conn.commit()

    def update_by_tid(self, tid: str, state: str, *, entry: dict[str, Any] | None = None,
                      error: str = "") -> None:
        if not tid:
            return
        now = time.time()
        with self._lock:
            row = self._conn.execute("SELECT id FROM jobs WHERE tid=?", (tid,)).fetchone()
            if row is None:
                return
            if entry is not None:
                self._conn.execute(
                    "UPDATE jobs SET state=?, error=?, payload=?, lease_until=?, updated_at=?, "
                    "finished_at=CASE WHEN ? THEN ? ELSE finished_at END WHERE tid=?",
                    (state, (error or "")[:400], json.dumps(entry, ensure_ascii=False), now + 300, now,
                     int(state in TERMINAL), now, tid),
                )
            else:
                self._conn.execute(
                    "UPDATE jobs SET state=?, error=?, updated_at=?, "
                    "finished_at=CASE WHEN ? THEN ? ELSE finished_at END WHERE tid=?",
                    (state, (error or "")[:400], now, int(state in TERMINAL), now, tid),
                )
            self._conn.commit()

    def update_many(self, updates: list[tuple[str, str, dict[str, Any] | None, str]]) -> None:
        """Apply a poll round's job state updates in one SQLite transaction."""
        if not updates:
            return
        now = time.time()
        with self._lock, self._conn:
            for tid, state, entry, error in updates:
                if not tid:
                    continue
                if entry is not None:
                    self._conn.execute(
                        "UPDATE jobs SET state=?, error=?, payload=?, lease_until=?, updated_at=?, "
                        "finished_at=CASE WHEN ? THEN ? ELSE finished_at END WHERE tid=?",
                        (state, (error or "")[:400], json.dumps(entry, ensure_ascii=False), now + 300, now,
                         int(state in TERMINAL), now, tid),
                    )
                else:
                    self._conn.execute(
                        "UPDATE jobs SET state=?, error=?, updated_at=?, "
                        "finished_at=CASE WHEN ? THEN ? ELSE finished_at END WHERE tid=?",
                        (state, (error or "")[:400], now, int(state in TERMINAL), now, tid),
                    )

    # ------------------------------------------------------------ 后台异步任务（补齐预览/提交）
    def create_bg(self, kind: str, payload: dict[str, Any]) -> str:
        job_id = uuid.uuid4().hex
        now = time.time()
        with self._lock:
            self._conn.execute(
                "INSERT INTO bg_jobs(id,kind,state,payload,created_at,updated_at) VALUES(?,?,?,?,?,?)",
                (job_id, kind, "queued", json.dumps(payload, ensure_ascii=False), now, now),
            )
            self._conn.commit()
        return job_id

    def active_bg_count(self) -> int:
        with self._lock:
            row = self._conn.execute(
                "SELECT COUNT(*) AS n FROM bg_jobs WHERE state IN ('queued','running')"
            ).fetchone()
            return int(row["n"] or 0) if row else 0

    def recover_bg(self) -> None:
        """A running background check is safe to rerun from queued state after restart."""
        with self._lock:
            self._conn.execute("UPDATE bg_jobs SET state='queued', updated_at=? WHERE state='running'", (time.time(),))
            self._conn.commit()

    def claim_next_bg(self) -> dict[str, Any] | None:
        with self._lock, self._conn:
            self._conn.execute("BEGIN IMMEDIATE")
            row = self._conn.execute(
                "SELECT * FROM bg_jobs WHERE state='queued' ORDER BY created_at LIMIT 1"
            ).fetchone()
            if row is None:
                return None
            now = time.time()
            self._conn.execute(
                "UPDATE bg_jobs SET state='running', updated_at=? WHERE id=?", (now, row["id"])
            )
            out = dict(row)
            out["state"] = "running"
            out["updated_at"] = now
            try:
                out["payload"] = json.loads(out.get("payload") or "{}")
            except ValueError:
                out["payload"] = {}
            return out

    def has_queued_bg(self) -> bool:
        with self._lock:
            row = self._conn.execute("SELECT 1 FROM bg_jobs WHERE state='queued' LIMIT 1").fetchone()
            return row is not None

    def finish_bg(self, job_id: str, *, state: str, result: Any = None,
                  error: str = "", error_kind: str = "") -> None:
        now = time.time()
        result_text = json.dumps(result, ensure_ascii=False) if result is not None else ""
        with self._lock:
            self._conn.execute(
                "UPDATE bg_jobs SET state=?, result=?, error=?, error_kind=?, updated_at=?, finished_at=? WHERE id=?",
                (state, result_text, (error or "")[:600], error_kind[:40], now, now, job_id),
            )
            self._conn.commit()

    def get_bg(self, job_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM bg_jobs WHERE id=?", (job_id,)).fetchone()
        if row is None:
            return None
        out = dict(row)
        try:
            out["payload"] = json.loads(out.get("payload") or "{}")
        except ValueError:
            out["payload"] = {}
        raw_result = out.get("result")
        out["result"] = None
        if raw_result:
            try:
                out["result"] = json.loads(raw_result)
            except ValueError:
                out["result"] = None
        return out

    def cleanup_bg(self, older_than: float = 3600) -> int:
        cutoff = time.time() - older_than
        with self._lock:
            cur = self._conn.execute(
                "DELETE FROM bg_jobs WHERE state IN ('done','failed','canceled') AND finished_at > 0 AND finished_at < ?",
                (cutoff,),
            )
            self._conn.commit()
            return int(cur.rowcount or 0)

    def list_bg(self, *, state: str = "", kind: str = "", limit: int = 20, offset: int = 0) -> dict[str, Any]:
        clauses, args = [], []
        if state:
            clauses.append("state=?")
            args.append(state)
        if kind:
            clauses.append("kind=?")
            args.append(kind)
        where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
        limit = max(1, min(int(limit or 20), 100))
        offset = max(0, int(offset or 0))
        with self._lock:
            total = int(self._conn.execute(
                "SELECT COUNT(*) AS n FROM bg_jobs" + where, args
            ).fetchone()["n"] or 0)
            rows = self._conn.execute(
                "SELECT id,kind,state,payload,result,error,error_kind,created_at,updated_at,finished_at "
                "FROM bg_jobs" + where + " ORDER BY created_at DESC LIMIT ? OFFSET ?",
                (*args, limit, offset),
            ).fetchall()
        items = []
        for row in rows:
            item = dict(row)
            payload = _json_obj(item.pop("payload", ""))
            result = _json_obj(item.pop("result", ""))
            # 列表只返回结果摘要，完整结果通过单任务接口在需要时获取。
            item["payload_brief"] = {
                k: payload.get(k) for k in ("bgm", "season", "id", "title", "rss_url")
                if k in payload and k != "rss_url"
            }
            if isinstance(result, dict):
                item["result_brief"] = {
                    k: result.get(k) for k in ("ok", "submitted", "failed", "uncertain",
                                               "code", "saved", "checked", "count", "total")
                    if k in result
                }
            else:
                item["result_brief"] = None
            items.append(item)
        return {"items": items, "total": total, "limit": limit, "offset": offset}

    def cancel_bg(self, job_id: str) -> bool:
        """仅取消尚未被 worker 领取的 queued 任务；运行中的任务不允许假装取消。"""
        now = time.time()
        with self._lock:
            cur = self._conn.execute(
                "UPDATE bg_jobs SET state='canceled', error='已取消', error_kind='canceled', "
                "updated_at=?, finished_at=? WHERE id=? AND state='queued'",
                (now, now, job_id),
            )
            self._conn.commit()
            return cur.rowcount > 0

    def reset_bg(self, job_id: str, kinds: tuple[str, ...]) -> bool:
        """只把可安全重放的失败任务重新排队，提交类任务禁止盲目重试。"""
        if not kinds:
            return False
        marks = ",".join("?" for _ in kinds)
        with self._lock:
            cur = self._conn.execute(
                f"UPDATE bg_jobs SET state='queued', error='', error_kind='', result='', "
                f"updated_at=?, finished_at=0 WHERE id=? AND state='failed' AND kind IN ({marks})",
                (time.time(), job_id, *kinds),
            )
            self._conn.commit()
            return cur.rowcount > 0

    def find_active_bg(self, kind: str, payload: dict[str, Any]) -> dict[str, Any] | None:
        key = json.dumps(payload, sort_keys=True, ensure_ascii=False)
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM bg_jobs WHERE kind=? AND state IN ('queued','running') "
                "ORDER BY created_at LIMIT 20", (kind,),
            ).fetchall()
        for row in rows:
            try:
                if json.dumps(json.loads(row["payload"] or "{}"), sort_keys=True, ensure_ascii=False) == key:
                    return self.get_bg(row["id"])
            except ValueError:
                continue
        return None

    def delete_by_tid(self, tid: str) -> None:
        if not tid:
            return
        with self._lock:
            self._conn.execute("DELETE FROM jobs WHERE tid=? OR id=?", (tid, tid))
            self._conn.commit()

    def failed(self, limit: int = 100) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM jobs WHERE state IN ('failed','rename_failed','canceled') "
                "ORDER BY updated_at DESC LIMIT ?", (max(1, min(int(limit or 100), 500)),),
            ).fetchall()
        out: list[dict[str, Any]] = []
        for row in rows:
            item = self._row(row)
            if not item:
                continue
            entry = dict(item.get("entry") or {})
            entry["tid"] = item.get("tid") or item.get("id")
            entry["state"] = item["state"]
            entry["job_id"] = item["id"]
            entry["attempts"] = item.get("attempts", 0)
            entry["error"] = item.get("error") or entry.get("message") or ""
            entry["updated_at"] = item.get("updated_at")
            out.append(entry)
        return out

    def get_by_tid(self, tid: str) -> dict[str, Any] | None:
        with self._lock:
            return self._row(
                self._conn.execute("SELECT * FROM jobs WHERE tid=? OR id=?", (tid, tid)).fetchone()
            )

    def counts(self) -> dict[str, int]:
        with self._lock:
            rows = self._conn.execute("SELECT state, COUNT(*) AS n FROM jobs GROUP BY state").fetchall()
        out = {str(r["state"]): int(r["n"]) for r in rows}
        out["failed_queue"] = sum(out.get(s, 0) for s in ("failed", "rename_failed"))
        out["pending_queue"] = sum(out.get(s, 0) for s in ACTIVE if s not in ("paused",))
        return out

    def stats(self) -> dict[str, Any]:
        with self._lock:
            row = self._conn.execute(
                "SELECT COUNT(*) AS total, "
                "SUM(CASE WHEN state='done' THEN 1 ELSE 0 END) AS done, "
                "SUM(CASE WHEN state IN ('failed','rename_failed','canceled') THEN 1 ELSE 0 END) AS failed, "
                "MAX(CASE WHEN state='done' THEN finished_at ELSE 0 END) AS last_done "
                "FROM jobs"
            ).fetchone()
        total = int(row["total"] or 0) if row else 0
        done = int(row["done"] or 0) if row else 0
        failed = int(row["failed"] or 0) if row else 0
        return {
            "total": total, "done": done, "failed": failed,
            "success_rate": round(done / total, 4) if total else 0.0,
            "last_done_at": float(row["last_done"] or 0) if row else 0.0,
            "counts": self.counts(),
        }

    def close(self) -> None:
        with self._lock:
            try:
                self._conn.close()
            except Exception:  # noqa: BLE001
                pass
