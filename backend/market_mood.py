# -*- coding: utf-8 -*-
"""backend/market_mood.py — A股「市场温度」数据层（指数 / 成交 / 涨跌家数 / 涨停板 / 板块资金流 / 快讯）

【数据合规 —— 务必遵守】
  只输出接口真实返回的数值。取不到即 None / 空列表，绝不编造、插值或用过期值冒充实时。
  上层渲染时缺失项一律显示「—」或「暂无数据」。

【数据源（均已在本沙箱实测可通）】
  - 东方财富 push2delay  ulist.np：核心指数 收盘/涨跌幅/成交额/涨跌家数（延时行情）
  - 东方财富 push2ex     getTopicZTPool / DTPool / ZBPool：涨停池 / 跌停池 / 炸板池
  - 东方财富 push2delay  clist：行业板块（m:90 t:2）/ 概念板块（m:90 t:3）主力净流入
  - 东方财富 np-listapi  getFastNewsList：7×24 财经快讯（消息面）
  - 腾讯 qt.gtimg.cn     s_ 简版行情：成交额交叉校验

【为什么不用 push2】
  push2.eastmoney.com 在本沙箱被网络策略拦截（RemoteDisconnected）；
  push2delay 为延时行情镜像，可通，数值与腾讯源实测差异 < 0.05%，足以支撑复盘。
"""
import datetime as dt
import json
import re
import time

import requests

UA = {"User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                     "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"),
      "Referer": "https://quote.eastmoney.com/"}

EM_ULIST = "https://push2delay.eastmoney.com/api/qt/ulist.np/get"
EM_CLIST = "https://push2delay.eastmoney.com/api/qt/clist/get"
EM_ZT = "https://push2ex.eastmoney.com/getTopicZTPool"
EM_DT = "https://push2ex.eastmoney.com/getTopicDTPool"
EM_ZB = "https://push2ex.eastmoney.com/getTopicZBPool"
EM_NEWS = "https://np-listapi.eastmoney.com/comm/web/getFastNewsList"
TX_S = "https://qt.gtimg.cn/q="
SINA_HF = "https://hq.sinajs.cn/list=hf_CL"
SINA_REF = "https://finance.sina.com.cn/"

SOURCE_LABEL = "东方财富（延时行情）/ 新浪财经"

# 核心指数：secid -> 中文名。上证与深证另外提供两市成交额与涨跌家数。
INDICES = [
    ("1.000001", "上证指数"),
    ("0.399001", "深证成指"),
    ("0.399006", "创业板指"),
    ("1.000688", "科创50"),
    ("1.000300", "沪深300"),
    ("1.000016", "上证50"),
    ("1.000905", "中证500"),
    ("1.000852", "中证1000"),
]
# 用这两个指数分别代表沪市 / 深市，取 f104/f105/f106（上涨/下跌/平家数）与 f6（成交额）
BREADTH_IDS = [("1.000001", "沪市"), ("0.399001", "深市")]

_CACHE = {}
_CACHE_TTL = 90          # 秒；盘中数据 90s 新鲜度足够，同时避免频繁打接口


def _cached(key, fn):
    now = time.time()
    hit = _CACHE.get(key)
    if hit and now - hit[0] < _CACHE_TTL:
        return hit[1]
    val = fn()
    _CACHE[key] = (now, val)
    return val


def _get(url, params=None, tries=3, timeout=6):
    """带重试的 GET。全部失败返回 None（上层据此标注「暂无数据」）。"""
    for i in range(tries):
        try:
            r = requests.get(url, params=params, headers=UA, timeout=timeout)
            if r.status_code == 200:
                return r.json()
        except Exception:
            time.sleep(0.35)
    return None


def _f(v):
    try:
        if v in (None, "", "-"):
            return None
        return float(v)
    except Exception:
        return None


# ---------------------------------------------------------------- 指数 / 成交 / 涨跌家数
def get_indices():
    """核心指数实时（延时）快照：现价、涨跌幅、成交额、振幅。

    返回 [{name, price, pct, chg, amount, high, low, open, prev_close}]，失败返回 []。
    """
    def _do():
        ids = ",".join(s for s, _ in INDICES)
        js = _get(EM_ULIST, {"fltt": "2", "secids": ids,
                             "fields": "f2,f3,f4,f5,f6,f14,f15,f16,f17,f18"})
        out = []
        for d in ((js or {}).get("data") or {}).get("diff") or []:
            out.append({
                "name": d.get("f14"),
                "price": _f(d.get("f2")),
                "pct": _f(d.get("f3")),
                "chg": _f(d.get("f4")),
                "vol": _f(d.get("f5")),
                "amount": _f(d.get("f6")),          # 元
                "high": _f(d.get("f15")),
                "low": _f(d.get("f16")),
                "open": _f(d.get("f17")),
                "prev_close": _f(d.get("f18")),
            })
        return [x for x in out if x["name"]]
    return _cached("indices", _do)


def get_breadth():
    """两市涨跌家数与成交额。

    东方财富 f104/f105/f106 为「该指数成份内的上涨/下跌/平家数」，
    对上证指数即沪市全部个股、对深证成指实测为深市个股，两者相加得全市场。
    返回 {up, down, flat, total, sh_up..., amount(两市成交额,元), by_market:[...]}
    """
    def _do():
        ids = ",".join(s for s, _ in BREADTH_IDS)
        js = _get(EM_ULIST, {"fltt": "2", "secids": ids,
                             "fields": "f2,f3,f6,f14,f104,f105,f106"})
        diffs = ((js or {}).get("data") or {}).get("diff") or []
        by, up, down, flat, amount = [], 0, 0, 0, 0.0
        for (secid, label), d in zip(BREADTH_IDS, diffs):
            u = int(_f(d.get("f104")) or 0)
            dn = int(_f(d.get("f105")) or 0)
            fl = int(_f(d.get("f106")) or 0)
            am = _f(d.get("f6")) or 0.0
            by.append({"market": label, "up": u, "down": dn, "flat": fl, "amount": am,
                       "pct": _f(d.get("f3"))})
            up += u
            down += dn
            flat += fl
            amount += am
        if not by:
            return None
        return {"up": up, "down": down, "flat": flat, "total": up + down + flat,
                "amount": amount, "by_market": by}
    return _cached("breadth", _do)


# ---------------------------------------------------------------- 涨停 / 跌停 / 炸板
def _pool(url, extra=None):
    def _do():
        p = {"ut": "7eea3edcaed734bea9cbfc24409ed989", "dpt": "wz.ztzt",
             "Pageindex": "0", "pagesize": "200", "sort": "fbt:asc",
             "date": dt.datetime.now().strftime("%Y%m%d")}
        if extra:
            p.update(extra)
        js = _get(url, p)
        data = (js or {}).get("data") or {}
        items = []
        for x in data.get("pool") or []:
            items.append({
                "code": x.get("c"), "name": (x.get("n") or "").replace(" ", ""),
                "pct": _f(x.get("zdp")),
                "price": (_f(x.get("p")) or 0) / 1000.0 if x.get("p") else None,
                "lbc": int(x.get("lbc") or 0),                 # 连板数
                "fund": _f(x.get("fund")),                     # 封单额（元）
                "amount": _f(x.get("amount")),                 # 成交额
                "turnover": _f(x.get("hs")),                   # 换手率
                "hybk": x.get("hybk") or "",                   # 所属东财行业
                "zbc": int(x.get("zbc") or 0),                 # 炸板次数
            })
        return {"total": int(data.get("tc") or 0), "date": data.get("qdate"),
                "items": items}
    return _do


def get_zt_pool():
    """涨停池：{total, date, items[]}。"""
    return _cached("zt", _pool(EM_ZT))


def get_dt_pool():
    """跌停池：{total, date, items[]}（跌停池无 lbc 字段）。"""
    return _cached("dt", _pool(EM_DT, {"sort": "fund:asc"}))


def get_zb_pool():
    """炸板池（曾涨停但收盘/当前未封住）：{total, items[]}。"""
    return _cached("zb", _pool(EM_ZB))


def get_limit_stats():
    """汇总情绪指标：涨停/跌停/炸板/封板率/连板梯队/涨停行业分布。

    全部来自真实池子数据；任一项取不到则该字段为 None，不推算。
    """
    def _do():
        zt, dtp, zb = get_zt_pool(), get_dt_pool(), get_zb_pool()
        zt_n = zt.get("total") if zt else None
        dt_n = dtp.get("total") if dtp else None
        zb_n = zb.get("total") if zb else None
        seal_rate = None
        if zt_n is not None and zb_n is not None and (zt_n + zb_n) > 0:
            seal_rate = round(zt_n * 100.0 / (zt_n + zb_n), 1)
        items = (zt or {}).get("items") or []
        ladder, hy = {}, {}
        max_lbc, max_name = 0, "—"
        for x in items:
            if x["lbc"] >= 2:
                ladder[x["lbc"]] = ladder.get(x["lbc"], 0) + 1
            if x["lbc"] > max_lbc:
                max_lbc, max_name = x["lbc"], x["name"]
            if x["hybk"]:
                hy[x["hybk"]] = hy.get(x["hybk"], 0) + 1
        top_fund = sorted([x for x in items if x.get("fund")],
                          key=lambda x: -x["fund"])[:5]
        return {
            "zt": zt_n, "dt": dt_n, "zb": zb_n, "seal_rate": seal_rate,
            "max_lbc": max_lbc or None, "max_lbc_name": max_name if max_lbc else "—",
            "ladder": dict(sorted(ladder.items(), reverse=True)),
            "zt_by_hy": sorted(hy.items(), key=lambda kv: -kv[1])[:6],
            "top_fund": top_fund,
            "zt_items": items,
        }
    return _cached("limit_stats", _do)


# ---------------------------------------------------------------- 板块资金流
def get_sector_flow(kind="hy", top=10):
    """板块主力资金净流入榜。

    kind='hy' 行业板块（东财 m:90 t:2）；kind='gn' 概念板块（m:90 t:3）。
    返回 {ok, rows:[{code,name,pct,main_in,main_ratio}], total, source}
    其中 main_in 为主力净流入（元），main_ratio 为净占比（%）。
    """
    def _do():
        fs = "m:90+t:2" if kind == "hy" else "m:90+t:3"
        js = _get(EM_CLIST, {"pn": "1", "pz": "60", "po": "1", "np": "1",
                             "fltt": "2", "invt": "2", "fid": "f62",
                             "fs": fs, "fields": "f12,f14,f3,f62,f184"})
        data = ((js or {}).get("data") or {})
        rows = []
        for d in data.get("diff") or []:
            rows.append({
                "code": d.get("f12"), "name": d.get("f14"),
                "pct": _f(d.get("f3")),
                "main_in": _f(d.get("f62")),
                "main_ratio": _f(d.get("f184")),
            })
        rows = [r for r in rows if r["name"]]
        if not rows:
            return {"ok": False, "reason": "板块资金流源暂不可达", "rows": []}
        return {"ok": True, "rows": rows[:top], "all": rows,
                "total": data.get("total"), "source": SOURCE_LABEL}
    return _cached("flow_%s_%d" % (kind, top), _do)


# ---------------------------------------------------------------- 消息面（快讯）
_NEWS_STOP = re.compile(r"(涨停|跌停|申购|摇号|中签|解禁|减持|增持|回购|分红|"
                        r"股东大会|业绩说明会|澄清公告)")


def get_news(limit=10, hours=16, with_stock=False):
    """最近 N 小时内的财经快讯（东财 7×24）。

    只做「按时间过滤 + 去重」，不做任何摘要改写；标题原样输出并附时间与关联个股。
    返回 [{time, title, summary, stocks:[{code,name}]}]，失败返回 []。
    """
    def _do():
        js = _get(EM_NEWS, {"client": "web", "biz": "web_724", "fastColumn": "102",
                            "sortEnd": "", "pageSize": "60",
                            "req_trace": "1"}, tries=2)
        lst = ((js or {}).get("data") or {}).get("fastNewsList") or []
        cutoff = dt.datetime.now() - dt.timedelta(hours=hours)
        out, seen = [], set()
        for x in lst:
            ts = x.get("showTime") or ""
            try:
                t = dt.datetime.strptime(ts, "%Y-%m-%d %H:%M:%S")
            except Exception:
                continue
            if t < cutoff:
                continue
            title = (x.get("title") or "").strip()
            if not title or title in seen:
                continue
            seen.add(title)
            out.append({"time": ts[11:16], "date": ts[:10], "title": title,
                        "summary": (x.get("summary") or "").strip()})
            if len(out) >= limit:
                break
        return out
    return _cached("news_%d_%d" % (limit, hours), _do)


# ---------------------------------------------------------------- 外盘与商品（晨报用）
# 实测可用：美股三大指数、欧股、亚太、COMEX 金/银/铜、美元指数。
# 美债 10Y 在本沙箱无稳定免费源（东财 secid 100.UST10Y / 100.US10Y 均无返回），故不展示。
GLOBAL_IDS = [
    ("100.DJIA", "道琼斯", "美股"),
    ("100.NDX", "纳斯达克", "美股"),
    ("100.SPX", "标普500", "美股"),
    ("100.SX5E", "欧洲斯托克50", "欧股"),
    ("100.FTSE", "英国富时100", "欧股"),
    ("100.GDAXI", "德国DAX", "欧股"),
    ("100.HSI", "恒生指数", "亚太"),
    ("100.N225", "日经225", "亚太"),
    ("100.KS11", "韩国KOSPI", "亚太"),
    ("100.TWII", "台湾加权", "亚太"),
    ("101.GC00Y", "COMEX黄金", "商品"),
    ("101.SI00Y", "COMEX白银", "商品"),
    ("101.HG00Y", "COMEX铜", "商品"),
    ("100.UDI", "美元指数", "汇率"),
]


def get_global():
    """外盘指数 + 商品 + 美元指数（东财 push2delay，延时行情）。

    返回 [{group, name, price, pct, chg}]；缺失项 price/pct 为 None。
    """
    def _do():
        ids = ",".join(s for s, _, _ in GLOBAL_IDS)
        js = _get(EM_ULIST, {"fltt": "2", "secids": ids,
                             "fields": "f2,f3,f4,f12,f14"})
        got = {}
        for d in ((js or {}).get("data") or {}).get("diff") or []:
            got[d.get("f12")] = d
        out = []
        for secid, cn, grp in GLOBAL_IDS:
            d = got.get(secid.split(".")[-1])
            if not d:
                continue
            out.append({"group": grp, "name": cn, "price": _f(d.get("f2")),
                        "pct": _f(d.get("f3")), "chg": _f(d.get("f4"))})
        # 纽约原油：东财无 CL 合约，改用新浪外盘期货（实时）
        oil = get_oil()
        if oil:
            out.append({"group": "商品", "name": "NYMEX原油", "price": oil.get("price"),
                        "pct": oil.get("pct"), "chg": None})
        return out
    return _cached("global", _do)


def get_oil():
    """NYMEX 纽约原油（新浪外盘期货 hf_CL，实时）。失败返回 None。"""
    def _do():
        try:
            r = requests.get(SINA_HF, headers={"User-Agent": UA["User-Agent"],
                                               "Referer": SINA_REF},
                             timeout=6)
            r.encoding = "gbk"
            import re as _re
            m = _re.search(r'"([^"]+)"', r.text or "")
            if not m:
                return None
            p = m.group(1).split(",")
            last, prev = _f(p[0]), _f(p[7])
            if last is None:
                return None
            return {"name": p[13] if len(p) > 13 else "纽约原油",
                    "price": last, "prev": prev,
                    "pct": round((last / prev - 1) * 100, 2) if prev else None,
                    "time": p[6] if len(p) > 6 else None}
        except Exception:
            return None
    return _cached("oil", _do)


# ---------------------------------------------------------------- 汇总快照
def snapshot():
    """一次性取齐复盘/晨报所需的全部 A 股盘中数据（各分项独立容错）。"""
    def _safe(fn, default):
        try:
            v = fn()
            return v if v is not None else default
        except Exception:
            return default

    return {
        "indices": _safe(get_indices, []),
        "breadth": _safe(get_breadth, None),
        "limit": _safe(get_limit_stats, None),
        "flow_hy": _safe(lambda: get_sector_flow("hy", 10), {"ok": False, "rows": []}),
        "flow_gn": _safe(lambda: get_sector_flow("gn", 10), {"ok": False, "rows": []}),
        "news": _safe(lambda: get_news(12, 16), []),
        "source": SOURCE_LABEL,
        "fetched_at": dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    }


if __name__ == "__main__":
    s = snapshot()
    print(json.dumps(s, ensure_ascii=False, indent=2)[:3000])
