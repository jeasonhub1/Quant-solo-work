"""市场交易系统 — 用本地全市场日K自算市场宽度 / 麦克连指标 MCL / 阿姆氏指标 ARMS(TRIN)
，并叠加东财行业与概念板块实时涨跌（补上原先空白的板块数据）。

指标口径（经典公式，均为日线）：
  - 涨跌家数(up/down/flat): 当日收盘价 vs 前一交易日收盘价，全市场 A 股（本地 kline_daily）。
  - 涨跌比 ADR(10日) = 近10日 sum(up) / sum(down)；腾落线 ADL = cumsum(up - down)。
  - 站上 MA20/MA60 占比：收盘价 > 过去 20/60 日均线的个股占比（趋势广度）。
  - 60日新高 / 新低家数。
  - MCL 麦克连指标（McClellan Oscillator）:
        DIF = up - down
        EMA19 = 19日指数均线(DIF)，EMA39 = 39日指数均线(DIF)
        MCL = EMA19 - EMA39；MCL 累积和（McClellan Summation）= cumsum(MCL)
        经验阈值：+25~+35 超买区、-25~-35 超卖区；持续 >+35 为极端强势，<-35 极端弱势。
  - ARMS 阿姆氏指标（TRIN）= (up / down) / (up_volume / down_volume)
        4日 / 21日 / 55日简单均线；短期经验阈值：<0.7 超买、>1.25 超卖（4日均线口径）。
  - 上证指数与 ADL 的 20 日变化做背离检查（指数涨、ADL 跌 → 顶背离风险；反之底背离迹象）。
  - 综合评分：广度 / 趋势广度 / MCL / ARMS / 新高新低 五维打分成 -10~+10 的「温度」，给出客观状态标签。

数据：
  - 历史序列由本地 data/kline_daily + data/kline_daily_enriched 计算（一次计算 ~ 数秒，缓存到
    data/ext_data/market_system/series.json，数据最新日变化或手动刷新时重算）。
  - 今日盘中实时涨跌家数走新浪 hs_a 分页（约 60 页 × 100 只，8 线程），仅作盘中参考。
  - 板块行情走东财 push2 行业/概念板块列表（免费公开），5 分钟缓存。

免责：所有状态标签都是对公开数据的机械统计描述，不构成投资建议。
"""
from __future__ import annotations

import json
import math
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from typing import Any

import polars as pl
from fastapi import APIRouter, Query
from fastapi.responses import JSONResponse

from app.custom import market_data
from app.parquet import scan_daily_parquet, scan_enriched_parquet
from app.extensions import BACKEND_EXTENSION_API_VERSION, BackendExtensionRegistrar, ExtensionContext

EXTENSION_ID = "market-system.workbench"
EXTENSION_API_VERSION = BACKEND_EXTENSION_API_VERSION

router = APIRouter(prefix="/api/custom/market-system", tags=["market-system"])

_DATA_DIR: Path | None = None
_LOCK = threading.RLock()
_REBUILD_LOCK = threading.Lock()
_LIVE_CACHE: dict[str, Any] = {"ts": 0.0, "data": None}
_SECTOR_CACHE: dict[str, Any] = {"ts": 0.0, "data": None}
_LIVE_TTL_S = 60
_SECTOR_TTL_S = 300
_INDEX_SYMBOLS = [
    ("000001.SH", "上证指数"),
    ("000300.SH", "沪深300"),
    ("000905.SH", "中证500"),
    ("000852.SH", "中证1000"),
    ("399006.SZ", "创业板指"),
    ("000680.SH", "科创综指"),
]


# --------------------------------------------------------------------------- paths / storage
def _data_root() -> Path:
    global _DATA_DIR
    if _DATA_DIR is None:
        env = os.environ.get("DATA_DIR")
        base = Path(env).expanduser() if env else Path(__file__).resolve().parents[3] / "data"
        if not base.is_absolute():
            base = (Path(__file__).resolve().parents[3] / base).resolve()
        _DATA_DIR = base
    return _DATA_DIR


def _root() -> Path:
    root = _data_root() / "ext_data" / "market_system"
    root.mkdir(parents=True, exist_ok=True)
    return root


def _read_json(p: Path, default: Any) -> Any:
    if not p.exists():
        return default
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return default


def _write_json(p: Path, data: Any) -> None:
    tmp = p.with_suffix(p.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, p)


def _now_str() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _r(v: Any, n: int = 3) -> float | None:
    if v is None:
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    if math.isnan(f) or math.isinf(f):
        return None
    return round(f, n)


# --------------------------------------------------------------------------- series build
def _latest_daily_partition(data_dir: Path) -> str | None:
    base = data_dir / "kline_daily"
    dirs = sorted(p.name for p in base.iterdir() if p.is_dir() and p.name.startswith("date=")) if base.is_dir() else []
    return dirs[-1].split("=", 1)[1] if dirs else None


def _ema(values: list[float | None], span: int) -> list[float | None]:
    alpha = 2.0 / (span + 1.0)
    out: list[float | None] = []
    prev: float | None = None
    for v in values:
        if v is None:
            out.append(prev)
            continue
        prev = v if prev is None else prev + alpha * (v - prev)
        out.append(prev)
    return out


def _sma(values: list[float | None], n: int) -> list[float | None]:
    out: list[float | None] = []
    win: list[float] = []
    for v in values:
        if v is None:
            out.append(out[-1] if out else None)
            continue
        win.append(v)
        if len(win) > n:
            win.pop(0)
        out.append(sum(win) / len(win) if len(win) == n else None)
    return out


def _build_series() -> dict:
    data_dir = _data_root()
    daily_files = sorted((data_dir / "kline_daily").glob("date=*/part.parquet"))
    if not daily_files:
        raise RuntimeError("本地没有 kline_daily 数据")
    lf = scan_daily_parquet([str(p) for p in daily_files])
    df = (
        lf.select(["symbol", "date", "high", "low", "close", "volume", "amount"])
        .sort(["symbol", "date"])
        .with_columns(
            pl.col("close").shift(1).over("symbol").alias("prev_close"),
            pl.col("close").rolling_mean(20, min_samples=20).over("symbol").alias("ma20"),
            pl.col("close").rolling_mean(60, min_samples=60).over("symbol").alias("ma60"),
            pl.col("close").rolling_max(60, min_samples=60).over("symbol").alias("hh60"),
            pl.col("close").rolling_min(60, min_samples=60).over("symbol").alias("ll60"),
        )
        .with_columns(((pl.col("close") / pl.col("prev_close") - 1.0) * 100.0).alias("pct"))
        .collect()
    )
    pct = pl.col("pct")
    agg = (
        df.group_by("date")
        .agg(
            (pct > 0).sum().alias("up"),
            (pct < 0).sum().alias("down"),
            (pct == 0).sum().alias("flat"),
            pl.when(pct > 0).then(pl.col("volume")).otherwise(0.0).sum().alias("up_vol"),
            pl.when(pct < 0).then(pl.col("volume")).otherwise(0.0).sum().alias("down_vol"),
            (pl.col("close") > pl.col("ma20")).sum().alias("above_ma20"),
            pl.col("ma20").is_not_null().sum().alias("ma20_valid"),
            (pl.col("close") > pl.col("ma60")).sum().alias("above_ma60"),
            pl.col("ma60").is_not_null().sum().alias("ma60_valid"),
            (pl.col("close") >= pl.col("hh60")).fill_null(False).sum().alias("nh60"),
            (pl.col("close") <= pl.col("ll60")).fill_null(False).sum().alias("nl60"),
            pl.col("amount").sum().alias("amount"),
        )
        .sort("date")
    )

    # 涨停/跌停/连板高度/晋级率/炸板率（enriched 里 consecutive_limit_ups 已是板数）
    enr_files = sorted((data_dir / "kline_daily_enriched").glob("date=*/part.parquet"))
    lim: dict[str, dict] = {}
    if enr_files:
        e = (
            scan_enriched_parquet([str(p) for p in enr_files])
            .select(["symbol", "date", "raw_close", "raw_high", "consecutive_limit_ups", "consecutive_limit_downs"])
            .sort(["symbol", "date"])
            .with_columns(
                pl.col("consecutive_limit_ups").fill_null(0).cast(pl.Int32).alias("cu"),
                pl.col("consecutive_limit_downs").fill_null(0).cast(pl.Int32).alias("cd"),
                pl.col("consecutive_limit_ups").shift(1).over("symbol").fill_null(0).cast(pl.Int32).alias("prev_cu"),
                pl.col("raw_close").shift(1).over("symbol").alias("prev_raw_close"),
            )
            .with_columns(
                (pl.col("symbol").str.starts_with("00") | pl.col("symbol").str.starts_with("60")).alias("main_board"),
            )
            .with_columns(
                pl.when(pl.col("main_board") & pl.col("prev_raw_close").is_not_null())
                .then((pl.col("prev_raw_close") * 1.10 * 100).round() / 100)
                .otherwise(None)
                .alias("lim_px"),
            )
            .with_columns(
                (pl.col("lim_px").is_not_null() & (pl.col("raw_high") >= pl.col("lim_px") - 0.001)
                 & (pl.col("raw_close") < pl.col("lim_px") - 0.001) & (pl.col("cu") < 1)).fill_null(False).alias("broken"),
            )
            .group_by("date")
            .agg(
                (pl.col("cu") >= 1).sum().alias("limit_up"),
                (pl.col("cu") >= 2).sum().alias("lianban"),
                pl.col("cu").max().alias("max_boards"),
                (pl.col("cd") >= 1).sum().alias("limit_down"),
                (pl.col("main_board") & (pl.col("cu") >= 1)).sum().alias("limit_up_main"),
                pl.col("broken").sum().alias("broken"),
                (pl.col("prev_cu") >= 1).sum().alias("lb_base"),
                ((pl.col("prev_cu") >= 1) & (pl.col("cu") >= 2)).sum().alias("lb_promote"),
            )
            .collect()
        )
        for r in e.iter_rows(named=True):
            base = int(r["lb_base"] or 0)
            prom = int(r["lb_promote"] or 0)
            broken = int(r["broken"] or 0)
            lim_main = int(r["limit_up_main"] or 0)
            lim[str(r["date"])] = {
                "limit_up": int(r["limit_up"] or 0),
                "lianban": int(r["lianban"] or 0),
                "max_boards": int(r["max_boards"] or 0),
                "limit_down": int(r["limit_down"] or 0),
                "promote_rate": _r(prom / base * 100, 1) if base > 0 else None,
                "broken_board": broken,
                "broken_rate": _r(broken / (broken + lim_main) * 100, 1) if (broken + lim_main) > 0 else None,
            }

    # 指数收盘价（本地 kline_index_daily）
    idx_files = sorted((data_dir / "kline_index_daily").glob("date=*/part.parquet"))
    idx_close: dict[str, dict[str, float]] = {}
    if idx_files:
        idx_df = (
            scan_daily_parquet([str(p) for p in idx_files])
            .filter(pl.col("symbol").is_in([s for s, _ in _INDEX_SYMBOLS]))
            .select(["symbol", "date", "close"])
            .collect()
        )
        for r in idx_df.iter_rows(named=True):
            idx_close.setdefault(r["symbol"], {})[str(r["date"])] = float(r["close"])

    dates = [str(d) for d in agg["date"].to_list()]
    n = len(dates)
    up = [int(v or 0) for v in agg["up"].to_list()]
    down = [int(v or 0) for v in agg["down"].to_list()]
    flat = [int(v or 0) for v in agg["flat"].to_list()]
    up_vol = [float(v or 0) for v in agg["up_vol"].to_list()]
    down_vol = [float(v or 0) for v in agg["down_vol"].to_list()]
    above20 = [int(v or 0) for v in agg["above_ma20"].to_list()]
    above20_valid = [int(v or 0) for v in agg["ma20_valid"].to_list()]
    above60 = [int(v or 0) for v in agg["above_ma60"].to_list()]
    above60_valid = [int(v or 0) for v in agg["ma60_valid"].to_list()]
    nh60 = [int(v or 0) for v in agg["nh60"].to_list()]
    nl60 = [int(v or 0) for v in agg["nl60"].to_list()]
    amount = [float(v or 0) for v in agg["amount"].to_list()]

    ad_net = [up[i] - down[i] for i in range(n)]
    adl: list[float] = []
    acc = 0.0
    for v in ad_net:
        acc += v
        adl.append(acc)
    ema19 = _ema([float(x) for x in ad_net], 19)
    ema39 = _ema([float(x) for x in ad_net], 39)
    mcl = [(_r(ema19[i] - ema39[i], 2) if ema19[i] is not None and ema39[i] is not None else None) for i in range(n)]
    mcl_sum: list[float | None] = []
    s_acc = 0.0
    for v in mcl:
        if v is not None:
            s_acc += v
        mcl_sum.append(round(s_acc, 1))

    arms_raw: list[float | None] = []
    for i in range(n):
        if down[i] > 0 and up[i] > 0 and down_vol[i] > 0 and up_vol[i] > 0:
            ratio_ad = up[i] / down[i]
            ratio_vol = up_vol[i] / down_vol[i]
            arms_raw.append(_r(ratio_ad / ratio_vol, 3))
        else:
            arms_raw.append(None)
    arms4 = _sma(arms_raw, 4)
    arms21 = _sma(arms_raw, 21)
    arms55 = _sma(arms_raw, 55)

    up_ratio = [_r(up[i] / (up[i] + down[i]) * 100, 2) if (up[i] + down[i]) > 0 else None for i in range(n)]
    adr10: list[float | None] = []
    for i in range(n):
        if i < 9:
            adr10.append(None)
            continue
        su = sum(up[i - 9:i + 1])
        sd = sum(down[i - 9:i + 1])
        adr10.append(_r(su / sd, 3) if sd > 0 else None)
    above20_pct = [_r(above20[i] / above20_valid[i] * 100, 1) if above20_valid[i] else None for i in range(n)]
    above60_pct = [_r(above60[i] / above60_valid[i] * 100, 1) if above60_valid[i] else None for i in range(n)]
    amt_ma20 = _sma(amount, 20)
    amount_ratio = [_r(amount[i] / amt_ma20[i], 2) if amt_ma20[i] else None for i in range(n)]

    idx_series: dict[str, dict] = {}
    for sym, name in _INDEX_SYMBOLS:
        m = idx_close.get(sym, {})
        if not m:
            continue
        closes = [m.get(d) for d in dates]
        last_close: float | None = None
        pct_series: list[float | None] = []
        for c in closes:
            if c is None:
                pct_series.append(None)
                continue
            pct_series.append(_r((c / last_close - 1) * 100, 2) if last_close else None)
            last_close = c
        idx_series[sym] = {"symbol": sym, "name": name, "close": closes, "pct": pct_series}

    rows = []
    for i, d in enumerate(dates):
        lm = lim.get(d) or {}
        rows.append({
            "date": d,
            "up": up[i],
            "down": down[i],
            "flat": flat[i],
            "up_ratio": up_ratio[i],
            "ad_net": ad_net[i],
            "adl": adl[i],
            "adr10": adr10[i],
            "nh60": nh60[i],
            "nl60": nl60[i],
            "above_ma20_pct": above20_pct[i],
            "above_ma60_pct": above60_pct[i],
            "amount_yi": _r(amount[i] / 1e8, 1),
            "amount_ratio": amount_ratio[i],
            "limit_up": lm.get("limit_up"),
            "lianban": lm.get("lianban"),
            "max_boards": lm.get("max_boards"),
            "limit_down": lm.get("limit_down"),
            "promote_rate": lm.get("promote_rate"),
            "broken_board": lm.get("broken_board"),
            "broken_rate": lm.get("broken_rate"),
            "mcl": mcl[i],
            "mcl_ema19": _r(ema19[i], 2),
            "mcl_ema39": _r(ema39[i], 2),
            "mcl_sum": mcl_sum[i],
            "arms_raw": arms_raw[i],
            "arms4": _r(arms4[i], 3),
            "arms21": _r(arms21[i], 3),
            "arms55": _r(arms55[i], 3),
        })

    result = {
        "built_at": _now_str(),
        "data_latest": dates[-1],
        "stocks_latest": up[-1] + down[-1] + flat[-1],
        "rows": rows,
        "indices": idx_series,
        "notes": {
            "history_days": n,
            "warmup": "MCL 的 EMA19/EMA39 与 MA60 在样本前 ~60 个交易日处于预热期；ADL / MCL累积和从样本首日 0 起算，仅比较相对变化。",
        },
    }
    return result


def _series(force: bool = False) -> dict:
    path = _root() / "series.json"
    latest = _latest_daily_partition(_data_root())
    with _LOCK:
        cached = _read_json(path, None)
    if (
        not force
        and isinstance(cached, dict)
        and cached.get("data_latest") == latest
        and cached.get("rows")
    ):
        return cached
    with _REBUILD_LOCK:
        with _LOCK:
            cached = _read_json(path, None)
        if not force and isinstance(cached, dict) and cached.get("data_latest") == latest and cached.get("rows"):
            return cached
        fresh = _build_series()
        with _LOCK:
            _write_json(path, fresh)
        return fresh


# --------------------------------------------------------------------------- verdict / signals
def _tone_of(state: str) -> str:
    return {
        "strong": "bull", "bull": "bull", "mild_bull": "bull",
        "weak": "bear", "bear": "bear", "mild_bear": "bear",
        "overbought": "warn", "oversold": "warn",
    }.get(state, "neutral")


def _evaluate(rows: list[dict]) -> dict:
    """对最新一天做客观状态判定 + 综合温度。"""
    if not rows:
        return {"signals": [], "verdict": {"score": 0, "label": "无数据", "tone": "neutral", "summary": "暂无日线数据"}}
    cur = rows[-1]
    prev = rows[-2] if len(rows) >= 2 else None
    signals: list[dict] = []
    score = 0.0

    # 1) 涨跌广度
    ur = cur.get("up_ratio")
    if ur is not None:
        if ur >= 65:
            st, label, sc = "strong", "强势", 2
        elif ur >= 55:
            st, label, sc = "bull", "偏强", 1
        elif ur >= 45:
            st, label, sc = "neutral", "均衡", 0
        elif ur >= 35:
            st, label, sc = "mild_bear", "偏弱", -1
        else:
            st, label, sc = "weak", "弱势", -2
        score += sc
        signals.append({
            "key": "breadth", "title": "涨跌广度", "value": f"{cur['up']} 涨 / {cur['down']} 跌（上涨占比 {ur:.1f}%）",
            "state": st, "label": label, "tone": _tone_of(st),
            "desc": "全市场上涨家数占涨跌家数之比：≥65% 强势、≥55% 偏强、45~55% 均衡、35~45% 偏弱、<35% 弱势。",
        })

    # 2) 趋势广度（站上 MA20）
    a20 = cur.get("above_ma20_pct")
    if a20 is not None:
        if a20 >= 60:
            st, label, sc = "strong", "多头扩散", 2
        elif a20 >= 45:
            st, label, sc = "mild_bull", "中性偏强", 1
        elif a20 >= 35:
            st, label, sc = "mild_bear", "中性偏弱", -1
        else:
            st, label, sc = "weak", "空头主导", -2
        score += sc
        signals.append({
            "key": "trend", "title": "趋势广度（站上MA20）", "value": f"MA20 上方 {a20:.1f}% / MA60 上方 {cur.get('above_ma60_pct') or 0:.1f}%",
            "state": st, "label": label, "tone": _tone_of(st),
            "desc": "收盘站上 20 日均线的个股占比 ≥60% 扩散、45~60% 中性偏强、35~45% 中性偏弱、<35% 空头主导。",
        })

    # 3) MCL 麦克连指标
    mcl = cur.get("mcl")
    if mcl is not None:
        pm = prev.get("mcl") if prev else None
        cross = ""
        if pm is not None:
            if pm < 0 <= mcl:
                cross = "，今日上穿 0 轴（转强信号）"
            elif pm > 0 >= mcl:
                cross = "，今日下穿 0 轴（转弱信号）"
            elif pm < -25 <= mcl:
                cross = "，上穿 -25（超卖修复信号）"
            elif pm > 25 >= mcl:
                cross = "，下破 +25（超买回落信号）"
        if mcl >= 35:
            st, label, sc = "overbought", "极端强势（超买）", 1
        elif mcl >= 25:
            st, label, sc = "overbought", "超买区", -0.5
        elif mcl >= 0:
            st, label, sc = "bull", "多头区", 1
        elif mcl > -25:
            st, label, sc = "bear", "空头区", -1
        elif mcl > -35:
            st, label, sc = "oversold", "超卖区", 0.5
        else:
            st, label, sc = "oversold", "极端弱势（超卖）", -1
        score += sc
        chg = _r(mcl - pm, 2) if pm is not None else None
        signals.append({
            "key": "mcl", "title": "MCL 麦克连指标", "value": f"{mcl:+.2f}（较前日 {chg:+.2f}）｜累积和 {cur.get('mcl_sum')}" + cross if chg is not None else f"{mcl:+.2f}",
            "state": st, "label": label, "tone": _tone_of(st),
            "desc": "DIF=上涨家数-下跌家数；MCL=EMA19(DIF)-EMA39(DIF)。>+25~35 进入超买区、<-25~-35 进入超卖区；持续 >+35/< -35 为极端行情；0 轴上下代表多空动能。",
        })

    # 4) ARMS 阿姆氏指标（4 日均线）
    a4 = cur.get("arms4")
    if a4 is not None:
        if a4 < 0.7:
            st, label, sc = "overbought", "短线超买", -0.5
        elif a4 < 0.85:
            st, label, sc = "bull", "买盘偏强", 1
        elif a4 <= 1.1:
            st, label, sc = "neutral", "中性", 0
        elif a4 <= 1.25:
            st, label, sc = "mild_bear", "卖压偏重", -1
        else:
            st, label, sc = "oversold", "恐慌超卖", 0.5
        score += sc
        pa = prev.get("arms4") if prev else None
        chg = _r(a4 - pa, 3) if pa is not None else None
        signals.append({
            "key": "arms", "title": "ARMS 阿姆氏指标（TRIN）", "value": f"当日 {cur.get('arms_raw')}｜4日均 {a4}｜21日均 {cur.get('arms21')}｜55日均 {cur.get('arms55')}" + (f"（4日均较前日 {chg:+.3f}）" if chg is not None else ""),
            "state": st, "label": label, "tone": _tone_of(st),
            "desc": "ARMS=(上涨家数/下跌家数)/(上涨成交量/下跌成交量)。4日均 <0.7 短线超买、0.7~0.85 买盘偏强、0.85~1.1 中性、1.1~1.25 卖压偏重、>1.25 恐慌超卖（21日/55日均线看中期）。",
        })

    # 5) 新高新低
    nh, nl = cur.get("nh60") or 0, cur.get("nl60") or 0
    if nh + nl > 0:
        ratio = nh / (nh + nl)
        if ratio >= 0.5:
            st, label, sc = "bull", "新高占优", 1
        elif ratio >= 0.3:
            st, label, sc = "neutral", "均衡", 0
        else:
            st, label, sc = "bear", "新低占优", -1
        score += sc
        signals.append({
            "key": "highlow", "title": "60日新高 / 新低", "value": f"新高 {nh} 家 / 新低 {nl} 家（新高占比 {ratio * 100:.1f}%）",
            "state": st, "label": label, "tone": _tone_of(st),
            "desc": "创 60 日新高与新低的家数对比：新高占比 ≥50% 偏强，<30% 偏弱。",
        })

    # 6) 量能 + 涨跌停（仅展示，不参与打分）
    amt_r = cur.get("amount_ratio")
    if cur.get("amount_yi") is not None:
        state_v = "放量" if (amt_r or 0) >= 1.15 else ("缩量" if (amt_r or 1) <= 0.85 else "平量")
        signals.append({
            "key": "volume", "title": "量能", "value": f"成交额 {cur['amount_yi']} 亿（20日均量比 {amt_r if amt_r is not None else '—'}）· {state_v}",
            "state": "neutral", "label": state_v, "tone": "neutral",
            "desc": "全市场成交额相对 20 日均额：≥1.15 放量、≤0.85 缩量，其余平量。",
        })
    if cur.get("limit_up") is not None:
        pr = cur.get("promote_rate")
        br = cur.get("broken_rate")
        if pr is None:
            ltone, llabel = "neutral", "情绪"
        elif pr >= 40 and (br is None or br < 35):
            ltone, llabel = "bull", "偏强"
        elif pr <= 25 or (br is not None and br >= 40):
            ltone, llabel = "bear", "偏弱"
        else:
            ltone, llabel = "neutral", "中性"
        lvalue = (f"涨停 {cur.get('limit_up')} / 跌停 {cur.get('limit_down')} · 连板 {cur.get('lianban')} 家 · 最高 {cur.get('max_boards')} 板"
                  f"｜晋级率 {pr if pr is not None else '—'}% · 炸板率(主板估算) {br if br is not None else '—'}%")
        signals.append({
            "key": "limit", "title": "涨跌停 / 连板 / 晋级率", "value": lvalue,
            "state": "neutral", "label": llabel, "tone": ltone,
            "desc": "晋级率 = 昨日涨停今日继续涨停家数 ÷ 昨日涨停今日仍交易家数（≥40% 偏强、≤25% 偏弱）；炸板率(主板估算) = 主板盘中触及涨停价但收盘未封住 ÷（炸板 + 主板涨停）（≥40% 偏弱）；配合连板家数与最高连板高度观察短线情绪。",
        })

    # 7) 价格与广度背离（看最近 20 个交易日）
    div = None
    if len(rows) >= 21:
        base = rows[-21]
        cur_adl, base_adl = cur.get("adl"), base.get("adl")
        if cur_adl is not None and base_adl is not None:
            adl_chg = cur_adl - base_adl
            # 上证指数 20 日涨跌（用指数收盘价在 rows 对应）
            div = {"adl_chg20": _r(adl_chg, 0)}
    verdict = _verdict(score, len(rows))
    verdict["divergence"] = div
    return {"signals": signals, "verdict": verdict}


def _verdict(score: float, n: int) -> dict:
    if score >= 4:
        label, tone = "强势", "bull"
    elif score >= 2:
        label, tone = "偏强", "bull"
    elif score > -2:
        label, tone = "震荡", "neutral"
    elif score > -4:
        label, tone = "偏弱", "bear"
    else:
        label, tone = "弱势", "bear"
    return {
        "score": _r(score, 1),
        "label": label,
        "tone": tone,
        "summary": f"五维温度 {score:+.1f}（满格 ±10），综合状态「{label}」；样本共 {n} 个交易日，MCL(MCL/EMA) 与 MA60 前段为预热期。",
    }


# --------------------------------------------------------------------------- realtime / sectors
def _live_breadth() -> dict:
    now = time.time()
    with _LOCK:
        if _LIVE_CACHE["data"] and now - _LIVE_CACHE["ts"] < _LIVE_TTL_S:
            return _LIVE_CACHE["data"]
    t0 = time.time()
    first = market_data._sina_hs_a_page(1)
    if not first:
        raise RuntimeError("新浪返回空列表")
    rows: list[dict] = list(first)
    page = 2
    max_pages = 80
    workers = 8
    while len(first) >= 100 and page <= max_pages:
        batch = list(range(page, min(page + workers, max_pages + 1)))
        with ThreadPoolExecutor(max_workers=workers) as ex:
            results = list(ex.map(market_data._sina_hs_a_page, batch))
        stop = False
        for arr in results:
            if not arr:
                stop = True
                break
            rows.extend(arr)
            if len(arr) < 100:
                stop = True
                break
        if stop:
            break
        page += workers
    up = down = flat = 0
    up_vol = down_vol = amount = 0.0
    limit_up_est = limit_down_est = 0
    for r in rows:
        pct = market_data.to_float(r.get("changepercent"), 0.0) or 0.0
        vol = market_data.to_float(r.get("volume"), 0.0) or 0.0
        amount += market_data.to_float(r.get("amount"), 0.0) or 0.0
        if pct > 0:
            up += 1
            up_vol += vol
        elif pct < 0:
            down += 1
            down_vol += vol
        else:
            flat += 1
        if pct >= 9.8:
            limit_up_est += 1
        elif pct <= -9.8:
            limit_down_est += 1
    arms_live = None
    if up and down and up_vol > 0 and down_vol > 0:
        arms_live = _r((up / down) / (up_vol / down_vol), 3)
    total = len(rows)
    data = {
        "ok": True,
        "at": _now_str(),
        "up": up,
        "down": down,
        "flat": flat,
        "total": total,
        "up_ratio": _r(up / (up + down) * 100, 2) if (up + down) else None,
        "amount_yi": _r(amount / 1e8, 1),
        "arms_live": arms_live,
        "limit_up_est": limit_up_est,
        "limit_down_est": limit_down_est,
        "src": "sina_hs_a",
        "elapsed_s": round(time.time() - t0, 1),
    }
    with _LOCK:
        _LIVE_CACHE["ts"] = now
        _LIVE_CACHE["data"] = data
    return data


def _sector_list(fs: str, pz: int = 80) -> list[dict]:
    url = (
        "https://push2.eastmoney.com/api/qt/clist/get"
        f"?pn=1&pz={pz}&po=1&np=1&fltt=2&invt=2&fid=f3&fs={fs}"
        "&fields=f12,f14,f3,f62,f104,f105,f128,f136"
    )
    j = json.loads(market_data.http_get(url, headers={"Referer": "https://quote.eastmoney.com/"}, timeout=8))
    arr = ((j or {}).get("data") or {}).get("diff") or []
    out = []
    for x in arr:
        pct = x.get("f3")
        if pct in (None, "-"):
            continue
        out.append({
            "code": x.get("f12"),
            "name": x.get("f14"),
            "pct": _r(pct, 2),
            "main_net_yi": _r((x.get("f62") or 0) / 1e8, 2),
            "up": x.get("f104"),
            "down": x.get("f105"),
            "leader": x.get("f128"),
            "leader_pct": _r(x.get("f136"), 2) if x.get("f136") not in (None, "-") else None,
        })
    return out


def _sina_boards(url: str) -> list[dict]:
    """新浪板块行情：返回形如 `var X = {"code":"code,名称,家数,均价,涨跌额,涨跌幅,成交量,成交额,领涨股代码,领涨股涨幅,领涨股价,领涨股涨跌额,领涨股名",...}`。"""
    txt = market_data.http_get(
        url,
        headers={"Referer": "https://finance.sina.com.cn/", "User-Agent": "Mozilla/5.0"},
        timeout=8,
        encoding="gbk",
    )
    raw = txt[txt.index("{"): txt.rindex("}") + 1]
    mp = json.loads(raw)
    out: list[dict] = []
    for code, s in mp.items():
        p = str(s).split(",")
        if len(p) < 13:
            continue
        try:
            pct = float(p[5])
        except ValueError:
            continue
        out.append({
            "code": code,
            "name": p[1],
            "count": int(float(p[2])) if p[2] else None,
            "pct": _r(pct, 2),
            "amount_yi": _r(float(p[7]) / 1e8, 1) if p[7] else None,
            "main_net_yi": None,
            "up": None,
            "down": None,
            "leader": p[12] or None,
            "leader_pct": _r(float(p[9]), 2) if p[9] else None,
        })
    out.sort(key=lambda x: x["pct"] if x["pct"] is not None else -999, reverse=True)
    return out


def _sectors(force: bool = False) -> dict:
    now = time.time()
    with _LOCK:
        if not force and _SECTOR_CACHE["data"] and now - _SECTOR_CACHE["ts"] < _SECTOR_TTL_S:
            return _SECTOR_CACHE["data"]
    out: dict[str, Any] = {"ok": True, "at": _now_str(), "industry": [], "concept": [], "src": "sina", "errors": []}
    for key, label, url in (
        ("industry", "行业板块", "https://money.finance.sina.com.cn/q/view/newSinaHy.php"),
        ("concept", "概念板块", "https://money.finance.sina.com.cn/q/view/newFLJK.php?param=class"),
    ):
        try:
            out[key] = _sina_boards(url)
        except Exception as e:  # noqa: BLE001
            out["errors"].append(f"{label}(新浪): {str(e)[:100]}")
    # 新浪失败时回退东财
    if not out["industry"] and not out["concept"]:
        out["src"] = "eastmoney"
        for key, label, fs in (("industry", "行业板块", "m:90+t:2+f:!50"), ("concept", "概念板块", "m:90+t:3+f:!50")):
            try:
                out[key] = _sector_list(fs)
                out["errors"] = [e for e in out["errors"] if label not in e]
            except Exception as e:  # noqa: BLE001
                out["errors"].append(f"{label}(东财): {str(e)[:100]}")
    with _LOCK:
        _SECTOR_CACHE["ts"] = now
        _SECTOR_CACHE["data"] = out
    return out


_MARGIN_TTL_S = 1800


def _fetch_margin_rows() -> list[dict]:
    """东方财富两融余额历史（沪深两市合计，日频）。"""
    url = (
        "https://datacenter-web.eastmoney.com/api/data/v1/get?reportName=RPTA_RZRQ_LSHJ"
        "&columns=ALL&sortColumns=DIM_DATE&sortTypes=-1&pageSize=600&pageNumber=1&source=WEB&client=WEB"
    )
    txt = market_data.http_get(
        url,
        headers={"User-Agent": "Mozilla/5.0", "Referer": "https://data.eastmoney.com/"},
        timeout=12,
        encoding="utf-8",
    )
    j = json.loads(txt)
    data = ((j.get("result") or {}).get("data")) or []
    out: list[dict] = []
    for r in data:
        d = str(r.get("DIM_DATE") or "")[:10]
        if not d:
            continue
        out.append({
            "date": d,
            "rzye_yi": _r((r.get("RZYE") or 0) / 1e8, 1),
            "rzjme_yi": _r((r.get("RZJME") or 0) / 1e8, 2),
            "rzjme5_yi": _r((r.get("RZJME5D") or 0) / 1e8, 1),
            "rqye_yi": _r((r.get("RQYE") or 0) / 1e8, 1),
            "rzrqye_yi": _r((r.get("RZRQYE") or 0) / 1e8, 1),
            "rzyezb": _r(r.get("RZYEZB"), 2),
        })
    out.sort(key=lambda x: x["date"])
    return out


def _margin(force: bool = False) -> dict:
    """两融余额序列（融资余额/融资净买入/占流通市值），缓存 margin.json，30 分钟刷新一次。"""
    path = _root() / "margin.json"
    now = time.time()
    cached = _read_json(path, None) or {}
    if not force and cached.get("rows") and now - float(cached.get("ts") or 0) < _MARGIN_TTL_S:
        return cached
    try:
        rows = _fetch_margin_rows()
    except Exception as e:  # noqa: BLE001
        if cached.get("rows"):
            cached["error"] = f"刷新失败，沿用缓存: {str(e)[:100]}"
            return cached
        return {"ts": 0.0, "rows": [], "error": str(e)[:150]}
    data = {"ts": now, "fetched_at": _now_str(), "rows": rows, "error": None}
    try:
        _write_json(path, data)
    except Exception:  # noqa: BLE001
        pass
    return data


_FUT_CACHE: dict[str, Any] = {"ts": 0.0, "data": None}
_FUT_TTL_S = 60
# 股指期货主力连续(新浪 nf_xxx0) 与 对应现货指数(新浪 s_shxxxxxx)
_FUT_PAIRS = [
    ("IF", "nf_IF0", "s_sh000300", "沪深300", "沪深300股指期货"),
    ("IC", "nf_IC0", "s_sh000905", "中证500", "中证500股指期货"),
    ("IM", "nf_IM0", "s_sh000852", "中证1000", "中证1000股指期货"),
    ("IH", "nf_IH0", "s_sh000016", "上证50", "上证50股指期货"),
]


def _sina_hq(symbols: list[str]) -> dict[str, list[str]]:
    url = "https://hq.sinajs.cn/list=" + ",".join(symbols)
    txt = market_data.http_get(
        url,
        headers={"User-Agent": "Mozilla/5.0", "Referer": "https://finance.sina.com.cn/"},
        timeout=10,
        encoding="gbk",
    )
    out: dict[str, list[str]] = {}
    for line in txt.strip().split("\n"):
        if '="' not in line:
            continue
        k = line.split("=", 1)[0].replace("var hq_str_", "").strip()
        body = line.split('="', 1)[1].rstrip('";')
        out[k] = body.split(",")
    return out


def _futures(force: bool = False) -> dict:
    """股指期货主力连续 vs 现货指数 → 基差 / 基差率（正=升水，负=贴水）；每日快照存 basis_history.json。"""
    now = time.time()
    with _LOCK:
        if not force and _FUT_CACHE["data"] and now - _FUT_CACHE["ts"] < _FUT_TTL_S:
            return _FUT_CACHE["data"]
    hq = _sina_hq([c for _, c, _, _, _ in _FUT_PAIRS] + [s for _, _, s, _, _ in _FUT_PAIRS])
    items: list[dict] = []
    day: str | None = None
    ts: str | None = None
    for code, fut_sym, spot_sym, spot_name, fut_name in _FUT_PAIRS:
        fp = hq.get(fut_sym) or []
        sp = hq.get(spot_sym) or []
        if len(fp) < 17 or not fp[3] or len(sp) < 4:
            continue
        try:
            last = float(fp[3])
            prev_close = float(fp[14]) if float(fp[14] or 0) > 0 else float(fp[13] or 0)
            spot = float(sp[1])
            oi = float(fp[15] or 0)
            if float(fp[2] or 0) > 0:
                low = float(fp[2])
                high = float(fp[1])
            else:
                low = high = last
        except (ValueError, IndexError):
            continue
        if last <= 0 or spot <= 0:
            continue
        basis = last - spot
        basis_pct = _r(basis / spot * 100, 2)
        basis_pct_prev = _r((prev_close - spot) / spot * 100, 2) if prev_close > 0 else None
        day = day or (fp[36] if len(fp) > 37 else None)
        ts = ts or (fp[37] if len(fp) > 37 else None)
        items.append({
            "code": code, "name": fut_name, "spot_name": spot_name,
            "fut_price": _r(last, 2), "spot_price": _r(spot, 2),
            "prev_close": _r(prev_close, 2) if prev_close > 0 else None,
            "fut_pct": _r((last / prev_close - 1) * 100, 2) if prev_close > 0 else None,
            "high": _r(high, 2), "low": _r(low, 2), "oi": int(oi) if oi else None,
            "basis": _r(basis, 2), "basis_pct": basis_pct, "basis_pct_prev": basis_pct_prev,
            "basis_chg": _r(basis_pct - basis_pct_prev, 2) if (basis_pct is not None and basis_pct_prev is not None) else None,
            "state": "贴水" if basis < 0 else ("升水" if basis > 0 else "平水"),
        })
    if not items:
        raise RuntimeError("新浪期货/现货行情返回为空")
    # 每日快照（覆盖当日），保留最近 250 个交易日
    path = _root() / "basis_history.json"
    hist = _read_json(path, None) or {"days": {}}
    days_map: dict[str, dict] = hist.get("days") or {}
    if day:
        days_map[day] = {it["code"]: it["basis_pct"] for it in items}
        if len(days_map) > 250:
            for k in sorted(days_map.keys())[:-250]:
                days_map.pop(k, None)
        try:
            _write_json(path, {"days": days_map})
        except Exception:  # noqa: BLE001
            pass
    dates = sorted(days_map.keys())
    history = {
        "dates": dates,
        **{code: [days_map[d].get(code) for d in dates] for code, *_ in _FUT_PAIRS},
    }
    avg_bp = None
    vals = [it["basis_pct"] for it in items if it["basis_pct"] is not None]
    if vals:
        avg_bp = _r(sum(vals) / len(vals), 2)
    data = {
        "ok": True,
        "at": _now_str(), "trade_date": day, "trade_time": ts,
        "items": items, "avg_basis_pct": avg_bp,
        "history": history,
        "src": "sina_nf_spot",
    }
    with _LOCK:
        _FUT_CACHE["ts"] = now
        _FUT_CACHE["data"] = data
    return data


def _futures_signal(fdata: dict | None) -> dict | None:
    """把基差快照转成一条信号（放在 overview.signals 里）。"""
    if not fdata or not fdata.get("items"):
        return None
    items = fdata["items"]
    avg = fdata.get("avg_basis_pct")
    if avg is None:
        return None
    parts = [f"{it['code']} {it['basis']:+.1f}（{it['basis_pct']:+.2f}%）" for it in items]
    chgs = [it.get("basis_chg") for it in items if it.get("basis_chg") is not None]
    avg_chg = (sum(chgs) / len(chgs)) if chgs else None
    if avg <= -1.5:
        tone, label = "bear", "深度贴水"
    elif avg <= -0.3:
        tone, label = "neutral", "贴水"
    elif avg >= 0.5:
        tone, label = "bull", "升水"
    else:
        tone, label = "neutral", "平水/微贴水"
    chg_txt = ""
    if avg_chg is not None:
        chg_txt = f"；较昨收{'扩大' if avg_chg < 0 else '收窄'} {abs(avg_chg):.2f}pct"
    return {
        "key": "futures", "title": "股指期货基差（升贴水）",
        "value": f"{' · '.join(parts)}｜均值 {avg:+.2f}%{chg_txt}（{fdata.get('trade_date') or ''} {fdata.get('trade_time') or ''}）",
        "state": "neutral", "label": label, "tone": tone,
        "desc": "基差 = 股指期货主力连续最新价 − 对应现货指数；负为贴水、正为升水，基差率 = 基差 ÷ 现货。贴水超过 0.3% 记贴水、超过 1.5% 记深度贴水（对冲盘/看空情绪重，也可能是分红季与中性策略对冲成本所致），升水超过 0.5% 记升水；『较昨收』为相对昨收价重算的基差率变化。",
    }


# --------------------------------------------------------------------------- payload
def _overview_payload(days: int = 250) -> dict:
    s = _series()
    all_rows = s["rows"]
    rows = all_rows[-max(30, min(int(days), len(all_rows))):]
    indices = s.get("indices") or {}
    dates = [r["date"] for r in rows]

    def col(key: str) -> list[Any]:
        return [r.get(key) for r in rows]

    index_close = None
    index_pct = None
    sh = indices.get("000001.SH")
    if sh:
        dates_all = [r["date"] for r in all_rows]
        pos = {d: i for i, d in enumerate(dates_all)}
        index_close = [sh["close"][pos[d]] if d in pos else None for d in dates]
        index_pct = [sh["pct"][pos[d]] if d in pos else None for d in dates]

    # 价格 vs ADL 20日变化 / 背离
    cur = rows[-1]
    prev = rows[-2] if len(rows) >= 2 else None
    be = _evaluate(rows)
    idx_now = None
    idx_20d = None
    if sh:
        dates_all = [r["date"] for r in all_rows]
        closes = sh["close"]
        last = next((c for c in reversed(closes) if c), None)
        prev_close = next((c for c in reversed(closes[:-1]) if c), None)
        idx_now = _r(last, 2)
        i_last = max(i for i, c in enumerate(closes) if c)
        if i_last >= 20 and closes[i_last - 20]:
            idx_20d = _r((closes[i_last] / closes[i_last - 20] - 1) * 100, 2)
        latest_pct = _r((last / prev_close - 1) * 100, 2) if last and prev_close else None
    else:
        latest_pct = None

    div = None
    if len(rows) >= 21 and _index_close_ok(index_close):
        i0, i1 = -21, -1
        base = rows[i0]
        if base.get("adl") is not None and cur.get("adl") is not None and index_close:
            adl_chg = cur["adl"] - base["adl"]
            idx_chg = None
            if index_close[i1] and index_close[i0]:
                idx_chg = _r((index_close[i1] / index_close[i0] - 1) * 100, 2)
            if idx_chg is not None:
                if idx_chg > 0 and adl_chg < 0:
                    div = {"type": "top", "label": "顶背离风险", "tone": "bear",
                           "detail": f"近20日上证 {idx_chg:+.2f}% 上涨，但腾落线 ADL 下降 {adl_chg:+.0f} 家，上涨由少数权重带动，广度未跟上。"}
                elif idx_chg < 0 and adl_chg > 0:
                    div = {"type": "bottom", "label": "底背离迹象", "tone": "bull",
                           "detail": f"近20日上证 {idx_chg:+.2f}% 下跌，但腾落线 ADL 上升 {adl_chg:+.0f} 家，多数个股企稳。"}
                else:
                    div = {"type": "none", "label": "无背离", "tone": "neutral",
                           "detail": f"近20日上证 {idx_chg:+.2f}%，ADL 变化 {adl_chg:+.0f} 家，价格与广度方向一致。"}
    be["signals"].append({
        "key": "divergence", "title": "指数 vs 广度背离（20日）",
        "value": div["detail"] if div else "数据不足 21 个交易日",
        "state": "neutral", "label": div["label"] if div else "—", "tone": div["tone"] if div else "neutral",
        "desc": "比较上证指数与腾落线 ADL 最近 20 个交易日的变化方向：指数涨而 ADL 降为顶背离风险，反之为底背离迹象。",
    }) if div else None
    be["signals"] = [x for x in be["signals"] if x]

    latest_indices = []
    for sym, name in _INDEX_SYMBOLS:
        it = indices.get(sym)
        if not it:
            continue
        closes = it["close"]
        pcts = it["pct"]
        i_last = max(i for i, c in enumerate(closes) if c)
        latest_indices.append({"symbol": sym, "name": name, "close": _r(closes[i_last], 2), "pct": pcts[i_last], "date": all_rows[i_last]["date"]})

    # 供前端展示的当日汇总 KPI
    latest = {
        **{k: cur.get(k) for k in ("date", "up", "down", "flat", "up_ratio", "adr10", "nh60", "nl60", "above_ma20_pct", "above_ma60_pct",
                                     "amount_yi", "amount_ratio", "limit_up", "limit_down", "lianban", "max_boards", "promote_rate", "broken_board", "broken_rate",
                                     "mcl", "mcl_ema19", "mcl_ema39", "mcl_sum", "arms_raw", "arms4", "arms21", "arms55", "adl")},
        "index_close": idx_now,
        "index_pct": latest_pct,
        "index_20d": idx_20d,
    }
    # 两融余额（东财 datacenter，日频；与本地日K日期对齐）
    mg = _margin()
    mg_rows = mg.get("rows") or []
    mg_map = {r["date"]: r for r in mg_rows}
    margin: dict[str, Any] = {"available": bool(mg_rows), "error": mg.get("error"), "fetched_at": mg.get("fetched_at")}
    if mg_rows:
        aligned = [mg_map.get(d) for d in dates]
        mg_latest = next((r for r in reversed(mg_rows) if r.get("rzye_yi")), None)
        mg_prev = None
        if mg_latest:
            idx_l = mg_rows.index(mg_latest)
            if idx_l >= 1:
                mg_prev = mg_rows[idx_l - 1]
        margin.update({
            "latest": mg_latest,
            "history": {
                "dates": dates,
                "rzye_yi": [r["rzye_yi"] if r else None for r in aligned],
                "rzjme_yi": [r["rzjme_yi"] if r else None for r in aligned],
                "rzyezb": [r["rzyezb"] if r else None for r in aligned],
            },
        })
        if mg_latest:
            chg = None
            if mg_prev and mg_prev.get("rzye_yi"):
                chg = _r(mg_latest["rzye_yi"] - mg_prev["rzye_yi"], 1)
            j5 = mg_latest.get("rzjme5_yi")
            if j5 is None:
                m_tone, m_label = "neutral", "中性"
            elif j5 >= 100:
                m_tone, m_label = "bull", "加杠杆"
            elif j5 <= -100:
                m_tone, m_label = "bear", "去杠杆"
            else:
                m_tone, m_label = "neutral", "中性"
            be["signals"].append({
                "key": "margin", "title": "两融余额 / 融资净买入",
                "value": (f"两融余额 {mg_latest.get('rzrqye_yi')} 亿（融资 {mg_latest.get('rzye_yi')} 亿，较前日 {chg if chg is not None else '—'} 亿，占流通市值 {mg_latest.get('rzyezb')}%）"
                          f"｜当日融资净买入 {mg_latest.get('rzjme_yi')} 亿 · 近5日累计 {j5 if j5 is not None else '—'} 亿（{mg_latest.get('date')}）"),
                "state": "neutral", "label": m_label, "tone": m_tone,
                "desc": "融资余额 = 投资者借钱买股的未偿还余额，反映杠杆资金意愿；近5日融资净买入累计 ≥ +100 亿视为加杠杆（偏强）、≤ -100 亿视为去杠杆（偏弱）。数据来自东方财富两融历史，较行情滞后 1 个交易日左右。",
            })

    # 股指期货基差（新浪实时；失败不影响其余部分）
    fdata: dict[str, Any] | None = None
    try:
        fdata = _futures()
        sig = _futures_signal(fdata)
        if sig:
            be["signals"].append(sig)
    except Exception as e:  # noqa: BLE001
        fdata = {"ok": False, "error": str(e)[:150], "items": []}

    return {
        "ok": True,
        "margin": margin,
        "futures": fdata,
        "updated_at": _now_str(),
        "built_at": s.get("built_at"),
        "data_latest": s.get("data_latest"),
        "range": {"days": len(rows), "start": dates[0], "end": dates[-1]},
        "latest_indices": latest_indices,
        "latest": latest,
        "signals": be["signals"],
        "divergence": div,
        "verdict": be["verdict"],
        "history": {
            "dates": dates,
            "index_close": index_close,
            "index_pct": index_pct,
            "adl": col("adl"),
            "mcl": col("mcl"),
            "mcl_sum": col("mcl_sum"),
            "arms_raw": col("arms_raw"),
            "arms4": col("arms4"),
            "arms21": col("arms21"),
            "arms55": col("arms55"),
            "up": col("up"),
            "down": col("down"),
            "up_ratio": col("up_ratio"),
            "adr10": col("adr10"),
            "above_ma20_pct": col("above_ma20_pct"),
            "above_ma60_pct": col("above_ma60_pct"),
            "amount_yi": col("amount_yi"),
            "amount_ratio": col("amount_ratio"),
            "nh60": col("nh60"),
            "nl60": col("nl60"),
            "limit_up": col("limit_up"),
            "limit_down": col("limit_down"),
            "lianban": col("lianban"),
            "max_boards": col("max_boards"),
            "promote_rate": col("promote_rate"),
            "broken_rate": col("broken_rate"),
            "broken_board": col("broken_board"),
        },
        "notes": s.get("notes"),
    }


def _index_close_ok(arr: list[Any] | None) -> bool:
    return bool(arr) and all(v is not None for v in arr[-22:])


# --------------------------------------------------------------------------- API
@router.get("/overview")
def overview(days: int = Query(250, ge=30, le=1000)) -> JSONResponse:
    try:
        return JSONResponse(_overview_payload(days))
    except Exception as e:  # noqa: BLE001
        return JSONResponse({"ok": False, "error": str(e)}, status_code=500)


@router.post("/rebuild")
def rebuild() -> JSONResponse:
    try:
        s = _series(force=True)
        return JSONResponse({"ok": True, "data_latest": s.get("data_latest"), "rows": len(s.get("rows") or []), "built_at": s.get("built_at")})
    except Exception as e:  # noqa: BLE001
        return JSONResponse({"ok": False, "error": str(e)}, status_code=500)


@router.get("/realtime")
def realtime(force: int = 0) -> JSONResponse:
    try:
        if force:
            with _LOCK:
                _LIVE_CACHE["ts"] = 0.0
                _LIVE_CACHE["data"] = None
        return JSONResponse(_live_breadth())
    except Exception as e:  # noqa: BLE001
        return JSONResponse({"ok": False, "error": str(e)}, status_code=500)


@router.get("/sectors")
def sectors(force: int = 0) -> JSONResponse:
    try:
        return JSONResponse(_sectors(force=bool(force)))
    except Exception as e:  # noqa: BLE001
        return JSONResponse({"ok": False, "error": str(e)}, status_code=500)


@router.get("/futures")
def futures(force: int = 0) -> JSONResponse:
    try:
        return JSONResponse(_futures(force=bool(force)))
    except Exception as e:  # noqa: BLE001
        return JSONResponse({"ok": False, "error": str(e), "items": []}, status_code=500)


def setup(registrar: BackendExtensionRegistrar) -> None:
    registrar.include_router(router)


def startup(context: ExtensionContext) -> None:
    global _DATA_DIR
    try:
        _DATA_DIR = Path(context.data_dir)
    except Exception:  # noqa: BLE001
        _DATA_DIR = None