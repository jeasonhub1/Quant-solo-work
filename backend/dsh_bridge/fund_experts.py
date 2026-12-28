# -*- coding: utf-8 -*-
"""基金工作台 · 投研专家 MCP server（stdio）。

每个实例只服务一位专家：python fund_experts.py --expert <market|diagnose|strategy|risk>
由 dsh 内核通过 @deepseek-ai/dsh-mcp-client (transport: stdio) 挂载，
工具名形如 mcp__expert_market__analyze。

红线：
- 只做分析、只提议，不下单、不执行任何资金操作；
- 事实来源：优先 dsh 传入的 context_json（与基金工作台 export/daily 同源），
  否则读取本地 data/fund_desk 的最新快照/建议；
- 不虚构数据，缺失如实标注；不构成投资建议、不承诺收益。
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from datetime import date
from pathlib import Path

from mcp.server.mcpserver import MCPServer

EXPERTS = {
    "market": {
        "name": "市场研判",
        "role": "市场研判",
        "scope": "A 股 8 大指数涨跌、成交额、大小盘与成长/价值相对强弱；不看个股、不设计基金。",
    },
    "technical": {
        "name": "技术分析",
        "role": "技术分析",
        "scope": "场内参考 ETF 日K（前复权）的技术面：均线排列、MACD、RSI14、量能、20日区间位置与支撑压力位；只做技术解读与条件化点位，不预测确定性涨跌。",
    },
    "diagnose": {
        "name": "基金诊断",
        "role": "基金诊断",
        "scope": "自选基金当日涨跌、净值日期、盈亏、仓位集中度、数据缺失；不给买卖指令。",
    },
    "strategy": {
        "name": "调仓策略",
        "role": "调仓策略",
        "scope": "基于指数环境与持仓结构，给出当日四选一方向与 1-3 条条件化动作（幅度给区间，不给精确金额）。",
    },
    "risk": {
        "name": "风控复核",
        "role": "风控复核",
        "scope": "只挑错：追涨杀跌、集中度、数字一致性、交易约束、绝对化表述。",
    },
}


# --------------------------------------------------------------------------- facts
def _num(v):
    try:
        if v is None or v == "":
            return None
        return float(v)
    except Exception:
        return None


def _load_local_facts() -> dict:
    """本地兜底：优先读 dsh 进程写入的最新事实包（FD_FACTS_FILE，与基金工作台 export/daily 同源），
    否则读基金工作台最新快照与今日建议（只读，不联网）。"""
    ff = os.environ.get("FD_FACTS_FILE", "").strip()
    if ff:
        try:
            data = json.loads(Path(ff).read_text(encoding="utf-8"))
            if isinstance(data, dict) and (data.get("holdings") or data.get("indices")):
                return data
        except Exception:
            pass
    root = Path(os.environ.get("FD_DATA_DIR") or "")
    if not root or not root.exists():
        return {}
    out: dict = {}
    try:
        snaps = json.loads((root / "snapshots.json").read_text(encoding="utf-8"))
        if snaps:
            day = sorted(snaps.keys())[-1]
            snap = snaps[day]
            out["date"] = day
            out["indices"] = [
                {"name": x.get("name"), "price": x.get("close"), "pct": x.get("pct"), "amount_wan": x.get("amount_wan")}
                for x in snap.get("indices") or []
            ]
            holdings = []
            for h in snap.get("funds") or []:
                holdings.append({**h, "price": h.get("price") if h.get("price") is not None else h.get("nav")})
            out["holdings"] = holdings
            out["summary"] = snap.get("summary") or {}
    except Exception:
        pass
    try:
        advs = json.loads((root / "advices.json").read_text(encoding="utf-8"))
        out["recent_advices"] = sorted(advs, key=lambda a: -a.get("id", 0))[:12]
    except Exception:
        pass
    return out


def _resolve_facts(ctx: dict) -> dict:
    for k in ("facts", "fact_pack", "brief", "daily", "data"):
        v = ctx.get(k)
        if isinstance(v, dict) and (v.get("indices") or v.get("holdings")):
            return v
    if ctx.get("indices") or ctx.get("holdings"):
        return ctx
    return _load_local_facts()


def _indices(facts: dict) -> list[dict]:
    out = []
    for x in facts.get("indices") or []:
        price = _num(x.get("price") if x.get("price") is not None else x.get("close"))
        out.append(
            {
                "name": x.get("name") or x.get("code") or "?",
                "price": price,
                "pct": _num(x.get("pct")),
                "amount_wan": _num(x.get("amount_wan")),
            }
        )
    return out


def _holdings(facts: dict) -> list[dict]:
    out = []
    for h in facts.get("holdings") or []:
        out.append(
            {
                "code": h.get("code"),
                "name": h.get("name") or h.get("code"),
                "category": h.get("category"),
                "basket": h.get("basket"),
                "watch": bool(h.get("watch")),
                "shares": _num(h.get("shares")),
                "cost": _num(h.get("cost")),
                "price": _num(h.get("price") if h.get("price") is not None else h.get("nav")),
                "price_date": h.get("price_date") or h.get("nav_date"),
                "price_pct": _num(h.get("price_pct") if h.get("price_pct") is not None else (h.get("est_pct") if h.get("est_pct") is not None else h.get("nav_pct"))),
                "market_value": _num(h.get("market_value")),
                "pnl": _num(h.get("pnl")),
                "pnl_pct": _num(h.get("pnl_pct")),
                "weight": _num(h.get("weight")),
            }
        )
    return out


def _wan_to_yi(v):
    if v is None:
        return None
    return round(v / 10000.0, 2)


# --------------------------------------------------------------------------- experts
def _market_analysis(question: str, facts: dict) -> str:
    idx = _indices(facts)
    if not idx:
        return "数据缺失：事实包里没有指数行情，无法做市场研判。"
    valid = [x for x in idx if x["pct"] is not None]
    up = [x for x in valid if x["pct"] > 0]
    down = [x for x in valid if x["pct"] < 0]
    flat = [x for x in valid if x["pct"] == 0]
    lines = [f"【市场研判 · {facts.get('date') or date.today().isoformat()}】"]
    for x in idx:
        pct = f"{x['pct']:+.2f}%" if x["pct"] is not None else "数据缺失"
        amt = f"，成交额 {_wan_to_yi(x['amount_wan'])} 亿" if x["amount_wan"] is not None else ""
        lines.append(f"- {x['name']}：{x['price'] if x['price'] is not None else '数据缺失'}（{pct}{amt}）")
    lines.append(f"- 强弱统计：上涨 {len(up)} / 下跌 {len(down)} / 平盘 {len(flat)}（共 {len(idx)} 个指数）")
    if valid:
        avg = sum(x["pct"] for x in valid) / len(valid)
        strong = max(valid, key=lambda x: x["pct"])
        weak = min(valid, key=lambda x: x["pct"])
        lines.append(f"- 平均涨跌 {avg:+.2f}%；最强 {strong['name']} {strong['pct']:+.2f}%，最弱 {weak['name']} {weak['pct']:+.2f}%")
        lines.append(f"- 温度读数（仅按指数均值粗分类，非预测）：{'偏强' if avg >= 0.5 else ('中性偏强' if avg > 0.1 else ('偏弱' if avg <= -0.5 else '中性偏弱' if avg < -0.1 else '中性'))}")
        # 风格：大小盘与成长/价值
        d = {x["name"]: x["pct"] for x in valid if x["pct"] is not None}
        pairs = []
        if "沪深300" in d and "中证500" in d:
            pairs.append(("大盘(沪深300) vs 中盘(中证500)", d["沪深300"], d["中证500"]))
        if "上证50" in d and "中证500" in d:
            pairs.append(("大盘价值(上证50) vs 中盘(中证500)", d["上证50"], d["中证500"]))
        if "沪深300" in d and "创业板指" in d:
            pairs.append(("价值(沪深300) vs 成长(创业板指)", d["沪深300"], d["创业板指"]))
        if "沪深300" in d and "科创50" in d:
            pairs.append(("价值(沪深300) vs 科创成长(科创50)", d["沪深300"], d["科创50"]))
        for label, a, b in pairs:
            diff = a - b
            verdict = "前者占优" if diff > 0.2 else ("后者占优" if diff < -0.2 else "基本同步")
            lines.append(f"- 相对强弱：{label} → {a:+.2f}% vs {b:+.2f}%（差 {diff:+.2f}pct，{verdict}）")
    # 近期收盘变化
    recent = facts.get("recent_index_closes") or {}
    if isinstance(recent, dict) and recent:
        changes = []
        for code, rows in recent.items():
            rows = [r for r in (rows or []) if _num(r.get("close")) is not None]
            if len(rows) >= 2:
                p0, p1 = _num(rows[0]["close"]), _num(rows[-1]["close"])
                if p0:
                    changes.append((code, (p1 / p0 - 1) * 100, len(rows)))
        if changes:
            txt = "；".join(f"{c} {v:+.2f}%（{n} 个存档日）" for c, v, n in changes[:8])
            lines.append(f"- 近几个存档日指数累计变化：{txt}")
    else:
        lines.append("- 近 5 个交易日指数收盘：数据缺失（仅有当前行情，没有历史快照）")
    lines.append("- 口径声明：以上仅为当日行情事实与粗分类读数，不预测涨跌；市场温度不等于买入信号。")
    return "\n".join(lines)


def _technical_analysis(question: str, facts: dict) -> str:
    techs = facts.get("etf_tech") or []
    lines = [f"【技术分析 · {facts.get('date') or date.today().isoformat()}】"]
    if not techs:
        lines.append("数据缺失：事实包里没有 etf_tech（场内参考 ETF 技术指标），无法做场内技术面分析。")
        return "\n".join(lines)
    lines.append("口径：以下技术读数取自各场外基金对应的场内参考 ETF 的日K（前复权，120 根）；场外基金按净值申购赎回，走势同源但净值略滞后。")
    lines.append("- 技术面结论只给「趋势状态 / 动能 / 量能 / 关键位」，不预测确定性涨跌；不构成买卖指令。")

    def _f(v, d=2):
        return "数据缺失" if v is None else (f"{v:.{d}f}" if isinstance(v, (int, float)) else str(v))

    for t in techs:
        fname = t.get("fund_name") or t.get("fund_code")
        if not t.get("etf_code") or t.get("last") is None:
            lines.append(f"■ {fname}：{t.get('note') or '无对应场内ETF，不做场内技术分析'}")
            continue
        name = t.get("etf_name") or t["etf_code"]
        close = t.get("last")
        ma5, ma10, ma20, ma60 = t.get("ma5"), t.get("ma10"), t.get("ma20"), t.get("ma60")
        align = t.get("ma_align") or "数据不足"
        if align == "多头排列":
            trend = "均线多头排列（短线强于中线）"
        elif align == "空头排列":
            trend = "均线空头排列（短线弱于中线）"
        else:
            trend = "均线纠缠（方向未明，震荡格局）"
        if ma20 is not None and close is not None:
            trend += f"，现价{'站上' if close >= ma20 else '跌破'} MA20（{t.get('vs_ma20_pct'):+.2f}%）"
        if ma60 is not None and close is not None:
            trend += f"、{'站上' if close >= ma60 else '跌破'} MA60（{t.get('vs_ma60_pct'):+.2f}%）"
        macd = t.get("macd") or {}
        dif, dea, hist, hprev = macd.get("dif"), macd.get("dea"), macd.get("hist"), macd.get("hist_prev")
        mom = "MACD 数据缺失"
        if dif is not None and dea is not None:
            cross = ""
            if hprev is not None and hist is not None:
                if hprev < 0 <= hist:
                    cross = "，刚形成金叉（绿转红）"
                elif hprev > 0 >= hist:
                    cross = "，刚形成死叉（红转绿）"
                elif hist >= 0 and hist > hprev:
                    cross = "，红柱放大"
                elif hist >= 0:
                    cross = "，红柱缩短"
                elif hist < hprev:
                    cross = "，绿柱缩短"
                else:
                    cross = "，绿柱放大"
            mom = f"{'DIF 在 DEA 上方（多头）' if dif >= dea else 'DIF 在 DEA 下方（空头）'}{cross}，DIF {dif:.4f} / DEA {dea:.4f} / 柱 {hist:.4f}"
        rsi = t.get("rsi14")
        rsi_txt = "数据缺失" if rsi is None else (f"{rsi:.1f}（{'超买区，追高性价比低' if rsi >= 70 else '超卖区，或有技术性反抽' if rsi <= 30 else '偏强区' if rsi >= 55 else '偏弱区' if rsi <= 45 else '中性区'}）")
        vr = t.get("vol_ratio5")
        vr_txt = "数据缺失" if vr is None else (f"当日量 / 前5日均量 = {vr:.2f}（{'明显放量' if vr >= 1.5 else '温和放量' if vr >= 1.1 else '缩量' if vr <= 0.7 else '平量'}）")
        pos = t.get("pos20_pct")
        pos_txt = "数据缺失" if pos is None else f"处于近20日区间 {pos:.1f}% 位置（0%=区间最低，100%=最高）"
        lines.append(
            f"■ {fname} → 场内 {name}（{t['etf_code']}）｜{t.get('as_of')} 收 {_f(close, 3)}（{(t.get('pct') if t.get('pct') is not None else 0):+.2f}%）"
        )
        lines.append(
            f"  - 趋势：{trend}；MA5 {_f(ma5, 3)} / MA10 {_f(ma10, 3)} / MA20 {_f(ma20, 3)} / MA60 {_f(ma60, 3)}"
        )
        lines.append(f"  - 动能：{mom}；RSI14 {rsi_txt}")
        lines.append(
            f"  - 量能与区间：{vr_txt}；{pos_txt}；近5/20/60日涨跌 {_f(t.get('ret5'))}% / {_f(t.get('ret20'))}% / {_f(t.get('ret60'))}%"
        )
        lines.append(
            f"  - 关键位：近20日低点（支撑）{_f(t.get('low20'), 3)}、高点（压力）{_f(t.get('high20'), 3)}；近60日低点 {_f(t.get('low60'), 3)}、高点 {_f(t.get('high60'), 3)}"
        )
    lines.append("- 解读纪律：多头排列+站上MA20+MACD多头只说明趋势偏强，不等于可以追高；空头排列+跌破MA20 更适合等企稳信号；RSI≥70 不追涨、≤30 不恐慌割；放量破位（跌破20日低点且量比>1.5）需重点提示风险；所有点位为场内ETF价格，场外基金只能按净值折算。")
    if question:
        lines.append(f"- 用户问题（供侧重）：{question[:200]}")
    return "\n".join(lines)


def _diagnose_analysis(question: str, facts: dict) -> str:
    hs = _holdings(facts)
    if not hs:
        return "数据缺失：事实包里没有持仓基金数据，无法诊断。"
    summary = facts.get("summary") or {}
    mv = [h for h in hs if h["market_value"] is not None and (h["shares"] or 0) > 0]
    lines = [f"【基金诊断 · {facts.get('date') or date.today().isoformat()}】"]
    lines.append(
        f"- 组合概览：自选 {len(hs)} 只（有效持仓 {len(mv)} 只，其中观察仓 {sum(1 for h in hs if h.get('watch'))} 只），总市值 {summary.get('total_market_value', '数据缺失')}，"
        f"总成本 {summary.get('total_cost', '数据缺失')}，浮动盈亏 {summary.get('total_pnl', '数据缺失')}"
        + (f"（{summary.get('total_pnl_pct'):+.2f}%）" if summary.get("total_pnl_pct") is not None else "")
    )
    missing = summary.get("missing_price") or [h["code"] for h in hs if h["price"] is None]
    if missing:
        lines.append(f"- 估值缺失：{', '.join(str(x) for x in missing)}（净值/价格未取到，未计入市值与盈亏）")
    # 集中度
    weighted = sorted([h for h in mv if h["weight"] is not None], key=lambda x: -x["weight"])
    if weighted:
        top3 = sum(x["weight"] for x in weighted[:3])
        lines.append(f"- 仓位集中度：前三大合计 {top3:.2f}%（" + "、".join(f"{x['name']}({x['weight']:.2f}%)" for x in weighted[:3]) + "）")
        over = [x for x in weighted if (x["weight"] or 0) > 40]
        lines.append("- 单只占比超 40% 的持仓：" + ("、".join(x["name"] for x in over) if over else "无"))
        lines.append("- 最大 5 个仓位：" + "；".join(f"{x['name']} {x['weight']:.1f}%" for x in weighted[:5]))
    # 当日涨跌
    daily = sorted([h for h in hs if h["price_pct"] is not None], key=lambda x: -x["price_pct"])
    if daily:
        lines.append("- 当日涨幅前列：" + "；".join(f"{x['name']} {x['price_pct']:+.2f}%" for x in daily[:3]))
        lines.append("- 当日跌幅前列：" + "；".join(f"{x['name']} {x['price_pct']:+.2f}%" for x in daily[-3:][::-1]))
    else:
        lines.append("- 当日涨跌：数据缺失")
    # 盈亏
    pnls = sorted([h for h in hs if h["pnl_pct"] is not None], key=lambda x: -x["pnl_pct"])
    if pnls:
        lines.append("- 累计收益率最高：" + "；".join(f"{x['name']} {x['pnl_pct']:+.2f}%" for x in pnls[:3]))
        lines.append("- 累计收益率最低：" + "；".join(f"{x['name']} {x['pnl_pct']:+.2f}%" for x in pnls[-3:][::-1]))
    # 净值日滞后
    dates = sorted({h["price_date"] for h in hs if h.get("price_date")})
    if dates:
        latest = dates[-1]
        lag = [f"{h['name']}（{h['price_date']}）" for h in hs if h.get("price_date") and h["price_date"] < latest]
        lines.append(f"- 估值日期：最新 {latest}；晚于该日才更新的：" + ("、".join(lag[:6]) if lag else "无"))
    lines.append("- 口径声明：场外基金按最新公布净值，净值日滞后属正常；诊断只描述结构，不构成买卖指令。")
    return "\n".join(lines)


def _strategy_analysis(question: str, facts: dict) -> str:
    idx = [x for x in _indices(facts) if x["pct"] is not None]
    hs = _holdings(facts)
    summary = facts.get("summary") or {}
    lines = [f"【调仓策略 · {facts.get('date') or date.today().isoformat()}】"]
    strategy_txt = facts.get("strategy")
    if isinstance(strategy_txt, str) and strategy_txt.strip():
        lines.append("- 用户策略（硬约束，与下列草案冲突时以用户策略为准）：")
        lines.append(strategy_txt.strip()[:4000])
    else:
        lines.append("- 用户策略：事实包未提供 strategy 字段（数据缺失），按通用 N1 目标与通用红线处理。")
    watch_hs = [h.get("name") or h.get("code") for h in hs if h.get("watch")]
    if watch_hs:
        lines.append("- 观察仓（不参与六篮子目标偏离与再平衡，只跟踪/小仓试水）：" + "、".join(str(x) for x in watch_hs))
    avg = sum(x["pct"] for x in idx) / len(idx) if idx else None
    lines.append("- 市场环境：" + (f"8 个指数平均 {avg:+.2f}%，" + ("偏强" if avg >= 0.5 else "偏弱" if avg <= -0.5 else "中性/震荡") if avg is not None else "数据缺失"))
    cash_pct = summary.get("cash_pct")
    cash_amt = summary.get("cash_amount")
    if cash_pct is not None:
        lines.append(f"- 现金：{cash_pct:.2f}%" + (f"（¥{cash_amt:,.0f}）" if isinstance(cash_amt, (int, float)) else ""))
    baskets = facts.get("baskets") or []
    off_band = [b for b in baskets if b.get("diff_pt") is not None and abs(b["diff_pt"]) > 10]
    if baskets:
        lines.append(
            "- 篮子 vs 目标 N1（含现金总资产口径，|偏离|>10pt 视为出带）："
            + "；".join(
                f"{b['group']} {b['actual_pct']}%→目标{b['target_pct']}%({b['diff_pt']:+.1f}pt)"
                for b in baskets if b.get("actual_pct") is not None and b.get("diff_pt") is not None
            )
        )
    # 场内参考 ETF 技术面速览（详细解读由技术分析专家给出）
    techs = [t for t in (facts.get("etf_tech") or []) if t.get("etf_code") and t.get("last") is not None]
    if techs:
        lines.append("- 场内参考ETF技术面速览（详细见技术分析专家）：")
        for t in techs:
            lines.append(
                f"  · {t.get('fund_name')}→{t.get('etf_name') or t['etf_code']}({t['etf_code']})：{t.get('ma_align') or '—'}，"
                f"现价 {t.get('last')} vs MA20 {t.get('vs_ma20_pct')}%，RSI14 {t.get('rsi14')}，"
                f"近20日 {t.get('ret20')}%，20日区间位置 {t.get('pos20_pct')}%"
            )
    else:
        lines.append("- 场内参考ETF技术面：数据缺失（无 etf_tech）")
    weighted = sorted([h for h in hs if h["weight"] is not None], key=lambda x: -x["weight"])
    top3 = sum(x["weight"] for x in weighted[:3]) if weighted else None
    if top3 is not None:
        lines.append(f"- 结构读数：前三大持仓合计 {top3:.2f}%" + ("，集中度偏高" if top3 > 60 else "，集中度尚可"))
    # 规则式方向判断（仅作参考草案，最终由 dsh 内核汇总）
    if avg is None:
        direction = "数据缺失，无法给出方向"
    elif off_band:
        direction = "结构调整（对照 N1 目标再平衡：" + "、".join(f"{b['group']}{b['diff_pt']:+.1f}pt" for b in off_band) + " 出带）"
    elif avg >= 0.5 and top3 is not None and top3 > 60:
        direction = "结构调整（市场偏强但持仓集中度高，优先考虑分散）"
    elif avg >= 0.5:
        direction = "小幅加仓 / 持有观望（市场偏强）"
    elif avg <= -0.5:
        direction = "持有观望（市场偏弱，不追跌加仓，也不恐慌减仓）"
    else:
        direction = "持有观望"
    lines.append(f"- 参考方向草案：{direction}")
    if weighted:
        lines.append("- 动作候选（条件化，仅供内核汇总）：")
        lines.append("  1) 若市场温度继续偏强且单只占比 >40%，可考虑将该只按 5%-10% 区间小幅减仓；")
        lines.append("  2) 若持仓中当日跌幅 >3% 的品种为长期定投标的，按 T 日 15:00 前提交按当日净值、之后顺延的规则自行核对时点；")
        if cash_pct is not None:
            if cash_pct >= 15:
                lines.append(f"  3) 现金 {cash_pct:.1f}% 较充裕：可优先用现金分批补低配篮子（如红利/黄金/宽基），单日不超过 profile.rules.daily_budget；")
            elif cash_pct < 5:
                lines.append(f"  3) 现金仅 {cash_pct:.1f}%：不建议给具体买入金额，先以存量再平衡为主；")
            else:
                lines.append(f"  3) 现金 {cash_pct:.1f}%：买入金额应受现金与 daily_budget 双重约束；")
        else:
            lines.append("  3) 现金比例未知时，不建议给具体买入金额。")
    lines.append("- 硬约束：场外基金未知价、T+1 确认；不给精确金额、不承诺收益、不推荐自选之外的新基金。")
    return "\n".join(lines)


def _risk_analysis(question: str, facts: dict) -> str:
    lines = [f"【风控复核 · {facts.get('date') or date.today().isoformat()}】"]
    advs = facts.get("recent_advices") or []
    today = facts.get("date") or date.today().isoformat()
    strat = [a for a in advs if a.get("role") == "调仓策略" and a.get("date") == today]
    if not strat:
        lines.append("- 今日尚无「调仓策略」建议可复核（recent_advices 中无当天记录）。")
    else:
        text = "\n".join(str(a.get("content") or a.get("title") or "") for a in strat)
        bad = [w for w in ("必然", "肯定", "保证", "稳赚", "必涨", "一定涨", "翻倍") if w in text]
        lines.append("- 绝对化表述：" + ("、".join(bad) if bad else "未发现"))
        lines.append("- 交易约束提示：" + ("已提及 T+1/未知价" if ("T+1" in text or "未知价" in text) else "未见 T+1 / 未知价提示，存疑"))
        lines.append("- 免责声明：" + ("已包含" if "不构成投资建议" in text else "缺少「不构成投资建议」，存疑"))
    hs = _holdings(facts)
    weighted = sorted([h for h in hs if h["weight"] is not None], key=lambda x: -x["weight"])
    if weighted:
        top3 = sum(x["weight"] for x in weighted[:3])
        lines.append(f"- 集中度复核：前三大合计 {top3:.2f}%" + ("（>60%，偏高）" if top3 > 60 else "（正常范围）"))
        over = [x for x in weighted if (x["weight"] or 0) > 40]
        if over:
            lines.append("- 单只超 40% 上限：" + "、".join(f"{x['name']}({x['weight']:.2f}%)" for x in over))
    idx = [x for x in _indices(facts) if x["pct"] is not None]
    if idx:
        extreme = [x for x in idx if abs(x["pct"]) >= 2]
        lines.append("- 指数异动：" + ("、".join(f"{x['name']} {x['pct']:+.2f}%" for x in extreme) if extreme else "8 大指数单日涨跌均未超 ±2%"))
    lines.append("- 复核结论：以上为规则化检查项，请内核结合策略原文逐条判「通过/存疑/驳回」。")
    if isinstance(facts.get("strategy"), str) and facts.get("strategy").strip():
        lines.append("- 用户策略已载入事实包 strategy 字段：请核对结论是否违反其中的目标配比、每日预算、观察仓与风控红线条款。")
    return "\n".join(lines)


_ANALYZERS = {
    "market": _market_analysis,
    "technical": _technical_analysis,
    "diagnose": _diagnose_analysis,
    "strategy": _strategy_analysis,
    "risk": _risk_analysis,
}


def build_server(expert_id: str) -> MCPServer:
    meta = EXPERTS[expert_id]
    server = MCPServer(
        name=f"expert-{expert_id}",
        title=meta["name"],
        description=f"基金工作台投研专家：{meta['name']}。仅做分析研判，不下单、不构成投资建议。",
        instructions="你是基金工作台投研专家团成员，只基于传入事实包做本职维度分析，数据缺失如实说明，不虚构。",
        version="1.0.0",
    )

    @server.tool(
        name="analyze",
        description=(
            f"请【{meta['name']}】就用户问题做本职维度分析。"
            "question=用户问题（必填）；context_json 可留空，留空时自动读取基金工作台最新事实包。"
            "返回该专家的中文分析结论（含事实读数）。"
        ),
    )
    def analyze(question: str, context_json: str = "") -> str:
        try:
            ctx = json.loads(context_json) if context_json else {}
            if not isinstance(ctx, dict):
                ctx = {}
        except Exception:
            ctx = {}
        facts = _resolve_facts(ctx)
        try:
            analysis = _ANALYZERS[expert_id](question, facts)
        except Exception as ex:  # noqa: BLE001
            analysis = f"分析失败：{type(ex).__name__}: {str(ex)[:160]}"
        return json.dumps(
            {
                "ok": True,
                "expert_id": expert_id,
                "expert_name": meta["name"],
                "role": meta["role"],
                "scope": meta["scope"],
                "question": question,
                "analysis": analysis,
                "asof": facts.get("date"),
                "redline": "仅分析研判，不构成投资建议、不承诺收益、不下单。",
            },
            ensure_ascii=False,
        )

    @server.tool(
        name="market_news",
        description=(
            "获取最新财经快讯（可联网新闻源：东方财富 7×24 / 新浪财经 7×24，免费公开接口）。"
            "可传 keyword 按关键词过滤（如 ETF、央行、半导体、政策），limit 默认 30 条（最大 500），"
            "source 可选 eastmoney（默认）/ sina；要回看周末/昨夜等更早新闻把 pages 调到 2-5（东财每页100条、新浪每页50条游标翻页），"
            "结果 oldest_time 为本次取到的最早时间。返回时间、标题、摘要、链接、是否重要，"
            "用于解读消息面/热点新闻/政策；数据缺失时如实说明，不要编造。"
        ),
    )
    def market_news(keyword: str = "", limit: int = 30, source: str = "eastmoney", pages: int = 1) -> str:
        try:
            be = Path(__file__).resolve().parents[1]
            if str(be) not in sys.path:
                sys.path.insert(0, str(be))
            from app.custom import news_feed as NF

            j = NF.query(
                source=source or "eastmoney",
                limit=max(1, min(int(limit or 30), 500)),
                keyword=keyword or "",
                pages=max(1, min(int(pages or 1), 5)),
            )
            out = {k: j.get(k) for k in ("ok", "source_name", "updated_at", "oldest_time", "count")}
            out["items"] = [
                {k: x.get(k) for k in ("time", "title", "summary", "url", "important", "tags")}
                for x in (j.get("items") or [])
            ]
            return json.dumps(out, ensure_ascii=False, default=str)[:14000]
        except Exception as ex:  # noqa: BLE001
            return json.dumps({"ok": False, "error": f"{type(ex).__name__}: {str(ex)[:200]}"}, ensure_ascii=False)

    return server


def main() -> None:
    ap = argparse.ArgumentParser(description="基金工作台专家 MCP server (stdio)")
    ap.add_argument("--expert", required=True, choices=sorted(EXPERTS))
    args = ap.parse_args()
    server = build_server(args.expert)
    server.run("stdio")


if __name__ == "__main__":
    main()