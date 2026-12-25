"""ETF 动量轮动策略(第一版) — 用自选场外基金对应的 6 只场内 ETF 做轮动回测。

思路(经典横截面动量 + 趋势过滤):
  每 rebalance_days 个交易日调仓一次:
    1) 对每只 ETF 计算过去 lookback_days 的涨跌幅 momentum = close[t] / close[t-L] - 1
    2) 绝对动量过滤(可选): momentum <= 0 不入选(空仓躲进现金)
    3) 趋势过滤(可选): close[t] 必须站上 MA(trend_ma)
    4) 按 momentum 从高到低取前 top_n 只, 等权持有至下次调仓
  信号在 t 日收盘计算, t+1 日收盘成交(避免同bar前视); 单边费用 = 佣金 + 滑点
  现金仓位收益按 0 计(简化)。

数据: 复用 fund_desk 的东财 push2his 前复权日K(失败自动回退 腾讯/新浪),
缓存到 <DATA_DIR>/ext_data/etf_rotation/klines.json, 默认 6 小时刷新。
"""
from __future__ import annotations

import json
import math
import os
import re
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any

from fastapi import APIRouter
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from app.extensions import BACKEND_EXTENSION_API_VERSION, BackendExtensionRegistrar, ExtensionContext
from app.custom import market_data

EXTENSION_ID = "etf-rotation.workbench"
EXTENSION_API_VERSION = BACKEND_EXTENSION_API_VERSION

router = APIRouter(prefix="/api/custom/etf-rotation", tags=["etf-rotation"])

_DATA_DIR: Path | None = None
_LOCK = threading.RLock()
_RUN_LOCK = threading.Lock()
_KLINE_TTL_S = 6 * 3600
_DEFAULT_POOL = [
    ("515180", "红利ETF易方达"),
    ("518800", "黄金ETF国泰"),
    ("159509", "纳指科技ETF景顺"),
    ("159513", "纳斯达克100ETF大成"),
    ("510310", "沪深300ETF易方达"),
    ("159327", "半导体设备ETF万家"),
]


# --------------------------------------------------------------------------- storage
def _root() -> Path:
    global _DATA_DIR
    if _DATA_DIR is None:
        env = os.environ.get("DATA_DIR")
        base = Path(env).expanduser() if env else Path(__file__).resolve().parents[3] / "data"
        if not base.is_absolute():
            base = (Path(__file__).resolve().parents[3] / base).resolve()
        _DATA_DIR = base
    root = _DATA_DIR / "ext_data" / "etf_rotation"
    root.mkdir(parents=True, exist_ok=True)
    return root


def _read(name: str, default: Any) -> Any:
    p = _root() / name
    if not p.exists():
        return default
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return default


def _write(name: str, data: Any) -> None:
    root = _root()
    tmp = root / (name + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, root / name)


def _now_str() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


# --------------------------------------------------------------------------- pool & klines
def _pool() -> list[dict]:
    """轮动池 = 基金工作台里自选基金已映射的场内 ETF(去重); 读不到时回退内置 6 只。"""
    out: list[dict] = []
    seen: set[str] = set()
    try:
        fund_root = _root().parent.parent / "fund_desk"
        mp = json.loads((fund_root / "etf_map.json").read_text(encoding="utf-8"))
        funds = json.loads((fund_root / "funds.json").read_text(encoding="utf-8"))
        name_by_fund = {f["code"]: f.get("name", "") for f in funds}
        for fund_code, item in mp.items():
            etf = str(item.get("etf_code") or "").strip()
            if not re.fullmatch(r"\d{6}", etf) or etf in seen:
                continue
            seen.add(etf)
            out.append({
                "code": etf,
                "name": item.get("etf_name") or etf,
                "tracked_index": item.get("tracked_index") or "",
                "fund_code": fund_code,
                "fund_name": name_by_fund.get(fund_code, ""),
            })
    except Exception:  # noqa: BLE001
        out = []
    if not out:
        out = [{"code": c, "name": n, "tracked_index": "", "fund_code": "", "fund_name": ""} for c, n in _DEFAULT_POOL]
    return out


def _fetch_long(code: str, days: int = 1100) -> dict:
    """尽量拉长历史(东财 lmt 可到 1100 根 ≈ 4.5 年); 失败回退 fetch_kline(600)。"""
    errors: list[str] = []
    cool = market_data._cooling("eastmoney_kline") if hasattr(market_data, "_cooling") else 0
    if cool <= 0:
        for i in range(2):
            try:
                rows, name = market_data._kline_em(code, days, 1)
                if hasattr(market_data, "_ok"):
                    market_data._ok("eastmoney_kline")
                return {"code": code, "name": name, "rows": rows, "src": "eastmoney"}
            except Exception as e:  # noqa: BLE001
                errors.append(f"东财:{str(e)[:50]}")
                if hasattr(market_data, "_fail"):
                    market_data._fail("eastmoney_kline", e, cooldown=300)
                if i == 0:
                    time.sleep(0.4)
    try:
        d = market_data.fetch_kline(code, 600, 1)
        return {"code": code, "name": d.get("name") or "", "rows": d.get("klines") or [], "src": d.get("src") or "fallback"}
    except Exception as e:  # noqa: BLE001
        errors.append(str(e)[:80])
    raise RuntimeError("；".join(errors) or "拉取失败")


def _klines(pool: list[dict], force: bool = False) -> dict[str, dict]:
    cache = _read("klines.json", {})
    now = time.time()
    changed = False
    out: dict[str, dict] = {}
    for item in pool:
        code = item["code"]
        hit = cache.get(code)
        fresh = hit and (now - float(hit.get("ts") or 0) < _KLINE_TTL_S) and hit.get("rows")
        if fresh and not force:
            out[code] = hit
            continue
        try:
            res = _fetch_long(code)
            rows = [r for r in res["rows"] if r.get("date") and r.get("close")]
            rows.sort(key=lambda r: r["date"])
            out[code] = {"code": code, "name": res.get("name") or item.get("name") or code, "rows": rows, "src": res.get("src"), "ts": now, "updated_at": _now_str()}
        except Exception as e:  # noqa: BLE001
            if hit and hit.get("rows"):
                out[code] = {**hit, "error": str(e)[:120]}
            else:
                out[code] = {"code": code, "name": item.get("name") or code, "rows": [], "error": str(e)[:120], "ts": 0}
        cache[code] = out[code]
        changed = True
    if changed:
        _write("klines.json", cache)
    return out


# --------------------------------------------------------------------------- backtest engine
class RunRequest(BaseModel):
    lookback_days: int = Field(20, ge=5, le=120)
    rebalance_days: int = Field(5, ge=1, le=60)
    top_n: int = Field(2, ge=1, le=6)
    trend_ma: int = Field(20, ge=0, le=120)
    use_abs_momentum: bool = True
    fee_bps: float = Field(3.0, ge=0, le=50, description="单边佣金 bp")
    slippage_bps: float = Field(3.0, ge=0, le=50, description="单边滑点 bp")
    start_date: str | None = None


def _r(x: float | None, n: int = 4) -> float | None:
    if x is None or (isinstance(x, float) and (math.isnan(x) or math.isinf(x))):
        return None
    return round(float(x), n)


def _max_drawdown(curve: list[float]) -> float:
    peak = -1.0
    mdd = 0.0
    for v in curve:
        peak = max(peak, v)
        if peak > 0:
            mdd = min(mdd, v / peak - 1)
    return mdd


def _stats(curve: list[float], dates: list[str]) -> dict:
    n = len(curve)
    if n < 2:
        return {}
    total = curve[-1] - 1
    years = max(n - 1, 1) / 252.0
    ann = (curve[-1]) ** (1 / years) - 1 if curve[-1] > 0 else -1.0
    rets = [curve[i] / curve[i - 1] - 1 for i in range(1, n) if curve[i - 1] > 0]
    mean = sum(rets) / max(len(rets), 1)
    var = sum((x - mean) ** 2 for x in rets) / max(len(rets) - 1, 1)
    vol = math.sqrt(var) * math.sqrt(252) if var > 0 else 0.0
    sharpe = (mean / (math.sqrt(var) + 1e-12)) * math.sqrt(252) if var > 0 else 0.0
    mdd = _max_drawdown(curve)
    calmar = ann / abs(mdd) if mdd < -1e-9 else 0.0
    win = sum(1 for x in rets if x > 0) / max(len(rets), 1)
    return {
        "total_return": _r(total),
        "annual_return": _r(ann),
        "volatility": _r(vol),
        "sharpe": _r(sharpe, 2),
        "max_drawdown": _r(mdd),
        "calmar": _r(calmar, 2),
        "daily_win_rate": _r(win),
        "days": n,
        "start": dates[0],
        "end": dates[-1],
    }


def _backtest(kmap: dict[str, dict], codes: list[str], names: dict[str, str], req: RunRequest) -> dict:
    # 对齐日期: 取所有 ETF 交易日的并集, 单只缺失日沿用上一收盘价(前向填充)
    all_dates = sorted({r["date"] for c in codes for r in kmap[c]["rows"]})
    # 盘中(15:05 前)拉到的当日 K 线是未收盘快照, 回测/信号一律剔除, 避免"半根K线"污染动量
    now = datetime.now()
    if (now.hour, now.minute) < (15, 5):
        all_dates = [d for d in all_dates if d < now.strftime("%Y-%m-%d")]
    if req.start_date:
        all_dates = [d for d in all_dates if d >= req.start_date]
    if len(all_dates) < 40:
        raise ValueError("可用交易日不足, 无法回测")
    px: dict[str, list[float | None]] = {}
    for c in codes:
        m = {r["date"]: float(r["close"]) for r in kmap[c]["rows"]}
        arr: list[float | None] = []
        last: float | None = None
        for d in all_dates:
            v = m.get(d)
            if v is not None:
                last = v
            arr.append(last)
        px[c] = arr

    n = len(all_dates)
    L = req.lookback_days
    ma_n = req.trend_ma
    cost = (req.fee_bps + req.slippage_bps) / 10000.0

    def eligible_at(i: int) -> list[tuple[str, float]]:
        res: list[tuple[str, float]] = []
        for c in codes:
            a = px[c]
            if i - L < 0 or a[i] is None or a[i - L] in (None, 0):
                continue
            # 有效历史长度(前向填充前该 ETF 尚未上市 → a[i-L] 为 None 已排除)
            mom = a[i] / a[i - L] - 1
            if ma_n > 0:
                if i - ma_n + 1 < 0 or any(x is None for x in a[i - ma_n + 1:i + 1]):
                    continue
                ma = sum(a[i - ma_n + 1:i + 1]) / ma_n
                if a[i] <= ma:
                    continue
            if req.use_abs_momentum and mom <= 0:
                continue
            res.append((c, mom))
        res.sort(key=lambda t: t[1], reverse=True)
        return res

    warm = max(L, ma_n if ma_n > 0 else 0) + 1
    # 组合净值(初始 1.0); weights: 上一个成交日之后的持仓权重
    equity = 1.0
    curve: list[float] = []
    dd_curve: list[float] = []
    peak = 1.0
    weights: dict[str, float] = {}
    pending_weights: dict[str, float] | None = None
    next_rebalance_idx = warm
    timeline: list[dict] = []
    trades: list[dict] = []
    current_leg: dict | None = None
    last_signal: list[dict] = []

    for i in range(n):
        # 1) 执行昨日收盘产生的调仓指令(按今日收盘成交)
        if pending_weights is not None:
            old_w = weights
            new_w = pending_weights
            all_c = set(old_w) | set(new_w)
            turnover = sum(abs(new_w.get(c, 0.0) - old_w.get(c, 0.0)) for c in all_c) / 2.0
            fee = turnover * cost * 2.0  # 买入+卖出都按单边费率计
            if turnover > 0:
                equity *= (1.0 - fee)
                # 记录一次换仓
                if current_leg is not None:
                    current_leg["end"] = all_dates[i]
                    current_leg["ret_after_fee"] = _r(equity / current_leg["equity_at_open"] - 1) if current_leg.get("equity_at_open") else None
                    current_leg["turnover"] = _r(turnover)
                    timeline.append(current_leg)
                current_leg = {"date": all_dates[i], "end": None, "weights": [{"code": c, "name": names.get(c, c), "weight": _r(w, 3)} for c, w in new_w.items()], "equity_at_open": equity}
                trades.append({
                    "date": all_dates[i],
                    "from": [{"code": c, "name": names.get(c, c), "weight": _r(w, 3)} for c, w in old_w.items()],
                    "to": [{"code": c, "name": names.get(c, c), "weight": _r(w, 3)} for c, w in new_w.items()],
                    "turnover": _r(turnover),
                    "fee": _r(fee),
                })
            weights = new_w
            pending_weights = None

        # 2) 持仓今日收益(i>0: 用 i-1 → i 的涨跌)
        if i > warm and weights:
            r = 0.0
            for c, w in weights.items():
                a = px[c]
                if a[i] is not None and a[i - 1]:
                    r += w * (a[i] / a[i - 1] - 1)
            equity *= (1.0 + r)
        if i == warm and not curve:
            pass
        curve.append(equity)
        peak = max(peak, equity)
        dd_curve.append(equity / peak - 1)

        # 3) 调仓日收盘计算信号 → 次日收盘执行
        if i >= warm and (i - warm) % req.rebalance_days == 0:
            ranked = eligible_at(i)
            chosen = ranked[: req.top_n]
            last_signal = [{"code": c, "name": names.get(c, c), "momentum": _r(m, 4), "rank": k + 1, "selected": k < req.top_n} for k, (c, m) in enumerate(ranked)]
            w_new = {c: 1.0 / len(chosen) for c, _ in chosen} if chosen else {}
            if i == warm:
                # 初始建仓不需要成本(首日直接按收盘买入, 不计换手)
                weights = w_new
                pending_weights = None
                if w_new:
                    current_leg = {"date": all_dates[i], "end": None, "weights": [{"code": c, "name": names.get(c, c), "weight": _r(w, 3)} for c, w in w_new.items()], "equity_at_open": equity}
            else:
                pending_weights = w_new

    if current_leg is not None:
        current_leg["end"] = all_dates[-1]
        current_leg["ret_after_fee"] = _r(equity / current_leg["equity_at_open"] - 1) if current_leg.get("equity_at_open") else None
        timeline.append(current_leg)

    # 基准: 沪深300ETF(510310) 买入持有 + 6只等权买入持有 (同区间)
    bench: dict[str, list[float]] = {}
    bench_stats: dict[str, dict] = {}

    def _bh(c: str) -> tuple[list[float], int]:
        a = px[c]
        first = next((j for j in range(n) if a[j] is not None), None)
        if first is None:
            return [1.0] * n, 0
        base = a[first]
        return [v / base if v else 1.0 for v in a], first

    if "510310" in px:
        b, first = _bh("510310")
        bench["沪深300ETF"] = b
        bench_stats["沪深300ETF"] = _stats(b[first:] or [1.0], all_dates[first:] or [all_dates[-1]])
    # 6 只等权买入持有(未上市前现金, 上市后等权分配)
    eq_curve = []
    for i in range(n):
        vals = []
        for c in codes:
            a = px[c]
            first = next((j for j in range(n) if a[j] is not None), None)
            if first is not None and i >= first and a[i] and a[first]:
                vals.append(a[i] / a[first])
        eq_curve.append(sum(vals) / len(codes) if vals else 1.0)
    bench["6只等权持有"] = eq_curve
    bench_stats["6只等权持有"] = _stats(eq_curve, all_dates)

    # 精简曲线输出(按需抽样到 ≤ 500 点)
    step = max(1, n // 500)
    idxs = list(range(0, n, step))
    if idxs[-1] != n - 1:
        idxs.append(n - 1)
    return {
        "params": req.model_dump(),
        "stats": _stats(curve, all_dates),
        "benchmark": {
            "curves": {k: [_r(v[j], 4) for j in idxs] for k, v in bench.items()},
            "stats": bench_stats,
        },
        "curve": [_r(curve[j], 4) for j in idxs],
        "drawdown": [_r(dd_curve[j], 4) for j in idxs],
        "dates": [all_dates[j] for j in idxs],
        "timeline": timeline,
        "trades": trades[-60:],
        "trade_count": len(trades),
        "latest_scores": last_signal,
        "pool": [{"code": c, "name": names.get(c, c)} for c in codes],
    }


def _compute(req: RunRequest, force: bool = False) -> dict:
    with _RUN_LOCK:
        pool = _pool()
        codes = [p["code"] for p in pool]
        km = _klines(pool, force=force)
        names = {p["code"]: (km.get(p["code"], {}).get("name") or p["name"]) for p in pool}
        missing = [p["code"] for p in pool if not km.get(p["code"], {}).get("rows")]
        if len(codes) - len(missing) < 2:
            raise ValueError("可用 ETF 行情不足: " + ", ".join(missing))
        # 仅保留有行情的 ETF 参与
        codes = [c for c in codes if c not in missing]
        res = _backtest(km, codes, names, req)
        res["missing"] = missing
        res["updated_at"] = _now_str()
        res["data_updated"] = {c: km[c].get("updated_at") for c in codes}
        res["latest_date"] = max((r["date"] for c in codes for r in km[c]["rows"]), default="")
        _write("last.json", res)
        return res


# --------------------------------------------------------------------------- API
@router.get("/overview")
def overview(auto: int = 1) -> JSONResponse:
    last = _read("last.json", None)
    if last is None:
        if not auto:
            return JSONResponse({"ok": True, "ready": False})
        try:
            last = _compute(RunRequest())
        except Exception as e:  # noqa: BLE001
            return JSONResponse({"ok": False, "error": str(e)}, status_code=500)
    pool = _pool()
    return JSONResponse({
        "ok": True,
        "ready": True,
        "result": last,
        "pool": pool,
        "default_params": RunRequest().model_dump(),
    })


@router.post("/run")
def run(req: RunRequest) -> JSONResponse:
    try:
        res = _compute(req)
        return JSONResponse({"ok": True, "result": res})
    except Exception as e:  # noqa: BLE001
        return JSONResponse({"ok": False, "error": str(e)}, status_code=500)


@router.post("/refresh_data")
def refresh_data() -> JSONResponse:
    with _RUN_LOCK:
        pool = _pool()
        try:
            km = _klines(pool, force=True)
        except Exception as e:  # noqa: BLE001
            return JSONResponse({"ok": False, "error": str(e)}, status_code=500)
    return JSONResponse({"ok": True, "updated": {c: {"rows": len(v.get("rows") or []), "last": (v.get("rows") or [{}])[-1].get("date"), "error": v.get("error")} for c, v in km.items()}})


def setup(registrar: BackendExtensionRegistrar) -> None:
    registrar.include_router(router)


def startup(context: ExtensionContext) -> None:
    global _DATA_DIR
    try:
        _DATA_DIR = Path(context.data_dir)
    except Exception:  # noqa: BLE001
        _DATA_DIR = None