# 备份个人理财工作台运行时数据（基金工作台 / 个股观察台 / 每日市场快照 / .env）
# 用法：pwsh -File scripts/backup_data.ps1 [-Keep 14] [-Quiet]
# 输出：backups\data-YYYYMMDD-HHMMSS.zip，保留最近 -Keep 份（默认 14）
param(
    [int]$Keep = 14,
    [switch]$Quiet
)
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent (Split-Path -Parent $MyInvocation.MyCommand.Path)
$backupDir = Join-Path $root 'backups'
if (-not (Test-Path $backupDir)) { New-Item -ItemType Directory -Path $backupDir | Out-Null }

$targets = @(
    (Join-Path $root 'data\fund_desk'),
    (Join-Path $root 'data\stock_desk'),
    (Join-Path $root 'data\market_daily'),
    (Join-Path $root '.env')
)
$existing = $targets | Where-Object { Test-Path $_ }
if (-not $existing) { Write-Host '没有可备份的数据目录'; exit 0 }

$stamp = Get-Date -Format 'yyyyMMdd-HHmmss'
$zip = Join-Path $backupDir "data-$stamp.zip"
$stage = Join-Path $env:TEMP "tsp-backup-$stamp"
if (Test-Path $stage) { Remove-Item $stage -Recurse -Force }
New-Item -ItemType Directory -Path $stage | Out-Null
foreach ($t in $existing) {
    $name = Split-Path -Leaf $t
    if (Test-Path $t -PathType Container) {
        Copy-Item -Path $t -Destination (Join-Path $stage $name) -Recurse -Force
    } else {
        Copy-Item -Path $t -Destination (Join-Path $stage $name) -Force
    }
}
Compress-Archive -Path (Join-Path $stage '*') -DestinationPath $zip -Force
Remove-Item $stage -Recurse -Force -ErrorAction SilentlyContinue

# 清理旧备份，保留最近 $Keep 份
$olds = Get-ChildItem $backupDir -Filter 'data-*.zip' | Sort-Object LastWriteTime -Descending | Select-Object -Skip $Keep
foreach ($o in $olds) { Remove-Item $o.FullName -Force -ErrorAction SilentlyContinue }

$size = [Math]::Round((Get-Item $zip).Length / 1KB, 1)
if (-not $Quiet) { Write-Host "已备份：$zip（$size KB，保留最近 $Keep 份）" }