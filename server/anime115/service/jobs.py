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

TERMINAL = {"done", "failed", "canceled", "rename_failed"}
ACTIVE = {"queued", "submitting", "submitted", "running", "organizing", "paused", "retry_wait"}


def _idem(series: str, season: Any, key: str) -> str:
    return f"transfer:{series}|{int(season or 1)}|{key}"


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

    def recover_interrupted(self) -> int:
        """启动时把超过租约仍停在 submitting 的任务转入失败队列，避免重复提交。"""
        now = time.time()
        with self._lock:
            cur = self._conn.execute(
                "UPDATE jobs SET state='failed', error='服务重启时提交未确认，已转入失败队列', "
                "updated_at=?, finished_at=? WHERE state='submitting' AND lease_until < ?",
                (now, now, now),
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
                    idem = _idem(entry.get("series") or "", entry.get("season"), key)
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

    def claim_transfer(self, *, series: str, season: Any, key: str, entry: dict[str, Any],
                       allow_retry: bool = False, priority: int = 10) -> tuple[str | None, dict[str, Any] | None]:
        """原子占用幂等键；重复/已完成返回 (None, existing)。"""
        idem = _idem(series, season, key)
        now = time.time()
        with self._lock:
            existing = self._row(
                self._conn.execute("SELECT * FROM jobs WHERE idem_key=?", (idem,)).fetchone()
            )
            if existing is not None:
                retryable = allow_retry and existing["state"] in ("failed", "canceled", "rename_failed")
                if not retryable:
                    return None, existing
                self._conn.execute(
                    "UPDATE jobs SET state='submitting', payload=?, attempts=attempts+1, next_run_at=0, "
                    "lease_until=?, error='', updated_at=?, finished_at=0 WHERE id=?",
                    (json.dumps(entry, ensure_ascii=False), now + 300, now, existing["id"]),
                )
                self._conn.commit()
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
            self._conn.commit()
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
            entry.setdefault("tid", item.get("tid") or item.get("id"))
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