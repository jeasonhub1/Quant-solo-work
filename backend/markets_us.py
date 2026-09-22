# -*- coding: utf-8 -*-
"""data/us_sectors.py — 美股板块行情（真实数据源 · 2026-09-02 新建）

【数据合规 —— 务必遵守】
  本模块**只抓取真实行情**，不做任何编造、插值或用过期值冒充实时。
  取数失败时向上层返回 empty 标记，由接口层统一输出"暂无数据"占位。

【数据源】
  1. 实时快照（主）：新浪财经美股接口
     https://hq.sinajs.cn/list=gb_xlk,...      （需 Referer 头；GBK 编码）
     单次可批量请求多只，返回现价/涨跌幅/开高低/成交量/52周高低/盘后价。
  2. 实时快照（备）：腾讯财经
     https://qt.gtimg.cn/q=usXLK,usXLV,...
  3. 历史日 K：腾讯财经（新浪美股日 K 接口不稳定，故历史统一走腾讯）
     https://web.ifzq.gtimg.cn/appstock/app/usfqkline/get?param=usXLK.AM,day,,,N,qfq
     返回 [日期, 开, 收, 高, 低, 成交量]

【板块口径】
  采用 GICS 11 大一级板块，对应 SPDR 精选行业 ETF（覆盖标普500全部成分股，
  11 个板块互不重叠、合计=全市场，是"美股所有板块"的标准口径）。
  另附 4 只宽基指数 ETF 作为涨跌参照基准。

【时间】
  行情时间统一标注 HKT（默认）与美东 ET，并给出市场状态（盘中/盘前/盘后/休市）。
"""
import json
import re
import sys
import time
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

try:
    from zoneinfo import ZoneInfo
    _ET = ZoneInfo("America/New_York")
    _HKT = ZoneInfo("Asia/Hong_Kong")
except Exception:            # 极端环境无 tzdata 时退回固定偏移（EDT/HKT）
    _ET = timezone(timedelta(hours=-4))
    _HKT = timezone(timedelta(hours=8))

BASE = Path(__file__).resolve().parent
CACHE = BASE / ".cache"
CACHE.mkdir(parents=True, exist_ok=True)
SNAP_F = CACHE / "us_sectors_snapshot.json"
HIST_F = CACHE / "us_sectors_hist.json"

UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                    "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"}
SINA_REF = {"Referer": "https://finance.sina.com.cn"}

SNAP_TTL = 30          # 快照缓存秒数（美股盘中 30s 足够，避免打爆数据源）
HIST_DAYS = 120        # 历史日 K 回溯天数
TIMEOUT = 12

# ── GICS 11 大一级板块（SPDR 精选行业 ETF，合计覆盖标普500全成分股）──
SECTORS = [
    {"code": "XLK",  "cn": "信息技术", "en": "Information Technology", "sina": "gb_xlk",  "tx": "usXLK"},
    {"code": "XLV",  "cn": "医疗保健", "en": "Health Care",            "sina": "gb_xlv",  "tx": "usXLV"},
    {"code": "XLF",  "cn": "金融",     "en": "Financials",             "sina": "gb_xlf",  "tx": "usXLF"},
    {"code": "XLY",  "cn": "可选消费", "en": "Consumer Discretionary", "sina": "gb_xly",  "tx": "usXLY"},
    {"code": "XLP",  "cn": "日用消费", "en": "Consumer Staples",       "sina": "gb_xlp",  "tx": "usXLP"},
    {"code": "XLE",  "cn": "能源",     "en": "Energy",                 "sina": "gb_xle",  "tx": "usXLE"},
    {"code": "XLI",  "cn": "工业",     "en": "Industrials",            "sina": "gb_xli",  "tx": "usXLI"},
    {"code": "XLB",  "cn": "原材料",   "en": "Materials",              "sina": "gb_xlb",  "tx": "usXLB"},
    {"code": "XLU",  "cn": "公用事业", "en": "Utilities",              "sina": "gb_xlu",  "tx": "usXLU"},
    {"code": "XLRE", "cn": "房地产",   "en": "Real Estate",            "sina": "gb_xlre", "tx": "usXLRE"},
    {"code": "XLC",  "cn": "通信服务", "en": "Communication Services", "sina": "gb_xlc",  "tx": "usXLC"},
]

# ── 宽基参照基准 ──
BENCHMARKS = [
    {"code": "SPY", "cn": "标普500",     "en": "S&P 500",       "sina": "gb_spy", "tx": "usSPY"},
    {"code": "QQQ", "cn": "纳斯达克100", "en": "Nasdaq 100",    "sina": "gb_qqq", "tx": "usQQQ"},
    {"code": "DIA", "cn": "道琼斯工业",  "en": "Dow 30",        "sina": "gb_dia", "tx": "usDIA"},
    {"code": "IWM", "cn": "罗素2000",    "en": "Russell 2000",  "sina": "gb_iwm", "tx": "usIWM"},
]

ALL = SECTORS + BENCHMARKS
SOURCE_LABEL = "新浪财经（实时）/ 腾讯财经（历史日K）"

# ── 主题概念板块（用户视角的高景气赛道，非官方指数）──
#   每只「主题」是一篮子代表性美股（等权聚合），成分股均为真实可交易标的。
#   聚合口径：等权平均涨跌幅；宽度=成分股中涨/跌/平家数；领涨/领跌=成分股涨跌幅极值。
#   注：这是「概念篮子」而非交易所官方指数，命名与成分仅作研究跟踪用途。
THEMES = [
    {"id": "ai_compute", "cn": "AI算力", "en": "AI Computing",
     "desc": "AI 训练/推理算力芯片与加速卡", "stocks": ["NVDA", "AMD", "AVGO", "TSM", "INTC", "SMCI"]},
    {"id": "cpo", "cn": "CPO共封装光学", "en": "CPO / Co-Packaged Optics",
     "desc": "光模块与共封装光学（CPO）产业链", "stocks": ["COHR", "LITE", "AAOI", "IPGP"]},
    {"id": "semi", "cn": "半导体", "en": "Semiconductors",
     "desc": "半导体设计 / 制造 / 设备全链条", "stocks": ["NVDA", "AMD", "INTC", "TSM", "QCOM", "TXN",
                                                          "AVGO", "AMAT", "LRCX", "KLAC", "MRVL", "ARM", "ASML"]},
    {"id": "memory", "cn": "存储", "en": "Memory / Storage",
     "desc": "存储芯片与硬盘", "stocks": ["MU", "WDC", "STX"]},
    {"id": "datacenter", "cn": "数据中心", "en": "Data Center",
     "desc": "IDC / 电力 / 散热等数据中心基础设施", "stocks": ["EQIX", "DLR", "VRT", "ETN", "APLD"]},
    {"id": "cloud", "cn": "云计算", "en": "Cloud Computing",
     "desc": "公有云与云基础设施", "stocks": ["AMZN", "MSFT", "GOOGL", "CRM", "NOW", "NET", "SNOW", "ORCL"]},
    {"id": "space", "cn": "商业航天", "en": "Commercial Space",
     "desc": "商业火箭与航天制造", "stocks": ["RKLB", "ASTS", "RDW", "BA", "LMT", "NOC", "GD"]},
    {"id": "satellite", "cn": "卫星", "en": "Satellite",
     "desc": "卫星通信与低轨星座", "stocks": ["ASTS", "GSAT", "IRDM", "SATS", "VSAT"]},
]


# ────────────────────────── 基础工具 ──────────────────────────
def _get(url, headers=None, encoding="utf-8", retry=2):
    """HTTP GET，失败重试；返回文本。异常向上抛，由调用方决定降级。"""
    h = dict(UA)
    if headers:
        h.update(headers)
    last = None
    for i in range(retry + 1):
        try:
            req = urllib.request.Request(url, headers=h)
            with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
                return r.read().decode(encoding, errors="replace")
        except Exception as e:      # noqa: BLE001 — 网络类异常统一重试
            last = e
            time.sleep(0.4 * (i + 1))
    raise last


def _f(v, default=None):
    """安全转 float：空值/ '--' / None 一律返回 default，绝不臆造数值。"""
    if v is None:
        return default
    s = str(v).strip().replace(",", "")
    if s in ("", "--", "-", "N/A", "null", "None"):
        return default
    try:
        return float(s)
    except Exception:
        return default


def _now_et():
    return datetime.now(timezone.utc).astimezone(_ET)


def market_phase(now_et=None):
    """美股市场状态判定（美东时间，含夏令时）。

    返回 (phase, phase_cn, is_live)：
      盘中 live  09:30–16:00  → is_live=True  （实时行情）
      盘前 pre   04:00–09:30
      盘后 post  16:00–20:00
      休市 closed 其余 / 周末
    """
    t = now_et or _now_et()
    if t.weekday() >= 5:
        return "closed", "休市（周末）", False
    m = t.hour * 60 + t.minute
    if 9 * 60 + 30 <= m < 16 * 60:
        return "live", "盘中（实时行情）", True
    if 4 * 60 <= m < 9 * 60 + 30:
        return "pre", "盘前时段", False
    if 16 * 60 <= m < 20 * 60:
        return "post", "盘后时段", False
    return "closed", "休市", False


# ────────────────────────── 实时快照 ──────────────────────────
def _parse_sina(txt):
    """解析新浪 gb_ 返回：var hq_str_gb_xlk="f0,f1,...";

    字段索引（0-based，实测 2026-09-02）：
      0 名称  1 现价  2 涨跌幅%  3 时间(HKT)  4 涨跌额  5 开  6 高  7 低
      8 52周高 9 52周低 10 成交量 11 10日均量 12 总市值
      21 盘后价 22 盘后涨跌幅 23 盘后涨跌额 24 盘后时间(ET) 25 收盘时间(ET)
      26 昨收
    """
    out = {}
    for m in re.finditer(r'var hq_str_gb_(\w+)="([^"]*)"', txt):
        code, body = m.group(1).upper(), m.group(2)
        f = body.split(",")
        if len(f) < 27 or not f[1]:
            continue                      # 空串=该代码无数据，跳过而非填 0
        out[code] = {
            "name": f[0].strip(),
            "last": _f(f[1]),
            "pct": _f(f[2]),
            "chg": _f(f[4]),
            "open": _f(f[5]),
            "high": _f(f[6]),
            "low": _f(f[7]),
            "wk52_high": _f(f[8]),
            "wk52_low": _f(f[9]),
            "volume": _f(f[10]),
            "avg_vol_10d": _f(f[11]),
            "mktcap": _f(f[12]),
            "prev_close": _f(f[26]),
            "after_price": _f(f[21]),
            "after_pct": _f(f[22]),
            "after_chg": _f(f[23]),
            "after_time_et": f[24].strip() or "",
            "close_time_et": f[25].strip() or "",
            "quote_time_hkt": f[3].strip() or "",
        }
    return out


def _parse_tencent(txt):
    """解析腾讯 usXXX 返回（备用源）：v_usXLK="f0~f1~...";

    【重要】腾讯美股实时字段实测（2026-09-03，usXLK / usNVDA 均验证）：
      1 名称  3 现价  4 昨收  5 开  6 成交量
      30 时间(YYYY-MM-DD HH:MM:SS)  31 涨跌额  32 涨跌幅(%)  ← 涨跌幅在 32，非 34！
      33 最高  34 最低  35 币种
    注意：腾讯实时代码**不带** .AM 后缀（带后缀返回 v_pv_none_match 无数据），
      故此处正则允许点号，调用方须传 usXLK 而非 usXLK.AM。
    """
    out = {}
    for m in re.finditer(r'v_us([\w.]+)="([^"]*)"', txt):
        code, body = m.group(1).upper(), m.group(2)
        f = body.split("~")
        if len(f) < 36 or not f[3]:
            continue
        out[code] = {
            "name": f[1].strip(),
            "last": _f(f[3]),
            "prev_close": _f(f[4]),
            "open": _f(f[5]),
            "volume": _f(f[6]),
            "chg": _f(f[31]),
            "pct": _f(f[32]),
            "high": _f(f[33]),
            "low": _f(f[34]),
            "quote_time_hkt": f[30].strip() or "",
            "after_price": None, "after_pct": None, "after_chg": None,
            "after_time_et": "", "close_time_et": "",
            "wk52_high": None, "wk52_low": None, "mktcap": None, "avg_vol_10d": None,
        }
    return out


def fetch_snapshot(force=False):
    """抓取全部板块+宽基的实时快照。

    主源新浪；主源整体失败或返回不足时自动切腾讯。
    结果写入缓存（TTL 30s），返回 dict。
    """
    if not force and SNAP_F.exists():
        age = time.time() - SNAP_F.stat().st_mtime
        if age < SNAP_TTL:
            try:
                return json.loads(SNAP_F.read_text(encoding="utf-8"))
            except Exception:
                pass                       # 缓存损坏则重新抓取

    codes = [s["sina"] for s in ALL]
    rows, src, err = {}, "", ""

    # ① 主源：新浪
    try:
        txt = _get("https://hq.sinajs.cn/list=" + ",".join(codes), headers=SINA_REF,
                   encoding="gbk")
        rows = _parse_sina(txt)
        src = "新浪财经"
    except Exception as e:
        err = "新浪: %s" % e

    # ② 备源：腾讯（主源数据不足时补齐/整体兜底）
    if len(rows) < len(ALL):
        try:
            tx_codes = [s["code"] for s in ALL]
            txt = _get("https://qt.gtimg.cn/q=" + ",".join("us" + c for c in tx_codes))
            tx = _parse_tencent(txt)
            for k, v in tx.items():
                if k not in rows:
                    rows[k] = v
            src = (src + " + 腾讯财经").strip(" +") if src else "腾讯财经"
        except Exception as e:
            err = (err + " | 腾讯: %s" % e).strip(" |")

    if not rows:
        raise RuntimeError("行情源不可用（%s）" % (err or "未知原因"))

    now_et = _now_et()
    phase, phase_cn, is_live = market_phase(now_et)
    snap = {
        "ok": True,
        "source": src,
        "source_detail": SOURCE_LABEL,
        "fetched_at_hkt": datetime.now(_HKT).strftime("%Y-%m-%d %H:%M:%S"),
        "fetched_at_et": now_et.strftime("%Y-%m-%d %H:%M:%S"),
        "tz_hkt": "HKT(UTC+8)",
        "tz_et": "ET(美东，自动夏令时)",
        "phase": phase,
        "phase_cn": phase_cn,
        "is_live": is_live,
        "quotes": rows,
        "missing": [s["code"] for s in ALL if s["code"] not in rows],
    }
    # 缓存落盘（即使部分缺失也缓存，避免连续失败时反复打源）
    SNAP_F.write_text(json.dumps(snap, ensure_ascii=False), encoding="utf-8")
    return snap


# ────────────────────────── 任意个股实时行情（主题板块 / 自定义）──────────────────────────
def fetch_tickers(codes, force=False):
    """抓取任意美股代码实时行情（用于主题板块篮子与用户自定义）。

    主源新浪（gb_<code>，与板块一致）；主源整体失败时自动切腾讯（us<CODE>，无 .AM 后缀，
    已修正字段映射）。返回 (rows, src)：rows 为 {CODE: {...}}，仅含成功取到的代码。
    不成功的代码直接不出现在 rows 中，由上层标记 missing，绝不填 0。
    """
    codes = [str(c).upper().strip() for c in (codes or []) if c]
    seen, uniq = set(), []
    for c in codes:
        if c not in seen:
            seen.add(c)
            uniq.append(c)
    if not uniq:
        raise RuntimeError("未提供任何代码")

    rows, src, err = {}, "", ""
    # ① 主源：新浪
    try:
        sina_codes = ["gb_" + c.lower() for c in uniq]
        txt = _get("https://hq.sinajs.cn/list=" + ",".join(sina_codes), headers=SINA_REF,
                   encoding="gbk")
        rows = _parse_sina(txt)
        src = "新浪财经"
    except Exception as e:      # noqa: BLE001
        err = "新浪: %s" % e

    # ② 备源：腾讯（主源数据不足时补齐）
    if len(rows) < len(uniq):
        try:
            txt = _get("https://qt.gtimg.cn/q=" + ",".join("us" + c for c in uniq))
            tx = _parse_tencent(txt)
            for k, v in tx.items():
                if k not in rows:
                    rows[k] = v
            if tx:
                src = (src + " + 腾讯财经").strip(" +") if src else "腾讯财经"
        except Exception as e:      # noqa: BLE001
            err = (err + " | 腾讯: %s" % e).strip(" |")

    if not rows:
        raise RuntimeError("行情源不可用（%s）" % (err or "未知原因"))
    return rows, src


def _quote_of(d, code):
    """从原始快照抽取单只行情，pct 缺失时用 last/prev_close 反算；均缺失则记为 None。"""
    if not d or d.get("last") is None:
        return None
    pct = d.get("pct")
    if pct is None and d.get("prev_close"):
        pct = round((d["last"] / d["prev_close"] - 1) * 100, 2)
    chg = d.get("chg")
    if chg is None and d.get("last") is not None and d.get("prev_close") is not None:
        chg = round(d["last"] - d["prev_close"], 4)
    return {
        "code": code, "name": d.get("name") or code,
        "last": d.get("last"), "prev_close": d.get("prev_close"),
        "pct": pct, "chg": chg,
        "high": d.get("high"), "low": d.get("low"), "volume": d.get("volume"),
    }


def build_quotes(codes, force=False):
    """任意代码行情查询（用于自定义主题 / 单票校验）。返回 {code: quote}。"""
    codes = [str(c).upper().strip() for c in (codes or []) if c]
    try:
        rows, src = fetch_tickers(codes, force=force)
    except Exception as e:
        return {"ok": False, "empty": True, "quotes": {},
                "msg": "暂无数据：行情获取失败", "howto": str(e)}
    q = {}
    for c in codes:
        d = _quote_of(rows.get(c), c)
        if d:
            q[c] = d
    return {
        "ok": True, "empty": (len(q) == 0),
        "source": src, "source_detail": SOURCE_LABEL,
        "fetched_at_hkt": datetime.now(_HKT).strftime("%Y-%m-%d %H:%M:%S"),
        "quotes": q, "missing": [c for c in codes if c not in q],
    }


def build_themes(force=False, custom=None):
    """组装主题概念板块。

    custom: 用户自定义主题列表 [{id?, cn, en?, desc?, stocks:[...]}]，合并进内置主题一起聚合。
    聚合口径：等权平均涨跌幅；宽度=涨/跌/平家数；领涨/领跌=成分股涨跌幅极值。
    单个成分缺数据则跳过（计入 missing），不填充；整主题全缺则不上榜。
    """
    themes = [dict(t) for t in THEMES]
    if custom:
        for i, t in enumerate(custom):
            stocks = [str(s).upper().strip() for s in (t.get("stocks") or []) if s]
            if not stocks:
                continue
            themes.append({
                "id": t.get("id") or ("custom_%d_%d" % (int(time.time()), i)),
                "cn": (t.get("cn") or "自定义主题").strip()[:20],
                "en": (t.get("en") or "").strip()[:40],
                "desc": (t.get("desc") or "").strip()[:60],
                "stocks": stocks, "custom": True,
            })

    # 收集全部成分代码（去重），一次抓取，避免 N 次请求
    all_codes, seen = [], set()
    for t in themes:
        for s in t["stocks"]:
            if s not in seen:
                seen.add(s)
                all_codes.append(s)

    try:
        rows, src = fetch_tickers(all_codes, force=force)
    except Exception as e:
        # 网络/数据源不可用：HTTP 200 + 明确占位（项目红线：绝不编造）
        return {
            "ok": False, "empty": True, "themes": [],
            "source": "", "source_detail": SOURCE_LABEL,
            "fetched_at_hkt": datetime.now(_HKT).strftime("%Y-%m-%d %H:%M:%S"),
            "fetched_at_et": _now_et().strftime("%Y-%m-%d %H:%M:%S"),
            "tz_hkt": "HKT(UTC+8)", "tz_et": "ET(美东，自动夏令时)",
            "phase": "closed", "phase_cn": "", "is_live": False,
            "theme_count": 0, "missing": all_codes,
            "msg": "暂无数据：主题板块行情获取失败",
            "howto": "%s。数据源为公开美股行情接口，请确认网络连通后重试。" % e,
            "disclaimer": "本页数据来自公开行情接口，仅供研究参考，不构成投资建议。",
        }

    phase, phase_cn, is_live = market_phase()
    out = []
    for t in themes:
        cons = []
        for code in t["stocks"]:
            d = _quote_of(rows.get(code), code)
            if d:
                cons.append(d)
        if not cons:
            continue
        pcts = [c["pct"] for c in cons if c["pct"] is not None]
        agg = round(sum(pcts) / len(pcts), 2) if pcts else None
        up = sum(1 for c in cons if (c["pct"] or 0) > 0)
        down = sum(1 for c in cons if (c["pct"] or 0) < 0)
        ranked = sorted(cons, key=lambda c: (c["pct"] is None, -(c["pct"] or 0)))
        out.append({
            "id": t["id"], "cn": t["cn"], "en": t.get("en") or "", "desc": t.get("desc") or "",
            "custom": bool(t.get("custom", False)),
            "agg_pct": agg, "member_count": len(cons),
            "up": up, "down": down, "flat": len(cons) - up - down,
            "leader": ranked[0] if ranked else None,
            "laggard": ranked[-1] if ranked else None,
            "members": cons,
        })
    out.sort(key=lambda x: (x["agg_pct"] is None, -(x["agg_pct"] or 0)))

    return {
        "ok": True, "empty": False,
        "source": src, "source_detail": SOURCE_LABEL,
        "source_url": "https://finance.sina.com.cn/stock/usstock/ ; https://gu.qq.com/us",
        "fetched_at_hkt": datetime.now(_HKT).strftime("%Y-%m-%d %H:%M:%S"),
        "fetched_at_et": _now_et().strftime("%Y-%m-%d %H:%M:%S"),
        "tz_hkt": "HKT(UTC+8)", "tz_et": "ET(美东，自动夏令时)",
        "phase": phase, "phase_cn": phase_cn, "is_live": is_live,
        "theme_count": len(out), "themes": out,
        "missing": [c for c in all_codes if c not in rows],
        "weight_note": "主题板块为等权成分股聚合（非官方指数），涨跌以成分股等权平均涨跌幅计。",
        "disclaimer": "本页数据来自公开行情接口，仅供研究参考，不构成投资建议。主题板块为概念篮子，非交易所官方指数。",
    }


# ────────────────────────── 历史日 K ──────────────────────────
def fetch_kline(code, days=HIST_DAYS):
    """腾讯美股日 K。返回 [{'date','open','close','high','low','volume'}, ...]（升序）。"""
    meta = next((m for m in ALL if m["code"] == code), None)
    if not meta:
        return []
    url = ("https://web.ifzq.gtimg.cn/appstock/app/usfqkline/get?param=%s,day,,,%d,qfq"
           % (meta["tx"], days))
    txt = _get(url)
    try:
        data = json.loads(txt)["data"][meta["tx"]]
    except Exception as e:
        raise RuntimeError("日K解析失败(%s): %s" % (code, e))
    raw = data.get("qfqday") or data.get("day") or []
    out = []
    for r in raw:
        if len(r) < 5:
            continue
        out.append({
            "date": r[0],
            "open": _f(r[1]),
            "close": _f(r[2]),
            "high": _f(r[3]),
            "low": _f(r[4]),
            "volume": _f(r[5]) if len(r) > 5 else None,
        })
    return out


def _hist_load():
    if HIST_F.exists():
        try:
            return json.loads(HIST_F.read_text(encoding="utf-8"))
        except Exception:
            return {}
    return {}


def _hist_save(h):
    HIST_F.write_text(json.dumps(h, ensure_ascii=False), encoding="utf-8")


def sync_history(days=HIST_DAYS, force=False):
    """把日 K 归档到本地（按交易日增量补齐）。

    首次运行会直接补齐最近 N 个交易日，因此页面第一天就有趋势数据，
    不需要等日历天累积。
    """
    h = _hist_load()
    changed = 0
    for m in ALL:
        code = m["code"]
        have = h.get(code) or {}
        if not force and have and len(have) >= days * 0.6:
            continue                       # 已有足够历史，跳过
        try:
            kl = fetch_kline(code, days)
        except Exception:
            continue                       # 单只失败不影响其他
        for bar in kl:
            if bar["close"] is None:
                continue
            if bar["date"] not in have:
                have[bar["date"]] = bar
                changed += 1
        h[code] = dict(sorted(have.items()))
    if changed or force:
        _hist_save(h)
    return {"ok": True, "added": changed, "symbols": len(h)}


def history(codes=None, days=60):
    """读取归档历史。返回 {code: [bar, ...]}（升序，最多 days 条）。"""
    h = _hist_load()
    if not h:
        sync_history()
        h = _hist_load()
    out = {}
    for code in (codes or [m["code"] for m in ALL]):
        series = list((h.get(code) or {}).values())
        out[code] = series[-days:]
    return out


def momentum(code, snap_last=None):
    """计算动量：5/20/60 交易日涨跌幅 + 相对标普500超额。

    纯历史计算，缺失返回 None（前端显示"—"），绝不填 0。
    """
    h = _hist_load()
    s = list((h.get(code) or {}).values())
    if len(s) < 2:
        return {"d1": None, "d5": None, "d20": None, "d60": None, "vs_spy": None}

    def ret(n):
        if len(s) <= n:
            return None
        a, b = s[-1 - n]["close"], s[-1]["close"]
        if not a or not b:
            return None
        return round((b / a - 1) * 100, 2)

    spy = list((h.get("SPY") or {}).values())
    vs = None
    if len(spy) > 20 and len(s) > 20 and spy[-21]["close"] and s[-21]["close"]:
        r_s = s[-1]["close"] / s[-21]["close"] - 1
        r_b = spy[-1]["close"] / spy[-21]["close"] - 1
        vs = round((r_s - r_b) * 100, 2)
    return {"d1": ret(1), "d5": ret(5), "d20": ret(20), "d60": ret(60), "vs_spy": vs}


# ────────────────────────── 组装输出 ──────────────────────────
def build(force=False):
    """组装接口输出：板块榜 + 宽基 + 市场状态 + 溯源信息。"""
    snap = fetch_snapshot(force=force)
    q = snap["quotes"]

    def pack(m, kind):
        d = q.get(m["code"])
        if not d:
            return None                    # 缺数据即缺，不填充
        last, prev = d.get("last"), d.get("prev_close")
        pct = d.get("pct")
        if pct is None and last and prev:
            pct = round((last / prev - 1) * 100, 2)
        chg = d.get("chg")
        if chg is None and last is not None and prev is not None:
            chg = round(last - prev, 4)
        amp = None
        if d.get("high") and d.get("low") and prev:
            amp = round((d["high"] - d["low"]) / prev * 100, 2)
        pos52 = None
        if d.get("wk52_high") and d.get("wk52_low") and last is not None:
            span = d["wk52_high"] - d["wk52_low"]
            if span and span > 0:
                pos52 = round((last - d["wk52_low"]) / span * 100, 2)
        return {
            "code": m["code"], "cn": m["cn"], "en": m["en"], "kind": kind,
            "name": d.get("name") or m["cn"],
            "last": last, "prev_close": prev, "pct": pct, "chg": chg,
            "open": d.get("open"), "high": d.get("high"), "low": d.get("low"),
            "amp": amp, "volume": d.get("volume"), "mktcap": d.get("mktcap"),
            "wk52_high": d.get("wk52_high"), "wk52_low": d.get("wk52_low"),
            "pos52": pos52,
            "after": ({"price": d.get("after_price"), "pct": d.get("after_pct"),
                       "chg": d.get("after_chg"), "time_et": d.get("after_time_et")}
                      if d.get("after_price") else None),
            "close_time_et": d.get("close_time_et"),
            "quote_time_hkt": d.get("quote_time_hkt"),
            "mom": momentum(m["code"]),
        }

    sectors = [x for x in (pack(m, "sector") for m in SECTORS) if x]
    benchs = [x for x in (pack(m, "bench") for m in BENCHMARKS) if x]
    sectors.sort(key=lambda x: (x["pct"] is None, -(x["pct"] or 0)))

    spy = next((b for b in benchs if b["code"] == "SPY"), None)
    if spy and spy.get("pct") is not None:
        for s in sectors:
            if s.get("pct") is not None:
                s["excess"] = round(s["pct"] - spy["pct"], 2)
            else:
                s["excess"] = None

    up = sum(1 for s in sectors if (s.get("pct") or 0) > 0)
    down = sum(1 for s in sectors if (s.get("pct") or 0) < 0)

    return {
        "ok": True,
        "empty": False,
        "source": snap["source"],
        "source_detail": snap["source_detail"],
        "source_url": "https://finance.sina.com.cn/stock/usstock/ ; https://gu.qq.com/us",
        "fetched_at_hkt": snap["fetched_at_hkt"],
        "fetched_at_et": snap["fetched_at_et"],
        "tz_hkt": snap["tz_hkt"],
        "tz_et": snap["tz_et"],
        "phase": snap["phase"],
        "phase_cn": snap["phase_cn"],
        "is_live": snap["is_live"],
        "sector_count": len(sectors),
        "breadth": {"up": up, "down": down, "flat": len(sectors) - up - down},
        "sectors": sectors,
        "benchmarks": benchs,
        "missing": snap["missing"],
        "disclaimer": "本页数据来自公开行情接口，仅供研究参考，不构成投资建议。",
    }


if __name__ == "__main__":
    import argparse
    def fmtPct(v):
        if v is None:
            return "—"
        return ("%+.2f%%" % v)

    ap = argparse.ArgumentParser(description="美股板块行情")
    ap.add_argument("--snapshot", action="store_true", help="打印实时快照（GICS 板块）")
    ap.add_argument("--themes", action="store_true", help="打印主题概念板块聚合")
    ap.add_argument("--sync", action="store_true", help="同步历史日K")
    ap.add_argument("--json", action="store_true", help="以 JSON 输出")
    a = ap.parse_args()

    if a.sync:
        print(json.dumps(sync_history(force=True), ensure_ascii=False))
    elif a.themes:
        d = build_themes(force=True)
        if a.json:
            print(json.dumps(d, ensure_ascii=False, indent=2))
        else:
            print("【主题概念板块】%s  来源：%s" % (d.get("fetched_at_hkt"), d.get("source")))
            print("%-14s %8s  %-22s  宽度(涨/跌/平)" % ("主题", "等权涨跌", "领涨→领跌"))
            for t in d.get("themes", []):
                lead = "%s%s" % (t["leader"]["code"], fmtPct(t["leader"]["pct"])) if t.get("leader") else "—"
                lag = "%s%s" % (t["laggard"]["code"], fmtPct(t["laggard"]["pct"])) if t.get("laggard") else "—"
                print("%-14s %+7.2f%%  %-22s  %d/%d/%d"
                      % (t["cn"], t["agg_pct"] or 0, "%s → %s" % (lead, lag), t["up"], t["down"], t["flat"]))
            if d.get("missing"):
                print("缺失代码：", ", ".join(d["missing"]))
    elif a.snapshot:
        d = build(force=True)
        if a.json:
            print(json.dumps(d, ensure_ascii=False, indent=2))
        else:
            print("【美股板块】%s  %s（美东 %s）  来源：%s"
                  % (d["fetched_at_hkt"], d["phase_cn"], d["fetched_at_et"], d["source"]))
            print("%-6s %-8s %10s %8s %10s" % ("代码", "板块", "现价", "涨跌幅", "成交额(股)"))
            for s in d["sectors"]:
                print("%-6s %-8s %10.2f %+7.2f%% %12s"
                      % (s["code"], s["cn"], s["last"] or 0, s["pct"] or 0,
                         format(int(s["volume"] or 0), ",")))
            print("宽基：", "  ".join("%s %+.2f%%" % (b["cn"], b["pct"] or 0) for b in d["benchmarks"]))
            print("市场宽度：涨 %d / 跌 %d / 平 %d" % (d["breadth"]["up"], d["breadth"]["down"], d["breadth"]["flat"]))
    else:
        ap.print_help()
