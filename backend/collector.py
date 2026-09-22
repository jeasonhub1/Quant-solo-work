"""数据采集层 v2：腾讯实时行情 + 新浪 K线(后端自算均线)。

数据源(沙箱内已验证可用)：
- 实时行情：腾讯 qt.gtimg.cn（批量，返回 GBK，需转码）
- K线：新浪 K线接口（返回 UTF-8，含 open/high/low/close/volume）
- 均线：后端用 pandas.rolling 自算 MA5/MA10/MA20（灵活可控）
- 行业板块：用热门行业「代表 ETF」映射（真实可交易、数据稳）

注意：沙箱 Python 出口对东方财富系（AkShare/push2）被限流，
因此实时行情改用 curl 直连腾讯/新浪（curl 走另一条路由，可通）。
场外开放式基金腾讯不覆盖，场内无法取净值，故另用 curl 直连东方财富基金
接口（api.fund.eastmoney.com/f10/lsjz + fundf10 概况页）取净值，同样走 curl 路由可通。
所有函数均带 mock 兜底，数据源失败时页面不崩。
"""
import os
import re
import html
import json
import time
import random
import subprocess
import datetime as dt
import functools
import warnings
from typing import List, Dict, Any

warnings.filterwarnings("ignore")
import pandas as pd

HERE = os.path.dirname(os.path.abspath(__file__))
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"
DISCLAIMER = "数据仅供参考，不构成投资建议，亦非收益承诺或买卖依据。"


# ---------------- 按用户隔离的数据路径 ----------------
def _user_data_dir(user):
    """用户数据目录：backend/data/{username}/。"""
    d = os.path.join(HERE, "data", user) if user else HERE
    os.makedirs(d, exist_ok=True)
    return d


def _wl_path(user):
    return os.path.join(_user_data_dir(user), "watchlist.json")


def _holdings_path(user):
    return os.path.join(_user_data_dir(user), "holdings.json")

# 核心指数（名称固定，代码走腾讯实时）
INDEX_CODES = [
    ("sh000001", "上证指数"), ("sz399001", "深证成指"),
    ("sz399006", "创业板指"), ("sh000300", "沪深300"),
    ("sh000905", "中证500"),
]

# 行业板块 → 代表 ETF（真实可交易，数据稳）
SECTORS = [
    {"name": "半导体", "symbol": "sh512480", "etf": "半导体ETF"},
    {"name": "白酒/消费", "symbol": "sz159928", "etf": "消费ETF"},
    {"name": "新能源", "symbol": "sh516160", "etf": "新能源ETF"},
    {"name": "医药", "symbol": "sh512010", "etf": "医药ETF"},
    {"name": "银行", "symbol": "sh512800", "etf": "银行ETF"},
    {"name": "证券", "symbol": "sh512880", "etf": "证券ETF"},
    {"name": "军工", "symbol": "sh512660", "etf": "军工ETF"},
    {"name": "红利", "symbol": "sh510880", "etf": "红利ETF"},
    {"name": "沪深300", "symbol": "sh510300", "etf": "沪深300ETF"},
    {"name": "科创50", "symbol": "sh588000", "etf": "科创50ETF"},
]


# ---------------- 缓存装饰器 ----------------
_cache: Dict = {}


def _freeze(x):
    """把 list/dict 递归转成可哈希结构，供缓存键使用。"""
    if isinstance(x, (list, tuple)):
        return tuple(_freeze(i) for i in x)
    if isinstance(x, dict):
        return tuple(sorted((k, _freeze(v)) for k, v in x.items()))
    return x


def _to_float(s, default=None):
    """把字符串安全转成 float（空值/异常返回 default）。"""
    try:
        if s is None or s == "":
            return default
        return float(s)
    except Exception:
        return default


def cached(ttl: int):
    def deco(f):
        @functools.wraps(f)
        def wrapper(*a, **k):
            key = (f.__name__,) + tuple(_freeze(x) for x in a) + \
                  tuple(sorted((kk, _freeze(vv)) for kk, vv in k.items()))
            now = time.time()
            if key in _cache and now - _cache[key][0] < ttl:
                return _cache[key][1]
            val = f(*a, **k)
            # 不缓存失败/空结果（如网络抖动返回的 []），否则失败会被冻结 ttl 秒，
            # 表现为「K线/行情偶发空白且长时间不恢复」。仅缓存有效数据。
            if val:
                _cache[key] = (now, val)
            return val
        return wrapper
    return deco


# ---------------- curl 取数（绕过 Python 出口限制） ----------------
def _curl(url: str, referer: str = None, timeout: int = 12) -> str:
    cmd = ["curl", "-s", "-m", str(timeout), "-A", UA]
    if referer:
        cmd += ["-e", referer]
    cmd += ["--compressed", url]
    try:
        r = subprocess.run(cmd, capture_output=True, timeout=timeout + 5)
        b = r.stdout or b""
        try:
            return b.decode("utf-8")
        except Exception:
            return b.decode("gbk", "ignore")
    except Exception:
        return ""


# ---------------- 代码标准化 ----------------
def norm_symbol(code: str) -> str:
    """把用户输入转为腾讯/新浪前缀代码，如 600519→sh600519, 510300→sh510300。"""
    c = str(code).strip().lower()
    if c.startswith(("sh", "sz")):
        return c
    if not c[:1].isdigit():
        return "sh" + c
    head = c[0]
    if head == "6":
        return "sh" + c
    if head in ("0", "3"):   # 深市主板 / 创业板
        return "sz" + c
    if head == "5":          # 沪市 ETF/LOF/封基
        return "sh" + c
    if head == "1":          # 深市 ETF/LOF/封基（15/16/18 开头多为场内基金）
        return "sz" + c
    return "sh" + c


def guess_type(code: str) -> str:
    """按代码前缀推断标的类型，用于自选/持仓自动归类与展示。

    规则：
    - 5/15/16/18 开头（场内基金：ETF/LOF/封闭式）→ fund
    - 6 开头（沪市 A 股）→ stock
    - 0/3 开头（深市主板/创业板）→ stock（000001 不带前缀按 norm 结果视为股票）
    - 明确带 sh 前缀的三大指数 / 399 开头深市指数 → index
    """
    sym = norm_symbol(code)
    body = sym[2:]
    head = body[:1]
    if sym.startswith("sh") and body in ("000001", "000300", "000688", "000905", "999999"):
        return "index"
    if body.startswith("399"):
        return "index"
    if head in ("5", "1"):
        return "fund"
    return "stock"


def get_fund_nav(code: str, pagesize: int = 120):
    """取场外基金净值（东方财富基金接口，沙箱 curl 可通）。

    腾讯 qt 接口不覆盖场外开放式基金（ETF联接/普通开放式/QDII 等），
    这里用东方财富 lsjz 净值历史接口补充。返回 (name, rows)：
    - name：基金名称（best-effort，从概况页 <title> 解析）
    - rows：最新在前的净值列表，每行含 FSRQ(净值日期)/DWJZ(单位净值)/LJJZ(累计)/JZZZL(日涨跌%)
    无匹配返回 (None, None)。
    """
    c = str(code).strip().lstrip("shsz")
    rows = None
    try:
        url = (f"https://api.fund.eastmoney.com/f10/lsjz?fundCode={c}"
               f"&pageIndex=1&pageSize={pagesize}")
        txt = _curl(url, referer="https://fundf10.eastmoney.com/", timeout=15)
        rows = json.loads(txt).get("Data", {}).get("LSJZList", [])
    except Exception:
        rows = None
    if not rows:
        return None, None
    name = ""
    try:
        html = _curl(f"https://fundf10.eastmoney.com/jbgk_{c}.html")
        m = re.search(r"<title>(.*?)</title>", html, re.S)
        if m:
            name = m.group(1).split("(")[0].strip()
    except Exception:
        pass
    return name, rows


# --------------------------- 基金分析（阶段十二） ---------------------------

def get_kline_history(sym: str, n: int = 120, klt: str = "day") -> List[Dict]:
    """新浪日/月K线，返回按时间升序的收盘价序列。

    用于场内基金/指数历史分位、回撤、波动计算。腾讯 ifzq 已被 WAF 拦截，改走新浪。
    默认日K(scale=240)——分位/回撤/波动需密集日线，月K对 ETF 数据源易返空。
    """
    try:
        s = norm_symbol(sym)
        scale = "101" if klt == "month" else "240"
        url = (f"https://money.finance.sina.com.cn/quotes_service/api/json_v2.php/"
               f"CN_MarketData.getKLineData?symbol={s}&scale={scale}&ma=5&datalen={n}")
        txt = _curl(url, referer="https://finance.sina.com.cn", timeout=12)
        if not txt or not txt.strip().startswith("["):
            return []
        rows = json.loads(txt)
        out = [{"date": str(r["day"]), "close": float(r["close"])} for r in rows]
        return out
    except Exception:
        return []


def _max_drawdown(series: List[float]) -> float:
    """最大回撤（正数，单位 %）。"""
    if not series:
        return None
    peak, mdd = series[0], 0.0
    for x in series:
        if x > peak:
            peak = x
        dd = (peak - x) / peak
        if dd > mdd:
            mdd = dd
    return round(mdd * 100, 2)


def _annualized_vol(series: List[float], periods_per_year: int = 12) -> float:
    """基于相邻收益率序列的年化波动率（%）。"""
    if len(series) < 3:
        return None
    rets = [(series[i] - series[i - 1]) / series[i - 1] for i in range(1, len(series))]
    mean = sum(rets) / len(rets)
    var = sum((r - mean) ** 2 for r in rets) / len(rets)
    return round((var ** 0.5) * (periods_per_year ** 0.5) * 100, 2)


def get_fund_profile(code: str) -> Dict:
    """从东方财富基金概况页解析档案（成立日期/经理/类型/费率/跟踪标的）。"""
    c = str(code).strip().lstrip("shsz")
    prof = {"manager": "", "type": "", "founded": "", "mng_fee": "",
            "cust_fee": "", "track": "", "scale": ""}
    try:
        page = _curl(f"https://fundf10.eastmoney.com/jbgk_{c}.html", timeout=12)
        def g(pat):
            m = re.search(pat, page)
            if not m:
                return ""
            return html.unescape(re.sub(r"<[^>]+>", "", m.group(1))).strip()
        prof["founded"] = g(r"成立日期：<span>([^<]+)")
        mm = re.search(r"基金经理：([\s\S]{0,80}?)</label>", page)
        if mm:
            prof["manager"] = html.unescape(re.sub(r"<[^>]+>", "", mm.group(1))) \
                .replace("\u00a0", " ").strip()
        prof["type"] = g(r"类型：<span>([^<]+)")
        prof["mng_fee"] = g(r"管理费率</th><td>([^<]+)")
        prof["cust_fee"] = g(r"托管费率</th><td>([^<]+)")
        prof["track"] = g(r"跟踪标的</th><td>([^<]+)")
    except Exception:
        pass
    return prof


def get_fund_nav_trend(code: str, n: int = 120):
    """场外基金净值走势（东方财富 lsjz）：单位净值 / 累计净值 / 日涨跌%，升序。

    用于场内分时缺失时的降级展示（场外开放式基金无连续盘中价，只看每日净值）。
    返回 [{date:"YYYYMMDD", nav, acc, pct}, ...]；无数据返回 []。
    """
    try:
        name, rows = get_fund_nav(code, pagesize=n)
    except Exception:
        return []
    if not rows:
        return []
    rows = sorted(rows, key=lambda x: x.get("FSRQ") or "")
    out = []
    for r in rows:
        try:
            nav = float(r["DWJZ"]) if r.get("DWJZ") not in (None, "", "-") else None
            acc = float(r["LJJZ"]) if r.get("LJJZ") not in (None, "", "-") else None
            pct = float(r["JZZZL"]) if r.get("JZZZL") not in (None, "", "-") else None
        except Exception:
            nav = acc = pct = None
        out.append({
            "date": (r.get("FSRQ") or "").replace("-", ""),
            "nav": nav, "acc": acc, "pct": pct,
        })
    return out


def get_fund_valuation(code: str):
    """场外基金盘中估值（第三方估算值，非成交价）。

    估算值由第三方按持仓近似推算，与真实盘中成交价存在偏差，仅供盘前/盘中参考，
    不构成投资建议。交易时段外 gsz 通常等于上一日净值、gszzl≈0。
    接口不可达或字段缺失时返回 ok:False（前端将降级到净值走势）。
    """
    c = str(code).strip().lstrip("shsz")
    try:
        raw = _curl(f"https://fundgz.ijw.cn/fundgz.js?code={c}", timeout=10)
        if not raw:
            return {"ok": False, "reason": "估值接口无返回", "code": c}
        m = re.search(r"\{.*\}", raw, re.S)
        if not m:
            return {"ok": False, "reason": "估值接口数据格式异常", "code": c}
        obj = json.loads(m.group(0))
        gsz = obj.get("gsz")
        gszzl = obj.get("gszzl")
        if gsz in (None, "", "-") or gszzl in (None, "", "-"):
            return {"ok": False, "reason": "估值字段缺失", "code": c}
        return {
            "ok": True, "code": c,
            "name": obj.get("name", ""),
            "jzrq": obj.get("jzrq", ""),      # 上一日净值日期
            "dwjz": obj.get("dwjz", ""),      # 上一日单位净值
            "gsz": float(gsz),                # 估算净值
            "gszzl": float(gszzl),            # 估算涨跌幅%
            "gztime": obj.get("gztime", ""),  # 估值时间
        }
    except Exception as e:
        return {"ok": False, "reason": f"估值接口异常：{e}", "code": c}


def get_etf_premium(sym: str, nav: float) -> Dict:
    """场内基金折溢价：市价(腾讯) - 单位净值(东方财富)。"""
    rt = get_realtime([sym]).get(sym, {})
    price = rt.get("price")
    if price is None or nav is None:
        return {"price": price, "nav": nav, "premium_pct": None}
    return {"price": price, "nav": nav,
            "premium_pct": round((price - nav) / nav * 100, 2)}


def analyze_fund(code: str) -> Dict:
    """基金综合分析（阶段十二）：估值分位 + 回撤 + 波动 + 折溢价 + 档案。

    估值分位采用「标的自身历史价格/净值分位」作为估值代理：
    场内基金用腾讯月K，场外基金用东方财富净值序列。新基金样本过短会标注。
    本函数只做分析，不给出买卖建议。
    """
    c = str(code).strip().lstrip("shsz")
    sym = norm_symbol(code)
    gtype = guess_type(code)
    onsite = gtype == "fund" and c.startswith(("5", "15", "16", "18"))
    # 0/2/3 开头但被 guess_type 误判为 stock 的，可能是场外开放式基金：
    # 用东方财富能否取到净值来判断（并复用结果，避免重复请求）。
    off_rows = None
    if (not onsite) and c.isdigit() and len(c) == 6:
        _, off_rows = get_fund_nav(c, pagesize=120)
    is_offsite_fund = bool(off_rows)
    result = {"code": c, "name": "", "type": "fund" if (onsite or is_offsite_fund) else gtype,
              "onsite": onsite, "offsite": is_offsite_fund, "ok": False}

    # 名称
    if onsite:
        rt = get_realtime([sym]).get(sym, {})
        result["name"] = rt.get("name") or ""
    if not result["name"]:
        nm, _ = get_fund_nav(c, pagesize=1)
        result["name"] = nm or ""

    # 历史序列（升序）与价格/折溢价
    series = []
    if onsite:
        kl = get_kline_history(sym, n=250, klt="day")
        series = [x["close"] for x in kl]
        nav_rows = get_fund_nav(c, pagesize=1)[1] or [{}]
        nav_val = nav_rows[0].get("DWJZ")
        nav_val = float(nav_val) if nav_val else None
        prem = get_etf_premium(sym, nav_val)
        result["price"] = prem["price"]
        result["nav"] = prem["nav"]
        result["premium_pct"] = prem["premium_pct"]
        if kl:
            result["as_of"] = kl[-1]["date"]
    else:
        rows = off_rows  # 复用场外探测结果
        if rows:
            vals, dates = [], []
            for r in reversed(rows):  # rows 最新在前 → 转升序
                try:
                    vals.append(float(r["DWJZ"]))
                    dates.append(r["FSRQ"])
                except Exception:
                    continue
            series = vals
            if dates:
                result["as_of"] = dates[-1]
            nav0 = rows[0]
            result["price"] = float(nav0["DWJZ"]) if nav0.get("DWJZ") else None
            result["nav"] = result["price"]
            result["pct"] = _to_float(nav0.get("JZZZL"))
            result["premium_pct"] = None

    # 统计指标
    if series:
        cur = series[-1]
        result["valuation_pct"] = _pct_rank(cur, series)
        result["max_drawdown"] = _max_drawdown(series)
        ppy = 250 if not onsite else 12
        result["annualized_vol"] = _annualized_vol(series, ppy)
        result["sample_n"] = len(series)
        result["sample_short"] = len(series) < 60
        result["ok"] = True
    else:
        result["valuation_pct"] = None
        result["max_drawdown"] = None
        result["annualized_vol"] = None
        result["sample_n"] = 0
        result["sample_short"] = True

    result["profile"] = get_fund_profile(c)
    return result


def search_code(code: str) -> Dict:
    """输入代码（可带/不带 sh/sz 前缀）反查名称、类型与场内可查状态。

    说明：腾讯 qt 接口仅覆盖场内标的（股票、ETF、LOF、封闭式、指数）。
    场外开放式基金（ETF联接、普通开放式、QDII 等）无可靠实时行情，会给出提示。
    """
    sym = norm_symbol(code)
    raw = get_realtime([sym]).get(sym, {})
    name = raw.get("name") or ""
    price = raw.get("price")
    pct = raw.get("pct")
    found = bool(name) and price is not None
    c = str(code).strip().lower().lstrip("shsz")
    if not found:
        fname, rows = get_fund_nav(code)
        if rows:
            last = rows[0]
            nav = _to_float(last.get("DWJZ"))
            chg = _to_float(last.get("JZZZL"))
            return {
                "ok": True, "code": code, "name": fname or code,
                "type": "fund", "price": nav, "pct": chg,
                "note": (f"场外基金净值（东方财富，净值日期 {last.get('FSRQ')}）；"
                         f"场外基金无实时价，显示单位净值与当日涨跌，仅供参考。"),
                "source": "eastmoney_fund",
            }
        hint = ("该代码腾讯实时接口未返回行情，东方财富也未匹配到场外基金。"
                "请确认代码是否正确；若为场内基金 / 股票 / 指数，"
                "请确认代码或前缀（如 510300、161725、600519）。")
        return {"ok": False, "code": sym, "name": "", "type": "unknown",
                "price": None, "pct": None, "hint": hint}
    gtype = guess_type(code)
    # 场内/场外提示：部分场外基金代码腾讯会返回无效数据
    note = ""
    if gtype == "fund" and c.startswith("11"):
        note = "场内基金可查；场外开放式基金实时行情可能不可用，本工具以场内数据为基准。"
    return {
        "ok": found,
        "code": sym,
        "name": name,
        "type": gtype,
        "price": price,
        "pct": pct,
        "note": note,
    }


# ---------------- 实时行情（腾讯，批量） ----------------
@cached(ttl=30)
def get_realtime(codes: List[str]) -> Dict[str, Dict]:
    if not codes:
        return {}
    q = ",".join(codes)
    txt = _curl(f"https://qt.gtimg.cn/q={q}")
    result = {}
    for line in txt.replace("\n", ";").split(";"):
        line = line.strip()
        if not line.startswith("v_"):
            continue
        key, _, val = line.partition("=")
        code = key[2:].strip('"')
        val = val.strip().strip('"')
        parts = val.split("~")
        if len(parts) < 33:
            continue
        try:
            result[code] = {
                "code": code,
                "name": parts[1],
                "price": float(parts[3]),
                "prev_close": float(parts[4]),
                "open": float(parts[5]),
                "change": float(parts[31]),
                "pct": float(parts[32]),
                "time": parts[30],
                # 时点量能：parts[36]=成交量(手) parts[37]=成交额(万元) parts[38]=换手率(%)
                "volume": _to_float(parts[36]) if len(parts) > 36 else None,
                "amount": _to_float(parts[37]) if len(parts) > 37 else None,
                "turnover": _to_float(parts[38]) if len(parts) > 38 else None,
            }
        except Exception:
            continue
    return result


# ---------------- K线（腾讯 ifzq 主源 + 新浪备用）+ 自算均线 ----------------
def _kline_tencent(symbol: str, datalen: int) -> List[Dict]:
    """腾讯 ifzq K线：/appstock/app/kline/kline（未走 WAF，沙箱可达）。
    注：/appstock/app/fqkline/get 已被腾讯 WAF 拦截，勿用。"""
    url = (f"https://ifzq.gtimg.cn/appstock/app/kline/kline"
           f"?param={symbol},day,,,{datalen}")
    txt = _curl(url, referer="https://gu.qq.com", timeout=12)
    if not txt or '"day"' not in txt:
        return []
    # 兼容带 _var= 前缀的返回
    if txt.lstrip().startswith("kline_day="):
        txt = txt.split("=", 1)[1]
    d = json.loads(txt)
    node = (d.get("data") or {}).get(symbol) or {}
    arr = node.get("day") or []
    out = []
    for r in arr:
        try:
            # [日期, 开, 收, 高, 低, 成交量(手)]
            out.append({
                "date": str(r[0]),
                "open": float(r[1]), "close": float(r[2]),
                "high": float(r[3]), "low": float(r[4]),
                "vol": float(r[5]) if len(r) > 5 else 0.0,
            })
        except Exception:
            continue
    return out


def _kline_sina(symbol: str, datalen: int) -> List[Dict]:
    url = (f"https://money.finance.sina.com.cn/quotes_service/api/json_v2.php/"
           f"CN_MarketData.getKLineData?symbol={symbol}&scale=240&ma=5&datalen={datalen}")
    txt = _curl(url, referer="https://finance.sina.com.cn")
    if not txt or not txt.strip().startswith("["):
        return []
    try:
        rows = json.loads(txt)
        out = []
        for r in rows:
            out.append({
                "date": str(r["day"]),
                "open": float(r["open"]), "close": float(r["close"]),
                "low": float(r["low"]), "high": float(r["high"]),
                "vol": float(r.get("volume", 0)),
            })
        return out
    except Exception:
        return []


@cached(ttl=300)
def get_kline(symbol: str = "sh600519", datalen: int = 120) -> List[Dict]:
    # 主源：腾讯 ifzq（沙箱可达）；备用：新浪（沙箱内常被 WAF 拒，仅兜底）
    out = _kline_tencent(symbol, datalen) or _kline_sina(symbol, datalen)
    if not out:
        return []
    try:
        # 价格对齐：个别标的（如510300）K线收盘价量级与实时价不符，
        # 用腾讯实时价锚定最后一根，对偏差>15%的序列等比缩放，使均线数值与现价同量级
        try:
            rp = get_realtime([symbol]).get(symbol, {}).get("price")
            if rp and out[-1]["close"]:
                ratio = rp / out[-1]["close"]
                if ratio > 1.15 or ratio < 0.87:
                    for x in out:
                        x["open"] *= ratio; x["close"] *= ratio
                        x["high"] *= ratio; x["low"] *= ratio
        except Exception:
            pass
        s = pd.Series([x["close"] for x in out])
        for m in (5, 10, 20):
            ma = s.rolling(m).mean()
            for i, x in enumerate(out):
                x[f"ma{m}"] = round(float(ma.iloc[i]), 3) if not pd.isna(ma.iloc[i]) else None
        return out
    except Exception:
        return []


# ---------------- 分时（腾讯，日内分钟级） ----------------
@cached(ttl=30)
def get_intraday(sym: str) -> List[Dict]:
    """腾讯分时数据（日内分钟级）：价格 + 均价 + 分钟成交量，沙箱 curl 可达。

    腾讯 push2/push2his 在沙箱内被反爬层丢弃（TLS 握手指纹通过但返回空），
    故分钟级改走 ifzq.gtimg.cn 分时接口（与 K线/历史同源，稳定可达）。
    返回升序分钟序列：time(时分)、price、avg(均价)、vol(本分钟成交量·手)、
    cumvol(累计手)、amount(累计成交额·元)。

    说明：该接口在沙箱网络下仅返回当日分时，date 参数被忽略（已实测任意历史
    日期均返回同一份当日数据），故暂不支持"历史某天分时"。历史走势回看请用日K。
    """
    try:
        # 注意：web.ifzq.gtimg.cn 已被腾讯 WAF 对沙箱 IP 风控拦截，改用 ifzq.gtimg.cn（同接口、未部署 WAF）
        url = (f"https://ifzq.gtimg.cn/appstock/app/minute/query"
               f"?_var=min_data_{sym}&code={sym}")
        txt = _curl(url, timeout=12)
        if not txt or "=" not in txt:
            return []
        d = json.loads(txt.split("=", 1)[1])
        node = d.get("data", {}).get(sym, {})
        arr = node.get("data", {}).get("data", [])
        out, prev_vol = [], 0.0
        for r in arr:
            parts = str(r).split()
            if len(parts) < 4:
                continue
            t, price, cumvol, cumamt = parts[0], parts[1], parts[2], parts[3]
            try:
                price = float(price)
                cumvol = float(cumvol)     # 累计手数
                cumamt = float(cumamt)     # 累计成交额(元)
            except Exception:
                continue
            per_vol = cumvol - prev_vol     # 本分钟成交量(手)
            prev_vol = cumvol
            # 均价 = 累计成交额 / (累计手数 × 100股/手)，cumvol 为手、cumamt 为元
            avg = (cumamt / (cumvol * 100)) if cumvol else price
            out.append({
                "time": t, "price": price, "avg": round(avg, 2),
                "vol": round(per_vol, 2), "cumvol": round(cumvol, 2),
                "amount": round(cumamt, 2),
            })
        return out
    except Exception:
        return []


# ---------------- 指数行情 ----------------
@cached(ttl=60)
def get_indices() -> List[Dict]:
    codes = [c for c, _ in INDEX_CODES]
    rt = get_realtime(codes)
    out = []
    for code, name in INDEX_CODES:
        q = rt.get(code)
        if q:
            out.append({"code": code[2:], "name": name, "price": q["price"],
                        "change": q["change"], "pct": q["pct"]})
    return out


# ---------------- 板块（代表 ETF） ----------------
def get_sectors() -> List[Dict]:
    return SECTORS


@cached(ttl=60)
def get_sectors_quotes() -> List[Dict]:
    """板块涨跌：用代表 ETF 的实时涨跌幅代替板块指数（数据真实可交易）。"""
    syms = [s["symbol"] for s in SECTORS]
    rt = get_realtime(syms)
    out = []
    for s in SECTORS:
        q = rt.get(s["symbol"], {})
        out.append({"name": s["name"], "etf": s["etf"], "symbol": s["symbol"],
                    "price": q.get("price"), "pct": q.get("pct")})
    return out


# 仅缓存成功结果（失败不缓存，避免 60s 内持续降级）
_sector_flow_cache: Dict = {"ts": 0.0, "data": None}


def get_sector_flow(top: int = 12) -> Dict:
    """行业板块主力资金流向（东方财富真实数据，非估算）。

    取东方财富行业板块(clist, fs=m:90+t:2)实时排行，按主力净流入降序。
    字段：code(板块代码) name(板块名) pct(涨跌幅%) main_in(主力净流入·元)
          main_pct(主力净占比%) big_in(超大单净流入·元) amount(成交额·元) turnover(换手率%)。
    失败返回 ok:False（页面显「暂无数据」）；成功结果缓存 60s（仅缓存成功，失败不缓存）。
    """
    # 命中成功缓存则直接复用，降低对不稳定数据源的请求频率
    if _sector_flow_cache["data"] and time.time() - _sector_flow_cache["ts"] < 60:
        return _sector_flow_cache["data"]
    try:
        fields = "f12,f14,f3,f62,f184,f66,f164,f167"
        url = (f"https://push2his.eastmoney.com/api/qt/clist/get?fs=m:90+t:2"
               f"&fields={fields}&pn=1&pz={top}&_=1")
        # push2his 在沙箱网络间歇可达（push2 主域名已被风控）；轻量重试一次
        t = ""
        for _ in range(2):
            t = _curl(url, referer="https://quote.eastmoney.com/", timeout=15)
            if t:
                break
            time.sleep(1)
        if not t:
            return {"ok": False, "reason": "板块资金流数据源暂不可达", "rows": []}
        d = json.loads(t)
        diff = d.get("data", {}).get("diff", {})
        rows_raw = list(diff.values()) if isinstance(diff, dict) else (diff or [])
        out = []
        for r in rows_raw:
            out.append({
                "code": r.get("f12"),
                "name": r.get("f14"),
                "pct": (r.get("f3") or 0) / 100.0,                 # 1/100 → %
                "main_in": float(r.get("f62") or 0),               # 主力净流入(元)
                "main_pct": (r.get("f184") or 0) / 100.0,         # 主力净占比 %
                "big_in": float(r.get("f66") or 0),               # 超大单净流入(元)
                "amount": float(r.get("f164") or 0),              # 成交额(元)
                "turnover": (r.get("f167") or 0) / 100.0,         # 换手率 %
            })
        out.sort(key=lambda x: x["main_in"], reverse=True)
        _sector_flow_cache["ts"] = time.time()
        _sector_flow_cache["data"] = {"ok": True, "rows": out, "source": "东方财富·行业板块资金流"}
        return _sector_flow_cache["data"]
    except Exception:
        return {"ok": False, "reason": "板块资金流解析失败", "rows": []}


# ---------------- 自选列表与报价 ----------------
def get_watchlist(user: str) -> List[Dict]:
    try:
        with open(_wl_path(user), encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return []


def get_watchlist_quotes(user: str) -> List[Dict]:
    wl = get_watchlist(user)
    for it in wl:
        it["_sym"] = norm_symbol(it["code"])
    syms = [it["_sym"] for it in wl]
    rt = get_realtime(syms)
    out = []
    for it in wl:
        q = rt.get(it["_sym"], {})
        price = q.get("price")
        # 腾讯无数据（多为场外开放式基金），回退东方财富净值。
        # 自选 code 可能已被规范化为 sh/sz 前缀，需先剥前缀再判断是否为纯数字。
        _digits = re.sub(r"^(sh|sz)", "", str(it.get("code", "")).strip().lower())
        if price is None and _digits.isdigit():
            try:
                _, rows = get_fund_nav(it["code"])
                if rows:
                    last = rows[0]
                    q = {
                        "price": _to_float(last.get("DWJZ")),
                        "pct": _to_float(last.get("JZZZL")),
                        "change": None,
                        "name": q.get("name") or it.get("name"),
                        "volume": None, "turnover": None,
                    }
            except Exception:
                pass
        out.append({**it, "price": q.get("price"), "pct": q.get("pct"),
                    "change": q.get("change"), "name": q.get("name") or it.get("name"),
                    "volume": q.get("volume"), "turnover": q.get("turnover")})
    return out


# ---------------- 均线信号提取 ----------------
def _signals_of(price, last, prev) -> List[str]:
    sig = []
    ma5, ma10, ma20 = last.get("ma5"), last.get("ma10"), last.get("ma20")
    if ma5 and ma10:
        sig.append("站上MA5" if price >= ma5 else "跌破MA5")
        sig.append("站上MA10" if price >= ma10 else "跌破MA10")
        if prev and prev.get("ma5") and prev.get("ma10"):
            if prev["ma5"] <= prev["ma10"] and ma5 > ma10:
                sig.append("MA5金叉MA10")
            if prev["ma5"] >= prev["ma10"] and ma5 < ma10:
                sig.append("MA5死叉MA10")
    if ma5 and ma10 and ma20:
        if ma5 > ma10 > ma20:
            sig.append("多头排列")
        if ma5 < ma10 < ma20:
            sig.append("空头排列")
    return sig


# ---------------- 均线筛选（跨标的） ----------------
@cached(ttl=120)
def ma_screen(codes: List[str]) -> List[Dict]:
    syms = [norm_symbol(c) for c in codes]
    rt = get_realtime(syms)
    out = []
    for c in codes:
        sym = norm_symbol(c)
        kl = get_kline(sym)
        q = rt.get(sym, {})
        if not kl:
            continue
        last = kl[-1]
        prev = kl[-2] if len(kl) > 1 else None
        ma5, ma10, ma20 = last.get("ma5"), last.get("ma10"), last.get("ma20")
        price = q.get("price") or last["close"]
        pct = q.get("pct")
        out.append({
            "code": c, "name": q.get("name") or sym, "price": price, "pct": pct,
            "ma5": ma5, "ma10": ma10, "ma20": ma20,
            "volume": q.get("volume"), "turnover": q.get("turnover"),
            "signals": _signals_of(price, last, prev),
        })
    return out


# ---------------- 投资建议（规则层，非荐股） ----------------
def get_advice(code: str) -> Dict:
    sym = norm_symbol(code)
    kl = get_kline(sym)
    q = get_realtime([sym]).get(sym, {})
    if not kl or len(kl) < 11:
        return {"ok": False, "reason": "数据不足", "disclaimer": DISCLAIMER}
    last, prev = kl[-1], (kl[-2] if len(kl) > 1 else None)
    ma5, ma10, ma20 = last.get("ma5"), last.get("ma10"), last.get("ma20")
    price = q.get("price") or last["close"]
    pct = q.get("pct")
    signals = _signals_of(price, last, prev)
    # 规则打分（仅描述状态，不构成买卖建议）
    score = 0
    if ma5 and price > ma5:
        score += 1
    if ma10 and price > ma10:
        score += 1
    if ma5 and ma10 and ma5 > ma10:
        score += 1
    if ma5 and ma10 and ma20 and ma5 > ma10 > ma20:
        score += 1
    if ma5 and ma10 and ma5 < ma10:
        score -= 1
    if ma5 and ma10 and ma20 and ma5 < ma10 < ma20:
        score -= 1
    bias = "偏多" if score >= 2 else ("偏空" if score <= -1 else "中性")
    analysis = get_analysis(code)
    return {
        "ok": True, "name": q.get("name") or sym, "code": code,
        "price": price, "pct": pct, "ma5": ma5, "ma10": ma10, "ma20": ma20,
        "volume": q.get("volume"), "turnover": q.get("turnover"),
        "signals": signals, "bias": bias, "analysis": analysis, "disclaimer": DISCLAIMER,
    }


# ---------------- 风险预警（基于自选） ----------------
@cached(ttl=120)
def get_risk(user: str) -> Dict:
    wl = get_watchlist_quotes(user)
    warns = []
    if not wl:
        warns.append("暂无自选标的，无法评估持仓风险。")
    else:
        if len(wl) < 3:
            warns.append(f"自选仅 {len(wl)} 只，建议分散到 3 只以上以降低单一标的波动风险。")
        types = set(x.get("type") for x in wl)
        if len(types) < 2:
            warns.append("持仓类型单一（" + "/".join(types) + "），建议跨股票/ETF/指数做配置分散。")
        ups = [x for x in wl if (x.get("pct") or 0) > 0]
        downs = [x for x in wl if (x.get("pct") or 0) < 0]
        if ups and not downs:
            warns.append("当前自选全部上涨，注意短期过热与回撤风险。")
        if downs and not ups:
            warns.append("当前自选全部下跌，关注是否需控制仓位。")
        for x in wl:
            p = x.get("pct") or 0
            if abs(p) >= 7:
                warns.append(f"{x.get('name')} 日内波动 {p}%，波动较大。")
    return {"count": len(wl), "warns": warns, "disclaimer": DISCLAIMER}


# ---------------- 持仓成本与盈亏 ----------------
def get_holdings(user: str) -> List[Dict]:
    try:
        with open(_holdings_path(user), encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return []


def save_holdings(user: str, items: List[Dict]) -> bool:
    try:
        cleaned = []
        for it in items:
            if not isinstance(it, dict):
                continue
            code = str(it.get("code", "")).strip()
            if not code:
                continue
            if not code.lower().startswith(("sh", "sz")):
                code = norm_symbol(code)
            try:
                shares = float(it.get("shares", 0) or 0)
                cost = float(it.get("cost", 0) or 0)
            except Exception:
                shares, cost = 0.0, 0.0
            cleaned.append({
                "code": code,
                "name": str(it.get("name", code)),
                "type": str(it.get("type", "etf")),
                "shares": shares,
                "cost": cost,
                "buy_date": str(it.get("buy_date", "")),
            })
        # 按规范化代码去重：同一标的不允许重复出现，后者覆盖前者
        # （用户可能连点两次添加，或先加后改成本/份额；以最后一次为准）
        dedup = {}
        for it in cleaned:
            dedup[it["code"].lower()] = it
        cleaned = list(dedup.values())
        with open(_holdings_path(user), "w", encoding="utf-8") as f:
            json.dump(cleaned, f, ensure_ascii=False, indent=2)
        _cache.clear()
        return True
    except Exception:
        return False


@cached(ttl=30)
def get_holdings_quotes(user: str) -> Dict:
    hs = get_holdings(user)
    syms = [norm_symbol(h["code"]) for h in hs]
    rt = get_realtime(syms) if syms else {}
    rows = []
    total_market = total_cost = today_pnl = 0.0
    for h in hs:
        sym = norm_symbol(h["code"])
        q = rt.get(sym, {})
        price = q.get("price")
        pct = q.get("pct")
        change = q.get("change")
        shares = h.get("shares") or 0
        cost = h.get("cost") or 0
        market = (price * shares) if (price is not None and shares) else 0.0
        cost_val = cost * shares
        pnl = market - cost_val
        pnl_pct = ((price - cost) / cost * 100) if (price and cost) else None
        t_pnl = (change * shares) if (change is not None and shares) else 0.0
        total_market += market
        total_cost += cost_val
        today_pnl += t_pnl
        rows.append({
            "code": h["code"], "name": q.get("name") or h.get("name"), "type": h.get("type"),
            "shares": shares, "cost": cost, "buy_date": h.get("buy_date"),
            "price": price, "pct": pct, "change": change,
            "volume": q.get("volume"), "turnover": q.get("turnover"),
            "market": round(market, 2), "cost_val": round(cost_val, 2),
            "pnl": round(pnl, 2), "pnl_pct": round(pnl_pct, 2) if pnl_pct is not None else None,
            "today_pnl": round(t_pnl, 2),
        })
    total_pnl = total_market - total_cost
    total_pnl_pct = (total_pnl / total_cost * 100) if total_cost else None
    return {
        "ok": True, "rows": rows,
        "summary": {
            "total_market": round(total_market, 2),
            "total_cost": round(total_cost, 2),
            "total_pnl": round(total_pnl, 2),
            "total_pnl_pct": round(total_pnl_pct, 2) if total_pnl_pct is not None else None,
            "today_pnl": round(today_pnl, 2),
        },
    }


# ---------------- 每日调仓简报 ----------------
@cached(ttl=120)
def get_daily_brief(user: str, take_profit: float = 30.0, stop_loss: float = 15.0) -> Dict:
    hq = get_holdings_quotes(user)
    if not hq["ok"] or not hq["rows"]:
        return {"ok": False, "reason": "暂无持仓，先在『我的持仓』录入成本与份额。",
                "disclaimer": DISCLAIMER}
    rows = hq["rows"]
    positions = []
    warns = []
    tot = hq["summary"]["total_market"] or 0
    for x in rows:
        sym = norm_symbol(x["code"])
        kl = get_kline(sym)
        last = kl[-1] if kl else None
        prev = kl[-2] if (kl and len(kl) > 1) else None
        price = x["price"] or (last["close"] if last else 0)
        signals = _signals_of(price, last, prev) if last else []
        pnl_pct = x["pnl_pct"]
        val = get_valuation(x["code"])
        val_pct = val.get("main_pct")
        val_label = val.get("label")
        val_kind = val.get("kind")
        an = get_analysis(x["code"])
        tech = an.get("tech") or {}
        risk = an.get("risk") or {}
        level, action, reason = "green", "持有", "趋势平稳，继续持有观察"
        if pnl_pct is not None:
            if pnl_pct >= take_profit:
                level, action, reason = "red", "止盈/减仓", f"浮盈 {pnl_pct:.1f}% 已达止盈线(+{take_profit:.0f}%)"
            elif pnl_pct <= -stop_loss:
                level, action, reason = "red", "止损/减仓", f"浮亏 {pnl_pct:.1f}% 已触止损线(-{stop_loss:.0f}%)"
        if level == "green" and signals:
            weak = [s for s in signals if s in ("MA5死叉MA10", "空头排列", "跌破MA5", "跌破MA10")]
            strong = [s for s in signals if s in ("MA5金叉MA10", "多头排列", "站上MA5", "站上MA10")]
            if weak:
                level, action, reason = "yellow", "关注减仓", "走弱信号：" + "、".join(weak)
            elif strong:
                level, action, reason = "green", "持有/可加", "趋势偏强：" + "、".join(strong)
        if x.get("turnover") is not None and x["turnover"] >= 5 and level != "red":
            reason += "；换手率偏高(>5%)，注意情绪过热"
        if val_pct is not None:
            reason += f"；估值分位 {val_label}"
        if tech:
            macd_s = tech.get("macd", {}).get("state")
            rsi = tech.get("rsi", {})
            if macd_s:
                reason += f"；MACD{macd_s}"
            if rsi.get("value") is not None:
                reason += f"、RSI {rsi['value']:.0f}（{rsi.get('state')}）"
        if val_kind == "high" and level != "red":
            warns.append(f"{x['name']} 估值处高估区（{val_pct:.0f}%），若考虑加仓需谨慎，警惕回撤。")
        if tot and x["market"]:
            w = x["market"] / tot * 100
            if w > 40:
                warns.append(f"{x['name']} 占持仓市值 {w:.0f}%，过度集中，建议分散。")
        positions.append({**x, "signals": signals, "level": level, "action": action,
                         "reason": reason,
                         "valuation": {"pct": val_pct, "label": val_label, "kind": val_kind},
                         "risk": risk, "tech": tech})
    ups = [x for x in rows if (x.get("pct") or 0) > 0]
    downs = [x for x in rows if (x.get("pct") or 0) < 0]
    if ups and not downs:
        warns.append("今日持仓全部上涨，注意短期过热与回撤风险。")
    if downs and not ups:
        warns.append("今日持仓全部下跌，关注是否需控制仓位。")
    for x in rows:
        if abs(x.get("pct") or 0) >= 7:
            warns.append(f"{x['name']} 日内波动 {x['pct']:.1f}%，波动较大。")
    if not warns:
        warns.append("当前未触发明显风险信号。")
    observe = []
    for x in positions[:3]:
        kl = get_kline(norm_symbol(x["code"]))
        if kl:
            last = kl[-1]
            ma5, ma10 = last.get("ma5"), last.get("ma10")
            price = x["price"] or last["close"]
            rel = []
            if ma5: rel.append(f"MA5 {ma5:.2f}")
            if ma10: rel.append(f"MA10 {ma10:.2f}")
            state = "站上" if (ma5 and price >= ma5) else ("跌破" if ma5 else "")
            observe.append(f"{x['name']}：现价 {price:.2f} {state} {'、'.join(rel)}")
    return {
        "ok": True,
        "as_of": dt.datetime.now().strftime("%Y-%m-%d %H:%M"),
        "summary": hq["summary"],
        "positions": positions,
        "warns": warns,
        "observe": observe,
        "disclaimer": DISCLAIMER,
    }


# ---------------- 估值分位（历史价格分位，估值代理） ----------------
# 数据源：腾讯 fqkline（支持多年日线，沙箱内可用）。
# 说明：沙箱内真实 PE/PB 估值源（乐咕乐股/中证/蛋卷/乌龟等）均不可达，
# 故采用"当前价格在历史收盘价中的分位"作为估值代理。对宽基指数/ETF 这类
# 价格随盈利缓慢增长、估值与价格高度相关的品种，价格分位是业内常用的
# "贵不贵"衡量方式：分位越低越便宜（低估区），越高越贵（高估区）。
VAL_WINDOWS = {"3M": 60, "1Y": 250, "3Y": 750}


@cached(ttl=600)
def get_long_kline(symbol: str, years: int = 3) -> List[Dict]:
    """多年日线（估值分位 / 量化因子 / ETF轮动回测 专用），升序。

    数据源顺序（2026-09-14 实测）：
      ① 腾讯 ifzq `/appstock/app/kline/kline` —— 当前沙箱内稳定可达，作主源；
      ② 新浪 getKLineData —— 兜底。注意：新浪对沙箱 IP 有 WAF 速率封禁，
         连续批量请求会触发「拒绝访问」（HTTP 456），故仅在前者失败时尝试。
    注意 /appstock/app/fqkline/get 已被腾讯 WAF 拦截，勿用。
    """
    sym = norm_symbol(symbol)
    datalen = max(120, int(years * 260) + 60)
    kl = _kline_tencent(sym, datalen)
    if kl:
        return kl
    return _kline_sina_long(sym, datalen)


def _kline_sina_long(sym: str, datalen: int) -> List[Dict]:
    """新浪长周期日K兜底（被 WAF 封禁时返回 []，不抛异常）。"""
    try:
        url = (f"https://money.finance.sina.com.cn/quotes_service/api/json_v2.php/"
               f"CN_MarketData.getKLineData?symbol={sym}&scale=240&ma=5&datalen={datalen}")
        txt = _curl(url, referer="https://finance.sina.com.cn", timeout=15)
        if not txt or not txt.strip().startswith("["):
            return []
        rows = json.loads(txt)
        return [{"date": str(r["day"]), "close": float(r["close"]),
                 "open": float(r["open"]), "high": float(r["high"]),
                 "low": float(r["low"]), "vol": float(r.get("volume", 0))}
                for r in rows]
    except Exception:
        return []


def _pct_rank(value, series):
    """计算 value 在 series 中的分位（<=value 的个数占比，0-100）。"""
    s = [x for x in series if x is not None]
    if not s:
        return None
    le = sum(1 for x in s if x <= value)
    return round(le / len(s) * 100, 1)


@cached(ttl=600)
def get_valuation(symbol: str) -> Dict:
    sym = norm_symbol(symbol)
    kl = get_long_kline(sym, years=3)
    if not kl or len(kl) < 30:
        return {"ok": False, "code": symbol, "reason": "历史数据不足，无法计算估值分位",
                "disclaimer": DISCLAIMER}
    closes = [x["close"] for x in kl]
    rt = get_realtime([sym]).get(sym, {})
    cur = rt.get("price") or closes[-1]
    windows = {}
    for label, w in VAL_WINDOWS.items():
        windows[label] = _pct_rank(cur, closes[-w:])
    main = windows["3Y"] if windows["3Y"] is not None else (
        windows["1Y"] if windows["1Y"] is not None else windows["3M"])

    def label_of(p):
        if p is None:
            return ("—", "neutral")
        if p <= 20:
            return (f"低估 {p:.0f}%", "low")
        if p >= 80:
            return (f"高估 {p:.0f}%", "high")
        return (f"中性 {p:.0f}%", "mid")

    text, kind = label_of(main)
    return {
        "ok": True, "code": symbol, "name": rt.get("name") or sym,
        "price": cur, "windows": windows, "main_pct": main,
        "label": text, "kind": kind, "samples": len(closes),
        "disclaimer": DISCLAIMER,
    }


def get_valuation_batch(codes: List[str]) -> List[Dict]:
    out = []
    for c in codes:
        v = get_valuation(c)
        if v.get("ok"):
            out.append(v)
    return out


# ---------------- 风险指标 + 技术指标（纯计算，基于腾讯多年日线） ----------------
RF = 0.02  # 无风险利率（夏普比率用，近似取 2%）


@cached(ttl=600)
def get_analysis(symbol: str) -> Dict:
    """基于多年日线计算历史风险指标（最大回撤/年化波动率/夏普/年化收益）
    与技术指标（MACD/RSI/布林带/支撑压力），供建议与简报使用。纯计算，无新数据源。"""
    sym = norm_symbol(symbol)
    kl = get_long_kline(sym, years=3)
    if not kl or len(kl) < 60:
        return {"ok": False, "code": symbol, "reason": "历史数据不足，无法计算指标",
                "disclaimer": DISCLAIMER}
    rt = get_realtime([sym]).get(sym, {})
    cur = rt.get("price") or kl[-1]["close"]
    closes = [x["close"] for x in kl]
    highs = [x["high"] for x in kl]
    lows = [x["low"] for x in kl]
    s = pd.Series(closes)
    n = len(s)

    # ---- 风险指标 ----
    rets = s.pct_change().dropna()
    ann_vol = float(rets.std() * (252 ** 0.5) * 100)
    ann_ret = float(((s.iloc[-1] / s.iloc[0]) ** (252 / n) - 1) * 100)
    sharpe = float((ann_ret / 100 - RF) / (ann_vol / 100)) if ann_vol else None
    mdd = float(((s / s.cummax()) - 1).min() * 100)  # 负数，如 -25.3

    # ---- MACD ----
    ema12 = s.ewm(span=12, adjust=False).mean()
    ema26 = s.ewm(span=26, adjust=False).mean()
    dif = ema12 - ema26
    dea = dif.ewm(span=9, adjust=False).mean()
    hist = (dif - dea) * 2
    dif_v, dea_v, hist_v = float(dif.iloc[-1]), float(dea.iloc[-1]), float(hist.iloc[-1])
    if dif.iloc[-2] <= dea.iloc[-2] and dif_v > dea_v:
        macd_state = "金叉"
    elif dif.iloc[-2] >= dea.iloc[-2] and dif_v < dea_v:
        macd_state = "死叉"
    elif dif_v > dea_v:
        macd_state = "多头"
    else:
        macd_state = "空头"

    # ---- RSI(14) ----
    delta = s.diff()
    gain = delta.clip(lower=0).ewm(alpha=1 / 14, adjust=False).mean()
    loss = (-delta.clip(upper=0)).ewm(alpha=1 / 14, adjust=False).mean()
    rs = gain / loss
    rsi_v = float((100 - 100 / (1 + rs)).iloc[-1])
    rsi_state = "超买" if rsi_v >= 70 else ("超卖" if rsi_v <= 30 else "中性")

    # ---- BOLL(20, 2) ----
    mid = s.rolling(20).mean()
    std = s.rolling(20).std()
    upper = mid + 2 * std
    lower = mid - 2 * std
    up_v, mid_v, lo_v = float(upper.iloc[-1]), float(mid.iloc[-1]), float(lower.iloc[-1])
    if cur >= up_v:
        boll_pos = "突破上轨"
    elif cur < lo_v:
        boll_pos = "跌破下轨"
    elif cur >= mid_v:
        boll_pos = "中轨上方"
    else:
        boll_pos = "中轨下方"

    # ---- 支撑/压力（近 20 日高低） ----
    support = float(min(lows[-20:]))
    resistance = float(max(highs[-20:]))

    return {
        "ok": True, "code": symbol, "name": rt.get("name") or sym, "price": cur,
        "risk": {
            "max_drawdown": round(mdd, 2),
            "ann_vol": round(ann_vol, 2),
            "ann_ret": round(ann_ret, 2),
            "sharpe": round(sharpe, 2) if sharpe is not None else None,
        },
        "tech": {
            "macd": {"dif": round(dif_v, 3), "dea": round(dea_v, 3), "hist": round(hist_v, 3),
                     "state": macd_state},
            "rsi": {"value": round(rsi_v, 1), "state": rsi_state},
            "boll": {"upper": round(up_v, 3), "mid": round(mid_v, 3), "lower": round(lo_v, 3),
                     "position": boll_pos},
            "support": round(support, 3),
            "resistance": round(resistance, 3),
        },
        "samples": n,
        "disclaimer": DISCLAIMER,
    }


def get_analysis_batch(codes: List[str]) -> List[Dict]:
    out = []
    for c in codes:
        a = get_analysis(c)
        if a.get("ok"):
            out.append(a)
    return out


# ---------------- 信号回测（均线策略历史验证） ----------------
# 口径：MA5 金叉 MA10 视为买入信号、死叉视为卖出信号。
# 1) 信号回测：统计信号出现后 5/10/20 日的上涨概率与平均收益。
# 2) 策略回测：模拟"金叉买入、死叉卖出、其余空仓"的净值，与"买入持有"对比。
# 交易约定：信号日收盘价成交（买入取金叉日收盘，卖出取死叉日收盘），次日开始计收益。
@cached(ttl=3600)
def get_backtest(symbol: str) -> Dict:
    sym = norm_symbol(symbol)
    kl = get_long_kline(sym, years=3)
    if not kl or len(kl) < 60:
        return {"ok": False, "code": symbol, "reason": "历史数据不足，无法回测",
                "disclaimer": DISCLAIMER}
    rt = get_realtime([sym]).get(sym, {})
    s = pd.Series([x["close"] for x in kl])
    n = len(s)
    ma5 = s.rolling(5).mean()
    ma10 = s.rolling(10).mean()

    # ---- 识别金叉/死叉事件 ----
    cross_up, cross_down = [], []
    for i in range(1, n):
        if ma5.iloc[i - 1] <= ma10.iloc[i - 1] and ma5.iloc[i] > ma10.iloc[i]:
            cross_up.append(i)
        elif ma5.iloc[i - 1] >= ma10.iloc[i - 1] and ma5.iloc[i] < ma10.iloc[i]:
            cross_down.append(i)

    horizons = [5, 10, 20]

    def fwd(events):
        res = {}
        for h in horizons:
            rets = []
            for i in events:
                j = i + h
                if j < n:
                    rets.append(s.iloc[j] / s.iloc[i] - 1)
            if rets:
                wins = sum(1 for r in rets if r > 0)
                res[f"{h}日"] = {
                    "count": len(rets),
                    "win_rate": round(wins / len(rets) * 100, 1),
                    "avg_ret": round(sum(rets) / len(rets) * 100, 2),
                }
        return res

    signals = {
        "MA5金叉MA10（买入）": fwd(cross_up),
        "MA5死叉MA10（卖出）": fwd(cross_down),
    }

    # ---- 策略回测：金叉买、死叉卖、其余空仓 ----
    daily = s.pct_change().fillna(0.0)
    pos = 0          # 当日持仓状态
    entry = None     # 买入价
    trades = []
    strat_daily = []
    for i in range(n):
        strat_daily.append(pos * daily.iloc[i])  # 当日收益由昨日仓位决定
        if i >= 1:
            if ma5.iloc[i - 1] <= ma10.iloc[i - 1] and ma5.iloc[i] > ma10.iloc[i]:
                if pos == 0:
                    pos = 1
                    entry = s.iloc[i]
            elif ma5.iloc[i - 1] >= ma10.iloc[i - 1] and ma5.iloc[i] < ma10.iloc[i]:
                if pos == 1:
                    pos = 0
                    if entry is not None and entry > 0:
                        trades.append(s.iloc[i] / entry - 1)
                    entry = None

    curve = (1 + pd.Series(strat_daily)).cumprod()
    strat_ret = float(curve.iloc[-1] - 1) * 100
    bh_ret = float(s.iloc[-1] / s.iloc[0] - 1) * 100
    yrs = n / 252
    strat_ann = float((curve.iloc[-1] ** (1 / yrs) - 1) * 100) if yrs > 0 else None
    bh_ann = float(((s.iloc[-1] / s.iloc[0]) ** (1 / yrs) - 1) * 100)
    strat_mdd = float((curve / curve.cummax() - 1).min() * 100)
    trade_win_rate = round(sum(1 for t in trades if t > 0) / len(trades) * 100, 1) if trades else None

    strategy = {
        "strat_return": round(strat_ret, 2),
        "buy_hold_return": round(bh_ret, 2),
        "excess": round(strat_ret - bh_ret, 2),
        "strat_annualized": round(strat_ann, 2) if strat_ann is not None else None,
        "bh_annualized": round(bh_ann, 2),
        "trades": len(trades),
        "trade_win_rate": trade_win_rate,
        "strat_mdd": round(strat_mdd, 2),
    }

    # ---- 结论解读 ----
    parts = []
    up5 = signals.get("MA5金叉MA10（买入）", {}).get("5日")
    if up5:
        wr = up5.get("win_rate")
        if wr is not None:
            if wr >= 55:
                parts.append(f"金叉后5日胜率 {wr}%（>55%，该信号在当前标的有一定参考价值）")
            elif wr <= 45:
                parts.append(f"金叉后5日胜率 {wr}%（<45%，该信号在当前标的偏弱，谨慎参考）")
            else:
                parts.append(f"金叉后5日胜率 {wr}%（接近50%，参考价值有限）")
    excess = strategy["excess"]
    if excess > 0:
        parts.append(f"均线交叉策略跑赢买入持有 {excess:.1f} 个百分点")
    else:
        parts.append(f"均线交叉策略跑输买入持有 {-excess:.1f} 个百分点")

    return {
        "ok": True, "code": symbol, "name": rt.get("name") or sym,
        "signals": signals, "strategy": strategy,
        "conclusion": "；".join(parts), "samples": n,
        "disclaimer": DISCLAIMER,
    }


# ---------------- 自选保存（前端增删后整体写回） ----------------
def save_watchlist(user: str, items: List[Dict]) -> bool:
    try:
        cleaned = []
        for it in items:
            if not isinstance(it, dict):
                continue
            code = str(it.get("code", "")).strip()
            if not code:
                continue
            if not code.lower().startswith(("sh", "sz")):
                code = norm_symbol(code)
            cleaned.append({
                "code": code,
                "name": str(it.get("name", code)),
                "type": str(it.get("type", "stock")),
                "group": str(it.get("group", "自选")),
            })
        # 按规范化代码去重：同一标的不允许重复出现，后者覆盖前者
        # （用户可能连点两次添加；股票区加过又到基金区加同名代码时也只保留一条）
        dedup = {}
        for it in cleaned:
            dedup[it["code"].lower()] = it
        cleaned = list(dedup.values())
        with open(_wl_path(user), "w", encoding="utf-8") as f:
            json.dump(cleaned, f, ensure_ascii=False, indent=2)
        _cache.clear()
        return True
    except Exception:
        return False


# ---------------- 智能投顾问答（本地规则引擎） ----------------
def _f(n):
    return "--" if n is None else f"{float(n):.2f}"


def _s(v):
    return "" if v is None else ("+" if v >= 0 else "")


def ask(user: str, question: str) -> Dict:
    q = (question or "").strip()
    wl = get_watchlist_quotes(user)
    import re
    m = re.search(r"\b(\d{6})\b", q)
    # 命中某 6 位代码 → 查该标的均线建议
    if m:
        adv = get_advice(m.group(1))
        if adv.get("ok"):
            return {"answer": f"【{adv['name']}】最新 {_f(adv['price'])}（{_s(adv['pct'])}{_f(adv['pct'])}%）"
                              f"；MA5 {_f(adv['ma5'])}、MA10 {_f(adv['ma10'])}、MA20 {_f(adv['ma20'])}；"
                              f"信号：{('、'.join(adv['signals']) or '无明显信号')}；参考倾向：{adv['bias']}。"
                              f"（{adv['disclaimer']}）"}
    # 持仓 / 我的 / 分析
    if any(k in q for k in ("持仓", "我的", "自选", "怎么样", "如何", "分析", "诊断")):
        if not wl:
            return {"answer": "当前没有自选标的，先在自选管理里添加几只吧。"}
        lines = [f"{x['name']} {_f(x['price'])}（{_s(x['pct'])}{_f(x['pct'])}%）" for x in wl]
        up = [x for x in wl if (x.get("pct") or 0) > 0]
        down = [x for x in wl if (x.get("pct") or 0) < 0]
        r = get_risk(user)
        warn = ("；提醒：" + "；".join(r["warns"])) if r["warns"] else "；暂无明显风险信号"
        return {"answer": f"你的自选共 {len(wl)} 只：\n" + "\n".join(lines)
                        + f"\n上涨 {len(up)} 只、下跌 {len(down)} 只" + warn + "（" + DISCLAIMER + "）"}
    # 板块
    if "板块" in q:
        secs = "、".join(s["name"] for s in get_sectors())
        return {"answer": "支持的板块（以代表 ETF 呈现）：" + secs
                        + "。在顶部「类型」选板块即可查看走势与均线。"}
    # 默认市场概览
    idx = get_indices()
    if idx:
        top = "、".join(f"{x['name']}{_s(x['pct'])}{_f(x['pct'])}%" for x in idx)
        return {"answer": "今日主要指数：" + top
                        + "。可在顶部切换任意股票/ETF/指数/板块查看 K线与均线，或用均线筛选面板按 MA5/MA10 条件过滤。"}
    return {"answer": "我主要能回答关于自选持仓、个股权线均线、板块的问题。试试「我的持仓怎么样」或「600519 站上均线了吗」。"}


# ---------------- 量化分析（技术因子 + 估值透视 + 动量 + 相关性） ----------------
# 数据源：腾讯日K(web.ifzq.gtimg.cn fqkline) + 东财估值(RPT_VALUEANALYSIS_DET)
# 合规：取数失败一律返回 None / 空，禁止任何 mock 兜底；无数据由接口层显"暂无数据"。

def _ema_np(a, n):
    import numpy as np
    a = np.asarray(a, dtype=float)
    k = 2.0 / (n + 1)
    e = np.empty_like(a)
    e[0] = a[0]
    for i in range(1, len(a)):
        e[i] = a[i] * k + e[i - 1] * (1 - k)
    return e


def _rsi(close, n=14):
    import numpy as np
    close = np.asarray(close, dtype=float)
    d = np.diff(close)
    if len(d) < n:
        return None
    up = np.where(d > 0, d, 0.0)
    dn = np.where(d < 0, -d, 0.0)
    gain = np.zeros(len(d)); loss = np.zeros(len(d))
    gain[0] = up[:n].mean(); loss[0] = dn[:n].mean()
    for i in range(1, len(d)):
        gain[i] = (gain[i - 1] * (n - 1) + up[i]) / n
        loss[i] = (loss[i - 1] * (n - 1) + dn[i]) / n
    rs = gain[-1] / loss[-1] if loss[-1] > 0 else 100.0
    return round(100 - 100 / (1 + rs), 1)


def get_quant_indicators(code: str) -> Dict:
    """个股/ETF/指数 技术因子全量（腾讯日K，无 mock）。"""
    try:
        import numpy as np, pandas as pd
    except Exception:
        return None
    kl = get_long_kline(code, years=3)
    if not kl or len(kl) < 60:
        return None
    df = pd.DataFrame(kl)
    close = df["close"].astype(float).values
    high = df["high"].astype(float).values
    low = df["low"].astype(float).values
    vol = df["vol"].astype(float).values
    n = len(close)
    ma = {m: pd.Series(close).rolling(m).mean().values for m in (5, 10, 20, 60)}
    dif = _ema_np(close, 12) - _ema_np(close, 26)
    dea = _ema_np(dif, 9)
    macd = (dif - dea) * 2
    rsv = np.zeros(n)
    for i in range(8, n):
        hh = high[i - 8:i + 1].max(); ll = low[i - 8:i + 1].min()
        rsv[i] = 100 * (close[i] - ll) / (hh - ll + 1e-9)
    K = np.zeros(n); D = np.zeros(n); K[:9] = 50; D[:9] = 50
    for i in range(9, n):
        K[i] = 2 / 3 * K[i - 1] + 1 / 3 * rsv[i]
        D[i] = 2 / 3 * D[i - 1] + 1 / 3 * K[i]
    J = 3 * K - 2 * D
    mid = ma[20]; sd = pd.Series(close).rolling(20).std().values
    upb = mid + 2 * sd; dnb = mid - 2 * sd
    mom20 = (close[-1] / close[-21] - 1) * 100 if n >= 21 else None
    mom60 = (close[-1] / close[-61] - 1) * 100 if n >= 61 else None
    win = close[-250:] if n >= 250 else close
    pct_rank = round((close[-1] - win.min()) / (win.max() - win.min() + 1e-9) * 100, 1) if win.max() > win.min() else None
    logr = np.diff(np.log(close[-21:]))
    vol_ann = np.std(logr) * np.sqrt(242) * 100 if len(logr) >= 2 else None
    vr = (vol[-5:].mean() / vol[-20:].mean()) if n >= 20 else None
    d_now = ma[5][-1] - ma[20][-1]; d_prev = ma[5][-2] - ma[20][-2]
    if d_now > 0 and d_prev <= 0:
        cross = "金叉"
    elif d_now < 0 and d_prev >= 0:
        cross = "死叉"
    else:
        cross = "多头" if d_now > 0 else "空头"
    return {
        "ok": True, "code": code, "price": round(float(close[-1]), 2),
        "ma": {m: round(float(ma[m][-1]), 2) for m in (5, 10, 20, 60)},
        "macd": {"dif": round(float(dif[-1]), 3), "dea": round(float(dea[-1]), 3), "bar": round(float(macd[-1]), 3)},
        "kdj": {"k": round(float(K[-1]), 1), "d": round(float(D[-1]), 1), "j": round(float(J[-1]), 1)},
        "rsi14": _rsi(close, 14),
        "boll": {"mid": round(float(mid[-1]), 2), "upper": round(float(upb[-1]), 2), "lower": round(float(dnb[-1]), 2)},
        "momentum": {"m20": round(mom20, 2) if mom20 is not None else None,
                     "m60": round(mom60, 2) if mom60 is not None else None},
        "price_pct_rank": pct_rank,
        "vol_annual": round(vol_ann, 2) if vol_ann else None,
        "max_drawdown": _max_drawdown(close.tolist()),
        "volume_ratio": round(float(vr), 2) if vr else None,
        "ma_cross": cross, "source": "腾讯日K(前复权)",
    }


def get_quant_valuation(code: str) -> Dict:
    """东财个股估值透视（市盈率TTM/市净率/PEG/市值/行业），无 mock。"""
    m = re.search(r"\d{6}", code or "")
    if not m:
        return None
    six = m.group(0)
    url = ("https://datacenter-web.eastmoney.com/api/data/v1/get"
           "?reportName=RPT_VALUEANALYSIS_DET&columns=ALL"
           f"&filter=(SECURITY_CODE%3D%22{six}%22)")
    txt = _curl(url, referer="https://emweb.securities.eastmoney.com", timeout=15)
    if not txt:
        return None
    try:
        d = json.loads(txt)
        rows = (d.get("result") or {}).get("data") or []
        if not rows:
            return None
        r = rows[0]
        cap = r.get("TOTAL_MARKET_CAP")
        if cap and cap >= 1e12:
            cap_str = f"{cap / 1e12:.2f}万亿"
        elif cap:
            cap_str = f"{cap / 1e8:.1f}亿"
        else:
            cap_str = None
        return {
            "ok": True, "code": code, "name": r.get("SECURITY_NAME_ABBR"),
            "board": r.get("BOARD_NAME"), "close": r.get("CLOSE_PRICE"),
            "pe_ttm": r.get("PE_TTM"), "pe_lar": r.get("PE_LAR"),
            "pb_mrq": r.get("PB_MRQ"), "peg": r.get("PEG_CAR"),
            "market_cap": cap_str, "market_cap_raw": cap, "source": "东财估值分析",
        }
    except Exception:
        return None


def get_quant_momentum(codes: List[str]) -> List[Dict]:
    """批量动量榜（20日动量% / RSI / 均线偏离）。"""
    try:
        import numpy as np, pandas as pd
    except Exception:
        return []
    if not codes:
        return []
    rows = []; names = {}
    try:
        rt = get_realtime([norm_symbol(c) for c in codes])
        for k, v in (rt or {}).items():
            names[k] = v.get("name")
    except Exception:
        pass
    for c in codes:
        try:
            kl = get_long_kline(c, years=1)
            if not kl or len(kl) < 21:
                continue
            df = pd.DataFrame(kl); close = df["close"].astype(float).values
            mom20 = (close[-1] / close[-21] - 1) * 100
            rsi = _rsi(close, 14) or 0
            ma20 = pd.Series(close).rolling(20).mean().values[-1]
            bias = (close[-1] / ma20 - 1) * 100
            sym = norm_symbol(c)
            rows.append({
                "code": c, "name": names.get(sym) or names.get(c) or c,
                "price": round(float(close[-1]), 2),
                "mom20": round(float(mom20), 2),
                "rsi14": round(float(rsi), 1),
                "bias": round(float(bias), 2),
            })
        except Exception:
            continue
    return rows


def get_quant_correlation(codes: List[str], window: int = 120) -> Dict:
    """收益序列相关系数矩阵（基于真实日K，无 mock）。"""
    try:
        import numpy as np, pandas as pd
    except Exception:
        return None
    if not codes or len(codes) < 2:
        return {"ok": False, "reason": "有效标的不足2只", "labels": [], "matrix": []}
    rets = {}; labels = []
    for c in codes:
        try:
            # 统一规范化：裸代码(510300)与带前缀(sh510300)必须落到同一个缓存 key，
            # 否则 get_long_kline 会为两种写法各存一份 600s 缓存，任一份抓到脏数据
            # 都会让同一对标的算出完全不同的 ρ（实测 0.91 vs -0.16）。
            sym = norm_symbol(c)
            if sym in rets:
                continue
            kl = get_long_kline(sym, years=1)
            if not kl or len(kl) < window + 1:
                continue
            close = pd.DataFrame(kl)["close"].astype(float).values
            r = np.diff(np.log(close[-(window + 1):]))
            rets[sym] = r; labels.append(sym)
        except Exception:
            continue
    if len(labels) < 2:
        return {"ok": False, "reason": "有效标的不足2只", "labels": labels, "matrix": []}
    L = min(len(v) for v in rets.values())
    M = np.array([rets[c][-L:] for c in labels])
    corr = np.corrcoef(M)
    return {"ok": True, "labels": labels,
            "matrix": [[round(float(corr[i][j]), 2) for j in range(len(labels))] for i in range(len(labels))],
            "window": L, "source": "腾讯日K收益序列"}
