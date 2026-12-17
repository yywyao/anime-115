#!/usr/bin/env bash
# anime115 宿主机更新助手：
#   update-helper.sh          处理 state/update/request.json（由面板写入）
#   update-helper.sh --auto   每日自动检查（仅 prefs.auto_update=true 时升级）
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ENV_FILE="${ANIME115_UPDATE_ENV:-/etc/anime115-update.env}"
if [ -z "${ANIME115_APP_DIR:-}" ] && [ -f "$ENV_FILE" ]; then
  set -a
  # shellcheck disable=SC1090
  . "$ENV_FILE"
  set +a
fi
REPO="${ANIME115_UPDATE_REPO:-yywyao/anime-115}"
API_BASE="${ANIME115_GITHUB_API_BASE:-https://api.github.com}"
API_BASE="${API_BASE%/}"
UPDATE_DIR="${ANIME115_UPDATE_STATE_DIR:-/data/state/update}"
HEALTH_URL="${ANIME115_HEALTH_URL:-http://127.0.0.1:7897/healthz}"
mkdir -p "$UPDATE_DIR"
LOG="$UPDATE_DIR/helper.log"
log() { printf '[helper %s] %s\n' "$(date '+%F %T')" "$*" | tee -a "$LOG"; }

health_version() {
  python3 - "$HEALTH_URL" <<'PY' || true
import json, sys, urllib.request
try:
    d = json.load(urllib.request.urlopen(sys.argv[1], timeout=4))
    print(str(d.get("version") or ""))
except Exception:
    pass
PY
}

write_status() {
  python3 - "$UPDATE_DIR/status.json" "$@" <<'PY'
import json, os, sys, time
p = sys.argv[1]
state, action, rid, message = sys.argv[2:6]
cur = sys.argv[6] if len(sys.argv) > 6 else ""
prev = sys.argv[7] if len(sys.argv) > 7 else ""
try:
    old = json.load(open(p, encoding="utf-8"))
    if not isinstance(old, dict): old = {}
except Exception:
    old = {}
if not prev:
    prev = str(old.get("previous_version") or "")
data = {
    "request_id": rid, "action": action, "state": state, "ok": state == "success",
    "message": message, "error": "" if state != "error" else message,
    "current_version": cur, "previous_version": prev, "target_version": cur,
    "backup_dir": str(old.get("backup_dir") or ""),
    "started_at": int(time.time()), "finished_at": 0 if state in ("running", "updating", "rolling_back") else int(time.time()),
}
tmp = p + ".tmp"
with open(tmp, "w", encoding="utf-8") as f: json.dump(data, f, ensure_ascii=False, indent=2)
os.chmod(tmp, 0o644)
os.replace(tmp, p)
PY
}

refresh_helper() {
  local cur prev
  cur="$(health_version)"
  prev="$(python3 - "$UPDATE_DIR/helper.json" "$UPDATE_DIR/status.json" <<'PY'
import json, sys
try:
    h = json.load(open(sys.argv[1], encoding="utf-8"))
    if h.get("previous_version"): print(h["previous_version"]); raise SystemExit
except Exception:
    pass
try:
    s = json.load(open(sys.argv[2], encoding="utf-8"))
    print(s.get("previous_version") or "")
except Exception:
    print("")
PY
)"
  python3 - "$UPDATE_DIR/helper.json" "$cur" "$prev" <<'PY'
import json, os, sys, time
p, cur, prev = sys.argv[1:]
try: d = json.load(open(p, encoding="utf-8"))
except Exception: d = {}
d.update({"installed": True, "updated_at": int(time.time()), "current_version": cur, "previous_version": prev})
tmp = p + ".tmp"
with open(tmp, "w", encoding="utf-8") as f: json.dump(d, f, ensure_ascii=False, indent=2)
os.chmod(tmp, 0o644)
os.replace(tmp, p)
PY
}

process_request() {
  [ -f "$UPDATE_DIR/request.json" ] || return 0
  mv "$UPDATE_DIR/request.json" "$UPDATE_DIR/request.processing.json" || return 0
  local action target rid
  action="$(python3 - "$UPDATE_DIR/request.processing.json" <<'PY'
import json, sys
d = json.load(open(sys.argv[1], encoding="utf-8"))
print(d.get("action") or "")
PY
)"
  target="$(python3 - "$UPDATE_DIR/request.processing.json" <<'PY'
import json, sys
d = json.load(open(sys.argv[1], encoding="utf-8"))
print(d.get("target_version") or "")
PY
)"
  rid="$(python3 - "$UPDATE_DIR/request.processing.json" <<'PY'
import json, sys
d = json.load(open(sys.argv[1], encoding="utf-8"))
print(d.get("id") or "")
PY
)"
  if [ -z "$rid" ]; then rid="req-$(date +%s)"; fi
  log "收到请求 action=$action target=$target id=$rid"
  local cur
  cur="$(health_version)"
  local st="running"
  [ "$action" = "rollback" ] && st="rolling_back"
  local keep_prev=""
  if [ "$action" = "rollback" ]; then
    keep_prev="$(python3 - "$UPDATE_DIR/status.json" "$UPDATE_DIR/helper.json" <<'PY'
import json, sys
for p in sys.argv[1:3]:
    try:
        d = json.load(open(p, encoding="utf-8"))
        if d.get("previous_version"):
            print(d["previous_version"]); break
    except Exception:
        pass
PY
)"
  fi
  write_status "$st" "$action" "$rid" "正在执行${action}…" "$cur" "$keep_prev"
  set +e
  local rc=0
  if [ "$action" = "update" ]; then
    if [ -z "$target" ]; then
      echo "更新请求缺少目标版本" >>"$LOG"
      rc=2
      write_status error update "$rid" "更新请求缺少目标版本" "$cur" ""
    else
      ANIME115_UPDATE_STATE_DIR="$UPDATE_DIR" ANIME115_HEALTH_URL="$HEALTH_URL" ANIME115_UPDATE_REPO="$REPO" \
        "$SCRIPT_DIR/update.sh" --target "$target" --request-id "$rid" >>"$LOG" 2>&1
      rc=$?
    fi
  elif [ "$action" = "rollback" ]; then
    ANIME115_UPDATE_STATE_DIR="$UPDATE_DIR" ANIME115_HEALTH_URL="$HEALTH_URL" ANIME115_UPDATE_REPO="$REPO" \
      "$SCRIPT_DIR/rollback.sh" --request-id "$rid" >>"$LOG" 2>&1
    rc=$?
  else
    rc=2
    write_status error "$action" "$rid" "未知操作：$action" "$cur" ""
  fi
  set -e
  if [ "$rc" != "0" ]; then
    # 如果脚本没有写入本次请求的错误状态，补一条，避免面板一直等待
    python3 - "$UPDATE_DIR/status.json" "$rid" "$action" <<'PY' || true
import json, os, sys, time
p, rid, action = sys.argv[1:]
try: d = json.load(open(p, encoding="utf-8"))
except Exception: d = {}
if d.get("request_id") != rid or d.get("state") not in ("error", "success"):
    d.update({"request_id": rid, "action": action, "state": "error", "ok": False,
              "message": "更新/回退脚本执行失败，详见 helper.log 与 update.log",
              "error": "更新/回退脚本执行失败", "finished_at": int(time.time())})
    tmp = p + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f: json.dump(d, f, ensure_ascii=False, indent=2)
    os.replace(tmp, p)
PY
    log "请求执行失败 rc=$rc id=$rid"
  else
    log "请求完成 id=$rid"
  fi
  rm -f "$UPDATE_DIR/request.processing.json"
  refresh_helper
}

auto_check() {
  local auto
  auto="$(python3 - "$UPDATE_DIR/prefs.json" <<'PY'
import json, sys
try: print("1" if json.load(open(sys.argv[1], encoding="utf-8")).get("auto_update") else "0")
except Exception: print("0")
PY
)"
  if [ "$auto" != "1" ]; then log "自动更新关闭，跳过"; return 0; fi
  # 防止重复频繁触发：成功后 20 小时内不重复检查；失败后 1 小时再重试
  local last_file="$UPDATE_DIR/last-auto-check" fail_file="$UPDATE_DIR/last-auto-fail" now last
  now="$(date +%s)"
  if [ -f "$fail_file" ]; then
    last="$(cat "$fail_file" 2>/dev/null || echo 0)"
    if [ $((now - last)) -lt 3600 ]; then log "上次自动检查失败不足 1 小时，稍后重试"; return 0; fi
  fi
  if [ -f "$last_file" ]; then
    last="$(cat "$last_file" 2>/dev/null || echo 0)"
    if [ $((now - last)) -lt 72000 ]; then log "距上次成功自动检查不足 20 小时，跳过"; return 0; fi
  fi

  local cur latest
  cur="$(health_version)"
  latest="$(python3 - "$REPO" "$API_BASE" <<'PY' || true
import json, os, re, sys, urllib.request
repo, api_base = sys.argv[1], sys.argv[2].rstrip("/")
token = (os.environ.get("ANIME115_UPDATE_TOKEN") or os.environ.get("ANIME115_GITHUB_TOKEN") or "").strip()
headers = {"Accept": "application/vnd.github+json", "User-Agent": "anime115-updater/1.0"}
if token:
    headers["Authorization"] = "Bearer " + token
def get(url):
    req = urllib.request.Request(url, headers=headers)
    return json.load(urllib.request.urlopen(req, timeout=8))
def ver(v):
    m = re.search(r"(\d+)\.(\d+)\.(\d+)", str(v or ""))
    return tuple(map(int, m.groups())) if m else None
try:
    d = get(f"{api_base}/repos/{repo}/releases/latest")
    v = str(d.get("tag_name") or "").lstrip("vV")
    if ver(v): print(v); raise SystemExit
except Exception:
    pass
try:
    tags = get(f"{api_base}/repos/{repo}/tags?per_page=40")
    vs = [str(x.get("name") or "").lstrip("vV") for x in tags if isinstance(x, dict)]
    vs = [v for v in vs if ver(v)]
    if vs:
        vs.sort(key=ver, reverse=True); print(vs[0])
except Exception:
    pass
PY
)"
  if [ -z "$latest" ]; then
    printf '%s\n' "$now" > "$fail_file"
    log "自动检查版本失败（GitHub 不可达或限流），1 小时后重试，跳过"
    return 0
  fi
  printf '%s\n' "$now" > "$last_file"
  rm -f "$fail_file"
  local newer
  newer="$(python3 - "$cur" "$latest" <<'PY'
import re, sys
def ver(v):
    m = re.search(r"(\d+)\.(\d+)\.(\d+)", str(v or ""))
    return tuple(map(int, m.groups())) if m else None
a, b = ver(sys.argv[1]), ver(sys.argv[2])
print("1" if a and b and b > a else "0")
PY
)"
  if [ "$newer" != "1" ]; then log "已是最新版本（$cur），跳过"; return 0; fi
  if [ -f "$UPDATE_DIR/request.json" ] || [ -f "$UPDATE_DIR/request.processing.json" ]; then log "已有更新请求，跳过自动更新"; return 0; fi
  local rid="auto-$(date +%s)"
  log "自动更新：$cur → $latest"
  write_status running update "$rid" "正在自动更新到 $latest…" "$cur" ""
  set +e
  ANIME115_UPDATE_STATE_DIR="$UPDATE_DIR" ANIME115_HEALTH_URL="$HEALTH_URL" ANIME115_UPDATE_REPO="$REPO" \
    "$SCRIPT_DIR/update.sh" --target "$latest" --request-id "$rid" >>"$LOG" 2>&1
  local rc=$?
  set -e
  if [ "$rc" != "0" ]; then
    log "自动更新失败 rc=$rc，已由脚本尝试回滚"
    python3 - "$UPDATE_DIR/status.json" "$rid" <<'PY' || true
import json, os, sys, time
p, rid = sys.argv[1:]
try: d = json.load(open(p, encoding="utf-8"))
except Exception: d = {}
if d.get("request_id") != rid or d.get("state") not in ("error", "success"):
    d.update({"request_id": rid, "action": "update", "state": "error", "ok": False,
              "message": "自动更新失败，详见 helper.log 与 update.log", "error": "自动更新失败",
              "finished_at": int(time.time())})
    tmp = p + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f: json.dump(d, f, ensure_ascii=False, indent=2)
    os.replace(tmp, p)
PY
  fi
  refresh_helper
}

case "${1:-}" in
  --auto) auto_check ;;
  *) refresh_helper; process_request ;;
esac