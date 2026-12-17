#!/usr/bin/env bash
# anime115 回退脚本：恢复到最近一次更新备份（上一个版本）
set -euo pipefail

COMPOSE_FILE="${ANIME115_COMPOSE_FILE:-/opt/anime115/compose.yaml}"
APP_DIR="${ANIME115_APP_DIR:-}"
WEB_HOST_DIR="${ANIME115_WEB_HOST_DIR:-}"
COLLECTOR_DIR="${ANIME115_COLLECTOR_DIR_HOST:-}"
UPDATE_DIR="${ANIME115_UPDATE_STATE_DIR:-/data/state/update}"
HEALTH_URL="${ANIME115_HEALTH_URL:-http://127.0.0.1:7897/healthz}"
CONTAINER="${ANIME115_WEB_CONTAINER:-anime115-web}"
REQUEST_ID=""
BACKUP_DIR=""
while [ $# -gt 0 ]; do
  case "$1" in
    --request-id) REQUEST_ID="${2:-}"; shift 2 ;;
    --request-id=*) REQUEST_ID="${1#*=}"; shift ;;
    --backup) BACKUP_DIR="${2:-}"; shift 2 ;;
    --backup=*) BACKUP_DIR="${1#*=}"; shift ;;
    *) echo "unknown arg: $1" >&2; exit 2 ;;
  esac
done
if [ -z "$APP_DIR" ] || [ -z "$WEB_HOST_DIR" ]; then
  echo "需要设置 ANIME115_APP_DIR 与 ANIME115_WEB_HOST_DIR" >&2
  exit 2
fi
mkdir -p "$UPDATE_DIR"
LOG="$UPDATE_DIR/update.log"
: > "$LOG"
log() { printf '[rollback %s] %s\n' "$(date '+%F %T')" "$*" | tee -a "$LOG"; }

read -r PREV BACKUP_FROM_STATUS CUR_FROM_STATUS < <(python3 - "$UPDATE_DIR/status.json" <<'PY'
import json, sys
try:
    d = json.load(open(sys.argv[1], encoding="utf-8"))
except Exception:
    d = {}
print(d.get("previous_version") or "-", d.get("backup_dir") or "-", d.get("current_version") or "-")
PY
)
if [ -z "$BACKUP_DIR" ] || [ "$BACKUP_DIR" = "-" ]; then BACKUP_DIR="$BACKUP_FROM_STATUS"; fi
if [ "$BACKUP_DIR" = "-" ] && [ -f "$UPDATE_DIR/last-backup" ]; then BACKUP_DIR="$(cat "$UPDATE_DIR/last-backup")"; fi
BACKUP_ROOT="${ANIME115_BACKUP_DIR:-/var/backups/anime115}"
if [ -z "$BACKUP_DIR" ] || [ "$BACKUP_DIR" = "-" ]; then
  BACKUP_DIR="$(ls -1dt "$BACKUP_ROOT"/update-* 2>/dev/null | head -1 || true)"
fi
if [ -z "$BACKUP_DIR" ] || [ "$BACKUP_DIR" = "-" ] || [ ! -d "$BACKUP_DIR" ]; then
  echo "找不到可回退的备份目录：$BACKUP_DIR" >&2
  python3 - "$UPDATE_DIR/status.json" "$REQUEST_ID" <<'PY' || true
import json, os, sys, time
p, rid = sys.argv[1:]
data = {"request_id": rid, "action": "rollback", "state": "error", "ok": False,
        "message": "找不到可回退的备份", "error": "找不到可回退的备份", "finished_at": int(time.time())}
tmp = p + ".tmp"
with open(tmp, "w", encoding="utf-8") as f: json.dump(data, f, ensure_ascii=False, indent=2)
os.replace(tmp, p)
PY
  exit 1
fi
if [ "$PREV" = "-" ]; then PREV=""; fi
MANIFEST_PREV="$(python3 - "$BACKUP_DIR/manifest.env" <<'PY' || true
import os, sys
p = sys.argv[1]
if os.path.isfile(p):
    for line in open(p, encoding="utf-8"):
        if line.startswith("CUR_VERSION="):
            print(line.split("=", 1)[1].strip()); break
PY
)"
if [ -n "$MANIFEST_PREV" ]; then PREV="$MANIFEST_PREV"; fi
if [ -z "$PREV" ]; then
  echo "备份中缺少上一个版本信息" >&2
  exit 1
fi
log "开始回退：$CUR_FROM_STATUS → $PREV（备份 $BACKUP_DIR）"

write_status_error() {
  python3 - "$UPDATE_DIR/status.json" "$REQUEST_ID" "$PREV" <<'PY' || true
import json, os, sys, time
p, rid, prev = sys.argv[1:]
data = {"request_id": rid, "action": "rollback", "state": "error", "ok": False,
        "message": "回退失败，请检查服务日志", "error": "回退失败", "previous_version": prev,
        "current_version": "", "finished_at": int(time.time())}
tmp = p + ".tmp"
with open(tmp, "w", encoding="utf-8") as f: json.dump(data, f, ensure_ascii=False, indent=2)
os.replace(tmp, p)
PY
}
trap 'write_status_error; exit 1' ERR

# 恢复文件
rm -rf "$APP_DIR"
mkdir -p "$(dirname "$APP_DIR")"
tar xzf "$BACKUP_DIR/app.tgz" -C "$(dirname "$APP_DIR")"
chmod -R u+rwX,go+rX "$APP_DIR" 2>/dev/null || true
if [ -f "$BACKUP_DIR/web-app.tgz" ]; then
  rm -rf "$WEB_HOST_DIR/app"
  tar xzf "$BACKUP_DIR/web-app.tgz" -C "$WEB_HOST_DIR"
  chmod -R u+rwX,go+rX "$WEB_HOST_DIR/app" 2>/dev/null || true
fi
if [ -f "$BACKUP_DIR/collector.tgz" ] && [ -n "$COLLECTOR_DIR" ] && [ -d "$COLLECTOR_DIR" ]; then
  tar xzf "$BACKUP_DIR/collector.tgz" -C "$COLLECTOR_DIR"
  chown anime-collector:anime-collector "$COLLECTOR_DIR/collector_v2.py" "$COLLECTOR_DIR/naming.py" "$COLLECTOR_DIR/net.py" 2>/dev/null || true
fi
if [ -f "$BACKUP_DIR/compose.bak" ]; then cp -a "$BACKUP_DIR/compose.bak" "$COMPOSE_FILE"; fi

# 恢复旧镜像
STAMP="$(basename "$BACKUP_DIR" | sed 's/^update-//')"
IMAGE_REF="$(python3 - "$BACKUP_DIR/manifest.env" <<'PY'
import sys
for line in open(sys.argv[1], encoding="utf-8"):
    if line.startswith("IMAGE_REF="): print(line.split("=", 1)[1].strip()); break
PY
)"
if [ -n "$IMAGE_REF" ] && docker image inspect "anime115-web:backup-$STAMP" >/dev/null 2>&1; then
  docker tag "anime115-web:backup-$STAMP" "$IMAGE_REF" || true
fi
log "重启 web 容器"
docker compose -f "$COMPOSE_FILE" up -d --no-deps --force-recreate web >>"$LOG" 2>&1
HEALTH_OK=0
for _ in $(seq 1 60); do
  if python3 - "$HEALTH_URL" "$PREV" <<'PY'
import json, sys, urllib.request
try:
    d = json.load(urllib.request.urlopen(sys.argv[1], timeout=3))
    sys.exit(0 if d.get("ok") and str(d.get("version")) == sys.argv[2] else 1)
except Exception:
    sys.exit(1)
PY
  then
    ROOT_URL="${HEALTH_URL%/healthz}/"
    if python3 - "$ROOT_URL" <<'PY'
import sys, urllib.request
try:
    with urllib.request.urlopen(sys.argv[1], timeout=3) as r:
        body = r.read(4096)
        sys.exit(0 if r.status == 200 and b"<div id=\"root\">" in body else 1)
except Exception:
    sys.exit(1)
PY
    then HEALTH_OK=1; break; fi
  fi
  sleep 2
done
if [ "$HEALTH_OK" != "1" ]; then log "回退后健康检查失败"; false; fi

trap - ERR
python3 - "$UPDATE_DIR/status.json" "$REQUEST_ID" "$PREV" "$BACKUP_DIR" "$LOG" <<'PY'
import json, os, sys, time
p, rid, prev, backup, logp = sys.argv[1:]
data = {
    "request_id": rid, "action": "rollback", "state": "success", "ok": True,
    "message": f"已回退到 {prev}", "error": "", "previous_version": "",
    "current_version": prev, "target_version": prev, "backup_dir": backup,
    "rolled_back": True, "finished_at": int(time.time()),
    "log_tail": open(logp, "r", errors="ignore").read()[-1800:],
}
tmp = p + ".tmp"
with open(tmp, "w", encoding="utf-8") as f: json.dump(data, f, ensure_ascii=False, indent=2)
os.replace(tmp, p)
PY
python3 - "$UPDATE_DIR/helper.json" "$PREV" <<'PY'
import json, os, sys, time
p, cur = sys.argv[1:]
try: d = json.load(open(p, encoding="utf-8"))
except Exception: d = {}
d.update({"installed": True, "updated_at": int(time.time()), "current_version": cur, "previous_version": ""})
tmp = p + ".tmp"
with open(tmp, "w", encoding="utf-8") as f: json.dump(d, f, ensure_ascii=False, indent=2)
os.chmod(tmp, 0o644); os.replace(tmp, p)
PY
log "回退完成：当前版本 $PREV"