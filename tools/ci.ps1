# anime115 发布门禁（Windows / PowerShell 本地版）
# 用法：
#   $env:ANIME115_TEST_USER='admin'; $env:ANIME115_TEST_PASS='...'; .\tools\ci.ps1
#   $env:ANIME115_SKIP_E2E='1'; .\tools\ci.ps1
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot

Write-Host '== 1/3 后端 pytest =='
$py = if ($env:ANIME115_PYTHON) { $env:ANIME115_PYTHON } else { 'python' }
Push-Location "$root\server"
try { & $py -m pytest tests -q; if ($LASTEXITCODE -ne 0) { throw 'pytest failed' } } finally { Pop-Location }

Write-Host '== 2/3 前端 tsc + build =='
Push-Location "$root\ab-ui"
try { npm run build; if ($LASTEXITCODE -ne 0) { throw 'build failed' } } finally { Pop-Location }

if ($env:ANIME115_SKIP_E2E -eq '1') {
  Write-Host '== 3/3 已跳过真实环境 E2E（ANIME115_SKIP_E2E=1） =='
  exit 0
}
Write-Host '== 3/3 Playwright E2E + 视觉回归 =='
Push-Location "$root\ab-ui"
try { npm run test:e2e; if ($LASTEXITCODE -ne 0) { throw 'e2e failed' } } finally { Pop-Location }