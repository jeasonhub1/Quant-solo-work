"""K线数据源回归测试：确保主源(腾讯 ifzq)可用、返回结构完整。

背景：新浪 K线接口对沙箱 IP 返回"拒绝访问"(WAF)，导致 /api/kline 返回空；
已改主源为腾讯 ifzq /appstock/app/kline/kline（未走 WAF）。
"""
import os, sys
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend"))
import collector


def test_kline_stock_not_empty():
    rows = collector.get_kline("sh600519", 60)
    assert isinstance(rows, list) and len(rows) > 0, "K线不应为空（主源腾讯 ifzq 应可用）"
    last = rows[-1]
    for k in ("date", "open", "close", "high", "low", "vol"):
        assert k in last, f"K线缺少字段 {k}"
    assert last["high"] >= last["low"], "最高应≥最低"
    assert len(rows) >= 21, "应至少可算 MA20"
    assert rows[-1].get("ma20") is not None, "MA20 应可算出"


def test_kline_etf_not_empty():
    rows = collector.get_kline("sh510300", 60)
    assert isinstance(rows, list) and len(rows) > 0, "ETF K线不应为空"
    assert rows[-1]["close"] > 0


def test_kline_ascending_dates():
    rows = collector.get_kline("sz000768", 60)
    assert len(rows) > 2
    dates = [r["date"] for r in rows]
    assert dates == sorted(dates), "K线日期应升序"
