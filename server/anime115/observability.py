"""内部运行状态汇总：网络指标、缓存、任务队列、采集器与宿主机资源。"""
from __future__ import annotations

import os
import shutil
import time
from pathlib import Path
from typing import Any

from . import net, paths

_LAST_CPU: tuple[float, float] | None = None  # (total_ticks, idle_ticks)


def _cpu_stats() -> dict[str, Any]:
    global _LAST_CPU
    out: dict[str, Any] = {
        "cpu_count": os.cpu_count() or 0,
        "load1": 0.0,
        "cpu_percent": 0.0,
    }
    try:
        out["load1"] = round(float(Path("/proc/loadavg").read_text("utf-8").split()[0]), 3)
    except (OSError, ValueError, IndexError):
        pass
    try:
        fields = Path("/proc/stat").read_text("utf-8").splitlines()[0].split()[1:]
        nums = [float(x) for x in fields]
        total = sum(nums)
        idle = nums[3] + (nums[4] if len(nums) > 4 else 0.0)
        if _LAST_CPU is not None:
            dt = total - _LAST_CPU[0]
            di = idle - _LAST_CPU[1]
            if dt > 0:
                out["cpu_percent"] = round(max(0.0, min(100.0, (1.0 - di / dt) * 100.0)), 2)
        _LAST_CPU = (total, idle)
    except (OSError, ValueError, IndexError):
        pass
    return out


def _memory_stats() -> dict[str, Any]:
    out = {"total_bytes": 0, "available_bytes": 0, "used_percent": 0.0}
    try:
        raw = Path("/proc/meminfo").read_text("utf-8").splitlines()
        kv = {}
        for line in raw:
            parts = line.split()
            if len(parts) >= 2:
                kv[parts[0].rstrip(":")] = float(parts[1]) * 1024.0
        total = kv.get("MemTotal", 0.0)
        avail = kv.get("MemAvailable", kv.get("MemFree", 0.0))
        out = {
            "total_bytes": int(total),
            "available_bytes": int(avail),
            "used_percent": round((1.0 - avail / total) * 100.0, 2) if total else 0.0,
        }
    except (OSError, ValueError):
        pass
    try:
        out["process_rss_bytes"] = _process_rss()
    except OSError:
        out["process_rss_bytes"] = 0
    return out


def _process_rss() -> int:
    try:
        for line in Path("/proc/self/status").read_text("utf-8").splitlines():
            if line.startswith("VmRSS:"):
                return int(line.split()[1]) * 1024
    except (OSError, ValueError, IndexError):
        pass
    return 0


def _dir_bytes(path: Path, *, suffix_exclude: str = "") -> tuple[int, int]:
    total = 0
    count = 0
    try:
        for p in path.iterdir():
            if not p.is_file():
                continue
            if suffix_exclude and p.suffix == suffix_exclude:
                continue
            try:
                total += p.stat().st_size
                count += 1
            except OSError:
                continue
    except OSError:
        pass
    return total, count


def _disk_stats() -> dict[str, Any]:
    candidates = [paths.STATE_DIR, Path("/data"), Path("/")]
    usage = None
    target = "/"
    for base in candidates:
        try:
            probe = base if base.exists() else base.parent
            usage = shutil.disk_usage(str(probe))
            target = str(probe)
            break
        except OSError:
            continue
    if usage is None:
        return {"path": "", "total_bytes": 0, "free_bytes": 0, "used_percent": 0.0}
    return {
        "path": target,
        "total_bytes": int(usage.total),
        "free_bytes": int(usage.free),
        "used_percent": round((usage.used / usage.total) * 100.0, 2) if usage.total else 0.0,
    }


def _read_json(path: Path) -> dict[str, Any]:
    try:
        import json
        raw = json.loads(path.read_text("utf-8"))
        return raw if isinstance(raw, dict) else {}
    except (OSError, ValueError):
        return {}


def _file_size(path: Path) -> int:
    try:
        return int(path.stat().st_size)
    except OSError:
        return 0


async def snapshot(engine) -> dict[str, Any]:
    hub = net.get_hub()
    network = hub.snapshot()
    jobs = engine.jobs.stats() if getattr(engine, "jobs", None) is not None else {}
    jobs["paused"] = await engine.jobs_paused() if hasattr(engine, "jobs_paused") else {}
    jobs["runs"] = engine.job_runs() if hasattr(engine, "job_runs") else {}
    try:
        collector = await engine.collector_status()
    except Exception:  # noqa: BLE001
        collector = {}
    collector_obs = _read_json(paths.CACHE_DIR / "collector-observability.json")
    if not collector_obs:
        collector_obs = _read_json(paths.STATE_DIR / "observability" / "collector.json")

    poster_bytes, poster_files = _dir_bytes(paths.POSTER_CACHE, suffix_exclude=".neg")
    rss_bytes, rss_files = _dir_bytes(paths.CACHE_DIR, suffix_exclude="")
    http_db = paths.CACHE_DIR / "http.sqlite"
    jobs_db = Path(getattr(engine.jobs, "path", Path(""))) if getattr(engine, "jobs", None) is not None else None
    last_sources = {
        src: float(row.get("last_success_at") or 0)
        for src, row in (network.get("sources") or {}).items()
        if row.get("last_success_at")
    }
    last_syncs: dict[str, Any] = {
        "collector": collector.get("finished_at") or collector.get("last_run") or 0,
        "jobs_last_done_at": jobs.get("last_done_at") or 0,
        "sources": last_sources,
    }
    collector_obs_last = collector_obs.get("last_success_at") or collector_obs.get("finished_at") or 0
    if collector_obs_last:
        last_syncs["collector_observability"] = collector_obs_last
    return {
        "ok": True,
        "generated_at": time.time(),
        "version": _version(),
        "network": network,
        "jobs": jobs,
        "collector": collector,
        "collector_observability": collector_obs,
        "system": {
            "cpu": _cpu_stats(),
            "memory": _memory_stats(),
            "disk": _disk_stats(),
        },
        "cache": {
            "http_entries": int(network.get("cache_entries") or 0),
            "http_db_bytes": _file_size(http_db),
            "jobs_db_bytes": _file_size(jobs_db) if jobs_db else 0,
            "poster_bytes": poster_bytes,
            "poster_files": poster_files,
            "rss_bytes": rss_bytes,
            "rss_files": rss_files,
        },
        "last_sync": last_syncs,
    }


def _version() -> str:
    try:
        from . import __version__
        return __version__
    except Exception:  # noqa: BLE001
        return ""