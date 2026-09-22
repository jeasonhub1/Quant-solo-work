"""
龙虎榜模块（模块 A）：A股龙虎榜（上榜个股 / 营业部榜 / 个股上榜明细）。
数据来源：akshare。
  - 上榜个股明细：主用 东财 stock_lhb_detail_em（列最全：净买额/买入额/卖出额/涨跌幅/上榜原因/上榜后N日），
    降级用 新浪 stock_lhb_detail_daily_sina（仅代码/名称/收盘价/偏离值/成交额/指标）。
  - 营业部榜：stock_lhb_yybph_em(symbol='近一月')。
  - 个股明细：stock_lhb_stock_detail_em(symbol=裸码, date, flag)。
列名随 akshare 版本变化，统一做关键字归一化，缺失字段置 None。
所有对外函数回带 disclaimer；取数失败/无数据优雅降级，绝不编造。
"""
from __future__ import annotations
from datetime import datetime, timedelta

try:
    import collector
    DISCLAIMER = getattr(collector, "DISCLAIMER", "数据仅供参考，不构成投资建议。")
    _cached = getattr(collector, "cached", lambda ttl: (lambda f: f))
except Exception:
    DISCLAIMER = "数据仅供参考，不构成投资建议。"
    def _cached(ttl):
        def deco(f): return f
        return deco

_LHB_TTL = 3600


def _recent_trade_dates(n=7):
    out = []
    d = datetime.now()
    while len(out) < n:
        d = d - timedelta(days=1)
        out.append(d.strftime("%Y%m%d"))
    return out


def _norm_df(df):
    """把 akshare 龙虎榜 DataFrame 归一化为统一结构（兼容东财/新浪两种列名）。"""
    if df is None or len(df) == 0:
        return []
    cols = list(df.columns)
    def pick(*keys):
        for c in cols:
            for k in keys:
                if k in str(c):
                    return c
        return None
    c_code = pick("代码")
    c_name = pick("名称")
    c_close = pick("收盘价")
    c_pct = pick("涨跌幅", "对应值")          # 东财:涨跌幅 / 新浪:对应值(偏离%)
    c_net = pick("净买额")
    c_buy = pick("买入额")
    c_sell = pick("卖出额")
    c_reason = pick("上榜原因", "原因", "解读", "指标")
    out = []
    for _, row in df.iterrows():
        def g(c):
            return row[c] if c else None
        out.append({
            "code": str(g(c_code) or "").strip(),
            "name": str(g(c_name) or "").strip(),
            "close": _num(g(c_close)),
            "pct": _num(g(c_pct)),
            "net": _num(g(c_net)),
            "buy": _num(g(c_buy)),
            "sell": _num(g(c_sell)),
            "reason": str(g(c_reason) or "").strip() or None,
        })
    return out


def _num(v):
    try:
        if v is None or v == "" or (isinstance(v, float) and v != v):  # NaN
            return None
        return float(str(v).replace(",", "").replace("%", ""))
    except Exception:
        return None


def _try_akshare(fn_name, *args, **kwargs):
    try:
        import akshare as ak
        fn = getattr(ak, fn_name, None)
        if fn is None:
            return None
        return fn(*args, **kwargs)
    except Exception:
        return None


@_cached(_LHB_TTL)
def get_lhb_daily(date: str = None) -> dict:
    """上榜个股明细（按日）。date=YYYYMMDD，缺省向前试最近交易日。"""
    dates = [date] if date else _recent_trade_dates(7)
    df = None
    used = None
    for d in dates:
        # 主：东财（列最全）
        df = _try_akshare("stock_lhb_detail_em", start_date=d, end_date=d)
        if df is not None and len(df) > 0:
            used = d; break
    if df is None or len(df) == 0:
        # 降级：新浪
        for d in dates:
            df = _try_akshare("stock_lhb_detail_daily_sina", date=d)
            if df is not None and len(df) > 0:
                used = d; break
    if df is None:
        return {"ok": False, "date": date or dates[0], "reason": "龙虎榜数据源（东财/新浪）当前不可达，联网环境将自动出数",
                "rows": [], "disclaimer": DISCLAIMER}
    rows = _norm_df(df)
    if not rows:
        return {"ok": False, "date": used or date, "reason": "当日无龙虎榜数据（可能为非交易日）",
                "rows": [], "disclaimer": DISCLAIMER}
    tot_buy = sum((r["buy"] or 0) for r in rows)
    tot_sell = sum((r["sell"] or 0) for r in rows)
    return {"ok": True, "date": used, "rows": rows,
            "summary": {"count": len(rows), "total_buy": round(tot_buy, 2), "total_sell": round(tot_sell, 2),
                        "net": round(tot_buy - tot_sell, 2)},
            "disclaimer": DISCLAIMER}


@_cached(_LHB_TTL)
def get_lhb_yyb(date: str = None) -> dict:
    """营业部买卖排行（近一月）。"""
    # yybph_em 的入参是时间窗口标签，不是日期
    df = _try_akshare("stock_lhb_yybph_em", symbol="近一月")
    if df is None:
        return {"ok": False, "reason": "营业部榜数据源（东财）当前不可达",
                "rows": [], "disclaimer": DISCLAIMER}
    cols = list(df.columns)
    def pick(*keys):
        for c in cols:
            for k in keys:
                if k in str(c): return c
        return None
    c_name = pick("营业部", "名称", "单位")
    c_buy = pick("买入", "买额")
    c_sell = pick("卖出", "卖额")
    c_net = pick("净额", "净买")
    out = []
    for _, row in df.iterrows():
        out.append({"name": str(row[c_name] if c_name else "").strip(),
                    "buy": _num(row[c_buy] if c_buy else None),
                    "sell": _num(row[c_sell] if c_sell else None),
                    "net": _num(row[c_net] if c_net else None)})
    return {"ok": True, "rows": out[:30], "disclaimer": DISCLAIMER}


@_cached(_LHB_TTL)
def get_lhb_stock(code: str, date: str = None) -> dict:
    """个股上榜明细。"""
    if date is None:
        date = _recent_trade_dates(7)[0]
    sym = code[2:] if code.startswith(("sh", "sz")) else code
    df = _try_akshare("stock_lhb_stock_detail_em", symbol=sym, date=date, flag="买入")
    if df is None or len(df) == 0:
        return {"ok": False, "code": code, "reason": "个股未上榜或数据源（东财）不可达",
                "rows": [], "disclaimer": DISCLAIMER}
    rows = _norm_df(df)
    return {"ok": True, "code": code, "date": date, "rows": rows, "disclaimer": DISCLAIMER}
