# 启动 Tick Stock Panel（含「基金工作台」「个股观察台」「每日市场快照」扩展）
# 用法（任一）：
#   pwsh -File start-fund-desk.ps1
#   pwsh -File start-fund-desk.ps1 -Background   # 后台启动（不占当前终端，日志写 backend\uvicorn_*.log）
#   pwsh -File start-fund-desk.ps1 -NoBrowser    # 不自动打开浏览器
# 行为：端口 3018 已监听则提示并直接打开浏览器；否则先执行一次数据备份，再启动后端并等待健康检查通过。
param(
    [switch]$Background,
    [switch]$NoBrowser,
    [int]$Port = 3018
)
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
$backend = Join-Path $root 'backend'
$py = Join-Path $backend '.venv\Scripts\python.exe'
$url = "http://127.0.0.1:$Port"

function Test-Listening {
    $c = Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue
    return [bool]$c
}
function Wait-Health([int]$Seconds) {
    $deadline = (Get-Date).AddSeconds($Seconds)
    while ((Get-Date) -lt $deadline) {
        try {
            $r = Invoke-WebRequest "$url/api/health" -TimeoutSec 3 -UseBasicParsing
            if ($r.StatusCode -eq 200) { return $true }
        } catch { }
        Start-Sleep -Seconds 1
    }
    return $false
}

if (Test-Listening) {
    Write-Host "后端已在运行：$url"
} else {
    if (-not (Test-Path $py)) { Write-Host '未找到 backend\.venv，请先在 backend 目录执行 uv sync --frozen'; exit 1 }
    if (-not (Test-Path (Join-Path $root 'frontend\dist\index.html'))) {
        Write-Host '提示：frontend\dist 不存在，前端页面将不可用；请先在 frontend 目录执行 pnpm install 与 pnpm build'
    }
    # 启动前备份一次数据（fund_desk / stock_desk / market_daily / .env），失败不阻塞启动
    $backup = Join-Path $root 'scripts\backup_data.ps1'
    if (Test-Path $backup) {
        try { & $backup -Quiet } catch { Write-Host "数据备份失败（不影响启动）：$($_.Exception.Message)" }
    }
    Write-Host "登录密码见 .env 的 AUTH_PASSWORD（默认 tsp-local-2026）；访问 $url"
    if ($Background) {
        $out = Join-Path $backend 'uvicorn_out.log'
        $err = Join-Path $backend 'uvicorn_err.log'
        Start-Process -FilePath $py -ArgumentList '-m', 'uvicorn', 'app.main:app', '--host', '127.0.0.1', '--port', "$Port" `
            -WorkingDirectory $backend -RedirectStandardOutput $out -RedirectStandardError $err -WindowStyle Hidden
        if (Wait-Health 45) { Write-Host "后端已就绪：$url（日志：$out / $err）" } else { Write-Host "后端 45 秒内未就绪，请查看 $err"; exit 1 }
    } else {
        Write-Host '按 Ctrl+C 停止后端…'
        Set-Location $backend
        & $py -m uvicorn app.main:app --host 127.0.0.1 --port $Port
    }
}
if (-not $NoBrowser) {
    try { Start-Process $url } catch { }
}