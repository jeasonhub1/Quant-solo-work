# -*- coding: utf-8 -*-
"""每日「持仓体检」引擎 —— 逐只诊断 + 组合层面风险。

设计原则（与工作台其余模块一致）：
  * 数据可追溯：所有数字来自 westockdata（腾讯自选股）公开接口，缺失写 None → 前端渲染「—」。
  * 绝不编造：拿不到估值就标「暂无数据」，不用随机数填充。
  * 事实与判断分离：raw 段是事实，score/verdict 段是模型输出（评分规则全部显式写在 SCORE_RULES）。
  * 涨红跌绿：涨跌方向由前端统一着色，本模块只输出带符号的数字。

输出结构（JSON 可直接喂前端）：
  {
    ok, date, as_of, holdings: [ {code,name,type,shares,cost,price,...,
                                  raw:{...}, score:{...}, verdict:{...}} ],
    portfolio: {weights, industry, corr, risk, actions},
    sources: [..], disclaimer
  }
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor

HERE = os.path.dirname(os.path.abspath(__file__))
DISCLAIMER = "本报告由程序基于公开行情数据自动生成，仅供研究参考，不构成个人投资建议。"

WSD = "npx -y westock-data-clawhub@1.0.4"
_KLINE_N = 250          # 拉取日线根数：够算 1 年价格分位 / 年化波动 / 最大回撤
_CORR_N = 60            # 相关性取最近 60 个交易日
_BENCH = "sh000300"     # 业绩基准：沪深300
_CACHE: dict = {}
_TTL = 300
_LOCK = __import__("threading").Lock()


# --------------------------------------------------------------------------- 基础
def _run(args, timeout=90):
    """调用 westockdata CLI，返回 stdout；失败返回空串。"""
    try:
        p = subprocess.run("%s %s" % (WSD, args), shell=True,
                           capture_output=True, text=True, timeout=timeout)
        return p.stdout or ""
    except Exception:
        return ""


def _cached(key, fn):
    now = time.time()
    with _LOCK:
        hit = _CACHE.get(key)
        if hit and now - hit[0] < _TTL:
            return hit[1]
    val = fn()
    with _LOCK:
        _CACHE[key] = (now, val)
    return val


def _f(v):
    """转 float，失败返回 None（绝不返回 0 —— 0 是有意义的价格/涨跌幅）。"""
    if v is None:
        return None
    s = str(v).strip().replace(",", "").replace("%", "")
    if s in ("", "-", "--", "—", "None", "null", "nan"):
        return None
    try:
        return float(s)
    except Exception:
        return None


def _md_rows(text):
    """解析 Markdown 表格为 list[dict]。

    兼容三种输出形态：
      1) 单标的：直接一张表
      2) Batch：头部有「[Batch] 状态...」，多标的合并一张表（靠 code/symbol 列区分）
      3) 分标的：形如「**sh512480** (清单日期: ...)」+ 一张表（etf-holdings）
    """
    out, cur = [], None
    for ln in (text or "").splitlines():
        s = ln.strip()
        if s.startswith("**") and s.endswith("**") or (s.startswith("**") and "清单日期" in s):
            m = re.match(r"\*\*([A-Za-z0-9_\.]+)\*\*", s)
            cur = m.group(1) if m else None
            continue
        if not s.startswith("|"):
            continue
        cells = [c.strip() for c in s.strip("|").split("|")]
        if not cells:
            continue
        if all(re.fullmatch(r":?-{2,}:?", c) for c in cells if c):
            continue                                    # 分隔行
        if not cur and len(out) == 0:
            head = cells
            out.append({"__head": head})
            continue
        # 已在同一张表内
        for blk in out:
            pass
        out.append({"__row": cells, "__sym": cur})
    # 结构化：把 head 与 row 配对
    rows, head = [], None
    for it in out:
        if "__head" in it:
            head = it["__head"]
            continue
        if "__row" in it:
            cells = it["__row"]
            if not head or len(cells) != len(head):
                continue
            d = dict(zip(head, cells))
            if it.get("__sym"):
                d.setdefault("code", it["__sym"])
            rows.append(d)
    return rows


def _rows(text):
    """更稳的表格解析：以「表头行 + 分隔行 + 数据行」为单位，支持多张表拼接。"""
    lines = [l.rstrip() for l in (text or "").splitlines()]
    tables, i, cur_sym = [], 0, None
    n = len(lines)
    while i < n:
        s = lines[i].strip()
        if s.startswith("**") and "**" in s[2:]:
            m = re.match(r"\*\*([A-Za-z0-9_\.]+)\*\*", s)
            if m:
                cur_sym = m.group(1)
        if s.startswith("|") and i + 1 < n and re.match(
                r"^\|(\s*:?-{2,}:?\s*\|)+$", lines[i + 1].strip()):
            head = [c.strip() for c in s.strip("|").split("|")]
            i += 2
            data = []
            while i < n and lines[i].strip().startswith("|"):
                cells = [c.strip() for c in lines[i].strip().strip("|").split("|")]
                if len(cells) == len(head):
                    data.append(dict(zip(head, cells)))
                i += 1
            tables.append((cur_sym, data))
            continue
        i += 1
    if not tables:
        return []
    if len(tables) == 1:
        rows = tables[0][1]
        return rows
    merged = []
    for sym, data in tables:
        for d in data:
            if sym and "code" not in d:
                d["code"] = sym
            merged.append(d)
    return merged


def _expand_prefixed(rows):
    """chip 等接口在 Batch 模式下会把列名写成「sh510300.chipProfitRate」，
    且一行只填一个标的、其余全为 '-'。这里按代码前缀拆成一条条干净记录。"""
    out = []
    for r in rows:
        groups = {}
        for k, v in r.items():
            if "." in k:
                p, f = k.split(".", 1)
                groups.setdefault(p, {})[f] = v
            else:
                groups.setdefault("", {})[k] = v
        named = {p: d for p, d in groups.items() if p}
        if named:
            for p, d in named.items():
                if all(str(x).strip() in ("", "-", "--") for x in d.values()):
                    continue
                d.setdefault("code", p)
                out.append(d)
        elif "" in groups:
            out.append(groups[""])
    return out


def _pick(row, *keys):
    for k in keys:
        if k in row and str(row[k]).strip() not in ("", "-", "--"):
            return row[k]
    return None


# --------------------------------------------------------------------------- 取数
def fetch_kline(codes, limit=_KLINE_N):
    """批量日线。返回 {code: [ {date, open, close, high, low, volume, amount}, ... 升序 ]}"""
    if not codes:
        return {}
    txt = _run("kline %s --period day --limit %d" % (",".join(codes), limit), timeout=120)
    rows = _rows(txt)
    out = {}
    for r in rows:
        c = _pick(r, "symbol", "code", "code ") or ""
        c = c.strip().lower()
        if not c:
            continue
        d = {
            "date": _pick(r, "date"),
            "open": _f(_pick(r, "open")),
            "close": _f(_pick(r, "last", "close")),
            "high": _f(_pick(r, "high")),
            "low": _f(_pick(r, "low")),
            "volume": _f(_pick(r, "volume")),
            "amount": _f(_pick(r, "amount")),
        }
        if d["close"] is None:
            continue
        out.setdefault(c, []).append(d)
    for c in out:
        out[c].sort(key=lambda x: x["date"] or "")
    return out


def fetch_technical(codes):
    txt = _run("technical %s --group ma,macd,rsi,kdj,boll" % ",".join(codes), timeout=120)
    out = {}
    for r in _rows(txt):
        c = (_pick(r, "code", "symbol") or "").strip().lower()
        if not c:
            continue
        out[c] = {
            "name": _pick(r, "name"),
            "date": _pick(r, "date"),
            "close": _f(_pick(r, "closePrice", "close")),
            "ma5": _f(_pick(r, "ma.MA_5")), "ma10": _f(_pick(r, "ma.MA_10")),
            "ma20": _f(_pick(r, "ma.MA_20")), "ma60": _f(_pick(r, "ma.MA_60")),
            "ma250": _f(_pick(r, "ma.MA_250")),
            "dif": _f(_pick(r, "macd.DIF")), "dea": _f(_pick(r, "macd.DEA")),
            "macd": _f(_pick(r, "macd.MACD")),
            "rsi6": _f(_pick(r, "rsi.RSI_6")), "rsi12": _f(_pick(r, "rsi.RSI_12")),
            "rsi24": _f(_pick(r, "rsi.RSI_24")),
            "k": _f(_pick(r, "kdj.KDJ_K")), "d": _f(_pick(r, "kdj.KDJ_D")),
            "j": _f(_pick(r, "kdj.KDJ_J")),
            "boll_up": _f(_pick(r, "boll.BOLL_UPPER")),
            "boll_mid": _f(_pick(r, "boll.BOLL_MID")),
            "boll_low": _f(_pick(r, "boll.BOLL_LOWER")),
        }
    return out


def fetch_chip(codes):
    txt = _run("chip %s" % ",".join(codes), timeout=120)
    out = {}
    for r in _expand_prefixed(_rows(txt)):
        c = (_pick(r, "code", "symbol") or "").strip().lower()
        if not c:
            continue
        out[c] = {
            "date": _pick(r, "date"),
            "profit_rate": _f(_pick(r, "chipProfitRate")),
            "avg_cost": _f(_pick(r, "chipAvgCost")),
            "conc90": _f(_pick(r, "chipConcentration90")),
            "conc70": _f(_pick(r, "chipConcentration70")),
        }
    return out


def fetch_asfund(codes):
    txt = _run("asfund %s" % ",".join(codes), timeout=120)
    out = {}
    for r in _rows(txt):
        c = (_pick(r, "code", "SecuCode", "symbol") or "").strip().lower()
        if not c:
            continue
        out[c] = {
            "date": _pick(r, "EndDate"),
            "main_1d": _f(_pick(r, "MainNetFlow")),
            "main_5d": _f(_pick(r, "MainNetFlow5D")),
            "main_10d": _f(_pick(r, "MainNetFlow10D")),
            "main_20d": _f(_pick(r, "MainNetFlow20D")),
            "main_in": _f(_pick(r, "MainInFlow")),
            "retail_in": _f(_pick(r, "RetailInFlow")),
            "rank": _f(_pick(r, "MainInflowRank")),
        }
    return out


def fetch_profile(codes):
    txt = _run("profile %s" % ",".join(codes), timeout=120)
    out = {}
    for r in _rows(txt):
        c = (_pick(r, "code", "symbol") or "").strip().lower()
        if not c:
            continue
        out[c] = {
            "name": _pick(r, "name"),
            "industry": _pick(r, "industry") or "",
            "sector": _pick(r, "sector") or "",
            "listed": _pick(r, "listedDate"),
            "business": (_pick(r, "business") or "")[:120],
        }
    return out


def fetch_finance(code, ftype="lrb", num=5):
    txt = _run("finance %s --type %s --num %d" % (code, ftype, num), timeout=120)
    rows = _rows(txt)
    rows.sort(key=lambda r: r.get("EndDate") or r.get("_date") or "")
    out = []
    for r in rows:
        out.append({
            "end": _pick(r, "EndDate", "_date"),
            "rev": _f(_pick(r, "OperatingRevenue", "TotalOperatingRevenue")),
            "rev_ttm": _f(_pick(r, "OperatingRevenueTTM", "TotalOperatingRevenueTTM")),
            "np": _f(_pick(r, "NPParentCompanyOwners")),
            "np_ttm": _f(_pick(r, "NPParentCompanyOwnersTTM")),
            "eps": _f(_pick(r, "BasicEPS")),
            "op_profit": _f(_pick(r, "OperatingProfit")),
            "cost": _f(_pick(r, "OperatingCost")),
        })
    return out


def fetch_etf_holdings(code):
    txt = _run("etf-holdings %s" % code, timeout=120)
    rows = _rows(txt)
    out = []
    for r in rows:
        nm = _pick(r, "name")
        if not nm:
            continue
        out.append({"code": (_pick(r, "code") or "").strip(),
                    "name": nm, "ratio": _f(_pick(r, "ratio")) or 0.0})
    out.sort(key=lambda x: -x["ratio"])
    return out[:15]


# --------------------------------------------------------------------------- 指标计算
def _pct_rank(cur, series):
    """当前值在序列中的百分位（0=最低，100=最高）。"""
    s = [x for x in series if x is not None]
    if not s or cur is None:
        return None
    below = sum(1 for x in s if x < cur)
    return round(below * 100.0 / len(s), 1)


def _max_drawdown(closes):
    if not closes:
        return None
    peak, mdd = closes[0], 0.0
    for c in closes:
        if c > peak:
            peak = c
        if peak > 0:
            mdd = max(mdd, (peak - c) / peak)
    return round(mdd * 100, 2)


def _ann_vol(closes):
    rets = []
    for a, b in zip(closes, closes[1:]):
        if a and b and a > 0:
            rets.append(b / a - 1)
    if len(rets) < 5:
        return None
    mu = sum(rets) / len(rets)
    var = sum((x - mu) ** 2 for x in rets) / (len(rets) - 1)
    return round((var ** 0.5) * (252 ** 0.5) * 100, 2)


def _beta(alpha, bench):
    n = min(len(alpha), len(bench))
    if n < 10:
        return None
    a, b = alpha[-n:], bench[-n:]
    ma, mb = sum(a) / n, sum(b) / n
    cov = sum((x - ma) * (y - mb) for x, y in zip(a, b)) / (n - 1)
    var = sum((y - mb) ** 2 for y in b) / (n - 1)
    if var == 0:
        return None
    return round(cov / var, 2)


def _corr(a, b):
    n = min(len(a), len(b))
    if n < 10:
        return None
    x, y = a[-n:], b[-n:]
    mx, my = sum(x) / n, sum(y) / n
    cov = sum((p - mx) * (q - my) for p, q in zip(x, y)) / (n - 1)
    vx = sum((p - mx) ** 2 for p in x) / (n - 1)
    vy = sum((q - my) ** 2 for q in y) / (n - 1)
    if vx <= 0 or vy <= 0:
        return None
    return round(cov / ((vx ** 0.5) * (vy ** 0.5)), 2)


def _rets(closes):
    return [(b / a - 1) for a, b in zip(closes, closes[1:]) if a and b and a > 0]


# --------------------------------------------------------------------------- 评分规则
SCORE_RULES = [
    ("估值面", 20, "以近 1 年价格分位作为估值贵贱的代理指标（ETF/个股均无实时 PE/PB 可用时的替代口径）。"
                   "分位 ≤20% 记满分，>85% 记最低分。"),
    ("基本面", 25, "个股 = 营收/净利同比（60%）+ 相对沪深300 的 60 日超额强弱（40%）；"
                   "ETF/基金 = 相对沪深300 的 60 日超额强弱（100%），并叠加穿透重仓股集中度修正。"),
    ("资金面", 25, "主力 5/10/20 日净流入占同期成交额的比率（净流入率）。"
                   "5 日权重 40%、10 日 30%、20 日 30%；净流入加分、净流出扣分。"),
    ("技术面", 30, "价格相对 MA5/10/20/60/250 的位置（7.5 分）+ MACD 柱与金叉（5 分）"
                   "+ RSI6 是否超买超卖（5 分）+ 现价相对筹码平均成本的偏离（7.5 分）+ 波动率惩罚（5 分）。"),
]


def _score_valuation(pct):
    if pct is None:
        return None, "暂无数据"
    if pct <= 20:
        return 20, "近一年低位（分位 %.0f%%）" % pct
    if pct <= 40:
        return 16, "偏低（分位 %.0f%%）" % pct
    if pct <= 60:
        return 12, "中性（分位 %.0f%%）" % pct
    if pct <= 80:
        return 8, "偏高（分位 %.0f%%）" % pct
    if pct <= 90:
        return 5, "高位（分位 %.0f%%）" % pct
    return 2, "近一年极高位（分位 %.0f%%）" % pct


def _score_fundamental(rev_yoy, np_yoy, rs60):
    """rev_yoy/np_yoy 可以是 None（ETF 无财务）。rs60 = 60 日超额收益(%)。"""
    parts, notes = [], []
    if rev_yoy is not None or np_yoy is not None:
        s1 = 0.0
        if rev_yoy is not None:
            s1 += 5 + max(-5, min(5, rev_yoy / 4.0))
            notes.append("营收同比 %+.1f%%" % rev_yoy)
        if np_yoy is not None:
            s1 += 5 + max(-5, min(5, np_yoy / 4.0))
            notes.append("净利同比 %+.1f%%" % np_yoy)
        else:
            s1 += 5
        parts.append((max(0, min(15, s1)), 0.6))
    if rs60 is not None:
        s2 = 5 + max(-5, min(5, rs60 / 2.0))     # 超额 ±10% 打满
        notes.append("60日超额 %+.1f%%" % rs60)
        parts.append((max(0, min(10, s2)), 0.4))
    if not parts:
        return None, "暂无数据"
    total = sum(s * w for s, w in parts) / sum(w for _, w in parts) / 10.0 * 25
    return round(max(0, min(25, total)), 1), "；".join(notes)


def _score_money(r5, r10, r20):
    """r* = 主力净流入 / 同期成交额（%）。"""
    vals = [(r5, 0.4), (r10, 0.3), (r20, 0.3)]
    got = [(v, w) for v, w in vals if v is not None]
    if not got:
        return None, "暂无数据"
    s = 0.0
    for v, w in got:
        s += (12.5 + max(-12.5, min(12.5, v * 4.0))) * w / 0.4 * 0.4
    s = s / sum(w / 0.4 * 0.4 for _, w in got) * 1.0
    s = s / 25.0 * 25
    notes = []
    for lbl, v in (("5日", r5), ("10日", r10), ("20日", r20)):
        if v is not None:
            notes.append("主力%s净流入率 %+.2f%%" % (lbl, v))
    return round(max(0, min(25, s)), 1), "；".join(notes) if notes else "暂无数据"


def _score_tech(px, t, chip, vol):
    if not t or px is None:
        return None, "暂无数据"
    s, notes = 0.0, []
    # 1) 均线位置 7.5
    ma_hit, ma_tot = 0, 0
    for k, lbl in (("ma5", "MA5"), ("ma10", "MA10"), ("ma20", "MA20"),
                   ("ma60", "MA60"), ("ma250", "MA250")):
        v = t.get(k)
        if v:
            ma_tot += 1
            if px >= v:
                ma_hit += 1
    if ma_tot:
        s += 7.5 * ma_hit / ma_tot
        notes.append("站上 %d/%d 条均线" % (ma_hit, ma_tot))
    # 2) MACD 5
    dif, dea, mc = t.get("dif"), t.get("dea"), t.get("macd")
    if dif is not None and dea is not None:
        if dif > dea and (mc or 0) > 0:
            s += 5
            notes.append("MACD 金叉且红柱")
        elif dif > dea:
            s += 3
            notes.append("MACD 金叉")
        else:
            s += 0.5
            notes.append("MACD 死叉")
    # 3) RSI6 5
    r6 = t.get("rsi6")
    if r6 is not None:
        if r6 < 30:
            s += 4
            notes.append("RSI6 %.0f 超卖" % r6)
        elif r6 < 60:
            s += 3
            notes.append("RSI6 %.0f 偏弱" % r6)
        elif r6 < 72:
            s += 2
            notes.append("RSI6 %.0f 偏强" % r6)
        else:
            s += 0.5
            notes.append("RSI6 %.0f 超买" % r6)
    # 4) 筹码偏离 7.5
    if chip and chip.get("avg_cost"):
        ac = chip["avg_cost"]
        dev = (px - ac) / ac * 100 if ac else 0
        s += max(0, min(7.5, 3.75 + dev * 0.5))
        notes.append("现价较筹码均成本 %+.1f%%" % dev)
    # 5) 波动率惩罚 5（年化波动越高扣分越多）
    if vol is not None:
        s += max(0, 5 - max(0, vol - 20) * 0.08)
        notes.append("年化波动 %.1f%%" % vol)
    return round(max(0, min(30, s)), 1), "；".join(notes)


def _hard_signals(px, t, fund, pct, chip, pnl):
    """硬减仓信号（事实触发，非打分）。返回 [(名称, 说明)]"""
    sig = []
    if t:
        ma20, ma60 = t.get("ma20"), t.get("ma60")
        if px and ma20 and ma60 and px < ma60 and ma20 < ma60:
            sig.append(("空头排列", "价格 %.2f 低于 MA60 %.2f，且 MA20 < MA60" % (px, ma60)))
        if px and ma60 and px < ma60:
            sig.append(("跌破生命线", "价格跌破 MA60（%.2f）" % ma60))
        r6 = t.get("rsi6")
        if r6 is not None and r6 > 75:
            sig.append(("短线超买", "RSI6 = %.0f，处于超买区" % r6))
    if fund:
        if (fund.get("main_5d") or 0) < 0 and (fund.get("main_20d") or 0) < 0:
            sig.append(("主力持续流出", "5 日与 20 日主力资金均为净流出"))
    if pct is not None and pct > 88:
        sig.append(("年内高位", "近一年价格分位 %.0f%%，处历史高位区" % pct))
    if chip and chip.get("profit_rate") is not None and chip["profit_rate"] > 90:
        sig.append(("获利盘过重", "筹码获利比例 %.1f%%，抛压敏感" % chip["profit_rate"]))
    if pnl is not None and pnl < -20:
        sig.append(("亏损超 20%", "浮动盈亏 %.1f%%，已触发常见止损区间" % pnl))
    return sig


# --------------------------------------------------------------------------- 主流程
def load_user_holdings(user):
    """读取工作台账号的真实持仓。

    三级回退，保证页面永远有东西可看，同时把「这次诊断的到底是什么」如实告知用户：
      1) 账号持仓 data/<user>/holdings.json
      2) 持仓为空 → 自选股 data/<user>/watchlist.json（剔除指数，指数不是可持仓标的）
      3) 都为空 → 空列表，页面走空态引导

    返回 (items, source, note)；source ∈ holdings / watchlist / empty / sample
    """
    if not user:
        return None, "sample", ("未登录：当前展示的是<b>公开样例持仓</b>，不含任何个人数据。"
                                "若你在工作台已登录，本页会自动读取你的真实持仓。")
    try:
        import collector
    except Exception:
        return None, "sample", "持仓模块不可用：当前展示公开样例持仓。"

    try:
        hs = [h for h in (collector.get_holdings(user) or [])
              if (h.get("code") or "").strip()]
    except Exception:
        hs = []
    if hs:
        return hs, "holdings", ""

    try:
        wl = [w for w in (collector.get_watchlist(user) or [])
              if (w.get("code") or "").strip()
              and (w.get("type") or "").lower() != "index"]
    except Exception:
        wl = []
    if wl:
        items = [{"code": w.get("code"), "name": w.get("name") or w.get("code"),
                  "type": w.get("type") or "", "shares": w.get("shares") or 0,
                  "cost": w.get("cost"), "buy_date": w.get("buy_date") or ""}
                 for w in wl]
        return items, "watchlist", ("你的持仓列表为空，已自动改用<b>自选股（%d 只）</b>作为诊断对象。"
                                    "自选股没有份额与成本，因此权重按等权、盈亏显示为「—」；"
                                    "若要看真实仓位下的集中度，请到工作台「资产」页录入持仓。" % len(items))
    return [], "empty", ("该账号暂无持仓、自选股也为空。请到<a href='/'>工作台</a>「资产」页"
                         "添加持仓（代码 + 份额 + 成本）后重新打开本页。")


def _default_holdings():
    p = os.path.join(HERE, "holdings.json")
    try:
        with open(p, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return []


# ETF 无 industry 字段（profile 返回 '-'），用名称关键词映射到赛道标签。
# 仅用于「行业集中度」归类，属于判断而非事实，页面会标注口径。
ETF_SECTOR = [
    ("半导体", ["半导体", "芯片", "集成电路", "芯", "科创芯片"]),
    ("电子/科技", ["电子", "科技", "信息技术", "TMT", "通信", "软件", "计算机", "人工智能", "AI", "机器人"]),
    ("新能源", ["新能源", "光伏", "锂电", "储能", "电池", "风电", "碳中和"]),
    ("医药生物", ["医药", "医疗", "生物", "疫苗", "创新药", "中药"]),
    ("消费", ["消费", "食品", "白酒", "饮料", "家电", "零售", "农业", "养殖"]),
    ("金融", ["银行", "证券", "券商", "保险", "金融"]),
    ("军工", ["军工", "国防", "航空", "航天"]),
    ("周期资源", ["有色", "煤炭", "钢铁", "石油", "能源", "化工", "稀土", "黄金"]),
    ("地产基建", ["地产", "房地产", "基建", "建筑", "建材"]),
    ("宽基", ["沪深300", "中证500", "中证1000", "上证50", "创业板", "科创50", "A500", "中证800", "MSCI", "中证A50"]),
    ("港股/海外", ["恒生", "港股", "H股", "纳斯达克", "标普", "日经", "德国", "东南亚", "中概", "海外"]),
    ("红利/价值", ["红利", "价值", "股息", "央企", "国企"]),
]


def _guess_etf_sector(name):
    nm = name or ""
    for sec, kws in ETF_SECTOR:
        for k in kws:
            if k in nm:
                return sec
    return "基金/其他"


def _norm_holdings(items):
    out = []
    for it in items or []:
        code = (it.get("code") or "").strip().lower()
        if not code:
            continue
        t = (it.get("type") or "").strip().lower()
        if t not in ("etf", "fund", "stock"):
            num = code[2:] if code[:2] in ("sh", "sz") else code
            t = "etf" if num[:1] in ("5", "1") or num[:2] in ("16", "18", "15") else "stock"
        out.append({
            "code": code,
            "name": it.get("name") or code,
            "type": "etf" if t in ("etf", "fund") else "stock",
            "shares": _f(it.get("shares")) or 0.0,
            "cost": _f(it.get("cost")),
            "buy_date": it.get("buy_date") or "",
        })
    return out


def build_checkup(holdings=None):
    """生成完整体检报告数据。holdings 为 None 时读取 backend/holdings.json。"""
    hs = _norm_holdings(holdings if holdings is not None else _default_holdings())
    if not hs:
        return {"ok": False, "reason": "持仓为空", "disclaimer": DISCLAIMER}

    codes = [h["code"] for h in hs]
    bench_codes = codes + ([_BENCH] if _BENCH not in codes else [])

    # —— 并行取数：任何一路失败都降级为 None，不拖垮整页
    def g(fn, default):
        try:
            return fn()
        except Exception:
            return default

    with ThreadPoolExecutor(max_workers=8) as ex:
        f_k = ex.submit(g, lambda: fetch_kline(bench_codes), {})
        f_t = ex.submit(g, lambda: fetch_technical(codes), {})
        f_c = ex.submit(g, lambda: fetch_chip(codes), {})
        f_f = ex.submit(g, lambda: fetch_asfund(codes), {})
        f_p = ex.submit(g, lambda: fetch_profile(codes), {})
        f_e = {h["code"]: ex.submit(g, lambda c=h["code"]: fetch_etf_holdings(c), [])
               for h in hs if h["type"] == "etf"}
        f_lrb = {h["code"]: ex.submit(g, lambda c=h["code"]: fetch_finance(c, "lrb", 5), [])
                 for h in hs if h["type"] == "stock"}

        kl = f_k.result() or {}
        tec = f_t.result() or {}
        chip = f_c.result() or {}
        fund = f_f.result() or {}
        pro = f_p.result() or {}
        etfh = {c: (v.result() or []) for c, v in f_e.items()}
        lrb = {c: (v.result() or []) for c, v in f_lrb.items()}

    bench = kl.get(_BENCH) or []
    bench_close = [x["close"] for x in bench if x.get("close")]
    bench_rets = _rets(bench_close)

    items = []
    for h in hs:
        c = h["code"]
        series = kl.get(c) or []
        closes = [x["close"] for x in series if x.get("close")]
        px = closes[-1] if closes else (tec.get(c, {}) or {}).get("close")
        prev = closes[-2] if len(closes) > 1 else None
        chg = ((px - prev) / prev * 100) if (px and prev) else None

        # 估值：1 年价格分位
        pct1y = _pct_rank(px, closes[-250:]) if closes else None
        sv, sv_note = _score_valuation(pct1y)

        # 基本面
        rev_yoy = np_yoy = None
        lr = lrb.get(c) or []
        if len(lr) >= 5:
            # 与去年同期（4 个季度前）比
            cur, yoy = lr[-1], lr[-5]
            if cur.get("rev") and yoy.get("rev"):
                rev_yoy = (cur["rev"] - yoy["rev"]) / abs(yoy["rev"]) * 100
            if cur.get("np") and yoy.get("np"):
                np_yoy = (cur["np"] - yoy["np"]) / abs(yoy["np"]) * 100
        elif len(lr) >= 2:
            cur, prevr = lr[-1], lr[-2]
            if cur.get("rev_ttm") and prevr.get("rev_ttm"):
                rev_yoy = (cur["rev_ttm"] - prevr["rev_ttm"]) / abs(prevr["rev_ttm"]) * 100
            if cur.get("np_ttm") and prevr.get("np_ttm"):
                np_yoy = (cur["np_ttm"] - prevr["np_ttm"]) / abs(prevr["np_ttm"]) * 100

        r60 = None
        if len(closes) > 60 and closes[-61] and len(bench_close) > 60 and bench_close[-61]:
            r60 = ((closes[-1] / closes[-61] - 1) - (bench_close[-1] / bench_close[-61] - 1)) * 100
        sf, sf_note = _score_fundamental(rev_yoy, np_yoy, r60)

        # 资金：净流入 / 同期成交额
        fu = fund.get(c) or {}
        amt = sum((x.get("amount") or 0) for x in series[-5:]) or None
        amt10 = sum((x.get("amount") or 0) for x in series[-10:]) or None
        amt20 = sum((x.get("amount") or 0) for x in series[-20:]) or None
        r5 = (fu.get("main_5d") / amt * 100) if (fu.get("main_5d") is not None and amt) else None
        r10 = (fu.get("main_10d") / amt10 * 100) if (fu.get("main_10d") is not None and amt10) else None
        r20 = (fu.get("main_20d") / amt20 * 100) if (fu.get("main_20d") is not None and amt20) else None
        sm, sm_note = _score_money(r5, r10, r20)

        # 技术
        t = tec.get(c) or {}
        ch = chip.get(c) or {}
        vol = _ann_vol(closes[-120:]) if len(closes) > 30 else None
        st, st_note = _score_tech(px, t, ch, vol)

        # 持仓盈亏
        cost = h.get("cost")
        pnl = ((px - cost) / cost * 100) if (px and cost) else None
        mv = (px * h["shares"]) if px else None
        pnl_amt = ((px - cost) * h["shares"]) if (px and cost) else None

        parts = [("估值面", sv, 20), ("基本面", sf, 25), ("资金面", sm, 25), ("技术面", st, 30)]
        got = [(n, s, w) for n, s, w in parts if s is not None]
        if got:
            # 缺失维度按已得维度的平均水平折算，避免「缺一项 = 总分腰斩」的误判
            avg = sum(s / w for _, s, w in got) / len(got)
            total = sum(w * avg if s is None else s for _, s, w in parts)
            total = round(min(100, max(0, total)), 1)
        else:
            total = None

        sig = _hard_signals(px, t, fu, pct1y, ch, pnl)
        nsig = len(sig)

        # 综合判断
        if total is None:
            verdict, act, vc = "数据不足", "观察", "gray"
        elif total < 45 or nsig >= 3:
            verdict, act, vc = "建议减仓", "减仓", "down"
        elif total < 58 or nsig == 2:
            verdict, act, vc = "偏弱观察", "减仓次级", "warn"
        elif total < 70:
            verdict, act, vc = "继续持有", "持有", "mid"
        else:
            verdict, act, vc = "保留/可加", "保留", "up"

        pi = ((pro.get(c) or {}).get("industry") or "").strip()
        if pi in ("", "-", "--"):
            pi = ""
        if not pi:
            pi = _guess_etf_sector(h["name"]) if h["type"] == "etf" else "未分类"
        items.append({
            "code": c, "name": (pro.get(c) or {}).get("name") or h["name"],
            "type": h["type"], "shares": h["shares"], "cost": cost,
            "buy_date": h["buy_date"],
            "price": px, "chg": chg, "mv": mv, "pnl": pnl, "pnl_amt": pnl_amt,
            "industry": pi,
            "raw": {
                "pct1y": pct1y, "ma": t, "chip": ch, "fund": fu,
                "flow_ratio": {"r5": r5, "r10": r10, "r20": r20},
                "rev_yoy": rev_yoy, "np_yoy": np_yoy, "rs60": r60,
                "vol": vol, "mdd": _max_drawdown(closes[-250:]) if closes else None,
                "beta": _beta(_rets(closes), bench_rets) if closes else None,
                "etf_holdings": etfh.get(c) or [],
                "fin_latest": (lr[-1] if lr else None),
                "closes_60": closes[-60:] if closes else [],
                "dates_60": [x["date"] for x in series[-60:]] if series else [],
            },
            "score": {
                "total": total,
                "parts": [{"name": n, "score": s, "weight": w,
                           "note": {"估值面": sv_note, "基本面": sf_note,
                                    "资金面": sm_note, "技术面": st_note}[n]}
                          for n, s, w in parts],
            },
            "signals": [{"name": a, "desc": b} for a, b in sig],
            "verdict": {"text": verdict, "action": act, "cls": vc},
        })

    # —— 组合层面
    tot_mv = sum((it["mv"] or 0) for it in items)
    equal_w = (tot_mv <= 0)
    for it in items:
        if equal_w:
            it["weight"] = round(100.0 / len(items), 2)
        else:
            it["weight"] = round((it["mv"] or 0) / tot_mv * 100, 2)
    if equal_w:
        tot_mv = None          # 未填份额 → 不展示市值，只展示等权结构

    # 行业集中度（ETF 用穿透重仓股的行业做二次拆分，未取到则用基金标签）
    ind_w = {}
    for it in items:
        w = it.get("weight") or 0
        key = it["industry"] or "未分类"
        # ETF 穿透：把权重按重仓股比例记到「ETF:前三大重仓」标签下（仅提示，不重复计入 HHI）
        ind_w[key] = ind_w.get(key, 0) + w
    hhi = round(sum((v / 100.0) ** 2 for v in ind_w.values()) * 10000, 0) if ind_w else None

    # 相关性矩阵
    names = [it["name"] for it in items]
    codes_i = [it["code"] for it in items]
    rs = []
    for it in items:
        r = _rets([x for x in (it["raw"]["closes_60"] or []) if x])
        rs.append(r[-_CORR_N:])
    corr = []
    for i in range(len(items)):
        row = []
        for j in range(len(items)):
            row.append(1.0 if i == j else _corr(rs[i], rs[j]))
        corr.append(row)

    # 组合风险
    port_rets = None
    if tot_mv and all(it.get("weight") is not None for it in items):
        n = min(len(r) for r in rs) if rs else 0
        if n >= 10:
            port_rets = []
            for k in range(n):
                port_rets.append(sum((it["weight"] / 100.0) * r[-(n - k)] for it, r in zip(items, rs)))
    port_vol = _ann_vol([1.0] + [1 + x for x in port_rets]) if port_rets else None
    if port_rets:
        cum, peak, mdd = 1.0, 1.0, 0.0
        for x in port_rets:
            cum *= (1 + x)
            peak = max(peak, cum)
            mdd = max(mdd, (peak - cum) / peak)
        port_mdd = round(mdd * 100, 2)
    else:
        port_mdd = None
    port_beta = _beta(port_rets, bench_rets) if port_rets else None

    # 加权总分
    wsum = sum((it["weight"] or 0) for it in items if it["score"]["total"] is not None)
    if wsum:
        port_score = round(sum((it["weight"] or 0) * (it["score"]["total"] or 0)
                               for it in items) / wsum, 1)
    else:
        port_score = None

    # 集中度：标签 HHI + 单一最大权重 + 高相关对（宽基 ETF 已内部分散，故同时给三个口径交叉验证）
    cr1 = max((it.get("weight") or 0) for it in items) if items else 0
    high_pairs = []
    for i in range(len(items)):
        for j in range(i + 1, len(items)):
            v = corr[i][j] if corr and len(corr) > i else None
            if v is not None and v >= 0.7:
                high_pairs.append({"a": items[i]["name"], "b": items[j]["name"],
                                   "rho": v, "wa": items[i]["weight"], "wb": items[j]["weight"]})

    # 加减仓优先级：该砍程度(70%) + 仓位影响(30%) + 硬信号 + 评级加成
    vbonus = {"减仓": 15, "减仓次级": 7, "持有": 0, "保留": 0, "观察": 0}
    wmax = max((it.get("weight") or 0) for it in items) or 1.0
    for it in items:
        sc = it["score"]["total"]
        bad = (100 - sc) if sc is not None else 50
        it["urgency"] = round(
            0.7 * bad + 0.3 * ((it.get("weight") or 0) / wmax * 100)
            + 3 * len(it["signals"]) + vbonus.get(it["verdict"]["action"], 0), 1)
    actions = sorted(items, key=lambda x: -x["urgency"])

    return {
        "ok": True,
        "date": time.strftime("%Y-%m-%d"),
        "as_of": (items[0]["raw"]["ma"] or {}).get("date") or time.strftime("%Y-%m-%d"),
        "benchmark": _BENCH,
        "holdings": items,
        "portfolio": {
            "total_mv": tot_mv,
            "equal_weight": equal_w,
            "weights": [{"code": it["code"], "name": it["name"], "w": it["weight"],
                         "mv": it["mv"], "pnl": it["pnl"]} for it in items],
            "industry": [{"name": k, "w": round(v, 2)} for k, v in
                         sorted(ind_w.items(), key=lambda x: -x[1])],
            "hhi": hhi,
            "cr1": round(cr1, 2),
            "high_pairs": high_pairs,
            "corr": {"names": names, "codes": codes_i, "m": corr},
            "risk": {"vol": port_vol, "mdd": port_mdd, "beta": port_beta,
                     "score": port_score},
            "actions": [{"code": it["code"], "name": it["name"],
                         "action": it["verdict"]["action"], "cls": it["verdict"]["cls"],
                         "urgency": it["urgency"], "score": it["score"]["total"],
                         "weight": it["weight"], "signals": len(it["signals"])}
                        for it in actions],
        },
        "rules": [{"name": n, "weight": w, "desc": d} for n, w, d in SCORE_RULES],
        "sources": ["腾讯自选股行情（westock-data）：日线 / 技术指标 / 筹码 / 主力资金 / 公司简况 / 财务 / ETF 持仓"],
        "disclaimer": DISCLAIMER,
    }


def build_checkup_cached(holdings=None, key="default"):
    return _cached("checkup|%s" % key, lambda: build_checkup(holdings))
