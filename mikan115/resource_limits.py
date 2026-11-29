"""Local VPS resource limits and traffic accounting.

The limits only govern work written to the local VPS.  Cloud transfer jobs
never call this module.  Configuration is kept in the existing settings table
and the usage/gate records are durable so a restart cannot lose a pause.
"""
from __future__ import annotations

import datetime as _dt
import contextlib
import json
import re
import shutil
import time
from pathlib import Path
try:
    from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
except ImportError:  # pragma: no cover - Python 3.8 fallback
    ZoneInfo = None
    ZoneInfoNotFoundError = KeyError


DEFAULTS = {
    "enabled": True,
    "monthly_limit_bytes": 0,
    "reset_day": 1,
    "reset_minute": 0,
    "timezone": "UTC",
    "disk_floor_bytes": 0,
    "bandwidth_limit_bps": 0,
    "max_concurrency": 1,
    "window_start": 0,
    "window_end": 0,
    "window_days": [],
    "ffprobe_enabled": False,
}
_INT_FIELDS = {
    "monthly_limit_bytes": (0, 1 << 50),
    "reset_day": (1, 28),
    "reset_minute": (0, 1439),
    "disk_floor_bytes": (0, 1 << 50),
    "bandwidth_limit_bps": (0, 1 << 40),
    "max_concurrency": (1, 8),
    "window_start": (0, 1439),
    "window_end": (0, 1439),
}
_KINDS = {"vps_download", "strm_proxy"}


class ResourceLimits:
    """Persisted policy, gate state and separate VPS/STRM byte counters."""

    def __init__(self, store):
        self.store = store
        with store.transaction() as db:
            db.executescript(
                """
                CREATE TABLE IF NOT EXISTS resource_gate (
                    id INTEGER PRIMARY KEY CHECK(id=1), paused INTEGER NOT NULL DEFAULT 0,
                    reason TEXT NOT NULL DEFAULT '', updated_at REAL NOT NULL DEFAULT 0
                );
                CREATE TABLE IF NOT EXISTS traffic_usage (
                    period TEXT NOT NULL, kind TEXT NOT NULL, bytes INTEGER NOT NULL DEFAULT 0,
                    updated_at REAL NOT NULL, PRIMARY KEY(period, kind)
                );
                CREATE TABLE IF NOT EXISTS traffic_reservations (
                    task_id TEXT PRIMARY KEY, period TEXT NOT NULL, bytes INTEGER NOT NULL DEFAULT 0,
                    updated_at REAL NOT NULL
                );
                """
            )
            db.execute("INSERT OR IGNORE INTO resource_gate(id) VALUES(1)")
        if not store.setting("resource_limits"):
            store.set_setting("resource_limits", json.dumps(DEFAULTS, separators=(",", ":")))

    @staticmethod
    def _timezone(value):
        """Resolve an IANA zone or a fixed UTC offset without network access."""
        if not isinstance(value, str) or not value or len(value) > 64:
            raise ValueError("timezone")
        if value == "UTC":
            return _dt.timezone.utc
        match = re.fullmatch(r"UTC([+-])(\d{2}):(\d{2})", value)
        if match:
            hours, minutes = int(match[2]), int(match[3])
            if hours > 14 or minutes > 59 or (hours == 14 and minutes != 0):
                raise ValueError("timezone")
            delta = _dt.timedelta(hours=hours, minutes=minutes)
            return _dt.timezone(delta if match[1] == "+" else -delta, name=value)
        if ZoneInfo is None:
            raise ValueError("timezone")
        try:
            return ZoneInfo(value)
        except (ZoneInfoNotFoundError, ValueError):
            raise ValueError("timezone") from None

    @staticmethod
    def _clean(value):
        config = dict(DEFAULTS)
        if isinstance(value, dict):
            for key in config:
                if key not in value:
                    continue
                if key in _INT_FIELDS:
                    raw = value[key]
                    if type(raw) is not int:
                        raise ValueError(key)
                    low, high = _INT_FIELDS[key]
                    if not low <= raw <= high:
                        raise ValueError(key)
                    config[key] = raw
                elif key in {"enabled", "ffprobe_enabled"}:
                    if type(value[key]) is not bool:
                        raise ValueError(key)
                    config[key] = value[key]
                elif key == "window_days":
                    if not isinstance(value[key], list) or any(
                        isinstance(day, bool) or not isinstance(day, int) or not 0 <= day <= 6
                        for day in value[key]
                    ):
                        raise ValueError(key)
                    config[key] = sorted(set(value[key]))
                elif key == "timezone":
                    ResourceLimits._timezone(value[key])
                    config[key] = value[key]
        return config

    def config(self):
        try:
            raw = json.loads(self.store.setting("resource_limits", "{}"))
        except (TypeError, ValueError):
            raw = {}
        try:
            return self._clean(raw)
        except ValueError:
            # A hand-edited or old malformed setting must not prevent workers
            # from starting.  Explicit configure() calls still reject it.
            return dict(DEFAULTS)

    def configure(self, values):
        if not isinstance(values, dict):
            raise ValueError("resource_limits")
        allowed = set(DEFAULTS)
        unknown = set(values) - allowed
        if unknown:
            raise ValueError("unknown resource limit")
        config = self._clean({**self.config(), **values})
        self.store.set_setting("resource_limits", json.dumps(config, separators=(",", ":")))
        return self.status()

    @staticmethod
    def _period(now, reset_day, timezone=_dt.timezone.utc, reset_minute=0):
        if now.tzinfo is None:
            now = now.replace(tzinfo=_dt.timezone.utc)
        now = now.astimezone(timezone)
        reset=now.replace(day=reset_day,hour=reset_minute//60,minute=reset_minute%60,second=0,microsecond=0,fold=0)
        if now.astimezone(_dt.timezone.utc)<reset.astimezone(_dt.timezone.utc):
            month = now.month - 1
            year = now.year
            if month == 0:
                year, month = year - 1, 12
        else:
            year, month = now.year, now.month
        return f"{year:04d}-{month:02d}-{reset_day:02d}"

    def period(self, now=None):
        now = now or _dt.datetime.now(_dt.timezone.utc)
        config = self.config()
        return self._period(now, config["reset_day"], self._timezone(config["timezone"]),config['reset_minute'])

    def usage(self, now=None):
        period = self.period(now)
        rows = self.store.all("SELECT kind,bytes FROM traffic_usage WHERE period=?", (period,))
        values = {row["kind"]: int(row["bytes"]) for row in rows if row["kind"] in _KINDS}
        values.setdefault("vps_download", 0)
        values.setdefault("strm_proxy", 0)
        values["total"] = values["vps_download"] + values["strm_proxy"]
        values["period"] = period
        return values

    def record(self, kind, amount, now=None, task_id=None, lease_owner=None, *, report=True):
        if kind not in _KINDS:
            raise ValueError("traffic kind")
        try:
            amount = int(amount)
        except (TypeError, ValueError):
            raise ValueError("traffic bytes") from None
        if amount < 0:
            raise ValueError("traffic bytes")
        if not amount:
            return self.usage(now)
        stamp = time.time()
        with self.store.transaction() as db:
            period = self.period(now)
            db.execute(
                "INSERT INTO traffic_usage(period,kind,bytes,updated_at) VALUES(?,?,?,?) "
                "ON CONFLICT(period,kind) DO UPDATE SET bytes=bytes+excluded.bytes,updated_at=excluded.updated_at",
                (period, kind, amount, stamp),
            )
            if task_id and kind == "vps_download":
                if lease_owner:
                    db.execute("""UPDATE traffic_reservations SET bytes=MAX(0,bytes-?),updated_at=? WHERE task_id=?
                        AND EXISTS(SELECT 1 FROM library_tasks WHERE id=? AND lease_owner=? AND status='DOWNLOADING')""",
                               (amount,stamp,str(task_id),str(task_id),lease_owner))
                else:db.execute('UPDATE traffic_reservations SET bytes=MAX(0,bytes-?),updated_at=? WHERE task_id=?',(amount,stamp,str(task_id)))
        if report:return self.usage(now)

    def meter(self,kind,*,task_id=None,lease_owner=None):
        return TrafficMeter(self,kind,task_id,lease_owner)

    def gate(self):
        row = self.store.one("SELECT paused,reason,updated_at FROM resource_gate WHERE id=1")
        return {"paused": bool(row and row["paused"]), "reason": str(row["reason"] if row else ""),
                "updated_at": float(row["updated_at"] if row else 0)}

    def pause(self, reason=""):
        reason = str(reason or "VPS 已暂停")[:240]
        with self.store.transaction() as db:
            db.execute("UPDATE resource_gate SET paused=1,reason=?,updated_at=? WHERE id=1", (reason, time.time()))
        return self.gate()

    def resume(self):
        with self.store.transaction() as db:
            db.execute("UPDATE resource_gate SET paused=0,reason='',updated_at=? WHERE id=1", (time.time(),))
        return self.gate()

    @staticmethod
    def _in_window(now, config):
        start, end = config["window_start"], config["window_end"]
        days = config["window_days"]
        if start == end:
            return not days or now.weekday() in days
        minute = now.hour * 60 + now.minute
        if start < end:
            return (not days or now.weekday() in days) and start <= minute < end
        # A window crossing midnight belongs to the day on which it starts;
        # e.g. Monday 23:00–01:00 also includes Tuesday 00:30.
        previous_day = (now.weekday() - 1) % 7
        return ((not days or now.weekday() in days) and minute >= start) or (
            minute < end and (not days or previous_day in days)
        )

    def reserve(self, task_id, amount, *, now=None, connection=None, free_bytes=None):
        """Atomically reserve quota and a concurrency slot for one VPS task."""
        task_id = str(task_id)
        amount = max(0, int(amount or 0))
        now = now or _dt.datetime.now(_dt.timezone.utc)
        config = self.config();period = self.period(now);stamp = time.time()
        with (contextlib.nullcontext(connection) if connection is not None else self.store.transaction()) as db:
            active=set()
            if db.execute("SELECT 1 FROM sqlite_master WHERE name='library_tasks'").fetchone():
                active={row['id'] for row in db.execute("SELECT id FROM library_tasks WHERE status='DOWNLOADING' AND lease_until>? AND id!=?",(stamp,task_id))}
                db.execute("""DELETE FROM traffic_reservations WHERE task_id!=? AND NOT EXISTS
                    (SELECT 1 FROM library_tasks t WHERE t.id=traffic_reservations.task_id AND t.status='DOWNLOADING' AND t.lease_until>?)""",(task_id,stamp))
            reservations=list(db.execute('SELECT task_id,period,bytes FROM traffic_reservations WHERE task_id!=?',(task_id,)))
            if len(active|{row['task_id'] for row in reservations})>=config['max_concurrency']:
                return False,'已达到并发限制'
            if free_bytes is not None and free_bytes<config['disk_floor_bytes']+amount+sum(row['bytes'] for row in reservations):
                return False,'磁盘空间不足'
            used_row = db.execute("SELECT bytes FROM traffic_usage WHERE period=? AND kind='vps_download'", (period,)).fetchone()
            used = int(used_row["bytes"]) if used_row else 0
            held=sum(row['bytes'] for row in reservations if row['period']==period or row['task_id'] in active)
            if config["monthly_limit_bytes"] and used + held + amount > config["monthly_limit_bytes"]:
                return False, "已达到流量配额"
            db.execute("INSERT INTO traffic_reservations(task_id,period,bytes,updated_at) VALUES(?,?,?,?) ON CONFLICT(task_id) DO UPDATE SET period=excluded.period,bytes=excluded.bytes,updated_at=excluded.updated_at", (task_id, period, amount, stamp))
        return True, ""

    def release(self, task_id):
        with self.store.transaction() as db:
            db.execute("DELETE FROM traffic_reservations WHERE task_id=?", (str(task_id),))

    def check(self, root, expected_bytes=0, *, now=None, include_concurrency=True):
        now = now or _dt.datetime.now(_dt.timezone.utc)
        if now.tzinfo is None:
            now = now.replace(tzinfo=_dt.timezone.utc)
        config = self.config()
        gate = self.gate()
        reasons = []
        if gate["paused"]:
            reasons.append(gate["reason"] or "VPS 已暂停")
        if not config["enabled"]:
            reasons.append("VPS 下载已暂停")
        local = now.astimezone(self._timezone(config["timezone"]))
        if not self._in_window(local, config):
            reasons.append("当前不在下载时段")
        root = Path(root)
        # A task directory is created only when its first file is written.
        # Check the nearest existing authorized ancestor instead of pausing a
        # fresh task just because its final directory does not exist yet.
        disk_root = root
        while not disk_root.exists() and disk_root != disk_root.parent:
            disk_root = disk_root.parent
        try:
            free = int(shutil.disk_usage(disk_root).free)
        except OSError:
            free = None
        floor = config["disk_floor_bytes"]
        if free is None:
            reasons.append("无法检查磁盘空间")
        elif free < floor + max(0, int(expected_bytes or 0)):
            reasons.append("磁盘空间不足")
        used = self.usage(now)["vps_download"]
        quota = config["monthly_limit_bytes"]
        remaining = None if not quota else max(0, quota - used)
        if quota and used + max(0, int(expected_bytes or 0)) > quota:
            reasons.append("已达到流量配额")
        try:
            active = int(self.store.one("SELECT COUNT(*) AS count FROM library_tasks WHERE status='DOWNLOADING' AND lease_until>?", (time.time(),))["count"])
        except Exception:
            # ResourceLimits is also used by settings/status before the
            # library schema is created during first boot.
            active = 0
        if include_concurrency and active >= config["max_concurrency"]:
            reasons.append("已达到并发限制")
        return {"allowed": not reasons, "reasons": reasons, "free_bytes": free,
                "remaining_bytes": remaining, "active": active, "window": not any(x == "当前不在下载时段" for x in reasons)}

    def status(self, root=None):
        config = self.config()
        result = {"config": config, "usage": self.usage(), "gate": self.gate(),
                  "period": self.period()}
        if root is not None:
            result["check"] = self.check(root)
        return result


class TrafficMeter:
    """Checkpoint bytes in their observed billing period without per-chunk writes."""
    def __init__(self,limits,kind,task_id,lease_owner):
        self.limits,self.kind,self.task_id,self.owner=limits,kind,task_id,lease_owner
        policy=limits.config()
        self.policy=(policy['reset_day'],limits._timezone(policy['timezone']),policy['reset_minute'])
        self.pending={};self.checked=time.monotonic();self.bytes=0

    def add(self,amount,now=None):
        now=now or _dt.datetime.now(_dt.timezone.utc)
        period=self.limits._period(now,*self.policy)
        if self.pending and period not in self.pending:self.flush()
        self.pending.setdefault(period,[0,now])[0]+=amount;self.bytes+=amount
        if self.bytes>=8*1024*1024 or time.monotonic()-self.checked>=5:self.flush()

    def flush(self):
        self.checked=time.monotonic()
        for period,(amount,now) in tuple(self.pending.items()):
            try:self.limits.record(self.kind,amount,now,self.task_id,self.owner,report=False)
            except Exception:
                with contextlib.suppress(Exception):self.limits.store.log('warning','library','TRAFFIC_ACCOUNTING_FAILED',code='TRAFFIC_ACCOUNTING_FAILED')
                break
            del self.pending[period];self.bytes-=amount
