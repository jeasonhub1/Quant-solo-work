"""
美港股深度（模块 B）：财报三表/指标、期权链、SEC 文件。
数据来源：
  - 财报指标：akshare 东财接口（美股 stock_financial_us_analysis_indicator_em / 港股 stock_financial_hk_analysis_indicator_em），
    沙箱实测可用，返回营收/净利润/ROE/毛利率/资产负债率/币种等年报序列。
  - 期权链 / SEC 文件：yfinance（美股专属）。yfinance 在沙箱因 OpenSSL 问题不可达 → 优雅降级，
    联网环境（公网部署）将自动出数。
所有对外函数回带 disclaimer；取数失败优雅降级，绝不编造。货币标注 US$/HK$（与海外行情一致，禁用 ¥）。
"""
from __future__ import annotations

try:
    import collector
    DISCLAIMER = getattr(collector, "DISCLAIMER", "数据仅供参考，不构成投资建议。")
except Exception:
    DISCLAIMER = "数据仅供参考，不构成投资建议。"


def collector_cached():
    """复用 collector.cached 做 TTL 缓存；缺失则无缓存直接返回原函数。"""
    try:
        return collector.cached(3600)
    except Exception:
        def deco(f): return f
        return deco


def _is_hk(symbol: str) -> bool:
    s = symbol.strip().upper()
    if s.endswith(".HK"):
        return True
    if s.isdigit() and len(s) >= 5:   # 港股代码 5 位
        return True
    return False


def _norm_financials(df, market):
    """把 akshare 财报 DataFrame 归一化为按年的指标字典列表。"""
    if df is None or len(df) == 0:
        return []
    cols = list(df.columns)
    def col(*keys):
        for c in cols:
            for k in keys:
                if k in str(c).upper():
                    return c
        return None
    c_year = col("REPORT_DATE", "FISCAL_YEAR")
    c_rev = col("OPERATE_INCOME", "PER_OI")
    c_np = col("PARENT_HOLDER_NETPROFIT", "HOLDER_PROFIT")
    c_roe = col("ROE_AVG", "ROE_YEARLY")
    c_gpr = col("GROSS_PROFIT_RATIO")
    c_da = col("DEBT_ASSET_RATIO")
    c_cur = col("CURRENCY", "CURRENCY_ABBR")
    out = []
    for _, row in df.iterrows():
        def g(c):
            return row[c] if c else None
        yr = str(g(c_year) or "")[:10]
        cur = str(g(c_cur) or "")
        cur_norm = "US$" if ("USD" in cur or "美元" in cur) else ("HK$" if ("HKD" in cur or "港币" in cur or "港元" in cur) else (cur or ""))
        out.append({
            "year": yr,
            "revenue": _num(g(c_rev)),
            "net_profit": _num(g(c_np)),
            "roe": _num(g(c_roe)),
            "gross_margin": _num(g(c_gpr)),
            "debt_ratio": _num(g(c_da)),
            "currency": cur_norm,
        })
    # 按年份倒序（最新在前）
    out.sort(key=lambda x: x["year"], reverse=True)
    return out


def _num(v):
    try:
        if v is None or v == "" or (isinstance(v, float) and v != v):
            return None
        return float(v)
    except Exception:
        return None


@collector_cached()
def get_financials(symbol: str) -> dict:
    """年报财务指标（营收/净利润/ROE/毛利率/资产负债率）。美股/港股均支持。"""
    s = symbol.strip().upper().rstrip(".HK") if symbol.upper().endswith(".HK") else symbol.strip().upper()
    hk = _is_hk(symbol)
    df = None
    try:
        import akshare as ak
        if hk:
            df = ak.stock_financial_hk_analysis_indicator_em(symbol=s[-5:] if len(s) > 5 else s, indicator="年度")
        else:
            df = ak.stock_financial_us_analysis_indicator_em(symbol=s, indicator="年报")
    except Exception:
        df = None
    if df is None or len(df) == 0:
        return {"ok": False, "symbol": symbol, "market": "港股" if hk else "美股",
                "reason": "财报数据源（东财）当前不可达，联网环境将自动出数", "rows": [], "disclaimer": DISCLAIMER}
    rows = _norm_financials(df, "港股" if hk else "美股")
    if not rows:
        return {"ok": False, "symbol": symbol, "reason": "财报数据为空", "rows": [], "disclaimer": DISCLAIMER}
    cur = rows[0].get("currency", "")
    return {"ok": True, "symbol": symbol, "market": "港股" if hk else "美股", "currency": cur,
            "rows": rows, "disclaimer": DISCLAIMER}


@collector_cached()
def get_options_chain(symbol: str) -> dict:
    """期权链（yfinance，美股专属）。沙箱 yfinance 不可达 → 降级。"""
    try:
        import yfinance as yf
        t = yf.Ticker(symbol.strip().upper())
        exps = list(t.options)[:8]
        chains = []
        for e in exps[:4]:
            try:
                oc = t.option_chain(e)
                calls = oc.calls.head(5)[["strike", "lastPrice", "impliedVolatility", "openInterest"]].to_dict("records") if hasattr(oc, "calls") else []
                chains.append({"expiry": e, "sample_calls": [
                    {"strike": round(float(c["strike"]), 2), "last": _num(c.get("lastPrice")),
                     "iv": _num(c.get("impliedVolatility")), "oi": _num(c.get("openInterest"))} for c in calls]})
            except Exception:
                continue
        if not exps:
            return {"ok": False, "symbol": symbol, "reason": "该标的无期权链或数据源不可达", "expirations": [], "chains": [], "disclaimer": DISCLAIMER}
        return {"ok": True, "symbol": symbol, "expirations": exps, "chains": chains, "disclaimer": DISCLAIMER}
    except Exception as e:
        return {"ok": False, "symbol": symbol, "reason": f"期权链数据源(yfinance)当前不可达：{type(e).__name__}",
                "expirations": [], "chains": [], "disclaimer": DISCLAIMER}


@collector_cached()
def get_sec_filings(symbol: str) -> dict:
    """SEC 文件列表（yfinance，美股专属）。沙箱 yfinance 不可达 → 降级。"""
    try:
        import yfinance as yf
        t = yf.Ticker(symbol.strip().upper())
        df = t.get_sec_filings()
        if df is None or len(df) == 0:
            return {"ok": False, "symbol": symbol, "reason": "无 SEC 文件或数据源不可达", "rows": [], "disclaimer": DISCLAIMER}
        rows = []
        for _, r in df.head(10).iterrows():
            rows.append({"date": str(r.get("date") or r.get("filingDate") or "")[:10],
                         "type": str(r.get("type") or r.get("form") or ""),
                         "title": str(r.get("title") or r.get("description") or "")[:80]})
        return {"ok": True, "symbol": symbol, "rows": rows, "disclaimer": DISCLAIMER}
    except Exception as e:
        return {"ok": False, "symbol": symbol, "reason": f"SEC 数据源(yfinance)当前不可达：{type(e).__name__}",
                "rows": [], "disclaimer": DISCLAIMER}
