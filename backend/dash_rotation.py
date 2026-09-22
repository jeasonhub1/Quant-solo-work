# -*- coding: utf-8 -*-
"""行业轮动与资金流向仪表盘 —— 动态数据层。

背景：原先 /daily 内嵌的仪表盘是 `frontend/sector_rotation_dashboard.html`
这个**静态快照**（DATA 写死在文件里、0 个 fetch），因此页面 5 分钟自动刷新、
手动刷新，看到的都还是生成当天（2026-09-04）的死数据。

本模块改为「服务端实时装配数据 + 复用原模板」：
    读模板 → 用 market_mood / collector 取当日真实数据 → 替换 const DATA → 返回

因此 iframe 每次加载都会拿到最新数据，页面刷新即仪表盘刷新。

数据纪律（与全项目一致）：
    · 全部数值来自真实接口，取不到一律标 [MISSING] 或 —，绝不编造；
    · 定性文案（mainLine / styles / picks）只做「真实数字的客观复述」，
      不添加任何主观荐股结论；北向数据源沙箱不可达，明确标注。
"""
import json
import os
import re
import time
from datetime import datetime, timezone, timedelta

import market_mood
import collector

HKT = timezone(timedelta(hours=8))
HERE = os.path.dirname(os.path.abspath(__file__))
TPL_PATH = os.path.join(HERE, "..", "frontend", "sector_rotation_dashboard.html")

_CACHE = {"ts": 0.0, "html": None}
_TTL = 120          # 秒：仪表盘数据缓存，避免每次刷新都打上游
_LOCK = __import__("threading").Lock()

# 关注的四大指数（与静态版一致）；取不到则该项标 MISSING
WATCH_IDX = ["上证指数", "深证成指", "创业板指", "科创50"]

MISSING = "[MISSING]"


def _num(v, d=2):
    try:
        if v is None:
            return None
        return round(float(v), d)
    except Exception:
        return None


def _yi(v):
    """元 → 亿元（保留 2 位）。取不到返回 None。"""
    try:
        return round(float(v) / 1e8, 2)
    except Exception:
        return None


def _pct_txt(v):
    if v is None:
        return MISSING
    return "%+.2f%%" % v


def _idx_map():
    """一次性取全部指数 → {名称: 行情dict}，供指数卡与风格箱共用。失败返回 {}。"""
    try:
        raw = market_mood.get_indices() or []
    except Exception:
        raw = []
    return {(x.get("name") or "").strip(): x for x in raw}


def _indices(imap=None):
    """四大指数。取不到点位的，点位标 None 并在 tag 注明（绝不填 0）。"""
    imap = imap if imap is not None else _idx_map()
    out = []
    for want in WATCH_IDX:
        hit = imap.get(want)
        if not hit:
            out.append({"nm": want, "v": None, "chg": None,
                        "tag": "点位[MISSING]"})
            continue
        price = hit.get("price")
        rec = {"nm": want,
               "v": _num(price) if price else None,
               "chg": _num(hit.get("pct"))}
        if not price:
            rec["tag"] = "点位[MISSING]"
        out.append(rec)
    return out


def _breadth_and_turnover():
    """涨跌家数 / 两市成交额 / 涨停跌停家数。"""
    up = down = None
    amount = None
    try:
        b = market_mood.get_breadth() or {}
        up = b.get("up")
        down = b.get("down")
        amount = b.get("amount")
    except Exception:
        pass
    zt = dt = 0
    try:
        zt = len(market_mood.get_zt_pool() or [])
    except Exception:
        zt = 0
    try:
        dt = len(market_mood.get_dt_pool() or [])
    except Exception:
        dt = 0
    return {"up": up, "down": down, "limitUp": zt, "limitDown": dt}, _yi(amount)


def _industries(limit=16, tries=3):
    """行业主力资金流：nm / chg(涨跌幅%) / flow(主力净流入·亿) / fp(占成交%)。

    东方财富 push2his 在沙箱里**间歇可达**（实测 3 次里约 1 次成功），所以这里
    做少量重试，尽量拿到真实数据；仍失败则返回空列表（渲染层显示「暂无数据」，
    绝不编造行业数字）。
    """
    rows = []
    for i in range(tries):
        try:
            sf = collector.get_sector_flow(limit) or {}
        except Exception:
            sf = {}
        rows = sf.get("rows") or []
        if rows:
            break
        if i < tries - 1:
            time.sleep(1.2)
    out = []
    for r in rows:
        out.append({
            "nm": r.get("name") or MISSING,
            "chg": _num(r.get("pct")),
            "flow": _yi(r.get("main_in")),
            "fp": _num(r.get("main_pct")),
        })
    return out


def _main_line(idx, breadth, turnover, inds):
    """一句话总览：只用真实数字做客观复述，不做主观荐股。"""
    parts = []
    # 指数
    seg = []
    for x in idx:
        if x.get("v") is not None and x.get("chg") is not None:
            seg.append("%s <b class='%s'>%s</b>" %
                       (x["nm"], "up" if x["chg"] >= 0 else "down",
                        _pct_txt(x["chg"])))
    if seg:
        parts.append("三大指数：" + "、".join(seg[:3]) + "。")
    else:
        parts.append("指数行情暂不可达。")

    if turnover is not None:
        parts.append("两市成交 <b>%.2f 万亿</b>。" % (turnover / 1e4) if turnover >= 1e4
                     else "两市成交 <b>%.2f 亿</b>。" % turnover)
    # 涨跌家数
    if breadth.get("up") is not None and breadth.get("down") is not None:
        parts.append("上涨 <b class='up'>%d</b> 家 / 下跌 <b class='down'>%d</b> 家，"
                     "涨停 %d 家、跌停 %d 家。"
                     % (breadth["up"], breadth["down"],
                        breadth.get("limitUp") or 0, breadth.get("limitDown") or 0))
    # 资金流两端
    valid = [x for x in inds if x.get("flow") is not None]
    if valid:
        inflow = sorted(valid, key=lambda x: x["flow"], reverse=True)[:2]
        outflow = sorted(valid, key=lambda x: x["flow"])[:2]
        a = "、".join("%s(<b class='up'>+%.2f亿</b>)" % (x["nm"], x["flow"])
                     for x in inflow if x["flow"] > 0)
        b = "、".join("%s(<b class='down'>%.2f亿</b>)" % (x["nm"], x["flow"])
                     for x in outflow if x["flow"] < 0)
        if a:
            parts.append("主力净流入居前：" + a + "。")
        if b:
            parts.append("主力净流出居前：" + b + "。")
    parts.append("以上为客观统计，仅供参考，不构成投资建议。")
    return "".join(parts)


def _styles(imap, breadth, inds):
    """风格箱：模板要求 [{nm, score}]，score 用于条形长度（sMax=3）。

    口径（重要）：本环境无「价值/成长」风格指数，故以四个**真实可交易宽基**作为
    风格代理，score 直接取其当日真实涨跌幅(%)，不放大、不构造评分：
        大盘价值←上证50   大盘成长←创业板指
        小盘价值←中证500  小盘成长←中证1000
    该代理口径会在 picks 卡片中如实披露。
    """
    imap = imap or {}
    proxy = [("大盘价值", "上证50"), ("大盘成长", "创业板指"),
             ("小盘价值", "中证500"), ("小盘成长", "中证1000")]
    out = []
    for nm, real in proxy:
        hit = imap.get(real)
        pct = _num(hit.get("pct")) if hit else None
        if pct is None:
            # 取不到时不写 0 冒充，改在名称上标注，避免用户误读为「持平」
            out.append({"nm": "%s[MISSING]" % nm, "score": 0})
        else:
            out.append({"nm": nm, "score": pct})
    return out


def _north():
    """北向：数据源（乐咕乐股）在本环境不可达，sh/sz 仅作占位。

    注意：模板渲染会调 sh.toLocaleString()，所以这里必须是数字；真实值不可得时
    宁可给 0 占位，再由 render_html 把整段渲染替换为 [MISSING]，
    绝不写入任何估算值冒充真实净买入。
    """
    return {"sh": 0, "sz": 0,
            "trend": "<span style='color:#8797ad'>[MISSING] 北向资金数据源"
                     "（乐咕乐股）在本环境不可达，沪/深股通净买入不做估算或填充，"
                     "请以交易所/券商终端为准。</span>"}


def _picks(inds):
    """关注卡片：全部为「真实数字的客观复述」，并披露代理口径与缺失项。"""
    valid = [x for x in inds if x.get("flow") is not None]
    if not valid:
        return [{"tag": "t3", "lbl": "资金观察", "t": "暂无数据",
                 "b": "行业资金流数据源暂不可达，不做列示。"}]
    inflow = [x for x in sorted(valid, key=lambda x: x["flow"], reverse=True)
              if x["flow"] > 0][:3]
    outflow = [x for x in sorted(valid, key=lambda x: x["flow"])
               if x["flow"] < 0][:3]
    a = "、".join("%s +%.2f亿" % (x["nm"], x["flow"]) for x in inflow) or "无"
    b = "、".join("%s %.2f亿" % (x["nm"], x["flow"]) for x in outflow) or "无"
    return [
        {"tag": "t1", "lbl": "顺势·资金流入", "t": "主力净流入居前（客观列示）",
         "b": "主力净流入前三：<b class='up'>%s</b>。主力资金是「当日资金共识」的"
              "客观统计，非预测信号，不构成买入建议。" % a},
        {"tag": "t2", "lbl": "失血·资金流出", "t": "主力净流出居前（客观列示）",
         "b": "主力净流出前三：<b class='down'>%s</b>。仅反映当日资金流向，"
              "不构成卖出建议。" % b},
        {"tag": "t3", "lbl": "口径与缺失", "t": "代理说明 · 非推荐",
         "b": "风格箱以 <b>上证50 / 创业板指 / 中证500 / 中证1000</b> 分别代理"
              "「大盘价值 / 大盘成长 / 小盘价值 / 小盘成长」，score 为各指数当日"
              "<b>真实涨跌幅(%)</b>（本环境无价值成长风格指数，故用宽基代理，未做放大）。"
              "北向资金 [MISSING]：数据源不可达，未估算。以上仅供研究参考。"
         },
    ]


def build_data():
    """装配仪表盘所需的完整 DATA（全部来自真实接口）。"""
    imap = _idx_map()               # 一次取全，指数卡与风格箱共用
    idx = _indices(imap)
    breadth, turnover = _breadth_and_turnover()
    inds = _industries(16)
    return {
        "date": datetime.now(HKT).strftime("%Y-%m-%d"),
        "indices": idx,
        "turnover": ("%.2f 亿" % turnover) if turnover is not None else MISSING,
        "turnoverDelta": MISSING,      # 需前一日成交额对比，暂不提供，避免估算
        "breadth": breadth,
        "mainLine": _main_line(idx, breadth, turnover, inds),
        "industries": inds,
        "styles": _styles(imap, breadth, inds),
        "north": _north(),
        "picks": _picks(inds),
    }


def render_html():
    """读静态模板，把写死的 DATA 替换为实时数据后返回完整 HTML。"""
    now = time.time()
    with _LOCK:
        if _CACHE["html"] and now - _CACHE["ts"] < _TTL:
            return _CACHE["html"]
        try:
            with open(TPL_PATH, encoding="utf-8") as f:
                tpl = f.read()
        except Exception as e:
            return ("<html><body style='font:14px sans-serif;padding:20px'>"
                    "仪表盘模板读取失败：%s</body></html>" % e)
        data = build_data()
        new_blk = "const DATA = " + json.dumps(data, ensure_ascii=False) + ";"
        try:
            html, n = re.subn(r"const DATA = \{.*?\n\};", lambda m: new_blk,
                              tpl, count=1, flags=re.S)
            if n != 1:                      # 模板结构变了，宁可报错也不静默出错
                return ("<html><body style='font:14px sans-serif;padding:20px'>"
                        "仪表盘模板结构异常（未匹配到 DATA 段），已停止渲染。</body></html>")
        except Exception as e:
            return ("<html><body style='font:14px sans-serif;padding:20px'>"
                    "仪表盘渲染失败：%s</body></html>" % e)

        # 模板里还有几处「可见的旧日期」：title / badge「数据日」/ footer 来源说明。
        # 若不替换，会出现「数据日 2026-09-04 但图表是今天」的自相矛盾，必须同步。
        _now = datetime.now(HKT)
        _date = _now.strftime("%Y-%m-%d")
        _wd = "一二三四五六日"[_now.weekday()]
        html = html.replace("2026-09-04", _date)
        # 「（周五·收盘）」是快照期的固定文案；现为实时数据，改为当周星期 + 实时
        html = re.sub(r"（周[一二三四五六日]·收盘）", "（周%s·实时）" % _wd, html)

        # 北向：数据源不可达。DATA.north 的 sh/sz 只是占位数字，若照常渲染会显示
        # 「0.00 亿」，极易被误读成「当日净流入为零」。这里把这几行改成 [MISSING]。
        for _id in ("northBig", "nsSH", "nsSZ", "northRatio"):
            html = re.sub(
                r'document\.getElementById\("%s"\)\.textContent = [^;]*;' % _id,
                'document.getElementById("%s").textContent = "[MISSING]";' % _id,
                html)

        # 关键：只缓存「拿到了行业数据」的结果。资金流数据源间歇可达，若把一次
        # 失败也写进缓存，会把「暂无数据」的空盘锁死整个 TTL，用户刷新也看不到数据。
        if data.get("industries"):
            _CACHE["ts"] = now
            _CACHE["html"] = html
        return html
