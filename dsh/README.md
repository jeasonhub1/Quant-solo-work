# 基金工作台 × dsh 投研 Agent

本目录把之前 FundDesk 的 dsh 资产迁到了 Tick Stock Panel（TSP）的「基金工作台」扩展上。

## 文件

| 文件 | 作用 |
| --- | --- |
| `fd.ps1` | 命令行助手：`export` 取数据包 / `advice` 写回建议（自动去重）/ `advices` 查建议 / `snapshot` 存档快照 |
| `agents.patch.yml` | 4 个 dsh Agent 预设（市场研判 / 基金诊断 / 调仓策略 / 风控复核），追加到 `~/.dsh/profiles/web/cordis.patch.yml` |
| `SKILL.md` | 每日调仓投研技能说明，放到项目的 `.dsh/skills/daily-rebalance/SKILL.md` |

## 1. 启动 TSP

```powershell
# 后端（:3018）
cd D:\个人理财工作台\tick-stock-panel\backend
.\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 3018
```

前端两种方式任选：
- 生产：`cd frontend; pnpm build` 后由后端 :3018 提供页面（若后端未自动托管 dist，则用下面的 dev 方式）
- 开发：`cd frontend; pnpm dev`，浏览器开 http://localhost:3011

默认登录密码：`tsp-local-2026`（见 `tick-stock-panel\.env` 的 `AUTH_PASSWORD`，建议自行修改；改后设置环境变量 `TSP_AUTH_PASSWORD` 供 `fd.ps1` 使用）。

## 2. 合并 dsh 预设（先备份，不覆盖已有 pm/dev/ui/qa）

```powershell
$profile = "$env:USERPROFILE\.dsh\profiles\web\cordis.patch.yml"
Copy-Item $profile "$profile.bak-$(Get-Date -Format yyyyMMdd-HHmmss)"
Get-Content 'D:\个人理财工作台\tick-stock-panel\dsh\agents.patch.yml' -Raw -Encoding UTF8 | Add-Content -LiteralPath $profile -Encoding UTF8
```

> 注意：`agents.patch.yml` 顶层是 `- insert:`，只能整体追加一次；重复追加会出现重复预设。

## 3. 安装技能

```powershell
New-Item -ItemType Directory -Force 'D:\个人理财工作台\tick-stock-panel\.dsh\skills\daily-rebalance' | Out-Null
Copy-Item 'D:\个人理财工作台\tick-stock-panel\dsh\SKILL.md' 'D:\个人理财工作台\tick-stock-panel\.dsh\skills\daily-rebalance\SKILL.md' -Force
```

## 4. 每天怎么用

1. 收盘后（或晚上净值更新后）打开基金工作台，点「存档今日快照」。
2. 在 TSP 工作目录下起 dsh 会话，依次让 4 个预设干活：市场研判 → 基金诊断 → 调仓策略 → 风控复核；或直接说「跑今天的调仓研究」触发 `daily-rebalance` 技能。
3. 回到基金工作台「今日调仓建议」查看结论；所有建议存于 `tick-stock-panel\data\fund_desk\advices.json`。
