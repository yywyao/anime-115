#!/usr/bin/env bash
# anime115 无人值守升级脚本（可选）：备份 → 更新代码 → 构建启动 → 健康检查 → 失败回滚
# 用法：
#   ./deploy/update.sh --dry-run     # 只检查分支/远端与命令，不修改任何东西
#   ./deploy/update.sh               # 备份后升级当前 git 仓库上游分支
# 环境变量：ANIME115_DEPLOY_DIR（默认 deploy 目录所在仓库根目录）
set -euo pipefail

ROOT="${ANIME115_DEPLOY_DIR:-$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)}"
COMPOSE_FILE="${ANIME115_COMPOSE_FILE:-$ROOT/deploy/compose.example.yaml}"
BACKUP_BASE="${ANIME115_BACKUP_DIR:-/var/backups/anime115}"
WEB_DIR="${ANIME115_WEB_HOST_DIR:-/data/web}"
BACKUP_SCRIPT="${ANIME115_BACKUP_SCRIPT:-}"
STAMP="$(date +%Y%m%d-%H%M%S)"
DRY_RUN=0
[ "${1:-}" = "--dry-run" ] && DRY_RUN=1

log() { printf '[update %s] %s\n' "$(date +%H:%M:%S)" "$*"; }
run() { if [ "$DRY_RUN" = "1" ]; then echo "+ $*"; else "$@"; fi; }

log "repo=$ROOT compose=$COMPOSE_FILE dry_run=$DRY_RUN"
command -v git >/dev/null || { echo "git 未安装" >&2; exit 1; }
command -v docker >/dev/null || { echo "docker 未安装" >&2; exit 1; }
[ -f "$COMPOSE_FILE" ] || { echo "找不到 compose 文件: $COMPOSE_FILE" >&2; exit 1; }
if [ -d "$ROOT/.git" ]; then
  log "当前提交：$(git -C "$ROOT" rev-parse --short HEAD)"
  run git -C "$ROOT" fetch --all --prune
else
  log "非 git 仓库，仅执行备份/重建（跳过 git pull）"
fi

BACKUP_DIR="$BACKUP_BASE/update-$STAMP"
if [ "$DRY_RUN" = "0" ]; then
  mkdir -p "$BACKUP_DIR"
  if [ -n "$BACKUP_SCRIPT" ] && [ -x "$BACKUP_SCRIPT" ]; then
    "$BACKUP_SCRIPT" || true
  fi
  cp -a "$COMPOSE_FILE" "$BACKUP_DIR/compose.bak" 2>/dev/null || true
  if [ -d "$WEB_DIR/app" ]; then
    tar czf "$BACKUP_DIR/web-app.tgz" -C "$WEB_DIR" app
  fi
  log "已备份到 $BACKUP_DIR"
fi

rollback() {
  log "升级失败，开始回滚" >&2
  if [ -d "$BACKUP_DIR" ]; then
    if [ -f "$BACKUP_DIR/compose.bak" ]; then cp -a "$BACKUP_DIR/compose.bak" "$COMPOSE_FILE"; fi
    if [ -f "$BACKUP_DIR/web-app.tgz" ]; then
      rm -rf "$WEB_DIR/app.tmp" && mkdir -p "$WEB_DIR/app.tmp"
      tar xzf "$BACKUP_DIR/web-app.tgz" -C "$WEB_DIR/app.tmp" --strip-components=1 || true
      if [ -f "$WEB_DIR/app.tmp/index.html" ]; then
        rm -rf "$WEB_DIR/app" && mv "$WEB_DIR/app.tmp" "$WEB_DIR/app"
      fi
    fi
    docker compose -f "$COMPOSE_FILE" up -d --force-recreate --no-build 2>/dev/null || true
  fi
  exit 1
}
trap 'rollback' ERR

if [ -d "$ROOT/.git" ] && [ "$DRY_RUN" = "0" ]; then
  git -C "$ROOT" pull --ff-only
  log "更新到：$(git -C "$ROOT" rev-parse --short HEAD)"
fi
if [ -f "$ROOT/ab-ui/package.json" ]; then
  if [ "$DRY_RUN" = "1" ]; then
    log "dry-run：跳过 npm build / docker compose build / up / healthz"
    exit 0
  fi
  (cd "$ROOT/ab-ui" && npm ci --no-audit --no-fund && npm run build)
  mkdir -p "$ROOT/deploy/web"
  rm -rf "$ROOT/deploy/web"/* && cp -a "$ROOT/ab-ui/dist/." "$ROOT/deploy/web/"
fi
run docker compose -f "$COMPOSE_FILE" build
run docker compose -f "$COMPOSE_FILE" up -d --remove-orphans
if [ "$DRY_RUN" = "0" ]; then
  for _ in $(seq 1 20); do
    if curl -fsS http://127.0.0.1:7897/healthz >/dev/null 2>&1; then
      log "健康检查通过"
      trap - ERR
      exit 0
    fi
    sleep 3
  done
  echo "健康检查超时" >&2
  false
fi