"""
多 Agent 投研（模块 D）：7 个分析师角色各产出数据驱动的结构化观点，
由"汇总者"按透明权重加权投票出综合评级（强烈看多/看多/中性/看空/强烈看空）。
纯规则综合器，无外部 LLM 依赖；每个观点都挂真实证据，缺数据标 [MISSING]，绝不编造。
数据来源：collector（技术指标/估值分位/东财估值）、market_mood（涨跌家数/涨停池/新闻）。
"""
from __future__ import annotations

try:
    import collector
    DISCLAIMER = getattr(collector, "DISCLAIMER", "数据仅供参考，不构成投资建议。")
except Exception:
    DISCLAIMER = "数据仅供参考，不构成投资建议。"

# 7 个角色与综合权重（显式常量，可解释）
# 第四项 school：映射到 Augur 式四大投资流派（价值投资 / 成长·趋势 / 宏观周期 / 风控）
ROLES = [
    ("policy",      "政策/宏观", 0.15, "宏观周期"),
    ("hot_money",   "游资/情绪", 0.15, "成长·趋势"),
    ("unlock",      "解禁供给", 0.10, "宏观周期"),
    ("fundamental", "基本面",   0.15, "价值投资"),
    ("technical",   "技术面",   0.20, "成长·趋势"),
    ("valuation",   "估值面",   0.15, "价值投资"),
    ("risk",        "风控",     0.10, "风控"),
]

# 四大流派（用于前端分组与配色）
SCHOOLS = ["价值投资", "成长·趋势", "宏观周期", "风控"]
SCHOOL_COLOR = {
    "价值投资": "#2563eb",
    "成长·趋势": "#059669",
    "宏观周期": "#7c3aed",
    "风控":     "#dc2626",
}
# 五维雷达维度（与 Augur 对齐：估值/成长/质量/动量/安全）
RADAR_DIMS = ["估值", "成长", "质量", "动量", "安全"]


def _safe(fn, default=None):
    try:
        return fn()
    except Exception:
        return default


def _analyst_policy(code):
    mm = _safe(lambda: __import__("market_mood", fromlist=["get_breadth"]).get_breadth())
    up = dn = 0
    if isinstance(mm, dict):
        up = mm.get("up") or mm.get("up_count") or 0
        dn = mm.get("down") or mm.get("down_count") or 0
    ev = []
    if up or dn:
        ratio = up / (up + dn) if (up + dn) else 0.5
        ev.append(f"沪深上涨 {up} 家 / 下跌 {dn} 家（多头占比 {ratio*100:.0f}%）")
        score = int((ratio - 0.5) * 120)
        signal = "多" if ratio > 0.6 else ("空" if ratio < 0.4 else "中性")
    else:
        ev.append("[MISSING] 涨跌家数当前无数据")
        up = dn = 0
        ratio = 0.5
        score, signal = 0, "中性"
    logic = (f"分析思路：以全市场涨跌家数作为风险偏好与政策预期的代理。观察到上涨 {up} 家 / 下跌 {dn} 家，"
             f"多头占比 {ratio*100:.0f}%。采用阈值规则——占比 >60% 视为资金积极偏多、<40% 视为风险偏好低迷偏空、"
             f"介于之间中性——据此给出『{signal}』，原始打分 {score}（区间 -100~100）。"
             f"本视角的底层假设：宽基强弱往往领先个股，政策与资金面会通过市场宽度先行体现。")
    return {"role": "政策/宏观", "signal": signal, "score": max(-100, min(100, score)),
            "evidence": ev, "note": "市场宽度反映短期风险偏好与政策预期", "logic": logic}


def _analyst_hot_money(code):
    zt = _safe(lambda: __import__("market_mood", fromlist=["get_zt_pool"]).get_zt_pool())
    dt = _safe(lambda: __import__("market_mood", fromlist=["get_dt_pool"]).get_dt_pool())
    n_zt = len(zt) if isinstance(zt, (list, dict)) else 0
    n_dt = len(dt) if isinstance(dt, (list, dict)) else 0
    ind = _safe(lambda: collector.get_quant_indicators(code)) or {}
    vr = ind.get("volume_ratio")
    ev = [f"涨停 {n_zt} 家 / 跌停 {n_dt} 家"]
    if vr:
        ev.append(f"量比 {vr}")
    score = 0
    if n_zt and n_dt:
        score += int((n_zt - n_dt) / max(n_zt + n_dt, 1) * 80)
    if vr:
        score += 20 if vr > 1.5 else (-15 if vr < 0.7 else 0)
    signal = "多" if score > 15 else ("空" if score < -15 else "中性")
    logic = (f"分析思路：用涨停 / 跌停家数对比与量比刻画游资情绪与赚钱效应。当前涨停 {n_zt} 家、跌停 {n_dt} 家"
             + (f"，量比 {vr}" if vr else "") + "。"
             f"评分规则：涨停显著多于跌停（净占比贡献，上限 +80）记为情绪强；量比 >1.5 视为放量进攻 +20，"
             f"<0.7 视为缩量低迷 -15。综合打分 {score}，对应『{signal}』。本视角假设：游资活跃度领先短期价格弹性。")
    return {"role": "游资/情绪", "signal": signal, "score": max(-100, min(100, score)),
            "evidence": ev, "note": "涨停家数与放量程度刻画游资活跃度", "logic": logic}


def _analyst_unlock(code):
    # 当前工作台未接入解禁日历数据源 → 如实标注，不编造
    logic = ("分析思路：本角色聚焦 A股特有的供给冲击——限售股解禁。理想流程是读取未来 N 日的解禁规模与占比："
             "若解禁市值占流通市值比重高、且临近解禁日，则视为供给压制（偏空）；反之近期限售压力轻则中性偏多。"
             "当前工作台未接入解禁日历数据源，无法量化供给压力，故如实标注 [MISSING] 并维持中性，绝不臆测结论。"
             "保留此席位是为了在接入数据后立刻具备『筹码供给』这一独立维度。")
    return {"role": "解禁供给", "signal": "中性", "score": 0,
            "evidence": ["[MISSING] 解禁日历数据源未接入，无法评估供给压力"],
            "note": "解禁是 A股特色供给冲击因素，待接入解禁日历后启用", "logic": logic}


def _analyst_fundamental(code):
    v = _safe(lambda: collector.get_quant_valuation(code)) or {}
    ind = _safe(lambda: collector.get_quant_indicators(code)) or {}
    m60 = (ind.get("momentum") or {}).get("m60")
    ev = []
    score = 0
    pe = v.get("pe_ttm")
    if pe is not None:
        ev.append(f"PE_TTM {pe}")
        score += 20 if pe < 25 else (-25 if pe > 50 else 0)
    pb = v.get("pb_mrq")
    if pb is not None:
        ev.append(f"PB {pb}")
        score += 10 if pb < 3 else (-10 if pb > 8 else 0)
    if m60 is not None:
        ev.append(f"60日动量 {m60}%")
        score += 20 if m60 > 10 else (-20 if m60 < -10 else 0)
    if not ev:
        ev.append("[MISSING] 基本面估值数据当前不可达")
    signal = "多" if score > 15 else ("空" if score < -15 else "中性")
    logic = (f"分析思路：以估值水平与中期动量近似刻画盈利质量与景气（数据可得性下的代理指标）。"
             f"评分规则：PE_TTM {pe if pe is not None else '—'}" + ("，<25 给 +20、>50 给 -25" if pe is not None else "") +
             f"；PB {pb if pb is not None else '—'}" + ("，<3 给 +10、>8 给 -10" if pb is not None else "") +
             (f"；60日动量 {m60:.1f}%，>10% 给 +20、<-10% 给 -20" if m60 is not None else "") +
             f"。综合打分 {score}，对应『{signal}』。本视角偏价值：低估值叠加景气向上更具安全边际。")
    return {"role": "基本面", "signal": signal, "score": max(-100, min(100, score)),
            "evidence": ev, "note": "以估值水平与中期动量近似刻画盈利质量与景气", "logic": logic}


def _analyst_technical(code):
    ind = _safe(lambda: collector.get_quant_indicators(code)) or {}
    if not ind:
        logic = ("分析思路：以趋势与动量因子刻画价格结构（均线状态 ±35、RSI 超买超卖 ±20、20日动量 ±15）。"
                 "当前技术指标数据不可达，无法判断趋势方向，故如实标注 [MISSING] 并维持中性，不臆测走势。")
        return {"role": "技术面", "signal": "中性", "score": 0,
                "evidence": ["[MISSING] 技术指标数据不可达"], "note": "均线/MACD/KDJ/RSI 等技术因子", "logic": logic}
    cross = ind.get("ma_cross")
    rsi = ind.get("rsi14")
    m20 = (ind.get("momentum") or {}).get("m20")
    ev = [f"均线 {cross}", f"RSI14 {rsi}" + ("（超买）" if rsi and rsi > 70 else ("（超卖）" if rsi and rsi < 30 else ""))]
    if m20 is not None:
        ev.append(f"20日动量 {m20}%")
    score = 0
    if cross in ("多头", "金叉"):
        score += 35
    elif cross in ("空头", "死叉"):
        score -= 35
    if rsi:
        if rsi > 70: score -= 20
        elif rsi < 30: score += 20
    if m20:
        score += 15 if m20 > 5 else (-15 if m20 < -5 else 0)
    signal = "多" if score > 15 else ("空" if score < -15 else "中性")
    logic = (f"分析思路：以趋势与动量因子刻画价格结构。均线状态『{cross}』给出 ±35 主信号（多头/金叉 +35，空头/死叉 -35）；"
             f"RSI14 {rsi}" + ("（>70 超买 -20，<30 超卖 +20）" if rsi else "") + "；"
             + (f"20日动量 {m20:.1f}%，>5% +15、<-5% -15" if m20 is not None else "动量数据缺失") +
             f"。综合打分 {score}，对应『{signal}』。本视角假设：趋势一旦形成，短期具备惯性。")
    return {"role": "技术面", "signal": signal, "score": max(-100, min(100, score)),
            "evidence": ev, "note": "趋势与动量因子", "logic": logic}


def _analyst_valuation(code):
    v = _safe(lambda: collector.get_valuation(code)) or {}
    if not v.get("ok"):
        logic = ("分析思路：把价格定位在历史估值区间的相对高低作为安全边际代理，按『分位越低越便宜→越多、越高越贵→越空』"
                 "线性打分。当前估值分位数据不可达，无法给出安全边际判断，故如实标注 [MISSING] 并维持中性，不臆测估值高低。")
        return {"role": "估值面", "signal": "中性", "score": 0,
                "evidence": ["[MISSING] 估值分位数据不可达"], "note": "价格在历史分位的相对高低", "logic": logic}
    pct = v.get("main_pct")
    label = v.get("label")
    ev = [f"估值分位 {pct:.0f}%（{label}）"]
    if pct is None:
        score = 0
    else:
        # 分位越低越便宜→多；越高越贵→空
        score = int((50 - pct) * 1.2)
    signal = "多" if score > 15 else ("空" if score < -15 else "中性")
    logic = (f"分析思路：把价格定位在历史估值区间的相对高低作为安全边际代理。当前估值分位 {pct:.0f}%（{label}），"
             f"按『分位越低越便宜→越多、越高越贵→越空』线性打分：score = (50 − 分位) × 1.2，故得 {score}，对应『{signal}』。"
             f"本视角与基本面互补：即便盈利平淡，低估也提供下行保护。")
    return {"role": "估值面", "signal": signal, "score": max(-100, min(100, score)),
            "evidence": ev, "note": "价格相对历史区间的估值高低", "logic": logic}


def _analyst_risk(code):
    ind = _safe(lambda: collector.get_quant_indicators(code)) or {}
    if not ind:
        logic = "分析思路：本角色以历史回撤与波动刻画下行风险，是独立于方向判断的安全垫量化。当前风险指标数据不可达，故维持中性、标 [MISSING]，不臆测尾部风险。"
        return {"role": "风控", "signal": "中性", "score": 0,
                "evidence": ["[MISSING] 风险指标数据不可达"], "note": "回撤与波动", "logic": logic}
    mdd = ind.get("max_drawdown")
    vol = ind.get("vol_annual")
    ev = []
    score = 0
    if mdd is not None:
        ev.append(f"近3年最大回撤 {mdd:.1f}%")
        score -= max(0, min(40, mdd * 0.8))   # 回撤越大越空（mdd 为正值）
    if vol is not None:
        ev.append(f"年化波动 {vol:.1f}%")
        score -= max(0, min(30, (vol - 30) * 0.6))  # 波动>30% 扣分
    signal = "空" if score < -15 else ("多" if score > 15 else "中性")
    logic = ((f"分析思路：以历史下行风险刻画持仓安全垫。" if (mdd is not None or vol is not None) else "分析思路：") +
             (f"近3年最大回撤 {mdd:.1f}%，" if mdd is not None else "最大回撤数据缺失，") +
             (f"年化波动 {vol:.1f}%，" if vol is not None else "波动数据缺失，") +
             (f"回撤越大扣分越多（上限 -40），波动 >30% 额外扣分（上限 -30），综合 {score}，对应『{signal}』。"
              if (mdd is not None or vol is not None) else "无法量化下行风险，维持中性。") +
             "本视角独立于方向判断，专门给『最坏情况你能扛多少』一个量化答案。")
    return {"role": "风控", "signal": signal, "score": max(-100, min(100, score)),
            "evidence": ev, "note": "回撤与波动刻画下行风险", "logic": logic}


_DISPATCH = {
    "policy": _analyst_policy, "hot_money": _analyst_hot_money, "unlock": _analyst_unlock,
    "fundamental": _analyst_fundamental, "technical": _analyst_technical,
    "valuation": _analyst_valuation, "risk": _analyst_risk,
}


def _rating_from_score(s):
    if s >= 30: return "强烈看多"
    if s >= 10: return "看多"
    if s > -10: return "中性"
    if s > -30: return "看空"
    return "强烈看空"


def _clamp(v, lo=0, hi=100):
    return float(max(lo, min(hi, v)))


def _radar(code: str) -> dict:
    """五维雷达（0-100，越高越有利）：估值/成长/质量/动量/安全。
    纯数据驱动，从 collector / market_mood 真实指标近似，缺数返回 None。"""
    ind = _safe(lambda: collector.get_quant_indicators(code)) or {}
    vq = _safe(lambda: collector.get_quant_valuation(code)) or {}
    val = _safe(lambda: collector.get_valuation(code)) or {}
    breadth = _safe(lambda: __import__("market_mood", fromlist=["get_breadth"]).get_breadth()) or {}
    up = (breadth.get("up") or breadth.get("up_count") or 0)
    dn = (breadth.get("down") or breadth.get("down_count") or 0)
    br_ratio = (up / (up + dn)) if (up + dn) else 0.5

    dims = {k: None for k in RADAR_DIMS}
    # 估值：估值分位越低越便宜→估值分越高
    pct = val.get("main_pct") if val.get("ok") else None
    if pct is not None:
        dims["估值"] = _clamp(100 - pct)
    # 成长/质量：以 PE/PB 与中期动量近似
    pe = vq.get("pe_ttm"); pb = vq.get("pb_mrq")
    m60 = (ind.get("momentum") or {}).get("m60")
    if m60 is not None:
        dims["成长"] = _clamp((m60 + 20) / 40 * 100)
    q = 50
    if pe is not None:
        q += 20 if pe < 30 else (-20 if pe > 60 else 0)
    if pb is not None:
        q += 10 if pb < 5 else (-10 if pb > 10 else 0)
    q += 10 if br_ratio > 0.5 else (-10 if br_ratio < 0.4 else 0)
    # 只有拿到至少一个质量信号源才给出，否则 None
    if pe is not None or pb is not None:
        dims["质量"] = _clamp(q)
    # 动量：技术面
    cross = ind.get("ma_cross"); m20 = (ind.get("momentum") or {}).get("m20"); rsi = ind.get("rsi14")
    mo = 50
    if cross in ("多头", "金叉"): mo += 30
    elif cross in ("空头", "死叉"): mo -= 30
    if m20 is not None: mo += 10 if m20 > 5 else (-10 if m20 < -5 else 0)
    if rsi is not None:
        mo += 10 if 40 <= rsi <= 70 else (-15 if (rsi > 80 or rsi < 20) else 0)
    if cross is not None or m20 is not None or rsi is not None:
        dims["动量"] = _clamp(mo)
    # 安全：下行风险越低越安全
    mdd = ind.get("max_drawdown"); vol = ind.get("vol_annual")
    sf = 50
    if mdd is not None: sf -= max(0, min(40, mdd * 0.8))
    if vol is not None: sf -= max(0, min(30, (vol - 30) * 0.6))
    sf += 10 if br_ratio > 0.55 else 0
    if mdd is not None or vol is not None:
        dims["安全"] = _clamp(sf)
    return dims


def _distribution(views):
    d = {"bull": 0, "neutral": 0, "bear": 0}
    for v in views:
        s = v.get("signal")
        if s == "多": d["bull"] += 1
        elif s == "空": d["bear"] += 1
        else: d["neutral"] += 1
    return d


def _consensus_label(dist):
    b, n, r = dist["bull"], dist["neutral"], dist["bear"]
    total = b + n + r
    if total == 0:
        return "无可用观点"
    if b == total:
        return "高度一致看多"
    if r == total:
        return "高度一致看空"
    if b and r:
        return "多空分歧明显"
    if b and not r:
        return "偏多（无明确看空）"
    if r and not b:
        return "偏空（无明确看多）"
    return "普遍观望"


def _debate(views):
    """多空辩论：取看多/看空角色的核心证据，构成双方论点（数据驱动，非 LLM）。"""
    bull, bear = [], []
    for v in views:
        ev0 = (v.get("evidence") or [""])[0]
        if v["signal"] == "多":
            bull.append({"role": v["role"], "school": v.get("school"), "point": ev0})
        elif v["signal"] == "空":
            bear.append({"role": v["role"], "school": v.get("school"), "point": ev0})
    return {"bull": bull[:3], "bear": bear[:3]}


def _method_text(views):
    """委员会方法论：四流派席位与权重，以及综合流程说明（透明、可解释）。"""
    from collections import defaultdict
    sw = defaultdict(float)
    for v in views:
        sw[v["school"]] += v["weight"]
    parts = "、".join(f"{k} {sw[k]*100:.0f}%" for k in SCHOOLS if sw.get(k))
    return (f"本研判由一个 7 人『投资委员会』完成，委员分属四大流派（{parts}），按透明权重加权投票。"
            f"每位分析师基于真实市场数据独立给出 -100~100 信号分，加权汇总为综合得分后映射为五档评级。"
            f"缺数据环节如实标注 [MISSING]，本结果仅为数据驱动的参考，不构成任何投资建议。")


def _overview(views, weighted, rating, dist):
    """整体研判叙述：综合裁决 + 四流派逐一点评 + 分歧/共识提示。"""
    from collections import defaultdict
    agg = defaultdict(lambda: {"bull": 0, "bear": 0, "neutral": 0, "score": 0.0})
    for v in views:
        a = agg[v["school"]]
        a["bull"] += 1 if v["signal"] == "多" else 0
        a["bear"] += 1 if v["signal"] == "空" else 0
        a["neutral"] += 1 if v["signal"] == "中性" else 0
        a["score"] += v["score"] * v["weight"]
    lines = []
    lines.append(f"【综合裁决】7 位分析师加权得分 {weighted:.0f}/100 → 评级『{rating}』；"
                 f"共识 {_consensus_label(dist)}（{dist['bull']} 看多 / {dist['neutral']} 观望 / {dist['bear']} 看空）。")
    for k in SCHOOLS:
        a = agg.get(k)
        if not a:
            continue
        net = a["bull"] - a["bear"]
        if net > 0:
            verdict = f"整体偏多（{a['bull']} 看多 / {a['bear']} 看空）"
        elif net < 0:
            verdict = f"整体偏空（{a['bull']} 看多 / {a['bear']} 看空）"
        else:
            verdict = f"多空均衡（{a['bull']} 看多 / {a['bear']} 看空 / {a['neutral']} 观望）"
        lines.append(f"【{k}】{verdict}，流派加权得分 {a['score']:.0f}。")
    if dist["bull"] and dist["bear"]:
        lines.append("【分歧点】多方与空方均有委员支持，结论由权重决定——注意边际信号变化可能翻转评级。")
    elif dist["bull"] and not dist["bear"]:
        lines.append("【一致性】无明确看空观点，但需警惕『一致看多』后的拥挤交易与回撤风险。")
    elif dist["bear"] and not dist["bull"]:
        lines.append("【一致性】无明确看多观点，弱势中的反弹多为技术性，需等待信号修复再确认。")
    else:
        lines.append("【一致性】观点普遍观望，缺乏方向性共识，宜耐心等待催化。")
    return "\n".join(lines)


def _position(code, weighted, rating):
    """仓位与操作建议：综合得分 → 基准仓位，叠加下行风险调节 → 建议仓位；
    另给半凯利参考、分档建仓触发与适用周期。数据驱动，非投资建议。"""
    ind = _safe(lambda: collector.get_quant_indicators(code)) or {}
    val = _safe(lambda: collector.get_valuation(code)) or {}
    mdd = ind.get("max_drawdown")
    vol = ind.get("vol_annual")
    cross = ind.get("ma_cross")
    m20 = (ind.get("momentum") or {}).get("m20")
    pct = val.get("main_pct") if val.get("ok") else None

    # 1) 基准仓位：由综合得分映射（五档评级对应的风险预算）
    if weighted >= 30:      base = 80
    elif weighted >= 10:    base = 60
    elif weighted > -10:    base = 35
    elif weighted > -30:    base = 15
    else:                   base = 0

    # 2) 下行风险调节：回撤/波动越大，仓位上限越低
    risk_factor = 1.0
    if mdd is not None:
        risk_factor *= max(0.5, 1 - min(0.5, mdd / 100.0))
    if vol is not None:
        risk_factor *= max(0.6, 1 - max(0.0, (vol - 30) * 0.01))
    suggested = int(round(base * risk_factor / 5) * 5)
    suggested = max(0, min(80, suggested))

    # 3) 半凯利参考（保守下注比例）：把综合得分视为期望优势
    kelly = int(max(0, min(60, weighted / 100.0 * 60)))

    # 4) 分档建仓触发（结合真实数据动态生成）
    tiers = []
    if base == 0:
        tiers = [{"pct": 0, "trigger": "不建议新开仓；若已持有，考虑减仓或对冲"}]
    else:
        first = max(5, int(round(suggested * 0.5 / 5) * 5))
        second = max(0, int(round(suggested * 0.3 / 5) * 5))
        third = max(0, suggested - first - second)
        tiers.append({"pct": first, "trigger": "首仓：现价附近介入，建立底仓"})
        add_cond = []
        if pct is not None:
            add_cond.append(f"估值分位降至 {max(0, pct - 10):.0f}% 以下")
        if cross in ("多头", "金叉"):
            add_cond.append("回踩短期均线不破、量能回升")
        else:
            add_cond.append("突破前高、放量确认")
        if second > 0:
            tiers.append({"pct": second, "trigger": "加仓：" + "；".join(add_cond) + "时分批加"})
        if third > 0:
            tiers.append({"pct": third, "trigger": "追价：趋势加速、止损上移后补足仓位"})

    # 5) 适用周期
    if rating in ("强烈看空", "看空"):
        horizon = "不建议新开仓；持有者考虑减仓 / 对冲"
    elif cross in ("多头", "金叉") and (m20 or 0) > 5:
        horizon = "短线 / 波段（数日 ~ 1 个月），跟随趋势与动量"
    elif (pct is not None and pct < 30) or rating == "强烈看多":
        horizon = "中长线（3 ~ 6 个月以上），立足估值与基本面"
    else:
        horizon = "中线（1 ~ 3 个月），等待催化与信号确认"

    note = ("仓位为数据驱动参考：基准由综合得分决定，再按历史回撤与波动下调上限；"
            "半凯利给出保守下注比例。实际仓位须结合你的风险承受能力、资金规模与止损纪律，本结果不构成投资建议。")
    return {"base": base, "suggested": suggested, "kelly": kelly,
            "tiers": tiers, "horizon": horizon, "note": note}


def analyze(code: str, user: str = None) -> dict:
    """7 角色分析 + 加权综合 → 评级与论据（Augur 式：四流派 / 多空分布 / 五维雷达 / 多空辩论）。"""
    views = []
    for key, label, w, school in ROLES:
        try:
            v = _DISPATCH[key](code)
        except Exception:
            v = {"role": label, "signal": "中性", "score": 0, "evidence": ["[MISSING] 计算异常"], "note": "",
                 "logic": f"分析思路：{label}角色在计算过程中出现异常，无法产出有效观点，故如实标注 [MISSING] 并维持中性。"}
        v["weight"] = w
        v["key"] = key
        v["school"] = school
        views.append(v)

    total_w = sum(v["weight"] for v in views)
    weighted = sum(v["score"] * v["weight"] for v in views) / total_w if total_w else 0
    rating = _rating_from_score(weighted)
    missing = [v["role"] for v in views if any("[MISSING]" in e for e in v["evidence"])]

    dist = _distribution(views)
    consensus = _consensus_label(dist)
    radar = _radar(code)
    debate = _debate(views)

    bull = [f"【{v['role']}】{v['signal']}：{v['evidence'][0]}" for v in views if v["signal"] == "多"]
    bear = [f"【{v['role']}】{v['signal']}：{v['evidence'][0]}" for v in views if v["signal"] == "空"]
    thesis = f"综合加权得分 {weighted:.0f}/100 → {rating}；{consensus}（{dist['bull']}看多 / {dist['neutral']}观望 / {dist['bear']}看空）。"
    catalysts = "；".join(bull) if bull else "暂无明确看多信号"
    risks = "；".join(bear) if bear else "暂无明确看空信号"
    method = _method_text(views)
    overview = _overview(views, weighted, rating, dist)

    return {
        "ok": True, "code": code, "rating": rating, "score": round(weighted, 1),
        "roles": views, "thesis": thesis, "catalysts": catalysts, "risks": risks,
        "missing": missing, "distribution": dist, "consensus": consensus,
        "radar": radar, "debate": debate, "method": method, "overview": overview,
        "position": _position(code, weighted, rating),
        "disclaimer": DISCLAIMER,
    }
