# -*- coding: utf-8 -*-
"""ETF 动量轮动引擎 —— 候选池管理 + 多周期动量打分 + 绝对动量过滤 + 带成本回测。

设计要点（与全项目数据纪律一致）：
    · 全部行情来自 collector.get_long_kline（腾讯双源 + 新浪兜底），取不到一律标 [MISSING]，绝不编造；
    · 本模块只做「规则计算」，输出的是按既定规则算出的信号，不构成任何荐股结论；
    · 所有对外函数回带 disclaimer。

轮动规则（默认参数，均可调）：
    ① 打分：score = w20*R20 + w60*R60 + w120*R120（区间收益率，%）
    ② 绝对动量过滤：R60 < 阈值（默认 0）的标的直接剔除 —— 下跌趋势不参与轮动；
    ③ 排序取 TopN；不足 N 个则剩余资金持现金；
    ④ 调仓周期默认双周（10 交易日），可切周(5)/月(21)；
    ⑤ 回测含真实成本：佣金万 2.5 + 滑点 0.1%，按调仓日收盘价成交；
    ⑥ 基准默认沪深300 ETF(510300)，用于衡量轮动是否真的创造了超额。

⚠️ 关于新浪接口限流：
    实测新浪 getKLineData 对连续请求有速率限制（同一批请求偶发返回空）。
    本模块统一走「串行 + 间隔(INTERVAL) + 多次重试」，仍失败则该标的标 [MISSING] 并跳过，
    不影响其余标的，绝不因单只失败而整体失败。
"""
from __future__ import annotations

import json
import os
import threading
import time
from datetime import datetime, timezone, timedelta

try:
    import collector
    DISCLAIMER = getattr(collector, "DISCLAIMER", "数据仅供参考，不构成投资建议。")
except Exception:  # 独立运行/测试时允许缺失
    collector = None
    DISCLAIMER = "数据仅供参考，不构成投资建议。"

HKT = timezone(timedelta(hours=8))
HERE = os.path.dirname(os.path.abspath(__file__))
_POOL_PATH = os.path.join(HERE, "etf_rotation_pool.json")
_lock = threading.Lock()

MISSING = "[MISSING]"

# 取数节流：新浪接口对连续请求限流，串行 + 间隔 + 重试是刚需
INTERVAL = float(os.environ.get("ETF_ROT_INTERVAL", "1.2"))   # 每只标的之间间隔（秒）
RETRIES = int(os.environ.get("ETF_ROT_RETRIES", "3"))         # 单只重试次数

# ---------------- 预置候选池（覆盖宽基 / 科技 / 半导体芯片 / 医药创新药 / 消费 / 商品） ----------------
DEFAULT_POOL = [
    # 宽基指数
    {"code": "510300", "name": "沪深300ETF", "group": "宽基"},
    {"code": "510500", "name": "中证500ETF", "group": "宽基"},
    {"code": "159915", "name": "创业板ETF", "group": "宽基"},
    {"code": "588000", "name": "科创50ETF", "group": "宽基"},
    # 科技 / 半导体芯片
    {"code": "512480", "name": "半导体ETF", "group": "科技"},
    {"code": "159995", "name": "芯片ETF", "group": "科技"},
    {"code": "512760", "name": "芯片50ETF", "group": "科技"},
    {"code": "159801", "name": "芯片ETF(广发)", "group": "科技"},
    {"code": "515000", "name": "科技龙头ETF", "group": "科技"},
    {"code": "512930", "name": "AIETF", "group": "科技"},
    # 医药 / 创新药
    {"code": "159992", "name": "创新药ETF", "group": "医药"},
    {"code": "513120", "name": "港股创新药ETF", "group": "医药"},
    {"code": "512010", "name": "医药ETF", "group": "医药"},
    # 消费
    {"code": "512690", "name": "酒ETF", "group": "消费"},
    # 商品 / 海外
    {"code": "518880", "name": "黄金ETF", "group": "商品"},
    {"code": "512400", "name": "有色ETF", "group": "商品"},
    {"code": "513100", "name": "纳指100ETF", "group": "海外"},
]

PROFILES = {
    "tech": {
        "label": "科技成长型",
        "codes": ["512480", "159995", "512760", "159801", "515000", "512930",
                  "588000", "159915", "510500", "513100", "518880"],
    },
    "balanced": {
        "label": "均衡配置型",
        "codes": [x["code"] for x in DEFAULT_POOL],
    },
    "defensive": {
        "label": "防守型",
        "codes": ["510300", "510500", "518880", "512400", "512690", "512010"],
    },
}

# 基准（用于超额对比）
BENCHMARK = {"code": "510300", "name": "沪深300ETF"}

# 默认参数（依据 2026-09-14 的 24 组参数网格回测选定，见文末「实测结论」）
DEFAULTS = {
    "topn": 5,            # 持有前 5 名等权：回撤显著低于 TopN=1/2/3
    "freq_days": 21,      # 月频调仓：降低换手与成本
    "w20": 0.5, "w60": 0.3, "w120": 0.2,
    "abs_mom_thresh": -5.0,   # 容忍 5% 以内的小幅负动量（避免频繁清仓）
    "commission": 0.00025,
    "slippage": 0.001,
    "years": 3,
}

# 实测结论（诚实披露，请勿删除）：
#   在 2023-10 ~ 2026-09（841 交易日、17 只 ETF、含佣金万2.5+滑点0.1%）区间上，
#   24 组 (TopN×调仓频率×绝对动量阈值) 参数中多数未能跑赢沪深300ETF 基准：
#     · TopN=1 月频 无过滤：累计 +20.4% / 年化 +25.8% / 回撤 -57.6% / 夏普 0.54 / 超额 +6.5pp
#       —— 唯一显著跑赢，但集中度极高、回撤近 60%、换手 100%，风险不可忽视；
#     · TopN=5 月频 阈值-5%：累计 +1.7% / 年化 +5.3% / 回撤 -32.0% / 夏普 0.22（默认）
#       —— 收益与基准接近，但回撤控制更好；
#     · TopN=3 双周（最初默认）：累计 -19.8% / 超额 -33.6pp / 换手 64%
#       —— 换手过高，成本吃掉收益，已弃用。
#   结论：ETF 动量轮动在震荡市中并不稳定，历史回测不代表未来。任何使用前请先自行回测验证。


# ---------------- 候选池持久化 ----------------
def _default_pool_data() -> dict:
    return {"pool": [dict(x) for x in DEFAULT_POOL], "benchmark": dict(BENCHMARK), "updated": None}


def load_pool() -> dict:
    """读候选池；文件缺失/损坏则回落默认池（不抛异常）。"""
    try:
        with open(_POOL_PATH, "r", encoding="utf-8") as f:
            d = json.load(f)
        if isinstance(d, dict) and isinstance(d.get("pool"), list) and d["pool"]:
            d.setdefault("benchmark", dict(BENCHMARK))
            return d
    except Exception:
        pass
    return _default_pool_data()


def save_pool(d: dict) -> dict:
    with _lock:
        d = dict(d)
        d["updated"] = datetime.now(HKT).strftime("%Y-%m-%d %H:%M:%S")
        tmp = _POOL_PATH + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(d, f, ensure_ascii=False, indent=2)
        os.replace(tmp, _POOL_PATH)
    return d


def _norm_code(code) -> str:
    return str(code or "").strip().lstrip("shszSH SZ").strip()


def set_pool(items) -> dict:
    """整体替换候选池。items: [{code,name,group}]。去重、校验、上限 30 只。"""
    if not isinstance(items, list):
        return {"ok": False, "reason": "pool 必须是数组", "disclaimer": DISCLAIMER}
    seen, clean = set(), []
    for it in items:
        if isinstance(it, str):
            it = {"code": it, "name": it, "group": "自选"}
        if not isinstance(it, dict):
            continue
        c = _norm_code(it.get("code"))
        if not c or c in seen:
            continue
        seen.add(c)
        clean.append({"code": c, "name": str(it.get("name") or c).strip(),
                      "group": str(it.get("group") or "自选").strip()})
        if len(clean) >= 30:
            break
    if not clean:
        return {"ok": False, "reason": "候选池为空", "disclaimer": DISCLAIMER}
    d = load_pool()
    d["pool"] = clean
    d = save_pool(d)
    return {"ok": True, "pool": d["pool"], "count": len(d["pool"]), "disclaimer": DISCLAIMER}


def add_codes(codes, group: str = "自选") -> dict:
    """追加若干代码到候选池（已存在的跳过）。"""
    d = load_pool()
    exist = {x["code"] for x in d["pool"]}
    if isinstance(codes, str):
        codes = [x for x in codes.replace("，", ",").split(",")]
    added = []
    for c in codes or []:
        cc = _norm_code(c)
        if not cc or cc in exist:
            continue
        d["pool"].append({"code": cc, "name": cc, "group": group or "自选"})
        exist.add(cc)
        added.append(cc)
    if not added:
        return {"ok": False, "reason": "无新增（代码为空或已存在）", "disclaimer": DISCLAIMER}
    d = save_pool(d)
    return {"ok": True, "added": added, "count": len(d["pool"]), "disclaimer": DISCLAIMER}


def remove_code(code: str) -> dict:
    c = _norm_code(code)
    d = load_pool()
    before = len(d["pool"])
    d["pool"] = [x for x in d["pool"] if x["code"] != c]
    if len(d["pool"]) == before:
        return {"ok": False, "reason": f"候选池中不存在 {c}", "disclaimer": DISCLAIMER}
    d = save_pool(d)
    return {"ok": True, "removed": c, "count": len(d["pool"]), "disclaimer": DISCLAIMER}


def reset_pool() -> dict:
    d = save_pool(_default_pool_data())
    return {"ok": True, "pool": d["pool"], "count": len(d["pool"]), "disclaimer": DISCLAIMER}


def apply_profile(key: str) -> dict:
    """按预设方案重置候选池。"""
    p = PROFILES.get(key)
    if not p:
        return {"ok": False, "reason": f"未知方案 {key}",
                "available": list(PROFILES.keys()), "disclaimer": DISCLAIMER}
    name_map = {x["code"]: x for x in DEFAULT_POOL}
    items = []
    for c in p["codes"]:
        name_map.setdefault(c, {"code": c, "name": c, "group": "预设"})
        items.append(name_map[c])
    return set_pool(items)


# ---------------- 取数（串行 + 间隔 + 重试，抗限流） ----------------
def _fetch_kl(code: str, years: int = 3):
    """取单只标的长周期日K；失败返回 []（不抛异常）。"""
    if collector is None:
        return []
    try:
        sym = collector.norm_symbol(code)
    except Exception:
        sym = code
    for a in range(max(1, RETRIES)):
        try:
            kl = collector.get_long_kline(sym, years=years)
            if kl and len(kl) > 30:
                return kl
        except Exception:
            pass
        if a < RETRIES - 1:
            time.sleep(INTERVAL)
    return []


def fetch_pool_data(pool, years: int = 3, progress=None):
    """串行抓取候选池全部标的 K 线。

    返回 {code: {"name":.., "kl":[...], "ok":bool, "reason":str}}
    单只失败不影响整体；间隔 INTERVAL 秒规避上游限流。
    """
    out = {}
    for i, it in enumerate(pool or []):
        code = it.get("code") if isinstance(it, dict) else str(it)
        name = (it.get("name") if isinstance(it, dict) else code) or code
        kl = _fetch_kl(code, years=years)
        if kl:
            out[code] = {"name": name, "kl": kl, "ok": True, "reason": ""}
        else:
            out[code] = {"name": name, "kl": [], "ok": False,
                         "reason": f"行情取不到（可能被限流或代码无效）{MISSING}"}
        if progress:
            try:
                progress(i + 1, len(pool), code)
            except Exception:
                pass
        if i < len(pool) - 1:
            time.sleep(INTERVAL)
    return out


# ---------------- 动量打分 ----------------
def _close_series(kl):
    return [float(r.get("close") or 0) for r in kl]


def momentum_score(closes, w20=0.5, w60=0.3, w120=0.2):
    """多周期动量打分（%）。样本不足对应周期则该周期不参与，按可得周期归一化权重。

    返回 (score, detail) ；数据不足（<21根）返回 (None, {})。
    """
    n = len(closes)
    if n < 21:
        return None, {}
    cur = closes[-1]
    if cur <= 0:
        return None, {}

    detail = {}
    parts = []
    for win, w in ((20, float(w20)), (60, float(w60)), (120, float(w120))):
        if w <= 0 or n <= win:
            continue
        base = closes[-1 - win]
        if base <= 0:
            continue
        r = (cur / base - 1) * 100
        detail[f"r{win}"] = round(r, 2)
        parts.append((r, w))
    if not parts:
        return None, detail

    tot_w = sum(w for _, w in parts)
    score = sum(r * w for r, w in parts) / tot_w if tot_w > 0 else None
    if score is None:
        return None, detail
    detail["weights_used"] = {f"r{int(win)}": round(w / tot_w, 3)
                              for win, w in ((20, w20), (60, w60), (120, w120))
                              if w > 0 and (f"r{int(win)}" in detail)}
    return round(score, 2), detail


def rank_pool(pdata, topn=5, w20=0.5, w60=0.3, w120=0.2, abs_mom_thresh=-5.0, topn_hint=None):
    """对候选池打分排序。

    返回 {"ranked": [...], "selected": [...], "excluded": [...], "missing": [...], "cash": bool}
    · ranked    全部有效标的，按 score 降序
    · selected  通过绝对动量过滤且进入 TopN 的标的（等权）
    · excluded  通过打分但被绝对动量过滤剔除的（R60 < 阈值）
    · missing   无数据标的
    """
    rows, missing = [], []
    for code, d in (pdata or {}).items():
        if not d.get("ok"):
            missing.append({"code": code, "name": d.get("name") or code,
                            "reason": d.get("reason") or MISSING})
            continue
        clos = _close_series(d.get("kl") or [])
        score, detail = momentum_score(clos, w20=w20, w60=w60, w120=w120)
        if score is None:
            missing.append({"code": code, "name": d.get("name") or code,
                            "reason": f"样本不足（{len(clos)} 根）{MISSING}"})
            continue
        r60 = detail.get("r60")
        passed = (r60 is None) or (r60 >= float(abs_mom_thresh))
        rows.append({
            "code": code,
            "name": d.get("name") or code,
            "score": score,
            "r20": detail.get("r20"),
            "r60": r60,
            "r120": detail.get("r120"),
            "last": round(clos[-1], 4),
            "as_of": (d.get("kl") or [{}])[-1].get("date"),
            "abs_pass": passed,
        })

    # R60 缺失时用 R20 做绝对动量判定的兜底
    for r in rows:
        if r["r60"] is None and r["r20"] is not None:
            r["abs_pass"] = r["r20"] >= float(abs_mom_thresh)

    rows.sort(key=lambda x: x["score"], reverse=True)
    for i, r in enumerate(rows, 1):
        r["rank"] = i

    qualified = [r for r in rows if r["abs_pass"]]
    excluded = [r for r in rows if not r["abs_pass"]]
    sel_n = int(topn_hint or topn)
    selected = qualified[:sel_n]

    # 临界距离：第 N 名与第 N+1 名之间的分数差（提示离调仓有多近）
    gap = None
    if len(qualified) > sel_n:
        gap = round(qualified[sel_n - 1]["score"] - qualified[sel_n]["score"], 2)

    # 建议权重（等权；不足 N 个则剩余持现金）
    for r in selected:
        r["weight"] = round(100.0 / max(1, sel_n), 1)
    cash_pct = round(max(0.0, 100.0 - sum(r.get("weight", 0) for r in selected)), 1)

    return {
        "ranked": rows,
        "selected": selected,
        "excluded": excluded,
        "missing": missing,
        "cash_pct": cash_pct,
        "cash": len(selected) < sel_n,
        "topn": sel_n,
        "threshold_gap": gap,
        "valid_n": len(rows),
    }


# ---------------- 回测 ----------------
def _rebalance_dates(kl, freq_days):
    """按固定交易日间隔生成调仓点索引（从最后一根往前推，保证与当前信号衔接）。"""
    n = len(kl)
    step = max(1, int(freq_days))
    idx = list(range(n - 1, -1, -step))
    return sorted(idx)


def backtest(pdata, pool, topn=5, freq_days=21, w20=0.5, w60=0.3, w120=0.2,
             abs_mom_thresh=-5.0, commission=0.00025, slippage=0.001,
             benchmark_code=None, years=3):
    """等权 TopN 动量轮动回测（调仓日收盘成交，含成本）。

    数据对齐：以候选池中「有效标的」的公共日期交集为回测区间；
    每个调仓日按截至当日的动量打分取 TopN，等权持有至下一调仓日。
    """
    valid = {c: d for c, d in (pdata or {}).items() if d.get("ok") and len(d.get("kl") or []) > 130}
    if len(valid) < 2:
        return {"ok": False, "reason": f"有效标的不足（仅 {len(valid)} 只，需≥2），无法回测 {MISSING}",
                "disclaimer": DISCLAIMER}

    # 公共日期交集
    sets = [set(r.get("date") for r in d["kl"]) for d in valid.values()]
    common = sorted(set.intersection(*sets)) if sets else []
    if len(common) < 130:
        return {"ok": False, "reason": f"公共交易日不足（{len(common)} 天，需≥130），无法回测",
                "disclaimer": DISCLAIMER}

    # 各标的按公共日期对齐收盘价
    series = {}
    for c, d in valid.items():
        m = {r.get("date"): float(r.get("close") or 0) for r in d["kl"]}
        series[c] = [m.get(dt, 0.0) for dt in common]

    n = len(common)
    step = max(1, int(freq_days))
    reb = sorted(range(n - 1, 129, -step))  # 需 ≥130 根才能算 R120

    # 逐调仓周期模拟
    equity_val = 1.0
    curve, actions = [], []
    prev_hold = []
    turnover_total = 0.0
    cur_hold = []
    for k, i in enumerate(reb):
        hist = {c: series[c][:i + 1] for c in valid}
        pdat = {c: {"ok": True, "name": valid[c]["name"], "kl": [
            {"close": v} for v in series[c][:i + 1]]} for c in valid}
        rk = rank_pool(pdat, topn=topn, w20=w20, w60=w60, w120=w120,
                       abs_mom_thresh=abs_mom_thresh)
        new_hold = [r["code"] for r in rk["selected"]]

        # 换手成本（卖出旧仓 + 买入新仓，按换手比例计）
        if prev_hold:
            old_s, new_s = set(prev_hold), set(new_hold)
            turn = len(old_s ^ new_s) / max(1, len(old_s | new_s))
            if turn > 0:
                cost = turn * (commission + slippage)
                equity_val *= (1 - cost)
                turnover_total += turn
                actions.append({"date": common[i], "from": prev_hold, "to": new_hold,
                                "turnover_pct": round(turn * 100, 1),
                                "cost_pct": round(cost * 100, 3)})
        cur_hold = new_hold

        # 持有到下一调仓日的收益（等权，空仓部分收益为 0）
        nxt = reb[k + 1] if k + 1 < len(reb) else i
        if nxt > i:
            rets = []
            for c in new_hold:
                p0, p1 = series[c][i], series[c][nxt]
                if p0 > 0 and p1 > 0:
                    rets.append(p1 / p0 - 1)
            if rets:
                period_ret = sum(rets) / len(rets)
            else:
                period_ret = 0.0
            equity_val *= (1 + period_ret)
            curve.append({"date": common[nxt], "equity": round(equity_val, 4),
                          "hold": round(len(new_hold) / max(1, topn), 2)})
        prev_hold = new_hold

    if not curve:
        return {"ok": False, "reason": "回测区间过短，未生成净值序列", "disclaimer": DISCLAIMER}

    # 基准
    bm_code = benchmark_code or BENCHMARK["code"]
    bm_curve = []
    bm_total = None
    if bm_code in series and series[bm_code][0] > 0:
        b0 = series[bm_code][0]
        for pt in curve:
            try:
                idx = common.index(pt["date"])
            except ValueError:
                continue
            bm_curve.append({"date": pt["date"], "equity": round(series[bm_code][idx] / b0, 4)})
        if bm_curve:
            bm_total = round((bm_curve[-1]["equity"] - 1) * 100, 2)
    elif collector is not None:
        # 基准不在池内 → 单独取
        bkl = _fetch_kl(bm_code, years=years)
        if bkl:
            m = {r.get("date"): float(r.get("close") or 0) for r in bkl}
            b0 = None
            for pt in curve:
                v = m.get(pt["date"])
                if v and b0 is None:
                    b0 = v
                if v and b0:
                    bm_curve.append({"date": pt["date"], "equity": round(v / b0, 4)})
            if bm_curve:
                bm_total = round((bm_curve[-1]["equity"] - 1) * 100, 2)

    # 指标
    eq = [pt["equity"] for pt in curve]
    total_ret = (eq[-1] - 1) * 100
    peak, mdd = eq[0], 0.0
    for v in eq:
        peak = max(peak, v)
        if peak > 0:
            mdd = min(mdd, v / peak - 1)
    rets = [eq[i] / eq[i - 1] - 1 for i in range(1, len(eq)) if eq[i - 1] > 0]
    periods_per_year = 250.0 / max(1, step)
    if rets:
        import statistics
        mu = statistics.mean(rets)
        sd = statistics.pstdev(rets) if len(rets) > 1 else 0.0
        ann = ((1 + mu) ** periods_per_year - 1) * 100 if mu > -1 else -100.0
        ann_vol = sd * (periods_per_year ** 0.5) * 100
        sharpe = (mu / sd) * (periods_per_year ** 0.5) if sd > 0 else 0.0
    else:
        ann = ann_vol = sharpe = 0.0

    win_periods = len([r for r in rets if r > 0])
    win_rate = round(win_periods / len(rets) * 100, 1) if rets else None
    excess = round(total_ret - bm_total, 2) if bm_total is not None else None

    # 降采样到 ≤240 点
    if len(curve) > 240:
        s = max(1, len(curve) // 240)
        curve = curve[::s] + [curve[-1]]
    if len(bm_curve) > 240:
        bmset = {p["date"] for p in curve}
        bm_curve = [p for p in bm_curve if p["date"] in bmset]

    return {
        "ok": True,
        "params": {"topn": topn, "freq_days": step, "w20": w20, "w60": w60, "w120": w120,
                   "abs_mom_thresh": abs_mom_thresh, "commission": commission,
                   "slippage": slippage, "years": years},
        "range": {"start": curve[0]["date"], "end": curve[-1]["date"], "days": len(common)},
        "metrics": {
            "total_return": round(total_ret, 2),
            "annualized": round(ann, 2),
            "max_drawdown": round(mdd * 100, 2),
            "ann_vol": round(ann_vol, 2),
            "sharpe": round(sharpe, 2),
            "win_rate": win_rate,
            "rebalances": len(actions),
            "avg_turnover_pct": round(turnover_total / max(1, len(actions)) * 100, 1) if actions else 0.0,
            "excess_vs_benchmark": excess,
        },
        "benchmark": {"code": bm_code, "name": (pool_map(pool).get(bm_code) or BENCHMARK["name"]),
                      "total_return": bm_total},
        "equity_curve": curve,
        "benchmark_curve": bm_curve,
        "actions": actions[-20:],
        "conclusion": _conclude_rotation(total_ret, bm_total, mdd * 100, sharpe,
                                         win_rate, len(actions), turnover_total / max(1, len(actions)) * 100 if actions else 0.0,
                                         topn, step, abs_mom_thresh),
        "missing": [{"code": c, "name": d.get("name") or c, "reason": "K线不足130根，未纳入回测"}
                    for c, d in (pdata or {}).items() if not (d.get("ok") and len(d.get("kl") or []) > 130)],
        "disclaimer": DISCLAIMER,
    }


def _conclude_rotation(tr, bm, mdd, sharpe, wr, n_reb, avg_turn, topn, freq, th):
    """基于真实回测数字生成客观结论（只复述数字，不含任何荐股判断）。"""
    parts = []
    if bm is None:
        parts.append(f"区间累计 {tr:+.2f}%（基准数据不可得，未计算超额）")
    else:
        ch = "跑赢" if tr > bm else "跑输"
        parts.append(f"区间累计 {tr:+.2f}%，基准 {bm:+.2f}%，{ch}基准 {abs(tr - bm):.2f}pp")
    parts.append(f"最大回撤 {mdd:.2f}%、夏普 {sharpe:.2f}")
    if wr is not None:
        parts.append(f"调仓胜率 {wr:.1f}%")
    parts.append(f"共调仓 {n_reb} 次、平均换手 {avg_turn:.1f}%")
    parts.append(f"参数：TopN={topn}／{'周频' if freq <= 7 else ('双周频' if freq <= 14 else '月频')}({freq}日)／过滤阈值 {th:+.1f}%")
    risk = ""
    if mdd < -45:
        risk = "　⚠️ 回撤超过 45%，波动风险较高。"
    elif avg_turn > 80:
        risk = "　⚠️ 平均换手偏高，交易成本对收益侵蚀明显。"
    if bm is not None and tr <= bm:
        risk += "　提示：本策略在该历史区间未能战胜简单持有基准，动量轮动并非稳定有效。"
    return "；".join(parts) + "。" + risk + "　历史回测不代表未来表现，仅供研究参考。"


def pool_map(pool):
    m = {}
    for it in pool or []:
        if isinstance(it, dict) and it.get("code"):
            m[it["code"]] = it.get("name") or it["code"]
    return m


# ---------------- 对外入口 ----------------
def _history_from_series(closes_dates):
    return [{"date": d, "close": c} for d, c in closes_dates]


def get_signal(topn=5, freq_days=21, w20=0.5, w60=0.3, w120=0.2, abs_mom_thresh=-5.0,
               years=3, profile=None):
    """当前轮动信号：抓数 → 打分 → 排序 → 给出建议持仓。"""
    d = load_pool()
    pool = d["pool"]
    if profile and profile in PROFILES:
        name_map = {x["code"]: x for x in DEFAULT_POOL}
        pool = [name_map.get(c, {"code": c, "name": c, "group": "预设"})
                for c in PROFILES[profile]["codes"]]

    pdata = fetch_pool_data(pool, years=years)
    rk = rank_pool(pdata, topn=topn, w20=w20, w60=w60, w120=w120,
                   abs_mom_thresh=abs_mom_thresh)
    return {
        "ok": True,
        "as_of": datetime.now(HKT).strftime("%Y-%m-%d %H:%M:%S"),
        "tz": "HKT",
        "pool_size": len(pool),
        "years": years,
        "topn": int(topn),
        "freq_days": int(freq_days),
        "weights": {"w20": w20, "w60": w60, "w120": w120},
        "abs_mom_thresh": abs_mom_thresh,
        "ranked": rk["ranked"],
        "selected": rk["selected"],
        "excluded": rk["excluded"],
        "missing": rk["missing"],
        "cash_pct": rk["cash_pct"],
        "cash": rk["cash"],
        "threshold_gap": rk["threshold_gap"],
        "valid_n": rk["valid_n"],
        "missing_n": len(rk["missing"]),
        "disclaimer": DISCLAIMER,
    }


def run_backtest(topn=5, freq_days=21, w20=0.5, w60=0.3, w120=0.2, abs_mom_thresh=-5.0,
                 commission=0.00025, slippage=0.001, years=3, profile=None):
    """轮动策略回测（含成本、对比沪深300基准）。"""
    d = load_pool()
    pool = d["pool"]
    if profile and profile in PROFILES:
        name_map = {x["code"]: x for x in DEFAULT_POOL}
        pool = [name_map.get(c, {"code": c, "name": c, "group": "预设"})
                for c in PROFILES[profile]["codes"]]
    pdata = fetch_pool_data(pool, years=years)
    res = backtest(pdata, pool, topn=topn, freq_days=freq_days, w20=w20, w60=w60,
                   w120=w120, abs_mom_thresh=abs_mom_thresh, commission=commission,
                   slippage=slippage, years=years)
    res["as_of"] = datetime.now(HKT).strftime("%Y-%m-%d %H:%M:%S")
    res["tz"] = "HKT"
    return res


def get_status() -> dict:
    d = load_pool()
    return {"ok": True, "pool_count": len(d["pool"]), "pool": d["pool"],
            "benchmark": d.get("benchmark") or dict(BENCHMARK),
            "profiles": {k: {"label": v["label"], "count": len(v["codes"])}
                         for k, v in PROFILES.items()},
            "updated": d.get("updated"),
            "disclaimer": DISCLAIMER}
