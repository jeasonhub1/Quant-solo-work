# -*- coding: utf-8 -*-
"""backend/a_overseas.py —— 海外板块日报生成器

【定位】
  与 A股的 a_session（晨报/复盘）平行的「海外板块」报告，挂在 /overseas。
  覆盖：全球指数、商品与汇率、美股板块、美股主题、亚太/日韩指数、
        港股明星股、美股明星股、海外投资日历。

【数据源（全部真数据，缺项标「暂无数据」，绝不编造）】
  - 全球指数 / 商品 / 美元指数：market_mood.get_global() + get_oil()（东财延时/新浪）
  - 美股 GICS 11 板块 + 宽基：   markets_us.build()（新浪实时/腾讯日K）
  - 美股主题概念：               markets_us.build_themes()
  - 亚太 / 日韩指数：            markets_ap.build()（东财 push2delay）
  - 港股/美股明星股、海外日历：   overseas_wsd（腾讯自选股 npx，免授权）

【合规】
  - 港股=港元(HK$)、美股=美元(US$)，必须标注，禁止人民币符号；
  - 各小节独立容错，取不到即「暂无数据」，不插值、不沿用过期值；
  - 页尾统一免责声明。
"""
import datetime as dt
from concurrent.futures import ThreadPoolExecutor

import market_mood
import markets_us
import markets_ap
import overseas_wsd
from a_session import _fp, _num, _CN, _WD, DISCLAIMER

TITLE = "海外板块"


# ---------------------------------------------------------------- 小工具
def _g(fn, default):
    try:
        v = fn()
        return v if v is not None else default
    except Exception:
        return default


def _imp_star(imp):
    """重要性 1-3 → ★ 数。"""
    try:
        k = int(imp)
    except Exception:
        return "—"
    return "*" * max(1, min(3, k))


# ---------------------------------------------------------------- 主流程
def build_overseas_report(mode="auto", as_of=None, **kw):
    """生成海外板块日报。返回 {ok,title,date,weekday,as_of,markdown,meta}。"""
    now = dt.datetime.now()
    date = now.strftime("%Y-%m-%d")
    as_of = as_of or (now.strftime("%Y-%m-%d %H:%M") + " (HKT)")
    wd = _WD[now.weekday()]

    with ThreadPoolExecutor(max_workers=7) as ex:
        f_glb = ex.submit(_g, market_mood.get_global, [])
        f_us = ex.submit(_g, markets_us.build, None)
        f_th = ex.submit(_g, markets_us.build_themes, None)
        f_ap = ex.submit(_g, markets_ap.build, None)
        f_hk = ex.submit(_g, overseas_wsd.get_hk_quotes, None)
        f_uss = ex.submit(_g, overseas_wsd.get_us_quotes, None)
        f_cal = ex.submit(_g, overseas_wsd.get_calendar, None)
    glob, us, th = f_glb.result(), f_us.result(), f_th.result()
    ap, hk, uss, cal = f_ap.result(), f_hk.result(), f_uss.result(), f_cal.result()

    lines = []
    n = [0]

    def sec(t):
        n[0] += 1
        return "## %s、%s" % (_CN.get(n[0], str(n[0])), t)

    us_phase = (us or {}).get("phase_cn") or "—"
    lines.append("# %s · %s（%s）" % (TITLE, date, wd))
    lines.append("> 数据时间 %s · 美股时段：%s · 来源：东方财富（延时）/ 新浪 / 腾讯 / 腾讯自选股 · "
                 "仅供参考，不构成投资建议。" % (as_of, us_phase))

    # 一、全球指数总览
    lines.append(sec("全球指数总览"))
    if glob:
        lines.append("| 市场 | 指数 | 最新 | 涨跌幅 |")
        lines.append("| --- | --- | ---: | ---: |")
        _blank = []
        for grp in ("美股", "欧股", "亚太"):
            for x in [g for g in glob if g.get("group") == grp]:
                p, c = x.get("price"), x.get("pct")
                if not p:          # 未开盘 / 延时源缺值：标「—」，绝不显示 0 冒充点位
                    _blank.append(x.get("name"))
                    lines.append("| %s | %s | — | — |" % (grp, x.get("name")))
                    continue
                lines.append("| %s | %s | %s | %s |" % (
                    grp, x.get("name"), _num(p), _fp(c)))
        lines.append("> 指数为点位，涨跌幅为相对上一交易日的百分比（延时行情）；"
                     "未开盘或延时源未返回点位者标「—」，不做填充。")
        if _blank:
            lines.append("> 当前无有效点位的指数：%s（可能未开盘或行情延迟）"
                         % "、".join(_blank))
    else:
        lines.append("- 暂无数据：外盘指数源暂不可达")

    # 二、商品与汇率
    lines.append(sec("商品与汇率"))
    cmdty = [g for g in glob if g.get("group") in ("商品", "汇率")]
    if cmdty:
        lines.append("| 品种 | 最新 | 涨跌幅 |")
        lines.append("| --- | ---: | ---: |")
        for x in cmdty:
            lines.append("| %s | %s | %s |" % (
                x.get("name"), _num(x.get("price")), _fp(x.get("pct"))))
        lines.append("> 贵金属 / 工业金属为 COMEX 主力（美元计价），原油为 NYMEX（美元/桶），"
                     "美元指数为点。")
    else:
        lines.append("- 暂无数据：商品 / 汇率源暂不可达")

    # 三、美股板块（GICS 11）
    lines.append(sec("美股板块（GICS 11 大板块）"))
    secs = (us or {}).get("sectors") or []
    if secs:
        lines.append("| 板块 | 涨跌幅 | 超额(vs SPY) |")
        lines.append("| --- | ---: | ---: |")
        for x in secs:
            ex = x.get("excess")
            exs = _fp(ex) if isinstance(ex, (int, float)) else "—"
            lines.append("| %s | %s | %s |" % (x.get("cn"), _fp(x.get("pct")), exs))
        b = (us or {}).get("benchmarks") or []
        if b:
            lines.append("> 宽基：" + " / ".join(
                "%s %s" % (x.get("cn"), _fp(x.get("pct"))) for x in b))
        br = (us or {}).get("breadth") or {}
        lines.append("> 板块宽度：涨 %d / 跌 %d · 美股当前时段：%s（%s）"
                     % (br.get("up") or 0, br.get("down") or 0, us_phase,
                        "盘中" if (us or {}).get("is_live") else "非盘中"))
    else:
        lines.append("- 暂无数据：美股板块行情未取到")

    # 四、美股主题概念
    lines.append(sec("美股主题概念"))
    themes = (th or {}).get("themes") or []
    if themes:
        lines.append("| 主题 | 涨幅 | 涨/跌 | 领涨股 |")
        lines.append("| --- | ---: | ---: | --- |")
        for x in themes:
            ld = x.get("leader") or {}
            lines.append("| %s | %s | %d/%d | %s |" % (
                x.get("cn"), _fp(x.get("agg_pct")),
                x.get("up") or 0, x.get("down") or 0, ld.get("code") or "—"))
    else:
        lines.append("- 暂无数据：美股主题概念未取到")

    # 五、亚太 / 日韩指数
    lines.append(sec("亚太 / 日韩指数"))
    apidx = (ap or {}).get("indices") or []
    if apidx:
        lines.append("| 指数 | 最新 | 涨跌幅 | 状态 |")
        lines.append("| --- | ---: | ---: | --- |")
        for x in apidx:
            lines.append("| %s | %s | %s | %s |" % (
                x.get("cn"), _num(x.get("last")), _fp(x.get("pct")),
                "盘中" if x.get("is_live") else "休市"))
        br = (ap or {}).get("breadth") or {}
        lines.append("> 宽度：涨 %d / 跌 %d / 平 %d · 数据时点 %s（%s）"
                     % (br.get("up") or 0, br.get("down") or 0, br.get("flat") or 0,
                        (ap or {}).get("phase_cn") or "—",
                        "盘中" if (ap or {}).get("is_live") else "非盘中"))
    else:
        lines.append("- 暂无数据：亚太 / 日韩指数未取到")

    # 六、港股明星股（港元）
    lines.append(sec("港股明星股（港元 HK$）"))
    if hk:
        lines.append("| 名称 | 最新(HK$) | 日涨跌 | 数据日期 |")
        lines.append("| --- | ---: | ---: | --- |")
        for x in hk:
            lines.append("| %s | %s | %s | %s |" % (
                x.get("name"),
                _num(x.get("last")) if x.get("last") is not None else "—",
                _fp(x.get("pct")), x.get("date") or "—"))
        lines.append("> 来源：腾讯自选股（日K计算涨跌幅）；个股以港元计价。")
    else:
        lines.append("- 暂无数据：港股行情源暂不可达")

    # 七、美股明星股（美元）
    lines.append(sec("美股明星股（美元 US$）"))
    if uss:
        lines.append("| 名称 | 最新(US$) | 日涨跌 | 数据日期 |")
        lines.append("| --- | ---: | ---: | --- |")
        for x in uss:
            lines.append("| %s | %s | %s | %s |" % (
                x.get("name"),
                _num(x.get("last")) if x.get("last") is not None else "—",
                _fp(x.get("pct")), x.get("date") or "—"))
        lines.append("> 来源：腾讯自选股（日K计算涨跌幅）；美股以美元计价。")
    else:
        lines.append("- 暂无数据：美股个股行情源暂不可达")

    # 八、海外投资日历（美国）
    lines.append(sec("海外投资日历（近期美国经济数据）"))
    if cal:
        lines.append("| 日期 | 时间(北京) | 事件 | 重要性 | 前值 | 预期 | 公布值 |")
        lines.append("| --- | --- | --- | --- | ---: | ---: | ---: |")
        for x in cal:
            lines.append("| %s | %s | %s | %s | %s | %s | %s |" % (
                x.get("date") or "—", x.get("time") or "—", x.get("content") or "—",
                _imp_star(x.get("imp")),
                x.get("prev") or "—", x.get("predict") or "—",
                x.get("cur") or "—"))
        lines.append("> 来源：腾讯自选股投资日历；重要性 1-3 星为数据源标注，"
                     "时间为北京时间口径，未公布项显示「—」。")
    else:
        lines.append("- 暂无数据：海外投资日历暂不可达")

    # 九、风险提示
    lines.append(sec("风险提示"))
    lines.append("> " + DISCLAIMER)
    lines.append("> 外盘行情为延时数据（可能 15 分钟级）；分项缺失时以「暂无数据」标注，"
                 "不做任何推测或填充。港股个股为港元、美股个股为美元，"
                 "均非人民币计价，跨市场比较请注意汇率。")

    markdown = "\n".join(lines)
    return {
        "ok": True,
        "title": TITLE,
        "mode": "overseas",
        "date": date,
        "weekday": wd,
        "as_of": as_of,
        "markdown": markdown,
        "glob": glob,
        "meta": {"glob": glob, "us": us, "ap": ap},
        "disclaimer": DISCLAIMER,
    }


if __name__ == "__main__":
    r = build_overseas_report()
    print(r["markdown"][:3000])
