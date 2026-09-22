# 基金炒股建议个人工作台

> 资深金融科技产品标准打造的**个人投研 / 理财工作台**。按资产类别重组为 **📈 股票 / 💰 基金·板块 / 🌐 海外深研 / 🧭 我的工作台** 四大模块：涵盖风险测评、资金规划、选基选股、建仓策略、持仓管理、估值分析、定投与调仓、市场动态与任务提醒；量化分析（均线 / MACD / KDJ / RSI / 估值 / 动量 / 相关性 / 回测 / 多 Agent 投研）已**原生集成**，均基于真实行情计算，无第三方依赖、无 404。

> ⚠ 所有行情、财报、新闻均来自真实数据源并标注时间（默认 HKT）与来源；数据仅供参考，**不构成任何投资建议**。涉及买卖、收益预测、目标价、仓位的部分均附带风险提示。

---

## 1. 技术栈与运行

- **后端**：FastAPI（`backend/app.py`）+ 自研数据采集层（`backend/collector.py`），单端口 HTTP 服务。
- **前端**：原生 HTML + ECharts（`frontend/index.html`，含 `echarts.min.js`），浅底专业投研风、响应式。
- **量化分析（原生）**：均线 / MACD / KDJ / RSI / BOLL / 估值透视 / 动量榜 / 相关性矩阵，全部由真实日K（新浪）与东财估值计算得出，无需外部引擎。
- **深度研究引擎（可选深链）**：DeepSeek HARNESS Quant（第三方研究引擎，`harness_quant/`），经反向代理收敛到 `/quant/` 前缀，作为「股票 · 研究引擎」子页的可选增强；其数据需用户经 Tushare 自行获取。
- **启动**：`bash start.sh`（前台启动工作台 uvicorn `$PORT`；HARNESS 为可选注释段，按需启用）。
- **发布**：`node <发布脚本>/publish.js --dir /workspace/finance-workbench --language python --install-cmd "" --start-cmd 'bash /workspace/finance-workbench/start.sh'`

> 说明：后端依赖（fastapi / uvicorn / requests 等）在运行环境已预装，`--install-cmd ""` 跳过依赖安装。

---

## 2. 目录结构

```
finance-workbench/
├── backend/
│   ├── app.py            # FastAPI 路由（页面 + 全部 /api/* + /quant 代理）
│   ├── collector.py      # 数据采集层（腾讯实时/分时 + 新浪日K + 东财估值/净值，无 mock）
│   ├── auth.py           # 多用户注册/登录与 token 校验
│   ├── holdings.json / watchlist.json  # 示例持仓 / 自选
│   └── data/             # 本地缓存
├── frontend/
│   ├── index.html        # 单页工作台（三大模块 + 子 Tab + K线/分时面板）
│   ├── login.html        # 登录页
│   └── echarts.min.js
├── harness_quant/        # DeepSeek HARNESS Quant（第三方，MIT，仅供研究学习，可选）
└── start.sh              # 启动入口
```

---

## 3. 四大模块功能

| 模块 | 子 Tab | 核心能力 |
|---|---|---|
| **📈 股票** | 行情自选 / 量化分析 / 持仓 / 形态选股 / 龙虎榜 / 研究引擎 | 实时+自选、K线+分时、均线筛选、量化体检/估值透视/动量榜/相关性矩阵（真实数据）、个股成本盈亏、Sequoia-X 形态选股（6 策略）、龙虎榜（上榜个股/营业部/买卖额）、多 Agent 投研（7 角色加权评级）、HARNESS 深链（可选）。 |
| **💰 基金·板块** | 基金 / 定投 / 板块 / 基金持仓 | 净值估值分位、折溢价、回撤波动、定投计算器、板块代表基金强弱、基金盈亏、隐形重仓检测（相关性）。 |
| **🌐 海外深研** | 财报分析 / 期权链 / SEC 文件 | 美股/港股年报财务指标（营收/净利润/ROE/毛利率/资产负债率，US$/HK$）；美股期权链与 SEC 文件（yfinance，联网环境出数、受限时优雅降级）。 |
| **🧭 我的工作台** | 计划 / 动态 / 任务 | 5 步上手（风险测评→资金规划→选基选股→建仓策略→定期复盘，含仓位测算与再平衡）；市场财经动态、板块强弱；盯盘提醒（条件触发）、调仓计划。 |

---

## 4. 行情 / K线模块

- **分时**：腾讯 `ifzq.gtimg.cn` 日内分钟级（价格 + 均价 + 分钟量能），时间轴标注 `09:30` 格式、tooltip 含时间/价格/均价/成交量，午休虚线分隔。
  - ⚠ 该接口在沙箱网络下**仅返回当日分时**（`date` 参数被忽略），故不支持"历史某天分时"；历史回看请用日K。
- **K线 / 历史**：新浪 `getKLineData` 日/月 K（腾讯 `fqkline` 在沙箱被 WAF 拦截后切换），含均线（MA5/10/20）、成交量、金叉/死叉标记；顶部铺满、高度自适应，支持 30/60/120 区间。
- **视觉规范**：**涨红跌绿**（中国市场约定）；金额默认 ¥/CNY、千分位、大数用万/亿；坐标轴/单位/图例/涨跌色全局统一。

---

## 5. 场外基金支持（净值走势 + 盘中估值降级）

场外开放式基金（如 `025506`）无连续盘中成交价，腾讯行情库不覆盖，分时线为空。工作台采用**三级降级链**（`drawIntraday`）：

1. **场内分时**（腾讯日内分钟）——有则直接渲染；
2. **A. 盘中估值**（第三方估算值，非成交价，`/api/fund_valuation`）——估算净值 + 估算涨跌幅 + 估值时间，快照卡片呈现；
3. **B. 净值走势**（东方财富 `lsjz` 真实每日净值，`/api/fund_nav`）——单位净值 + 累计净值线 + 日涨跌%柱（红涨绿跌）。

> - A 路径依赖第三方估值源，沙箱网络下该源被反爬拦截时返回 `ok:false` 并**优雅降级到 B**；B 为真实数据主路径。
> - 盘中估值为**估算值**，与真实成交价存在偏差，界面已标注"非成交价，仅供参考，不构成投资建议"。
> - 无数据时明确提示"暂无数据"，不编造填充。

新增后端接口：`GET /api/fund_nav?code=`、`GET /api/fund_valuation?code=`。

---

## 5.5 板块模块

- **板块涨跌**：以代表性 ETF 实时涨跌幅代替板块指数（腾讯 `qt.gtimg.cn` 真实可交易数据），覆盖半导体/消费/新能源/医药/银行/证券/军工/红利/沪深300/科创50。
- **行业板块主力资金流向**：东方财富行业板块实时数据（`/api/sector_flow`，含主力净流入、主力净占比、超大单净流入、成交额、换手率），红涨绿跌，按主力净流入降序。
  - ⚠ 该源在沙箱网络间歇可达，取数失败时面板**优雅降级显示「暂无数据」**，不编造；成功结果缓存 60 秒以降低请求频率。

新增后端接口：`GET /api/sector_flow?top=`、`GET /api/sectors_quotes`、`GET /api/sectors`。

---

## 6. 量化能力说明

### 6.1 原生量化分析（默认，无外部依赖）

「📈 股票 · 量化分析」子 Tab 内置完整量化能力，**全部基于真实行情计算、无 mock、无 404**：

- **量化体检**：MA5/10/20 + 金叉死叉、MACD、KDJ、RSI14、BOLL、动量(20/60日)、价格分位、年化波动、最大回撤。
- **估值透视**：市盈率TTM / 市净率 / PEG / 总市值 / 所属行业（东方财富估值分析）。
- **动量榜 / 强弱扫描**：20日动量% · RSI · 均线偏离，红涨绿跌。
- **相关性矩阵**：基于真实日K收益序列的相关系数热力图。
- **风险指标与技术面**：最大回撤 / 年化波动 / 夏普 + MACD / RSI / 布林；信号回测（MA5/MA10 均线策略历史验证）。

数据源：新浪日K（真实收盘价序列）、东方财富估值分析；取数失败一律显示「暂无数据」，不编造。

### 6.2 深度研究引擎（可选深链，DeepSeek HARNESS Quant）

集成自开源项目 [yuanwang589-dev/deepseek-harness-quant](https://github.com/yuanwang589-dev/deepseek-harness-quant)（MIT，仅供研究学习），作为「📈 股票 · 研究引擎」子页的可选增强。

- **接入方式**：HARNESS 量化决策台（Deck，`:8787`）经 `backend/app.py` 的反向代理统一收敛到 `/quant/` 前缀，规避其前端全部使用绝对根路径（`/api/`、`/dashboard*.html`）的问题。
- **前端入口**：「股票 · 研究引擎」子页提供深链 `/quant/deck.html`（新标签页打开），并附免责声明；其数据需用户经 Tushare 自行获取，本工作台不提供、不编造。
- **凭据已配置**：`harness_quant/harness/home/.credentials.yaml`（DeepSeek API Key）、`harness_quant/config/params.yaml`（`data.tushare_token`）。

### 已知环境限制（沙箱）

1. **DeepSeek AI 控制台无法在沙箱运行**：HARNESS 运行时（`@deepseek-ai/dsh@0.1.0-rc.6`）要求 **Node ≥ 22.19**，而沙箱为 Node 22.13.1；且 `nodejs.org` 被 TLS 阻断，无法下载 Node 头文件升级。`node-pty` 原生模块与 `zstd` 导出均因此不可用。**如需 AI 控制台，请在本地 Node ≥ 22.19 环境运行** `cd harness_quant && npm install && python launcher.py`。
2. **引擎需自备 A 股数据**：HARNESS 数据由用户经 Tushare 自行获取（系统不分发数据）。未提供 `data/bars.db` 时，决策台显示"未检测到 bars.db"的空研究台，属正常设计；配置 Tushare token 后按 `docs/快速开始.md` 拉取数据即可产出分析。
3. GitHub 在沙箱被 TLS 阻断，仓库经 `ghproxy.net` 镜像克隆获取。

---

## 7. 数据源与合规

| 数据 | 来源 | 说明 |
|---|---|---|
| 实时行情 / 分时 | 腾讯财经（`qt.gtimg.cn` / `ifzq.gtimg.cn`） | 延迟约 15 分钟（沙箱反爬层丢弃 push2/push2his） |
| 日K / 历史 | 腾讯 `fqkline` | 前复权 |
| 场外基金净值 | 东方财富 `lsjz` | 真实每日净值 |
| 场外基金档案 | 东方财富 `jbgk` | 经理/类型/费率/跟踪标的 |
| 量化引擎数据 | 用户经 Tushare 自备 | HARNESS 不分发数据 |

**合规红线**：数据造假 / 用过期值冒充实时；涨跌色写反（欧美红涨绿跌）；给出确定性"买入/卖出"承诺或夸大收益——一律禁止。所有买卖/收益/目标价/仓位相关展示均附"仅供参考，不构成投资建议"。

---

## 8. 部署与验证

```bash
# 本地预览
PORT=8000 bash start.sh
# 浏览器打开 http://127.0.0.1:8000  →  量化模块 http://127.0.0.1:8000/quant/deck.html

# 发布为在线应用（覆盖既有分享链接）
node <发布脚本>/publish.js --dir /workspace/finance-workbench --language python \
     --install-cmd "" --start-cmd 'bash /workspace/finance-workbench/start.sh'
```

验证要点：`/` 返回 200；`/quant/deck.html` 返回 200（决策台经代理可达）；`/api/fund_nav?code=025506` 返回真实净值序列；`/quant/api/system_live` 返回 JSON。

---

> 本文档于集成 HARNESS 与场外基金 A+B 降级链时重建，覆盖当前工作台全貌。阶段一至十四的历史细节如需追溯，请参考对应提交与代码注释。
