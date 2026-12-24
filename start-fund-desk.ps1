# 启动 Tick Stock Panel（含「基金工作台」扩展）— 后端 :3018 同时托管前端 dist
# 用法：右键“使用 PowerShell 运行”，或在终端执行  pwsh -File start-fund-desk.ps1
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
$backend = Join-Path $root 'backend'
$py = Join-Path $backend '.venv\Scripts\python.exe'
if (-not (Test-Path $py)) { Write-Host '未找到 backend\.venv，请先在 backend 目录执行 uv sync --frozen'; exit 1 }
if (-not (Test-Path (Join-Path $root 'frontend\dist\index.html'))) { Write-Host '提示：frontend\dist 不存在，前端页面将不可用；请先在 frontend 目录执行 pnpm install 与 pnpm build' }
Set-Location $backend
Write-Host '打开浏览器访问 http://127.0.0.1:3018 ，登录密码见 .env 的 AUTH_PASSWORD（默认 tsp-local-2026）'
& $py -m uvicorn app.main:app --host 127.0.0.1 --port 3018
