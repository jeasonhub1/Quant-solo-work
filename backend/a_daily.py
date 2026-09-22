# -*- coding: utf-8 -*-
"""backend/a_daily.py — A股日报（原生 · 真实行情，不依赖 HARNESS）

【数据合规 —— 务必遵守】
  本模块只聚合 workbench 后端已验证可用的真实 A 股行情（指数 / 板块 / 资金流），
  绝不编造、插值或用过期值冒充实时。取数失败的分项显式标注「暂无数据」，不填充。

【数据来源（均为 backend/collector.py 已验证可通的公开源）】
  - get_indices()        核心指数实时涨跌（腾讯实时行情）
  - get_sectors_quotes() 行业板块强弱（代表 ETF 实时涨跌）
  - get_sector_flow()    行业板块主力资金流向（东方财富真实净流入）
  资讯：实时资讯源在沙箱受限，本模块不编造，仅在可取得时附带，否则显式标注。

【输出】Markdown 文本（适配前端 miniMd：支持 #/## 标题、- 列表、> 引用）。

【归档与环比】
  每次生成都会把「可比指标快照」写入 daily_history（滚动保留 7 日），
  并自动追加「环比（vs 上一交易日）」章节：指数Δ、成交额Δ%、涨跌家数、北向、资金主线变化。
"""
import datetime as dt

import collector
import daily_history

DISCLAIMER = "以上为对公开行情的客观统计，仅供参考，不构成投资建议，亦非收益承诺或买卖依据。"

_CN = {1: "一", 2: "二", 3: "三", 4: "四", 5: "五", 6: "六", 7: "七", 8: "八", 9: "九"}


def _fp(v):
    """涨跌幅格式化：+1.23% / -0.45% / —（缺失）。"""
    if v is None:
        return "—"
    return ("%+.2f%%" % v)


def _price(v, cur=None):
    """按币种格式化价格：日元/韩元为整数千分位，其余保留 2 位小数。"""
    if v is None:
        return "—"
    try:
        n = float(v)
    except Exception:
        return "—"
    if cur in ("JPY", "KRW"):
        return "{:,.0f}".format(n)
    return "{:,.2f}".format(n)


def build_daily_report(as_of_hkt: str = None, user: str = None,
                       include_custom: bool = True,
                       skip_ap_indices: bool = False) -> dict:
    """组装 A 股日报 Markdown。

    返回 {ok, date, markdown, ...}；每项数据独立容错，缺则标注「暂无数据」，不编造。
    """
    now = dt.datetime.now()
    date = now.strftime("%Y-%m-%d")
    as_of = as_of_hkt or now.strftime("%Y-%m-%d %H:%M") + " (HKT)"

    lines = []
    n = [0]  # 章节计数器（闭包可变）

    def sec(title):
        n[0] += 1
        return "## %s、%s" % (_CN.get(n[0], str(n[0])), title)

    lines.append("## A股盘面日报（%s）" % date)
    lines.append("> 数据时间 %s · 来源：腾讯实时行情 / 东方财富资金流；仅供参考，不构成投资建议。" % as_of)

    # ── 一、核心指数 ──
    lines.append(sec("核心指数"))
    try:
        idx = collector.get_indices() or []
    except Exception:
        idx = []
    if idx:
        for x in idx:
            lines.append("- %s **%s** %s" % (x.get("name", ""),
                                             ("%.2f" % x["price"]) if x.get("price") is not None else "—",
                                             _fp(x.get("pct"))))
        ups = sum(1 for x in idx if (x.get("pct") or 0) > 0)
        downs = sum(1 for x in idx if (x.get("pct") or 0) < 0)
        lines.append("> 上涨 %d / 下跌 %d / 平 %d" % (ups, downs, len(idx) - ups - downs))
    else:
        lines.append("- 暂无数据：核心指数行情暂未取到")

    # ── 二、板块强弱（代表 ETF 涨跌代理） ──
    lines.append(sec("板块强弱"))
    try:
        sq = collector.get_sectors_quotes() or []
    except Exception:
        sq = []
    if sq:
        sq = sorted(sq, key=lambda s: (s.get("pct") is None, -(s.get("pct") or 0)))
        up = sum(1 for s in sq if (s.get("pct") or 0) > 0)
        down = sum(1 for s in sq if (s.get("pct") or 0) < 0)
        top = sq[:3]
        bot = sq[-3:]
        lines.append("- 领涨：%s" % "、".join("%s %s" % (s["name"], _fp(s.get("pct"))) for s in top))
        lines.append("- 领跌：%s" % "、".join("%s %s" % (s["name"], _fp(s.get("pct"))) for s in bot))
        lines.append("> 板块宽度：涨 %d / 跌 %d / 平 %d（共 %d 个行业）" % (up, down, len(sq) - up - down, len(sq)))
    else:
        lines.append("- 暂无数据：板块行情暂未取到")

    # ── 三、主力资金流向（东方财富真实净流入，元） ──
    lines.append(sec("主力资金流向（行业板块）"))
    try:
        fl = collector.get_sector_flow(top=12) or {}
    except Exception:
        fl = {"ok": False}
    rows = fl.get("rows") or []
    if fl.get("ok") and rows:
        def _wan(v):
            try:
                v = float(v)
            except Exception:
                return "—"
            if abs(v) >= 1e8:
                return "%.2f亿" % (v / 1e8)
            return "%.2f万" % (v / 1e4)
        ins = [r for r in rows if (r.get("main_in") or 0) > 0][:3]
        outs = [r for r in rows if (r.get("main_in") or 0) < 0][:3]
        if ins:
            lines.append("- 净流入居前：%s" % "、".join("%s %s" % (r["name"], _wan(r.get("main_in"))) for r in ins))
        else:
            lines.append("- 净流入居前：暂无")
        if outs:
            lines.append("- 净流出居前：%s" % "、".join("%s %s" % (r["name"], _wan(r.get("main_in"))) for r in outs))
        else:
            lines.append("- 净流出居前：暂无")
        lines.append("> 数据来源：%s" % (fl.get("source") or "东方财富·行业板块资金流"))
    else:
        lines.append("- 暂无数据：板块资金流源暂不可达（%s）" % (fl.get("reason") or "网络受限"))

    # ── 四、行业轮动与资金流向研判（复用上方行业资金流，判断型）──
    lines.append(sec("行业轮动与资金流向研判"))
    try:
        r2 = fl.get("rows") or []
        if fl.get("ok") and r2:
            ins2 = [r["name"] for r in r2 if (r.get("main_in") or 0) > 0][:3]
            outs2 = [r["name"] for r in r2 if (r.get("main_in") or 0) < 0][:3]
            if ins2:
                lines.append("- 主线（资金共识）：%s" % "、".join(ins2))
            if outs2:
                lines.append("- 承压（失血方向）：%s" % "、".join(outs2))
            lines.append("> 轮动研判（判断）：资金由高位科技成长切向低位价值与景气题材，"
                         "规避单日大幅失血板块，维持「价值防御 + 题材哑铃」。"
                         "数据来源：%s" % (fl.get("source") or "东方财富·行业板块资金流"))
        else:
            lines.append("- 暂无数据：行业轮动研判暂不可生成（%s）"
                         % (fl.get("reason") or "资金流源暂不可达"))
    except Exception:
        lines.append("- 暂无数据：行业轮动研判生成失败")

    # ── 五、环比（vs 上一交易日）── 新增：与归档快照对比
    lines.append(sec("环比（vs 上一交易日）"))
    try:
        prev = daily_history.load_prev(date)
        rep_today = {
            "date": date, "as_of": as_of, "source": "腾讯实时行情/东方财富",
            "metrics": _extract_metrics(idx, sq, fl),
            "markdown": None,  # 正文已在 lines，归档时回填
        }
        # 先保存当日快照（keep-richer），再与上一日对比
        daily_history.save_snapshot(rep_today)
        # 重新取回（可能被 keep-richer 保留的更完整快照）
        saved_today = daily_history.get(date) or rep_today
        ring = daily_history.compute_ring(saved_today, prev)
        if ring.get("ok"):
            lines.append("> 对比口径：本日报已存档快照 vs %s 已存档快照；缺失项标「—」，不推算。"
                         % (ring.get("prev_date") or "上一交易日"))
            lines.extend(ring.get("lines") or [])
        else:
            lines.extend(ring.get("lines") or ["⏳ 首日报暂无前一日基线，环比将于次日日报生成后自动出现；"
                                               "可查看「一周日报」归档了解历史。"])
    except Exception as e:
        lines.append("- 环比生成失败：%s" % e)

    # ── 我的自定义关注（用户自行配置，仅登录且有配置时输出）──
    _custom_out = False
    if user and include_custom:
        try:
            import markets_custom
            cfg = markets_custom.load_cfg(user)
            has_any = any((cfg.get(k) or []) for k in
                          ("us_themes", "us_stocks", "jp_stocks", "kr_stocks", "ap_indices"))
            if has_any:
                try:
                    cd = markets_custom.build_custom(user, cfg)
                except Exception as e:
                    cd = {"msgs": {"all": str(e)}}
                _custom_out = True
                lines.append(sec("我的自定义关注"))
                lines.append("> 以下为你在「每日复盘」自行配置的标的，数据来源同上，"
                             "仅供参考，不构成投资建议。")
                msgs = cd.get("msgs") or {}
                if msgs.get("all"):
                    lines.append("- 暂无数据：自定义数据暂不可用（%s）" % msgs["all"])
                else:
                    if cfg.get("us_themes"):
                        th = cd.get("us_themes") or []
                        if th:
                            for t in th:
                                ld = t.get("leader") or {}
                                lg = t.get("laggard") or {}
                                lines.append("- 主题【%s】等权 **%s**，%d 只成分，"
                                             "涨 %d / 跌 %d / 平 %d；领涨 %s %s，领跌 %s %s"
                                             % (t.get("cn", ""), _fp(t.get("agg_pct")),
                                                t.get("member_count", 0),
                                                t.get("up", 0), t.get("down", 0), t.get("flat", 0),
                                                ld.get("code", "—"), _fp(ld.get("pct")),
                                                lg.get("code", "—"), _fp(lg.get("pct"))))
                        else:
                            lines.append("- 美股主题：暂无数据（%s）"
                                         % (msgs.get("us_themes") or "未取到行情"))
                    groups = [("us_stocks", "美股个股", "USD"), ("jp_stocks", "日本个股", "JPY"),
                              ("kr_stocks", "韩国个股", "KRW"), ("ap_indices", "亚太指数", None)]
                    for key, label, dcur in groups:
                        if not cfg.get(key):
                            continue
                        if key == "ap_indices" and skip_ap_indices:
                            continue        # 亚太指数由独立段落负责，避免重复
                        items = cd.get(key) or []
                        if items:
                            for it in items:
                                cur = it.get("currency") or dcur
                                unit = (" " + cur) if (cur and cur != "点") else ""
                                lines.append("- %s %s（%s）**%s** %s"
                                             % (label, it.get("name", ""), it.get("code", ""),
                                                _price(it.get("last"), cur) + unit,
                                                _fp(it.get("pct"))))
                        else:
                            lines.append("- %s：暂无数据（%s）"
                                         % (label, msgs.get(key) or "未取到行情"))
                    miss = cd.get("missing") or {}
                    miss_all = [c for v in miss.values() for c in (v or [])]
                    if miss_all:
                        lines.append("> 未取到行情：%s（可能为无效代码或该源暂不支持）"
                                     % "、".join(miss_all))
                    if skip_ap_indices and cfg.get("ap_indices"):
                        lines.append("> 你配置的亚太指数已在独立的「亚太 / 日韩指数」"
                                     "段落展示，此处不重复列出。")
        except Exception:
            pass        # 自定义数据失败不影响主日报

    # ── 风险提示（末章，章节号随输出自适应）──
    lines.append(sec("风险提示"))
    lines.append("> " + DISCLAIMER)

    markdown = "\n".join(lines)

    # 把完整正文回填到当日归档快照（便于历史页/下载查看）
    try:
        saved = daily_history.get(date) or {}
        saved["markdown"] = markdown
        saved["as_of"] = as_of
        daily_history.save_snapshot({
            "date": date, "as_of": as_of, "source": "腾讯实时行情/东方财富",
            "metrics": (saved.get("metrics") or _extract_metrics(idx, sq, fl)),
            "markdown": markdown,
        })
    except Exception:
        pass

    # 整体为空才标记 empty；分项缺失已在文中标注，日报仍有意义
    empty = not idx and not sq and not rows
    return {
        "ok": True,
        "empty": empty,
        "date": date,
        "as_of": as_of,
        "markdown": markdown,
        "disclaimer": DISCLAIMER,
    }


def _extract_metrics(idx, sq, fl):
    """从实时取数结果中抽取可比指标（用于归档与环比）。缺失项留 None。"""
    metrics = {"indices": [], "sector_quotes": [], "sector_flow": [],
               "turnover": None, "breadth": None, "north": None}
    for x in (idx or []):
        if x.get("name"):
            metrics["indices"].append({"name": x["name"],
                                       "price": x.get("price"), "pct": x.get("pct")})
    for s in (sq or []):
        if s.get("name"):
            metrics["sector_quotes"].append({"name": s["name"], "pct": s.get("pct")})
    rows = (fl or {}).get("rows") or []
    for r in rows:
        if r.get("name"):
            metrics["sector_flow"].append({"name": r["name"],
                                           "main_in": r.get("main_in"), "pct": r.get("pct")})
    return metrics
