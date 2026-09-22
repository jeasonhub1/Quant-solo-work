# 交接文档（HANDOVER）— 基金炒股建议个人工作台

> 用途：新会话/新任务中，AI 或开发者读完本文件即可接手开发与运维。
> 生成时间：2026-09-11（HKT）

## 1. 项目是什么

个人投研/理财工作台（FastAPI + 单文件 SPA），四大顶层模块：
**📈 股票**（行情自选/量化分析/持仓/形态选股/龙虎榜/研究引擎/因子归因）、**💰 基金·板块**、**🌐 海外深研**（财报/期权/SEC）、**🧭 我的工作台**（总览/计划/动态/任务/推送）。

硬规范（必须遵守）：涨红跌绿；金额 ¥ 千分位/万亿；数据必须真实并标注来源+时间(HKT)，缺数标 `[MISSING]` 不编造；凡建议附"仅供参考，不构成投资建议"；地域表述规范。

## 2. 运行

```bash
cd /workspace/finance-workbench/backend
setsid nohup /root/.pyenv/versions/3.11.1/bin/python3 -m uvicorn app:app \
  --host 0.0.0.0 --port 8000 > /tmp/wb_uvicorn.log 2>&1 &
```

- 本地：`http://127.0.0.1:8000`；公网：`https://a50546580aca2b158.app.workbuddy.link`（发布为应用的映射，代码更新后需重新发布/重拉才同步公网）
- 保活：`quant_up.sh`（含 :8000 拉起逻辑）；`quant_supervisor.sh` 20s 轮询守护
- 登录：`login.html`，用户数据按用户隔离，存 backend/*.json

## 3. 鉴权

- 前端 localStorage 键 `finwb_token`；请求头 `X-Auth-Token`（线上网关拦截标准 Authorization，用自定义头透传）
- 生成 token：`python3 -c "import auth; print(auth.make_token('alice'))"`
- 当前 alice 的 token（历史生成，仍有效）：
  `alice.631da68908c75ed94e0987b0977e5361aadf7cf571d3f7da1895b2bf74b6c7e5`

## 4. 数据源状态（2026-09-11 实测，动态变化需随时复核）

| 数据 | 状态 | 说明 |
|---|---|---|
| 腾讯实时行情 qt.gtimg.cn | ✅ | 股票/ETF/指数批量实时 |
| 腾讯日K ifzq.gtimg.cn/appstock/app/kline/kline | ✅ | **K线主源**（9/10 修复接入） |
| 腾讯分时 ifzq minute/query | ✅ | 仅当日分时 |
| 新浪 K线 money.finance.sina.com.cn | ❌ | 9/10 起 WAF"拒绝访问"，仅作兜底 |
| 腾讯 fqkline/get、web.ifzq | ❌ | WAF JS 挑战页 |
| 东财 push2his K线 | ❌ | 沙箱内返回空 |
| baostock | ❌ | 9/10 起登录无响应（此前可用），K线历史/指标受影响 |
| akshare 东财（龙虎榜/美股港股财报） | ✅（偶发限流） | 失败会优雅降级 |
| yfinance（Yahoo） | ❌ | TLS 握手死，期权链/SEC 走降级标 [MISSING] |
| **衡泰多因子 xAsset** | ✅ | 因子归因模块数据源，见下 |

**衡泰多因子**：Token 存 `~/.workbuddy/.mfm_token`（当前值 `B1796905E183D0E154F74A6BAFD89DB7`，若失效在对话里说"授权多因子"重新注册，需提供单位/邮箱/手机号）。接口：`POST http://xasset.xquant.com:7084/xmfmAI/getMfmStockinfo`（周频W，股票因子暴露/残差收益）与 `/getMfmFactorRtn`（日频D，因子收益率），Header `AiToken`。仅支持 2023-01-01 以后数据。封装见 `backend/factor_model.py`。

## 5. 代码地图（backend/）

- `app.py` FastAPI 全部路由；`collector.py` 行情/K线/估值采集（K线双源：腾讯ifzq→新浪）
- `factor_model.py` 衡泰因子归因；`research_agents.py` 7角色投研（四流派/多空分布/五维雷达/辩论/仓位建议，含每角色 `logic` 分析思路）
- `research_watchlist.py` 研究自选+30分钟定时推送；`pusher.py`/`push_daemon.py` 推送
- `backtest_engine.py` 回测（T+1/费率/三sizing）；`sequoia.py` 形态选股；`longhubang.py` 龙虎榜
- `overseas_deep.py` 美股港股财报；`dash_rotation.py` 行业轮动仪表盘（路由 `/dash/rotation`，no-store）
- `a_daily.py`/`daily_history.py` 日报归档；`markets_us.py`/`markets_ap.py`/`markets_custom.py` 海外市场
- 用户数据（一并打包）：`daily_archive.json`、`research_watchlist.json`、`holdings.json`、`watchlist.json`、`daily_notes.json`

## 6. 前端（frontend/index.html，单文件 SPA ~1MB）

- 顶层模块 `data-module`，子页 `data-sub`，`showModule` 切换；子页进入时触发 `loadXxx()`（在 `sub-btn` 点击处理器里）
- `api()` 封装 fetch + X-Auth-Token；echarts 本地 `frontend/echarts.min.js`
- 图表 resize 统一在窗口 resize 处理器（含 `_raRadar/_ftExp/_ftDec/_ftRet/_corrChart`）
- 因子归因子页：`ftCode/ftBtn/ftMeta/ftExposure/ftDecomp/ftReturns`；配色 `FT_COLORS={pos红,neg绿}`
- 工作台总览仪表盘 iframe 指向 `/dash/rotation`（动态），30s 缓存破坏刷新（`dashRotFrame`）

## 7. 测试

```bash
cd backend && /root/.pyenv/versions/3.11.1/bin/python3 -m pytest ../tests/test_kline_source.py \
  ../tests/test_factor_model.py ../tests/test_research_logic.py ../tests/test_research_augur.py -q
```

⚠️ `tests/` 里部分旧 Playwright 测试（test_backtest/test_lhb/test_research 等）硬编码了旧地址/旧结构，**收集期会报超时错误**，与功能无关；前端 JS 校验用：提取无 `src` 的 `<script>` 后 `node --check`。端到端用 Python playwright（chromium headless，先往 localStorage 写 `finwb_token` 再进首页）。

## 8. 已知问题 / 注意

- 沙箱对公网财经源封锁是**动态的**：K线已做双源降级，若腾讯也封需再找可用源
- 公网实例与本地代码**不同步**：改完代码要重新发布"发布为应用"
- `harness_quant/`（2.3G）是独立的 DeepSeek HARNESS 实验（含 1.1G bars.db 行情库），工作台**不依赖**，未打包；bars.db 可用其脚本自 baostock 重建（baostock 恢复后）
- 回测/量化指标历史依赖 baostock，其恢复前相关功能可能降级为 [MISSING]

## 9. 新会话快速开始

1. 解压本包到 `/workspace/finance-workbench`
2. 恢复衡泰 token：`mkdir -p ~/.workbuddy && printf '%s' "B1796905E183D0E154F74A6BAFD89DB7" > ~/.workbuddy/.mfm_token`
3. 启动后端（见 §2），用 §3 token 登录/调试
4. 跑 §7 测试确认基线
5. 读 README.md 了解功能全貌
