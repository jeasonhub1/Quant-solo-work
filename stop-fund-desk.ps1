# 停止 Tick Stock Panel 后端（释放端口 3018）
# 用法：pwsh -File stop-fund-desk.ps1 [-Port 3018]
param([int]$Port = 3018)
$conns = Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue
if (-not $conns) { Write-Host "端口 $Port 当前没有监听进程"; exit 0 }
$pids = $conns | Select-Object -ExpandProperty OwningProcess -Unique
foreach ($procId in $pids) {
    try {
        $p = Get-Process -Id $procId -ErrorAction Stop
        Write-Host "停止进程 $($p.ProcessName) (PID $procId)"
        Stop-Process -Id $procId -Force
    } catch {
        Write-Host "无法停止 PID ${procId}：$($_.Exception.Message)"
    }
}
Start-Sleep -Seconds 2
if (Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue) { Write-Host "端口 $Port 仍被占用"; exit 1 }
Write-Host "已停止（端口 $Port 已释放）"