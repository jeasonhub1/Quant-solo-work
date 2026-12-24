#requires -Version 5.1
<#
基金工作台（Tick Stock Panel 扩展）的命令行助手 —— 供 dsh 投研 Agent 取数与写回使用。

用法：
  pwsh -File dsh\fd.ps1 export                                   # 取得今日完整数据包（JSON）
  pwsh -File dsh\fd.ps1 advices -Date 2026-12-24                 # 查看某日（缺省今日）已有建议
  pwsh -File dsh\fd.ps1 advice -Agent '调仓策略Agent' -Role '调仓策略' -Title '结论' -ContentFile .\a.md -Date 2026-12-24
  pwsh -File dsh\fd.ps1 snapshot                                 # 收盘后存档当日快照

鉴权：脚本每次用 TSP 登录接口换取会话 Cookie；密码默认 tsp-local-2026（与 tick-stock-panel\.env 的 AUTH_PASSWORD 一致），
     可用环境变量 TSP_AUTH_PASSWORD 覆盖，服务地址可用 FUNDDESK_BASE 覆盖。
#>
param(
  [Parameter(Mandatory = $true)]
  [ValidateSet('export', 'advices', 'advice', 'delete-advice', 'snapshot')]
  [string]$Action,
  [string]$Agent = '',
  [string]$Role = '',
  [string]$Title = '',
  [string]$Content = '',
  [string]$ContentFile = '',
  [string]$Date = '',
  [int]$Id = 0
)

$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [Text.Encoding]::UTF8

$Base = if ($env:FUNDDESK_BASE) { $env:FUNDDESK_BASE.TrimEnd('/') } else { 'http://127.0.0.1:3018' }
$Pass = if ($env:TSP_AUTH_PASSWORD) { $env:TSP_AUTH_PASSWORD } else { 'tsp-local-2026' }
$Prefix = "$Base/api/custom/fund-desk"

$session = New-Object Microsoft.PowerShell.Commands.WebRequestSession
$loginBody = [Text.Encoding]::UTF8.GetBytes((@{ password = $Pass } | ConvertTo-Json -Compress))
Invoke-RestMethod -Method Post -Uri "$Base/api/auth/login" -ContentType 'application/json; charset=utf-8' -Body $loginBody -WebSession $session | Out-Null

function Invoke-Fd {
  param([string]$Method, [string]$Path, [object]$Payload = $null)
  $req = @{ Method = $Method; Uri = "$Prefix$Path"; WebSession = $session; TimeoutSec = 180 }
  if ($null -ne $Payload) {
    $json = $Payload | ConvertTo-Json -Depth 6 -Compress
    $req.Body = [Text.Encoding]::UTF8.GetBytes($json)
    $req.ContentType = 'application/json; charset=utf-8'
  }
  Invoke-RestMethod @req
}

switch ($Action) {
  'export' {
    (Invoke-Fd 'GET' '/export/daily') | ConvertTo-Json -Depth 10
  }
  'advices' {
    $q = if ($Date) { "?limit=50&date=$Date" } else { '?limit=50' }
    (Invoke-Fd 'GET' "/advices$q") | ConvertTo-Json -Depth 8
  }
  'snapshot' {
    (Invoke-Fd 'POST' '/snapshot' @{}) | ConvertTo-Json -Depth 6
  }
  'delete-advice' {
    if ($Id -le 0) { throw 'delete-advice 需要 -Id' }
    (Invoke-Fd 'POST' '/advices/delete' @{ id = $Id }) | ConvertTo-Json -Depth 4
  }
  'advice' {
    if (-not $Agent -or -not $Role -or -not $Title) { throw 'advice 需要 -Agent -Role -Title' }
    if ($ContentFile) { $Content = Get-Content -LiteralPath $ContentFile -Raw -Encoding UTF8 }
    if (-not $Content) { throw 'advice 需要 -Content 或 -ContentFile' }
    $today = if ($Date) { $Date } else { (Get-Date).ToString('yyyy-MM-dd') }
    # 同一角色当天只保留一条：先删旧再写新
    $existing = (Invoke-Fd 'GET' "/advices?limit=50&date=$today").items
    foreach ($it in @($existing)) {
      if ($it -and $it.agent -eq $Agent -and $it.role -eq $Role) {
        Invoke-Fd 'POST' '/advices/delete' @{ id = $it.id } | Out-Null
      }
    }
    $saved = Invoke-Fd 'POST' '/advices' @{ agent = $Agent; role = $Role; title = $Title; content = $Content; date = $today }
    @{ ok = $true; id = $saved.id; agent = $Agent; role = $Role; date = $today } | ConvertTo-Json -Compress
  }
}