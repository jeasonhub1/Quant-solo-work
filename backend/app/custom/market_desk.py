# -*- coding: utf-8 -*-
"""每日市场快照 MarketDesk（TSP 后端扩展，自动发现加载）。

每个交易日收盘后落盘一份当日市场事实包：data/market_daily/YYYY-MM-DD.json
- 8 大指数（腾讯实时行情：收盘/涨跌幅/成交额）
- 全市场涨跌家数与两市成交额（新浪 hs_a 分页汇总）
- 情绪温度标签（按上涨家数占比粗分）
- 基金工作台映射 ETF 的技术指标摘要（均线排列/RSI14/20日位置等）

定时：交易日 15:10 之后自动采集（每天一次）；也支持 POST /snapshot 手动触发。
"""
from __future__ import annotations

import json
import os
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Query, Request
from fastapi.responses import JSONResponse

from app.custom import fund_desk as FD
from app.custom import market_data as MD
from app.extensions import BACKEND_EXTENSION_API_VERSION, BackendExtensionRegistrar, ExtensionContext

EXTENSION_ID = "market-desk.daily"
EXTENSION_API_VERSION = BACKEND_EXTENSION_API_VERSION

_TZ = timedelta(hours=8)
_LOCK = threading.RLock()
_DIR: Path | None = None
_SCHED_STARTED = False
_SCHED_SLEEP = 30
_AUTO_TIME = "15:10"

INDEXES = list(FD.INDEXES)  # [(sym, name), ...] 腾讯代码 sh000001 等


def _now() -> datetime:
    return datetime.utcnow() + _TZ


def _now_str() -> str:
    return _now().strftime("%Y-%m-%d %H:%M:%S")


def _today() -> str:
    return _now().strftime("%Y-%m-%d")


def _root() -> Path:
    global _DIR
    if _DIR is None:
        env = os.environ.get("DATA_DIR")
        base = Path(env).expanduser() if env else Path(__file__).resolve().parents[3] / "data"
        if not base.is_absolute():
            base = (Path(__file__).resolve().parents[3] / base).resolve()
        _DIR = base / "market_daily"
    _DIR.mkdir(parents=True, exist_ok=True)
    return _DIR


def _path(day: str) -> Path:
    return _root() / f"{day}.json"


def _read_day(day: str) -> dict | None:
    p = _path(day)
    if not p.exists():
        return None
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return None


def _write_day(day: str, data: dict) -> None:
    r = _root()
    p = r / f"{day}.json"
    tmp = r / f"{day}.json.tmp"
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(p)


def _sentiment(up: int, down: int) -> dict:
    tot = up + down
    if tot <= 0:
        return {"up_ratio": None, "label": "未知"}
    ratio = round(up / tot, 3)
    if ratio < 0.15:
        label = "冰点"
    elif ratio < 0.35:
        label = "偏冷"
    elif ratio < 0.65:
        label = "中性"
    elif ratio < 0.85:
        label = "偏暖"
    else:
        label = "过热"
    return {"up_ratio": ratio, "label": label}


def build_snapshot(day: str | None = None, force: bool = False) -> dict:
    """采集一份当日市场快照并落盘。已存在且非 force 时直接返回已有内容（不重复采集）。"""
    day = day or _today()
    if not force:
        old = _read_day(day)
        if old and old.get("indices"):
            return {**old, "reused": True}
    errors: list[str] = []
    # 1) 指数
    indices: list[dict] = []
    try:
        qs = MD.fetch_quotes([sym for sym, _ in INDEXES])
        for sym, name in INDEXES:
            q = qs.get(sym)
            if not q:
                indices.append({"sym": sym, "name": name, "price": None, "pct": None, "amount_wan": None, "time": None, "missing": True})
                continue
            indices.append(
                {
                    "sym": sym,
                    "name": q.get("name") or name,
                    "price": q.get("price"),
                    "pct": q.get("pct"),
                    "change": q.get("change"),
                    "prev_close": q.get("prev_close"),
                    "open": q.get("open"),
                    "high": q.get("high"),
                    "low": q.get("low"),
                    "amount_wan": q.get("amount_wan"),
                    "time": q.get("time"),
                    "src": "tencent",
                }
            )
        if not any(not i.get("missing") for i in indices):
            errors.append("指数：腾讯行情未返回")
    except Exception as e:  # noqa: BLE001
        errors.append(f"指数：{e}")
    # 2) 全市场广度（新浪）
    breadth: dict | None = None
    try:
        breadth = MD.fetch_market_breadth()
    except Exception as e:  # noqa: BLE001
        errors.append(f"全市场广度：{str(e)[:120]}")
    # 3) 情绪
    sentiment = _sentiment(int((breadth or {}).get("up") or 0), int((breadth or {}).get("down") or 0)) if breadth else {"up_ratio": None, "label": "未知"}
    # 4) 基金映射 ETF 技术指标摘要
    etf_tech: list[dict] = []
    try:
        for it in FD.etf_tech_payload():
            if it.get("etf_code"):
                etf_tech.append(
                    {
                        "fund_code": it.get("fund_code"),
                        "fund_name": it.get("fund_name"),
                        "etf_code": it.get("etf_code"),
                        "etf_name": it.get("etf_name"),
                        "ma_align": it.get("ma_align"),
                        "rsi14": it.get("rsi14"),
                        "ret20": it.get("ret20"),
                        "pos20_pct": it.get("pos20_pct"),
                        "note": it.get("note"),
                    }
                )
    except Exception as e:  # noqa: BLE001
        errors.append(f"ETF技术指标：{str(e)[:120]}")
    data = {
        "date": day,
        "captured_at": _now_str(),
        "indices": indices,
        "breadth": breadth,
        "sentiment": sentiment,
        "etf_tech": etf_tech,
        "errors": errors,
    }
    with _LOCK:
        _write_day(day, data)
    return data


def list_days(limit: int = 60) -> list[dict]:
    files = sorted(_root().glob("*.json"), reverse=True)[: max(1, limit)]
    out = []
    for f in files:
        d = _read_day(f.stem) or {}
        b = d.get("breadth") or {}
        s = d.get("sentiment") or {}
        sh = next((i for i in (d.get("indices") or []) if i.get("sym") == "sh000001"), {})
        out.append(
            {
                "date": d.get("date") or f.stem,
                "captured_at": d.get("captured_at"),
                "sh_close": sh.get("price"),
                "sh_pct": sh.get("pct"),
                "up": b.get("up"),
                "down": b.get("down"),
                "flat": b.get("flat"),
                "amount_yi": b.get("amount_yi"),
                "sentiment": s.get("label"),
                "errors": d.get("errors") or [],
            }
        )
    return out


def latest_snapshot(max_age_days: int = 7) -> dict | None:
    """返回最近一份快照（用于个股 dsh 事实包）。"""
    files = sorted(_root().glob("*.json"), reverse=True)
    if not files:
        return None
    d = _read_day(files[0].stem)
    if not d:
        return None
    try:
        day = datetime.strptime(d.get("date") or files[0].stem, "%Y-%m-%d")
        if (_now().replace(tzinfo=None) - day).days > max_age_days:
            return None
    except Exception:
        pass
    return d


def _market_brief(snap: dict | None) -> str:
    """把快照压成给 dsh 的几行摘要。"""
    if not snap:
        return ""
    lines = [f"市场快照（{snap.get('date')} 收盘，采集 {snap.get('captured_at')}）："]
    idx = [i for i in (snap.get("indices") or []) if not i.get("missing")]
    if idx:
        lines.append("  指数：" + "；".join(f"{i['name']} {i.get('price')}（{i.get('pct')}%）" for i in idx[:8]))
    b = snap.get("breadth")
    s = snap.get("sentiment") or {}
    if b:
        lines.append(
            f"  全市场：上涨 {b.get('up')} 家 / 下跌 {b.get('down')} 家 / 平盘 {b.get('flat')} 家，两市成交额约 {b.get('amount_yi')} 亿元；"
            f"上涨占比 {s.get('up_ratio')}，情绪温度「{s.get('label')}」"
        )
    etf = [e for e in (snap.get("etf_tech") or []) if e.get("ma_align") or e.get("note")]
    if etf:
        lines.append("  基金映射ETF：" + "；".join(f"{e.get('etf_name') or e.get('etf_code')} {e.get('ma_align') or e.get('note')}" for e in etf[:8]))
    return "\n".join(lines)


def _scheduler_loop() -> None:
    """交易日 15:10 之后自动采集当日快照（每天一次）。"""
    while True:
        try:
            time.sleep(_SCHED_SLEEP)
            now = _now()
            if now.weekday() >= 5:
                continue
            if now.strftime("%H:%M") < _AUTO_TIME:
                continue
            day = now.strftime("%Y-%m-%d")
            if _path(day).exists():
                continue
            build_snapshot(day, force=False)
        except Exception:  # noqa: BLE001
            continue


def setup(registrar: BackendExtensionRegistrar) -> None:
    router = APIRouter(prefix="/api/custom/market-desk", tags=["custom-market-desk"])

    @router.get("/health")
    def health() -> dict:
        return {"ok": True, "time": _now_str(), "data_root": str(_root()), "auto_time": _AUTO_TIME}

    @router.get("/latest")
    def latest() -> dict:
        snap = latest_snapshot(max_age_days=3650)
        return {"ok": True, "item": snap}

    @router.get("/daily")
    def daily(limit: int = Query(60)) -> dict:
        return {"ok": True, "items": list_days(limit)}

    @router.get("/daily/{day}")
    def daily_one(day: str) -> JSONResponse:
        d = _read_day(day)
        if not d:
            return JSONResponse({"ok": False, "error": f"没有 {day} 的快照"}, status_code=404)
        return JSONResponse({"ok": True, "item": d})

    @router.post("/snapshot")
    async def snapshot(request: Request) -> JSONResponse:
        try:
            body = await request.json()
        except Exception:  # noqa: BLE001
            body = {}
        day = str(body.get("date") or "").strip() or _today()
        if len(day) != 10 or day[4] != "-" or day[7] != "-":
            return JSONResponse({"ok": False, "error": "date 格式应为 YYYY-MM-DD"}, status_code=400)
        try:
            data = build_snapshot(day, force=bool(body.get("force", True)))
        except Exception as e:  # noqa: BLE001
            return JSONResponse({"ok": False, "error": f"采集失败: {type(e).__name__}: {str(e)[:200]}"}, status_code=500)
        return JSONResponse({"ok": True, "item": data})

    registrar.include_router(router)

    # 公共数据层健康检查（各行情源最近成功/失败时间、冷却状态）
    md_router = APIRouter(prefix="/api/custom/market-data", tags=["custom-market-data"])

    @md_router.get("/health")
    def data_health() -> dict:
        return MD.health()

    registrar.include_router(md_router)


def startup(context: ExtensionContext) -> None:
    global _DIR, _SCHED_STARTED
    try:
        _DIR = Path(context.data_dir) / "market_daily"
        _root()
    except Exception:  # noqa: BLE001
        _DIR = None
    if not _SCHED_STARTED:
        _SCHED_STARTED = True
        threading.Thread(target=_scheduler_loop, daemon=True, name="market-desk-scheduler").start()