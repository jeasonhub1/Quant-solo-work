---
name: daily-rebalance
description: 每日基金调仓投研流程（Tick Stock Panel 基金工作台）。四个角色（市场研判 / 基金诊断 / 调仓策略 / 风控复核）依次读取基金工作台数据包、把结论写回基金工作台。用户说“跑今天的调仓研究”“生成今日调仓建议”“复盘我的基金”时使用。
---

# 每日基金调仓投研（Tick Stock Panel · 基金工作台）

本技能把 dsh 会话变成一条可复现的每日投研流水线，所有事实来自本机 Tick Stock Panel（TSP）的「基金工作台」扩展，不靠模型记忆。

## 前置

- TSP 已启动：`http://127.0.0.1:3018`（源码模式启动见 `D:\个人理财工作台\tick-stock-panel\dsh\README.md`）
- 统一入口脚本：`D:\个人理财工作台\tick-stock-panel\dsh\fd.ps1`（自动用 .env 里的 AUTH_PASSWORD 登录，无需手动处理 Cookie）
- 数据包：`pwsh -NoProfile -File "D:\个人理财工作台\tick-stock-panel\dsh\fd.ps1" export`
- 写回：`pwsh -NoProfile -File "D:\个人理财工作台\tick-stock-panel\dsh\fd.ps1" advice -Agent <名> -Role <角色> -Title <标题> -ContentFile <md文件> -Date <数据包 date>`

## 取数示例

```powershell
$json = & pwsh -NoProfile -File "D:\个人理财工作台\tick-stock-panel\dsh\fd.ps1" export | Out-String
$d = $json | ConvertFrom-Json
$d.date
$d.summary | ConvertTo-Json
$d.indices | Select-Object name,price,pct,amount_wan | Format-Table
$d.holdings | Select-Object code,name,price,price_date,price_pct,market_value,pnl,pnl_pct,weight | Format-Table
$d.recent_index_closes | ConvertTo-Json -Depth 4
$d.recent_advices  | Select-Object agent,role,title,date | Format-Table
```

## 写回示例

```powershell
$md = @"
## 今日结论
- 持有观望
- 依据：……
以上仅供参考，不构成投资建议。
"@
$f = Join-Path $env:TEMP 'advice.md'
Set-Content -LiteralPath $f -Value $md -Encoding UTF8
& pwsh -NoProfile -File "D:\个人理财工作台\tick-stock-panel\dsh\fd.ps1" advice -Agent '调仓策略Agent' -Role '调仓策略' -Title '今日结论：持有观望' -ContentFile $f -Date $d.date
```

`fd.ps1 advice` 会自动删除同一 Agent、同一角色当天的旧条目再写入，保证每个角色每天只有一条。

## 流程（按顺序，后一个角色必须读前一个角色今天写回的结论）

1. **市场研判**：看 `indices`（8 个 A 股指数当日涨跌、成交额）与 `recent_index_closes`（最近存档日的指数收盘），给出大盘温度、风格强弱、成交额变化、对持仓的含义。
2. **基金诊断**：看 `holdings` 与 `summary`，逐只点评当日涨跌、净值日期、盈亏、仓位；算前三大持仓集中度；标出 `missing_price` 里的数据缺失基金。
3. **调仓策略**：汇总前两步，给出四选一结论（持有观望 / 小幅加仓 / 小幅减仓 / 结构调整）；如需动作，列 1–3 条，写清代码、方向、幅度区间（占该基金持仓 % 或占组合 %，不给精确金额）、依据、执行时点（场外基金 T 日 15:00 前按当日净值、之后顺延；QDII 到账更慢）。
4. **风控复核**：只挑错，对第 3 步逐条判 通过 / 存疑 / 驳回，检查追涨杀跌、集中度、数字是否与数据包一致、是否忽略交易约束、是否有绝对化表述。

## 硬规则

- 只用数据包里出现的数字。缺失就写 `数据缺失`，绝不编造行情、净值、基金公告或费率。
- 不承诺收益，不给出精确到元的买入金额，不推荐数据包之外的新基金。
- 每条建议结尾都要有：`以上仅供参考，不构成投资建议。`
- 写回时 `role` 只能是：`市场研判`、`基金诊断`、`调仓策略`、`风控复核`；`date` 用数据包里的 `date`。
- 收盘后如需固化当日数据，执行 `fd.ps1 snapshot` 存档快照，再跑上面的流程。
