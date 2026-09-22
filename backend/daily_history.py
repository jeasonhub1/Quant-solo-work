# -*- coding: utf-8 -*-
"""backend/daily_history.py — 每日日报归档与环比（day-over-day）引擎

【职责】
  1. 归档：每日生成的日报存为快照（含可比指标），滚动保留最近 7 个交易日；
  2. 环比：生成日报时，与「上一交易日已存档快照」做对比，输出环比结论。

【数据合规】
  - 仅持久化「已生成日报」里真实存在的可比指标；缺失项存 None，绝不推算/填充。
  - 同一日期多次生成时，按「数据完整度」keep-richer 合并，避免空跑覆盖富快照。
  - 归档文件：backend/daily_archive.json（人类可读，便于排查与人工复核）。

【可比指标口径（metrics）】
  indices      : [{name, price, pct}]           核心指数收盘点位 + 当日涨跌幅
  turnover     : float|None                     全市场成交额（亿元）
  breadth      : {up,down,limitUp,limitDown}|None  涨跌家数
  north        : float|None                     北向成交额（亿元）；净买入另记 net（如有）
  sector_flow  : [{name, main_in, pct}]         行业主力净流入（元，降序）→ 资金主线
  sector_quotes: [{name, pct}]                  板块代表 ETF 涨跌幅 → 板块宽度
"""
import datetime as dt
import json
import os

_HERE = os.path.dirname(os.path.abspath(__file__))
ARCHIVE_PATH = os.path.join(_HERE, "daily_archive.json")
KEEP_DAYS = 7  # 滚动保留最近 N 个交易日

# A股法定节假日（非周末的休市日）。周末由 weekday 自动排除，这里只需补节假日。
# 取不到官方日历时的兜底：快照里若完全没有成交额与涨停数据，也判定为非交易日，
# 因此即使这张表漏了某天，也不会拿休市日去当环比基线。
HOLIDAYS = {
    # 2026 年（按官方公布后补充；缺失项由「无成交数据」兜底识别）
}


def _is_trading_day(d: str) -> bool:
    """日历层面判定 A股交易日：周一至周五且不在节假日表内。"""
    try:
        day = dt.date.fromisoformat(str(d)[:10])
    except Exception:
        return True
    if day.weekday() >= 5:
        return False
    return str(d)[:10] not in HOLIDAYS


def _looks_trading(entry: dict) -> bool:
    """快照层面判定：这天到底有没有开过市。

    先按日历排除周末/节假日；再看快照里是否有真实成交数据 ——
    节假日或盘前就生成的空快照会被这一步滤掉，不会成为环比基线。
    """
    if not entry:
        return False
    if entry.get("is_trading") is False:
        return False
    m = entry.get("metrics") or {}
    return bool(m.get("turnover") or (m.get("limit") or {}).get("zt"))


# ------------------------- 读写工具 -------------------------
def _now_hkt():
    return dt.datetime.now().strftime("%Y-%m-%d %H:%M")


def _load():
    if not os.path.exists(ARCHIVE_PATH):
        return {"updated_at": None, "days": {}}
    try:
        with open(ARCHIVE_PATH, "r", encoding="utf-8") as f:
            d = json.load(f)
        if not isinstance(d.get("days"), dict):
            d["days"] = {}
        return d
    except Exception:
        return {"updated_at": None, "days": {}}


def _save(db):
    db["updated_at"] = _now_hkt()
    tmp = ARCHIVE_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(db, f, ensure_ascii=False, indent=2)
    os.replace(tmp, ARCHIVE_PATH)  # 原子写，避免半截文件


# ------------------------- 完整度评分（keep-richer） -------------------------
def _score(m):
    """数据完整度评分：用于同日期多次生成时保留更丰富的快照。"""
    if not m:
        return 0
    s = 0.0
    s += len(m.get("indices") or []) * 2.0
    if m.get("turnover") is not None:
        s += 3.0
    if m.get("breadth"):
        s += 3.0
    if m.get("north") is not None:
        s += 2.0
    s += len(m.get("sector_flow") or []) * 1.0
    s += len(m.get("sector_quotes") or []) * 0.5
    return s


# ------------------------- 公开 API -------------------------
def save_snapshot(rep: dict, overwrite: bool = False):
    """保存一份日报快照。rep = {date, as_of, source, metrics, markdown}。

    - 同一 date 已存在时，按完整度 keep-richer 合并（不降级）；
    - overwrite=True 时直接覆盖（用于「当日」盘中反复刷新：
      盘中快照必须随时间变新，否则环比会拿早上 10 点的数据冒充「今日」）；
    - 滚动保留最近 KEEP_DAYS 个交易日，超出删最旧。
    返回保存后的天数。
    """
    date = rep.get("date")
    if not date:
        return 0
    db = _load()
    days = db["days"]
    incoming = rep.get("metrics") or {}
    inc_score = _score(incoming)
    exist = days.get(date)
    if exist and not overwrite:
        # 已有更完整快照则保留旧的（但更新 as_of / markdown 若旧的为空）
        if _score(exist.get("metrics") or {}) >= inc_score:
            # 仅当旧 markdown 缺失而新有，才补上
            if not exist.get("markdown") and rep.get("markdown"):
                exist["markdown"] = rep["markdown"]
                exist["as_of"] = rep.get("as_of", exist.get("as_of"))
                _save(db)
            return len(days)
        # 否则用新快照覆盖（更完整）
    days[date] = {
        "date": date,
        "as_of": rep.get("as_of"),
        "source": rep.get("source"),
        "metrics": incoming,
        "markdown": rep.get("markdown"),
        "score": inc_score,
        "is_trading": _is_trading_day(date),
    }
    # 滚动裁剪：按「交易日」计数保留最近 KEEP_DAYS 个交易日
    # （周末/休市日不计入，否则一周只存得下 3-4 个真正的交易日）
    ordered = sorted(days.keys(), reverse=True)
    keep, seen = [], 0
    for d in ordered:
        keep.append(d)
        if _looks_trading(days[d]):
            seen += 1
            if seen >= KEEP_DAYS:
                break
        if len(keep) >= KEEP_DAYS + 14:      # 安全阀：极端情况下也不无限增长
            break
    for old in ordered[len(keep):]:
        days.pop(old, None)
    _save(db)
    return len(days)


def get(date: str):
    """取某日期完整快照（含 markdown）；无则返回 None。"""
    db = _load()
    return db["days"].get(date)


def load_prev(date: str, trading_only: bool = True):
    """取「早于 date」的最近一份**交易日**快照；无则返回 None。

    trading_only=True（默认）时跳过周末与休市日的空快照 ——
    否则周一的环比基线会取到周日那份（压根没开盘、无成交额）的存档。
    """
    db = _load()
    days = db["days"]
    cands = sorted([d for d in days.keys() if d < date], reverse=True)
    if trading_only:
        for d in cands:
            if _looks_trading(days[d]):
                return days[d]
        return None
    return days[cands[0]] if cands else None


def list_recent(n: int = KEEP_DAYS, trading_only: bool = True):
    """最新在前的近期快照摘要列表，每条附带「与上一交易日环比」结构化结论。

    trading_only=True（默认）只列真正开过市的日子 —— 用户要的是「一周交易日」，
    不是「一周日历天」。
    """
    db = _load()
    days = db["days"]
    ordered = sorted(days.keys(), reverse=True)
    picked = []
    for d in ordered:
        e = days[d]
        if trading_only and not _looks_trading(e):
            continue
        picked.append(d)
        if len(picked) >= n:
            break
    if not picked and trading_only:            # 兜底：全是休市日时也别返回空页
        picked = ordered[:n]
    out = []
    for d in picked:
        entry = days[d]
        ring = compute_ring(entry, load_prev(d))
        out.append({
            "date": d,
            "as_of": entry.get("as_of"),
            "source": entry.get("source"),
            "is_trading": _looks_trading(entry),
            "has_markdown": bool(entry.get("markdown")),
            "ring": ring,
        })
    return out


# ------------------------- 环比计算 -------------------------
def _fmt_yi(v):
    if v is None:
        return "—"
    return "%.2f 亿" % v


def _fmt_pct(v):
    if v is None:
        return "—"
    return "%+.2f%%" % v


def compute_ring(today, prev):
    """计算今日快照相对昨日快照的环比。

    入参为归档条目（含 metrics）。返回：
      {ok, prev_date, lines:[markdown 行], idx_delta:[...], turnover_delta,
       breadth_delta, north_delta, mainline_in:[...], mainline_out:[...]}
    缺失项标「—」，不做任何推算。
    """
    if not today:
        return {"ok": False, "reason": "无今日快照"}
    tm = (today.get("metrics") or {})
    if not prev:
        return {"ok": False, "prev_date": None,
                "lines": ["⏳ 首日报暂无前一日基线，环比将于次日日报生成后自动出现；"
                          "可查看「一周日报」归档了解历史。"],
                "idx_delta": [], "turnover_delta": None, "breadth_delta": None,
                "north_delta": None, "mainline_in": [], "mainline_out": []}
    pm = (prev.get("metrics") or {})
    prev_date = prev.get("date")
    lines = []
    idx_delta = []

    # ① 核心指数：收盘点位 Δ + 涨跌幅对比
    t_idx = {x["name"]: x for x in (tm.get("indices") or []) if x.get("name")}
    p_idx = {x["name"]: x for x in (pm.get("indices") or []) if x.get("name")}
    for nm, t in t_idx.items():
        p = p_idx.get(nm)
        tprice = t.get("price")
        tpct = t.get("pct")
        if p is None:
            lines.append("- %s：今日 %s %s；昨日暂无" %
                         (nm, ("%.2f" % tprice) if tprice is not None else "—", _fmt_pct(tpct)))
            idx_delta.append({"name": nm, "price": tprice, "pct": tpct,
                              "prev_price": None, "prev_pct": None})
            continue
        pprice = p.get("price")
        ppct = p.get("pct")
        parts = []
        if tprice is not None and pprice is not None:
            d = tprice - pprice
            dpct = (d / pprice * 100) if pprice else None
            parts.append("Δ %+.2f（%s）" % (d, _fmt_pct(dpct)))
        else:
            parts.append("点位 —")
        lines.append("- %s：今日 %s %s → 昨日 %s %s；%s" %
                      (nm,
                       ("%.2f" % tprice) if tprice is not None else "—", _fmt_pct(tpct),
                       ("%.2f" % pprice) if pprice is not None else "—", _fmt_pct(ppct),
                       "、".join(parts)))
        idx_delta.append({"name": nm, "price": tprice, "pct": tpct,
                          "prev_price": pprice, "prev_pct": ppct,
                          "delta": (tprice - pprice) if (tprice is not None and pprice is not None) else None})

    # ② 成交额
    tt, pt = tm.get("turnover"), pm.get("turnover")
    turnover_delta = None
    # 盘中口径提示：任一侧为「未收盘快照」时成交额与全日不可直接比，
    # 必须显式标注，否则会把「10 点的半日量」误读成放量/缩量。
    intraday = bool(tm.get("turnover_intraday") or pm.get("turnover_intraday"))
    warn = "（⚠ 含盘中快照，非全日口径，仅供方向参考）" if intraday else ""
    if tt is not None and pt is not None and pt:
        d = tt - pt
        dpct = d / pt * 100
        turnover_delta = {"today": tt, "prev": pt, "delta": d, "pct": dpct,
                          "intraday": intraday}
        lines.append("- 成交额：%s → %s，Δ %s（%s）%s" %
                     (_fmt_yi(tt), _fmt_yi(pt), _fmt_yi(d), _fmt_pct(dpct), warn))
    else:
        lines.append("- 成交额：%s → %s%s" % (_fmt_yi(tt), _fmt_yi(pt), warn))

    # ③ 涨跌家数
    tb, pb = tm.get("breadth"), pm.get("breadth")
    breadth_delta = None
    if tb and pb:
        du, dd = tb.get("up"), tb.get("down")
        pu, pd = pb.get("up"), pb.get("down")
        parts = []
        if du is not None and pu is not None:
            parts.append("上涨 %d→%d（Δ %+d）" % (pu, du, du - pu))
        if dd is not None and pd is not None:
            parts.append("下跌 %d→%d（Δ %+d）" % (pd, dd, dd - pd))
        if parts:
            breadth_delta = {"today_up": du, "today_down": dd,
                             "prev_up": pu, "prev_down": pd}
            lines.append("- 涨跌家数：" + "；".join(parts))
    else:
        tstr = ("涨 %d/跌 %d" % (tb["up"], tb["down"])) if tb else "—"
        pstr = ("涨 %d/跌 %d" % (pb["up"], pb["down"])) if pb else "—"
        lines.append("- 涨跌家数：%s → %s" % (tstr, pstr))

    # ④ 北向成交额
    tn, pn = tm.get("north"), pm.get("north")
    north_delta = None
    if tn is not None and pn is not None:
        north_delta = {"today": tn, "prev": pn, "delta": tn - pn}
        lines.append("- 北向成交额：%s → %s（Δ %s）" %
                     (_fmt_yi(tn), _fmt_yi(pn), _fmt_yi(tn - pn)))
    else:
        lines.append("- 北向成交额：%s → %s" % (_fmt_yi(tn), _fmt_yi(pn)))

    # ⑤ 资金主线（行业主力净流入 top3）变化
    t_flow = sorted([x for x in (tm.get("sector_flow") or []) if (x.get("main_in") or 0) > 0],
                    key=lambda x: -(x.get("main_in") or 0))[:3]
    p_flow = sorted([x for x in (pm.get("sector_flow") or []) if (x.get("main_in") or 0) > 0],
                    key=lambda x: -(x.get("main_in") or 0))[:3]
    t_names = [x["name"] for x in t_flow]
    p_names = [x["name"] for x in p_flow]
    mainline_in = [n for n in t_names if n not in p_names]
    mainline_out = [n for n in p_names if n not in t_names]
    if t_names or p_names:
        line = "- 资金主线：今日 %s → 昨日 %s" % (
            "、".join(t_names) or "—", "、".join(p_names) or "—")
        if mainline_in:
            line += "；🆕新晋 %s" % "、".join(mainline_in)
        if mainline_out:
            line += "；⬇退出 %s" % "、".join(mainline_out)
        lines.append(line)

    # ⑥ 板块宽度（代表 ETF 涨/跌板块数）
    tsq = tm.get("sector_quotes") or []
    psq = pm.get("sector_quotes") or []
    if tsq or psq:
        tu = sum(1 for x in tsq if (x.get("pct") or 0) > 0)
        pu = sum(1 for x in psq if (x.get("pct") or 0) > 0)
        td = sum(1 for x in tsq if (x.get("pct") or 0) < 0)
        pd = sum(1 for x in psq if (x.get("pct") or 0) < 0)
        # 两侧板块数量可能不同（如 40 vs 10），单看绝对数会误导，故并列「上涨占比」
        def _w(u, d, tot):
            if not tot:
                return "涨 %d/跌 %d" % (u, d)
            return "涨 %d/跌 %d（共 %d，上涨占比 %.0f%%）" % (u, d, tot, u * 100.0 / tot)
        if tsq and psq:
            lines.append("- 板块宽度：%s → 昨 %s" % (_w(tu, td, len(tsq)), _w(pu, pd, len(psq))))
        else:
            lines.append("- 板块宽度：%s → 昨 %s" %
                         (_w(tu, td, len(tsq)), _w(pu, pd, len(psq)) if psq else "—"))

    return {"ok": True, "prev_date": prev_date, "lines": lines,
            "idx_delta": idx_delta, "turnover_delta": turnover_delta,
            "breadth_delta": breadth_delta, "north_delta": north_delta,
            "mainline_in": mainline_in, "mainline_out": mainline_out}


if __name__ == "__main__":
    print("archive:", ARCHIVE_PATH, "keep_days:", KEEP_DAYS)
    print(json.dumps(list_recent(7), ensure_ascii=False, indent=2))
