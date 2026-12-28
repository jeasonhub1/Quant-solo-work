# -*- coding: utf-8 -*-
"""个人理财工作台 · 股票模式 MCP server（stdio）。

供 dsh 内核（--profile headless）在「股票模式」下通过 @deepseek-ai/dsh-mcp-client 挂载。
工具实现为对本地平台 HTTP API 的只读转发（携带调用方传入的 tf_session cookie）。

环境变量：
  TSP_API_BASE  平台后端地址，默认 http://127.0.0.1:3018
  TSP_COOKIE    形如 tf_session=xxxx 的登录态串

红线：只读查询、只做分析，不下单、不写操作。
"""
from __future__ import annotations

import json
import os
import urllib.parse
import urllib.request
from typing import Any

from mcp.server.mcpserver import MCPServer

BASE = os.environ.get("TSP_API_BASE", "http://127.0.0.1:3018").rstrip("/")
COOKIE = os.environ.get("TSP_COOKIE", "").strip()


def _get(path: str, params: dict[str, Any] | None = None, timeout: float = 20.0) -> Any:
    url = BASE + path
    if params:
        qs = urllib.parse.urlencode({k: v for k, v in params.items() if v is not None})
        url = f"{url}?{qs}"
    req = urllib.request.Request(url, headers={"Cookie": COOKIE, "User-Agent": "tsp-stock-mcp/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8", "ignore"))
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": f"{type(e).__name__}: {str(e)[:200]}", "path": path}


def _dumps(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, default=str)


def _trim(obj: Any, max_len: int = 12000) -> str:
    s = _dumps(obj)
    return s if len(s) <= max_len else s[:max_len] + "…（已截断）"


def _sma(vals: list[float], n: int) -> float | None:
    if len(vals) < n:
        return None
    return round(sum(vals[-n:]) / n, 3)


def _ema(vals: list[float], n: int) -> list[float]:
    k = 2.0 / (n + 1.0)
    out = [vals[0]]
    for v in vals[1:]:
        out.append(out[-1] + k * (v - out[-1]))
    return out


def _rsi14(closes: list[float]) -> float | None:
    if len(closes) < 15:
        return None
    diffs = [closes[i] - closes[i - 1] for i in range(1, len(closes))]
    gains = [max(d, 0.0) for d in diffs]
    losses = [max(-d, 0.0) for d in diffs]
    ag = sum(gains[:14]) / 14
    al = sum(losses[:14]) / 14
    for i in range(14, len(diffs)):
        ag = (ag * 13 + gains[i]) / 14
        al = (al * 13 + losses[i]) / 14
    if al == 0:
        return 100.0
    return round(100 - 100 / (1 + ag / al), 2)


def _tech_summary(closes: list[float], vols: list[float]) -> dict:
    out: dict[str, Any] = {"bars": len(closes)}
    if not closes:
        return out
    c = closes[-1]
    out["close"] = round(c, 3)
    for n in (5, 10, 20, 60):
        ma = _sma(closes, n)
        out[f"ma{n}"] = ma
        out[f"above_ma{n}"] = None if ma is None else c > ma
    for n in (5, 20, 60):
        if len(closes) > n and closes[-1 - n]:
            out[f"ret{n}_pct"] = round((c / closes[-1 - n] - 1) * 100, 2)
    if len(closes) >= 26:
        e12 = _ema(closes, 12)
        e26 = _ema(closes, 26)
        diffs = [a - b for a, b in zip(e12, e26)]
        dea = _ema(diffs, 9)
        out["macd_dif"] = round(diffs[-1], 3)
        out["macd_dea"] = round(dea[-1], 3)
        out["macd_hist"] = round((diffs[-1] - dea[-1]) * 2, 3)
    out["rsi14"] = _rsi14(closes)
    if len(closes) >= 20:
        out["high20"] = round(max(closes[-20:]), 3)
        out["low20"] = round(min(closes[-20:]), 3)
    if len(vols) >= 6:
        v5 = sum(vols[-5:]) / 5
        v20 = sum(vols[-20:]) / min(20, len(vols))
        if v20 > 0:
            out["vol_ratio5_20"] = round(v5 / v20, 2)
    return out


def _market_snapshot() -> dict:
    ov = _get("/api/overview/market")
    ms = _get("/api/custom/market-system/overview", {"days": 60})
    rt = _get("/api/custom/market-system/realtime")
    sec = _get("/api/custom/market-system/sectors")
    fut = _get("/api/custom/market-system/futures")
    out: dict[str, Any] = {"ok": True}
    if isinstance(ov, dict):
        out["overview"] = {
            k: ov.get(k)
            for k in ("as_of", "indices", "breadth", "limit", "trend", "activity", "emotion")
            if ov.get(k) is not None
        }
    if isinstance(ms, dict) and ms.get("ok"):
        out["market_system"] = {
            "date": ms.get("data_latest"),
            "latest": ms.get("latest"),
            "verdict": ms.get("verdict"),
            "signals": [
                {"title": s.get("title"), "label": s.get("label"), "value": s.get("value")}
                for s in (ms.get("signals") or [])
            ],
        }
        mg = ms.get("margin") or {}
        if mg.get("available"):
            out["margin"] = mg.get("latest")
    if isinstance(rt, dict) and rt.get("ok"):
        out["realtime"] = {k: rt.get(k) for k in ("at", "up", "down", "flat", "up_ratio", "amount_yi", "arms_live", "limit_up_est", "limit_down_est")}
    if isinstance(sec, dict) and sec.get("ok"):
        def _top(arr):
            arr = arr or []
            return {
                "top": [{"name": x.get("name"), "pct": x.get("pct"), "leader": x.get("leader")} for x in arr[:6]],
                "bottom": [{"name": x.get("name"), "pct": x.get("pct")} for x in arr[-5:]],
            }
        out["sectors"] = {"at": sec.get("at"), "industry": _top(sec.get("industry")), "concept": _top(sec.get("concept"))}
    if isinstance(fut, dict) and fut.get("ok"):
        out["futures"] = {
            "trade_date": fut.get("trade_date"),
            "avg_basis_pct": fut.get("avg_basis_pct"),
            "items": [
                {k: it.get(k) for k in ("code", "fut_price", "spot_price", "basis", "basis_pct", "basis_chg", "state")}
                for it in (fut.get("items") or [])
            ],
        }
    return out


def build_server() -> MCPServer:
    server = MCPServer(
        name="platform-stock",
        title="个人理财工作台·股票数据",
        description="个人理财工作台股票模式数据工具：市场总览、宽度/MCL/ARMS、板块、股指期货基差、个股行情与K线技术指标、自选、连板梯队。只读查询。",
        instructions="你是个人理财工作台的股票助手，只能通过工具获取真实数据，不准凭空编数字；缺失写「数据缺失」。",
        version="1.0.0",
    )

    @server.tool(name="market_snapshot", description="获取市场总览：指数、涨跌家数/宽度、MCL/ARMS 指标与信号、两融、实时快照、行业/概念板块涨跌、股指期货基差。无需参数。")
    def market_snapshot() -> str:
        return _trim(_market_snapshot(), 14000)

    @server.tool(name="search_stock", description="按代码或名称关键词搜索A股/ETF标的，返回 code(symbol)、name。")
    def search_stock(query: str, limit: int = 10) -> str:
        q = (query or "").strip()
        if not q:
            return _dumps({"ok": False, "error": "query 不能为空"})
        j = _get("/api/kline/instruments/search", {"q": q, "limit": max(1, min(int(limit or 10), 30))})
        items = []
        if isinstance(j, dict):
            arr = j.get("results") or j.get("items") or j.get("data") or []
            for x in arr[: limit]:
                if isinstance(x, dict):
                    items.append({k: x.get(k) for k in ("symbol", "code", "name", "asset_type", "type") if x.get(k) is not None})
        return _truncate_json({"ok": True, "items": items})

    @server.tool(name="stock_kline", description="查询个股/ETF 日K线技术面（前复权）：近 days 个自然日，返回收盘、MA5/10/20/60、MACD、RSI14、20日高低、量比、5/20/60日涨跌。symbol 形如 600519.SH / 000001.SZ / 159327.SZ。")
    def stock_kline(symbol: str, days: int = 160) -> str:
        sym = (symbol or "").strip().upper()
        if not sym:
            return _dumps({"ok": False, "error": "symbol 不能为空，如 600519.SH"})
        j = _get("/api/kline/daily", {"symbol": sym, "days": max(30, min(int(days or 160), 1000))})
        rows = []
        if isinstance(j, dict):
            rows = j.get("rows") or j.get("data") or j.get("bars") or j.get("kline") or []
        if not rows:
            return _truncate_json({"ok": False, "symbol": sym, "error": "无K线数据", "raw": j if not isinstance(j, dict) or not j.get("ok", True) else None})
        closes, vols = [], []
        for r in rows:
            if isinstance(r, dict):
                c = r.get("close")
                v = r.get("volume")
            else:
                continue
            try:
                if c is not None:
                    closes.append(float(c))
                if v is not None:
                    vols.append(float(v))
            except (TypeError, ValueError):
                continue
        tech = _tech_summary(closes, vols)
        last5 = []
        for r in rows[-5:]:
            if isinstance(r, dict):
                last5.append({k: r.get(k) for k in ("date", "open", "high", "low", "close", "volume", "amount") if k in r})
        return _truncate_json({"ok": True, "symbol": sym, "name": (j.get("name") if isinstance(j, dict) else None), "tech": tech, "last5": last5})

    @server.tool(name="stock_levels", description="获取个股关键价位（支撑/压力/均线/区间高低等，来自平台 /api/stock-analysis/levels）。symbol 形如 600519.SH。")
    def stock_levels(symbol: str) -> str:
        sym = (symbol or "").strip().upper()
        if not sym:
            return _dumps({"ok": False, "error": "symbol 不能为空"})
        return _trim(_get("/api/stock-analysis/levels", {"symbol": sym}), 6000)

    @server.tool(name="watchlist", description="获取用户自选股列表（含实时行情与指标列）。")
    def watchlist() -> str:
        j = _get("/api/watchlist/enriched")
        if not isinstance(j, dict):
            return _truncate_json(j)
        arr = j.get("rows") or j.get("items") or j.get("data") or []
        out = []
        for x in arr[:80]:
            if isinstance(x, dict):
                out.append({k: x.get(k) for k in list(x.keys())[:24]})
        return _truncate_json({"ok": True, "count": len(arr), "items": out}, 9000)

    @server.tool(name="limit_ladder", description="获取连板梯队（当日涨停梯队、人气/情绪数据）。")
    def limit_ladder() -> str:
        return _trim(_get("/api/screener/limit-ladder"), 8000)

    @server.tool(name="market_news", description="获取最新财经快讯（可联网新闻源：东方财富 7×24 / 新浪财经 7×24）。可传 keyword 按关键词过滤（如 ETF、央行、半导体），limit 默认 30 条（最大 500）。要回看更早新闻（如周末、昨夜）把 pages 调到 2-5：东方财富每页 100 条、新浪每页 50 条，用游标向更早时间翻页。每条返回时间、标题、摘要、链接，important=是否重要快讯；结果里的 oldest_time 是本次取到的最早一条时间，判断是否覆盖目标日期。")
    def market_news(keyword: str = "", limit: int = 30, source: str = "eastmoney", pages: int = 1) -> str:
        j = _get(
            "/api/custom/news-feed/list",
            {
                "source": source or "eastmoney",
                "limit": max(1, min(int(limit or 30), 500)),
                "keyword": (keyword or "").strip(),
                "pages": max(1, min(int(pages or 1), 5)),
            },
            timeout=30.0,
        )
        if isinstance(j, dict) and j.get("ok"):
            items = [{k: x.get(k) for k in ("time", "title", "summary", "url", "important", "tags")} for x in (j.get("items") or [])]
            return _truncate_json({"ok": True, "source_name": j.get("source_name"), "updated_at": j.get("updated_at"), "oldest_time": j.get("oldest_time"), "count": len(items), "items": items}, 16000)
        return _trim(j, 4000)

    return server


def _truncate_json(obj: Any, max_len: int = 9000) -> str:
    s = _dumps(obj)
    return s if len(s) <= max_len else s[:max_len] + "…（已截断）"


def main() -> None:
    server = build_server()
    server.run("stdio")


if __name__ == "__main__":
    main()