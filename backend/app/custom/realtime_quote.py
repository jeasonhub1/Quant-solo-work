# -*- coding: utf-8 -*-
"""腾讯实时行情最小闭环（TSP 后端扩展）：/api/custom/quote/realtime

- 输入 symbols 支持 600519.SH / 000001.SH / 515180.SH / sh600519 / sz000001 等写法
- 走公共行情层 market_data.fetch_quotes（腾讯 qt.gtimg.cn），返回最新价、昨收、涨跌幅、时间
- 每次查询把最新快照写入 data/market_daily/realtime_cache.json，供监控/其他模块复用
"""
from __future__ import annotations

import json
import re
import threading
from datetime import datetime, timedelta
from pathlib import Path

from fastapi import APIRouter, Query

from app.custom import market_data as MD
from app.extensions import BACKEND_EXTENSION_API_VERSION, BackendExtensionRegistrar, ExtensionContext

EXTENSION_ID = "quote-realtime.workbench"
EXTENSION_API_VERSION = BACKEND_EXTENSION_API_VERSION

_TZ = timedelta(hours=8)
_LOCK = threading.Lock()
_DIR: Path | None = None
_CACHE: dict[str, dict] = {}


def _now() -> datetime:
    return datetime.utcnow() + _TZ


def _now_str() -> str:
    return _now().strftime("%Y-%m-%d %H:%M:%S")


def _root() -> Path:
    global _DIR
    if _DIR is None:
        base = Path(MD.DATA_DIR) if hasattr(MD, "DATA_DIR") else Path(__file__).resolve().parents[3] / "data"
        if not Path(base).is_absolute():
            base = (Path(__file__).resolve().parents[3] / base).resolve()
        _DIR = Path(base) / "market_daily"
    _DIR.mkdir(parents=True, exist_ok=True)
    return _DIR


def _cache_path() -> Path:
    return _root() / "realtime_cache.json"


def _load_cache() -> dict:
    if _CACHE:
        return _CACHE
    try:
        _CACHE.update(json.loads(_cache_path().read_text(encoding="utf-8")))
    except Exception:
        pass
    return _CACHE


def _save_cache() -> None:
    try:
        tmp = _cache_path().with_suffix(".tmp")
        tmp.write_text(json.dumps(_CACHE, ensure_ascii=False, indent=1), encoding="utf-8")
        tmp.replace(_cache_path())
    except Exception:
        pass


def _to_tencent(sym: str) -> str | None:
    s = (sym or "").strip().lower().replace(" ", "")
    if re.fullmatch(r"(sh|sz|bj)\d{6}", s):
        return s
    m = re.fullmatch(r"(\d{6})\.(sh|sz|bj|ss)", s)
    if m:
        mk = "sh" if m.group(2) == "ss" else m.group(2)
        return mk + m.group(1)
    if re.fullmatch(r"\d{6}", s):
        if s[0] in ("6", "9", "5"):
            return "sh" + s
        if s[0] in ("4", "8"):
            return "bj" + s
        return "sz" + s
    return None


def _to_std(tc: str) -> str:
    mk, code = tc[:2], tc[2:]
    return f"{code}.{mk.upper()}"


def quote_realtime(symbols: list[str]) -> dict:
    pair: dict[str, str] = {}
    bad: list[str] = []
    for sym in symbols:
        tc = _to_tencent(sym)
        if tc:
            pair[tc] = sym
        else:
            bad.append(sym)
    quotes = {}
    err = ""
    if pair:
        try:
            quotes = MD.fetch_quotes(list(pair.keys())) or {}
        except Exception as e:  # noqa: BLE001
            err = str(e)[:200]
    ts = _now_str()
    items = []
    with _LOCK:
        cache = _load_cache()
        for tc, orig in pair.items():
            q = quotes.get(tc)
            if not q:
                items.append({"symbol": _to_std(tc), "input": orig, "ok": False, "error": err or "未取到行情"})
                continue
            rec = {
                "symbol": _to_std(tc),
                "code": tc[2:],
                "name": q.get("name"),
                "price": q.get("price"),
                "prev_close": q.get("prev_close"),
                "open": q.get("open"),
                "high": q.get("high"),
                "low": q.get("low"),
                "change": q.get("change"),
                "pct": q.get("pct"),
                "volume": q.get("volume"),
                "amount_wan": q.get("amount_wan"),
                "turnover": q.get("turnover"),
                "time": q.get("time"),
                "source": "tencent",
                "fetched_at": ts,
            }
            items.append({"ok": True, **rec})
            cache[rec["symbol"]] = rec
        _save_cache()
    return {"ok": not err or bool(items), "fetched_at": ts, "count": len([x for x in items if x.get("ok")]), "items": items, "invalid": bad, "error": err}


def setup(registrar: BackendExtensionRegistrar) -> None:
    router = APIRouter(prefix="/api/custom/quote", tags=["custom-quote"])

    @router.get("/realtime")
    def realtime(symbols: str = Query("", description="逗号分隔：600519.SH,000001.SH,515180.SH")) -> dict:
        syms = [s.strip() for s in re.split(r"[,;\s]+", symbols) if s.strip()]
        if not syms:
            return {"ok": False, "error": "请传入 symbols，如 600519.SH,000001.SH", "items": []}
        return quote_realtime(syms[:80])

    @router.get("/cache")
    def cache() -> dict:
        with _LOCK:
            data = dict(_load_cache())
        return {"ok": True, "count": len(data), "items": data}

    registrar.include_router(router)


def startup(context: ExtensionContext) -> None:
    global _DIR
    try:
        _DIR = Path(context.data_dir) / "market_daily"
    except Exception:
        _DIR = None
