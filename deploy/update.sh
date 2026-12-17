#!/usr/bin/env bash
# anime115 宿主机更新脚本：下载 GitHub Release 发布包 → 备份 → 替换 → 构建/重启 → 健康检查；失败自动回滚
# 可通过 /etc/anime115-update.env 注入环境变量（见 deploy/README.md）
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="${ANIME115_DEPLOY_DIR:-$(cd "$SCRIPT_DIR/.." && pwd)}"
REPO="${ANIME115_UPDATE_REPO:-yywyao/anime-115}"
COMPOSE_FILE="${ANIME115_COMPOSE_FILE:-$ROOT/deploy/compose.example.yaml}"
APP_DIR="${ANIME115_APP_DIR:-}"
WEB_HOST_DIR="${ANIME115_WEB_HOST_DIR:-}"
COLLECTOR_DIR="${ANIME115_COLLECTOR_DIR_HOST:-}"
BACKUP_ROOT="${ANIME115_BACKUP_DIR:-/var/backups/anime115}"
UPDATE_DIR="${ANIME115_UPDATE_STATE_DIR:-/data/state/update}"
HEALTH_URL="${ANIME115_HEALTH_URL:-http://127.0.0.1:7897/healthz}"
CONTAINER="${ANIME115_WEB_CONTAINER:-anime115-web}"
GITHUB_MIRROR="${ANIME115_GITHUB_MIRROR:-}"
TARGET=""
REQUEST_ID=""
DRY_RUN=0
while [ $# -gt 0 ]; do
  case "$1" in
    --target) TARGET="${2:-}"; shift 2 ;;
    --target=*) TARGET="${1#*=}"; shift ;;
    --request-id) REQUEST_ID="${2:-}"; shift 2 ;;
    --request-id=*) REQUEST_ID="${1#*=}"; shift ;;
    --dry-run) DRY_RUN=1; shift ;;
    *) echo "unknown arg: $1" >&2; exit 2 ;;
  esac
done

mkdir -p "$UPDATE_DIR"
LOG="$UPDATE_DIR/update.log"
export P35_TARGET="$TARGET" P35_LOG="$LOG"
: > "$LOG"
log() { printf '[update %s] %s\n' "$(date '+%F %T')" "$*" | tee -a "$LOG"; }

# 按文件 sha256 对比并只替换变更文件（原子写入），删除目标中已不存在的旧文件；输出 "changed unchanged removed"。
sync_tree_hashes() {
  python3 - "$1" "$2" <<'PY'
import hashlib, os, shutil, sys
src, dst = sys.argv[1], sys.argv[2]
def digest(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()
src_files = {}
for root, dirs, files in os.walk(src):
    dirs[:] = [d for d in dirs if d != "__pycache__"]
    for name in files:
        if name.endswith((".pyc", ".pyo")):
            continue
        p = os.path.join(root, name)
        src_files[os.path.relpath(p, src)] = p
changed = unchanged = removed = 0
os.makedirs(dst, exist_ok=True)
for rel, path in sorted(src_files.items()):
    target = os.path.join(dst, rel)
    os.makedirs(os.path.dirname(target), exist_ok=True)
    if os.path.isfile(target) and digest(target) == digest(path):
        unchanged += 1
        continue
    tmp = target + ".tmp.%d" % os.getpid()
    shutil.copy2(path, tmp)
    os.replace(tmp, target)
    changed += 1
for root, dirs, files in os.walk(dst, topdown=False):
    for name in files:
        if name.endswith((".pyc", ".pyo")):
            continue
        p = os.path.join(root, name)
        rel = os.path.relpath(p, dst)
        if rel in src_files or "__pycache__" in rel.split(os.sep):
            continue
        try:
            os.remove(p)
            removed += 1
        except OSError:
            pass
print(changed, unchanged, removed)
PY
}

# 先直连 GitHub，再走可选镜像（ANIME115_GITHUB_MIRROR 为前缀式地址，如 https://ghproxy.example/）
download_url() {
  local url="$1" out="$2"
  if curl -fsSL --retry 2 --connect-timeout 15 "$url" -o "$out"; then return 0; fi
  if [ -n "$GITHUB_MIRROR" ]; then
    local mirror="${GITHUB_MIRROR%/}/$url"
    log "直连失败，尝试镜像：$mirror"
    if curl -fsSL --retry 2 --connect-timeout 15 "$mirror" -o "$out"; then return 0; fi
  fi
  return 1
}
fail_status() {
  local msg="$1" prev="${2:-}" cur="${3:-}" rolled="${4:-false}"
  python3 - "$UPDATE_DIR/status.json" "$REQUEST_ID" "$prev" "$cur" "$msg" "$rolled" <<'PY' || true
import json, os, sys, time
p, rid, prev, cur, msg, rolled = sys.argv[1:]
data = {
    "request_id": rid, "action": "update", "state": "error", "ok": False,
    "message": msg, "error": msg, "previous_version": prev, "current_version": cur,
    "target_version": os.environ.get("P35_TARGET", ""), "rolled_back": rolled == "true",
    "finished_at": int(time.time()),
    "log_tail": open(os.environ.get("P35_LOG", "/dev/null"), "r", errors="ignore").read()[-1800:],
}
tmp = p + ".tmp"
with open(tmp, "w", encoding="utf-8") as f: json.dump(data, f, ensure_ascii=False, indent=2)
os.replace(tmp, p)
PY
}

if [ -z "$TARGET" ]; then
  echo "缺少 --target X.Y.Z" >&2
  exit 2
fi
TARGET="${TARGET#v}"
if ! printf '%s' "$TARGET" | grep -Eq '^[0-9]+\.[0-9]+\.[0-9]+$'; then
  echo "目标版本格式无效：$TARGET" >&2
  exit 2
fi
if [ -z "$APP_DIR" ] || [ -z "$WEB_HOST_DIR" ]; then
  echo "需要设置 ANIME115_APP_DIR 与 ANIME115_WEB_HOST_DIR（见 deploy/README.md）" >&2
  exit 2
fi
command -v docker >/dev/null || { echo "docker 未安装" >&2; exit 1; }
command -v python3 >/dev/null || { echo "python3 未安装" >&2; exit 1; }
[ -f "$COMPOSE_FILE" ] || { echo "找不到 compose 文件: $COMPOSE_FILE" >&2; exit 1; }

STAMP="$(date +%Y%m%d-%H%M%S)"
BACKUP_DIR="$BACKUP_ROOT/update-$STAMP"
mkdir -p "$BACKUP_ROOT"
if [ "$DRY_RUN" = "1" ]; then
  echo "[dry-run] target=$TARGET repo=$REPO compose=$COMPOSE_FILE app=$APP_DIR web=$WEB_HOST_DIR collector=${COLLECTOR_DIR:-<none>} backup=$BACKUP_DIR"
  exit 0
fi

CUR_VERSION="$(python3 - "$HEALTH_URL" <<'PY' || true
import json, sys, urllib.request
try:
    data = json.load(urllib.request.urlopen(sys.argv[1], timeout=5))
    print(str(data.get("version") or ""))
except Exception:
    pass
PY
)"
if [ -z "$CUR_VERSION" ]; then CUR_VERSION="unknown"; fi
log "开始更新：当前=$CUR_VERSION 目标=$TARGET"
if [ "$CUR_VERSION" = "$TARGET" ] && [ "${ANIME115_FORCE_UPDATE:-0}" != "1" ]; then
  log "当前已是 v$TARGET，无需更新；跳过下载、备份、替换与重建（数据目录不受影响）"
  python3 - "$UPDATE_DIR/status.json" "$REQUEST_ID" "$CUR_VERSION" "$TARGET" "$LOG" <<'PY' || true
import json, os, sys, time
p, rid, cur, target, logp = sys.argv[1:]
data = {
    "request_id": rid, "action": "update", "state": "success", "ok": True,
    "message": f"当前已是 v{cur}，无需更新", "error": "", "previous_version": cur,
    "current_version": cur, "target_version": target, "rolled_back": False, "skipped": True,
    "changed_files": 0, "skipped_files": 0, "finished_at": int(time.time()),
    "log_tail": open(logp, "r", errors="ignore").read()[-1800:],
}
tmp = p + ".tmp"
with open(tmp, "w", encoding="utf-8") as f: json.dump(data, f, ensure_ascii=False, indent=2)
os.replace(tmp, p)
PY
  exit 0
fi

# 1) 备份当前部署
mkdir -p "$BACKUP_DIR"
cp -a "$COMPOSE_FILE" "$BACKUP_DIR/compose.bak" 2>/dev/null || true
tar czf "$BACKUP_DIR/app.tgz" -C "$(dirname "$APP_DIR")" "$(basename "$APP_DIR")"
if [ -d "$WEB_HOST_DIR/app" ]; then
  tar czf "$BACKUP_DIR/web-app.tgz" -C "$WEB_HOST_DIR" app
fi
if [ -n "$COLLECTOR_DIR" ] && [ -d "$COLLECTOR_DIR" ]; then
  (cd "$COLLECTOR_DIR" && tar czf "$BACKUP_DIR/collector.tgz" collector_v3.py naming.py net.py seed 2>/dev/null || true)
fi
IMAGE_REF="$(docker inspect -f '{{.Config.Image}}' "$CONTAINER" 2>/dev/null || true)"
if [ -z "$IMAGE_REF" ]; then
  IMAGE_REF="$(docker compose -f "$COMPOSE_FILE" config --images 2>/dev/null | head -1 || true)"
fi
if [ -n "$IMAGE_REF" ]; then
  docker tag "$IMAGE_REF" "anime115-web:backup-$STAMP" || true
fi
cat > "$BACKUP_DIR/manifest.env" <<EOF
CUR_VERSION=$CUR_VERSION
IMAGE_REF=$IMAGE_REF
STAMP=$STAMP
TARGET=$TARGET
APP_DIR=$APP_DIR
WEB_HOST_DIR=$WEB_HOST_DIR
COLLECTOR_DIR=$COLLECTOR_DIR
COMPOSE_FILE=$COMPOSE_FILE
EOF
log "已备份当前版本到 $BACKUP_DIR（镜像 $IMAGE_REF）"

# 2) 下载并校验目标版本发布包
STAGE="$(mktemp -d /tmp/anime115-update.XXXXXX)"
cleanup_stage() { rm -rf "$STAGE"; }
trap cleanup_stage EXIT
PKG="$STAGE/pkg.tar.gz"
if [ -n "${ANIME115_RELEASE_FILE:-}" ] && [ -f "${ANIME115_RELEASE_FILE:-}" ]; then
  cp -a "$ANIME115_RELEASE_FILE" "$PKG"
  log "使用本地发布包：$ANIME115_RELEASE_FILE"
else
  ASSET_URL="https://github.com/$REPO/releases/download/v$TARGET/anime115-$TARGET.tar.gz"
  log "下载发布包：$ASSET_URL"
  if ! download_url "$ASSET_URL" "$PKG"; then
    SRC_URL="https://github.com/$REPO/archive/refs/tags/v$TARGET.tar.gz"
    log "Release 附件不可用，尝试源码包：$SRC_URL"
    download_url "$SRC_URL" "$PKG"
  fi
fi
tar xzf "$PKG" -C "$STAGE"
SRC="$(find "$STAGE" -maxdepth 4 -type f -path '*/server/anime115/__init__.py' | head -1 | xargs -r dirname | xargs -r dirname | xargs -r dirname)"
if [ -z "$SRC" ] || [ ! -f "$SRC/server/anime115/__init__.py" ]; then
  log "发布包结构无效"
  fail_status "发布包结构无效" "$CUR_VERSION" "$CUR_VERSION" false
  exit 1
fi
PKG_VER="$(python3 - "$SRC/server/anime115/__init__.py" <<'PY'
import re, sys
text = open(sys.argv[1], encoding="utf-8").read()
m = re.search(r'__version__\s*=\s*"([^"]+)"', text)
print(m.group(1) if m else "")
PY
)"
if [ "$PKG_VER" != "$TARGET" ]; then
  log "版本校验失败：包内=$PKG_VER 目标=$TARGET"
  fail_status "版本校验失败：包内 $PKG_VER != 目标 $TARGET" "$CUR_VERSION" "$CUR_VERSION" false
  exit 1
fi
if [ ! -d "$SRC/ab-ui/dist" ] && [ -f "$SRC/ab-ui/package.json" ] && command -v npm >/dev/null; then
  log "发布包无预构建前端，尝试 npm build"
  (cd "$SRC/ab-ui" && npm ci --no-audit --no-fund && npm run build) >>"$LOG" 2>&1
fi
if [ ! -f "$SRC/ab-ui/dist/index.html" ]; then
  log "发布包缺少前端构建产物 ab-ui/dist/index.html"
  fail_status "发布包缺少前端构建产物" "$CUR_VERSION" "$CUR_VERSION" false
  exit 1
fi

ROLLED=0
do_rollback() {
  [ "$ROLLED" = "1" ] && return 0
  ROLLED=1
  log "失败，开始自动回滚到 $CUR_VERSION"
  rm -rf "$APP_DIR"
  mkdir -p "$(dirname "$APP_DIR")"
  tar xzf "$BACKUP_DIR/app.tgz" -C "$(dirname "$APP_DIR")"
  if [ -f "$BACKUP_DIR/web-app.tgz" ]; then
    rm -rf "$WEB_HOST_DIR/app" "$WEB_HOST_DIR/app.restore"
    tar xzf "$BACKUP_DIR/web-app.tgz" -C "$WEB_HOST_DIR"
  fi
  if [ -f "$BACKUP_DIR/collector.tgz" ] && [ -n "$COLLECTOR_DIR" ]; then
    tar xzf "$BACKUP_DIR/collector.tgz" -C "$COLLECTOR_DIR" || true
    chown anime-collector:anime-collector "$COLLECTOR_DIR/collector_v3.py" "$COLLECTOR_DIR/naming.py" "$COLLECTOR_DIR/net.py" 2>/dev/null || true
  fi
  if [ -f "$BACKUP_DIR/compose.bak" ]; then cp -a "$BACKUP_DIR/compose.bak" "$COMPOSE_FILE"; fi
  if [ -n "$IMAGE_REF" ] && docker image inspect "anime115-web:backup-$STAMP" >/dev/null 2>&1; then
    docker tag "anime115-web:backup-$STAMP" "$IMAGE_REF" || true
  fi
  docker compose -f "$COMPOSE_FILE" up -d --no-deps --force-recreate web >>"$LOG" 2>&1 || true
  sleep 2
}
trap 'set +e; do_rollback; fail_status "更新失败，已回滚到上一版本" "$CUR_VERSION" "$CUR_VERSION" true; exit 1' ERR

# 3) 按哈希增量替换服务端源码 / 前端产物 / collector 源码（未变化文件不重写；数据目录完全不动）
log "同步服务端源码到 $APP_DIR（按文件哈希增量）"
read -r SERVER_CHANGED SERVER_UNCHANGED SERVER_REMOVED <<< "$(sync_tree_hashes "$SRC/server" "$APP_DIR")"
log "服务端：变更 $SERVER_CHANGED，未变 $SERVER_UNCHANGED，删除 $SERVER_REMOVED"
chmod -R u+rwX,go+rX "$APP_DIR" 2>/dev/null || true

log "同步前端产物到 $WEB_HOST_DIR/app（按文件哈希增量）"
read -r FRONT_CHANGED FRONT_UNCHANGED FRONT_REMOVED <<< "$(sync_tree_hashes "$SRC/ab-ui/dist" "$WEB_HOST_DIR/app")"
log "前端：变更 $FRONT_CHANGED，未变 $FRONT_UNCHANGED，删除 $FRONT_REMOVED"
chmod -R u+rwX,go+rX "$WEB_HOST_DIR/app" 2>/dev/null || true

COLLECTOR_CHANGED=0
COLLECTOR_UNCHANGED=0
if [ -n "$COLLECTOR_DIR" ] && [ -d "$COLLECTOR_DIR" ]; then
  log "检查 collector 源码变更到 $COLLECTOR_DIR"
  for f in collector_v3.py naming.py net.py; do
    if [ -f "$SRC/collector/$f" ]; then
      if [ -f "$COLLECTOR_DIR/$f" ] && cmp -s "$SRC/collector/$f" "$COLLECTOR_DIR/$f"; then
        COLLECTOR_UNCHANGED=$((COLLECTOR_UNCHANGED + 1))
      else
        install -m 0644 "$SRC/collector/$f" "$COLLECTOR_DIR/$f"
        COLLECTOR_CHANGED=$((COLLECTOR_CHANGED + 1))
      fi
    fi
  done
  if [ -f "$SRC/collector/seed/mapping.json.gz" ]; then
    mkdir -p "$COLLECTOR_DIR/seed"
    if [ -f "$COLLECTOR_DIR/seed/mapping.json.gz" ] && cmp -s "$SRC/collector/seed/mapping.json.gz" "$COLLECTOR_DIR/seed/mapping.json.gz"; then
      COLLECTOR_UNCHANGED=$((COLLECTOR_UNCHANGED + 1))
    else
      install -m 0644 "$SRC/collector/seed/mapping.json.gz" "$COLLECTOR_DIR/seed/mapping.json.gz"
      COLLECTOR_CHANGED=$((COLLECTOR_CHANGED + 1))
    fi
  fi
  chown anime-collector:anime-collector "$COLLECTOR_DIR/collector_v3.py" "$COLLECTOR_DIR/naming.py" "$COLLECTOR_DIR/net.py" 2>/dev/null || true
  chown anime-collector:anime-collector "$COLLECTOR_DIR/seed/mapping.json.gz" 2>/dev/null || true
  log "collector：变更 $COLLECTOR_CHANGED，未变 $COLLECTOR_UNCHANGED"
fi
TOTAL_CHANGED=$((SERVER_CHANGED + SERVER_REMOVED + FRONT_CHANGED + FRONT_REMOVED + COLLECTOR_CHANGED))
TOTAL_SKIPPED=$((SERVER_UNCHANGED + FRONT_UNCHANGED + COLLECTOR_UNCHANGED))

# 4) 仅按需构建/重启：仅前端变化时直接生效；仅 collector 变化时不重建/不重启 web
WEB_NEEDS_BUILD=0
if [ "$SERVER_CHANGED" -gt 0 ] || [ "$SERVER_REMOVED" -gt 0 ] || [ -z "$IMAGE_REF" ] || ! docker image inspect "$IMAGE_REF" >/dev/null 2>&1; then
  WEB_NEEDS_BUILD=1
fi
COMPOSE_HAS_COLLECTOR=0
if docker compose -f "$COMPOSE_FILE" config --services 2>/dev/null | grep -qx collector; then
  COMPOSE_HAS_COLLECTOR=1
fi
UP_SERVICES=()
if [ "$WEB_NEEDS_BUILD" = "1" ]; then
  log "服务端/依赖有变化，构建 web 镜像"
  docker compose -f "$COMPOSE_FILE" build web >>"$LOG" 2>&1
  UP_SERVICES+=(web)
else
  log "服务端文件未变化，跳过 web 镜像构建与重启"
fi
if [ "$COMPOSE_HAS_COLLECTOR" = "1" ] && [ "$COLLECTOR_CHANGED" -gt 0 ]; then
  log "collector 有变化，构建 collector 镜像"
  docker compose -f "$COMPOSE_FILE" build collector >>"$LOG" 2>&1 || true
  UP_SERVICES+=(collector)
fi
if [ "${#UP_SERVICES[@]}" -gt 0 ]; then
  docker compose -f "$COMPOSE_FILE" up -d --no-deps --force-recreate "${UP_SERVICES[@]}" >>"$LOG" 2>&1
fi
if [ "$COLLECTOR_CHANGED" -gt 0 ] && [ "$COMPOSE_HAS_COLLECTOR" = "0" ]; then
  if command -v systemctl >/dev/null 2>&1 && systemctl is-active --quiet anime115-collector.service 2>/dev/null; then
    log "重启宿主机 collector 服务"
    systemctl restart anime115-collector.service >>"$LOG" 2>&1 || true
  fi
fi
log "本次更新：替换/删除变更文件 $TOTAL_CHANGED 个，跳过未变化文件 $TOTAL_SKIPPED 个"

# 5) 健康检查（版本必须是目标版本，并确认前端入口可访问）
HEALTH_OK=0
for _ in $(seq 1 60); do
  if python3 - "$HEALTH_URL" "$TARGET" <<'PY'
import json, sys, urllib.request
try:
    data = json.load(urllib.request.urlopen(sys.argv[1], timeout=3))
    sys.exit(0 if data.get("ok") and str(data.get("version")) == sys.argv[2] else 1)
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
if [ "$HEALTH_OK" != "1" ]; then
  log "健康检查超时：期望版本 $TARGET"
  false
fi

trap - ERR
ROLLED=0
python3 - "$UPDATE_DIR/status.json" "$REQUEST_ID" "$CUR_VERSION" "$TARGET" "$BACKUP_DIR" "$LOG" "$TOTAL_CHANGED" "$TOTAL_SKIPPED" <<'PY'
import json, os, sys, time
p, rid, prev, cur, backup, logp, changed, skipped = sys.argv[1:]
data = {
    "request_id": rid, "action": "update", "state": "success", "ok": True,
    "message": f"已更新到 {cur}（替换 {changed} 个变更文件，跳过 {skipped} 个未变文件）", "error": "",
    "previous_version": prev, "current_version": cur, "target_version": cur, "backup_dir": backup,
    "rolled_back": False, "changed_files": int(changed), "skipped_files": int(skipped),
    "finished_at": int(time.time()),
    "log_tail": open(logp, "r", errors="ignore").read()[-1800:],
}
tmp = p + ".tmp"
with open(tmp, "w", encoding="utf-8") as f: json.dump(data, f, ensure_ascii=False, indent=2)
os.replace(tmp, p)
PY
python3 - "$UPDATE_DIR/helper.json" "$CUR_VERSION" "$TARGET" <<'PY'
import json, os, sys, time
p, prev, cur = sys.argv[1:]
try:
    d = json.load(open(p, encoding="utf-8"))
except Exception:
    d = {}
d.update({"installed": True, "updated_at": int(time.time()), "current_version": cur, "previous_version": prev})
tmp = p + ".tmp"
with open(tmp, "w", encoding="utf-8") as f: json.dump(d, f, ensure_ascii=False, indent=2)
os.chmod(tmp, 0o644)
os.replace(tmp, p)
PY
echo "$BACKUP_DIR" > "$UPDATE_DIR/last-backup"
# 只保留最近 5 份更新备份
ls -1dt "$BACKUP_ROOT"/update-* 2>/dev/null | tail -n +6 | xargs -r rm -rf
log "更新完成：$CUR_VERSION → $TARGET"