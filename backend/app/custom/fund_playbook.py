"""场内基金盯盘 + 场外基金策略推荐扩展（TSP 后端源码扩展，自动发现加载）。

在 Tick Stock Panel 内新增「场内基金」页面所需的一组接口：
- GET  /api/custom/fund-playbook/exchange          场内基金观察池：实时行情 + 技术面 + 3 套卖出方案
- POST /api/custom/fund-playbook/exchange/add      添加/更新场内基金（代码 + 可选成本价）
- POST /api/custom/fund-playbook/exchange/remove   从观察池移除
- GET  /api/custom/fund-playbook/otc-strategies    场外基金策略推荐（结合当前六篮子持仓给出适配度）

说明：
- 场内行情/日K 复用基金工作台的 market_data（腾讯实时行情 + 东财/腾讯/新浪日K兜底）；
- 观察池存 <DATA_DIR>/fund_desk/exchange_watch.json；
- 所有价位与策略均为基于公开行情的机械规则参考，不构成投资建议，也不会自动写入策略库或自动调仓。
"""
from __future__ import annotations

import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Query, Request
from fastapi.responses import JSONResponse

from app.custom import fund_desk as FD
from app.custom import market_data as MD
from app.extensions import BACKEND_EXTENSION_API_VERSION, BackendExtensionRegistrar, ExtensionContext

EXTENSION_ID = "fund-playbook.workbench"
EXTENSION_API_VERSION = BACKEND_EXTENSION_API_VERSION

_WATCH_FILE = "exchange_watch.json"
_QUOTE_TTL_S = 20.0
_EXCHANGE_CACHE: dict[str, Any] = {"ts": 0.0, "data": None}
_OTC_CACHE: dict[str, Any] = {"ts": 0.0, "data": None}
_OTC_TTL_S = 60.0

# 默认场内观察池：覆盖六篮子（宽基 / 红利 / 黄金 / 美股 / 债 / 主题卫星），可自由增删
_DEFAULT_WATCH: list[dict[str, Any]] = [
    {"code": "510300", "basket": "宽基", "label": "沪深300ETF"},
    {"code": "510500", "basket": "宽基", "label": "中证500ETF"},
    {"code": "588000", "basket": "宽基", "label": "科创50ETF"},
    {"code": "159915", "basket": "宽基", "label": "创业板ETF"},
    {"code": "510880", "basket": "红利", "label": "红利ETF"},
    {"code": "515180", "basket": "红利", "label": "红利ETF易方达"},
    {"code": "518880", "basket": "黄金", "label": "黄金ETF"},
    {"code": "513100", "basket": "美股", "label": "纳指ETF"},
    {"code": "513500", "basket": "美股", "label": "标普500ETF"},
    {"code": "511010", "basket": "债/固收+", "label": "国债ETF"},
    {"code": "511360", "basket": "债/固收+", "label": "短融ETF"},
    {"code": "512480", "basket": "半导体设备", "label": "半导体ETF"},
    {"code": "512170", "basket": "卫星", "label": "医疗ETF"},
]


# --------------------------------------------------------------------------- helpers
def _now_str() -> str:
    return FD._now_str()


def _keyword_basket(name: str) -> str:
    n = name or ""
    if any(k in n for k in ("债", "短融", "国开", "政金", "信用")):
        return "债/固收+"
    if "红利" in n or "股息" in n:
        return "红利"
    if "黄金" in n or "金ETF" in n:
        return "黄金"
    if "纳指" in n or "纳斯达克" in n or "标普" in n or "道琼斯" in n or "中概" in n or "恒生" in n:
        return "美股"
    if any(k in n for k in ("半导体", "芯片", "设备", "材料")):
        return "半导体设备"
    if any(k in n for k in ("沪深300", "中证500", "中证1000", "中证2000", "上证50", "科创50", "科创100", "创业板", "A500", "宽基", "创业板50")):
        return "宽基"
    if any(k in n for k in ("医疗", "医药", "创新药", "军工", "证券", "酒", "消费", "新能源", "光伏", "机器人")):
        return "卫星"
    return "其他"


def _load_watch() -> list[dict[str, Any]]:
    data = FD._read(_WATCH_FILE, None)
    if not isinstance(data, dict) or not isinstance(data.get("items"), list):
        items = [
            {**it, "cost": None, "added_at": _now_str(), "builtin": True}
            for it in _DEFAULT_WATCH
        ]
        FD._write(_WATCH_FILE, {"items": items})
        return items
    return data["items"]


def _save_watch(items: list[dict[str, Any]]) -> None:
    FD._write(_WATCH_FILE, {"items": items})


def _r(v: Any, n: int = 3) -> float | None:
    if v is None:
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    if f != f or f in (float("inf"), float("-inf")):
        return None
    return round(f, n)


def _r3(v: float | None) -> float | None:
    """ETF 价位保留 3 位小数（最小变动价位 0.001）。"""
    return None if v is None else round(float(v), 3)


def _atr14(klines: list[dict[str, Any]]) -> float | None:
    bars = [k for k in klines if k.get("high") is not None and k.get("low") is not None and k.get("close") is not None]
    if len(bars) < 15:
        return None
    trs: list[float] = []
    for i in range(len(bars) - 14, len(bars)):
        h, l = float(bars[i]["high"]), float(bars[i]["low"])
        pc = float(bars[i - 1]["close"])
        trs.append(max(h - l, abs(h - pc), abs(l - pc)))
    return sum(trs) / len(trs) if trs else None


def _state_of(price: float, tech: dict[str, Any], rsi: float | None, pos20: float | None) -> dict[str, Any]:
    ma5, ma10, ma20, ma60 = tech.get("ma5"), tech.get("ma10"), tech.get("ma20"), tech.get("ma60")
    score = 0
    notes: list[str] = []
    if ma20:
        if price >= ma20:
            score += 1
            notes.append(f"站上 MA20（+{(price / ma20 - 1) * 100:.1f}%）")
        else:
            score -= 1
            notes.append(f"跌破 MA20（{(price / ma20 - 1) * 100:.1f}%）")
    if ma60:
        if price >= ma60:
            score += 1
            notes.append(f"站上 MA60（+{(price / ma60 - 1) * 100:.1f}%）")
        else:
            score -= 1
            notes.append(f"跌破 MA60（{(price / ma60 - 1) * 100:.1f}%）")
    if ma5 and ma10 and ma20:
        if ma5 > ma10 > ma20:
            score += 1
            notes.append("均线多头排列（MA5>MA10>MA20）")
        elif ma5 < ma10 < ma20:
            score -= 1
            notes.append("均线空头排列（MA5<MA10<MA20）")
    if ma20 and ma60 and ma20 > ma60:
        score += 1
    macd = tech.get("macd") or {}
    hist, prev = macd.get("hist"), macd.get("hist_prev")
    if hist is not None:
        if hist > 0:
            score += 1
            if prev is not None and prev <= 0:
                notes.append("MACD 刚翻红（金叉后）")
        else:
            score -= 1
            if prev is not None and prev >= 0:
                notes.append("MACD 刚翻绿（死叉后）")
    if rsi is not None:
        if rsi >= 80:
            notes.append(f"RSI14={rsi:.1f} 超买区")
            score -= 1
        elif rsi >= 70:
            notes.append(f"RSI14={rsi:.1f} 偏热")
        elif rsi <= 20:
            notes.append(f"RSI14={rsi:.1f} 超卖区")
            score += 1
        elif rsi <= 30:
            notes.append(f"RSI14={rsi:.1f} 偏冷")
    if pos20 is not None:
        if pos20 >= 80:
            pos_txt = "20日区间高位"
        elif pos20 >= 60:
            pos_txt = "20日中高位"
        elif pos20 >= 40:
            pos_txt = "20日中位"
        elif pos20 >= 20:
            pos_txt = "20日中低位"
        else:
            pos_txt = "20日区间低位"
    else:
        pos_txt = "—"
    if score >= 4:
        label, tone = "强势", "bull"
    elif score >= 2:
        label, tone = "偏强", "bull"
    elif score >= 0:
        label, tone = "震荡", "neutral"
    elif score >= -2:
        label, tone = "偏弱", "bear"
    else:
        label, tone = "弱势", "bear"
    return {"label": label, "tone": tone, "score": score, "notes": notes, "pos20_txt": pos_txt}


def _sell_plans(price: float, tech: dict[str, Any], atr: float | None, rsi: float | None) -> list[dict[str, Any]]:
    """三套卖出方案：分批止盈 / 移动止盈 / 破位防守。全部按收盘价机械触发，仅为参考。"""
    ma5, ma10, ma20, ma60 = tech.get("ma5"), tech.get("ma10"), tech.get("ma20"), tech.get("ma60")
    h20, h60 = tech.get("high20"), tech.get("high60")
    l20, l60 = tech.get("low20"), tech.get("low60")
    atr = atr or price * 0.015
    atr_pct = atr / price * 100 if price > 0 else 1.5

    # 方案一：分批止盈（左侧，到价就卖）
    # 低波动品种（债/短融 ETF）ATR 很小，给最小目标距离，避免止盈位贴着现价没有操作意义
    min_move = min(0.10, max(0.025, 1.2 * atr_pct / 100.0))
    t1 = max(h20 if (h20 and h20 >= price * 1.02) else price + 1.5 * atr, price * (1.0 + min_move))
    t2 = max(h60 if (h60 and h60 >= t1 * 1.03) else t1 + 1.5 * atr, t1 * (1.0 + min_move))
    # 避免 T1/T2 太远（超过 +25%/+40%）失去可操作性，给一个上限
    t1 = min(t1, price * 1.25)
    t2 = min(t2, price * 1.40)
    if t2 <= t1:
        t2 = t1 * (1.0 + min_move)
    supports_a = [x for x in (ma20, ma10, l20) if x and x < price * 0.975]
    defend_a = max(supports_a) if supports_a else price * (1.0 - min_move)
    plan_a = {
        "id": "batch_take_profit",
        "name": "方案一 · 分批止盈（到价就卖）",
        "fit": "适合：反弹到压力区 / 已经有浮盈，想落袋为安",
        "levels": [
            {"label": "第一止盈（卖 1/3~1/2）", "price": _r3(t1), "dist_pct": _r((t1 / price - 1) * 100, 1)},
            {"label": "第二止盈（再卖 1/3）", "price": _r3(t2), "dist_pct": _r((t2 / price - 1) * 100, 1)},
            {"label": "防守线（剩余收盘跌破清掉）", "price": _r3(defend_a), "dist_pct": _r((defend_a / price - 1) * 100, 1)},
        ],
        "action": "现价先不追高；到第一止盈位卖 1/3~1/2，到第二止盈位再卖 1/3；剩余仓位以收盘价跌破防守线为准清仓。",
        "risk": "若放量突破 60 日高点，第二止盈可能过早卖出，可保留 1/3 仓位改走方案二。",
    }

    # 方案二：移动止盈（右侧，趋势跟随）
    peak = max(x for x in (h20, h60, price) if x) if any((h20, h60)) else price
    trail_pct = min(10.0, max(3.0, round(1.5 * atr_pct, 1)))
    trail_line = peak * (1.0 - trail_pct / 100.0)
    if trail_line >= price:
        trail_state = "已从高点回撤超过阈值，收盘确认后先减半"
    else:
        trail_state = f"距移动止盈线还有 {(price / trail_line - 1) * 100:.1f}% 缓冲"
    clear_candidates = [x for x in (ma20, price - 2.0 * atr) if x and x < price * 0.985]
    clear_line = max(clear_candidates) if clear_candidates else price * 0.97
    plan_b = {
        "id": "trailing_take_profit",
        "name": "方案二 · 移动止盈（右侧跟随趋势）",
        "fit": "适合：主升浪 / 多头排列，想让它多跑一段",
        "levels": [
            {"label": f"移动止盈线（高点回撤 {trail_pct:.1f}%，卖 1/2）", "price": _r3(trail_line), "dist_pct": _r((trail_line / price - 1) * 100, 1)},
            {"label": "清仓线（收盘跌破 MA20 / 2×ATR）", "price": _r3(clear_line), "dist_pct": _r((clear_line / price - 1) * 100, 1)},
        ],
        "action": f"以近 20/60 日高点为峰值，回撤 {trail_pct:.1f}% 或收盘跌破 MA20 先卖一半，跌破清仓线全部卖出；{trail_state}。",
        "risk": "震荡市里回撤止盈容易被“洗”下车；缩量横盘时建议改回方案一。",
    }

    # 方案三：破位防守（止损）
    supports = [x for x in (l20, ma20, ma60, l60) if x and x < price * 0.985]
    if supports:
        base_support = max(supports)
        stop_line = base_support * 0.99
    else:
        stop_line = price * (1.0 - min(0.08, max(0.02, 2.2 * atr_pct / 100.0)))
    reb_candidates = [x for x in (ma20, ma10) if x and x > price * 1.01]
    rebound = min(reb_candidates) if reb_candidates else price * (1.0 + min(0.08, max(0.02, 1.5 * atr_pct / 100.0)))
    hard_stop = max(price * 0.92, stop_line * 0.97)
    plan_c = {
        "id": "breakdown_stop",
        "name": "方案三 · 破位防守（止损/减仓）",
        "fit": "适合：已跌破均线、趋势转弱，先控制回撤",
        "levels": [
            {"label": "防守止损线（收盘跌破清仓）", "price": _r3(stop_line), "dist_pct": _r((stop_line / price - 1) * 100, 1)},
            {"label": "反抽减仓参考（MA20/MA10 附近）", "price": _r3(rebound), "dist_pct": _r((rebound / price - 1) * 100, 1)},
            {"label": "硬止损（较现价 -8%）", "price": _r3(hard_stop), "dist_pct": -8.0},
        ],
        "action": "收盘跌破防守线全部卖出；若反抽到 MA20 附近站不上先减半；单只浮亏达到 -8% 无条件止损，不补仓摊薄。",
        "risk": "止损后可能卖在阶段低点；若缩量回踩支撑且未收盘跌破，先观察不急着执行。",
    }
    return [plan_a, plan_b, plan_c]


def _build_exchange_item(rec: dict[str, Any], quote: dict[str, Any] | None, held: dict[str, Any] | None) -> dict[str, Any]:
    code = str(rec.get("code") or "")
    name = (quote or {}).get("name") or (held or {}).get("name") or rec.get("label") or code
    price = (quote or {}).get("price")
    if price is None and held:
        price = held.get("price")
    item: dict[str, Any] = {
        "code": code,
        "symbol": FD._exchange_symbol(code),
        "name": name,
        "basket": rec.get("basket") or _keyword_basket(name),
        "label": rec.get("label") or "",
        "price": _r(price, 3),
        "pct": _r((quote or {}).get("pct"), 2),
        "change": _r((quote or {}).get("change"), 3),
        "amount_wan": _r((quote or {}).get("amount_wan"), 1),
        "turnover": _r((quote or {}).get("turnover"), 2),
        "quote_time": (quote or {}).get("raw_time") or (quote or {}).get("time"),
        "cost": None,
        "shares": 0.0,
        "in_fund_desk": bool(held),
        "pnl_pct": None,
        "market_value": None,
        "tech": None,
        "state": None,
        "plans": [],
        "error": None,
    }
    cost = FD._to_float(rec.get("cost"))
    shares = 0.0
    if held:
        shares = float(held.get("shares") or 0.0)
        if cost is None:
            cost = FD._to_float(held.get("cost"))
    if cost and cost > 0:
        item["cost"] = round(cost, 4)
        if price:
            item["pnl_pct"] = _r((price / cost - 1.0) * 100.0, 2)
        if shares > 0 and price:
            item["market_value"] = round(shares * price, 2)
    item["shares"] = shares

    if not price:
        item["error"] = "取不到实时行情"
        return item
    try:
        k = MD.fetch_kline(code, 140, 1)
        klines = k.get("klines") or []
        tech = FD.compute_tech(klines)
        atr = _atr14(klines)
        if not tech:
            item["error"] = "日K不足 30 根，无法生成卖出方案"
            return item
        last_price = float(tech.get("last") or price)
        rsi = tech.get("rsi14")
        pos20 = tech.get("pos20_pct")
        state = _state_of(last_price, tech, rsi, pos20)
        item["tech"] = {
            "as_of": tech.get("as_of"),
            "last": _r(last_price, 4),
            "ma5": _r(tech.get("ma5"), 3),
            "ma10": _r(tech.get("ma10"), 3),
            "ma20": _r(tech.get("ma20"), 3),
            "ma60": _r(tech.get("ma60"), 3),
            "ma_align": tech.get("ma_align"),
            "rsi14": rsi,
            "atr14": _r(atr, 4),
            "atr_pct": _r((atr / last_price * 100.0) if atr and last_price else None, 2),
            "pos20_pct": pos20,
            "high20": _r(tech.get("high20"), 3),
            "low20": _r(tech.get("low20"), 3),
            "high60": _r(tech.get("high60"), 3),
            "low60": _r(tech.get("low60"), 3),
            "ret20": tech.get("ret20"),
            "ret60": tech.get("ret60"),
            "macd": tech.get("macd"),
        }
        item["state"] = state
        item["plans"] = _sell_plans(last_price, tech, atr, rsi)
        # 提醒：现价贴第一止盈 / 贴防守位
        try:
            lv = item["plans"][0]["levels"]
            t1, defend = lv[0]["price"], lv[2]["price"]
            if t1 and last_price >= t1 * 0.985:
                item["alert"] = f"接近/达到第一止盈位 {t1:.3f}，可按方案一执行"
            elif defend and last_price <= defend * 1.015:
                item["alert"] = f"接近防守位 {defend:.3f}，注意按方案三控制回撤"
        except Exception:  # noqa: BLE001
            pass
    except Exception as e:  # noqa: BLE001
        item["error"] = f"日K/指标生成失败: {str(e)[:80]}"
    return item


def _exchange_payload(force: bool = False) -> dict[str, Any]:
    now = time.time()
    if not force and _EXCHANGE_CACHE["data"] is not None and now - _EXCHANGE_CACHE["ts"] < _QUOTE_TTL_S:
        return _EXCHANGE_CACHE["data"]
    watch = _load_watch()
    held_map: dict[str, dict[str, Any]] = {}
    try:
        for f in FD._funds():
            if f.get("category") == "etf" or FD._is_exchange_traded(str(f.get("code") or "")):
                if re_full6(f.get("code")):
                    held_map[str(f["code"])] = f
    except Exception:  # noqa: BLE001
        held_map = {}
    codes = [str(it.get("code")) for it in watch if re_full6(it.get("code"))]
    extra = [c for c in held_map if c not in codes]
    all_recs = list(watch) + [{"code": c, "basket": None, "cost": None, "label": "基金工作台自选"} for c in extra]
    syms = [s for it in all_recs if (s := FD._exchange_symbol(str(it.get("code"))))]
    quotes: dict[str, Any] = {}
    quote_err = None
    try:
        quotes = FD.fetch_quotes(list(dict.fromkeys(syms)))
    except Exception as e:  # noqa: BLE001
        quote_err = f"实时行情获取失败: {str(e)[:80]}"

    def work(it: dict[str, Any]) -> dict[str, Any]:
        code = str(it.get("code"))
        sym = FD._exchange_symbol(code)
        q = quotes.get(sym) if sym else None
        return _build_exchange_item(it, q, held_map.get(code))

    with ThreadPoolExecutor(max_workers=6) as ex:
        items = list(ex.map(work, all_recs))
    # 排序：有持仓/有成本的在前，其后按篮子、代码
    items.sort(key=lambda x: (0 if x.get("in_fund_desk") else (1 if x.get("cost") else 2), x.get("basket") or "zz", x.get("code") or ""))
    data = {
        "ok": True,
        "generated_at": _now_str(),
        "source": "腾讯实时行情 + 东财/腾讯/新浪日K",
        "quote_error": quote_err,
        "count": len(items),
        "items": items,
        "disclaimer": "卖出方案为基于均线/ATR/区间高低点的机械规则参考，不是投资建议，也不代表必然成交；场内 ETF 按实时成交价、T+1 交收，注意折溢价与流动性，操作前请自行确认。",
    }
    _EXCHANGE_CACHE.update({"ts": now, "data": data})
    return data


def re_full6(v: Any) -> bool:
    s = str(v or "").strip()
    return len(s) == 6 and s.isdigit()


# --------------------------------------------------------------------------- otc strategies
def _otc_strategies_payload(force: bool = False) -> dict[str, Any]:
    now = time.time()
    if not force and _OTC_CACHE["data"] is not None and now - _OTC_CACHE["ts"] < _OTC_TTL_S:
        return _OTC_CACHE["data"]

    enrich: dict[str, Any] = {}
    try:
        enrich = FD.enrich_funds()
    except Exception:  # noqa: BLE001
        enrich = {}
    baskets = enrich.get("baskets") or []
    summary = enrich.get("summary") or {}
    funds = enrich.get("funds") or []
    basket_map = {b.get("group"): b for b in baskets}
    otc_count = sum(1 for f in funds if f.get("category") != "etf")

    def ctx(group: str) -> dict[str, Any]:
        b = basket_map.get(group) or {}
        return {
            "group": group,
            "actual_pct": b.get("actual_pct"),
            "target_pct": b.get("target_pct"),
            "diff_pt": b.get("diff_pt"),
            "amount": b.get("amount"),
        }

    def fit_text(group: str) -> tuple[str, str]:
        b = basket_map.get(group)
        if not b:
            return ("可选", "当前篮子表暂无该档数据，仅作策略介绍")
        act, tgt, diff = b.get("actual_pct"), b.get("target_pct"), b.get("diff_pt")
        if act is None:
            return ("可选", "该档暂无持仓占比数据")
        if diff is not None and abs(diff) <= 3:
            return ("当前持仓已在用 · 均衡", f"当前 {act:.1f}% / 目标 {tgt if tgt is not None else '—'}%，偏离 {diff:+.1f}pt，在均衡区间内")
        if diff is not None and diff < -3:
            return ("适合当前持仓 · 低配", f"当前 {act:.1f}% / 目标 {tgt if tgt is not None else '—'}%，低配 {abs(diff):.1f}pt，新增资金可优先补这一档")
        if diff is not None and diff > 3:
            return ("谨慎 · 当前超配", f"当前 {act:.1f}% / 目标 {tgt if tgt is not None else '—'}%，超配 {diff:.1f}pt，先不再加、等再平衡减回")
        return ("可选", f"当前 {act:.1f}%")

    def combined_fit(groups: list[str]) -> tuple[str, str]:
        fits = [fit_text(g) for g in groups]
        details = []
        for g, (_, d) in zip(groups, fits):
            details.append(f"{g}：{d}")
        labels = [f[0] for f in fits]
        if any(l.startswith("适合当前持仓") for l in labels):
            label = "适合当前持仓 · 低配"
        elif all(l.startswith("当前持仓已在用") for l in labels):
            label = "当前持仓已在用 · 均衡"
        elif any(l.startswith("谨慎") for l in labels):
            label = "谨慎 · 部分超配"
        else:
            label = labels[0] if labels else "可选"
        return label, "；".join(details)

    strategies: list[dict[str, Any]] = []

    # 1. 六篮子目标配置 + 阈值再平衡
    fit, why = fit_text("债/固收+")
    strategies.append({
        "id": "basket-rebalance",
        "name": "六篮子目标配置 + 阈值再平衡",
        "category": "组合框架",
        "tag": "首选 · 核心框架",
        "baskets": ["全部六档"],
        "horizon": "长期（1 年以上）",
        "risk": "低~中",
        "fit": "当前持仓已在用",
        "fit_detail": "基金工作台的自选已按六篮子归集，目标占比可直接沿用，关键是纪律化再平衡",
        "idea": "用「目标占比 + 偏离阈值」代替主观择时：每季度检查一次，任一大类偏离目标超过 ±3pt 就再平衡；平时用新增资金和分红优先补低配档，少做赎回。",
        "rules": [
            "目标占比：债/固收+ 31.8% · 红利 22.7% · 黄金 13.6% · 美股 13.6% · 宽基 9.1% · 卫星 9.1%",
            "触发条件：单档偏离 ±3pt 以上，或每季度固定复盘一次",
            "优先顺序：新增资金 / 分红 → 补低配；减超配优先用满 7 天的份额，避开 1.5% 惩罚性赎回费",
            "观察仓单列，不参与目标偏离",
        ],
        "params": {"检查频率": "每季度或 ±3pt 触发", "再平衡阈值": "±3pt", "单档上限": "不超过目标 +5pt"},
        "caveat": "再平衡会产生申赎费用与 T+1/T+2 确认时滞；大幅上涨时纪律性减仓可能少赚。",
        "context": [ctx("债/固收+"), ctx("红利"), ctx("黄金"), ctx("美股"), ctx("宽基"), ctx("半导体设备")],
    })

    # 2. 债基底仓 + 持有票息
    fit, why = fit_text("债/固收+")
    strategies.append({
        "id": "bond-core",
        "name": "债基底仓：短债/中长债 + 持票息",
        "category": "底仓",
        "tag": "核心 · 压舱石",
        "baskets": ["债/固收+"],
        "horizon": "6 个月以上",
        "risk": "低",
        "fit": fit,
        "fit_detail": why,
        "idea": "把债/固收+ 当现金管理和底仓，用票息而不是交易价差赚钱；按资金期限分两层：随取随用的放短债/货基，6 个月以上的放中长债/固收+。",
        "rules": [
            "短钱（3 个月内可能用）→ 货币/短债 C 类；长钱（6 个月以上）→ 中长债/固收+ A 类或 C 类",
            "单只债基不超过固收档的 40%，分散不同基金公司/久期",
            "不追爆款网红债基；规模短期暴增、单一持仓集中度高的谨慎",
            "持有不满 7 天通常收 1.5% 惩罚性赎回费，不做短线",
        ],
        "params": {"底仓目标": "31.8%", "单只上限": "固收档的 40%", "复盘频率": "每月看一次回撤"},
        "caveat": "债基也会回撤：中长债遇利率上行或信用事件可跌 1%~3%；固收+ 含权益仓，波动大于纯债。",
        "context": [ctx("债/固收+")],
    })

    # 3. 宽基/红利 估值定投
    fit_bd, why_bd = combined_fit(["红利", "宽基"])
    strategies.append({
        "id": "broad-dividend-dca",
        "name": "宽基 / 红利：估值定投 + 分批止盈",
        "category": "权益核心",
        "tag": "推荐 · 适合定投",
        "baskets": ["宽基", "红利"],
        "horizon": "1~3 年",
        "risk": "中",
        "fit": fit_bd,
        "fit_detail": why_bd,
        "idea": "宽基和红利用「定投 + 估值分位调节」应对波动：低估多买、高估少买；盈利后按目标收益率分批止盈，不猜顶。",
        "rules": [
            "频率：每月固定一天定投（如每月 10 日），15:00 前提交按当日净值确认",
            "估值调节（参考指数 PE/PB 历史分位）：<30% 买 1.5 倍；30%~70% 买 1 倍；>70% 买 0.5 倍或暂停",
            "止盈：累计收益 +20% 卖 1/3，+30% 再卖 1/3；或采用「最高点回撤 10%」移动止盈",
            "红利优先选红利再投资（长期复利），需要现金流再改现金分红",
        ],
        "params": {"定投频率": "每月", "低估/正常/高估倍数": "1.5x / 1x / 0.5x", "止盈档": "+20% / +30% 分两批", "回撤止盈": "高点回撤 10%"},
        "caveat": "定投不保证盈利，权益基金回撤 20%~40% 属正常范围；估值分位需自行参考指数数据，不构成买卖指令。",
        "context": [ctx("宽基"), ctx("红利")],
    })

    # 4. 黄金 / 美股 QDII 分批配置
    fit_gu, why_gu = combined_fit(["黄金", "美股"])
    strategies.append({
        "id": "gold-qdii-allocation",
        "name": "黄金 / 美股 QDII：分批建仓 + 再平衡",
        "category": "资产配置",
        "tag": "推荐 · 分散风险",
        "baskets": ["黄金", "美股"],
        "horizon": "1 年以上",
        "risk": "中",
        "fit": fit_gu,
        "fit_detail": why_gu,
        "idea": "黄金和美股是组合的分散器，不追涨：用月定投或逢回调分批买，涨到目标占比上限就再平衡回其他档。",
        "rules": [
            "QDII 场外基金 15:00 前提交按当日（美股当晚）净值确认，一般 T+2 确认份额、赎回到账较慢（T+5~T+10 常见）",
            "QDII 额度紧张会限购，单日限额下可拆到多日定投；优先选场内 ETF 替代注意溢价",
            "黄金：目标 13.6%，单次回调 -5% 可加一笔定投；不追高溢价",
            "美股：目标 13.6%，月定投为主；遇人民币快速升值会侵蚀 QDII 收益，留意汇率",
        ],
        "params": {"目标占比": "黄金 13.6% / 美股 13.6%", "建仓方式": "月定投或回调 -5% 加一笔", "再平衡": "偏离 ±3pt"},
        "caveat": "QDII 有额度限制、汇率风险和较长到账周期；黄金长期不产生现金流，仅作配置。",
        "context": [ctx("黄金"), ctx("美股")],
    })

    # 5. 卫星主题仓：右侧止盈止损
    fit_s, why_s = fit_text("卫星")
    strategies.append({
        "id": "satellite-stop",
        "name": "主题卫星仓：小仓位 + 止盈止损纪律",
        "category": "卫星仓",
        "tag": "可选 · 高波动",
        "baskets": ["半导体设备", "卫星"],
        "horizon": "3~12 个月",
        "risk": "高",
        "fit": fit_s,
        "fit_detail": f"{why_s}（半导体设备归在卫星档）",
        "idea": "半导体设备、创新药等主题波动大，只适合小仓位做卫星：进场前先定好止损和止盈，不补仓摊薄、不长期死拿。",
        "rules": [
            "单一主题不超过总资产 10%（对应六篮子里的卫星档约 9.1%）",
            "分批进场：首笔 1/2，回调不破 MA20 再加 1/4~1/2",
            "止盈：浮盈 +20% 卖 1/3，+30% 再卖 1/3；或跌破 MA20 减半",
            "止损：单只浮亏 -10% 或收盘跌破 MA60 无条件减仓/清仓，不补仓摊薄",
        ],
        "params": {"仓位上限": "约 10%", "止盈": "+20% / +30% 分两批", "止损": "-10% 或跌破 MA60"},
        "caveat": "主题基金波动远高于宽基，可能长期回撤 30%~50%；以上仅为纪律模板，不构成买卖建议。",
        "context": [ctx("半导体设备"), ctx("卫星")],
    })

    # 6. 避坑：场外网格/波段
    strategies.append({
        "id": "otc-not-for-grid",
        "name": "避坑：场外基金不适合做网格 / 高频波段",
        "category": "避坑提示",
        "tag": "不推荐 · 场外勿用",
        "baskets": ["—"],
        "horizon": "—",
        "risk": "—",
        "fit": "不推荐用于场外",
        "fit_detail": "场外按未知价申赎、T+1 确认、持有 <7 天赎回费 1.5%，做网格成本高且成交价不可控",
        "idea": "想网格/做 T 请改用场内 ETF（实时成交、佣金低、无 1.5% 惩罚性赎回费）；场外基金更适合定投、再平衡和长期持有。",
        "rules": [
            "场外：T 日 15:00 前提交按 T 日净值，之后按下一交易日净值；确认 T+1，到账 T+1~T+4（QDII 更久）",
            "场外短期赎回（<7 天）普遍收 1.5% 惩罚性赎回费，网格来回很快把收益吃光",
            "场内 ETF：注意溢价率（QDII/跨境 ETF 高溢价别追）、流动性（日成交额太小的不碰）",
            "份额选择：预计持有 >1 年选 A 类，3~12 个月选 C 类（无申购费但有销售服务费）",
        ],
        "params": {"场外赎回到账": "股票/混合 T+1~T+3，QDII 约 T+5~T+10", "场内替代": "同类 ETF"},
        "caveat": "场内 ETF 也有波动、折溢价和流动性风险，T+1 交收（部分跨境/债券 ETF 规则不同）。",
        "context": [],
    })

    data = {
        "ok": True,
        "generated_at": _now_str(),
        "summary": {
            "fund_count": summary.get("count"),
            "otc_count": otc_count,
            "total_assets": summary.get("total_assets"),
            "invested_pct": summary.get("invested_pct"),
            "cash_pct": summary.get("cash_pct"),
        },
        "baskets": baskets,
        "strategies": strategies,
        "tips": [
            "场外基金 15:00 截止：15:00 前按当日净值，15:00 后顺延到下一交易日。",
            "A 类与 C 类：长期持有选 A 类（前端申购费打折后更低），中短期选 C 类（按日计提销售服务费）。",
            "持有不满 7 天通常有 1.5% 惩罚性赎回费，调仓前先看持有天数。",
            "以上仅为策略思路介绍与机械规则模板，不构成投资建议，也不会自动写入「我的策略」或自动调仓。",
        ],
        "disclaimer": "策略推荐仅基于公开信息与当前六篮子占比做规则化匹配，不构成投资建议；基金有风险，投资需谨慎。",
    }
    _OTC_CACHE.update({"ts": now, "data": data})
    return data


# --------------------------------------------------------------------------- extension
def setup(registrar: BackendExtensionRegistrar) -> None:
    router = APIRouter(prefix="/api/custom/fund-playbook", tags=["custom-fund-playbook"])

    @router.get("/exchange")
    def exchange(force: int = 0) -> JSONResponse:
        try:
            return JSONResponse(_exchange_payload(force=bool(force)))
        except Exception as e:  # noqa: BLE001
            return JSONResponse({"ok": False, "error": f"场内基金数据生成失败: {str(e)[:120]}"}, status_code=500)

    @router.post("/exchange/add")
    async def exchange_add(request: Request) -> JSONResponse:
        try:
            body = await request.json()
        except Exception:  # noqa: BLE001
            body = {}
        code = str(body.get("code") or "").strip()
        if not re_full6(code) or not FD._is_exchange_traded(code):
            return JSONResponse({"ok": False, "error": "请输入 6 位场内 ETF/LOF 代码（如 510300、515180、159915）"}, status_code=400)
        cost_raw = body.get("cost")
        cost = FD._to_float(cost_raw) if cost_raw not in (None, "") else None
        if cost is not None and cost <= 0:
            return JSONResponse({"ok": False, "error": "成本价必须大于 0"}, status_code=400)
        q = FD._quote_etf(code)
        if not q:
            return JSONResponse({"ok": False, "error": "场内代码无效或取不到行情（需为可交易的 ETF/LOF）"}, status_code=400)
        name = q.get("name") or code
        basket = str(body.get("basket") or "").strip() or _keyword_basket(name)
        with FD.LOCK:
            items = _load_watch()
            cur = next((x for x in items if str(x.get("code")) == code), None)
            if cur:
                cur["label"] = name
                cur["basket"] = basket
                if cost_raw not in (None, ""):
                    cur["cost"] = round(float(cost), 4)
                elif body.get("clear_cost"):
                    cur["cost"] = None
                action = "updated"
            else:
                items.append({"code": code, "label": name, "basket": basket, "cost": round(float(cost), 4) if cost else None, "added_at": _now_str()})
                action = "added"
            _save_watch(items)
        _EXCHANGE_CACHE.update({"ts": 0.0, "data": None})
        return JSONResponse({"ok": True, "action": action, "code": code, "name": name})

    @router.post("/exchange/remove")
    async def exchange_remove(request: Request) -> JSONResponse:
        try:
            body = await request.json()
        except Exception:  # noqa: BLE001
            body = {}
        code = str(body.get("code") or "").strip()
        with FD.LOCK:
            items = _load_watch()
            left = [x for x in items if str(x.get("code")) != code]
            if len(left) == len(items):
                return JSONResponse({"ok": False, "error": "观察池里没有这个代码"}, status_code=404)
            _save_watch(left)
        _EXCHANGE_CACHE.update({"ts": 0.0, "data": None})
        return JSONResponse({"ok": True, "code": code})

    @router.get("/otc-strategies")
    def otc_strategies(force: int = 0) -> JSONResponse:
        try:
            return JSONResponse(_otc_strategies_payload(force=bool(force)))
        except Exception as e:  # noqa: BLE001
            return JSONResponse({"ok": False, "error": f"策略推荐生成失败: {str(e)[:120]}"}, status_code=500)

    registrar.include_router(router)


def startup(context: ExtensionContext) -> None:
    try:
        # 复用基金工作台的数据根目录，首次加载即在 <DATA_DIR>/fund_desk 下初始化观察池
        FD._DATA_DIR = Path(context.data_dir)
        _load_watch()
    except Exception:  # noqa: BLE001
        pass