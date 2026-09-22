# -*- coding: utf-8 -*-
"""把 build_checkup() 的结果渲染成「持仓体检」单页 HTML。

数值缺失一律渲染「—」，绝不拿 0 或随机数顶替。
涨红跌绿：up=盈利/上涨（红），down=亏损/下跌（绿）；判断徽章沿用同一语义。
"""
from __future__ import annotations

import json

from checkup_tpl import TPL

BADGE = {"减仓": ("建议减仓", "b-down"), "减仓次级": ("偏弱·减仓次级", "b-warn"),
         "持有": ("继续持有", "b-mid"), "保留": ("保留/可加", "b-up"),
         "观察": ("数据不足·观察", "b-gray")}


def _fm(v, d=2):
    return "—" if v is None else ("%%.%df" % d) % v


def _pct(v, d=2, suf="%"):
    """带涨跌着色的百分比。"""
    if v is None:
        return "—"
    cls = "up" if v > 0 else ("down" if v < 0 else "")
    return '<span class="%s">%+.{}f%s</span>'.format(d) % (cls, v, suf) if cls else \
        '<span>%+.{}f%s</span>'.format(d) % (v, suf)


def _money(v):
    if v is None:
        return "—"
    if abs(v) >= 10000:
        return "%.2f万" % (v / 10000.0)
    return "%.0f" % v


def _cls(v):
    return "up" if (v or 0) > 0 else ("down" if (v or 0) < 0 else "")


def _money_pnl(v):
    if v is None:
        return "—"
    return '<span class="%s">%s%s</span>' % (_cls(v), "+" if v > 0 else "", _money(v))


def _score_color(s):
    if s is None:
        return "#8797ad"
    t = max(0, min(100, s)) / 100.0
    r = int(19 + (246 - 19) * t)
    g = int(192 * (1 - t) + 70 * t)
    b = int(138 * (1 - t) + 93 * t)
    return "rgb(%d,%d,%d)" % (r, g, b)


def _srcbar(d):
    """顶部「这次诊断的到底是谁的持仓」说明条 —— 数据归属必须让用户一眼看见。"""
    s = d.get("source") or {}
    kind = s.get("type") or "sample"
    note = s.get("note") or ""
    who = {"holdings": "账号 <b>%s</b> 的真实持仓" % (s.get("user") or "—"),
           "watchlist": "账号 <b>%s</b> 的自选股" % (s.get("user") or "—"),
           "codes": "URL 临时持仓",
           "sample": "公开样例持仓"}.get(kind, "公开样例持仓")
    return '<div class="srcbar %s"><span class="who">%s</span>%s</div>' % (kind, who, note)


def _empty_html(d):
    """持仓为空时的引导页（不套主模板，避免图表取不到数据报错）。"""
    s = d.get("source") or {}
    return (
        '<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        '<title>持仓体检 · 暂无持仓</title><style>'
        'body{margin:0;background:#0b0e14;color:#e6ecf5;'
        'font:15px/1.8 -apple-system,"PingFang SC","Microsoft YaHei",sans-serif}'
        '.wrap{max-width:680px;margin:8vh auto;padding:0 18px}'
        '.box{background:#121826;border:1px solid #242c3d;border-radius:14px;padding:22px 24px}'
        'h1{font-size:19px;margin:0 0 10px}p{color:#c3cddc;margin:10px 0}'
        '.mut{color:#8797ad;font-size:13px}a{color:#5aa9ff}'
        'ol{color:#c3cddc;padding-left:20px}ol li{margin:6px 0}'
        'code{background:#1b2333;padding:2px 7px;border-radius:5px;color:#9fd0ff;font-size:13px}'
        '</style></head><body><div class="wrap"><div class="box">'
        '<h1>持仓体检 · 暂无可诊断标的</h1>'
        '<p>%s</p>'
        '<p class="mut">正确用法：到工作台「资产」页录入持仓（代码 + 份额 + 成本），'
        '本页会自动读取并逐只诊断，无需手工填代码。</p>'
        '<ol><li>打开 <a href="/">工作台</a> 并登录</li>'
        '<li>进入「资产」→ 持仓，添加你的股票 / 基金，填好份额与成本</li>'
        '<li>重新打开本页（本机已登录时会自动带上登录态）</li></ol>'
        '<p class="mut">也可以先用 URL 参数临时试算：'
        '<code>/checkup?codes=sh600519:100:1600,sz300750:200:180</code>'
        '（格式 代码:份额:成本，逗号分隔）。</p>'
        '<p class="mut">%s</p>'
        '</div></div></body></html>'
        % (s.get("note") or "未获取到持仓数据。", d.get("disclaimer") or ""))


# --------------------------------------------------------------------------- 片段
def _cards(d):
    p = d["portfolio"]
    hs = d["holdings"]
    tot_cost = sum((h["cost"] or 0) * h["shares"] for h in hs)
    mv = p["total_mv"]
    pl = mv - tot_cost if mv else None
    plp = (pl / tot_cost * 100) if (tot_cost and pl is not None) else None
    ncut = sum(1 for h in hs if h["verdict"]["action"] in ("减仓", "减仓次级"))
    rk = p["risk"]
    ew = p.get("equal_weight")          # 未录份额/成本 → 等权模拟
    if ew:
        mv_cell = ("持仓市值", '<span class="mut">等权模拟</span>',
                   "未录入份额 · 权重按 %d 只等权" % len(hs))
        pl_cell = ("浮动盈亏", '<span class="mut">需成本价</span>',
                   "录入份额与成本后自动计算")
    else:
        mv_cell = ("组合市值", _money(mv),
                   "%d 只标的 · 成本 %s" % (len(hs), _money(tot_cost)))
        pl_cell = ("浮动盈亏",
                   '<span class="%s">%s</span>'
                   % (_cls(pl), ("+" if (pl or 0) > 0 else "") + _money(pl)),
                   _pct(plp) if plp is not None else "—")
    cells = [
        mv_cell, pl_cell,
        ("组合综合评分", _fm(rk.get("score"), 1), "0-100，越高越健康"),
        ("年化波动 / 最大回撤", "%s / %s" % (_fm(rk.get("vol"), 1), _fm(rk.get("mdd"), 1)),
         "Beta %s（对沪深300）" % _fm(rk.get("beta"), 2)),
        ("建议处理标的", "%d 只" % ncut, "最大单一仓位 %s" % _fm(p.get("cr1"), 1) + "%"),
    ]
    out = ['<div class="cards">']
    for k, v, s in cells:
        out.append('<div class="kpi"><div class="k">%s</div><div class="v">%s</div>'
                   '<div class="s">%s</div></div>' % (k, v, s))
    out.append("</div>")
    return "".join(out)


def _overview(d):
    rows = ['<div class="tblwrap"><table><thead><tr>'
            "<th>标的</th><th>类型</th><th>现价</th><th>日涨跌</th><th>持仓市值</th>"
            "<th>权重</th><th>浮动盈亏</th><th>1年分位</th><th>评分</th><th>判断</th>"
            "</tr></thead><tbody>"]
    for h in d["holdings"]:
        bt, bc = BADGE.get(h["verdict"]["action"], (h["verdict"]["text"], "b-gray"))
        sc = h["score"]["total"]
        rows.append(
            "<tr><td><b>%s</b><br><span class='cd' style='color:var(--sub);font-size:11.5px'>%s</span></td>"
            "<td>%s</td><td class='num'>%s</td><td>%s</td><td class='num'>%s</td>"
            "<td class='num'>%s</td><td>%s</td><td class='num'>%s</td>"
            "<td class='num' style='color:%s;font-weight:700'>%s</td>"
            "<td><span class='badge %s'>%s</span></td></tr>"
            % (h["name"], h["code"], "基金" if h["type"] == "etf" else "股票",
               _fm(h["price"], 3), _pct(h["chg"]), _money(h["mv"]),
               _fm(h["weight"], 1) + "%" if h["weight"] is not None else "—",
               _pct(h["pnl"]),
               _fm(h["raw"].get("pct1y"), 0) + "%" if h["raw"].get("pct1y") is not None else "—",
               _score_color(sc), _fm(sc, 1), bc, bt))
    rows.append("</tbody></table></div>")
    return "".join(rows)


def _dim_card(name, score, weight, note):
    if score is None:
        bar, col, txt = "0", "#8797ad", "—"
    else:
        bar = "%.1f" % (score / weight * 100)
        col = _score_color(score / weight * 100)
        txt = "%.1f / %d" % (score, weight)
    return ('<div class="dim"><div class="dn"><span>%s</span>'
            '<span style="color:%s;font-weight:700">%s</span></div>'
            '<div class="ds" style="color:%s">%s</div>'
            '<div class="db"><i style="width:%s%%;background:%s"></i></div>'
            '<div class="dx">%s</div></div>' % (name, col, txt, col, txt, bar, col, note or "—"))


def _conclusion(h):
    """一句话结论：抓最弱维度 + 最强维度 + 硬信号。"""
    parts = [p for p in h["score"]["parts"] if p["score"] is not None]
    sc = h["score"]["total"]
    if not parts:
        return "当前数据源不足，暂不给出判断，建议人工复核。"
    weak = min(parts, key=lambda p: p["score"] / p["weight"])
    strong = max(parts, key=lambda p: p["score"] / p["weight"])
    sig = h["signals"]
    seg = []
    seg.append("最弱项是<b>%s</b>（%.1f/%d，%s）" % (weak["name"], weak["score"],
                                                    weak["weight"], weak["note"]))
    if strong["name"] != weak["name"]:
        seg.append("相对强项是<b>%s</b>（%s）" % (strong["name"], strong["note"]))
    if sig:
        seg.append("触发 %d 项减仓信号：%s" % (len(sig), "、".join(s["name"] for s in sig)))
    else:
        seg.append("未触发硬性减仓信号")
    tail = {"减仓": "综合 <b>%.1f 分</b>，<b>建议优先减仓</b>。" % sc if sc is not None else "",
            "减仓次级": "综合 <b>%.1f 分</b>，<b>偏弱，建议减仓次级处理</b>。" % sc if sc is not None else "",
            "持有": "综合 <b>%.1f 分</b>，<b>继续持有观察</b>。" % sc if sc is not None else "",
            "保留": "综合 <b>%.1f 分</b>，<b>可保留，回踩不破位可考虑加</b>。" % sc if sc is not None else ""}.get(
        h["verdict"]["action"], "")
    return "；".join(seg) + "。" + tail


def _holds(d):
    out = []
    for h in d["holdings"]:
        bt, bc = BADGE.get(h["verdict"]["action"], (h["verdict"]["text"], "b-gray"))
        out.append('<div class="hold">')
        out.append('<div class="hh"><span class="nm">%s</span>'
                   '<span class="cd">%s</span>'
                   '<span class="badge %s">%s</span>'
                   '<span class="px %s">%s <span style="font-size:12.5px">%s</span></span></div>'
                   % (h["name"], h["code"], bc, bt, _cls(h["chg"]),
                      _fm(h["price"], 3), _pct(h["chg"])))
        out.append('<div class="meta">'
                   "<span>类型：%s</span><span>赛道：%s</span>"
                   "<span>成本：%s</span><span>份额：%s</span>"
                   "<span>市值：%s（%s）</span><span>浮动盈亏：%s（%s）</span></div>"
                   % ("基金/ETF" if h["type"] == "etf" else "个股", h["industry"],
                      _fm(h["cost"], 3), _fm(h["shares"], 0), _money(h["mv"]),
                      (_fm(h["weight"], 1) + "%") if h["weight"] is not None else "—",
                      _money_pnl(h["pnl_amt"]), _pct(h["pnl"])))

        # 四维
        out.append('<div class="dims">')
        for p in h["score"]["parts"]:
            out.append(_dim_card(p["name"], p["score"], p["weight"], p["note"]))
        out.append("</div>")

        # 关键事实
        raw = h["raw"]
        ma = raw.get("ma") or {}
        facts = []
        if raw.get("pct1y") is not None:
            facts.append("近一年价格分位 <b>%.0f%%</b>" % raw["pct1y"])
        if ma.get("ma20") and ma.get("ma60"):
            facts.append("MA20 <b>%s</b> / MA60 <b>%s</b>" % (_fm(ma["ma20"], 3), _fm(ma["ma60"], 3)))
        if raw.get("vol") is not None:
            facts.append("年化波动 <b>%.1f%%</b>" % raw["vol"])
        if raw.get("mdd") is not None:
            facts.append("区间最大回撤 <b>%.1f%%</b>" % raw["mdd"])
        if raw.get("beta") is not None:
            facts.append("Beta <b>%s</b>" % _fm(raw["beta"], 2))
        cp = raw.get("chip") or {}
        if cp.get("profit_rate") is not None:
            facts.append("筹码获利比例 <b>%.1f%%</b>，平均成本 <b>%s</b>"
                         % (cp["profit_rate"], _fm(cp.get("avg_cost"), 3)))
        fr = raw.get("flow_ratio") or {}
        fl = []
        if fr.get("r5") is not None:
            fl.append("5日 %+.2f%%" % fr["r5"])
        if fr.get("r10") is not None:
            fl.append("10日 %+.2f%%" % fr["r10"])
        if fr.get("r20") is not None:
            fl.append("20日 %+.2f%%" % fr["r20"])
        if fl:
            facts.append("主力净流入率（占成交额）：" + "、".join(fl))
        if raw.get("rev_yoy") is not None:
            facts.append("营收同比 <b>%+.1f%%</b>" % raw["rev_yoy"])
        if raw.get("np_yoy") is not None:
            facts.append("净利同比 <b>%+.1f%%</b>" % raw["np_yoy"])
        if facts:
            out.append('<div class="pene">关键事实：' + "　·　".join(facts) + "</div>")

        # 信号
        if h["signals"]:
            out.append('<div class="sigs">' + "".join(
                '<span class="sig" title="%s">⚠ %s</span>' % (s["desc"], s["name"])
                for s in h["signals"]) + "</div>")
        else:
            out.append('<div class="sigs"><span class="sig none">✓ 未触发硬性减仓信号</span></div>')

        out.append('<div class="concl">%s</div>' % _conclusion(h))

        eh = raw.get("etf_holdings") or []
        if eh:
            tags = "".join('<span class="rc">%s %s%%</span>' % (x["name"], _fm(x["ratio"], 2))
                           for x in eh[:6])
            top3 = sum(x["ratio"] for x in eh[:3])
            out.append('<div class="pene">穿透前十大重仓（合计 %.1f%%）：%s'
                       '<br>前三重仓集中度 %.1f%% —— 该基金的行业风险高度集中在这几只上。</div>'
                       % (sum(x["ratio"] for x in eh), tags, top3))
        out.append("</div>")
    return "".join(out)


def _portstruct(d):
    p = d["portfolio"]
    hhi = p.get("hhi")
    if hhi is None:
        hhi_txt = "—"
    else:
        lv = "高度集中" if hhi >= 2500 else ("适度集中" if hhi >= 1500 else "较分散")
        hhi_txt = "%.0f（%s）" % (hhi, lv)
    hp = p.get("high_pairs") or []
    n = len(d["holdings"])
    rows = [
        ("标的数 / 最大单一权重", "%d 只 / %s%%" % (n, _fm(p.get("cr1"), 1))),
        ("赛道标签 HHI", hhi_txt),
        ("高相关标的对（|ρ|≥0.7）",
         ("、".join("%s↔%s（%.2f）" % (x["a"], x["b"], x["rho"]) for x in hp) if hp
          else ("—（标的少于 2 只）" if n < 2 else "无"))),
        ("组合年化波动", _fm(p["risk"].get("vol"), 1) + "%"),
        ("组合区间最大回撤", _fm(p["risk"].get("mdd"), 1) + "%"),
        ("组合 Beta（对沪深300）", _fm(p["risk"].get("beta"), 2)),
    ]
    out = ['<div class="tblwrap"><table><tbody>']
    for k, v in rows:
        out.append("<tr><td style='text-align:left;color:var(--sub)'>%s</td>"
                   "<td style='text-align:left'><b>%s</b></td></tr>" % (k, v))
    out.append("</tbody></table></div>")
    out.append('<div class="hint" style="margin:10px 0 0">'
               "口径说明：赛道标签为「判断」而非事实——宽基 ETF 内部已跨行业分散，"
               "因此标签 HHI 会高估真实行业集中度；请结合相关性矩阵交叉验证："
               "若两只标的 ρ≥0.7，则它们的风险敞口实质上是一份。</div>")
    return "".join(out)


def _actions(d):
    out = ['<div class="tblwrap"><table><thead><tr><th>优先级</th><th>标的</th><th>动作</th>'
           "<th>评分</th><th>权重</th><th>硬信号</th><th>处理理由</th></tr></thead><tbody>"]
    for i, a in enumerate(d["portfolio"]["actions"], 1):
        bt, bc = BADGE.get(a["action"], (a["action"], "b-gray"))
        it = next((x for x in d["holdings"] if x["code"] == a["code"]), None)
        reason = ""
        if it:
            parts = [p for p in it["score"]["parts"] if p["score"] is not None]
            if parts:
                w = min(parts, key=lambda p: p["score"] / p["weight"])
                reason = "最弱项 %s：%s" % (w["name"], w["note"])
            if it["signals"]:
                reason += "；信号 " + "、".join(s["name"] for s in it["signals"])
        out.append("<tr><td class='num'>%d</td><td><b>%s</b></td>"
                   "<td><span class='badge %s'>%s</span></td>"
                   "<td class='num' style='color:%s;font-weight:700'>%s</td>"
                   "<td class='num'>%s</td><td class='num'>%d</td>"
                   "<td style='text-align:left;white-space:normal;max-width:420px'>%s</td></tr>"
                   % (i, a["name"], bc, bt, _score_color(a["score"]), _fm(a["score"], 1),
                      (_fm(a["weight"], 1) + "%") if a["weight"] is not None else "—",
                      a["signals"], reason or "—"))
    out.append("</tbody></table></div>")
    return "".join(out)


def _advice(d):
    p = d["portfolio"]
    hs = d["holdings"]
    rk = p["risk"]
    cut = [h for h in hs if h["verdict"]["action"] == "减仓"]
    sub = [h for h in hs if h["verdict"]["action"] == "减仓次级"]
    keep = [h for h in hs if h["verdict"]["action"] == "保留"]
    hold = [h for h in hs if h["verdict"]["action"] == "持有"]

    li = []
    if cut:
        li.append("<b>最该处理：%s</b> —— %s"
                  % ("、".join(h["name"] for h in cut),
                     "；".join(_conclusion(h).split("。")[0] for h in cut)))
    if sub:
        li.append("<b>次级处理：%s</b> —— 评分处于中游或触发 2 项信号，建议先减不加，"
                  "等资金面转正或站回 MA60 再评估。" % "、".join(h["name"] for h in sub))
    if keep:
        li.append("<b>可保留：%s</b> —— 四维中至少三项占优，且未触发硬信号。"
                  % "、".join(h["name"] for h in keep))
    if hold:
        li.append("<b>继续持有：%s</b> —— 无明显恶化，也无明显亮点，维持现状观察。"
                  % "、".join(h["name"] for h in hold))

    cr1 = p.get("cr1") or 0
    n = len(hs)
    if n >= 2 and cr1 >= 50:
        li.append("<b>集中度警示</b>：最大单一标的权重 %.1f%%，组合表现几乎由它决定，"
                  "「分散持仓」只是表面。若它与其余标的 ρ≥0.7，实际有效持仓数远小于 %d 只。"
                  % (cr1, len(hs)))
    hp = p.get("high_pairs") or []
    if hp:
        li.append("<b>相关性警示</b>：%s 之间相关性 ≥0.7，同时持有等于加倍下注同一风险源。"
                  % "、".join("%s↔%s（%.2f）" % (x["a"], x["b"], x["rho"]) for x in hp))
    if rk.get("vol") and rk["vol"] >= 30:
        li.append("<b>波动警示</b>：组合年化波动 %.1f%%，高于稳健型区间（通常 <20%%），"
                  "需要相应缩小单一标的仓位。" % rk["vol"])
    if rk.get("mdd") is not None:
        li.append("<b>回撤参考</b>：组合近 60 日区间最大回撤 %.1f%%，"
                  "以此衡量你能承受的最坏情况是否匹配。" % rk["mdd"])

    left = ['<div class="grid2">']
    left.append('<div><div style="font-size:13px;color:#cfd9e8;margin-bottom:6px">'
                '<b>组合风险指标</b></div>' + _portstruct(d) + "</div>")
    left.append('<div><div style="font-size:13px;color:#cfd9e8;margin-bottom:6px">'
                '<b>综合结论（基于当前公开数据）</b></div>'
                '<ul class="rules" style="margin-top:6px">' +
                "".join("<li>%s</li>" % x for x in li) + "</ul>" +
                '<div class="hint" style="margin-top:10px">'
                "注意：浮动盈亏是沉没成本，<b>不构成买卖理由</b>。一只标的是否该砍，"
                "只取决于它未来的风险收益比，而不是你的成本价。</div></div>")
    left.append("</div>")
    return "".join(left)


def _foot(d):
    return ("数据来源：%s。行情与技术指标截至 %s；财务数据为最近已披露报告期，"
            "可能滞后于最新交易日（标注财报截止日的以该日为准）。"
            "估值维度使用「近一年价格分位」作为代理指标，"
            "因当前数据源未提供实时 PE/PB；ETF 无财务数据，基本面维度改用相对沪深300 的超额强弱。"
            % ("；".join(d.get("sources") or []), d.get("as_of") or "—"))


# --------------------------------------------------------------------------- 主入口
def render_html(d):
    import time
    if not d.get("ok"):
        return _empty_html(d)
    src = d.get("source") or {}
    data = json.dumps(d, ensure_ascii=False).replace("<", "\\u003c")
    out = TPL
    rep = {
        "DATE": d.get("date", ""),
        "ASOF": d.get("as_of", ""),
        "NOW": time.strftime("%Y-%m-%d %H:%M"),
        "N": str(len(d.get("holdings") or [])),
        "SRC": _srcbar(d),
        "CARDS": _cards(d),
        "OVERVIEW": _overview(d),
        "HOLDS": _holds(d),
        "PORTSTRUCT": _portstruct(d),
        "ACTIONS": _actions(d),
        "ADVICE": _advice(d),
        "RULES": "".join("<li><b>%s（%d 分）</b>：%s</li>"
                         % (r["name"], r["weight"], r["desc"]) for r in d.get("rules") or []),
        "FOOT": _foot(d),
        "DISCLAIMER": d.get("disclaimer", ""),
        "DATA": data,
    }
    for k, v in rep.items():
        out = out.replace("@@%s@@" % k, v if v is not None else "")
    return out
