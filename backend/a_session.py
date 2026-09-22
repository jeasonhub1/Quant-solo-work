# -*- coding: utf-8 -*-
"""backend/a_session.py — 同花顺风格「晨报 / 复盘」生成器

【设计意图】
  同花顺的每日总结分两套：
    · 早间（开盘前 / 早盘）—— 隔夜外盘 + 昨日回顾 + 今日消息 + 今日看点
    · 收盘（尾盘 / 盘后）—— 指数收盘 + 情绪温度 + 板块资金 + 涨停梯队 + 消息面 + 策略
  本模块按时段自动切换（也支持 ?mode=morning|evening 手动指定）：
    mode = 晨报（morning）：盘前 00:00–09:15、早盘 09:15–11:30
    mode = 复盘（evening）：午间 11:30–13:00、尾盘 13:00–14:45、
                            收盘 14:45–15:30、盘后 15:30 之后

【数据合规】
  - 全部数值来自 market_mood（东方财富延时行情 / 新浪）与已验证的公开源；
  - 取不到即「—」/「暂无数据」，绝不编造、插值或沿用过期值；
  - 事实与判断严格分开：判断性语句一律以「（判断）」标注，
    情绪评分为显式公式输出，标注「模型输出」。

【章节编号】
  用闭包计数器动态编号（一、二、三…），增删章节不会错位。
"""
import datetime as dt
from concurrent.futures import ThreadPoolExecutor

import daily_history
import market_mood

DISCLAIMER = ("以上为对公开行情的客观统计与规则化研判，仅供参考，不构成投资建议，"
              "亦非收益承诺或买卖依据。")

_CN = {1: "一", 2: "二", 3: "三", 4: "四", 5: "五", 6: "六", 7: "七",
       8: "八", 9: "九", 10: "十", 11: "十一", 12: "十二"}
_WD = ["周一", "周二", "周三", "周四", "周五", "周六", "周日"]


# ---------------------------------------------------------------- 工具
def _fp(v, digits=2):
    """涨跌幅：+1.23% / -0.45% / —"""
    if v is None:
        return "—"
    return ("%+.2f%%" % v) if digits == 2 else ("%+.1f%%" % v)


def _num(v, digits=2):
    if v is None:
        return "—"
    return ("{:,.%df}" % digits).format(v)


def _yi(v, digits=2):
    """元 → 亿元字符串。"""
    if v is None:
        return "—"
    return ("%.{}f 亿".format(digits)) % (v / 1e8)


def _wan(v):
    """元 → 亿/万 自适应（封单额等）。"""
    if v is None:
        return "—"
    if abs(v) >= 1e8:
        return "%.2f 亿" % (v / 1e8)
    return "%.0f 万" % (v / 1e4)


# ---------------------------------------------------------------- 时段判定
def session_of(now: dt.datetime = None):
    """按时段判定模式。返回 {mode, phase, title, weekday, is_trading}。

    mode: 'morning'（晨报） / 'evening'（复盘）
    """
    now = now or dt.datetime.now()
    hm = now.hour * 60 + now.minute
    wd = _WD[now.weekday()]
    if hm < 9 * 60 + 15:
        mode, phase = "morning", "盘前"
    elif hm < 11 * 60 + 30:
        mode, phase = "morning", "早盘"
    elif hm < 13 * 60:
        mode, phase = "evening", "午间"
    elif hm < 14 * 60 + 45:
        mode, phase = "evening", "尾盘"
    elif hm < 15 * 60 + 30:
        mode, phase = "evening", "收盘"
    else:
        mode, phase = "evening", "盘后"
    is_trading = (9 * 60 + 15) <= hm < (15 * 60 + 30)
    title = "A股晨报" if mode == "morning" else "A股复盘"
    return {"mode": mode, "phase": phase, "title": title,
            "weekday": wd, "is_trading": is_trading}


# ---------------------------------------------------------------- 情绪评分（显式公式）
def mood_score(breadth, limit):
    """市场情绪评分 0–100（规则化模型输出，非事实）。

    公式（各分项满分为上限，起始 50 分为中性）：
      涨跌比 r=up/down      r≥2 → +12；1.3≤r<2 → +7；1≤r<1.3 → +2；r<0.8 → -10；其余 0
      涨停家数 zt           ≥80 → +14；50–79 → +10；30–49 → +6；15–29 → 0；<15 → -8
      封板率 seal           ≥80% → +8；60–80% → +4；<60% → -6
      上涨占比 up/total     ≥70% → +16；55–70% → +9；45–55% → 0；<45% → -12
      跌停家数 dt           ≥20 → -8；10–19 → -4；其余 0
    缺省项（数据缺失）不计分，并在返回里标注 missing。
    """
    score, missing = 50, []
    if breadth and breadth.get("total"):
        up, down = breadth.get("up") or 0, breadth.get("down") or 0
        total = breadth["total"]
        r = (up / down) if down else (99.0 if up else 0.0)
        if r >= 2:
            score += 12
        elif r >= 1.3:
            score += 7
        elif r >= 1:
            score += 2
        elif r < 0.8:
            score -= 10
        if total:
            ratio = up * 100.0 / total
            if ratio >= 70:
                score += 16
            elif ratio >= 55:
                score += 9
            elif ratio >= 45:
                score += 0
            else:
                score -= 12
    else:
        missing.append("涨跌家数")

    if limit and limit.get("zt") is not None:
        zt = limit["zt"]
        if zt >= 80:
            score += 14
        elif zt >= 50:
            score += 10
        elif zt >= 30:
            score += 6
        elif zt >= 15:
            score += 0
        else:
            score -= 8
        seal = limit.get("seal_rate")
        if seal is None:
            missing.append("封板率")
        elif seal >= 80:
            score += 8
        elif seal >= 60:
            score += 4
        else:
            score -= 6
        if limit.get("dt") is not None:
            if limit["dt"] >= 20:
                score -= 8
            elif limit["dt"] >= 10:
                score -= 4
    else:
        missing.append("涨停家数")

    score = max(0, min(100, score))
    if score >= 70:
        label = "情绪偏热"
    elif score >= 55:
        label = "情绪偏暖"
    elif score >= 45:
        label = "情绪中性"
    elif score >= 30:
        label = "情绪偏冷"
    else:
        label = "情绪低迷"
    return {"score": score, "label": label, "missing": missing}


# ---------------------------------------------------------------- 片段渲染
def _idx_table(idxs):
    """核心指数 Markdown 表。"""
    out = ["| 指数 | 最新 | 涨跌幅 | 涨跌 | 成交额 |",
           "| --- | ---: | ---: | ---: | ---: |"]
    for x in idxs:
        out.append("| %s | %s | %s | %s | %s |" % (
            x.get("name") or "—",
            _num(x.get("price")),
            _fp(x.get("pct")),
            ("%+.2f" % x["chg"]) if x.get("chg") is not None else "—",
            _yi(x.get("amount"))))
    return out


def _mood_lines(breadth, limit, ms):
    """情绪温度区块。"""
    out = []
    if breadth:
        out.append("- 涨跌家数：上涨 **%d** / 下跌 **%d** / 平 %d（统计 %d 只）"
                   % (breadth.get("up") or 0, breadth.get("down") or 0,
                      breadth.get("flat") or 0, breadth.get("total") or 0))
        bm = breadth.get("by_market") or []
        if bm:
            out.append("> 分市场：%s" % "、".join(
                "%s 涨%d/跌%d %s" % (b["market"], b["up"], b["down"], _fp(b.get("pct")))
                for b in bm))
    else:
        out.append("- 涨跌家数：暂无数据")
    if limit and limit.get("zt") is not None:
        out.append("- 涨停 **%d** 家 / 跌停 **%d** 家 / 炸板 %s 家 · 封板率 %s"
                   % (limit["zt"], limit.get("dt") or 0,
                      limit.get("zb") if limit.get("zb") is not None else "—",
                      ("%.1f%%" % limit["seal_rate"]) if limit.get("seal_rate") is not None else "—"))
        if limit.get("max_lbc"):
            out.append("- 最高连板：**%s %d 板**" % (limit.get("max_lbc_name"), limit["max_lbc"]))
        if limit.get("ladder"):
            out.append("> 连板梯队：%s" % " / ".join(
                "%d板×%d" % (k, v) for k, v in list(limit["ladder"].items())[:6]))
        if limit.get("zt_by_hy"):
            out.append("> 涨停行业分布：%s" % "、".join(
                "%s %d" % (n, c) for n, c in limit["zt_by_hy"][:6]))
        if limit.get("top_fund"):
            out.append("> 封单额居前：%s" % "、".join(
                "%s %s" % (x["name"], _wan(x.get("fund"))) for x in limit["top_fund"][:4]))
    else:
        out.append("- 涨停 / 跌停：暂无数据（涨停池源暂不可达或未开盘）")
    if ms:
        out.append("> 情绪评分 **%d / 100（%s）** —— 模型输出，公式见文末说明%s"
                   % (ms["score"], ms["label"],
                      "；缺项未计分：" + "、".join(ms["missing"]) if ms["missing"] else ""))
    return out


def _flow_lines(flow, kind_cn, top=5):
    """板块资金流：净流入 / 净流出 各 top N。"""
    out = ["- **%s板块**" % kind_cn]
    rows = (flow or {}).get("rows") or []
    if not rows:
        out.append("  - 暂无数据（%s）" % ((flow or {}).get("reason") or "源暂不可达"))
        return out
    ins = [r for r in rows if (r.get("main_in") or 0) > 0][:top]
    outs = sorted([r for r in rows if (r.get("main_in") or 0) < 0],
                  key=lambda r: r.get("main_in") or 0)[:top]
    if ins:
        out.append("  - 主力净流入 TOP%d：%s" % (len(ins), "、".join(
            "%s %s（%s）" % (r["name"], _yi(r.get("main_in")),
                            _fp(r.get("pct"))) for r in ins)))
    else:
        out.append("  - 主力净流入：暂无净流入板块")
    if outs:
        out.append("  - 主力净流出 TOP%d：%s" % (len(outs), "、".join(
            "%s %s（%s）" % (r["name"], _yi(r.get("main_in")),
                            _fp(r.get("pct"))) for r in outs)))
    return out


def _news_lines(news, n=8, since=None):
    out = []
    if not news:
        out.append("- 暂无数据：快讯源暂不可达，本模块不编造消息")
        return out
    for x in news[:n]:
        line = "- %s %s" % (x.get("time") or "—", x.get("title"))
        out.append(line)
    return out


def _prev_review_lines(prev):
    """晨报用的「上一交易日回顾」（来自归档快照，全为真实存档值）。"""
    out = []
    if not prev:
        out.append("- 暂无数据：尚未积累上一交易日归档快照")
        return out
    m = prev.get("metrics") or {}
    out.append("> 口径：%s 已存档快照（来源 %s）" % (prev.get("date"), prev.get("source") or "—"))
    for x in (m.get("indices") or [])[:5]:
        out.append("- %s %s %s" % (x.get("name"),
                                   _num(x.get("price")), _fp(x.get("pct"))))
    if m.get("turnover") is not None:
        out.append("- 两市成交：%s" % _yi(m["turnover"] * 1e8))
    b = m.get("breadth")
    if b:
        seg = "涨 %d / 跌 %d" % (b.get("up") or 0, b.get("down") or 0)
        if b.get("limitUp") is not None:
            seg += " · 涨停 %d" % b["limitUp"]
        if b.get("limitDown") is not None:
            seg += " / 跌停 %d" % b["limitDown"]
        out.append("- 市场宽度：%s" % seg)
    lim = m.get("limit")
    if lim and lim.get("max_lbc"):
        out.append("- 最高连板：%s %d 板" % (lim.get("max_lbc_name") or "—", lim["max_lbc"]))
    fl = [x for x in (m.get("sector_flow") or []) if (x.get("main_in") or 0) > 0][:3]
    if fl:
        out.append("- 资金主线：%s" % "、".join(
            "%s %s" % (x["name"], _yi(x.get("main_in"))) for x in fl))
    return out


# ---------------------------------------------------------------- 主入口
def build_session_report(mode: str = "auto", user: str = None,
                         as_of: str = None, include_custom: bool = True,
                         skip_ap_indices: bool = False,
                         archive: bool = True,
                         include_global: bool = True) -> dict:
    """生成同花顺风格「晨报 / 复盘」。

    mode: auto（按时段）| morning（晨报）| evening（复盘）
    include_global=False 时跳过海外小节（晨报「隔夜外盘与商品」、
    复盘「外围市场」）—— 供 /daily A股页使用，海外内容统一迁到 /overseas。
    默认 True，推送行为完全不变。
    返回 {ok, mode, phase, title, date, as_of, markdown, ...}
    """
    now = dt.datetime.now()
    date = now.strftime("%Y-%m-%d")
    as_of = as_of or (now.strftime("%Y-%m-%d %H:%M") + " (HKT)")
    ses = session_of(now)
    if mode in ("morning", "evening") and mode != ses["mode"]:
        # 手动指定模式与当前时段不符时，改写时段标签，避免「复盘·早盘」这类自相矛盾的标题
        ses["mode"] = mode
        ses["title"] = "A股晨报" if mode == "morning" else "A股复盘"
        ses["phase"] = ("盘中" if ses["is_trading"]
                        else ("盘前" if now.hour < 9 else "盘后"))
    mode = ses["mode"]

    # ── 并行取数（各路独立容错，互不阻塞）──
    def _g(fn, default):
        try:
            v = fn()
            return v if v is not None else default
        except Exception:
            return default

    with ThreadPoolExecutor(max_workers=6) as ex:
        f_idx = ex.submit(_g, market_mood.get_indices, [])
        f_brd = ex.submit(_g, market_mood.get_breadth, None)
        f_lim = ex.submit(_g, market_mood.get_limit_stats, None)
        f_fhy = ex.submit(_g, lambda: market_mood.get_sector_flow("hy", 40),
                          {"ok": False, "rows": []})
        f_fgn = ex.submit(_g, lambda: market_mood.get_sector_flow("gn", 40),
                          {"ok": False, "rows": []})
        f_news = ex.submit(_g, lambda: market_mood.get_news(14, 16), [])
        f_glb = ex.submit(_g, market_mood.get_global, [])
        f_us = ex.submit(_g, _us_sectors, None)
    idxs = f_idx.result()
    breadth = f_brd.result()
    limit = f_lim.result()
    fhy, fgn = f_fhy.result(), f_fgn.result()
    news, glob = f_news.result(), f_glb.result()
    us = f_us.result()

    ms = mood_score(breadth, limit)

    lines = []
    n = [0]

    def sec(title):
        n[0] += 1
        return "## %s、%s" % (_CN.get(n[0], str(n[0])), title)

    lines.append("# %s · %s（%s）· %s" % (ses["title"], date, ses["weekday"], ses["phase"]))
    lines.append("> 数据时间 %s · 来源：东方财富（延时行情）／新浪财经 · "
                 "仅供参考，不构成投资建议。" % as_of)

    close_note = "" if ses["phase"] in ("收盘", "盘后") else "（盘中快照，非全日收盘口径）"

    # ══════════════════ 晨报 ══════════════════
    if mode == "morning":
        if include_global:
            # 一、隔夜外盘与商品
            lines.append(sec("隔夜外盘与商品"))
            if glob:
                for grp in ("美股", "欧股", "亚太", "商品", "汇率"):
                    items = [x for x in glob if x["group"] == grp]
                    if items:
                        lines.append("- **%s**：%s" % (grp, "、".join(
                            "%s %s %s" % (x["name"], _num(x.get("price")),
                                          _fp(x.get("pct")))
                            for x in items)))
                lines.append("> 美债 10Y 收益率：暂无数据"
                             "（本工作台暂无稳定免费源，不做填充）")
            else:
                lines.append("- 暂无数据：外盘行情源暂不可达")
            if us:
                lines.append("> 美股行业（%s）：%s" % (us.get("phase_cn") or "—", "、".join(
                    "%s %s" % (x.get("cn"), _fp(x.get("pct")))
                    for x in (us.get("sectors") or [])[:5])))
        else:
            lines.append("> 隔夜外盘与海外行情已独立成页，见 [海外板块](/overseas)。")

        # 二、上一交易日回顾
        lines.append(sec("上一交易日回顾"))
        prev = daily_history.load_prev(date)
        lines.extend(_prev_review_lines(prev))

        # 三、今晨消息面
        lines.append(sec("消息面（近 16 小时快讯）"))
        lines.extend(_news_lines(news, 10))

        # 四、今日盘面
        lines.append(sec("今日盘面%s" % ("（实时）" if ses["is_trading"] else "（开盘前瞻）")))
        if ses["is_trading"]:
            if idxs:
                lines.extend(_idx_table(idxs))
                lines.append("> %s" % close_note.strip("（）"))
            else:
                lines.append("- 暂无数据：盘中指数未取到")
            if breadth:
                lines.append("- 实时涨跌家数：涨 %d / 跌 %d / 平 %d · 两市成交 %s"
                             % (breadth.get("up") or 0, breadth.get("down") or 0,
                                breadth.get("flat") or 0, _yi(breadth.get("amount"))))
            if limit and limit.get("zt") is not None:
                lines.append("- 实时涨停 %d 家 / 跌停 %d 家 · 封板率 %s"
                             % (limit["zt"], limit.get("dt") or 0,
                                ("%.1f%%" % limit["seal_rate"]) if limit.get("seal_rate") is not None else "—"))
        else:
            lines.append("- 尚未开盘（09:15 集合竞价开始）。开盘后本页自动切换为实时盘面。")
            if prev:
                pm = prev.get("metrics") or {}
                if pm.get("indices"):
                    lines.append("> 昨收：%s" % "、".join(
                        "%s %s" % (x.get("name"), _num(x.get("price")))
                        for x in pm["indices"][:4]))

        # 五、今日关注方向（判断）
        lines.append(sec("今日关注方向（判断）"))
        lines.extend(_focus_lines(prev, news, fgn, fhy, ses["is_trading"]))

    # ══════════════════ 复盘 ══════════════════
    else:
        # 一、指数与市场总览
        lines.append(sec("指数与市场总览"))
        if idxs:
            lines.extend(_idx_table(idxs))
            lines.append("> %s" % close_note.strip("（）"))
        else:
            lines.append("- 暂无数据：核心指数行情未取到")
        if breadth:
            lines.append("- 两市成交 **%s** · 涨 %d / 跌 %d / 平 %d（统计 %d 只）"
                         % (_yi(breadth.get("amount")), breadth.get("up") or 0,
                            breadth.get("down") or 0, breadth.get("flat") or 0,
                            breadth.get("total") or 0))
        else:
            lines.append("- 成交额与涨跌家数：暂无数据")

        # 二、情绪温度
        lines.append(sec("情绪温度（涨停 / 跌停 / 炸板）"))
        lines.extend(_mood_lines(breadth, limit, ms))

        # 三、板块与资金主线
        lines.append(sec("板块与资金主线"))
        lines.extend(_flow_lines(fhy, "行业"))
        lines.extend(_flow_lines(fgn, "概念"))
        if not ses["is_trading"]:
            lines.append("> 盘前/盘后时段，资金流为上一交易日收盘口径（延时行情）。")
        if (fgn or {}).get("rows"):
            hot = sorted([r for r in fgn["rows"] if r.get("pct") is not None],
                         key=lambda r: -(r.get("pct") or 0))[:6]
            if hot:
                lines.append("> 概念涨幅居前：%s" % "、".join(
                    "%s %s" % (r["name"], _fp(r.get("pct"))) for r in hot))
        lines.append("> 数据来源：%s" % market_mood.SOURCE_LABEL)

        # 四、涨停梯队
        lines.append(sec("涨停梯队与题材"))
        if limit and limit.get("zt_items"):
            items = sorted(limit["zt_items"], key=lambda x: (-(x.get("lbc") or 0),
                                                             -(x.get("fund") or 0)))
            for x in items[:10]:
                lines.append("- %s %s｜%s｜%s｜封单 %s｜换手 %s"
                             % ("%d板" % x["lbc"] if x.get("lbc") else "首板",
                                x.get("name"), x.get("hybk") or "—",
                                _fp(x.get("pct"), 1), _wan(x.get("fund")),
                                ("%.1f%%" % x["turnover"]) if x.get("turnover") is not None else "—"))
            if len(items) > 10:
                lines.append("> 仅列前 10 只（共 %d 只涨停），完整榜单见涨停池源" % len(items))
        else:
            lines.append("- 暂无数据：涨停池暂不可达或未开盘")

        # 五、消息面
        lines.append(sec("消息面（近 16 小时快讯）"))
        lines.extend(_news_lines(news, 10))

        if include_global:
            # 六、外围市场
            lines.append(sec("外围市场（美股 / 欧股 / 商品）"))
            if glob:
                for grp in ("美股", "欧股", "亚太", "商品", "汇率"):
                    items = [x for x in glob if x["group"] == grp]
                    if items:
                        lines.append("- **%s**：%s" % (grp, "、".join(
                            "%s %s %s" % (x["name"], _num(x.get("price")),
                                          _fp(x.get("pct")))
                            for x in items)))
                lines.append("> 美债 10Y 收益率：暂无数据（本工作台暂无稳定免费源，不做填充）"
                             " · 数据来源：%s" % market_mood.SOURCE_LABEL)
            else:
                lines.append("- 暂无数据：外盘行情源暂不可达")
        # 海外行情已迁至 /overseas：A股页给出入口，避免读者以为漏了这块
        else:
            lines.append("> 海外板块（全球指数 / 美股板块 / 亚太 / 港股）已独立成页，"
                         "见 [海外板块](/overseas)。")

        # 七、我的自定义关注
        if user and include_custom:
            lines.extend(_custom_section(user, sec, skip_ap_indices))

        # 八、环比
        lines.append(sec("环比（vs 上一交易日）"))
        try:
            prev = daily_history.load_prev(date)
            metrics = _extract_metrics(idxs, breadth, limit, fhy, fgn, ses)
            if archive:
                daily_history.save_snapshot({
                    "date": date, "as_of": as_of,
                    "source": "%s · %s" % (market_mood.SOURCE_LABEL, ses["title"]),
                    "metrics": metrics, "markdown": None,
                }, overwrite=True)   # 当日盘中反复刷新：必须覆盖，否则环比会拿早间旧值冒充「今日」
                saved = daily_history.get(date) or {}
                ring = daily_history.compute_ring(saved, prev)
            else:
                ring = daily_history.compute_ring(
                    {"date": date, "metrics": metrics}, prev)
            if ring.get("ok"):
                lines.append("> 对比口径：本日已存档快照 vs %s 已存档快照；"
                             "缺失项标「—」，不推算。" % (ring.get("prev_date") or "上一交易日"))
                lines.extend(ring.get("lines") or [])
            else:
                lines.extend(ring.get("lines") or ["- 暂无数据"])
        except Exception as e:
            lines.append("- 环比生成失败：%s" % e)

        # 九、策略研判
        lines.append(sec("策略研判（判断，非预测）"))
        lines.extend(_strategy_lines(breadth, limit, ms, fhy, fgn, ses))

    # ── 自定义关注（晨报也输出，放在尾部）──
    if mode == "morning" and user and include_custom:
        lines.extend(_custom_section(user, sec, skip_ap_indices))

    # ── 末章：风险提示 ──
    lines.append(sec("风险提示"))
    lines.append("> " + DISCLAIMER)
    lines.append("> 数据可能存在 15 分钟级延时；分项缺失时以「暂无数据」标注，"
                 "不做任何推测或填充。情绪评分为规则化模型输出（公式：涨跌比 / 涨停数 / "
                 "封板率 / 上涨占比 / 跌停数 加权，基准 50 分），非市场事实。")

    markdown = "\n".join(lines)

    # ── 归档：回填正文（复盘已在章节内保存过指标快照）──
    if archive:
        try:
            metrics = _extract_metrics(idxs, breadth, limit, fhy, fgn, ses)
            daily_history.save_snapshot({
                "date": date, "as_of": as_of,
                "source": "%s · %s" % (market_mood.SOURCE_LABEL, ses["title"]),
                "metrics": metrics, "markdown": markdown,
            }, overwrite=True)     # 同上：当日快照随盘中刷新而更新
        except Exception:
            pass

    return {
        "ok": True,
        "mode": mode,
        "phase": ses["phase"],
        "title": ses["title"],
        "weekday": ses["weekday"],
        "date": date,
        "as_of": as_of,
        "markdown": markdown,
        "mood": ms,
        "empty": not idxs and not breadth,
        "disclaimer": DISCLAIMER,
    }


# ---------------------------------------------------------------- 子段辅助
def _us_sectors():
    """美股板块（晨报的隔夜外盘补充）。失败返回 None。"""
    try:
        import markets_us
        d = markets_us.build()
        secs = sorted((d.get("sectors") or []), key=lambda x: -(x.get("pct") or 0))
        return {"sectors": secs, "phase_cn": d.get("phase_cn"),
                "is_live": d.get("is_live")}
    except Exception:
        return None


def _focus_lines(prev, news, fgn, fhy, is_trading=True):
    """晨报「今日关注方向」—— 明确标注为判断。"""
    out = []
    srcs = []
    pm = (prev or {}).get("metrics") or {}
    hy = [x["name"] for x in (pm.get("sector_flow") or []) if (x.get("main_in") or 0) > 0][:3]
    if hy:
        srcs.append("昨日资金主线（%s）" % "、".join(hy))
    hot_gn = sorted([r for r in ((fgn or {}).get("rows") or [])
                     if r.get("pct") is not None], key=lambda r: -(r.get("pct") or 0))[:3]
    if hot_gn:
        tag = "当前概念强势" if is_trading else "上一交易日强势概念"
        srcs.append("%s（%s）" % (tag, "、".join(
            "%s %s" % (r["name"], _fp(r.get("pct"))) for r in hot_gn)))
    if srcs:
        out.append("- 关注方向（判断）：延续 %s" % "；".join(srcs))
    else:
        out.append("- 关注方向（判断）：暂无足够数据支撑方向判断，建议等待开盘后资金与涨停主线明确")
    if news:
        keys = [x["title"] for x in news[:4]]
        out.append("- 消息驱动线索（事实·快讯标题）：%s" % "；".join(keys))
    out.append("> 以上为基于公开数据的规则化推断（判断），非投资建议；"
               "开盘后以实际资金流与涨停主线为准。")
    return out


def _strategy_lines(breadth, limit, ms, fhy, fgn, ses):
    """复盘的「策略研判」—— 全部为判断，且必须可由上文数字追溯。"""
    out = []
    # ① 情绪
    if ms:
        if ms["score"] >= 70:
            advice = "评分偏高时追高性价比下降，宜等回踩确认而非追涨停板。"
        elif ms["score"] <= 30:
            advice = "评分接近情绪冰点，历史上多为分批布局窗口，但需配合资金主线确认。"
        else:
            advice = "处于中性区间，方向选择交给资金主线与个股结构。"
        out.append("- 情绪（模型输出）：评分 %d/100，%s。%s" % (ms["score"], ms["label"], advice))
    # ② 宽度
    if breadth and breadth.get("total"):
        up, down = breadth.get("up") or 0, breadth.get("down") or 0
        ratio = up * 100.0 / breadth["total"]
        if ratio >= 65:
            out.append("- 宽度（判断）：上涨占比 %.1f%%，赚钱效应扩散，"
                       "指数回调多为轮动而非系统性风险。" % ratio)
        elif ratio <= 40:
            out.append("- 宽度（判断）：上涨占比仅 %.1f%%，指数与个股背离，"
                       "警惕「指数强、持仓弱」。" % ratio)
        else:
            out.append("- 宽度（判断）：上涨占比 %.1f%%，多空均衡，"
                       "以结构性机会为主。" % ratio)
    # ③ 资金
    rows = (fhy or {}).get("rows") or []
    if rows:
        ins = [r for r in rows if (r.get("main_in") or 0) > 0]
        outs = [r for r in rows if (r.get("main_in") or 0) < 0]
        if ins and outs:
            out.append("- 资金（判断）：%d 个行业净流入 / %d 个净流出，主力共识集中在 %s；"
                       "失血方向 %s。"
                       % (len(ins), len(outs),
                          "、".join(r["name"] for r in sorted(ins, key=lambda x: -(x.get("main_in") or 0))[:2]),
                          "、".join(r["name"] for r in sorted(outs, key=lambda x: x.get("main_in") or 0)[:2])))
    # ④ 涨停结构
    if limit and limit.get("zt") is not None:
        zt, zb = limit["zt"], limit.get("zb")
        if zb is not None and (zt + zb) > 0:
            out.append("- 打板（判断）：涨停 %d / 炸板 %d，封板率 %.1f%%；%s"
                       % (zt, zb, zt * 100.0 / (zt + zb),
                          "封板率健康，题材有承接。" if zt * 100.0 / (zt + zb) >= 75
                          else "炸板偏多，追高性价比低，宜等回封或次日确认。"))
    # ⑤ 执行纪律（恒定）
    out.append("- 纪律（规则）：单一标的仓位不超总仓位 20%；跌破成本 -8% 或逻辑证伪即减；"
               "不因单日情绪评分变化而满仓进出。")
    out.append("> 本节全部为规则化判断（判断），非收益预测，也不构成买卖依据。")
    return out


def _custom_section(user, sec, skip_ap_indices):
    """我的自定义关注（复用 markets_custom，输出格式与日报一致）。"""
    out = []
    try:
        import markets_custom
        cfg = markets_custom.load_cfg(user)
        if not any((cfg.get(k) or []) for k in
                   ("us_themes", "us_stocks", "jp_stocks", "kr_stocks", "ap_indices")):
            return out
        cd = markets_custom.build_custom(user, cfg)
        out.append(sec("我的自定义关注"))
        out.append("> 以下为你在「每日复盘」自行配置的标的；仅供参考，不构成投资建议。")
        msgs = cd.get("msgs") or {}
        if msgs.get("all"):
            out.append("- 暂无数据：自定义数据暂不可用（%s）" % msgs["all"])
            return out
        th = cd.get("us_themes") or []
        if cfg.get("us_themes") and th:
            for t in th:
                ld = t.get("leader") or {}
                out.append("- 主题【%s】等权 **%s**，%d 只成分，涨 %d / 跌 %d；领涨 %s %s"
                           % (t.get("cn", ""), _fp(t.get("agg_pct")),
                              t.get("member_count", 0), t.get("up", 0), t.get("down", 0),
                              ld.get("code", "—"), _fp(ld.get("pct"))))
        for key, label, dcur in (("us_stocks", "美股个股", "USD"),
                                 ("jp_stocks", "日本个股", "JPY"),
                                 ("kr_stocks", "韩国个股", "KRW"),
                                 ("ap_indices", "亚太指数", None)):
            if not cfg.get(key) or (key == "ap_indices" and skip_ap_indices):
                continue
            items = cd.get(key) or []
            if items:
                for it in items:
                    cur = it.get("currency") or dcur
                    out.append("- %s %s（%s）**%s** %s"
                               % (label, it.get("name", ""), it.get("code", ""),
                                  _num(it.get("last")), _fp(it.get("pct"))))
            else:
                out.append("- %s：暂无数据（%s）" % (label, msgs.get(key) or "未取到行情"))
    except Exception:
        return out
    return out


def _extract_metrics(idxs, breadth, limit, fhy, fgn, ses):
    """抽取归档用的可比指标。缺失留 None；盘中成交额标记 turnover_intraday。"""
    m = {"indices": [], "sector_quotes": [], "sector_flow": [],
         "turnover": None, "breadth": None, "north": None,
         "limit": None, "turnover_intraday": None, "session": None}
    for x in (idxs or []):
        if x.get("name"):
            m["indices"].append({"name": x["name"], "price": x.get("price"),
                                 "pct": x.get("pct")})
    if breadth:
        m["turnover"] = (breadth.get("amount") / 1e8) if breadth.get("amount") else None
        m["turnover_intraday"] = ses["phase"] not in ("收盘", "盘后")
        m["breadth"] = {
            "up": breadth.get("up"), "down": breadth.get("down"),
            "flat": breadth.get("flat"),
            "limitUp": (limit or {}).get("zt"),
            "limitDown": (limit or {}).get("dt"),
        }
    if limit:
        m["limit"] = {"zt": limit.get("zt"), "dt": limit.get("dt"),
                      "zb": limit.get("zb"), "seal_rate": limit.get("seal_rate"),
                      "max_lbc": limit.get("max_lbc"),
                      "max_lbc_name": limit.get("max_lbc_name")}
    for r in ((fhy or {}).get("rows") or []):
        if r.get("name"):
            m["sector_flow"].append({"name": r["name"], "main_in": r.get("main_in"),
                                     "pct": r.get("pct")})
    for r in ((fgn or {}).get("rows") or []):
        if r.get("name"):
            m["sector_quotes"].append({"name": r["name"], "pct": r.get("pct")})
    m["session"] = {"mode": ses["mode"], "phase": ses["phase"]}
    return m


if __name__ == "__main__":
    import json
    import sys
    md = sys.argv[1] if len(sys.argv) > 1 else "auto"
    r = build_session_report(mode=md)
    print(json.dumps({k: v for k, v in r.items() if k != "markdown"},
                     ensure_ascii=False, indent=2))
    print("\n" + r["markdown"])
