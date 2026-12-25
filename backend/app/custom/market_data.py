# -*- coding: utf-8 -*-
"""公共行情数据层 market_data（TSP 自定义扩展共用，不触碰 TSP 主线数据源）。

- HTTP 工具：http_get
- 实时行情：腾讯 qt.gtimg.cn（A 股 / 指数 / ETF，批量）
- 日 K：东财 push2his → 腾讯 fqkline（前复权）→ 新浪日K 三层兜底，每源最多 2 次重试，
  东财连续失败后冷却 5 分钟；10 分钟内存缓存
- 全市场广度：新浪 hs_a 分页汇总（涨跌家数 / 两市成交额）
- 数据源健康：每个源最近成功/失败时间、错误摘要、冷却截止时间 → health()

不依赖第三方包：HTTP 用 urllib，状态存内存。
"""
from __future__ import annotations

import json
import re
import threading
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor

UA = "Mozilla/5.0"
EM_KLINE_COOLDOWN_S = 300
KLINE_TTL_S = 600
_KLINE_MEM: dict[tuple, tuple[float, dict]] = {}
_MEM_LOCK = threading.Lock()
_STATUS_LOCK = threading.Lock()
_STATUS: dict[str, dict] = {}


# --------------------------------------------------------------------------- http / numbers
def http_get(url: str, headers: dict | None = None, timeout: int = 15, encoding: str | None = None) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": UA, **(headers or {})})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read()
    if encoding:
        return raw.decode(encoding, errors="replace")
    return raw.decode("utf-8", errors="replace")


def to_float(v, default=None):
    try:
        if v in (None, "", "-", "--"):
            return default
        return float(v)
    except (TypeError, ValueError):
        return default


# --------------------------------------------------------------------------- source health
def _ok(src: str) -> None:
    now = time.time()
    with _STATUS_LOCK:
        s = _STATUS.setdefault(src, {"ok": 0, "fail": 0})
        s["ok"] = s.get("ok", 0) + 1
        s["last_ok"] = now
        s["last_error"] = None
        s["down_until"] = 0


def _fail(src: str, err: Exception | str, cooldown: float = 0) -> None:
    now = time.time()
    with _STATUS_LOCK:
        s = _STATUS.setdefault(src, {"ok": 0, "fail": 0})
        s["fail"] = s.get("fail", 0) + 1
        s["last_fail"] = now
        s["last_error"] = str(err)[:160]
        if cooldown:
            s["down_until"] = now + cooldown


def _cooling(src: str) -> float:
    """返回冷却剩余秒数（0 表示不在冷却）。"""
    with _STATUS_LOCK:
        s = _STATUS.get(src) or {}
        return max(0.0, float(s.get("down_until") or 0) - time.time())


def _fmt_ts(ts: float | None) -> str | None:
    if not ts:
        return None
    return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(ts))


SOURCE_LABELS = {
    "tencent_quote": "腾讯实时行情 qt.gtimg.cn",
    "eastmoney_kline": "东财日K push2his",
    "tencent_kline": "腾讯前复权日K fqkline",
    "sina_kline": "新浪日K getKLineData",
    "sina_breadth": "新浪全市场广度 hs_a",
    "eastmoney_fund": "东财基金净值/估值",
}


def health() -> dict:
    now = time.time()
    with _STATUS_LOCK:
        snap = {k: dict(v) for k, v in _STATUS.items()}
    out = []
    for name, label in SOURCE_LABELS.items():
        s = snap.get(name) or {}
        down_until = float(s.get("down_until") or 0)
        cooling_s = max(0.0, down_until - now)
        if s.get("last_ok") is None and s.get("last_fail") is None:
            state = "untested"
        elif cooling_s > 0:
            state = "cooling"
        elif s.get("last_error") and (s.get("last_fail") or 0) > (s.get("last_ok") or 0):
            state = "down"
        else:
            state = "ok"
        out.append(
            {
                "name": name,
                "label": label,
                "state": state,
                "ok": s.get("ok", 0),
                "fail": s.get("fail", 0),
                "last_ok": _fmt_ts(s.get("last_ok")),
                "last_fail": _fmt_ts(s.get("last_fail")),
                "last_error": s.get("last_error"),
                "cooling_s": round(cooling_s, 1),
            }
        )
    kline_mem_keys = len(_KLINE_MEM)
    return {"ok": True, "checked_at": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(now)), "sources": out, "kline_cache_entries": kline_mem_keys}


# --------------------------------------------------------------------------- quotes (tencent)
def fetch_quotes(codes: list[str]) -> dict:
    """腾讯实时行情批量查询；codes 形如 sh600519 / sz000001 / sh000001 / bj899050。"""
    out: dict[str, dict] = {}
    for i in range(0, len(codes), 50):
        batch = codes[i : i + 50]
        try:
            text = http_get("https://qt.gtimg.cn/q=" + ",".join(batch), timeout=10, encoding="gbk")
            _ok("tencent_quote")
        except Exception as e:  # noqa: BLE001
            _fail("tencent_quote", e)
            continue
        for line in text.split(";"):
            m = re.search(r'v_([A-Za-z0-9]+)="(.*)"', line.strip())
            if not m:
                continue
            code, body = m.group(1), m.group(2)
            f = body.split("~")
            if len(f) < 38:
                continue
            price = to_float(f[3])
            if price is None:
                continue
            t = f[30] or ""
            out[code] = {
                "code": code,
                "name": f[1],
                "price": price,
                "prev_close": to_float(f[4]),
                "open": to_float(f[5]),
                "high": to_float(f[33]),
                "low": to_float(f[34]),
                "change": to_float(f[31]),
                "pct": to_float(f[32]),
                "volume": to_float(f[6]),
                "amount_wan": to_float(f[37]),
                "turnover": to_float(f[38]),
                "time": f"{t[:4]}-{t[4:6]}-{t[6:8]}" if len(t) >= 8 else (t or None),
                "raw_time": t,
                "src": "tencent",
            }
    return out


# --------------------------------------------------------------------------- kline (3 sources)
def sym_prefix(code: str) -> str:
    return ("sh" if code[0] in ("5", "6", "9") else "bj" if code[0] in ("4", "8") else "sz") + code


def _kline_em(code: str, days: int, fqt: int) -> tuple[list[dict], str]:
    """东财 push2his 日K。失败或返回空直接抛异常。"""
    secid = ("1." if code[0] in ("5", "6") else "0.") + code
    url = (
        "https://push2his.eastmoney.com/api/qt/stock/kline/get"
        f"?secid={secid}&fields1=f1,f2,f3,f4,f5,f6"
        "&fields2=f51,f52,f53,f54,f55,f56,f57,f58,f59,f60,f61"
        f"&klt=101&fqt={int(fqt)}&beg=0&end=20500101&lmt={days}"
    )
    data = json.loads(http_get(url, headers={"Referer": "https://quote.eastmoney.com/"}, timeout=8))
    dd = (data or {}).get("data") or {}
    rows = []
    for s in dd.get("klines") or []:
        p = s.split(",")
        if len(p) < 9:
            continue
        rows.append(
            {
                "date": p[0],
                "open": to_float(p[1]),
                "close": to_float(p[2]),
                "high": to_float(p[3]),
                "low": to_float(p[4]),
                "volume": to_float(p[5]),
                "amount": to_float(p[6]),
                "amplitude": to_float(p[7]),
                "pct": to_float(p[8]),
                "change": to_float(p[9]) if len(p) > 9 else None,
                "turnover": to_float(p[10]) if len(p) > 10 else None,
            }
        )
    if not rows:
        raise RuntimeError("返回空K线")
    return rows, dd.get("name") or ""


def _kline_tx(code: str, days: int) -> tuple[list[dict], str]:
    """腾讯前复权日K，行格式 [date, open, close, high, low, volume(手)]。"""
    sym = sym_prefix(code)
    t = json.loads(
        http_get(
            f"https://web.ifzq.gtimg.cn/appstock/app/fqkline/get?param={sym},day,,,{days},qfq",
            headers={"Referer": "https://gu.qq.com/"},
            timeout=8,
        )
    )
    td = ((t or {}).get("data") or {}).get(sym) or {}
    trows = td.get("qfqday") or td.get("day") or []
    rows = []
    prev = None
    for p in trows:
        if len(p) < 6:
            continue
        o, c, h, l, v = to_float(p[1]), to_float(p[2]), to_float(p[3]), to_float(p[4]), to_float(p[5])
        if c is None:
            continue
        chg = round(c - prev, 4) if prev else None
        pct = round((c / prev - 1) * 100, 2) if prev else None
        rows.append({"date": p[0], "open": o, "close": c, "high": h, "low": l, "volume": v, "amount": None, "amplitude": None, "pct": pct, "change": chg, "turnover": None})
        prev = c
    if not rows:
        raise RuntimeError("返回空K线")
    qt = (td.get("qt") or {}).get(sym) or []
    name = qt[1] if isinstance(qt, list) and len(qt) > 1 else ""
    return rows, name


def _kline_sina(code: str, days: int) -> tuple[list[dict], str]:
    """新浪日K（第三个兜底源），字段 {day, open, high, low, close, volume(股)}。"""
    sym = sym_prefix(code)
    url = (
        "https://money.finance.sina.com.cn/quotes_service/api/json_v2.php/CN_MarketData.getKLineData"
        f"?symbol={sym}&scale=240&ma=no&datalen={days}"
    )
    arr = json.loads(http_get(url, headers={"Referer": "https://finance.sina.com.cn/"}, timeout=8))
    rows = []
    prev = None
    for p in arr or []:
        c = to_float(p.get("close"))
        if c is None:
            continue
        o, h, l = to_float(p.get("open")), to_float(p.get("high")), to_float(p.get("low"))
        v = to_float(p.get("volume"))
        chg = round(c - prev, 4) if prev else None
        pct = round((c / prev - 1) * 100, 2) if prev else None
        rows.append({"date": str(p.get("day"))[:10], "open": o, "close": c, "high": h, "low": l, "volume": v, "amount": None, "amplitude": None, "pct": pct, "change": chg, "turnover": None})
        prev = c
    if not rows:
        raise RuntimeError("返回空K线")
    return rows, ""


def fetch_kline(code: str, days: int = 120, fqt: int = 1) -> dict:
    """场内 ETF/LOF/股票日 K 线（前复权）。带 10 分钟内存缓存。

    数据源按顺序兜底：东财 push2his → 腾讯 fqkline → 新浪日K；每个源最多尝试 2 次（带短退避），
    东财失败后进入 5 分钟冷却期，避免每次请求都白等。字段：date/open/close/high/low/volume/amount/pct。
    返回 dict：{code, name, klines, src}
    """
    code = code.strip()
    if not re.fullmatch(r"\d{6}", code):
        raise ValueError("场内代码必须是 6 位数字")
    days = min(max(int(days), 10), 600)
    ck = (code, days, int(fqt))
    now = time.time()
    with _MEM_LOCK:
        hit = _KLINE_MEM.get(ck)
    if hit and now - hit[0] < KLINE_TTL_S:
        return hit[1]

    errors: list[str] = []
    rows: list[dict] = []
    name = ""
    src = ""
    attempts = 2
    # 1) 东财（冷却期内跳过）
    cool = _cooling("eastmoney_kline")
    if cool <= 0:
        for i in range(attempts):
            try:
                rows, name = _kline_em(code, days, fqt)
                _ok("eastmoney_kline")
                src = "eastmoney"
                break
            except Exception as e:  # noqa: BLE001
                if i == attempts - 1:
                    errors.append(f"东财:{str(e)[:50]}")
                    _fail("eastmoney_kline", e, cooldown=EM_KLINE_COOLDOWN_S)
                else:
                    time.sleep(0.4)
    else:
        errors.append("东财:冷却中")
    # 2) 腾讯前复权
    if not rows:
        for i in range(attempts):
            try:
                rows, name = _kline_tx(code, days)
                _ok("tencent_kline")
                src = "tencent"
                break
            except Exception as e:  # noqa: BLE001
                if i == attempts - 1:
                    errors.append(f"腾讯:{str(e)[:50]}")
                    _fail("tencent_kline", e)
                else:
                    time.sleep(0.4)
    # 3) 新浪
    if not rows:
        for i in range(attempts):
            try:
                rows, name = _kline_sina(code, days)
                _ok("sina_kline")
                src = "sina"
                break
            except Exception as e:  # noqa: BLE001
                if i == attempts - 1:
                    errors.append(f"新浪:{str(e)[:50]}")
                    _fail("sina_kline", e)
                else:
                    time.sleep(0.4)
    if not rows:
        raise RuntimeError("全部数据源失败（" + "；".join(errors) + "）")
    if not name:
        try:
            q = fetch_quotes([sym_prefix(code)]).get(sym_prefix(code)) or {}
            name = q.get("name") or ""
        except Exception:  # noqa: BLE001
            pass
    res = {"code": code, "name": name or "", "klines": rows, "src": src}
    with _MEM_LOCK:
        _KLINE_MEM[ck] = (time.time(), res)
    return res


# --------------------------------------------------------------------------- market breadth (sina)
def _sina_hs_a_page(page: int) -> list[dict]:
    url = (
        "https://vip.stock.finance.sina.com.cn/quotes_service/api/json_v2.php/Market_Center.getHQNodeData"
        f"?page={page}&num=100&sort=symbol&asc=1&node=hs_a&symbol=&_s_r_a=page"
    )
    txt = http_get(url, headers={"Referer": "https://quote.sina.com.cn/"}, timeout=15)
    arr = json.loads(txt or "[]")
    return arr if isinstance(arr, list) else []


def fetch_market_breadth(max_pages: int = 80, workers: int = 8) -> dict:
    """全市场 A 股涨跌家数与成交额汇总（新浪 hs_a 分页，每页 100 只）。"""
    t0 = time.time()
    try:
        first = _sina_hs_a_page(1)
        if not first:
            raise RuntimeError("新浪返回空列表")
        rows: list[dict] = list(first)
        page = 2
        pages_fetched = 1
        # 每页最多 100 条（num 参数会被新浪截断到 100），并发分批翻页直到某页不足 100 条
        while len(first) >= 100 and page <= max_pages:
            batch = list(range(page, min(page + workers, max_pages + 1)))
            with ThreadPoolExecutor(max_workers=workers) as ex:
                results = list(ex.map(_sina_hs_a_page, batch))
            stop = False
            for arr in results:
                if not arr:
                    stop = True
                    break
                rows.extend(arr)
                pages_fetched += 1
                if len(arr) < 100:
                    stop = True
                    break
            if stop:
                break
            page += workers
        if not rows:
            raise RuntimeError("新浪分页返回为空")
        up = down = flat = 0
        amount = 0.0
        for r in rows:
            pct = to_float(r.get("changepercent"), 0.0) or 0.0
            if pct > 0:
                up += 1
            elif pct < 0:
                down += 1
            else:
                flat += 1
            amount += to_float(r.get("amount"), 0.0) or 0.0
        _ok("sina_breadth")
        return {
            "up": up,
            "down": down,
            "flat": flat,
            "total": len(rows),
            "amount_yi": round(amount / 1e8, 1),
            "src": "sina_hs_a",
            "pages": pages_fetched,
            "elapsed_s": round(time.time() - t0, 1),
        }
    except Exception as e:  # noqa: BLE001
        _fail("sina_breadth", e)
        raise