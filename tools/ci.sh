#!/usr/bin/env bash
# anime115 发布门禁：后端单测 → 前端类型检查与构建 → 真实环境 E2E + 视觉回归
# 用法：ANIME115_TEST_USER=... ANIME115_TEST_PASS=... bash tools/ci.sh
#       ANIME115_SKIP_E2E=1 bash tools/ci.sh  # 仅本地静态门禁
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"

echo "== 1/3 后端 pytest =="
(cd "$ROOT/server" && python3 -m pytest tests -q)

echo "== 2/3 前端 tsc + build =="
(cd "$ROOT/ab-ui" && npm ci && npm run build)

if [[ "${ANIME115_SKIP_E2E:-0}" == "1" ]]; then
  echo "== 3/3 已跳过真实环境 E2E（ANIME115_SKIP_E2E=1） =="
  exit 0
fi
echo "== 3/3 Playwright E2E + 视觉回归 =="
(cd "$ROOT/ab-ui" && npm run test:e2e)