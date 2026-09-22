"""个人金融理财工作台 · 后端服务（FastAPI）· v3。

新增：用户注册/登录（多用户数据隔离）、浅色专业投研风、四 Tab（资产/动态/计划/任务）。
"""
import os
import re
import asyncio
import requests
from datetime import datetime, timedelta, timezone
from fastapi import FastAPI, Request, Header, Depends, HTTPException, Query
from fastapi.responses import HTMLResponse, JSONResponse, FileResponse, Response
from fastapi.staticfiles import StaticFiles
import collector
import auth
# 全球市场模块（原生 · 真实行情，不依赖 HARNESS 量化决策台）
import markets_us
import markets_ap
import a_daily
import a_session
import markets_custom
import pusher
import push_daemon
import daily_history
import daily_notes
import a_overseas
import holdings_check
import checkup_render
import dash_rotation
import sequoia
import backtest_engine
import longhubang
import research_agents
import research_watchlist as wl
import overseas_deep
import factor_model
import etf_rotation
import time as _time
import threading


app = FastAPI(title="个人金融理财工作台")

HKT = timezone(timedelta(hours=8))     # 全站统一使用 HKT，避免服务器 UTC 造成日期错位

HERE = os.path.dirname(os.path.abspath(__file__))
FRONT = os.path.join(os.path.dirname(HERE), "frontend")
app.mount("/static", StaticFiles(directory=FRONT), name="static")


# ---------------- 推送守护自愈（后端兜底拉起） ----------------
# 背景：推送守护是一个独立常驻进程，沙箱休眠会把它静默杀掉（外部回收，无
# 异常堆栈）。它自己没有保活机制，一旦被杀，每天 8 点的推送就永久停摆且毫
# 无提示。后端由平台保活，因此让后端负责拉起它 —— 只要后端在，守护就在。
#
# 两层保障：
#   1) 后端启动时立即拉起一次
#   2) 后台协程每 60s 巡检，发现守护消失则重新拉起
# 守护以 start_new_session 启动，脱离后端会话，后端重启不会连带杀掉它。
DAEMON_WATCH_INTERVAL = 60      # 巡检间隔（秒）


async def _daemon_watchdog():
    while True:
        try:
            ok, msg = push_daemon.spawn()
            if not ok:
                print("[push-watchdog] 拉起失败：%s" % msg, flush=True)
        except Exception as e:
            print("[push-watchdog] 巡检异常：%s" % e, flush=True)
        await asyncio.sleep(DAEMON_WATCH_INTERVAL)


@app.on_event("startup")
async def _on_startup():
    try:
        ok, msg = push_daemon.spawn()
        print("[push-watchdog] 启动拉起：%s" % msg, flush=True)
    except Exception as e:
        print("[push-watchdog] 启动拉起异常：%s" % e, flush=True)
    asyncio.create_task(_daemon_watchdog())
    threading.Thread(target=_warmup_daily_cache, daemon=True).start()
    try:
        wl.start_scheduler()
    except Exception as e:
        print("[research-watchlist] 调度启动失败：%s" % e, flush=True)


# ---------------- 量化决策代理（DeepSeek HARNESS Quant Deck :8787） ----------------
# 说明：HARNESS 量化决策台为独立第三方研究引擎，绑定 127.0.0.1:8787。
# 经本代理统一收敛到 /quant/ 前缀，规避其前端全部使用绝对根路径(/api/、/dashboard*.html)的问题。
# 该引擎仅作研究学习用途，所有结论不构成投资建议；其数据由用户经 Tushare 自行获取。
HARNESS_DECK = "http://127.0.0.1:8787"
_HARNESS_REWRITES = [
    ('"/api/', '"/quant/api/'), ("'/api/", "'/quant/api/"), ("(/api/", "(/quant/api/"),
    ('href="/', 'href="/quant/'), ("href='/", "href='/quant/"),
    ('src="/', 'src="/quant/'), ("src='/", "src='/quant/"),
    ('action="/', 'action="/quant/'), ("action='/", "action='/quant/"),
    ("url(/", "url(/quant/"),
    ("'/dashboard", "'/quant/dashboard"), ('"/dashboard', '"/quant/dashboard'),
]
_HARNESS_TEXT_CT = ("text/html", "javascript", "text/css", "application/json")


def _rewrite_harness(body: str) -> str:
    for a, b in _HARNESS_REWRITES:
        body = body.replace(a, b)
    return body


@app.api_route("/quant/{path:path}", methods=["GET", "POST"])
async def quant_proxy(path: str, request: Request):
    target = path or "deck.html"
    url = f"{HARNESS_DECK}/{target}"
    if request.url.query:
        url += "?" + request.url.query
    headers = {k: v for k, v in request.headers.items()
               if k.lower() not in ("host", "connection", "content-length")}
    try:
        body = await request.body() if request.method == "POST" else None
        r = requests.request(request.method, url, headers=headers, data=body,
                             timeout=25, allow_redirects=True)
    except Exception as e:
        return HTMLResponse(
            content=f"<p style='padding:16px;color:#b42318'>量化决策模块暂不可用：{e}。"
                    f"请确认 HARNESS 量化决策台已启动（deck/deck_server.py）。</p>",
            status_code=502)
    ct = r.headers.get("content-type", "")
    loc = r.headers.get("location")
    if loc and loc.startswith("/") and not loc.startswith("/quant"):
        loc = "/quant" + loc
    if any(t in ct for t in _HARNESS_TEXT_CT):
        text = _rewrite_harness(r.content.decode("utf-8", "replace"))
        return Response(content=text, status_code=r.status_code,
                        media_type=ct.split(";")[0] or "text/html",
                        headers={"location": loc} if loc else None)
    return Response(content=r.content, status_code=r.status_code,
                    media_type=ct.split(";")[0] or None,
                    headers={"location": loc} if loc else None)


@app.get("/favicon.ico")
def favicon():
    """站点图标。

    页面已用 data-URI 声明了 SVG 图标，但 Chromium 仍会回退请求 /favicon.ico，
    未命中就往控制台打一条 404，干扰「零错误」排查。这里直接返回实体图标文件。
    """
    p = os.path.join(FRONT, "favicon.ico")
    if os.path.exists(p):
        return FileResponse(p, media_type="image/vnd.microsoft.icon",
                            headers={"Cache-Control": "public, max-age=86400"})
    return Response(status_code=204)


# ---------------- 每日日报缓存（避免公网每次同步 rebuild 超时 → 网关 504） ----------------
# 背景：build_message 串起指数/板块/资金流/美股/亚太等多个 requests（默认 timeout=15s），
#       无缓存时每次 /daily 请求都同步 rebuild（实测 7.7s），沙箱网络受限时冷启动更慢，
#       可能突破网关 30s 阈值触发 504。缓存 5 分钟，二次访问秒回；启动时后台预热填充。
_DAILY_CACHE = {}          # key(user) -> (ts, body)
_DAILY_TTL = 300           # 秒

def _daily_body_cached(user, mode="auto", scope="cn", force=False):
    """A股日报正文（含 meta 指标）。scope="cn" 为 A股纯净版：
    关掉美股板块/主题/亚太，并让 a_session 跳过海外小节 —— 海外内容
    已整体迁到 /overseas，避免同一份内容在两个页面重复出现。

    force=True 时忽略 5 分钟缓存、强制重新拉取并回写缓存（页面「刷新」按钮用）。
    """
    key = "%s|%s|%s" % (user or "public", mode or "auto", scope)
    now = _time.time()
    hit = _DAILY_CACHE.get(key)
    if not force and hit and now - hit[0] < _DAILY_TTL:
        return hit[1]
    body = pusher.build_message(user, {
        "enabled": True, "channel": "", "key": "", "time": "08:00",
        "mode": mode,
        "include_global": (scope != "cn"),      # A股页剔除 a_session 的海外小节
        "parts": {"daily": True,
                  "us": (scope != "cn"),        # 美股板块 → /overseas
                  "us_themes": (scope != "cn"),  # 美股主题 → /overseas
                  "ap": (scope != "cn"),        # 亚太指数 → /overseas
                  "custom": bool(user)},
    })
    # meta 必须在正文 build 之后取：此时 market_mood 的 90s 缓存是热的，
    # 取指数/涨跌/涨停几乎零额外耗时，不会把首屏拖到网关 30s 超时（504）。
    try:
        meta = _daily_meta()
    except Exception:
        meta = {}
    pack = {"md": body, "meta": meta}
    _DAILY_CACHE[key] = (now, pack)
    return pack


def _warmup_daily_cache():
    for m in ("auto", "morning", "evening"):
        try:
            _daily_body_cached(None, m)
        except Exception:
            pass
    try:
        _overseas_body_cached()
    except Exception:
        pass
    try:
        holdings_check.build_checkup_cached(None, "public|__default__")
    except Exception:
        pass


# ---------------- 海外板块缓存 ----------------
# 海外报告要额外调 npx（腾讯自选股）取港股/美股个股与投资日历，首次拉包较慢。
# 与主日报同策略：缓存 5 分钟 + 启动后台预热，避免首屏把网关拖到 30s 超时（504）。
_OVERSEAS_CACHE = {"ts": 0, "pack": None}
_OVERSEAS_TTL = 300


def _overseas_body_cached():
    """海外板块报告（{md, meta}）。TTL 缓存，冷启动由 _warmup_daily_cache 预热。"""
    now = _time.time()
    hit = _OVERSEAS_CACHE["pack"]
    if hit and now - _OVERSEAS_CACHE["ts"] < _OVERSEAS_TTL:
        return hit
    try:
        r = a_overseas.build_overseas_report()
        pack = {"md": r.get("markdown") or "", "meta": r.get("meta") or {},
                "as_of": r.get("as_of")}
    except Exception as e:
        pack = {"md": "# 海外板块\n\n海外板块生成失败：%s" % e, "meta": {},
                "as_of": None}
    _OVERSEAS_CACHE["ts"] = now
    _OVERSEAS_CACHE["pack"] = pack
    return pack


@app.get("/daily", response_class=HTMLResponse)
def daily_public_page(token: str = None, md: str = None, date: str = None,
                      mode: str = None, refresh: str = None):
    """每日复盘 · 公网日报页（固定链接，免登录可直接打开/分享）。

    用法：
        /daily              —— 按时段自动：早间=晨报，其余=复盘
        /daily?mode=morning —— 强制晨报模板（隔夜外盘 + 昨日回顾 + 今日看点）
        /daily?mode=evening —— 强制复盘模板（情绪温度 + 资金主线 + 涨停梯队 + 策略）
        /daily?token=xxx    —— 追加你自己的自定义关注（需要用工作台令牌）
        /daily.md           —— 下载 Markdown（便于手动导入腾讯文档等）

    隐私：未带 token 时只输出公开市场数据，绝不包含任何个人持仓/自选。
    """
    user = None
    if token:
        try:
            user = auth.verify_token(token.replace("Bearer ", "").strip())
        except Exception:
            user = None

    # 历史归档日视图：/daily?date=YYYY-MM-DD 回看该日已存档日报
    if date:
        arch = daily_history.get(date)
        if arch and arch.get("markdown"):
            arch_md = arch["markdown"]
            if str(md).lower() in ("1", "true", "yes"):
                md_out = arch_md
                notes_md = daily_notes.to_markdown(date)
                if notes_md:
                    md_out = md_out.rstrip() + "\n\n" + notes_md
                return Response(
                    content=md_out, media_type="text/markdown; charset=utf-8",
                    headers={"Content-Disposition":
                             'attachment; filename="daily-%s.md"' % date})
            return HTMLResponse(_daily_html(
                arch_md, user, as_of=arch.get("as_of"),
                scope="历史归档日报 · %s" % date,
                extra_meta=" · 本页为 %s 历史快照" % date,
                title="历史归档日报 · %s" % date, subtitle="历史快照回看",
                show_toc=False, show_dash=False, notes_date=date))
        # 有归档索引但无正文 / 无归档 → 明确提示，不回退到最新日报
        msg = ("该日（%s）暂无归档日报正文：仅保留最近 %d 日快照，"
               "且需当日曾成功生成正文。" % (date, daily_history.KEEP_DAYS))
        return HTMLResponse(_daily_html(
            "# 一周日报归档\n\n> %s\n\n返回：[一周日报归档](/daily_history) · [最新日报](/daily)"
            % msg, scope="历史归档 · %s" % date,
            extra_meta=" · 本页为 %s 历史快照" % date,
            title="历史归档 · %s" % date, subtitle="暂无正文",
            show_toc=False, show_dash=False, notes_date=""))

    try:
        pack = _daily_body_cached(user, mode, force=bool(refresh))
    except Exception as e:
        pack = {"md": "# 每日复盘\n\n日报生成失败：%s" % e, "meta": {}}
    body, meta = pack.get("md") or "", pack.get("meta") or {}

    if str(md).lower() in ("1", "true", "yes"):
        today = datetime.now(HKT).strftime("%Y-%m-%d")
        md_out = _normalize_md(body)
        notes_md = daily_notes.to_markdown(today)
        if notes_md:
            md_out = md_out.rstrip() + "\n\n" + notes_md
        return Response(
            content=md_out, media_type="text/markdown; charset=utf-8",
            headers={"Content-Disposition":
                     'attachment; filename="daily-%s.md"' % today})

    # 顶部标注当前模板，并给出手动切换入口（自动模式才显示切换，手动模式显示「回到自动」）
    try:
        ses = a_session.session_of()
    except Exception:
        ses = {"title": "每日复盘", "mode": "auto", "phase": ""}
    # 当前「实际生效」的模板：手动指定以 mode 为准，否则用 a_session 按时段判定。
    # 这样即使处于自动模式，也能正确高亮当前到底是晨报还是复盘。
    eff = mode if mode in ("morning", "evening") else (ses.get("mode") or "auto")

    def _sw(label, href, on):
        """切换项：当前生效的高亮为不可点文字，其余为可点链接。"""
        return ('<b class="sw-on">%s</b>' % label) if on \
            else ('<a href="%s">%s</a>' % (href, label))

    # 三个入口常驻（旧版手动模式下只剩「回到自动」，导致在晨报里没法直接切复盘）
    if mode in ("morning", "evening"):
        badge = "手动指定：%s模板" % ("晨报" if mode == "morning" else "复盘")
    else:
        badge = "自动判定：%s（%s）" % (ses.get("title"), ses.get("phase"))
    sw = (_sw("自动", "/daily", mode not in ("morning", "evening"))
          + ' · ' + _sw("晨报模板", "/daily?mode=morning", eff == "morning")
          + ' · ' + _sw("复盘模板", "/daily?mode=evening", eff == "evening"))
    # 页面互链：A股日报 ↔ 海外板块 ↔ 持仓体检
    sw += (' ｜ 市场：<b>A股</b> · '
           '<a href="/overseas">海外板块</a> · '
           '<a href="/checkup">持仓体检</a>')
    title = (("A股晨报" if mode == "morning" else "A股复盘")
             if mode in ("morning", "evening") else (ses.get("title") or "每日复盘"))
    return HTMLResponse(_daily_html(body, user, extra_meta=" · " + badge,
                                    switch_html=sw, title=title,
                                    subtitle="%s · %s" % (ses.get("title") or "每日复盘",
                                                          ses.get("phase") or "—"),
                                    summary=meta,
                                    notes_date=datetime.now(HKT).strftime("%Y-%m-%d"),
                                    show_refresh=(date is None)))


@app.get("/daily.md")
def daily_public_md(token: str = None, mode: str = None):
    """公网日报的 Markdown 下载（便于导入腾讯文档 / Notion 等）。"""
    return daily_public_page(token=token, md="1", mode=mode)


@app.get("/dash/rotation", response_class=HTMLResponse)
def dash_rotation_page():
    """行业轮动与资金流向仪表盘（动态版）。

    原 /static/sector_rotation_dashboard.html 是 2026-09-04 的静态快照，数据写死、
    不会更新。此处复用同一套模板，但 DATA 段由服务端用当日真实数据装配
    （指数 / 成交额 / 涨跌家数 / 涨停跌停 / 16 行业主力资金流），因此页面每次刷新
    都会拿到最新数据。取不到的字段一律 [MISSING]，绝不估算。
    """
    try:
        # no-store：仪表盘需每次回源取当日真实行情，禁止浏览器/代理缓存旧快照
        return HTMLResponse(dash_rotation.render_html(),
                            headers={"Cache-Control": "no-store, must-revalidate"})
    except Exception as e:
        return HTMLResponse(
            "<html><body style='font:14px sans-serif;padding:20px'>"
            "仪表盘加载失败：%s</body></html>" % e, status_code=200)


@app.get("/overseas", response_class=HTMLResponse)
def overseas_page(token: str = None, md: str = None):
    """海外板块日报 · 公网页面（与 /daily A股日报平行，免登录可分享）。

    覆盖全球指数 / 商品汇率 / 美股板块 / 美股主题 / 亚太日韩 / 港股美股明星股 /
    海外投资日历。深色终端风、目录、KPI 卡片、复盘笔记与 /daily 完全一致。

    用法：
        /overseas      —— 海外板块日报
        /overseas.md   —— 下载 Markdown
    """
    user = None
    if token:
        try:
            user = auth.verify_token(token.replace("Bearer ", "").strip())
        except Exception:
            user = None

    try:
        pack = _overseas_body_cached()
    except Exception as e:
        pack = {"md": "# 海外板块\n\n海外板块生成失败：%s" % e, "meta": {},
                "as_of": None}
    body, meta = pack.get("md") or "", pack.get("meta") or {}

    if str(md).lower() in ("1", "true", "yes"):
        today = datetime.now(HKT).strftime("%Y-%m-%d")
        md_out = _normalize_md(body)
        notes_md = daily_notes.to_markdown(today)
        if notes_md:
            md_out = md_out.rstrip() + "\n\n" + notes_md
        return Response(
            content=md_out, media_type="text/markdown; charset=utf-8",
            headers={"Content-Disposition":
                     'attachment; filename="overseas-%s.md"' % today})

    glob = (meta or {}).get("glob") or []
    sw = ('市场：<a href="/daily">A股</a> · <b>海外板块</b> · '
          '<a href="/checkup">持仓体检</a>')
    return HTMLResponse(_daily_html(
        body, user,
        scope="海外板块 · 全球指数 / 美股 / 亚太 / 商品",
        extra_meta=" · 延时行情",
        switch_html=sw,
        title="海外板块",
        subtitle="全球市场日报",
        cards_html=_build_overseas_cards(glob),
        show_dash=False,           # A股行业轮动仪表盘不挂在海外页
        notes_date=datetime.now(HKT).strftime("%Y-%m-%d")))


@app.get("/overseas.md")
def overseas_md(token: str = None):
    """海外板块 Markdown 下载。"""
    return overseas_page(token=token, md="1")


# ---------------- 每日「持仓体检」 ----------------
# 逐只诊断估值/基本面/资金/技术，给保留或减仓判断；再从组合视角看集中度、
# 相关性与整体风险，输出加减仓优先级。数据源与日报一致（腾讯自选股公开行情）。
_CHECKUP_CACHE = {"ts": 0, "html": None, "key": None, "data": None}
_CHECKUP_TTL = 300


def _parse_codes_param(s):
    """解析 ?codes= 参数。

    格式：代码[:份额[:成本]]，逗号分隔。
      sh600519:100:1600   → 100 股，成本 1600
      sz300750            → 只填代码：份额记 0，权重按等权处理
    """
    out = []
    for seg in (s or "").split(","):
        p = [x.strip() for x in seg.split(":") if x.strip() != ""]
        if not p:
            continue
        out.append({"code": p[0].lower(), "name": p[0].lower(),
                    "shares": holdings_check._f(p[1]) if len(p) > 1 else 0.0,
                    "cost": holdings_check._f(p[2]) if len(p) > 2 else None,
                    "type": "", "buy_date": ""})
    return out


@app.get("/checkup", response_class=HTMLResponse)
def checkup_page(token: str = None, codes: str = None, refresh: str = None):
    """每日持仓体检单页（自动读取登录账号的真实持仓）。

        /checkup                自动：已登录 → 读该账号持仓；未登录 → 公开样例持仓
        /checkup?token=xxx      用工作台令牌读取对应用户持仓（页内也会自动从本机登录态取）
        /checkup?codes=...      临时指定持仓（代码:份额:成本），优先级最高
        /checkup?refresh=1      强制重算（默认缓存 5 分钟）

    持仓为空时自动回退到该账号的自选股，并在页面顶部如实标注诊断对象。
    """
    user = None
    if token:
        try:
            user = auth.verify_token(token.replace("Bearer ", "").strip())
        except Exception:
            user = None
    key = "%s|%s" % (user or "public", codes or "__default__")
    now = _time.time()
    if (not refresh and _CHECKUP_CACHE["html"] and _CHECKUP_CACHE["key"] == key
            and now - _CHECKUP_CACHE["ts"] < _CHECKUP_TTL):
        return HTMLResponse(_CHECKUP_CACHE["html"])

    if codes:
        hs = _parse_codes_param(codes)
        src = {"type": "codes", "user": user,
               "note": "按 URL 参数指定的临时持仓诊断（份额与成本以参数为准）。"}
    else:
        hs, stype, note = holdings_check.load_user_holdings(user)
        src = {"type": stype, "user": user, "note": note}

    try:
        d = holdings_check.build_checkup(hs)
    except Exception as e:
        return HTMLResponse(
            "<p style='padding:24px;color:#f6465d;font:15px sans-serif'>"
            "持仓体检生成失败：%s</p>" % e, status_code=200)
    d["source"] = src
    html = checkup_render.render_html(d)
    _CHECKUP_CACHE.update({"ts": now, "html": html, "key": key, "data": d})
    return HTMLResponse(html)


@app.get("/api/checkup")
def api_checkup(token: str = None, codes: str = None):
    """持仓体检原始数据（JSON），便于二次分析或接入别处。

    带 token 时读取该账号真实持仓（空则回退自选股），不带则用公开样例。
    """
    user = None
    if token:
        try:
            user = auth.verify_token(token.replace("Bearer ", "").strip())
        except Exception:
            user = None
    if codes:
        hs, stype, note = _parse_codes_param(codes), "codes", "URL 临时持仓"
    else:
        hs, stype, note = holdings_check.load_user_holdings(user)
    try:
        d = holdings_check.build_checkup_cached(hs, key="%s|%s" % (user or "public",
                                                                   codes or "__default__"))
    except Exception as e:
        return JSONResponse({"ok": False, "reason": str(e),
                             "disclaimer": holdings_check.DISCLAIMER})
    d["source"] = {"type": stype, "user": user, "note": note}
    return JSONResponse(d)


# ---------------- 日报页 HTML 渲染 · 深色金融终端风 ----------------
# 模板用 @@TOKEN@@ 占位符 + replace 填充，而不是 % 格式化：
# 后者要求模板里每个 CSS 的百分号都写成 %%，历史上多次因漏写引发 ValueError。
_DAILY_TPL = """<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>@@TITLE@@ · @@DATE_SHORT@@</title>
<link rel="icon" href="/favicon.ico">
<style>
:root{--bg:#0b0e14;--panel:#121826;--panel2:#171e30;--line:#242c3d;--line2:#1b2231;
      --tx:#e6ecf5;--tx2:#c3cddc;--sub:#8797ad;--up:#f6465d;--down:#13c08a;
      --link:#5aa9ff;--accent:#2f6fed;--warn:#f0b429}
.up{color:var(--up);font-weight:600}
.down{color:var(--down);font-weight:600}
*{box-sizing:border-box}
html{scroll-behavior:smooth}
body{margin:0;color:var(--tx);background:#0b0e14;
     background-image:radial-gradient(900px 420px at 12% -8%,rgba(47,111,237,.16),transparent 60%),
                      radial-gradient(700px 380px at 92% 0%,rgba(19,192,138,.09),transparent 62%);
     background-attachment:fixed;
     font:15px/1.75 -apple-system,BlinkMacSystemFont,"PingFang SC","Microsoft YaHei",sans-serif}
a{color:var(--link);text-decoration:none}
a:hover{text-decoration:underline}
.wrap{max-width:1180px;margin:0 auto;padding:22px 18px 64px}
.wrap.toced{display:grid;grid-template-columns:minmax(0,1fr) 210px;gap:20px;align-items:start}
.main{grid-column:1;grid-row:1;min-width:0}
.side{grid-column:2;grid-row:1;position:sticky;top:18px}
@media(max-width:1024px){.wrap.toced{grid-template-columns:minmax(0,1fr)}
  .side{grid-column:1;grid-row:1;position:static}
  .main{grid-row:2}
  .toc{display:flex;flex-wrap:wrap;gap:6px}
  .toc .t{width:100%}
  .toc a{display:inline-block;border:1px solid var(--line);background:#1b2333}}

.hd{background:linear-gradient(180deg,rgba(23,30,48,.92),rgba(18,24,38,.92));
    border:1px solid var(--line);border-radius:14px;padding:17px 20px 15px;margin-bottom:14px}
.hd h1{font-size:21px;margin:0 0 5px;letter-spacing:.5px}
.hd h1 .dot{display:inline-block;width:8px;height:8px;border-radius:50%;background:var(--up);
    margin-right:9px;vertical-align:middle;box-shadow:0 0 0 4px rgba(246,70,93,.18)}
.hd .sub{color:var(--sub);font-size:12.8px;line-height:1.75}
.chips{margin-top:10px;display:flex;flex-wrap:wrap;gap:6px}
.chip{background:#1b2333;border:1px solid var(--line);color:var(--tx2);
      border-radius:999px;padding:3px 11px;font-size:12px}
/* 切换栏「当前生效项」高亮：让用户一眼看到自己在晨报还是复盘 */
.sw-on{display:inline-block;background:var(--accent);color:#fff;border-radius:999px;
       padding:2px 10px;font-size:12px;font-weight:600;vertical-align:1px}
.rf{display:inline-block;vertical-align:1px}
.rf-btn{margin-left:10px;background:linear-gradient(180deg,#2b6cff,#1f5ae6);
        color:#fff;border:1px solid rgba(255,255,255,.16);border-radius:999px;
        padding:3px 13px;font-size:12.5px;font-weight:600;cursor:pointer;
        transition:filter .15s,opacity .15s}
.rf-btn:hover{filter:brightness(1.1)}
.rf-btn:active{filter:brightness(.92)}
.rf-btn:disabled{opacity:.6;cursor:progress}

.cards{display:grid;grid-template-columns:repeat(5,minmax(0,1fr));gap:10px;margin:0 0 16px}
.kpi{background:linear-gradient(180deg,var(--panel2),var(--panel));
     border:1px solid var(--line);border-radius:12px;padding:11px 14px 12px}
.kpi .k{font-size:11.5px;color:var(--sub);letter-spacing:.4px;white-space:nowrap;
        overflow:hidden;text-overflow:ellipsis}
.kpi .v{font-size:20px;font-weight:700;margin-top:5px;font-variant-numeric:tabular-nums;
        letter-spacing:.3px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.kpi .s{font-size:11.5px;color:var(--sub);margin-top:3px;white-space:nowrap;
        overflow:hidden;text-overflow:ellipsis}
.kpi .sep{color:var(--sub);margin:0 4px;font-weight:400}
@media(max-width:900px){.cards{grid-template-columns:repeat(2,minmax(0,1fr))}}

.bodyx{background:var(--panel);border:1px solid var(--line);border-radius:14px;
       padding:4px 22px 22px}
.bodyx h1{font-size:20px;margin:20px 0 8px}
.bodyx h2{font-size:16.5px;margin:30px 0 12px;padding:7px 0 7px 12px;
    border-left:3px solid var(--accent);border-radius:0 6px 6px 0;
    background:linear-gradient(90deg,rgba(47,111,237,.14),transparent 70%);
    scroll-margin-top:14px}
.bodyx h3{font-size:14.5px;margin:18px 0 8px;color:#dbe4f0}
.bodyx blockquote{margin:10px 0;padding:9px 14px;background:#141b29;
    border-left:3px solid var(--warn);border-radius:0 8px 8px 0;
    color:var(--tx2);font-size:13.5px}
.bodyx ul{padding-left:20px}
.bodyx li{margin:5px 0}
.bodyx hr{border:0;border-top:1px solid var(--line2);margin:24px 0}
.bodyx code{background:#1b2333;padding:1px 6px;border-radius:4px;font-size:13px;color:#9fd0ff}
.bodyx pre{background:#101724;border:1px solid var(--line);border-radius:8px;
    padding:12px;overflow-x:auto;font-size:13px}
.bodyx strong{color:#fff}

.tblwrap{max-height:62vh;overflow:auto;border:1px solid var(--line);
         border-radius:10px;margin:12px 0}
table{width:100%;border-collapse:separate;border-spacing:0;font-size:13.5px}
th{position:sticky;top:0;z-index:2;background:#1a2233;color:#cfd9e8;font-weight:600;
   text-align:left;padding:9px 12px;border-bottom:1px solid var(--line);white-space:nowrap}
td{padding:8px 12px;border-bottom:1px solid var(--line2);color:var(--tx2)}
tbody tr:nth-child(even) td{background:#151c2b}
tbody tr:hover td{background:#1b2436}
td.num,th.num{text-align:right;font-variant-numeric:tabular-nums}

.zt-list{display:grid;grid-template-columns:repeat(auto-fill,minmax(212px,1fr));
         gap:10px;margin:12px 0}
.zt{background:var(--panel2);border:1px solid var(--line);border-radius:10px;padding:11px 13px}
.zt .lbc{display:inline-block;background:rgba(246,70,93,.14);color:#ff8494;
    border:1px solid rgba(246,70,93,.32);border-radius:6px;padding:1px 7px;
    font-size:11.5px;margin-right:6px;vertical-align:1px}
.zt .nm{font-weight:600;font-size:14.5px;color:#fff}
.zt .row{margin-top:7px;font-size:12.5px;color:var(--sub);
    display:flex;justify-content:space-between;gap:8px}
.zt .pct{font-size:15px;font-weight:700;font-variant-numeric:tabular-nums}
.zt .row2{margin-top:4px}

.news-tl{position:relative;margin:14px 0 6px}
.news-tl::before{content:"";position:absolute;left:69px;top:8px;bottom:8px;width:1px;
    background:linear-gradient(180deg,transparent,var(--line) 12%,var(--line) 88%,transparent)}
.nl{position:relative;display:grid;grid-template-columns:56px 1fr;gap:13px;padding:7px 0}
.nl+.nl{border-top:1px dashed var(--line2)}
.nt{color:var(--sub);font-size:12.5px;font-variant-numeric:tabular-nums;
    text-align:right;padding-top:2px}
.nx{position:relative;padding-left:15px;font-size:13.8px;color:var(--tx2);line-height:1.7}
.nx::before{content:"";position:absolute;left:0;top:9px;width:7px;height:7px;border-radius:50%;
    background:var(--accent);box-shadow:0 0 0 3px rgba(47,111,237,.18)}

.toc{background:var(--panel);border:1px solid var(--line);border-radius:12px;padding:12px}
.toc .t{font-size:11.5px;color:var(--sub);letter-spacing:1.5px;margin:0 0 8px;padding-left:4px}
.toc a{display:block;padding:6px 10px;border-radius:8px;color:var(--tx2);
    font-size:13px;line-height:1.45;border-left:2px solid transparent}
.toc a:hover{background:#1b2333;color:#fff;text-decoration:none;border-left-color:var(--accent)}

.embed-sec{margin-top:30px;padding-top:20px;border-top:1px solid var(--line2)}
.embed-sec h2{margin-top:0;border-left-color:var(--down);
    background:linear-gradient(90deg,rgba(19,192,138,.12),transparent 70%)}
.embed-note{color:var(--sub);font-size:12.5px;margin:4px 0 12px}
iframe.dash{width:100%;height:1800px;border:1px solid var(--line);border-radius:12px;
    background:#070b12}

/* 我的复盘笔记 */
.notes{margin-top:30px}
.notes .nt-list{margin:12px 0}
.nt{background:var(--panel2);border:1px solid var(--line);border-left:3px solid var(--warn);
    border-radius:0 10px 10px 0;padding:10px 14px;margin-bottom:8px}
.nt .nt-h{display:flex;align-items:center;gap:8px;font-size:12px;color:var(--sub);
    margin-bottom:4px;flex-wrap:wrap}
.nt .tag-mini{background:rgba(245,158,11,.14);color:var(--warn);
    border:1px solid rgba(245,158,11,.32);border-radius:5px;padding:0 7px;font-size:11.5px}
.nt .tag-mini.op{background:rgba(47,111,237,.14);color:#7db1ff;border-color:rgba(47,111,237,.34)}
.nt .tag-mini.pl{background:rgba(19,192,138,.13);color:#4fd6a8;border-color:rgba(19,192,138,.32)}
.nt .nt-x{margin-left:auto;color:var(--sub);cursor:pointer;font-size:12px}
.nt .nt-x:hover{color:var(--down);text-decoration:none}
.nt .nt-b{font-size:14px;color:var(--tx);line-height:1.7;white-space:pre-wrap;word-break:break-word}
.nt-empty{color:var(--sub);font-size:13px;padding:10px 0}
.nform{background:#141b29;border:1px solid var(--line);border-radius:12px;padding:12px 14px}
.nform .nrow{display:flex;gap:8px;align-items:center;flex-wrap:wrap;margin-top:8px}
.nform input,.nform select,.nform textarea{
    background:#0f1523;border:1px solid var(--line);color:var(--tx);border-radius:8px;
    padding:7px 10px;font-size:13.5px;font-family:inherit;outline:none}
.nform input:focus,.nform select:focus,.nform textarea:focus{border-color:var(--accent)}
.nform textarea{width:100%;resize:vertical;line-height:1.6}
.nform input#noteAuthor{width:110px}
.nform button{background:var(--accent);border:0;color:#fff;border-radius:8px;
    padding:7px 16px;font-size:13.5px;cursor:pointer;font-family:inherit}
.nform button:hover{filter:brightness(1.12)}
.nform button.ghost{background:transparent;border:1px solid var(--line);color:var(--tx2)}
.hint{color:var(--sub);font-size:12px}
.hint.err{color:var(--down)}

.foot{margin-top:20px;padding-top:14px;border-top:1px solid var(--line2);
      color:var(--sub);font-size:12.5px;line-height:1.9}
/* 兼容 /daily_history 与归档页复用的旧类名 */
.card{background:var(--panel);border:1px solid var(--line);border-radius:14px;padding:18px 20px}
.meta{color:var(--sub);font-size:13px;margin-bottom:16px;padding-bottom:12px;
      border-bottom:1px solid var(--line2)}
.tag{display:inline-block;background:#1b2333;border:1px solid var(--line);color:var(--tx2);
     border-radius:999px;padding:2px 10px;font-size:12px;margin-right:6px}
.switch{margin-top:8px;font-size:13px}
.switch a{margin-right:4px}
@media(max-width:600px){.wrap{padding:14px 10px 40px}
  .hd{padding:14px 14px 12px}.hd h1{font-size:18px}
  .bodyx{padding:4px 14px 18px}.card{padding:14px}}
</style></head><body><div class="wrap@@WRAPCLASS@@">
<aside class="side">@@TOC@@</aside>
<main class="main">
<div class="hd" id="top">
  <h1><span class="dot"></span>@@TITLE@@</h1>
  <div class="sub">@@SUBTITLE@@ · 生成时间 <span id="genTime">@@NOW@@</span>@@META@@ <span class="rf">@@REFRESH@@</span></div>
  <div class="chips">
    <span class="chip">数据来源：东方财富（延时行情）/ 新浪财经 / 腾讯行情</span>
    <span class="chip">@@SCOPE@@</span>
    <span class="chip">模板切换：@@SWITCH@@</span>
  </div>
</div>
@@CARDS@@
<div class="bodyx">
@@BODY@@
@@NOTES@@
@@DASH@@
<div class="foot">
  以上为对公开行情的客观统计，<b>仅供参考，不构成投资建议</b>，亦非收益承诺或买卖依据。<br>
  数据可能存在延迟；分项缺失时以「暂无数据」标注，不做任何推测或填充。<br>
  <a href="/daily.md">下载 Markdown</a> · <a href="/daily_history">一周日报归档</a> · <a href="/daily">回到最新</a> · <a href="/">工作台</a>
</div>
</div>
</main></div>
@@SCRIPT@@
</body></html>"""

def _dash_html():
    """行业轮动仪表盘嵌入块。

    早先这里 iframe 指向 /static/sector_rotation_dashboard.html —— 那是 2026-09-04
    生成的**静态快照**（DATA 写死、无 fetch），所以页面怎么刷新它都不变。
    现改为指向 /dash/rotation（服务端用当日真实数据渲染），页面刷新即仪表盘刷新；
    标题日期也随当天走，不再出现「写着 9-04、数据是今天」的矛盾。
    """
    d = datetime.now(HKT).strftime("%Y-%m-%d")
    return ("""<div class="embed-sec" id="dash">
  <h2>行业轮动与资金流向监控</h2>
  <p class="embed-note">数据日期 %s（实时）· 来源：腾讯实时行情 / 东方财富主力资金；
    北向数据源本环境不可达，以 [MISSING] 标注、不做估算。涨红跌绿，仅供参考，不构成投资建议。</p>
  <iframe class="dash" src="/dash/rotation" title="行业轮动仪表盘"
          loading="lazy"></iframe>
</div>""" % d)

_AUTO_JS = """<script>(function(){
 var k='daily_scroll';
 try{var s=sessionStorage.getItem(k);if(s){window.scrollTo(0,parseFloat(s)||0);}}catch(e){}
 window.addEventListener('scroll',function(){try{sessionStorage.setItem(k,String(window.scrollY));}catch(e){}},{passive:true});
 setTimeout(function(){try{sessionStorage.setItem(k,String(window.scrollY));}catch(e){}location.reload();},300000);
})();</script>"""

_REFRESH_JS = """<script>(function(){
 var b=document.getElementById('rfBtn'); if(!b) return;
 b.addEventListener('click', function(){
   if(b.disabled) return;
   b.disabled=true; var old=b.textContent; b.textContent='刷新中…';
   try{
     var u=new URL(location.href, location.origin);
     u.searchParams.set('refresh','1');     // 强制重算最新行情
     u.searchParams.delete('date');         // 归档视图不刷新最新
     location.href=u.toString();
   }catch(e){ b.disabled=false; b.textContent=old; }
 });
})();</script>"""


def _yi_amount(a):
    """成交额（元）→ 中文单位。取不到返回 —。"""
    try:
        a = float(a or 0)
    except Exception:
        return "—"
    if a <= 0:
        return "—"
    if a >= 1e12:
        return "%.2f 万亿" % (a / 1e12)
    if a >= 1e8:
        return "%.0f 亿" % (a / 1e8)
    return "%.0f 万" % (a / 1e4)


def _daily_meta():
    """顶部 KPI 卡片的原始数据。

    必须在正文 build 之后立刻调用：此时 market_mood 的 90s 缓存是热的，
    几乎不产生额外网络耗时，不会把首屏拖到网关 30s 超时（504）。
    任何一项取不到即为 None，卡片显示 —，绝不编造。
    """
    out = {}
    try:
        import market_mood as _mm
        idx = _mm.get_indices() or []
        if idx:
            out["index"] = {"name": idx[0].get("name"),
                            "price": idx[0].get("price"),
                            "pct": idx[0].get("pct")}
        br = _mm.get_breadth() or {}
        if br.get("total"):
            out["breadth"] = {"up": br.get("up"), "down": br.get("down"),
                              "total": br.get("total")}
        out["turnover"] = br.get("amount")
        lim = _mm.get_limit_stats() or {}
        out["limit"] = {"zt": lim.get("zt"), "dt": lim.get("dt"),
                        "zb": lim.get("zb"), "seal_rate": lim.get("seal_rate"),
                        "max_lbc": lim.get("max_lbc")}
        try:
            out["mood"] = a_session.mood_score(br, lim)
        except Exception:
            pass
    except Exception:
        pass
    return out


def _build_cards(summary):
    """顶部关键指标卡片：指数 / 成交 / 涨跌 / 涨停 / 情绪。无数据则整块不渲染。"""
    s = summary or {}
    cells = []

    idx = s.get("index") or {}
    pct = idx.get("pct")
    pcls = "up" if (pct or 0) > 0 else ("down" if (pct or 0) < 0 else "")
    pstr = ("%+.2f%%" % pct) if isinstance(pct, (int, float)) else "—"
    price = idx.get("price")
    cells.append((
        idx.get("name") or "上证指数",
        ("%.2f" % price) if isinstance(price, (int, float)) else "—",
        '<span class="%s">%s</span>' % (pcls, pstr), pcls))

    cells.append(("两市成交额", _yi_amount(s.get("turnover")),
                  "沪市 + 深市（延时口径）", ""))

    br = s.get("breadth") or {}
    up, dn = br.get("up"), br.get("down")
    if up is not None and dn is not None:
        v = ('<span class="up">%d</span><span class="sep">/</span>'
             '<span class="down">%d</span>' % (up, dn))
        sub = "全市场 %d 只" % br["total"] if br.get("total") else "—"
    else:
        v, sub = "—", "暂无数据"
    cells.append(("涨跌家数", v, sub, ""))

    lim = s.get("limit") or {}
    zt = lim.get("zt")
    bits = []
    if lim.get("seal_rate") is not None:
        bits.append("封板率 %.1f%%" % lim["seal_rate"])
    if lim.get("max_lbc"):
        bits.append("最高 %d 板" % lim["max_lbc"])
    if lim.get("dt") is not None:
        bits.append("跌停 %d" % lim["dt"])
    cells.append(("涨停家数", ("%d 家" % zt) if zt is not None else "—",
                  " · ".join(bits) or "暂无数据", ""))

    mood = s.get("mood") or {}
    mlabel = mood.get("label")
    mscore = mood.get("score")
    mcls = ""
    if isinstance(mscore, (int, float)):
        mcls = "up" if mscore >= 55 else ("down" if mscore < 45 else "")
    cells.append(("情绪温度", mlabel or "—",
                  ("评分 %d/100" % mscore) if isinstance(mscore, (int, float)) else "暂无数据",
                  mcls))

    return _render_card_cells(cells)


def _render_card_cells(cells):
    """把 (标签, 值, 副标题, 涨跌class) 元组列表渲染成 KPI 卡片网格。

    抽出来是为了让 /overseas 复用同一套卡片样式 —— 海外页的指标
    （标普/恒生/黄金/美元指数）与 A股页完全不同，但排版必须一致。
    """
    html = "".join(
        '<div class="kpi"><div class="k">%s</div>'
        '<div class="v %s">%s</div><div class="s">%s</div></div>'
        % (k, cls, v, sub) for (k, v, sub, cls) in cells)
    return '<div class="cards">%s</div>' % html


def _overseas_card_cells(glob):
    """海外板块 KPI 卡片：标普500 / 纳斯达克 / 恒生指数 / COMEX黄金 / 美元指数。

    数据全部来自 market_mood.get_global()（延时行情）；取不到即「—」，不编造。
    """
    cells = []
    m = {}
    for x in (glob or []):
        m.setdefault(x.get("name"), x)
    for name, fallback in (("标普500", "标普500"),
                           ("纳斯达克", "纳斯达克100"),
                           ("恒生指数", "恒生指数"),
                           ("COMEX黄金", "COMEX黄金"),
                           ("美元指数", "美元指数")):
        x = m.get(name) or m.get(fallback) or {}
        p, c = x.get("price"), x.get("pct")
        pcls = "up" if (c or 0) > 0 else ("down" if (c or 0) < 0 else "")
        pstr = ('<span class="%s">%s</span>'
                % (pcls, "%+.2f%%" % c)) if isinstance(c, (int, float)) else "暂无数据"
        cells.append((name + ("（延时）" if not p else ""),
                      ("{:,.2f}".format(p)) if p else "—",
                      pstr, pcls))
    return cells


def _build_overseas_cards(glob):
    return _render_card_cells(_overseas_card_cells(glob))


def _build_toc(md_text, with_dash=True, with_notes=True):
    """从 Markdown 的 ## 标题生成右侧目录；返回 (toc_html, 标题数)。"""
    try:
        titles = re.findall(r'^##[ \t]+(.+?)[ \t]*$', md_text or "", re.M)
    except Exception:
        titles = []
    if not titles:
        return "", 0
    items = []
    for i, t in enumerate(titles, 1):
        label = re.sub(r'<[^>]+>', '', t)
        label = re.sub(r'^[一二三四五六七八九十]+[、.]\s*', '', label)
        items.append('<a href="#sec-%d">%s</a>' % (i, label))
    if with_notes:
        items.append('<a href="#notes">我的复盘笔记</a>')
    if with_dash:
        items.append('<a href="#dash">行业轮动仪表盘</a>')
    items.append('<a href="#top">↑ 回到顶部</a>')
    return ('<div class="toc"><div class="t">目录</div>%s</div>' % "".join(items),
            len(titles))


def _style_tables(html):
    """表格：包滚动容器 + 数字列右对齐。"""
    try:
        html = re.sub(r'<table>.*?</table>',
                      lambda m: '<div class="tblwrap">%s</div>' % m.group(0),
                      html, flags=re.S)

        def _td(m):
            inner = m.group(1)
            txt = re.sub(r'<[^>]+>', '', inner).strip()
            if txt and re.fullmatch(r'[+-]?[\d,]+(?:\.\d+)?(?:%|万亿|亿元|亿|万|倍|手)?', txt):
                return '<td class="num">%s</td>' % inner
            return '<td>%s</td>' % inner

        html = re.sub(r'<td>(.*?)</td>', _td, html, flags=re.S)
    except Exception:
        pass
    return html


def _section_transform(html, keyword, fn):
    """定位含 keyword 的 <h2> 小节，用 fn 替换其中的 <ul>…</ul>。失败即原样返回。"""
    try:
        m = re.search(r'<h2 id="sec-\d+"[^>]*>[^<]*%s[^<]*</h2>(.*?)(?=<h2|\Z)'
                      % keyword, html, re.S)
        if not m:
            return html
        seg = m.group(1)
        um = re.search(r'<ul>.*?</ul>', seg, re.S)
        if not um:
            return html
        new = fn(um.group(0))
        if not new:
            return html
        seg2 = seg[:um.start()] + new + seg[um.end():]
        return html[:m.start(1)] + seg2 + html[m.end(1):]
    except Exception:
        return html


def _zt_to_cards(block):
    """涨停梯队 <ul> → 卡片网格。格式：N板 名称｜行业｜涨幅｜封单 x｜换手 y"""
    items = re.findall(r'<li>(.*?)</li>', block or "", re.S)
    cards = []
    for it in items:
        parts = [p.strip() for p in it.split("｜")]
        if len(parts) < 3:
            continue
        head = re.sub(r'<[^>]+>', '', parts[0]).strip()
        m = re.match(r'^(首板|\d+板)\s*(.+)$', head)
        lbc, name = (m.group(1), m.group(2)) if m else ("—", head)
        hy = re.sub(r'<[^>]+>', '', parts[1]).strip() if len(parts) > 1 else "—"
        pct = re.sub(r'<[^>]+>', '', parts[2]).strip() if len(parts) > 2 else "—"
        seal = re.sub(r'封单', '', re.sub(r'<[^>]+>', '', parts[3])).strip() if len(parts) > 3 else "—"
        tov = re.sub(r'换手', '', re.sub(r'<[^>]+>', '', parts[4])).strip() if len(parts) > 4 else "—"
        pcls = "up" if pct.startswith("+") else ("down" if pct.startswith("-") else "")
        cards.append(
            '<div class="zt">'
            '<div><span class="lbc">%s</span><span class="nm">%s</span></div>'
            '<div class="row"><span>%s</span><span class="pct %s">%s</span></div>'
            '<div class="row row2"><span>封单 %s</span><span>换手 %s</span></div>'
            '</div>' % (lbc, name, hy, pcls, pct, seal, tov))
    if not cards:
        return None
    return '<div class="zt-list">%s</div>' % "".join(cards)


def _news_to_timeline(block):
    """消息面 <ul> → 时间轴。行首时间为 HH:MM 或 YYYY-MM-DD HH:MM。"""
    items = re.findall(r'<li>(.*?)</li>', block or "", re.S)
    if not items:
        return None
    out = []
    for it in items:
        it = it.strip()
        m = re.match(r'^((?:\d{4}-\d{2}-\d{2}\s+)?\d{1,2}:\d{2}(?::\d{2})?)\s+(.*)$',
                     it, re.S)
        t, x = (m.group(1), m.group(2)) if m else ("—", it)
        out.append('<div class="nl"><div class="nt">%s</div>'
                   '<div class="nx">%s</div></div>' % (t, x))
    return '<div class="news-tl">%s</div>' % "".join(out)


def _esc(s):
    return (str(s or "").replace("&", "&amp;").replace("<", "&lt;")
            .replace(">", "&gt;").replace('"', "&quot;"))


_NOTES_JS = """<script>
var NOTE_DATE=@@NOTE_DATE@@;
function _np(){try{return localStorage.getItem('daily_note_pass')||'';}catch(e){return '';}}
function _sp(v){try{localStorage.setItem('daily_note_pass',v);}catch(e){}}
function noteRender(list){
  var box=document.getElementById('noteList'); if(!box) return;
  if(!list||!list.length){box.innerHTML='<div class="nt-empty">还没写笔记。今天的判断、操作、明天想做的事，随手记一笔。</div>';return;}
  var cls={'操作':'op','计划':'pl'};
  box.innerHTML=list.map(function(x){
    return '<div class="nt" data-id="'+x.id+'"><div class="nt-h"><span class="tag-mini '+(cls[x.tag]||'')+'">'
      + (x.tag||'—') + '</span><span>' + (x.author||'—') + '</span><span>' + (x.ts||'') + '</span>'
      + '<a class="nt-x" href="javascript:void(0)">删除</a></div>'
      + '<div class="nt-b"></div></div>';
  }).join('');
  var bs=box.querySelectorAll('.nt-b');
  list.forEach(function(x,i){ if(bs[i]) bs[i].textContent=x.text||''; });
}
document.addEventListener('click', function(e){
  var a=e.target.closest && e.target.closest('.nt-x');
  if(a){ var nt=a.closest('.nt'); if(nt){ noteDel(nt.getAttribute('data-id')); } }
});
function noteUnlock(){ var p=(document.getElementById('notePass')||{}).value||'';
  if(!p){return;} _sp(p); document.getElementById('noteGate').style.display='none';
  document.getElementById('noteEditor').style.display=''; }
function noteMsg(t,err){ var m=document.getElementById('noteMsg'); if(!m) return;
  m.textContent=t||''; m.className='hint'+(err?' err':''); }
function noteSubmit(){
  var t=(document.getElementById('noteText')||{}).value||'';
  if(!t.trim()){ noteMsg('写点什么再记吧',true); return; }
  var body={date:NOTE_DATE, tag:(document.getElementById('noteTag')||{}).value||'感悟',
            author:(document.getElementById('noteAuthor')||{}).value||'我',
            text:t, pass:_np()};
  fetch('/api/daily_note',{method:'POST',headers:{'Content-Type':'application/json'},
        body:JSON.stringify(body)})
   .then(function(r){return r.json();})
   .then(function(j){
     if(j&&j.ok){ document.getElementById('noteText').value=''; noteMsg('已记下',false);
       noteRender(j.notes); }
     else { noteMsg((j&&j.msg)||'保存失败',true);
       if(j&&j.need_pass){ _sp(''); document.getElementById('noteGate').style.display='';
         document.getElementById('noteEditor').style.display='none'; } }
   }).catch(function(e){ noteMsg('网络错误：'+e,true); });
}
function noteDel(id){
  if(!confirm('删掉这条笔记？')) return;
  fetch('/api/daily_note?date='+encodeURIComponent(NOTE_DATE)+'&id='+encodeURIComponent(id)
        +'&pass='+encodeURIComponent(_np()),{method:'DELETE'})
   .then(function(r){return r.json();})
   .then(function(j){ if(j&&j.ok){noteRender(j.notes);} else {noteMsg((j&&j.msg)||'删除失败',true);} })
   .catch(function(e){ noteMsg('网络错误：'+e,true); });
}
(function(){ if(_np()){ var g=document.getElementById('noteGate'), e=document.getElementById('noteEditor');
  if(g&&e){ g.style.display='none'; e.style.display=''; } } })();
</script>"""


def _build_notes_html(date, can_edit=True):
    """「我的复盘笔记」区块：服务端先渲染已有笔记（无 JS 也能看）。"""
    try:
        arr = daily_notes.list_notes(date)
    except Exception:
        arr = []
    parts = ['<div class="notes" id="notes">',
             '<h2>我的复盘笔记</h2>',
             '<p class="embed-note">行情是客观的，操作与感悟是你自己的。'
             '笔记按日期存档，会附在 Markdown 导出末尾，不进每日推送。</p>',
             '<div id="noteList" class="nt-list">']
    if arr:
        cls = {"操作": " op", "计划": " pl", "感悟": ""}
        for x in arr:
            parts.append(
                '<div class="nt" data-id="%s"><div class="nt-h">'
                '<span class="tag-mini%s">%s</span><span>%s</span><span>%s</span>'
                '<a class="nt-x" href="javascript:void(0)">删除</a>'
                '</div><div class="nt-b">%s</div></div>'
                % (_esc(x.get("id") or ""), cls.get(x.get("tag"), ""),
                   _esc(x.get("tag") or "—"), _esc(x.get("author") or "—"),
                   _esc(x.get("ts") or ""), _esc(x.get("text") or "")))
    else:
        parts.append('<div class="nt-empty">还没写笔记。今天的判断、操作、'
                     '明天想做的事，随手记一笔。</div>')
    parts.append('</div>')
    if can_edit:
        parts.append(
            '<div class="nform">'
            '<div id="noteGate" class="nrow" style="margin-top:0">'
            '<input id="notePass" type="password" maxlength="32" placeholder="复盘口令">'
            '<button class="ghost" onclick="noteUnlock()">解锁后可写</button>'
            '<span class="hint">公网链接免登录，写笔记需口令；读笔记不需要</span>'
            '</div>'
            '<div id="noteEditor" style="display:none">'
            '<textarea id="noteText" rows="3" maxlength="2000" '
            'placeholder="例：情绪偏热但成交没放大，尾盘把科技仓位减了一半，留着看明天能不能站稳"></textarea>'
            '<div class="nrow">'
            '<input id="noteAuthor" maxlength="16" value="我">'
            '<select id="noteTag"><option>操作</option><option selected>感悟</option>'
            '<option>计划</option></select>'
            '<button onclick="noteSubmit()">记一笔</button>'
            '<span id="noteMsg" class="hint"></span>'
            '</div></div></div>')
    parts.append('</div>')
    return "".join(parts)


def _normalize_md(md_text):
    """补齐小节之间的空行（纯排版修正，不改任何一个数字）。

    原因：a_session 生成的 Markdown 为适配推送刻意紧凑，`## 二、…` 紧跟在上一节的
    列表项后面。Markdown 的「惰性续行」规则会把它并进上一个列表/引用里，
    导致 9 个小节只有 4 个真正渲染成标题 —— 旧版浅色页面一直有这个毛病，
    也是「看着乱」的主因。这里按块类型变化补空行即可。
    """
    def _kind(s):
        if re.match(r'^#{1,6}\s', s):
            return "h"
        if s.startswith(">"):
            return "q"
        if s.startswith("|"):
            return "t"
        if re.match(r'^[-*+]\s', s):
            return "l"
        if s.startswith("```"):
            return "c"
        if re.match(r'^(---|\*\*\*|___)\s*$', s):
            return "r"
        return ""

    out, prev = [], ""
    for ln in str(md_text or "").split("\n"):
        s = ln.strip()
        if not s:                      # 空行本身就是分隔，直接放行
            out.append(ln)
            prev = ""
            continue
        if s.startswith("  ") or s.startswith("\t"):   # 缩进=续行（如嵌套列表）
            out.append(ln)
            prev = ""
            continue
        k = _kind(s)
        if k and prev and prev != k:
            out.append("")
        out.append(ln)
        prev = k
    return "\n".join(out)


def _daily_html(md_text: str, user: str = None, as_of: str = None,
                scope: str = None, extra_meta: str = "",
                switch_html: str = "", title: str = "每日复盘",
                subtitle: str = "", summary: dict = None,
                show_toc: bool = True, show_dash: bool = True,
                notes_date: str = None, cards_html: str = None,
                show_refresh: bool = False) -> str:
    """把日报 Markdown 渲染成深色金融终端风页面。涨红跌绿，不编造数据。

    as_of / scope / extra_meta 用于「历史归档日」视图（/daily?date=）：
    展示该日存档快照，并标注为历史、附「回到最新」与「一周归档」入口。
    show_toc=False 时退化为单栏（归档页 / 归档索引页用），不做自动刷新。
    """
    md_text = _normalize_md(md_text)
    try:
        import markdown as _md
        html_body = _md.markdown(md_text, extensions=["tables", "fenced_code"])
    except Exception:
        html_body = "<pre>%s</pre>" % str(md_text).replace("<", "&lt;")

    # 涨红跌绿：Markdown 渲染后涨跌幅只是纯文本，此处给正负百分比着色。
    # 只匹配 ±N.NN% 形态的数字，不会碰到 HTML 标签与属性。
    def _color(m):
        s = m.group(0)
        return '<span class="%s">%s</span>' % ("up" if s.startswith("+") else "down", s)

    html_body = re.sub(r'[+-]\d+(?:\.\d+)?%', _color, html_body)

    # 章节锚点：## → <h2 id="sec-N">，供右侧目录跳转
    _n = [0]

    def _h2(m):
        _n[0] += 1
        return '<h2 id="sec-%d">%s</h2>' % (_n[0], m.group(1))

    html_body = re.sub(r'<h2>(.*?)</h2>', _h2, html_body, flags=re.S)

    html_body = _style_tables(html_body)
    html_body = _section_transform(html_body, "涨停梯队", _zt_to_cards)
    html_body = _section_transform(html_body, "消息面", _news_to_timeline)

    toc_html, n_sec = _build_toc(md_text, with_dash=show_dash)
    if not show_toc or not n_sec:
        toc_html = ""

    # 「刷新数据」按钮：仅在最新日报（非历史归档）页面显示。
    # 点击后保留当前 ?mode / ?token 等参数、追加 refresh=1 重载，强制重算最新行情。
    refresh_html = ""
    if show_refresh:
        refresh_html = ('<button id="rfBtn" class="rf-btn" type="button" '
                        'title="重新拉取最新行情与数据（忽略 5 分钟缓存）">'
                        '⟳ 刷新数据</button>')

    now = as_of or datetime.now(HKT).strftime("%Y-%m-%d %H:%M")
    if scope is None:
        scope = ("公开市场数据 + %s 的自定义关注" % user) if user else "公开市场数据（未包含任何个人持仓）"

    # /overseas 传自己的海外卡片（标普/恒生/黄金/美元指数）；
    # 未传则按 A股 summary 渲染（现有 /daily 行为不变）。
    cards = cards_html if cards_html else (_build_cards(summary) if summary else "")
    dash = _dash_html() if show_dash else ""
    script = "" if as_of else _AUTO_JS
    if show_refresh and not as_of:
        script = (script + _REFRESH_JS) if script else _REFRESH_JS
    if as_of:
        extra_meta = extra_meta + " · 本页为历史快照，不做自动刷新"

    # 我的复盘笔记：按交易日归档，附在正文之后、仪表盘之前。
    # notes_date 由调用方显式传入（/daily 传今日、/daily?date= 传该日、索引页传 "" 关闭）。
    notes_html = ""
    if notes_date:
        try:
            notes_html = _build_notes_html(notes_date)
            notes_js = _NOTES_JS.replace("@@NOTE_DATE@@", "'%s'" % notes_date)
            script = (script + notes_js) if script else notes_js
        except Exception:
            notes_html = ""

    out = _DAILY_TPL
    for k, v in (("TITLE", title or "每日复盘"),
                 ("DATE_SHORT", (as_of or now)[:10]),
                 ("SUBTITLE", subtitle or "每日复盘"),
                 ("NOW", now),
                 ("META", extra_meta or ""),
                 ("SCOPE", scope),
                 ("REFRESH", refresh_html),
                 ("SWITCH", switch_html or '<a href="/daily">自动</a>'),
                 ("CARDS", cards),
                 ("TOC", toc_html),
                 ("BODY", html_body),
                 ("NOTES", notes_html),
                 ("DASH", dash),
                 ("WRAPCLASS", " toced" if toc_html else ""),
                 ("SCRIPT", script)):
        out = out.replace("@@%s@@" % k, v if v is not None else "")
    return out


# ---------------- 认证依赖 ----------------
# 说明：线上部署在网关之后，标准 Authorization 头会被网关拦截/替换，应用收不到。
# 因此改为多通道取 token：优先 X-Auth-Token 自定义头（网关透传），
# 其次 ?token= 查询参数，最后才回退到 Authorization 头（本地/直连场景）。
def current_user(authorization: str = Header(None),
                 x_auth_token: str = Header(None),
                 token: str = None) -> str:
    raw = x_auth_token or token or authorization or ""
    t = raw.replace("Bearer ", "").strip()
    user = auth.verify_token(t)
    if not user:
        raise HTTPException(status_code=401, detail="未登录")
    return user


def optional_user(authorization: str = Header(None),
                  x_auth_token: str = Header(None),
                  token: str = None):
    """可选登录：带有效令牌返回用户名，否则返回 None（不抛 401）。

    用于公开接口（如日报）在用户已登录时提供个性化内容，未登录时降级为通用内容。
    """
    raw = x_auth_token or token or authorization or ""
    t = raw.replace("Bearer ", "").strip()
    if not t:
        return None
    try:
        return auth.verify_token(t)
    except Exception:
        return None


# ---------------- 页面 ----------------
def _index_html() -> str:
    """读取前端页面，并注入 build id（mtime）。

    build id 用于「页面自愈刷新」：用户标签页长期驻留时，旧版 HTML 会继续
    调用已失效的接口（如指向已休眠 HARNESS 的 /quant/api），注入版本后前端
    可定时比对并自动重载，无需用户手动硬刷新。
    """
    p = os.path.join(FRONT, "index.html")
    with open(p, encoding="utf-8") as f:
        html = f.read()
    return html.replace("__WB_BUILD__", str(int(os.path.getmtime(p))))


@app.get("/api/build")
def api_build():
    """返回当前前端页面版本，供前端比对自动重载。"""
    p = os.path.join(FRONT, "index.html")
    return JSONResponse({"build": str(int(os.path.getmtime(p)))})


@app.get("/", response_class=HTMLResponse)
def index():
    # no-store：避免浏览器缓存旧版页面（旧版曾通过 /quant/api 代理已休眠的 HARNESS，会触发 JSON 解析失败）
    return HTMLResponse(_index_html(), headers={"Cache-Control": "no-store, must-revalidate"})


@app.get("/login.html", response_class=HTMLResponse)
def login_page():
    with open(os.path.join(FRONT, "login.html"), encoding="utf-8") as f:
        return HTMLResponse(f.read(), headers={"Cache-Control": "no-store, must-revalidate"})


@app.get("/etf_example")
def etf_example():
    return FileResponse(os.path.join(FRONT, "etf_example.html"))


# ---------------- 认证接口 ----------------
@app.post("/api/register")
async def register(req: Request):
    data = await req.json()
    username, err = auth.register(data.get("username", ""), data.get("password", ""))
    if err:
        return JSONResponse({"ok": False, "reason": err}, status_code=400)
    # 新用户写入默认自选 + 空持仓，避免首次进入空白
    collector.save_watchlist(username, auth.default_watchlist())
    collector.save_holdings(username, [])
    return JSONResponse({"ok": True, "token": auth.make_token(username), "username": username})


@app.post("/api/login")
async def login(req: Request):
    data = await req.json()
    username = auth.login(data.get("username", ""), data.get("password", ""))
    if not username:
        return JSONResponse({"ok": False, "reason": "用户名或密码错误"}, status_code=401)
    return JSONResponse({"ok": True, "token": auth.make_token(username), "username": username})


@app.get("/api/me")
def me(user: str = Depends(current_user)):
    return JSONResponse({"ok": True, "username": user})


# ---------------- 公开行情（无需登录） ----------------
@app.get("/api/quotes")
def quotes():
    return collector.get_indices()


@app.get("/api/kline")
def kline(code: str = "600519", symbol: str = None):
    sym = symbol or collector.norm_symbol(code)
    return collector.get_kline(sym)


@app.get("/api/series")
def series(code: str = "600519", type: str = "stock", n: int = 120):
    """统一走势接口：按资产类型返回 K 线 / 净值序列。

    - type=stock / etf / lof（场内）：新浪日K（含 OHLCV），与股票模块同源。
    - type=fund_off（场外）：东方财富历史净值序列（date/nav/acc/pct）。
    - type=auto：先试场内日K、无则降级场外净值，前端无需预知场内/场外。
    失败返回 ok:False，前端显「暂无数据」，不编造。
    """
    sym = collector.norm_symbol(code)
    if type in ("stock", "etf", "lof"):
        rows = collector.get_kline(sym, datalen=n)
        if not rows:
            return JSONResponse({"ok": False, "reason": "暂无日K数据", "type": type, "rows": []})
        return JSONResponse({"ok": True, "type": "kline", "source": "新浪日K",
                             "rows": rows[-n:] if n else rows})
    if type == "fund_off":
        rows = collector.get_fund_nav_trend(code, n)
        if not rows:
            return JSONResponse({"ok": False, "reason": "暂无净值数据", "type": "nav", "rows": []})
        return JSONResponse({"ok": True, "type": "nav", "source": "东方财富净值",
                             "rows": rows[-n:] if n else rows})
    if type == "auto":
        # 自动判断：先试场内日K（ETF/LOF/股票），无则降级到场外净值
        rows = collector.get_kline(sym, datalen=n)
        if rows:
            return JSONResponse({"ok": True, "type": "kline", "source": "新浪日K",
                                 "rows": rows[-n:] if n else rows})
        rows = collector.get_fund_nav_trend(code, n)
        if rows:
            return JSONResponse({"ok": True, "type": "nav", "source": "东方财富净值",
                                 "rows": rows[-n:] if n else rows})
        return JSONResponse({"ok": False, "reason": "暂无日K或净值数据", "type": "auto", "rows": []})
    return JSONResponse({"ok": False, "reason": "未知类型", "rows": []})


@app.get("/api/quote")
def quote(code: str = "600519"):
    sym = collector.norm_symbol(code)
    return collector.get_realtime([sym]).get(sym, {})


@app.get("/api/intraday")
def intraday(code: str = "600519"):
    """日内分钟级分时：价格 + 均价 + 分钟成交量（腾讯分时接口）。无需登录。

    说明：当前数据源仅返回当日分时，不支持历史某天分时（date 参数被忽略）。
    """
    sym = collector.norm_symbol(code)
    return JSONResponse(collector.get_intraday(sym))


@app.get("/api/fund_nav")
def fund_nav(code: str = "000001"):
    """场外基金净值走势（东方财富 lsjz）：单位净值/累计净值/日涨跌%，升序。无需登录。

    用于场内分时缺失时的降级展示。场内 ETF/LOF 也可用，但场内优先看分时与折溢价。
    """
    return JSONResponse(collector.get_fund_nav_trend(code, n=120))


@app.get("/api/fund_valuation")
def fund_valuation(code: str = "000001"):
    """场外基金盘中估值（第三方估算值，非成交价）：估算净值/涨跌幅/估值时间。无需登录。

    注意：估算值为第三方按持仓近似推算，与真实成交价存在偏差，仅供参考，不构成投资建议。
    接口不可达或字段缺失时返回 ok:False（前端降级到净值走势）。
    """
    return JSONResponse(collector.get_fund_valuation(code))


# ---------------- 量化分析接口（原生融合，数据真实、永不 404） ----------------
@app.get("/api/quant/indicators")
def quant_indicators(code: str = "600519"):
    """个股/ETF/指数 技术因子全量（腾讯日K，无 mock）。取数失败返回 ok:False。

    含均线系统(MA5/10/20/60)+金叉死叉、MACD、KDJ、RSI(14)、BOLL、动量%、价格分位、
    年化波动率、最大回撤、量能比。量化指标仅供参考，不构成投资建议。
    """
    d = collector.get_quant_indicators(code)
    if not d:
        return JSONResponse({"ok": False, "reason": "暂无数据（历史行情源受限或代码无效）", "source": "腾讯日K"})
    return JSONResponse(d)


@app.get("/api/quant/valuation")
def quant_valuation(code: str = "600519"):
    """东财估值透视（市盈率TTM/市净率/PEG/总市值/所属行业）。失败返回 ok:False。"""
    v = collector.get_quant_valuation(code)
    if not v:
        return JSONResponse({"ok": False, "reason": "暂无数据（代码无效或非A股个股）", "source": "东财估值分析"})
    return JSONResponse(v)


@app.get("/api/quant/momentum")
def quant_momentum(list: str = "600519,000001,300750"):
    """批量动量榜（20日动量% / RSI / 均线偏离）。取数失败的行自动跳过。"""
    codes = [c.strip() for c in list.split(",") if c.strip()]
    rows = collector.get_quant_momentum(codes)
    return JSONResponse({"ok": True, "rows": rows, "count": len(rows), "source": "腾讯日K"})


@app.get("/api/sequoia/scan")
def sequoia_scan(user: str = Depends(current_user), codes: str = None, force: bool = False):
    """Sequoia-X 形态选股：默认扫描「股票自选 + 持仓」，可用 codes 覆盖扫描池。

    策略逻辑复刻自 github.com/sngyai/Sequoia-X，数据走本工作台真实日K。
    扫描范围与 RPS 基准的局限在 sequoia.scan 的 caveats / rps_note 中如实返回。
    """
    if codes:
        pool = [c.strip() for c in codes.split(",") if c.strip()]
        scope = "自定义"
    else:
        pool, scope = [], "自选+持仓"
        seen = set()
        try:
            for x in collector.get_watchlist(user) or []:
                c = str(x.get("code") or "").strip()
                if c and c not in seen:
                    seen.add(c); pool.append(c)
        except Exception:
            pass
        try:
            for x in collector.get_holdings(user) or []:
                c = str(x.get("code") or "").strip()
                if c and c not in seen:
                    seen.add(c); pool.append(c)
        except Exception:
            pass
    if not pool:
        return JSONResponse({"ok": False, "reason": "扫描池为空，请先在股票自选或持仓中添加标的",
                             "hits": [], "scanned": 0})
    r = sequoia.scan(pool, lambda c: collector.get_long_kline(c, years=1), force=bool(force))
    r["scope"] = scope
    r["pool"] = pool
    return JSONResponse(r)


@app.get("/api/quant/correlation")
def quant_correlation(list: str = "600519,000001"):
    """收益序列相关性矩阵（基于真实日K）。至少2只标的。"""
    codes = [c.strip() for c in list.split(",") if c.strip()]
    if len(codes) < 2:
        return JSONResponse({"ok": False, "reason": "至少提供2只标的", "labels": [], "matrix": []})
    c = collector.get_quant_correlation(codes)
    if not c or not c.get("ok"):
        return JSONResponse({"ok": False, "reason": (c or {}).get("reason", "暂无数据"),
                             "labels": (c or {}).get("labels", []), "matrix": []})
    return JSONResponse(c)


@app.get("/api/search")
def search(code: str = ""):
    """输入代码反查名称/类型（支持场内基金/股票/指数），供前端「查代码」使用。无需登录。"""
    if not code.strip():
        return JSONResponse({"ok": False, "reason": "请输入代码"}, status_code=400)
    return JSONResponse(collector.search_code(code))


@app.get("/api/sectors")
def sectors():
    return JSONResponse(collector.get_sectors())


@app.get("/api/sectors_quotes")
def sectors_quotes():
    return JSONResponse(collector.get_sectors_quotes())


@app.get("/api/sector_flow")
def sector_flow(top: int = 12):
    """行业板块主力资金流向（东方财富真实数据）。失败 ok:False。"""
    return JSONResponse(collector.get_sector_flow(top))


@app.get("/api/advice")
def advice(code: str = "600519"):
    return JSONResponse(collector.get_advice(code))


@app.get("/api/backtest")
def backtest(code: str = "510300", strategy: str = "dual_ma", commission: float = 0.00025,
             slippage: float = 0.001, t1: bool = True, size_mode: str = "fixed_ratio",
             size_value: float = 1.0, years: int = 3, ma_fast: int = 5, ma_long: int = 20,
             vol_mult: float = 1.5, refresh: bool = False):
    """真实成本回测引擎（模块 C）。

    支持策略 dual_ma / ma_volume / sequoia；可选手续费(commission, 默认万2.5)、
    滑点(slippage, 默认0.1%)、T+1(t1)、下单方式(size_mode: fixed_ratio/fixed_amount/fixed_shares)。
    默认参数等价于旧版均线交叉回测并额外返回权益曲线与成本后指标。
    """
    try:
        r = backtest_engine.run_backtest(code, strategy=strategy, commission=commission,
                                         slippage=slippage, t1=t1, size_mode=size_mode,
                                         size_value=size_value, years=years, ma_fast=ma_fast,
                                         ma_long=ma_long, vol_mult=vol_mult, refresh=refresh)
    except Exception as e:
        r = {"ok": False, "code": code, "reason": f"回测执行异常：{e}", "disclaimer": collector.DISCLAIMER}
    return JSONResponse(r)


@app.get("/api/lhb/daily")
def lhb_daily(date: str = None):
    """龙虎榜上榜个股明细（模块 A）。date=YYYYMMDD，缺省取最近交易日。"""
    return JSONResponse(longhubang.get_lhb_daily(date))


@app.get("/api/lhb/yyb")
def lhb_yyb(date: str = None):
    """龙虎榜营业部买卖排行。"""
    return JSONResponse(longhubang.get_lhb_yyb(date))


@app.get("/api/lhb/stock")
def lhb_stock(code: str, date: str = None):
    """个股龙虎榜上榜明细。"""
    return JSONResponse(longhubang.get_lhb_stock(code, date))


@app.get("/api/research/analyze")
def research_analyze(code: str = "600519", user: str = Depends(current_user)):
    """多 Agent 投研（模块 D）：7 角色数据驱动观点 + 加权综合评级。"""
    try:
        return JSONResponse(research_agents.analyze(code, user=user))
    except Exception as e:
        return JSONResponse({"ok": False, "code": code, "reason": f"研究分析异常：{e}",
                             "disclaimer": collector.DISCLAIMER})


@app.get("/api/research/watchlist")
def research_watchlist_get(user: str = Depends(current_user)):
    """研究自选股：列表 + 最近测算结果。"""
    d = wl.load_data()
    return JSONResponse({"ok": True, "codes": d["codes"], "results": d.get("results", {}),
                         "last_refresh": d.get("last_refresh")})


@app.post("/api/research/watchlist/add")
def research_watchlist_add(code: str = "", user: str = Depends(current_user)):
    """加入研究自选股。"""
    r = wl.add_code(code)
    return JSONResponse(r)


@app.post("/api/research/watchlist/remove")
def research_watchlist_remove(code: str = "", user: str = Depends(current_user)):
    """移除研究自选股。"""
    r = wl.remove_code(code)
    return JSONResponse(r)


@app.post("/api/research/watchlist/refresh")
def research_watchlist_refresh(user: str = Depends(current_user)):
    """立即批量重算自选股研判。"""
    return JSONResponse(wl.refresh_all())


# ---------------- 因子归因（衡泰多因子 xQuant）----------------
@app.get("/api/factor/status")
def factor_status(user: str = Depends(current_user)):
    """衡泰多因子授权与连通状态。"""
    try:
        return JSONResponse(factor_model.get_status())
    except Exception as e:
        return JSONResponse({"ok": False, "reason": f"状态检查异常：{e}",
                             "disclaimer": collector.DISCLAIMER})


@app.get("/api/factor/exposure")
def factor_exposure(code: str = "600519", beg: str = "", end: str = "",
                    user: str = Depends(current_user)):
    """单票因子暴露度 + 收益拆解（衡泰多因子）。"""
    try:
        return JSONResponse(factor_model.get_exposure(code, beg=beg, end=end))
    except Exception as e:
        return JSONResponse({"ok": False, "code": code, "reason": f"因子查询异常：{e}",
                             "disclaimer": collector.DISCLAIMER})


@app.get("/api/factor/returns")
def factor_returns(beg: str = "", end: str = "", scope: str = "style",
                   user: str = Depends(current_user)):
    """因子收益率时序（衡泰多因子，日频），用于风格轮动监控。"""
    try:
        if not end:
            import datetime as _dt
            end = _dt.date.today().isoformat()
        if not beg:
            import datetime as _dt
            y, m, d = map(int, end.split("-"))
            beg = (_dt.date(y, m, d) - _dt.timedelta(days=90)).isoformat()
        return JSONResponse(factor_model.get_factor_returns(beg, end, scope=scope))
    except Exception as e:
        return JSONResponse({"ok": False, "reason": f"因子收益率查询异常：{e}",
                             "disclaimer": collector.DISCLAIMER})


# ---------------- ETF 动量轮动（候选池 + 信号 + 回测） ----------------
@app.get("/api/etf_rotation/status")
def etf_rotation_status(user: str = Depends(current_user)):
    """ETF 轮动：候选池状态、基准、预设方案。需登录。"""
    try:
        return JSONResponse(etf_rotation.get_status())
    except Exception as e:
        return JSONResponse({"ok": False, "reason": f"轮动状态查询异常：{e}",
                             "pool": [], "disclaimer": collector.DISCLAIMER})


@app.get("/api/etf_rotation/pool")
def etf_rotation_pool(user: str = Depends(current_user)):
    """ETF 轮动：读取候选池。需登录。"""
    try:
        return JSONResponse({"ok": True, **(etf_rotation.load_pool()),
                             "disclaimer": collector.DISCLAIMER})
    except Exception as e:
        return JSONResponse({"ok": False, "reason": f"候选池读取异常：{e}", "pool": [],
                             "disclaimer": collector.DISCLAIMER})


@app.post("/api/etf_rotation/pool")
def etf_rotation_pool_set(payload: dict, user: str = Depends(current_user)):
    """ETF 轮动：整体替换候选池。body={"pool":[{"code","name","group"}]}。需登录。

    变更前请确认，候选池上限 30 只。传入 profile 可改用预设方案。
    """
    try:
        payload = payload or {}
        if payload.get("profile"):
            return JSONResponse(etf_rotation.apply_profile(str(payload["profile"])))
        if payload.get("reset"):
            return JSONResponse(etf_rotation.reset_pool())
        return JSONResponse(etf_rotation.set_pool(payload.get("pool") or []))
    except Exception as e:
        return JSONResponse({"ok": False, "reason": f"候选池更新异常：{e}",
                             "disclaimer": collector.DISCLAIMER})


@app.post("/api/etf_rotation/pool/add")
def etf_rotation_pool_add(payload: dict, user: str = Depends(current_user)):
    """ETF 轮动：追加代码。body={"codes":"512880,159915" 或 ["512880"], "group":"自选"}。需登录。"""
    try:
        payload = payload or {}
        return JSONResponse(etf_rotation.add_codes(payload.get("codes") or [],
                                                   group=payload.get("group") or "自选"))
    except Exception as e:
        return JSONResponse({"ok": False, "reason": f"追加异常：{e}",
                             "disclaimer": collector.DISCLAIMER})


@app.post("/api/etf_rotation/pool/remove")
def etf_rotation_pool_remove(payload: dict, user: str = Depends(current_user)):
    """ETF 轮动：移除某代码。body={"code":"512880"}。需登录。"""
    try:
        payload = payload or {}
        return JSONResponse(etf_rotation.remove_code(payload.get("code") or ""))
    except Exception as e:
        return JSONResponse({"ok": False, "reason": f"移除异常：{e}",
                             "disclaimer": collector.DISCLAIMER})


@app.get("/api/etf_rotation/signal")
def etf_rotation_signal(topn: int = 5, freq_days: int = 21, w20: float = 0.5,
                        w60: float = 0.3, w120: float = 0.2, abs_mom_thresh: float = -5.0,
                        years: int = 3, profile: str = "",
                        user: str = Depends(current_user)):
    """ETF 动量轮动：当前轮动信号（打分排名 + 建议持仓 + 绝对动量过滤）。需登录。

    串行抓取候选池全量行情（约 20-60 秒），失败项标 [MISSING]，绝不编造。
    """
    try:
        return JSONResponse(etf_rotation.get_signal(
            topn=topn, freq_days=freq_days, w20=w20, w60=w60, w120=w120,
            abs_mom_thresh=abs_mom_thresh, years=years, profile=profile or None))
    except Exception as e:
        return JSONResponse({"ok": False, "reason": f"轮动信号生成异常：{e}",
                             "ranked": [], "selected": [], "missing": [],
                             "disclaimer": collector.DISCLAIMER})


@app.get("/api/etf_rotation/backtest")
def etf_rotation_backtest(topn: int = 5, freq_days: int = 21, w20: float = 0.5,
                          w60: float = 0.3, w120: float = 0.2, abs_mom_thresh: float = -5.0,
                          commission: float = 0.00025, slippage: float = 0.001,
                          years: int = 3, profile: str = "",
                          user: str = Depends(current_user)):
    """ETF 动量轮动：历史回测（含佣金+滑点，对比沪深300ETF 基准）。需登录。

    回测结果如实披露（可能跑输基准），历史表现不代表未来，仅供参考。
    """
    try:
        return JSONResponse(etf_rotation.run_backtest(
            topn=topn, freq_days=freq_days, w20=w20, w60=w60, w120=w120,
            abs_mom_thresh=abs_mom_thresh, commission=commission, slippage=slippage,
            years=years, profile=profile or None))
    except Exception as e:
        return JSONResponse({"ok": False, "reason": f"回测异常：{e}",
                             "equity_curve": [], "disclaimer": collector.DISCLAIMER})


@app.get("/api/overseas_deep/financials")
def overseas_financials(symbol: str = "TSLA"):
    """美港股深度（模块 B）：年报财务指标（营收/净利润/ROE/毛利率/资产负债率）。"""
    try:
        return JSONResponse(overseas_deep.get_financials(symbol))
    except Exception as e:
        return JSONResponse({"ok": False, "symbol": symbol, "reason": f"财报获取异常：{e}",
                             "rows": [], "disclaimer": collector.DISCLAIMER})


@app.get("/api/overseas_deep/options")
def overseas_options(symbol: str = "TSLA"):
    """美港股深度（模块 B）：期权链（美股专属，yfinance）。"""
    try:
        return JSONResponse(overseas_deep.get_options_chain(symbol))
    except Exception as e:
        return JSONResponse({"ok": False, "symbol": symbol, "reason": f"期权链获取异常：{e}",
                             "chains": [], "disclaimer": collector.DISCLAIMER})


@app.get("/api/overseas_deep/sec")
def overseas_sec(symbol: str = "TSLA"):
    """美港股深度（模块 B）：SEC 文件列表（美股专属，yfinance）。"""
    try:
        return JSONResponse(overseas_deep.get_sec_filings(symbol))
    except Exception as e:
        return JSONResponse({"ok": False, "symbol": symbol, "reason": f"SEC 获取异常：{e}",
                             "rows": [], "disclaimer": collector.DISCLAIMER})


@app.get("/api/fund_analysis")
def fund_analysis(code: str = ""):
    if not code:
        return JSONResponse({"ok": False, "reason": "请输入基金代码"}, status_code=400)
    return JSONResponse(collector.analyze_fund(code))


@app.get("/api/news")
def news():
    # 实时资讯源当前在沙箱受限，返回示例资讯（标注清晰，不阻塞页面）
    return JSONResponse([
        {"title": "央行公开市场操作维持流动性合理充裕", "summary": "今日逆回购规模平稳，资金面预期维持宽松。", "time": "示例", "url": "#"},
        {"title": "AI与算力板块成交活跃，机构调研升温", "summary": "多家基金公司发布算力主题研报，关注中长期配置价值。", "time": "示例", "url": "#"},
        {"title": "红利低波策略年内跑赢沪深300", "summary": "低估值高股息策略延续强势，部分主动基金加大配置。", "time": "示例", "url": "#"},
        {"title": "北向资金风险偏好回升", "summary": "外资重点加仓消费与新能源龙头，关注结构性机会。", "time": "示例", "url": "#"},
        {"title": "新发基金募集回暖", "summary": "市场情绪修复带动新基发行，定投资金持续流入。", "time": "示例", "url": "#"},
    ])


# ---------------- 全球市场模块（原生 · 真实行情，不依赖 HARNESS） ----------------
# 说明：以下接口由 backend 直接抓取公开行情源（新浪/腾讯/东方财富），
# 经本服务聚合后返回，前端「我的工作台 · 每日复盘」直接调用，不再经 /quant 代理到 HARNESS。
# 取数失败一律返回 200 + 明确的"暂无数据"占位，绝不编造（项目红线）。

@app.get("/api/daily_report")
def daily_report(date: str = None, mode: str = "auto"):
    """同花顺风格「晨报 / 复盘」。

    ?date=YYYY-MM-DD 返回该日已归档快照（历史回看），忽略 mode；
    ?mode=morning|evening 强制指定模板，留空则按时段自动（早间=晨报，其余=复盘）。
    """
    if date:
        arch = daily_history.get(date)
        if arch and arch.get("markdown"):
            return JSONResponse({"ok": True, "empty": False, "date": date,
                                 "as_of": arch.get("as_of"),
                                 "markdown": arch["markdown"],
                                 "disclaimer": a_session.DISCLAIMER,
                                 "archived": True})
        return JSONResponse({"ok": False, "empty": True,
                             "msg": "该日暂无归档日报（仅保留最近 7 日）",
                             "disclaimer": a_session.DISCLAIMER})
    try:
        return JSONResponse(a_session.build_session_report(mode=mode or "auto"))
    except Exception as e:
        # 兜底回退旧版日报，保证接口不空
        try:
            return JSONResponse(a_daily.build_daily_report())
        except Exception:
            return JSONResponse({"ok": False, "empty": True,
                                 "msg": "晨报/复盘生成失败：" + str(e),
                                 "disclaimer": a_session.DISCLAIMER})


@app.get("/api/session_mode")
def session_mode():
    """当前应展示晨报还是复盘（前端据此显示标题与切换按钮）。"""
    try:
        s = a_session.session_of()
        return JSONResponse({"ok": True, **s})
    except Exception as e:
        return JSONResponse({"ok": False, "mode": "evening", "msg": str(e)})


@app.get("/api/daily_archive")
def daily_archive():
    """一周日报归档清单（最新在前），每条含与上一交易日的环比结论。"""
    try:
        items = daily_history.list_recent(7)
        return JSONResponse({"ok": True, "keep_days": daily_history.KEEP_DAYS,
                             "count": len(items), "items": items})
    except Exception as e:
        return JSONResponse({"ok": False, "items": [], "msg": str(e)})


# ---------------- 我的复盘笔记（感悟 / 操作 / 计划） ----------------
# 读完全公开；写/删需口令（默认写在 backend/data/note_pass.txt，可用
# 环境变量 DAILY_NOTES_PASS 覆盖）。口令只做「随手防滥用」，不承账户安全职责。
@app.get("/api/daily_note")
def daily_note_list(date: str = ""):
    """列出某日的全部笔记（只读，无需口令）。"""
    if not date:
        return JSONResponse({"ok": False, "notes": [], "msg": "缺少 date"})
    try:
        notes = daily_notes.list_notes(date)
        return JSONResponse({"ok": True, "date": date, "notes": notes})
    except Exception as e:
        return JSONResponse({"ok": False, "notes": [], "msg": str(e)})


@app.post("/api/daily_note")
async def daily_note_add(request: Request):
    """写一条笔记。需口令。返回 {ok, notes:[...]}。"""
    try:
        data = await request.json()
    except Exception:
        return JSONResponse({"ok": False, "need_pass": False,
                             "msg": "请求体需为 JSON"}, status_code=400)
    date = (data.get("date") or "").strip()
    text = data.get("text") or ""
    tag = data.get("tag") or "感悟"
    author = data.get("author") or "我"
    pw = data.get("pass") or ""
    if not date:
        return JSONResponse({"ok": False, "msg": "缺少 date"})
    if not daily_notes.check_pass(pw):
        return JSONResponse({"ok": False, "need_pass": True,
                             "msg": "口令错误"}, status_code=401)
    try:
        daily_notes.add_note(date, tag, text, author)
    except ValueError as e:
        return JSONResponse({"ok": False, "msg": str(e)}, status_code=400)
    except Exception as e:
        return JSONResponse({"ok": False, "msg": str(e)}, status_code=500)
    return JSONResponse({"ok": True, "date": date,
                         "notes": daily_notes.list_notes(date)})


@app.delete("/api/daily_note")
def daily_note_del(date: str = "", id: str = "", pass_: str = Query(None, alias="pass"),
                   token: str = None, x_auth_token: str = Header(None)):
    """删一条笔记。需口令（pass 查询参数 / X-Auth-Token 头 / ?token= 皆可）。"""
    pw = pass_ or token or x_auth_token or ""
    if not date or not id:
        return JSONResponse({"ok": False, "msg": "缺少 date 或 id"})
    if not daily_notes.check_pass(pw):
        return JSONResponse({"ok": False, "need_pass": True,
                             "msg": "口令错误"}, status_code=401)
    try:
        daily_notes.del_note(date, id)
    except Exception as e:
        return JSONResponse({"ok": False, "msg": str(e)}, status_code=500)
    return JSONResponse({"ok": True, "date": date,
                         "notes": daily_notes.list_notes(date)})


@app.get("/daily_history", response_class=HTMLResponse)
def daily_history_page():
    """一周日报归档页：列出最近 7 日日报与每日环比要点，点击回看任意一日。"""
    try:
        items = daily_history.list_recent(7)
    except Exception:
        items = []
    rows = []
    for it in items:
        d = it["date"]
        ring = it.get("ring") or {}
        if ring.get("ok"):
            prev = ring.get("prev_date") or "上一交易日"
            # 取环比要点前 4 行作为摘要
            summ = "；".join((ring.get("lines") or [])[:4]).replace("⏳ ", "")
            summary = "vs %s：%s" % (prev, summ)
        elif ring.get("lines"):
            summary = ring["lines"][0]
        else:
            summary = "（无环比基线）"
        rows.append(
            '<tr><td><a href="/daily?date=%s">%s</a></td>'
            '<td style="color:var(--sub);font-size:13px">%s</td>'
            '<td style="font-size:13px">%s</td></tr>'
            % (d, d, (it.get("as_of") or ""), summary))
    body = """
    <div class="card"><h1>一周日报归档</h1>
    <div class="meta">滚动保留最近 %d 个交易日 · 数据来源：腾讯实时行情 / 东方财富；
    环比对比「已存档快照」，缺失项标「—」，不推算。仅供参考，不构成投资建议。</div>
    <table><thead><tr><th>日期</th><th>生成时间</th><th>环比要点（vs 上一交易日）</th></tr></thead>
    <tbody>%s</tbody></table>
    <div class="foot"><a href="/daily">回到最新日报</a> · <a href="/">工作台</a></div>
    </div>""" % (daily_history.KEEP_DAYS, "\n".join(rows) if rows else
               '<tr><td colspan="3" style="color:var(--sub)">暂无归档数据（日报生成后自动累积）</td></tr>')
    # 去掉源码缩进：Markdown 会把「4 空格缩进」整段当成代码块转义掉，
    # 这页的 HTML 一旦被缩进就会以 <pre> 形式漏出源码（历史遗留 bug）。
    body = "\n".join(l[4:] if l.startswith("    ") else l for l in body.split("\n"))
    return HTMLResponse(_daily_html(body, scope="一周日报归档（历史快照）",
                                    extra_meta=" · 本页为历史归档，不做自动刷新",
                                    title="一周日报归档", subtitle="最近 7 日快照回看",
                                    show_toc=False, show_dash=False, notes_date=""))


@app.get("/api/us/sectors")
def us_sectors():
    """美股 GICS 11 大板块 + 4 宽基（真实行情：新浪实时 / 腾讯历史）。"""
    try:
        d = markets_us.build()
        return JSONResponse({
            "ok": d.get("ok", True),
            "source": d.get("source"),
            "fetched_at_hkt": d.get("fetched_at_hkt"),
            "phase_cn": d.get("phase_cn"),
            "is_live": d.get("is_live"),
            "sectors": d.get("sectors", []),
            "benchmarks": d.get("benchmarks", []),
            "breadth": d.get("breadth"),
            "missing": d.get("missing", []),
            "disclaimer": d.get("disclaimer"),
        })
    except Exception as e:
        return JSONResponse({"ok": False, "empty": True, "sectors": [], "benchmarks": [],
                             "msg": "美股板块数据暂不可用：" + str(e),
                             "disclaimer": "数据来自公开行情接口，仅供参考，不构成投资建议。"})


@app.get("/api/us/themes")
@app.post("/api/us/themes")
async def us_themes(request: Request = None):
    """美股主题概念板块（AI算力/CPO/半导体/存储/数据中心/云计算/商业航天/卫星 + 用户自定义）。

    GET：返回内置 8 大主题聚合。
    POST：body {"custom":[{cn, stocks:[...]}]} 追加用户自定义主题一并聚合。
    """
    custom = None
    if request is not None:
        try:
            body = await request.json()
            custom = body.get("custom") if isinstance(body, dict) else None
        except Exception:
            custom = None
    try:
        d = markets_us.build_themes(custom=custom)
        return JSONResponse({
            "ok": d.get("ok", True),
            "source": d.get("source"),
            "fetched_at_hkt": d.get("fetched_at_hkt"),
            "theme_count": d.get("theme_count", 0),
            "themes": d.get("themes", []),
            "missing": d.get("missing", []),
            "msg": d.get("msg"),
            "disclaimer": d.get("disclaimer"),
        })
    except Exception as e:
        return JSONResponse({"ok": False, "empty": True, "themes": [],
                             "msg": "美股主题板块数据暂不可用：" + str(e),
                             "disclaimer": "数据来自公开行情接口，仅供参考，不构成投资建议。"})


@app.get("/api/ap/sectors")
def ap_sectors():
    """亚太/日韩关键指数（韩国KOSPI + 富时中国A50 + 日经225，东方财富真实行情）。"""
    try:
        d = markets_ap.build()
        return JSONResponse({
            "ok": d.get("ok", True),
            "source": d.get("source"),
            "fetched_at_hkt": d.get("fetched_at_hkt"),
            "phase_cn": d.get("phase_cn"),
            "is_live": d.get("is_live"),
            "indices": d.get("indices", []),
            "breadth": d.get("breadth"),
            "count": d.get("count", 0),
            "missing": d.get("missing", []),
            "disclaimer": d.get("disclaimer"),
        })
    except Exception as e:
        return JSONResponse({"ok": False, "empty": True, "indices": [],
                             "msg": "亚太/日韩指数数据暂不可用：" + str(e),
                             "disclaimer": "数据来自公开行情接口，仅供参考，不构成投资建议。"})


# ---------------- 每日推送（需登录，按用户隔离） ----------------
@app.get("/api/push/config")
def push_config(user: str = Depends(current_user)):
    """读取推送配置（密钥仅回显前 6 位，避免明文外泄）。"""
    cfg = pusher.load_config(user)
    safe = dict(cfg)
    k = cfg.get("key") or ""
    safe["key_masked"] = (k[:6] + "…（已保存）") if k else ""
    safe["key"] = ""            # 不下发明文
    return JSONResponse({"ok": True, "cfg": safe, "channels": pusher.CHANNELS})


@app.post("/api/push/config")
async def push_config_save(req: Request, user: str = Depends(current_user)):
    """保存推送配置。key 为空表示不修改已保存的密钥。"""
    try:
        data = await req.json()
    except Exception:
        data = {}
    cfg = data.get("cfg") if isinstance(data, dict) else None
    cur = pusher.load_config(user)
    if isinstance(cfg, dict):
        # 前端不回传明文密钥时，沿用已保存的
        if not str(cfg.get("key", "")).strip():
            cfg["key"] = cur.get("key", "")
        saved = pusher.save_config(user, cfg)
    else:
        saved = cur
    safe = dict(saved)
    safe["key"] = ""
    safe["key_masked"] = ((saved.get("key") or "")[:6] + "…（已保存）") if saved.get("key") else ""
    return JSONResponse({"ok": True, "cfg": safe})


@app.post("/api/push/test")
async def push_test(req: Request, user: str = Depends(current_user)):
    """测试推送：mode=preview 仅预览内容；mode=send 真实发送一次。"""
    try:
        data = await req.json()
    except Exception:
        data = {}
    mode = str((data or {}).get("mode", "preview")).lower()
    cfg = (data or {}).get("cfg")
    # 允许用请求里临时填写的通道/密钥做测试（不落库）
    if isinstance(cfg, dict) and str(cfg.get("key", "")).strip():
        tmp = pusher.load_config(user)
        tmp.update({
            "channel": str(cfg.get("channel", tmp.get("channel", "serverchan"))),
            "key": str(cfg.get("key", "")).strip(),
            "parts": cfg.get("parts") or tmp.get("parts"),
        })
        if mode == "preview":
            try:
                content = pusher.build_message(user, tmp)
                return JSONResponse({"ok": True, "dry_run": True, "chars": len(content),
                                     "preview": content[:1500]})
            except Exception as e:
                return JSONResponse({"ok": False, "error": "内容生成失败：" + str(e)})
        ok, detail = pusher.send(tmp["channel"], tmp["key"],
                                 "每日复盘 · 测试",
                                 "> 这是一条测试消息，收到说明推送通道配置正确。\n\n"
                                 "> 仅供参考，不构成投资建议。")
        return JSONResponse({"ok": ok, "detail": detail})

    if mode == "send":
        return JSONResponse(pusher.push_user(user, force=True))
    return JSONResponse(pusher.push_user(user, force=True, dry_run=True))


@app.get("/api/push/log")
def push_log_api(user: str = Depends(current_user)):
    """最近推送记录。"""
    rows = [r for r in pusher.push_log(50) if r.get("user") == user]
    return JSONResponse({"ok": True, "rows": rows[-20:]})


@app.get("/api/push/daemon")
def push_daemon_status(user: str = Depends(current_user)):
    """推送守护存活状态。

    守护负责每天定时推送，是常驻进程。沙箱休眠会静默杀掉它，故后端有看门狗
    每 60s 兜底拉起；本接口让用户能在设置面板里直接看到「定时任务是否活着」，
    而不是等到某天没收到消息才发现。
    """
    alive = push_daemon.pid_alive()
    pid = push_daemon._read_pid()
    cfg = pusher.load_config(user)
    return JSONResponse({
        "ok": True,
        "alive": alive,
        "pid": pid,
        "watchdog": True,              # 后端看门狗是否在跑（在跑即可自愈）
        "enabled": bool(cfg.get("enabled")),
        "time": cfg.get("time") or "08:00",
        "last_push": cfg.get("last_push") or "",
        "has_key": bool((cfg.get("key") or "").strip()),
    })


# ---------------- 每日复盘 · 用户自定义市场数据（按用户隔离） ----------------
@app.get("/api/market/cfg")
def market_cfg(user: str = Depends(current_user)):
    """读取用户自定义配置（美股主题/个股、日股、韩股、亚太指数）。"""
    cfg = markets_custom.load_cfg(user)
    return JSONResponse({"ok": True, "cfg": cfg,
                         "preset": {"ap_indices": markets_custom.AP_INDEX_PRESET}})


@app.post("/api/market/cfg")
async def market_cfg_save(req: Request, user: str = Depends(current_user)):
    """保存用户自定义配置。"""
    try:
        data = await req.json()
    except Exception:
        data = {}
    cfg = data.get("cfg") if isinstance(data, dict) else None
    saved = markets_custom.save_cfg(user, cfg if isinstance(cfg, dict) else {})
    return JSONResponse({"ok": True, "cfg": saved})


@app.get("/api/market/custom")
def market_custom(user: str = Depends(current_user)):
    """按用户配置聚合自定义市场行情；单组失败降级为「暂无数据」，不编造。"""
    try:
        d = markets_custom.build_custom(user)
        return JSONResponse(d)
    except Exception as e:
        return JSONResponse({
            "ok": False, "fetched_at_hkt": markets_custom._now_hkt(),
            "us_themes": [], "us_stocks": [], "jp_stocks": [], "kr_stocks": [],
            "ap_indices": [], "missing": {}, "msgs": {"all": "自定义数据暂不可用：" + str(e)},
            "disclaimer": "数据来自公开行情接口，仅供参考，不构成投资建议。"})


@app.post("/api/market/validate")
async def market_validate(req: Request, user: str = Depends(current_user)):
    """校验用户填写的代码是否可取到真实行情。market: us | jp | kr | ap"""
    try:
        data = await req.json()
    except Exception:
        data = {}
    market = str((data or {}).get("market", "us")).lower()
    codes = (data or {}).get("codes") or []
    if isinstance(codes, str):
        codes = [c for c in re.split(r"[\s,，;；]+", codes) if c]
    if market not in ("us", "jp", "kr", "ap"):
        return JSONResponse({"ok": False, "error": "不支持的市场类型：" + market})
    try:
        res = markets_custom.validate(market, codes)
        # 注意：validate 内部用 "ok" 表示有效列表，避免覆盖外层状态位，改用 "valid"
        return JSONResponse({"ok": True, "valid": res.get("ok", []),
                             "missing": res.get("missing", [])})
    except Exception as e:
        return JSONResponse({"ok": False, "valid": [], "missing": codes,
                             "error": "校验失败：" + str(e)})


# ---------------- 个人数据（需登录，按用户隔离） ----------------
# ---------------- 自选 / 持仓「类型隔离」校验 ----------------
# 需求：股票区只能添加股票，基金区只能添加基金。
# 实现要点：
#   · 真实类型由**服务端**判定（guess_type + search_code 场外兜底），
#     不采信前端传的 type —— 前端字段可篡改，不能作为依据；
#   · 只校验「本次新增条目（adding）」，**不做全量过滤** —— 前端保存是全量覆盖
#     （传整个列表），若按 scope 过滤会把用户另一类自选/持仓误删；
#   · 校验不通过则整个请求拒绝（不落盘），并返回可读原因供前端提示。
_TYPE_CN = {"fund": "基金", "etf": "基金（场内 ETF）", "stock": "股票", "index": "指数",
            "sector": "板块", "unknown": "未知类型"}
# 场内 ETF / LOF 存库时 type 可能是 "fund"（新增）或 "etf"（历史数据），
# 二者都属基金类，基金区必须都放行，否则会出现「ETF 加不进去 / 加了看不到」。
_SCOPE_ACCEPT = {
    "fund": ("fund", "etf"),
    "stock": ("stock", "index", "sector"),
}
_SCOPE_CN = {"fund": "基金", "stock": "股票"}


def _classify_code(code):
    """判定代码真实类型（fund / stock / index / unknown）。

    guess_type 是纯本地规则：场内基金（5/1 开头）与指数能判准，但会把场外
    开放式基金（如 017470，0 开头）误判为 stock。因此对本地判为 stock 的
    情况，再用 search_code 走东方财富净值兜底确认一次；
    网络不可达时回退本地判定，避免把正常股票误拒。
    """
    try:
        t = collector.guess_type(code) or "unknown"
    except Exception:
        t = "unknown"
    if t != "stock":
        return t
    try:
        r = collector.search_code(code) or {}
        if r.get("ok") and r.get("type"):
            return r.get("type")
    except Exception:
        pass
    return t


def _scope_check(adding, scope):
    """校验本次新增条目是否符合 scope。返回 rejected 列表（空=全部通过）。"""
    accept = _SCOPE_ACCEPT.get(scope)
    if not accept:
        return []
    bad = []
    for code in (adding or []):
        code = (code or "").strip()
        if not code:
            continue
        t = _classify_code(code)
        if t not in accept:
            want = _SCOPE_CN.get(scope, scope)
            bad.append({
                "code": code,
                "type": t,
                "reason": "「%s」是%s，%s区只能添加%s"
                          % (code, _TYPE_CN.get(t, t), want, want),
            })
    return bad


@app.get("/api/watchlist")
def watchlist(user: str = Depends(current_user)):
    return JSONResponse(collector.get_watchlist(user))


@app.post("/api/watchlist")
async def save_wl(req: Request, user: str = Depends(current_user)):
    data = await req.json()
    scope = (data.get("scope") or "").strip().lower()
    rejected = _scope_check(data.get("adding"), scope)
    if rejected:
        # 类型不符：整批拒绝、不落盘，避免把错类型写进用户的另一类自选
        return JSONResponse({"ok": False, "rejected": rejected,
                             "reason": rejected[0]["reason"]})
    ok = collector.save_watchlist(user, data.get("items", []))
    return JSONResponse({"ok": ok, "rejected": []})


@app.get("/api/watchlist_quotes")
def watchlist_quotes(user: str = Depends(current_user)):
    return JSONResponse(collector.get_watchlist_quotes(user))


@app.get("/api/holdings")
def holdings(user: str = Depends(current_user)):
    return JSONResponse(collector.get_holdings(user))


@app.post("/api/holdings")
async def save_holdings(req: Request, user: str = Depends(current_user)):
    data = await req.json()
    scope = (data.get("scope") or "").strip().lower()
    rejected = _scope_check(data.get("adding"), scope)
    if rejected:
        return JSONResponse({"ok": False, "rejected": rejected,
                             "reason": rejected[0]["reason"]})
    ok = collector.save_holdings(user, data.get("items", []))
    return JSONResponse({"ok": ok, "rejected": []})


@app.get("/api/holdings_quotes")
def holdings_quotes(user: str = Depends(current_user)):
    return JSONResponse(collector.get_holdings_quotes(user))


@app.get("/api/daily_brief")
def daily_brief(user: str = Depends(current_user),
                take_profit: float = 30.0, stop_loss: float = 15.0):
    return JSONResponse(collector.get_daily_brief(user, take_profit, stop_loss))


@app.get("/api/risk")
def risk(user: str = Depends(current_user)):
    return JSONResponse(collector.get_risk(user))


@app.get("/api/ma_screen")
def ma_screen(scope: str = "watchlist", sector: str = None,
              user: str = Depends(current_user)):
    codes = []
    if scope == "sector" and sector:
        hit = next((s for s in collector.get_sectors() if s["name"] == sector), None)
        if hit:
            codes = [hit["symbol"]]
    else:
        codes = [it["code"] for it in collector.get_watchlist(user)]
    return JSONResponse(collector.ma_screen(codes))


@app.get("/api/valuation")
def valuation(user: str = Depends(current_user)):
    """估值分位：返回当前用户的持仓 + 核心指数。"""
    codes = [h["code"] for h in collector.get_holdings(user)] + [c for c, _ in collector.INDEX_CODES]
    seen, uniq = set(), []
    for c in codes:
        if c not in seen:
            seen.add(c); uniq.append(c)
    return JSONResponse(collector.get_valuation_batch(uniq))


@app.get("/api/valuation_batch")
def valuation_batch(codes: str = "", user: str = Depends(current_user)):
    """对任意 code 列表批量计算估值分位（自选筛选 / 复盘联动用）。"""
    lst = [c.strip() for c in codes.split(",") if c.strip()]
    if not lst:
        return JSONResponse([])
    return JSONResponse(collector.get_valuation_batch(lst))


@app.get("/api/analysis")
def analysis(user: str = Depends(current_user)):
    """风险指标 + 技术指标：返回当前用户的持仓 + 核心指数。"""
    codes = [h["code"] for h in collector.get_holdings(user)] + [c for c, _ in collector.INDEX_CODES]
    seen, uniq = set(), []
    for c in codes:
        if c not in seen:
            seen.add(c); uniq.append(c)
    return JSONResponse(collector.get_analysis_batch(uniq))


@app.post("/api/ask")
async def ask(req: Request, user: str = Depends(current_user)):
    data = await req.json()
    return JSONResponse(collector.ask(user, data.get("q", "")))


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=8000)
