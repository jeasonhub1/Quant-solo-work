# 基金工作台 FundDesk（Tick Stock Panel 扩展）

在开源项目 [tick-stock-panel](https://github.com/shy3130/tick-stock-panel)（MIT）之上，通过其官方扩展机制新增的「基金工作台」模块：

- 关注基金的自选、净值走势、成本/份额/浮动盈亏、每日快照归档
- 场外基金 → 对应场内 ETF 的自动映射与日 K 线（蜡烛图 + MA5/10/20 + 成交量，前复权；支持手动指定/恢复自动）
- 观察仓：自选基金可勾选「观察仓」，单列在篮子表且不参与六篮子目标偏离
- 「我的策略」：页面里编辑保存（`data/fund_desk/strategy.md`），自动注入 dsh 事实包 `strategy` 字段与专家分析
- A 股 8 大指数实时行情（腾讯）与基金净值/估值（东方财富）
- 六篮子配置 vs 目标方案（N1）的偏离对照，含现金口径
- 五位投研专家（市场研判 / 技术分析 / 基金诊断 / 调仓策略 / 风控复核）：技术分析专家基于每只场外基金对应的场内 ETF 日K计算均线/MACD/RSI14/量比/20日区间位置/支撑压力位并给出技术面解读，结果注入 dsh 事实包 `etf_tech` 并写回「今日调仓建议」
- 真实账本导入脚本（来源于个人旧账本格式，字段见脚本说明）

> 所有内容仅供研究与记录，不构成投资建议；系统只做分析研判，不下单、不执行资金操作。

## 文件一览

| 路径 | 作用 |
| --- | --- |
| `backend/app/custom/fund_desk.py` | 后端扩展：`/api/custom/fund-desk/*`（自选基金、指数、快照、建议、数据导出、篮子对比） |
| `backend/app/custom/fund_desk_dsh.py` | dsh 内核驱动：`/dsh/status`、`/dsh/run`，调用官方 `@deepseek-ai/dsh` headless + MCP 专家 |
| `backend/dsh_bridge/fund_experts.py` | 5 位投研专家，各自作为 MCP stdio server 由 dsh 调度 |
| `backend/scripts/import_market_app_ledger.py` | 把旧账本 JSON 导入基金工作台（生成 `funds.json` 与 `profile.json`） |
| `frontend/src/custom/fund-desk/` | 前端扩展：导航「基金工作台」，路由 `/fund-desk` |
| `backend/app/custom/stock_desk.py` | 个股观察台后端：`/api/custom/stock-desk/*`（观察股、实时行情+日K技术指标、dsh 逐股分析、每日定时） |
| `frontend/src/custom/stock-desk/` | 个股观察台前端：导航「个股观察台」，路由 `/stock-desk` |
| `backend/app/custom/market_data.py` | 公共行情数据层：腾讯实时行情、日K三源兜底（东财→腾讯→新浪）、新浪全市场广度、数据源健康状态 |
| `backend/app/custom/market_desk.py` | 每日市场快照：`/api/custom/market-desk/*`、`/api/custom/market-data/health`，落盘 `data/market_daily/YYYY-MM-DD.json` |
| `dsh/`、`.dsh/skills/daily-rebalance/` | dsh 命令行助手、Agent 预设与「每日调仓」技能说明 |
| `start-fund-desk.ps1` / `stop-fund-desk.ps1` | Windows 一键启动（自动备份、端口检查、`-Background` 后台、`-NoBrowser`）/ 停止脚本 |
| `scripts/backup_data.ps1` | 数据备份：`backups/data-时间戳.zip`（fund_desk、stock_desk、market_daily、.env），保留最近 14 份 |

## 启用方式

1. 按上游 README 安装依赖并启动 Tick Stock Panel（后端默认 `:3018`）。
2. 在 TSP 根目录执行前端构建：`cd frontend && pnpm build`（后端会自动托管 `frontend/dist`）。
3. 打开界面侧栏「基金工作台」（`/fund-desk`），添加自选基金；点「存档今日快照」落盘当日指数与净值。
4. 使用 dsh 内核（可选）：需要本机可用的 Node（v22.23+）与 `@deepseek-ai/dsh`（如 `dsh-runtime/` 或全局安装），并配置 `DEEPSEEK_API_KEY`（`~/.dsh/.credentials.yaml` 或环境变量）。可用环境变量 `DSH_BIN` / `DSH_NODE` 指定路径。

## 数据与目录

运行时数据全部写入 `data/fund_desk/`（已被 `.gitignore` 忽略，不入库）：

- `funds.json`：自选基金（含 `basket` 篮子字段、`watch` 观察仓标记）
- `profile.json`：现金、目标配比方案、规则、过期纪律等（可选；没有则按纯持仓口径计算）
- `strategy.md`：我的投资策略（用户在页面编辑保存；不存在时返回按 profile 生成的默认初稿）
- `etf_map.json`：场外基金 → 场内参考 ETF 映射（`source=auto/manual/none`）
- `etf_universe.json`：场内 ETF 名录缓存（东财 `fundcode_search.js`，7 天刷新）
- `nav_history/`：本地净值历史缓存
- `snapshots.json`：每日快照
- `advices.json`、`dsh_runs.json`：调仓建议与 dsh 内核运行记录

`dsh_home/` 是本机 dsh 会话与任务文本目录，同样不入库。

### 个股观察台 StockDesk

「个股观察台」（`/stock-desk`）用于观察几只个股并每天逐股给出分析：观察股实时行情（腾讯）+ 日 K 前复权 120 根实时计算的技术指标（均线排列、RSI14、MACD、量比、近 5/20/60 日涨跌、20 日低高点与位置），并经 dsh 内核（headless profile，与基金工作台同一套 `@deepseek-ai/dsh` 与 Key）按批（每批 ≤4 只）分析，输出按 `【代码 名称】` 拆分，每只股票独立成段：`结论（偏强观察/中性观察/偏弱回避）`、`技术面`、`关键位与情景`、`风险与观察点`。支持工作日定时自动分析（默认 15:10，每天只自动跑一次，依赖本服务运行）。

运行时数据写入 `data/stock_desk/`（不入库）：

- `stocks.json`：观察股列表（`code/name/note/created_at`）
- `analyses.json`：逐股分析记录（`id/date/code/name/content/created_at/run_id/model`）
- `config.json`：自动分析设置（`auto_enabled/auto_time/last_auto_date`）
- `runs.json`：分析任务运行记录

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/api/custom/stock-desk/health` | 健康检查 |
| GET | `/api/custom/stock-desk/stocks` | 观察股列表 + 实时行情 + 技术指标 + 最新分析日期 |
| POST | `/api/custom/stock-desk/stocks` | 添加/更新观察股 `{code, note}`（名称自动取自行情） |
| POST | `/api/custom/stock-desk/stocks/delete` | 移除观察股 `{code}`（历史分析保留） |
| POST | `/api/custom/stock-desk/analyze` | 启动逐股分析 `{codes?}`，异步返回 `job_id` |
| GET | `/api/custom/stock-desk/analyze/{job_id}` | 轮询进度 `stage/status` 与结果 `results[{code,name,id,content}]` |
| GET | `/api/custom/stock-desk/analyses?code=&date=&limit=` | 历史逐股分析查询 |
| POST | `/api/custom/stock-desk/analyses/delete` | 删除一条分析 `{id}` |
| GET/POST | `/api/custom/stock-desk/config` | 读取/保存自动分析设置 `{auto_enabled, auto_time}` |
| GET | `/api/custom/stock-desk/runs` | 最近的运行记录 |

### 每日市场快照 MarketDesk 与公共数据层

`backend/app/custom/market_data.py` 是所有扩展共用的行情层：腾讯实时行情（`qt.gtimg.cn`）、日 K 三层兜底（东财 `push2his` → 腾讯 `fqkline` → 新浪 `getKLineData`）、新浪全市场广度（`hs_a` 分页汇总涨跌家数与两市成交额）。每个数据源的成功/失败时间与错误摘要记录在内存中。

`backend/app/custom/market_desk.py` 在交易日 **15:10** 之后自动采集一份当日市场快照，落盘 `data/market_daily/YYYY-MM-DD.json`（不入库），内容：8 大指数收盘/涨跌幅/成交额、全市场上涨/下跌/平盘家数与两市成交额、情绪温度标签（按上涨占比：<15% 冰点 / <35% 偏冷 / <65% 中性 / <85% 偏暖 / 其余过热）、基金映射 ETF 的技术指标摘要。个股观察台的 dsh 事实包会自动附带最近一份快照的【市场环境】摘要。

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/api/custom/market-data/health` | 公共数据层各源健康状态（ok / cooling / down / untested、最近成功失败时间、冷却剩余秒数、缓存条数） |
| GET | `/api/custom/market-desk/health` | 市场快照模块健康检查（数据目录、自动采集时间） |
| GET | `/api/custom/market-desk/latest` | 最近一份快照全文 |
| GET | `/api/custom/market-desk/daily?limit=60` | 快照日期列表（含上证收盘、涨跌家数、成交额、情绪标签） |
| GET | `/api/custom/market-desk/daily/{day}` | 指定日期快照全文 |
| POST | `/api/custom/market-desk/snapshot` | 手动采集 `{date?, force?}`（默认今天、强制刷新；`force=false` 且已有则复用） |

## 接口

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/api/custom/fund-desk/health` | 健康检查 |
| GET | `/api/custom/fund-desk/indices` | 8 大指数实时行情与近几日收盘 |
| GET | `/api/custom/fund-desk/funds` | 自选基金 + 汇总 + 篮子对比 + profile |
| POST | `/api/custom/fund-desk/funds` | 新增或更新自选（code/name/shares/cost/note/watch/basket） |
| POST | `/api/custom/fund-desk/funds/delete` | 删除自选 |
| GET | `/api/custom/fund-desk/search?q=` | 基金搜索（东财） |
| GET | `/api/custom/fund-desk/history?code=&size=` | 基金历史净值 |
| POST | `/api/custom/fund-desk/snapshot` | 存档当日快照 |
| GET | `/api/custom/fund-desk/snapshots` 与 `/snapshots/{day}` | 快照列表 / 详情 |
| GET/POST | `/api/custom/fund-desk/advices` | 建议查询 / 手动写入 |
| POST | `/api/custom/fund-desk/advices/delete` | 删除建议 |
| GET | `/api/custom/fund-desk/export/daily` | 给 Agent 的一站式数据包（含 baskets/profile/recent_advices） |
| GET | `/api/custom/fund-desk/etf-map?refresh=1` | 每只自选基金对应的场内参考 ETF（自动匹配：跟踪指数 INDEXCODE 一致 + 同公司优先） |
| POST | `/api/custom/fund-desk/etf-map` | 手动指定 `{fund_code, etf_code}`；`etf_code` 传空字符串恢复自动匹配 |
| GET | `/api/custom/fund-desk/kline?code=515180&days=365&fqt=1` | 场内 ETF/LOF/股票日 K 线（前复权；数据源按 东财 push2his → 腾讯 fqkline → 新浪日K 自动兜底，每源重试 2 次，东财失败后冷却 5 分钟，10 分钟内存缓存；返回 `src` 标注来源） |
| GET | `/api/custom/fund-desk/etf-tech` | 每只自选基金对应场内 ETF 的技术指标（均线/MACD/RSI14/量比/20日区间/支撑压力，供技术分析专家与页面标签） |
| GET/POST | `/api/custom/fund-desk/strategy` | 读取 / 保存「我的策略」Markdown |
| GET | `/api/custom/fund-desk/dsh/status` | dsh 内核与专家就绪状态 |
| POST | `/api/custom/fund-desk/dsh/run` | 启动一次研判，默认异步：立即返回 `job_id`（`{question, experts, save_advice}`；`{"sync":true}` 可同步等待完整结果） |
| GET | `/api/custom/fund-desk/dsh/run/{job_id}` | 轮询任务进度（`stage` 当前阶段、`tool_calls` 已调用专家、`status` running/ok/error）与最终结果 |
| GET | `/api/custom/fund-desk/dsh/runs` | 最近的运行历史（含失败记录） |

接口沿用 TSP 的会话鉴权（`POST /api/auth/login` 写 HttpOnly Cookie），命令行可用 `dsh/fd.ps1`。

## 与上游的关系

本仓库以上游 `tick-stock-panel` 为基础做增量扩展，上游原有功能未做破坏性改动；上游代码版权与 MIT 许可见 `LICENSE`。

## 个股观察台（StockDesk，阶段 2 增强）

- `GET /api/custom/stock-desk/search?q=茅台`：腾讯 smartbox 搜索 A 股（名称/拼音/代码），前端添加观察股时下拉选择。
- `GET /api/custom/stock-desk/runs?limit=10`：运行记录（含正在进行任务的实时 stage、失败原因、耗时）；页面「最近运行记录」表展示。
- 调度：`_scheduler_tick()` 启动时立即执行一次（关机/休眠后当天过 `auto_time` 且未跑过则补跑），交易日每 30 秒轮询；每批 dsh 失败自动重试 1 次。
- 增量上下文：事实包附该股上一交易日「## 结论」行，以及近 5/10/20/60 日涨跌、5日均量/20日均量；prompt 要求结论与昨日相反时写明「较昨日转向」及触发条件。
- 完成通知（可选）：设置环境变量 `NOTIFY_WEBHOOK` 或在 `data/stock_desk/config.json` 写 `notify_webhook`（飞书/企业微信文本消息格式），分析完成后推送每只结论一行 + 页面链接。

## 基金调仓闭环（阶段 3）

- `GET /api/custom/fund-desk/export/daily` 新增 `market_daily`（当日市场快照）、`portfolio_change`（相对上一快照日市值/浮动盈亏变化），`holdings` 带 `day_pnl` 系列字段；dsh 事实包同步携带。
- 建议追踪：`advices.json` 增加 `action`（从今日结论提取：持有观望/小幅加仓/小幅减仓/结构调整）、`status`（pending/adopted/ignored/executed）、`status_at`、`expert_outputs`（dsh 工具调用记录中的专家分项输出）；`POST /api/custom/fund-desk/advices/status {id,status}` 修改状态；页面「今日调仓建议」支持状态筛选与采纳/已执行/忽略标记。
- 调仓假设测算：`POST /api/custom/fund-desk/rebalance/preview {changes:[{code,delta_amount}]}`，正数买入/负数卖出（元），返回调仓前后六篮子实际占比与偏离变化、现金变化、测算后份额；只测算不改 `funds.json`。页面「调仓假设测算」卡片可交互。
- dsh prompt 增加「约束预检」（单只/篮子上限、观察仓、现金下限、持有期/赎回费、估算数据不追涨杀跌）与「专家意见摘要」段；运行结果与建议卡片中可展开查看各专家分项输出（`expert_outputs`）。

## 数据源扩展（阶段 4）

- 腾讯实时行情最小闭环：`GET /api/custom/quote/realtime?symbols=600519.SH,000001.SH,515180.SH`（`backend/app/custom/realtime_quote.py`），快照缓存到 `data/market_daily/realtime_cache.json`，`GET /api/custom/quote/cache` 查看。
- 历史日 K 补齐：`backend/.venv/Scripts/python.exe scripts/backfill_history.py [--full] [--codes sh.600519]`（依赖 `baostock`），输出 `data/market_daily/history/{sh_600519}.csv`（2020-01-01 起，前复权，幂等）；Baostock 不支持科创 50 与北交所指数。
- 免费源验证：`scripts/verify_free_sources.py`；结论见 `D:\个人理财工作台\数据源验证报告.md`（新浪行业/财务/龙虎榜可达，东财 push2 仍断连；概念/行业菜单维持隐藏）。

## 场内外联动：实时日K + AI 技术建议（2026-12-25）

- `GET /api/custom/fund-desk/kline?code=<etf>&days=365`：历史日K（东财→腾讯→新浪兜底，前复权）基础上合并腾讯 `qt.gtimg.cn` 实时行情。开盘后（open>0）今日行情并入/追加为最后一根「实时 bar」（`live: true`），返回 `realtime{price,prev_close,open,high,low,change,pct,volume,amount_wan,turnover,time,raw_time,is_today}`、`live_bar`、以及基于合并K线重算的 `tech`（均线/MACD/RSI14/量比/区间；内部至少取120根计算，输出按 days 截断）。集合竞价前 `open=0` 不生成假 bar，前端提示「未开盘 · 显示上一交易日K线」。
- `POST /api/custom/fund-desk/kline/advice {code, fund_code, fund_name}`：异步任务（202 → `job_id`），`GET /api/custom/fund-desk/kline/advice/{job_id}` 轮询（status: running/ok/error）。内部把实时行情 + 技术指标 + 最近 25 根日K（含成交量/成交额）拼成事实清单，调用 dsh 内核 headless（`stock_desk._run_dsh_text`）输出固定结构：技术结论 / 趋势与均线 / 动能 / 量能 / 关键位与情景 / 风险与观察点 / 对场外基金的操作参考；完成后写入 `advices.json`（agent=技术分析 Agent，status=pending，可在「Agent 建议」里标记采纳/忽略）。红线：只用给定数据、不下单、不承诺收益、结尾注明仅供参考。
- `market_data.fetch_quotes` 增加 `volume`（手）字段。`compute_tech` 的 `vol_ratio5` 为「当日量 / 前 5 日均量」。
- 前端 `fund-desk/Page.tsx`：场内K线页签标题栏新增「✦ AI 技术建议」按钮；实时行情条显示现价/涨跌/今开/最高/最低/昨收/成交量/成交额/换手/拉取时间与状态；K线图最后一根实时 bar 标黄点「实时」，tooltip 增加成交量（万手）与成交额；技术 chips 使用含实时 bar 的 `tech`。

## 当日分时面板：1 分钟分时 / 5 分钟 K（2026-12-25）

- `GET /api/custom/fund-desk/intraday?code=<etf>&days=5`：腾讯 5 日分时接口（`web.ifzq.gtimg.cn/appstock/app/day/query`），返回最近 5 个交易日（最新在前）的 1 分钟数据 `days:[{date,is_today,prev_close,points:[{t:"09:31",price,avg,vol,amount,cum_vol,cum_amount,pct}]}]` 与实时行情 `realtime`。`vol` 为每分钟成交量（手，累计差分），`amount` 为每分钟成交额（元），`avg` = 累计成交额 /(累计成交量×100)。数据含午休跳过与 15:00–15:30 盘后行（按接口原样保留）。
- 前端场内参考图区域新增页签「当日分时」：12 格当日面板卡（现价/涨跌幅/均价/今开/最高/最低/昨收/振幅/成交量/成交额/换手/时间）+ 面板图。可在「分时」（1 分钟价格线+均价线+昨收虚线+分钟量柱，右轴为较昨收涨跌%）与「5分钟K」（由当日 1 分钟聚合的开高低收+量，前复权无关）间切换；支持回看近 5 个交易日（今日 / 12-24 …）。交易时段每 20 秒静默刷新。
- 分钟线可得性：免费源里腾讯 1 分钟分时/5 日分时稳定可用（东财 push2his 当前对本项目断连/返回空）；5 分钟 K 由 1 分钟聚合，精度足够看日内量价。**1 分钟是免费源能做到的最细粒度**，更细（tick/秒级）需要 Level-1 付费源或券商行情。
- 分时的「最高/最低」取每分钟成交价极值，与日 K 的整日最高/最低（含瞬时成交）可能有 1 分钱级差异，属口径差异。

## 共用K线组件 + 个股观察台 K 线（2026-12-25）

- 图表组件抽到 `frontend/src/custom/shared/kline-charts.tsx`：`KlineChart`（日K+MA5/10/20+量）、`IntradayChart`（1分钟分时/5分钟K聚合）、类型 `KlinePoint/MinutePoint/KlineRealtime/IntradayData`，基金工作台与个股观察台共用。
- 个股观察台新增接口：`GET /api/custom/stock-desk/kline?code=<6位>&days=365`（复用 `fund_desk.fetch_kline_live`：东财→腾讯→新浪前复权日K + 腾讯实时行情合成今日实时bar + tech 指标）、`GET /api/custom/stock-desk/intraday?code=<6位>&days=5`（复用 `fetch_intraday`）。`fund_desk._exchange_symbol` 增加北交所 4/8/9→bj。
- 个股观察台前端「观察股 K 线」面板：默认展示第一只观察股；点列表行或点观察股 chips 切换；页签「日K线 / 当日分时」（分时/5分钟K、回看近5日、交易时段20秒静默刷新）；日K显示实时行情条（现价/涨跌/开高低/昨收/成交量/成交额/换手）。分时面板的成交量单位：腾讯分时 cum_vol 为手，÷10000 → 万手。
- 说明：创业板/科创板/北交所股票同样适用；分时最高/最低取分钟成交价极值，与日K可能差 1 分钱级。


## 个股观察台 · AI 技术建议（2026-12-25）

- 后端 `stock_desk.py`：`POST /api/custom/stock-desk/kline/advice {code, name?, note?}` 创建异步任务（302 返回 `job_id`）；`GET /api/custom/stock-desk/kline/advice/{job_id}` 轮询（`running/ok/error`）。线程内先 `FD.fetch_kline_live(code, 120)` 取实时行情+含实时bar日K+技术指标，再 `FD.fetch_intraday(code,1)` 汇总当日分时要点（现价 vs 分时均价、分时高低点时间、开盘30分钟成交量占比），拼成个股口径 prompt 调 `_run_dsh_text`（超时 240s）。
- Prompt 固定结构：技术结论（首行必须「偏强观察 / 中性观察 / 偏弱回避」三选一，与逐股分析徽标同口径）/趋势与均线/动能（MACD/RSI）/量能/关键位与情景/风险与观察点（含 T+1、涨跌停、行业大盘数据缺失）/操作参考；红线：只用给定数字、缺失写「数据缺失」、不下单不承诺收益、结尾“以上仅供参考，不构成投资建议”。
- 结果写入 `data/stock_desk/analyses.json`（`kind:"kline_advice"`、`run_id:"kline-advice-<job>"`、`model:"dsh-kline-technical"`），因此会同时出现在页面下方「逐股分析」并带结论徽标。
- 前端 `stock-desk/Page.tsx`：K 线面板标题栏「✦ AI 技术建议」按钮（日K/当日分时两个页签都可用），点击后每 2s 轮询（最多 4 分钟），结果卡片显示在图表上方（`MdLite` 渲染，可收起），切观察股自动清空；实测 000768 中航西飞约 31s 返回，结论「偏强观察」，已入库并在逐股分析区显示。


## 策略情报站 StrategyRadar（2026-12-25）

- 后端 `backend/app/custom/strategy_radar.py`，前缀 `/api/custom/strategy-radar`。每天 20:00 自动抓一次（`_scheduler_loop`，启动时补跑当日；`runs.json` 记录最近 30 次），也可 `POST /refresh` 手动触发（异步 job，`GET /refresh/{job_id}` 轮询）。数据存 `data/ext_data/strategy_radar/items.json`（最多保留 1200 条，按来源 id 去重，保留 starred/status/note 用户标记）。
- 数据源（全部公开、低频限速、不绕登录/验证码）：
  - 聚宽 JoinQuant 社区：先访问 `/view/community/list` 拿匿名会话 cookie，再拉 `/community/post/listV2?limit=20&page=1..2&cate=3&type=isNew`（偶发 data=null 自动退避重试 3 次）；过滤「互点/通知」；作者取 `user.alias`。
  - 果仁网学习社区：`/forum/post/list?page=1..2`，只保留 知识共享/公众号文章/精华；文章链接 `https://guorn.com/forum/post/{pid}`。
  - GitHub：`/search/repositories` 两个查询（量化策略 / A股 量化），sort=updated，仅保留近 10 天有 push 的仓库；匿名搜索限速时该源标记失败不影响另外两源，可在环境变量 `GITHUB_TOKEN` 配只读 token 解决。
- 接口：`GET /items?source=&range=all|today|3d|7d|starred&q=&limit=` 返回条目 + 统计 + last_run；`POST /items/update {id, starred?, status?: new|adopted|ignored, note?}`。
- 前端 `frontend/src/custom/strategy-radar/{extension.tsx,Page.tsx}`：侧栏「策略情报」`/strategy-radar`，按来源/时间/状态/关键词筛选，条目可收藏、标已采纳/忽略、恢复，标题外链原文；右上「⟳ 立即刷新」。实测首次抓取聚宽 40 + 果仁 16 + GitHub 24 = 119 条，耗时约 12 秒。
- 定位红线：只做「思路候选」收藏与标记，不自动生成/启用策略、不自动下单；社区策略常见未计手续费/过拟合，需人工转成 TSP 策略后回测。

### 调整（2026-12-25）：只做介绍，不做“已采纳”

- 情报站定位收窄为「介绍 + 收藏」：页面去掉「已采纳」状态/按钮（状态只剩 待看/已忽略，筛选：全部/未忽略/已忽略），不会自动采纳、不自动生成或启用策略。
- 果仁列表接口不带正文，`_guorn_detail_brief` 进帖子详情页取 `<div class="post-content">` 前 220 字作为简介；聚宽用接口返回的 content 摘要；GitHub 用仓库 description。
- `_merge` 增加清理：过滤 GitHub 带推广链接/空描述的垃圾仓库；同一来源同标题同一分钟（源站重复帖）去重并合并收藏标记。实测清洗后库内 81 条（聚宽 44 / 果仁 16 / GitHub 21），果仁条目均有简介。


## 日K缺口修复与回测前数据新鲜度检查（2026-12-25）

- 背景：2026-12-24 日K只落了 000768.SZ 一条（免费档交易日历不可用 → 完整性报告把 12-24 标为 `unconfirmed/repairable:false`，`/api/data/integrity/repair` 无可修复项；`/api/pipeline/run` 不带 override 也不会回补历史缺口）。
- 修复脚本 `backend/scripts/repair_daily_gap.py --date 2026-12-24`：直连 `daily_pipeline.run_now(repo, capset, override_start_date=该日)`，一次补齐 日K + 除权因子(免费档跳过) + enriched + 指数/ETF。**运行前先停 3018 服务**，避免与实时行情线程同时写 parquet。实测补齐后：`kline_daily` 12-24 = 5573 只（12-23 为 5575）、`kline_daily_enriched` 5573、`kline_index_daily` 12-24 = 598 条；重启后启动完整性自检输出「近 7 个交易日数据完整」。
- 新鲜度服务 `backend/app/services/data_freshness.py`：`compute(data_dir)` 取 `kline_daily` 最新的“完整分区”（行数 ≥500，避免 1 行的盘中快照分区被当成最新），期望交易日=最近一个已收盘工作日（北京时间 15:30 前视为当日未收盘，周末回退周五）；返回 `stale/latest/rows/expected/lag_trading_days/message`。
- 回测接入 `backend/app/api/backtest.py`：`GET /api/backtest/status` 增加 `freshness`；`POST /run`、`/factor/run`、`/factor/batch`、`/strategy/run`、`GET /strategy/stream`（非 snapshot）进入计算前 `_guard_daily_freshness`，数据落后时直接 409 并给出补齐命令。
- 前端 `frontend/src/pages/Backtest.tsx` 顶部新增 `FreshnessBanner`：新鲜时显示「日K数据新鲜度：已更新至 …（N 只）」；过期时显示琥珀色告警条（含落后交易日数与修复提示）。


## ETF 动量轮动第一版 EtfRotation（2026-12-25）

- 后端 `backend/app/custom/etf_rotation.py`，前缀 `/api/custom/etf-rotation`：轮动池自动取基金工作台 `etf_map.json` 中已映射的场内 ETF（当前 6 只：515180 红利、518800 黄金、159509 纳指科技、159513 纳指100、510310 沪深300、159327 半导体设备），读不到回退内置 6 只。日K走 `market_data._kline_em(code, 1100, 前复权)`（失败回退 `fetch_kline` 东财→腾讯→新浪），缓存 `data/ext_data/etf_rotation/klines.json`（6 小时），首次回测落在 `last.json`。
- 策略规则：每 `rebalance_days` 个交易日调仓一次，按过去 `lookback_days` 涨幅横截面排名取前 `top_n` 等权；可选绝对动量（动量为负不买→现金）、趋势过滤（收盘须站上 MA`trend_ma`）；信号 t 日收盘计算、t+1 日收盘成交，调仓按单边佣金+滑点计费；盘中 15:05 前拉到的当日未收盘 K 线一律剔除。基准：沪深300ETF 买入持有 + 6 只等权买入持有。
- 接口：`GET /overview?auto=1`（返回最近一次回测）、`POST /run`（参数 lookback_days/rebalance_days/top_n/trend_ma/use_abs_momentum/fee_bps/slippage_bps/start_date）、`POST /refresh_data`。
- 前端 `frontend/src/custom/etf-rotation/{extension.tsx,Page.tsx}`：侧栏「ETF轮动」`/etf-rotation`，含参数表单、策略 vs 基准对比表、ECharts 净值+回撤图、最新信号（入选/未入选）、最近调仓记录。
- 第一版实测（2024-07-08 ~ 2026-12-24，600 个交易日；默认 L=20、间隔=5、K=2、MA20、动量为负不买、3+3bp）：总收益 **+146.3%**、年化 46.1%、最大回撤 -37.5%、夏普 1.36、卡玛 1.23、日胜率 47.1%、66 次调仓；同期沪深300ETF +25.4%（夏普 0.57、回撤 -22.0%），6 只等权持有 +59.9%（夏普 1.28）。最新信号（12-24 收盘）：买入 159327 半导体设备（20 日 +12.5%）、159513 纳指100（+8.3%）。
- 参数敏感性实测：L=60/间隔20/K=2 总收益仅 +41.6%（夏普 0.66）；L=20/间隔20/K=2 +74.8%；K=1 +174.2%；MA60 过滤 +64.5%、回撤收窄到 -30.3%；关掉均线与绝对动量 +132.3%、回撤 -27.2%、夏普 1.43。说明收益高度依赖 20 日短动量与近两年黄金/纳指/半导体行情，QDII ETF 溢价与汇率未计入，实盘前需更长样本与样本外验证。


## 市场交易系统 MarketSystem 与空板块清理（2026-12-25）

- 新增后端 `backend/app/custom/market_system.py`，前缀 `/api/custom/market-system`：本地扫描 `data/kline_daily/date=*/part.parquet`（243 个交易日，2025-12-24 ~ 2026-12-24）与 `kline_daily_enriched` 计算全市场每日涨跌家数、量能分布、站上 MA20/MA60 占比、60日新高/新低、涨跌停/连板；叠加 6 只指数，Python 计算 ADL、MCL=EMA19(DIF)-EMA39(DIF)、SMCL、ARMS=(涨家数/跌家数)/(涨量/跌量) 及其 4/21/55 日均线、ADR10、量比，输出 8 条信号与五维温度结论，缓存 `data/ext_data/market_system/series.json`（约 0.7s 重建、0.05s 读取）。
- 接口：`GET /overview?days=250`、`POST /rebuild`、`GET /realtime`（新浪 hs_a 分页实时快照：涨跌家数、上涨占比、成交额、实时 ARMS、涨跌停估算）、`GET /sectors`（板块实时：新浪 `newSinaHy.php` 行业 49 个 + `newFLJK.php?param=class` 概念 172 个，东财 push2 `clist/get` 不可用时兜底）。
- 前端 `frontend/src/custom/market-system/{Page.tsx,extension.tsx}`：侧栏「市场交易系统」`/market-system`，含指数条、今日盘中实时条、综合状态+信号表、8 个 KPI、4 张 ECharts 图（上证 vs ADL、MCL+累积和、ARMS 当日/4/21/55 日、涨跌家数+MA20 占比+成交额）、区间切换 60/120/250 日、行业/概念板块热度卡片。
- 口径阈值：MCL > +25~+35 超买、< -25~-35 超卖；ARMS 4 日均 <0.7 超买、0.7~0.85 偏强、0.85~1.1 中性、1.1~1.25 偏弱、>1.25 恐慌超卖；站上 MA20 占比 ≥60 强势 / 45-60 中性偏强 / 35-45 中性偏弱 / <35 空头主导；量比 ≥1.15 放量、≤0.85 缩量。
- 首次读数：2026-12-24 上涨 2941 / 下跌 2384、上涨占比 55.23%、站上 MA20 34.3% / MA60 23.6%、60日新高 152 / 新低 420、成交额 12058.1 亿（量比 0.75）、涨停 66 / 跌停 31 / 连板 9 家最高 5 板、MCL -26.38（较前日 +65.00，累积和 -4807.5）、ARMS 当日 1.003 / 4日均 0.929 / 21日均 1.242 / 55日均 1.003，五维温度 -1.5「震荡」；2026-12-25 13:25 盘中：上涨 841 / 下跌 4672、上涨占比 15.25%、成交额 8768.5 亿、实时 ARMS 0.487、涨停估算 34 / 跌停估算 70。
- 空板块清理：看板 `registry.tsx` 过滤无数据的 `concept-rank` / `industry-rank`（`DEFAULT_LAYOUT` 重排为 11 项、`Dashboard.tsx` 用 `visibleDashItems` 清掉历史布局里的旧卡片）；复盘页龙虎榜 `source_unavailable` 时返回 null；异动页盘前风向标 `source_unavailable` 时返回 null。叠加此前已在 `preferences.json` 的 `nav_hidden` 隐藏项：概念板块、行业板块、财务概况、市场环境。
- 追加短线情绪序列：由 `kline_daily_enriched` 按个股计算 `promote_rate`（昨日涨停今日续板 ÷ 昨日涨停今日仍交易，晋级率）与 `broken_rate`（主板 00/60 用 `raw_close×1.10` 四舍五入得涨停价，`raw_high` 触板但 `raw_close` 未封板计炸板；炸板 ÷（炸板 + 主板涨停））；前端新增第 5 张图「涨停/跌停家数（跌停向下画）+ 最高连板阶梯线 + 晋级率/炸板率右轴%」，信号表「涨跌停 / 连板 / 晋级率」按晋级率 ≥40% 且炸板率 <35% 偏强、晋级率 ≤25% 或炸板率 ≥40% 偏弱打分。2026-12-24：涨停 66 / 跌停 31、连板 9 家最高 5 板、晋级率 25.7%、主板炸板 21 家炸板率 25.6%。
- 追加两融杠杆资金（东财 datacenter `RPTA_RZRQ_LSHJ`，`_fetch_margin_rows/_margin`，600 条日频缓存 `data/ext_data/market_system/margin.json` 半小时 TTL）：`margin.latest` 含 rzye_yi(融资余额)、rzjme_yi(当日融资净买入)、rzjme5_yi(近5日累计)、rqye_yi(融券余额)、rzrqye_yi(两融余额)、rzyezb(占流通市值%)，`margin.history` 与区间日期对齐；信号表新增「两融余额 / 融资净买入」（近5日累计 ≥+100 亿 加杠杆、≤-100 亿 去杠杆）；前端新增第 6 张图「两融杠杆资金：融资余额线 + 融资净买入柱」。2026-12-24 读数：两融余额 22137.4 亿、融资余额 21845.5 亿（较前日 -7.4 亿）、当日融资净买入 -7.39 亿、近5日累计 -194.3 亿、占流通市值 2.50%，信号「去杠杆」。北向资金自 2024-08 起每日净买入不再披露（东财接口 FUND_INFLOW 为 null，仅有成交额 DEAL_AMT），未接入。
- 追加股指期货基差（新浪实时 `hq.sinajs.cn`：`nf_IF0/IC0/IM0/IH0` 主力连续 + `s_sh000300/000905/000852/000016` 现货指数，`_sina_hq/_futures/_futures_signal`，60s 缓存 + `GET /api/custom/market-system/futures`）：输出每品种期货价/现货价/基差/基差率/较昨收基差率变化/持仓，`overview.futures` 含快照与 `basis_history.json` 每日快照累积（保留 250 日）；信号表新增「股指期货基差（升贴水）」（均值 ≤-1.5% 深度贴水、≤-0.3% 贴水、≥+0.5% 升水）。前端新增基差条（IF/IC/IM/IH 实时对照）与基差率历史曲线（累积 2 天以上自动显示）。首次实测 2026-12-25 14:30：IF -69.5（-1.77%）、IC -150.85（-2.38%）、IM -139.35（-2.34%）、IH -48.58（-1.76%），均值 -2.06%，信号「深度贴水」，较昨收扩大 0.77pct。期权 PCR 暂无稳定免费接口（东财 push2 期权列表同样 RemoteDisconnected），未接入。


## dsh 内嵌 AI 助手（股票/基金双模式，2026-12-25）

- 后端 `backend/app/custom/dsh_chat.py`（前缀 `/api/custom/dsh-chat`）：`GET /status` 返回 dsh 可用性（cli/key/stock_bridge/modes）；`POST /chat` 收 `{mode:"stock"|"fund", messages, session_id, context}`，以请求 cookie `tf_session` 透传登录态给股票 MCP，按 `session_id` 在 `data/ext_data/dsh_chat/sessions.json` 保存 `{mode, dsh_session_id, turns, updated_at}` 映射，模式一致时以 `dsh --session-id` 续接多轮；输出与内置助手相同的 NDJSON 事件（notice/tool_call/tool_result/delta/assistant_context/error/done），`text`→`delta`、`thinking`→`assistant_context(dsh)`、`tool_call{callId,tool,tool:input}`→足迹卡、`tool_result` 按 callId 回填名称与状态，300s 超时终止，旧会话失效自动新开会话重试。
- 股票模式 MCP `backend/dsh_bridge/stock_bridge.py`（stdio，`MCPServer`）：`market_snapshot`（总览+市场系统实时/板块/基差）、`search_stock`、`stock_kline`（日K 自行计算 MA5/10/20/60、MACD、RSI14、20日高低、量比、ret5/20/60）、`stock_levels`、`watchlist`、`limit_ladder`；通过 `TSP_API_BASE=http://127.0.0.1:3018` + `TSP_COOKIE` 只读访问本地 API；每次请求生成 `dsh_home/dsh_chat_stock.patch.yml`。
- 基金模式复用 `backend/app/custom/fund_desk_dsh.py`：`_load_facts()` → 精简事实包（summary/profile/baskets/holdings/etf_tech/strategy/market_daily/recent_advices），挂 5 位投研专家 MCP（市场研判/技术分析/基金诊断/调仓策略/风控复核），patch 写在 `dsh_home/dsh_chat_fund.patch.yml`。
- 前端 `frontend/src/custom/assistant/`：`client.ts` 新增 `dshChatStream`（POST `/api/custom/dsh-chat/chat`）与 `fetchDshStatus`；`store.ts` 会话新增 `mode` 字段与全局 `mode`（localStorage `assistant.mode.v1`），`runGeneration` 统一走 dsh 流并把 `session.id` 作为 `session_id`；`ui/AssistantDrawer.tsx` 头部新增「股票 / 基金」两段式 `ModeSwitch`，会话列表显示模式标签，空会话按模式显示快捷提问（基金模式 5 条：调仓/风险/买卖/持有期/场内 ETF 技术面），头部模型徽标改为 `dsh`，状态改读 `/api/custom/dsh-chat/status`；`ui/AssistantFloatingButton.tsx` 右缘悬浮标签显示当前模式（「股票」/「基金」），全站常驻（`layout.navigation.extra`）；`AssistantLauncher.tsx` 的页面映射补充 `/fund-desk`、`/market-system`、`/stock-desk`、`/etf-rotation`、`/strategy-radar`、`/paper`。
- 实测（2026-12-25）：股票模式「今天市场情绪怎么样？」24.7s，调用 市场总览 + 连板梯队 两个工具，输出 3 点结论；基金模式「持仓有什么风险？」41.8s，调用 风控复核 专家；基金第二轮追问 32.9s 续聊成功，`sessions.json` 记录 fund turns=2。内置 `assistant` 模块保留不删，作为回退。

## AI 成本控制与去广告（2026-12-25）

- 用量排查（解压 `dsh_home/sessions/*/session.v4.jsonl.zstd` 统计 29 个会话）：累计输入 33.2 万、输出 41.2 万、缓存读 186.1 万 token，共 260.5 万。主因：① dsh 默认 `reasoningEffort: high`，单轮 13 步里多步输出思考 5k–18k token（用户 14:56 那轮单轮 13 步 / 15 次工具调用 / 输出 5.13 万 token，总 72 万）；② headless 默认带 26 个通用工具（pwsh/文件/技能/子 agent/web/MCP 资源列表），请求头 24KB，模型还误调 `pwsh`、`skill`、`list_mcp_resources` 白烧 token；③ 基金模式每次专家调用都在 `context_json` 参数里重复塞 16KB 事实包（单次 args 22–23KB），且重复调用同一专家（diagnose×3、risk×2）。
- 修复：`fund_desk_dsh._lean_patch_text()` 生成统一成本补丁（`agent-default-model.reasoningEffort=low`，可用环境变量 `DSH_REASONING_EFFORT=off|low|high|max` 覆盖；关闭 `tool-pwsh/tool-bash/tool-fs/tool-fs-search/tool-skill/tool-jobs/tool-todo/tool-goal/tool-subagent*/tool-agent-team/tool-workflow/tool-web/mcp-resources/tool-plugin-manager` 与 `session-title-llm`），接入 `dsh_chat._stock_patch`、`fund_desk_dsh._patch_text`、`stock_desk._run_dsh_text` 三条链路。
- 基金事实包改为落盘 `dsh_home/fund_facts_latest.json`，通过 MCP 配置 `env.FD_FACTS_FILE` 传给专家进程，`fund_experts._load_local_facts()` 优先读该文件；prompt 改为 `context_json` 留空 + 同一专家最多调一次、通常 1–3 个足够。
- 实测对比（同一问题）：基金「持仓有什么风险？」总 token 104,944 → 22,630（输出 14,152 → 1,063，耗时 41.8s → 26.8s，工具参数 23KB → 47B）；股票「今天市场情绪怎么样？」总 31,759 → 10,564，请求头 24KB → 1KB、工具 32 → 6 个；纯文本任务「只回复收到」单步 total 1,648（输出 23 token）。
- 去广告：删除助手抽屉顶部 RunningHub 滚动推广条（`AssistantPromoBanner`）；设置 → AI 服务商预设去掉「赞助商/合作伙伴」徽标、推广链接（utm/affiliate/ref 参数）、优惠码组件与折扣文案，恢复为中性服务商说明；引导页与 TickFlow 设置页的「推广链接」改为普通注册链接。`lib/sponsor-discount.ts` 保留（模型价格/折扣为接口数据），测试文件未同步修改。

## 调仓操作台（真实调仓，2026-12-25）

- 需求：基金工作台新增独立的操作区域，真正执行调仓（更新份额/成本/现金并留流水），不再靠手工编辑份额与改 profile.json。
- 后端 `fund_desk.py`：`GET /trades`（最近 100 笔 + 现金）；`POST /trades/execute` `{trades:[{code, side:"buy"|"sell", mode:"amount"|"shares"|"ratio", value, price, fee, trade_date, note}]}` 全有或全无原子执行：场外份额 = 金额 ÷ 成交净值（2 位小数）；买入成本 = (原份额×原成本 + 成交金额 + 手续费) ÷ 新份额（4 位）；卖出不改成本、份额可减到 0；现金 = 原现金 ± (成交金额 ± 手续费)，不足/超卖拒绝；写 `data/fund_desk/trades.json`（含 before/after 份额、成本、现金）并先备份到 `_backup_before_trade_*`。`POST /trades/revoke {id}` 仅允许撤销该基金最新一笔未撤销交易，按 before 值回滚份额/成本并回滚现金差额。
- 事实包：`export_daily` 增 `recent_trades`（最近 8 笔未撤销交易的关键字段），`fund_desk_dsh._compact_facts` 与 `dsh_chat._fund_facts_compact` 保留最近 5 笔，dsh 基金提示词说明 recent_trades 为真实调仓记录，AI 判断持仓变化以此为准。
- 前端：新建 `frontend/src/custom/fund-desk/TradeDesk.tsx`，在基金工作台汇总卡片下方、六篮子配置上方渲染「调仓操作台」：左侧选择基金 → 买入/卖出（卖出支持按金额 / 份额 / 持仓比例，如卖出 1/3 填 33.33）→ 自动带出参考净值可改 → 预估份额变动/金额/现金/调仓后份额与成本 → 可连续加入「本次调仓清单」（多笔再平衡）→ 确认执行（浏览器 confirm 列出每笔明细）；右侧为交易记录表（日期、基金/方向、金额、份额变动、成交价、备注，最新一笔未撤销的可撤销）。执行后刷新 funds/indices 并回读流水。
- 单测（临时 DATA_DIR 副本）：021533 卖出 33.33% → 份额 993.54→662.39、现金 25803.2→26134.35；买入 1000 元费 1.5 → 现金 25132.85、成本按加权更新；超卖/现金不足被拒；撤销后份额成本现金完全恢复；重复撤销被拒。真实数据未在测试中修改。

## 调仓到账时间与确认到账（2026-12-25）

- 每笔交易执行后记录 `status:"pending"` + 预计到账日（`settle_stage`/`expected_days`/`expected_date`/`confirmed_at`），按基金类型/篮子估算 T+N 交易日（只跳周末，不含法定节假日）：买入份额确认 T+1（QDII/美股 T+2）；卖出资金到账：货币/同业存单/短融/场内 ETF T+1、债/固收+ T+2、黄金/A股权益 T+3、QDII/美股 T+7（`fund_desk._settlement_plan` / `_add_trading_days`，前端 `TradeDesk.tsx` 的 `settlePlan` 同口径预估）。
- 现金口径拆分：买入立即扣「可用现金」；卖出不立即加现金，回款记入「在途回款」`pending_cash`（`amount - fee`，`pending_cash_amount()` 统计未撤销且 pending 的卖出），`enrich_funds` 以 `cash_override = 可用现金 + 在途` 参与六篮子/总资产计算，summary 新增 `cash_available`/`pending_cash`/`pending_count`/`pending_sell_count`/`pending_buy_count`/`pending_next_date`；买入校验仅看可用现金（在途回款到账前不可用）。
- 确认到账：`POST /api/custom/fund-desk/trades/confirm {id}` 或 `{ids:[...]}`（`confirm_trades()`）——卖出回款加到 `profile.cash_amount` 并把 `status` 置 `confirmed`、写 `confirmed_at`；买入仅确认份额到账不改现金；写前备份 `_backup_before_confirm_*`。`GET /trades` 返回 `cash_amount`/`pending_cash`/`pending_count`。撤销（`revoke_trade`）同时回滚立即现金与已确认到账的卖出回款（若可用现金不足则拒绝）。
- 前端「调仓操作台」：顶部显示可用现金与在途回款（N 笔待确认到账）；预览区卖出时显示回款净额、T+N 与预计到账日；交易记录日期列显示「预计 MM-DD 到账/确认」或「已到账/已确认 时间」（到预计日后变红提示），待确认行有「确认到账」按钮，记录区上方有在途汇总条和「全部确认到账」按钮；基金工作台汇总的「现金」卡副标题显示可用现金与在途。AI 事实包 `recent_trades` 同步带 `status/expected_date/confirmed_at`，基金提示词说明 pending=在途。
- 单测（临时 DATA_DIR 副本）：卖出 1/3（费 2）→ 可用现金不变、在途 +329.15；在途款不可用于买入（被拒）；确认到账 → 可用现金 25803.2→26132.35、在途清零；买入 1000 费 1 → 可用现金立即 -1001、确认不重复扣；撤销已确认卖出 → 现金按回款扣回。真实数据未修改。

## 股票模式 AI 助手「dsh 未返回内容」修复（2026-12-25）

- 根因：后端由桌面 `个人理财工作台.exe`（Explorer 环境）启动时，PATH 里的 `node` 指向 `C:\Program Files\nodejs\node.exe`（v22.17.1），旧版 node 跑 dsh 会**静默退出**（rc=0、无 stdout/stderr、耗时约 0.2s），于是 `_stream_dsh` 拿不到任何事件，报「dsh 未返回内容」。从开发 shell 启动时 PATH 优先命中沙箱内 v22.23.2，所以此前复现不出来。
- 修复：`fund_desk_dsh._node_exe()` 改为逐个候选实测 `node -v`，只有 ≥ v22.23 才选用；候选顺序 `DSH_NODE` → PATH → Program Files → `D:\个人理财工作台\node-runtime\node.exe`（已复制 v22.23.2 作为固定兜底）→ 沙箱自带 node。并缓存结果。
- 诊断增强：`dsh_chat._stream_dsh` 在 dsh 无输出且 rc=0 时，把 node 路径与退出码写进错误信息，便于后续定位。
- 验证：模拟 Explorer 的 PATH 下选中 `node-runtime\node.exe (22,23,2)`；重启后 HTTP 实测股票模式 21.9s 正常流式输出、基金模式 17.2s 正常。

## 财经快讯（可联网新闻源，2026-12-27）

- 后端 `backend/app/custom/news_feed.py`（自动发现）：`GET /api/custom/news-feed/sources`、`GET /api/custom/news-feed/list?source=eastmoney|sina&limit=&keyword=&important=&force=`。来源为东方财富 7×24 快讯（`np-listapi.eastmoney.com`）与新浪财经 7×24（`zhibo.sina.com.cn`），均为免费公开接口、无需 key；服务端 40s 内存缓存，源站失败时回退到上次缓存并标 `stale=true`。返回字段：`id/time/title/summary/url/important/tags`。`important` 为标题高亮色或命中政策/市场关键词（央行、降准、ETF、北向等）。
- 前端 `frontend/src/custom/news-feed/`：左侧导航「财经快讯」（`/news-feed`），支持来源切换、关键词过滤、仅看重要、30s 自动刷新、新快讯 NEW 高亮、标题外链原文。
- 股票模式 AI 助手 MCP（`backend/dsh_bridge/stock_bridge.py`）新增工具 `market_news(keyword, limit, source)`，并在 `dsh_chat._STOCK_RULES` 说明可用；解读消息面/政策新闻时由 AI 自行调用。

## AI 助手左侧会话侧边栏（多会话，2026-12-28）

- `frontend/src/custom/assistant/ui/AssistantDrawer.tsx`：抽屉左侧新增会话侧边栏（可折叠，偏好存 `localStorage assistant.sidebar.v1`）：顶部「＋ 新会话」按钮（按当前股票/基金模式新建空会话），下方列出历史会话（模式标签、标题、最后消息时间、提问数），点击切换加载该会话全部消息记录，hover 可删除；当前会话高亮，新消息数/空会话有标识。头部原「历史会话」下拉菜单与「新对话」按钮移除，改为折叠侧栏按钮。
- 上下文关联：每个前端会话使用独立 `id` 作为 `session_id` 传给 `/api/custom/dsh-chat/chat`，后端 `data/ext_data/dsh_chat/sessions.json` 把该 id 映射到独立 dsh 内核会话（`--session-id`），同一会话内多轮追问共享上下文，不同会话互相隔离；切换会话时 `MessageList` 以会话 id 为 key 重挂载并重置滚动。会话列表本身沿用 localStorage + `/api/custom/assistant/sessions` 服务端同步。
- 验证：HTTP 实测 A 会话「记一下口令是蓝鲸」→ A 追问正确答「蓝鲸」；新建 B 会话问同一问题答「不知道」，上下文隔离正常。

## 快讯源补全：基金模式 AI 也接入 market_news + 游标翻页回看（2026-12-28）

- 现象：用户用 AI 助手问周末（12-26/12-27）热点新闻，助手回复「当前环境没有可联网的新闻源」。排查：股票模式 MCP（`stock_bridge.py`）已有 `market_news` 且实测可调用；但**基金模式**挂载的 `fund_experts.py`（5 位专家 MCP）没有新闻工具，且东财第一页仅到当天早间，无法覆盖周末。
- 修复 1：`news_feed.query()` 抽为可复用函数；`dsh_bridge/fund_experts.py` 每个专家 server 新增 `market_news(keyword, limit, source, pages)` 工具（子进程内直接调 `news_feed.query`，无需平台 cookie），`dsh_chat._FUND_RULES` 明确要求消息面/热点问题调用该工具、不得称无联网源。
- 修复 2：`news_feed` 支持游标翻页：东财按上一页最后一条 `realSort` 作 `sortEnd` 向更早翻、新浪按 page 翻；`GET /list` 新增 `pages=1..5`、`limit` 上限 500，返回 `oldest_time`；缓存按 `source:pages` 分键。股票 `market_news` 工具同步加 `pages` 参数并说明可回看周末/昨夜。
- 前端「财经快讯」页新增「加载更早快讯（第 N / 5 页）」按钮，翻页时不再误标 NEW。
- 实测：`pages=3` 最早到 12-27 15:32；股票模式问 12-26~27 周末热点，AI 自动翻页并正确列出 3 条带时间来源的快讯；基金模式问 ETF/半导体新闻，AI 调用 `market_news` 返回东财 7×24 快讯。

## 免费实时行情插件 free_quote（腾讯 qt.gtimg.cn，2026-12-28）

- 新增内置数据源插件 `backend/app/plugins/free_quote/`（`plugin.yaml` + `provider.py`，`runtime: none`，无需 Key，仅声明 `realtime` 数据集），符合 `docs/plugin-development.md` 的 Provider 契约：
  - `get_realtime()`：A 股全市场快照。标的清单读本地 `data/instruments/instruments.parquet`（~5934 只，含北交所；缺失时兜底东财代码表，12h 缓存），按每批 ≤900 只并发 7 线程请求 `https://qt.gtimg.cn/q=`（1000 只会报 414），实测 5929 条 / 约 8-10s；任一最终失败整轮软失败返回 `[]`。
  - `get_realtime_indices(symbols)`：指数按码补拉（核心 4 只 + 基准指数含北证50 + 监控指数），失败返回 `None` 保留上轮缓存。
  - `get_realtime_symbols(symbols, asset_type)`：ETF / 自选 / 详情按码补拉。
  - `test_dataset('realtime', symbols)`：设置页「试拉」返回 rows/columns/preview。
  - 口径：GBK 文本 `~` 分隔解析，涨跌幅/换手率 `/100` 为小数制，成交量已是手，成交额 万元→元，振幅置 `None` 交 enriched 计算，行情时间戳取腾讯 `f[30]`（北京时间→ms）。
- 接入与验证：`POST /api/settings/data-sources/reload` 已注册 `free_quote`（available=true）；`POST /api/settings/data-sources/test` 试拉 600519.SH/510300.SH/000001.SH 正常；`PUT /api/settings/preferences/data-providers {"realtime_data_provider":"free_quote"}` 已把实时行情能力路由切到该插件；轮询间隔调为 15s；`POST /api/intraday/refresh` 实测 `mode=full_market, symbol_count=5929, index_symbol_count=9`，耗时约 8.5s。
- 注意：全局「实时行情」开关（`preferences/realtime-quotes`）此前被平台的历史完整性门禁拦下（本地日K 缺失 2026-12-25 股票/指数分区，tickflow 无付费 Key 拉不到）。2026-12-28 已用腾讯免费日K接口（`web.ifzq.gtimg.cn/appstock/app/newfqkline/get`，字段 [日期,开,收,高,低,量(手),{},振幅,额(万元)]，已与本地 12-24 数据逐项核对）回补 `kline_daily` 5577 只、`kline_index_daily` 594 只的 2026-12-25 分区，并调用 `run_pipeline(new_dates_only=True)` 补算 `kline_daily_enriched` 5577 行、按既有口径写入 `kline_index_enriched` 594 行；完整性扫描 issues 为空后，`PUT /api/settings/preferences/realtime-quotes {"realtime_quotes_enabled":true}` 开启成功，后台每 15s 用 free_quote 自动轮询（日志：5929 只股票 + 9 只指数，单轮约 6-10s）。

## 修复：实时落盘 quote_ts 列触发 DuckDB 视图 schema 报错（2026-12-28）

- 现象：`extra column in file outside of expected schema: quote_ts ... File containing extra column: data/kline_daily/date=2026-12-28/part.parquet`。
- 根因：盘中实时落盘（`flush_live_daily_asset` / `persist_live_enriched_asset`）会为当日 `kline_daily`、`kline_index_daily`、`kline_index_enriched` 分区写入历史分区没有的 `quote_ts` 列；DuckDB 视图 `read_parquet(glob, union_by_name=true)` 的 schema 在创建时固定，运行中新出现的列会让查询报 extra column。
- 修复：`QuoteService._flush_pending_to_disk()` 在一轮实时分区（日K + enriched）全部落盘后，调用 `repo.rebuild_views()` 重建全部 DuckDB 视图及 unified 视图；按交易日记录 `_live_view_rebuild_day`，每天只做一次，失败下轮重试。
- 验证：重启后启动日志出现「盘中实时分区落盘后已重建 DuckDB 视图: 2026-12-28」，`/api/kline/daily?symbol=600519.SH`、指数日K、`/api/data/status` 均 200，不再有 schema 报错；实时轮询继续每 15s 运行。

## 修复：市场交易系统（MCL/ARMS/广度）读取当日分区报 quote_ts 额外列（2026-12-28）

- 现象：市场交易系统 `/api/custom/market-system/overview` 报 `extra column in file outside of expected schema: quote_ts`。
- 根因：`backend/app/custom/market_system.py::_build_series` 用 `pl.scan_parquet([文件列表])` 直接扫多个分区，历史分区 8/15 列、当日实时分区多出 `quote_ts` 列，Polars 默认不会忽略额外列（与 DuckDB 视图问题同源）。
- 修复：三处扫描改用平台公共兼容函数 `app.parquet.scan_daily_parquet` / `scan_enriched_parquet`（内置 `missing_columns="insert"`、`extra_columns="ignore"` 与固定 schema）；`backend/app/extensions/market_access.py` 的日K量能回退路径同样改用 `scan_daily_parquet`。
- 验证：重启后 `/api/custom/market-system/overview?days=250` 返回 200，`data_latest=2026-12-28`、五维温度 -5.5「弱势」，日志无 schema 报错；实时轮询每 15s 正常（5929 只 + 9 指数）。

## 新增：场内基金盯盘 + 场外基金策略推荐（2026-12-28）

- 新增后端扩展 `backend/app/custom/fund_playbook.py`（前缀 `/api/custom/fund-playbook`）：
  - `GET /exchange`：场内 ETF/LOF 观察池（默认 13 只覆盖六篮子，可增删），腾讯实时行情 + 东财/腾讯/新浪日K，计算 MA5/10/20/60、RSI14、MACD、ATR14、20/60 日高低点，并给出三套卖出方案：分批止盈（到价就卖）、移动止盈（右侧趋势）、破位防守（止损/减仓）；填了成本价还会显示浮盈，贴第一止盈位/防守位时给出提醒。
  - `POST /exchange/add`、`POST /exchange/remove`：增删场内观察池（代码 + 可选成本价），存 `data/fund_desk/exchange_watch.json`；基金工作台自选里的场内基金会自动并入。
  - `GET /otc-strategies`：6 条场外基金策略推荐（六篮子阈值再平衡、债基底仓、宽基/红利估值定投、黄金/美股 QDII 分批配置、主题卫星仓止盈止损、场外不适合网格避坑），并结合当前六篮子实际占比/偏离给出适配度；仅介绍与规则模板，不自动写入「我的策略」、不自动调仓。
- 新增前端页面 `frontend/src/custom/fund-exchange/`（路由 `/fund-exchange`，导航「场内基金」，order 6）：
  - 「只看场内基金」页签：场内列表 + 选中基金的技术指标与三套卖出方案卡片 + 成本价保存/移除；
  - 「场外基金策略推荐」页签：当前六篮子占比/偏离卡片 + 策略卡片（含执行规则、参数、注意事项）+ 场外交易规则要点。
- 基金工作台「我的自选基金」表头增加「全部 / 只看场内 / 只看场外」筛选（默认全部）。
- 验证：前端 `npm run build` 通过，重启后 `/api/custom/fund-playbook/exchange` 200（13 只、每只 3 套方案）、`/otc-strategies` 200（6 条策略、6 个篮子）、增删接口与非法代码 400 正常，`/fund-desk` 自选接口不受影响。
