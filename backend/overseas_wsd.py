# -*- coding: utf-8 -*-
"""backend/overseas_wsd.py —— 海外板块增强数据源（westockdata / 腾讯自选股）

【定位】
  为 /overseas 海外板块页补充「现有东方财富/腾讯接口之外」的数据：
    - 港股明星股行情（腾讯/阿里/美团/小米/中芯等，kline 计算日涨跌）
    - 美股明星股行情（苹果/英伟达/微软/特斯拉/谷歌/亚马逊等）
    - 海外投资日历（美国经济数据 / 央行事件）
  现有 get_global/markets_us/markets_ap 已覆盖指数与板块，本模块只补「个股 + 日历」。

【调用方式】
  通过 `npx -y westock-data-clawhub@1.0.4 <cmd>`（腾讯自选股公开数据，免授权）。
  全程 subprocess + 超时 + try/except 容错：任一失败返回 None，
  对应小节在报告里显示「暂无数据」，绝不影响整页、绝不编造。

【合规】
  - 港股 = 港元(HK$)，美股 = 美元(US$)，展示时必须标注，禁止用人民币符号。
  - 日涨跌幅由最近两个「有效交易日」收盘价计算（盘前/休市的种子K线 open=0 会被跳过）。
"""
import json
import re
import subprocess
import threading
import time

_PKG = "westock-data-clawhub@1.0.4"
_TTL = 300          # 缓存秒数（行情/日历都不必秒级新鲜）
_LOCK = threading.Lock()
_CACHE = {}         # key -> (ts, value)

# 港股明星股（代码 -> 中文名）。指数已由 get_global 覆盖，这里只放个股。
HK_STOCKS = [
    ("hk00700", "腾讯控股"),
    ("hk09988", "阿里巴巴-W"),
    ("hk03690", "美团-W"),
    ("hk01810", "小米集团-W"),
    ("hk00981", "中芯国际"),
    ("hk01211", "比亚迪股份"),
]
# 美股明星股（代码 -> 中文名）。
US_STOCKS = [
    ("usAAPL", "苹果"),
    ("usNVDA", "英伟达"),
    ("usMSFT", "微软"),
    ("usTSLA", "特斯拉"),
    ("usGOOGL", "谷歌A"),
    ("usAMZN", "亚马逊"),
]


# ---------------------------------------------------------------- 基础调用
def _run(args, timeout=45):
    """执行一次 npx 调用，返回 stdout 文本；失败/超时/非零退出返回 None。"""
    try:
        r = subprocess.run(["npx", "-y", _PKG] + args,
                           capture_output=True, text=True, timeout=timeout)
        if r.returncode != 0:
            return None
        out = (r.stdout or "").strip()
        return out or None
    except Exception:
        return None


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


# ---------------------------------------------------------------- Markdown 解析
def _parse_md_table(text):
    """把 westockdata 的 Markdown 表格解析成 [{col:val}, ...]。失败返回 []。"""
    if not text:
        return []
    rows = []
    header = None
    for ln in text.splitlines():
        ln = ln.strip()
        if not (ln.startswith("|") and ln.endswith("|")):
            continue
        cells = [c.strip() for c in ln.strip("|").split("|")]
        if header is None:
            header = cells
            continue
        if all(re.fullmatch(r":?-{2,}:?", c or "---") for c in cells):
            continue                    # 分隔行 | --- | --- |
        if len(cells) != len(header):
            continue
        rows.append(dict(zip(header, cells)))
    return rows


def _f(x):
    try:
        return float(str(x).replace(",", ""))
    except Exception:
        return None


# ---------------------------------------------------------------- 行情（kline → 日涨跌）
def _latest_change(rows):
    """从某 symbol 的 kline 行算「最新有效收盘 + 日涨跌幅」。

    跳过 open=0 的种子K线（盘前/休市当日），用最近两个有效交易日收盘算涨跌幅。
    rows 已按日期升序（或混杂），内部自行排序。返回 (date, last, pct) 或 None。
    """
    def _ok(r):
        o = _f(r.get("open"))
        l = _f(r.get("last"))
        return l is not None and (o is None or o != 0) and r.get("date")
    valid = sorted([r for r in rows if _ok(r)], key=lambda r: r["date"])
    if not valid:
        return None
    latest = valid[-1]
    last = _f(latest.get("last"))
    pct = None
    if len(valid) >= 2:
        prev = _f(valid[-2].get("last"))
        if last is not None and prev:
            pct = (last - prev) / prev * 100.0
    return (latest.get("date"), last, pct)


def _quotes(stock_list, cache_key):
    """批量取一组股票的最新收盘 + 日涨跌。返回 [{code,name,date,last,pct}]，失败 None。"""
    def _do():
        codes = ",".join(c for c, _ in stock_list)
        out = _run(["kline", codes, "--period", "day", "--limit", "4"], timeout=60)
        rows = _parse_md_table(out)
        if not rows:
            return None
        by_sym = {}
        for r in rows:
            by_sym.setdefault(r.get("symbol"), []).append(r)
        res = []
        for code, name in stock_list:
            ch = _latest_change(by_sym.get(code, []))
            if ch:
                res.append({"code": code, "name": name,
                            "date": ch[0], "last": ch[1], "pct": ch[2]})
            else:
                res.append({"code": code, "name": name,
                            "date": None, "last": None, "pct": None})
        return res if any(x["last"] is not None for x in res) else None
    return _cached(cache_key, _do)


def get_hk_quotes():
    return _quotes(HK_STOCKS, "hk_quotes")


def get_us_quotes():
    return _quotes(US_STOCKS, "us_quotes")


# ---------------------------------------------------------------- 投资日历
def get_calendar(country=2, limit=10):
    """海外投资日历。country: 1中国 2美国 3港股。返回 [{date,time,content,imp,prev,predict,cur}]。"""
    def _do():
        import datetime as _dt
        today = _dt.date.today().strftime("%Y-%m-%d")
        out = _run(["calendar", today, "--country", str(country),
                    "--indicator", "1", "--limit", str(limit)], timeout=60)
        rows = _parse_md_table(out)
        if not rows:
            return None
        res = []
        for r in rows:
            res.append({
                "date": r.get("date"), "time": r.get("time"),
                "content": r.get("Content"),
                "imp": r.get("Weightiness"),
                "prev": r.get("Previous"), "predict": r.get("Predict"),
                "cur": r.get("CurrentValue"),
            })
        return res or None
    return _cached("calendar_%s" % country, _do)


if __name__ == "__main__":
    print("HK:", json.dumps(get_hk_quotes(), ensure_ascii=False, indent=1)[:800])
    print("US:", json.dumps(get_us_quotes(), ensure_ascii=False, indent=1)[:800])
    print("CAL:", json.dumps(get_calendar(), ensure_ascii=False, indent=1)[:800])
