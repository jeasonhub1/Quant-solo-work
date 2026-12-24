"""FundDesk 基金工作台扩展（TSP 后端源码扩展，自动发现加载）。

在 Tick Stock Panel 内新增「基金工作台」页面所需的一组接口：
- 自选基金（场外基金按东财净值估值，场内 ETF/LOF 按腾讯实时价估值）
- A 股 8 大指数实时行情（腾讯）
- 每日市场快照存档（指数收盘 + 基金净值/市值）
- 调仓建议（供 DeepSeek Harness 投研 Agent 读写）
- 给 Agent 的一站式数据包 /api/custom/fund-desk/export/daily

数据全部落在 <DATA_DIR>/fund_desk/ 下的 JSON 文件，不触碰 TSP 自身的行情库。
不依赖第三方包：HTTP 用 urllib，存储用 JSON 文件。
"""
from __future__ import annotations

import json
import os
import re
import threading
import time
import urllib.parse
import urllib.request
from datetime import datetime, timedelta
from pathlib import Path

from fastapi import APIRouter, Query, Request
from fastapi.responses import JSONResponse

from app.extensions import BACKEND_EXTENSION_API_VERSION, BackendExtensionRegistrar, ExtensionContext

EXTENSION_ID = "fund-desk.workbench"
EXTENSION_API_VERSION = BACKEND_EXTENSION_API_VERSION

# 东财基金接口会拒绝过长的伪装浏览器 UA（返回“网络繁忙”），简短 UA 反而稳定
UA = "Mozilla/5.0"
TZ_OFFSET = timedelta(hours=8)
LOCK = threading.RLock()
_DATA_DIR: Path | None = None

INDEXES = [
    ("sh000001", "上证指数"),
    ("sz399001", "深证成指"),
    ("sz399006", "创业板指"),
    ("sh000300", "沪深300"),
    ("sh000905", "中证500"),
    ("sh000016", "上证50"),
    ("sh000688", "科创50"),
    ("bj899050", "北证50"),
]


# --------------------------------------------------------------------------- helpers
def _now() -> datetime:
    return datetime.utcnow() + TZ_OFFSET


def _now_str() -> str:
    return _now().strftime("%Y-%m-%d %H:%M:%S")


def _today() -> str:
    return _now().strftime("%Y-%m-%d")


def _root() -> Path:
    global _DATA_DIR
    if _DATA_DIR is None:
        env = os.environ.get("DATA_DIR")
        base = Path(env).expanduser() if env else Path(__file__).resolve().parents[3] / "data"
        if not base.is_absolute():
            base = (Path(__file__).resolve().parents[3] / base).resolve()
        _DATA_DIR = base
    root = _DATA_DIR / "fund_desk"
    root.mkdir(parents=True, exist_ok=True)
    (root / "nav_history").mkdir(exist_ok=True)
    return root


def _read(name: str, default):
    p = _root() / name
    if not p.exists():
        return default
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return default


def _write(name: str, data) -> None:
    root = _root()
    p = root / name
    tmp = root / f"{name}.tmp"
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(p)


def _to_float(v, default=None):
    try:
        if v in (None, "", "-", "--"):
            return default
        return float(v)
    except (TypeError, ValueError):
        return default


def _http_get(url: str, headers: dict | None = None, timeout: int = 15, encoding: str | None = None) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": UA, **(headers or {})})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read()
    if encoding:
        return raw.decode(encoding, errors="replace")
    return raw.decode("utf-8", errors="replace")


# --------------------------------------------------------------------------- data sources
def fetch_quotes(codes: list[str]) -> dict:
    out = {}
    for i in range(0, len(codes), 50):
        batch = codes[i : i + 50]
        try:
            text = _http_get("https://qt.gtimg.cn/q=" + ",".join(batch), encoding="gbk")
        except Exception:
            continue
        for line in text.split(";"):
            m = re.search(r'v_([A-Za-z0-9]+)="(.*)"', line.strip())
            if not m:
                continue
            code, body = m.group(1), m.group(2)
            f = body.split("~")
            if len(f) < 38:
                continue
            price = _to_float(f[3])
            if price is None:
                continue
            t = f[30] or ""
            out[code] = {
                "code": code,
                "name": f[1],
                "price": price,
                "prev_close": _to_float(f[4]),
                "open": _to_float(f[5]),
                "high": _to_float(f[33]),
                "low": _to_float(f[34]),
                "change": _to_float(f[31]),
                "pct": _to_float(f[32]),
                "amount_wan": _to_float(f[37]),
                "turnover": _to_float(f[38]),
                "time": f"{t[:4]}-{t[4:6]}-{t[6:8]}" if len(t) >= 8 else (t or None),
                "src": "tencent",
            }
    return out


def fetch_fund_navs(codes: list[str]) -> dict:
    out = {}
    codes = [c for c in codes if re.fullmatch(r"\d{6}", c)]
    for i in range(0, len(codes), 40):
        batch = codes[i : i + 40]
        url = (
            "https://fundmobapi.eastmoney.com/FundMNewApi/FundMNFInfo"
            "?pageIndex=1&pageSize=50&plat=Android&appType=ttjj&product=EFund&Version=1"
            "&deviceid=funddesk&Fcodes=" + ",".join(batch)
        )
        try:
            data = json.loads(_http_get(url, headers={"Referer": "https://fund.eastmoney.com/"}))
        except Exception:
            continue
        for d in data.get("Datas") or []:
            code = d.get("FCODE")
            if not code:
                continue
            out[code] = {
                "code": code,
                "name": d.get("SHORTNAME") or "",
                "nav_date": d.get("PDATE"),
                "nav": _to_float(d.get("NAV")),
                "acc_nav": _to_float(d.get("ACCNAV")),
                "nav_pct": _to_float(d.get("NAVCHGRT")),
                "est_nav": _to_float(d.get("GSZ")),
                "est_pct": _to_float(d.get("GSZZL")),
                "est_time": d.get("GZTIME"),
                "src": "eastmoney",
            }
    return out


def fetch_fund_history(code: str, size: int = 120) -> list[dict]:
    # 东财 lsjz 单页最多约 20 条(实测 pageSize 过大时返回空), 因此逐页拉取
    size = max(1, int(size))
    rows: list[dict] = []
    page_size = 20
    page = 1
    while len(rows) < size and page <= 50:
        url = f"https://api.fund.eastmoney.com/f10/lsjz?fundCode={code}&pageIndex={page}&pageSize={page_size}"
        data = json.loads(_http_get(url, headers={"Referer": "https://fund.eastmoney.com/"}))
        batch = ((data.get("Data") or {}).get("LSJZList")) or []
        if not batch:
            break
        rows.extend(batch)
        if len(batch) < page_size:
            break
        page += 1
    rows = rows[:size]
    out = []
    for r in rows:
        out.append(
            {
                "date": r.get("FSRQ"),
                "nav": _to_float(r.get("DWJZ")),
                "acc_nav": _to_float(r.get("LJJZ")),
                "pct": _to_float(r.get("JZZZL")),
            }
        )
    out.reverse()
    return out


def search_funds(keyword: str, limit: int = 15) -> list[dict]:
    kw = urllib.parse.quote(keyword.strip())
    url = f"https://fundsuggest.eastmoney.com/FundSearch/api/FundSearchAPI.ashx?m=1&key={kw}"
    data = json.loads(_http_get(url))
    out = []
    for d in data.get("Datas") or []:
        if d.get("CATEGORYDESC") != "基金":
            continue
        base = d.get("FundBaseInfo") or {}
        out.append(
            {
                "code": d.get("CODE"),
                "name": d.get("NAME"),
                "type": base.get("FTYPE") or base.get("FUNDTYPE") or "",
                "company": base.get("JJGS") or "",
                "manager": base.get("JJJL") or "",
            }
        )
        if len(out) >= limit:
            break
    return out


_EXCHANGE_PREFIX = ("51", "52", "56", "58", "50", "15", "16", "18")


def _is_exchange_traded(code: str) -> bool:
    return bool(re.fullmatch(r"\d{6}", code)) and code.startswith(_EXCHANGE_PREFIX)


def fetch_fund_detail(code: str) -> dict:
    """东财基金详情：基金类型、跟踪指数代码/名称、业绩基准（用于场外→场内 ETF 映射）。"""
    url = (
        "https://fundmobapi.eastmoney.com/FundMNewApi/FundMNDetailInformation"
        f"?FCODE={code}&deviceid=funddesk&plat=Android&product=EFund&version=1"
    )
    data = json.loads(_http_get(url, headers={"Referer": "https://fund.eastmoney.com/"}))
    d = data.get("Datas") or {}
    if isinstance(d, list):
        d = d[0] if d else {}
    return {
        "ftype": d.get("FTYPE") or "",
        "index_code": d.get("INDEXCODE") or "",
        "index_name": d.get("INDEXNAME") or "",
        "bench": d.get("BENCH") or "",
    }


def _sym_prefix(code: str) -> str:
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
    data = json.loads(_http_get(url, headers={"Referer": "https://quote.eastmoney.com/"}, timeout=8))
    dd = (data or {}).get("data") or {}
    rows = []
    for s in dd.get("klines") or []:
        p = s.split(",")
        if len(p) < 9:
            continue
        rows.append(
            {
                "date": p[0],
                "open": _to_float(p[1]),
                "close": _to_float(p[2]),
                "high": _to_float(p[3]),
                "low": _to_float(p[4]),
                "volume": _to_float(p[5]),
                "amount": _to_float(p[6]),
                "amplitude": _to_float(p[7]),
                "pct": _to_float(p[8]),
                "change": _to_float(p[9]) if len(p) > 9 else None,
                "turnover": _to_float(p[10]) if len(p) > 10 else None,
            }
        )
    if not rows:
        raise RuntimeError("返回空K线")
    return rows, dd.get("name") or ""


def _kline_tx(code: str, days: int) -> tuple[list[dict], str]:
    """腾讯前复权日K，行格式 [date, open, close, high, low, volume(手)]。"""
    sym = _sym_prefix(code)
    t = json.loads(
        _http_get(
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
        o, c, h, l, v = _to_float(p[1]), _to_float(p[2]), _to_float(p[3]), _to_float(p[4]), _to_float(p[5])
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
    sym = _sym_prefix(code)
    url = (
        "https://money.finance.sina.com.cn/quotes_service/api/json_v2.php/CN_MarketData.getKLineData"
        f"?symbol={sym}&scale=240&ma=no&datalen={days}"
    )
    arr = json.loads(_http_get(url, headers={"Referer": "https://finance.sina.com.cn/"}, timeout=8))
    rows = []
    prev = None
    for p in arr or []:
        c = _to_float(p.get("close"))
        if c is None:
            continue
        o, h, l = _to_float(p.get("open")), _to_float(p.get("high")), _to_float(p.get("low"))
        v = _to_float(p.get("volume"))
        chg = round(c - prev, 4) if prev else None
        pct = round((c / prev - 1) * 100, 2) if prev else None
        rows.append({"date": str(p.get("day"))[:10], "open": o, "close": c, "high": h, "low": l, "volume": v, "amount": None, "amplitude": None, "pct": pct, "change": chg, "turnover": None})
        prev = c
    if not rows:
        raise RuntimeError("返回空K线")
    return rows, ""


_KLINE_EM_DOWN_UNTIL = 0.0  # 东财连续失败后的冷却截止时间（秒），期间直接走备用源


def fetch_kline(code: str, days: int = 120, fqt: int = 1) -> dict:
    """场内 ETF/LOF/股票日 K 线（前复权）。带 10 分钟内存缓存。

    数据源按顺序兜底：东财 push2his → 腾讯 fqkline → 新浪日K；每个源最多尝试 2 次（带短退避），
    东财失败后进入 5 分钟冷却期，避免每次请求都白等。字段：date/open/close/high/low/volume/amount/pct。
    """
    global _KLINE_EM_DOWN_UNTIL
    code = code.strip()
    if not re.fullmatch(r"\d{6}", code):
        raise ValueError("场内代码必须是 6 位数字")
    days = min(max(int(days), 10), 600)
    ck = (code, days, int(fqt))
    hit = _KLINE_MEM.get(ck)
    if hit and time.time() - hit[0] < 600:
        return hit[1]

    errors: list[str] = []
    rows: list[dict] = []
    name = ""
    src = ""
    attempts = 2
    # 1) 东财（仅前复权/指定 fqt；冷却期内跳过）
    if time.time() >= _KLINE_EM_DOWN_UNTIL:
        for i in range(attempts):
            try:
                rows, name = _kline_em(code, days, fqt)
                src = "eastmoney"
                break
            except Exception as e:  # noqa: BLE001
                if i == attempts - 1:
                    errors.append(f"东财:{str(e)[:50]}")
                    _KLINE_EM_DOWN_UNTIL = time.time() + 300
                else:
                    time.sleep(0.4)
    else:
        errors.append("东财:冷却中")
    # 2) 腾讯前复权
    if not rows:
        for i in range(attempts):
            try:
                rows, name = _kline_tx(code, days)
                src = "tencent"
                break
            except Exception as e:  # noqa: BLE001
                if i == attempts - 1:
                    errors.append(f"腾讯:{str(e)[:50]}")
                else:
                    time.sleep(0.4)
    # 3) 新浪
    if not rows:
        for i in range(attempts):
            try:
                rows, name = _kline_sina(code, days)
                src = "sina"
                break
            except Exception as e:  # noqa: BLE001
                if i == attempts - 1:
                    errors.append(f"新浪:{str(e)[:50]}")
                else:
                    time.sleep(0.4)
    if not rows:
        raise RuntimeError("全部数据源失败（" + "；".join(errors) + "）")
    if not name:
        try:
            q = fetch_quotes([code]).get(code) or {}
            name = q.get("name") or ""
        except Exception:  # noqa: BLE001
            pass
    res = {"code": code, "name": name or "", "klines": rows, "src": src}
    _KLINE_MEM[ck] = (time.time(), res)
    return res


_KLINE_MEM: dict[tuple, tuple[float, dict]] = {}


def _ema(vals: list[float], n: int) -> list[float]:
    k = 2.0 / (n + 1)
    out = [vals[0]]
    for v in vals[1:]:
        out.append(v * k + out[-1] * (1 - k))
    return out


def _rsi(closes: list[float], n: int = 14):
    if len(closes) < n + 1:
        return None
    gains = losses = 0.0
    for i in range(1, n + 1):
        d = closes[i] - closes[i - 1]
        gains += max(d, 0)
        losses += max(-d, 0)
    ag, al = gains / n, losses / n
    for i in range(n + 1, len(closes)):
        d = closes[i] - closes[i - 1]
        ag = (ag * (n - 1) + max(d, 0)) / n
        al = (al * (n - 1) + max(-d, 0)) / n
    if al == 0:
        return 100.0
    rs = ag / al
    return round(100 - 100 / (1 + rs), 1)


def compute_tech(klines: list[dict]) -> dict | None:
    """从日 K 计算常用技术指标（均线/MACD/RSI14/量比/20日区间位置/阶段涨跌），给专家做技术面研判。"""
    bars = [k for k in klines if k.get("close") is not None]
    if len(bars) < 30:
        return None
    closes = [float(k["close"]) for k in bars]
    vols = [float(k.get("volume") or 0) for k in bars]
    last = bars[-1]

    def ma(n):
        return round(sum(closes[-n:]) / n, 4) if len(closes) >= n else None

    ma5, ma10, ma20, ma60 = ma(5), ma(10), ma(20), ma(60)
    if ma5 and ma10 and ma20:
        if ma5 > ma10 > ma20:
            align = "多头排列"
        elif ma5 < ma10 < ma20:
            align = "空头排列"
        else:
            align = "均线纠缠"
    else:
        align = "数据不足"
    ema12, ema26 = _ema(closes, 12), _ema(closes, 26)
    dif_line = [a - b for a, b in zip(ema12, ema26)]
    dea_line = _ema(dif_line, 9)
    dif, dea = dif_line[-1], dea_line[-1]
    hist = (dif - dea) * 2
    prev_hist = (dif_line[-2] - dea_line[-2]) * 2 if len(dif_line) > 1 else None
    vol5 = sum(vols[-6:-1]) / 5 if len(vols) >= 6 and sum(vols[-6:-1]) > 0 else None
    hi20, lo20 = max(closes[-20:]), min(closes[-20:])
    hi60, lo60 = max(closes[-min(60, len(closes)):]), min(closes[-min(60, len(closes)):])
    pos20 = round((closes[-1] - lo20) / (hi20 - lo20) * 100, 1) if hi20 > lo20 else None

    def ret(n):
        return round((closes[-1] / closes[-1 - n] - 1) * 100, 2) if len(closes) > n else None

    return {
        "as_of": last.get("date"),
        "bars": len(bars),
        "last": round(closes[-1], 4),
        "pct": last.get("pct"),
        "ma5": ma5, "ma10": ma10, "ma20": ma20, "ma60": ma60,
        "ma_align": align,
        "vs_ma20_pct": round((closes[-1] / ma20 - 1) * 100, 2) if ma20 else None,
        "vs_ma60_pct": round((closes[-1] / ma60 - 1) * 100, 2) if ma60 else None,
        "rsi14": _rsi(closes, 14),
        "macd": {"dif": round(dif, 4), "dea": round(dea, 4), "hist": round(hist, 4), "hist_prev": round(prev_hist, 4) if prev_hist is not None else None},
        "vol_ratio5": round(vols[-1] / vol5, 2) if vol5 else None,
        "ret5": ret(5), "ret20": ret(20), "ret60": ret(60),
        "high20": round(hi20, 4), "low20": round(lo20, 4), "pos20_pct": pos20,
        "high60": round(hi60, 4), "low60": round(lo60, 4),
        "recent": [{"date": k.get("date"), "close": round(float(k["close"]), 4), "pct": k.get("pct")} for k in bars[-8:]],
    }


def etf_tech_payload() -> list[dict]:
    """每只自选基金：对应场内参考 ETF 的技术指标（无场内映射的标注原因）。"""
    m = {x["fund_code"]: x for x in _etf_map_all()}
    out = []
    for f in _funds():
        code = f["code"]
        mp = m.get(code) or {}
        etf = mp.get("etf_code") or ""
        rec = {
            "fund_code": code,
            "fund_name": f.get("name") or code,
            "basket": f.get("basket"),
            "watch": bool(f.get("watch")),
            "etf_code": etf or None,
            "etf_name": mp.get("etf_name") or None,
            "map_source": mp.get("source") or "none",
            "tracked_index": mp.get("tracked_index") or None,
        }
        if not etf:
            rec["note"] = "无对应场内 ETF（债券/主动等），不做场内技术分析"
            out.append(rec)
            continue
        try:
            data = fetch_kline(etf, 120, 1)
            tech = compute_tech(data["klines"])
            if tech:
                rec.update(tech)
                rec["etf_name"] = data.get("name") or rec["etf_name"]
            else:
                rec["note"] = "K 线不足 30 根，无法计算技术指标"
        except Exception as e:  # noqa: BLE001
            rec["note"] = f"K 线获取失败: {str(e)[:80]}"
        out.append(rec)
    return out


def _exchange_symbol(code: str) -> str | None:
    if not re.fullmatch(r"\d{6}", code):
        return None
    if code[0] in ("5", "6"):
        return "sh" + code
    if code[0] in ("1", "0", "3"):
        return "sz" + code
    return None


def _guess_category(code: str) -> str:
    if re.fullmatch(r"\d{6}", code) and code.startswith(("51", "52", "56", "58", "15", "16", "18", "50")):
        return "etf"
    return "otc"


# --------------------------------------------------------------------------- business
def _funds() -> list[dict]:
    return _read("funds.json", [])


def _profile() -> dict:
    p = _read("profile.json", {})
    return p if isinstance(p, dict) else {}


def _basket_allocation(funds_out: list[dict], total_mv: float) -> tuple[list[dict], dict]:
    """篮子配置 vs 目标方案（market-app 账本的现金 + 目标配比 N1），口径为含现金总资产。"""
    prof = _profile()
    cash = _to_float(prof.get("cash_amount"), 0.0) or 0.0
    total_assets = total_mv + cash
    plan = prof.get("plan") or {}
    targets = plan.get("targets") or {}
    group_map = prof.get("basket_group") or {}
    alloc: dict[str, float] = {}
    for f in funds_out:
        mv = f.get("market_value") or 0.0
        if f.get("watch"):
            # 观察仓单列，不参与六篮子目标偏离
            alloc["观察仓"] = alloc.get("观察仓", 0.0) + mv
            continue
        g = group_map.get(f.get("basket") or "", f.get("basket") or "未分篮子")
        alloc[g] = alloc.get(g, 0.0) + mv
    rows = []
    groups = list(targets.keys()) + [k for k in alloc if k not in targets]
    if "观察仓" in alloc and "观察仓" not in groups:
        groups.append("观察仓")
    for g in groups:
        amt = round(alloc.get(g, 0.0), 2)
        actual_pct = round(amt / total_assets * 100, 2) if total_assets else None
        tgt = _to_float(targets.get(g))
        rows.append(
            {
                "group": g,
                "amount": amt,
                "actual_pct": actual_pct,
                "target_pct": tgt,
                "diff_pt": round(actual_pct - tgt, 2) if (actual_pct is not None and tgt is not None) else None,
                "is_watch": g == "观察仓",
            }
        )
    watch_funds = [f for f in funds_out if f.get("watch")]
    watch_mv = round(sum((f.get("market_value") or 0.0) for f in watch_funds), 2)
    ep = dict(prof.get("exit_policy") or {})
    if ep.get("deadline") and str(ep["deadline"]) < _today():
        ep["expired"] = True
        ep["expired_note"] = "账本 exit_policy 截止日已过，仅作历史记录，不再作为当日交易纪律"
    info = {
        "source": prof.get("source"),
        "as_of": prof.get("as_of"),
        "cash_amount": round(cash, 2),
        "cash_pct": round(cash / total_assets * 100, 2) if total_assets else None,
        "invested_pct": round(total_mv / total_assets * 100, 2) if total_assets else None,
        "total_assets": round(total_assets, 2),
        "plan": plan,
        "rules": prof.get("rules") or {},
        "exit_policy": ep,
        "watch_count": len(watch_funds),
        "watch_market_value": watch_mv,
    }
    return rows, info


def _save_nav_history(code: str, rows: list[dict]) -> None:
    root = _root() / "nav_history"
    p = root / f"{code}.json"
    existing = {}
    if p.exists():
        try:
            for r in json.loads(p.read_text(encoding="utf-8")):
                existing[r["date"]] = r
        except Exception:
            pass
    for r in rows:
        if r.get("date") and r.get("nav") is not None:
            existing[r["date"]] = r
    merged = [existing[k] for k in sorted(existing)]
    p.write_text(json.dumps(merged, ensure_ascii=False), encoding="utf-8")


def _nav_history(code: str) -> list[dict]:
    p = _root() / "nav_history" / f"{code}.json"
    if not p.exists():
        return []
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return []


def _quote_etf(code: str) -> dict | None:
    """校验场内代码是否可交易并取名称：返回 {code, name, price, pct} 或 None。"""
    if not _is_exchange_traded(code):
        return None
    sym = _exchange_symbol(code)
    if not sym:
        return None
    q = fetch_quotes([sym]).get(sym)
    if not q or not q.get("name"):
        return None
    return {"code": code, "name": q["name"], "price": q.get("price"), "pct": q.get("pct")}


def _etf_universe(force: bool = False) -> list[dict]:
    """全部场内 ETF/LOF 名录（东财行情列表，每周缓存一次），用于按名称+跟踪指数找对应场内基金。"""
    cache = _read("etf_universe.json", {})
    today = _now().strftime("%Y-%m-%d")
    items = cache.get("items") or []
    if not force and items and cache.get("date"):
        try:
            if (_now() - datetime.strptime(cache["date"], "%Y-%m-%d")).days < 7:
                return items
        except Exception:
            pass
    rows = []
    for attempt in range(3):
        try:
            txt = _http_get("https://fund.eastmoney.com/js/fundcode_search.js", headers={"Referer": "https://fund.eastmoney.com/"})
            m = re.search(r"\[.*\]", txt, re.S)
            arr = json.loads(m.group(0))
            rows = [
                {"code": x[0], "name": x[2]}
                for x in arr
                if len(x) >= 3 and re.fullmatch(r"\d{6}", x[0]) and "ETF" in (x[2] or "") and "联接" not in x[2] and x[0].startswith(_EXCHANGE_PREFIX)
            ]
            break
        except Exception:
            time.sleep(0.8 + attempt)
    if rows:
        _write("etf_universe.json", {"date": today, "items": rows})
    return rows or items


def _lcs_len(a: str, b: str) -> int:
    """最长公共子串长度（用于「指数名 ↔ ETF 名」相似度）。"""
    best = 0
    prev = [0] * (len(b) + 1)
    for ca in a:
        cur = [0] * (len(b) + 1)
        for j, cb in enumerate(b, 1):
            if ca == cb:
                cur[j] = prev[j - 1] + 1
                best = max(best, cur[j])
        prev = cur
    return best


def _auto_etf_for(fund: dict) -> dict | None:
    """场外基金 → 对应场内 ETF 的自动匹配。

    1) 东财基金详情拿跟踪指数 INDEXCODE/INDEXNAME；
    2) 在全部场内 ETF 名录里按「指数名 ↔ ETF名」相似度 + 同公司优先排序；
    3) 逐个核对候选 ETF 的 INDEXCODE 与场外基金一致才采用；
    债券/偏债/主动 QDII 等无跟踪指数或没有同指数 ETF 的返回 None（可在页面上手动指定）。
    """
    code = fund["code"]
    if _is_exchange_traded(code):
        return {"etf_code": code, "etf_name": fund.get("name") or code}
    name = fund.get("name") or ""
    try:
        detail = fetch_fund_detail(code)
    except Exception:
        detail = {}
    idx_code = (detail.get("index_code") or "").strip()
    idx_name = (detail.get("index_name") or "").strip()
    if not idx_code or idx_code == "--" or not idx_name or idx_name == "--":
        return None
    base = re.sub(r"(指数|全收益|净价|总值|收益率|人民币|美元)+$", "", idx_name)
    base = re.sub(r"^(中证|国证|上证|深证|创业板|科创板)", "", base)
    variants = {base}
    for w in ("主题", "材料", "市值加权", "加权", "精选", "优选"):
        variants.add(base.replace(w, ""))
    variants = {v for v in variants if len(v) >= 2}
    try:
        universe = _etf_universe()
    except Exception:
        universe = []
    scored = []
    for etf in universe:
        en = etf["name"]
        if _lcs_len(idx_name, en) < 2 and not any(v in en for v in variants):
            continue
        sim = max([_lcs_len(v, en) for v in variants] or [0])
        if sim < 2:
            continue
        same_co = any(tok and tok in en for tok in (name[:2], name[:3], name[:4]))
        scored.append((sim * 10 + (6 if same_co else 0), same_co, etf))
    scored.sort(key=lambda x: (-x[0], 0 if x[1] else 1, x[2]["code"]))
    for _, same_co, etf in scored[:10]:
        try:
            d2 = fetch_fund_detail(etf["code"])
        except Exception:
            continue
        if (d2.get("index_code") or "").strip() != idx_code:
            continue
        return {
            "etf_code": etf["code"],
            "etf_name": etf["name"],
            "tracked_index": idx_name,
            "tracked_index_code": idx_code,
            "note": "" if same_co else "同指数的其它公司 ETF（场内参考）",
        }
    return None


def _etf_map_all(refresh: bool = False) -> list[dict]:
    """每只自选基金对应的场内参考 ETF（手动 > 自动缓存 > 现算）。"""
    with LOCK:
        cache: dict = _read("etf_map.json", {})
    changed = False
    out = []
    for f in _funds():
        code = f["code"]
        cur = cache.get(code)
        if refresh and cur and cur.get("source") != "manual":
            cur = None
        if cur is None:
            auto = None
            try:
                auto = _auto_etf_for(f)
            except Exception:
                auto = None
            cur = {
                "etf_code": (auto or {}).get("etf_code") or "",
                "etf_name": (auto or {}).get("etf_name") or "",
                "tracked_index": (auto or {}).get("tracked_index") or "",
                "source": "auto" if auto else "none",
                "note": (auto or {}).get("note") or "",
                "updated_at": _now_str(),
            }
            cache[code] = cur
            changed = True
        out.append({"fund_code": code, "fund_name": f.get("name") or code, **cur})
    if changed:
        with LOCK:
            _write("etf_map.json", cache)
    return out


def _set_etf_map(fund_code: str, etf_code: str, note: str = "") -> dict:
    funds = {f["code"]: f for f in _funds()}
    if fund_code not in funds:
        raise ValueError("该基金不在自选中")
    etf_code = (etf_code or "").strip()
    if not etf_code:
        with LOCK:
            cache: dict = _read("etf_map.json", {})
            cache.pop(fund_code, None)
            _write("etf_map.json", cache)
        return {"fund_code": fund_code, "etf_code": "", "source": "auto", "note": ""}
    q = _quote_etf(etf_code)
    if not q:
        raise ValueError("场内代码无效或取不到行情（需为 6 位 ETF/LOF 代码，如 515180）")
    rec = {"fund_code": fund_code, "etf_code": etf_code, "etf_name": q["name"], "source": "manual", "note": note.strip(), "updated_at": _now_str()}
    with LOCK:
        cache = _read("etf_map.json", {})
        cache[fund_code] = {"etf_code": etf_code, "etf_name": q["name"], "tracked_index": "", "source": "manual", "note": note.strip(), "updated_at": rec["updated_at"]}
        _write("etf_map.json", cache)
    return rec


def _default_strategy() -> str:
    prof = _profile()
    plan = prof.get("plan") or {}
    targets = plan.get("targets") or {}
    rules = prof.get("rules") or {}
    tgt_lines = "\n".join(f"- {k} {v}%" for k, v in targets.items()) or "- （账本未提供目标配比）"
    annual = rules.get("annual_target_pct")
    budget = rules.get("daily_budget")
    redline = rules.get("redline_drawdown")
    return (
        "# 我的基金投资策略（FundDesk）\n\n"
        "> 依据账本 profile 生成的初稿，可直接编辑后保存；dsh 内核与四位专家每次研判都会带上本文，冲突时以本文为准。\n\n"
        "## 一、目标与总原则\n"
        "- 账户定位：长期定投 + 多篮子配置，追求稳健增值，不追涨杀跌，不做短线博弈。\n"
        f"- 年度参考目标：{annual}%（不是收益承诺，只用来衡量节奏）。\n"
        f"- 单日买入总预算：不超过 ¥{budget}（场外基金 15:00 前提交算当日净值，之后顺延到下一交易日）。\n"
        "- 每次决策只依据事实包里的数据；数据缺失就写「数据缺失」，不凭感觉补数字。\n\n"
        f"## 二、篮子目标配比（方案 {plan.get('name') or 'N1'}，含现金总资产口径）\n"
        f"{tgt_lines}\n\n"
        "## 三、偏离怎么处理\n"
        "- 相对目标在 ±10 个百分点以内：默认不动；|偏离| ≤ 3pt 视为均衡。\n"
        "- 超过 ±10pt 时先问三件事：现金够不够、有没有持有期/赎回费约束、数据是否齐全；不为了对齐数字而硬凑交易。\n"
        "- 低配优先用现金分批补；不卖高配去追低配，除非高配明显过热或触发风控红线。\n"
        "- 结论允许「持有观望（不调仓）」；不需要每天都有动作。\n\n"
        "## 四、观察仓\n"
        "- 标为「观察仓」的基金是小仓位试水或只跟踪用，不参与六篮子目标偏离的计算与再平衡。\n"
        "- 先观察、逻辑验证后再转入正式篮子；观察仓单只不超过总资产的 2%。\n\n"
        "## 五、风控红线\n"
        "- 单只基金占比超过 40%：必须提示减仓或说明为什么保留。\n"
        f"- 账户从高点回撤达到 {redline}%：停止加仓，全面复核。\n"
        "- 不推荐自选（含观察仓）之外的新基金；想买新东西先放观察仓观察。\n\n"
        "## 六、执行纪律\n"
        "- 调仓动作写清：代码、名称、方向、幅度区间、依据、执行时点。\n"
        "- 每次回答结尾注明：以上仅供参考，不构成投资建议。\n"
    )


def get_strategy() -> dict:
    p = _root() / "strategy.md"
    if p.exists():
        try:
            txt = p.read_text(encoding="utf-8")
            ts = datetime.fromtimestamp(p.stat().st_mtime).strftime("%Y-%m-%d %H:%M:%S")
            return {"content": txt, "updated_at": ts, "is_default": False}
        except Exception:
            pass
    return {"content": _default_strategy(), "updated_at": None, "is_default": True}


def save_strategy(content: str) -> dict:
    content = (content or "").strip()
    if not content:
        raise ValueError("策略内容不能为空")
    p = _root() / "strategy.md"
    p.write_text(content + "\n", encoding="utf-8")
    return get_strategy()


def enrich_funds() -> dict:
    funds = _funds()
    codes = [f["code"] for f in funds]
    navs, quotes, errors = {}, {}, []
    if codes:
        try:
            navs = fetch_fund_navs(codes)
        except Exception as e:
            errors.append(f"净值接口失败: {e}")
        syms = {s: f["code"] for f in funds if (s := _exchange_symbol(f["code"]))}
        if syms:
            try:
                q = fetch_quotes(list(syms.keys()))
                for s, c in syms.items():
                    if s in q:
                        quotes[c] = q[s]
            except Exception as e:
                errors.append(f"行情接口失败: {e}")
    out = []
    for f in funds:
        code = f["code"]
        n = navs.get(code) or {}
        q = quotes.get(code)
        hist = _nav_history(code)
        ln = hist[-1] if hist else {}
        nav = n.get("nav")
        nav_date = n.get("nav_date")
        nav_pct = n.get("nav_pct")
        if nav is None and ln:
            nav, nav_date, nav_pct = ln.get("nav"), ln.get("date"), ln.get("pct")
        name = f.get("name") or n.get("name") or (q["name"] if q else "") or code
        shares, cost = f.get("shares") or 0, f.get("cost") or 0
        if f.get("category") == "etf" and q:
            price, price_date, price_pct, price_src = q["price"], q["time"], q["pct"], "场内现价"
        else:
            price = nav
            price_date = nav_date
            price_pct = n.get("est_pct") if n.get("est_pct") is not None else nav_pct
            price_src = "单位净值"
        mv = shares * price if (price is not None and shares) else None
        pnl = (price - cost) * shares if (price is not None and shares and cost) else None
        pnl_pct = ((price / cost - 1) * 100) if (price is not None and cost) else None
        out.append(
            {
                **f,
                "watch": bool(f.get("watch")),
                "name": name,
                "nav": nav,
                "nav_date": nav_date,
                "nav_pct": nav_pct,
                "est_nav": n.get("est_nav"),
                "est_pct": n.get("est_pct"),
                "price": price,
                "price_date": price_date,
                "price_pct": price_pct,
                "price_src": price_src,
                "market_value": round(mv, 2) if mv is not None else None,
                "pnl": round(pnl, 2) if pnl is not None else None,
                "pnl_pct": round(pnl_pct, 2) if pnl_pct is not None else None,
            }
        )
    total_mv = round(sum(x["market_value"] for x in out if x["market_value"] is not None), 2)
    total_cost = round(sum((x["shares"] or 0) * (x["cost"] or 0) for x in out), 2)
    for x in out:
        x["weight"] = round(x["market_value"] / total_mv * 100, 2) if (x["market_value"] is not None and total_mv) else None
    total_pnl = round(sum(x["pnl"] for x in out if x["pnl"] is not None), 2) if out else 0.0
    baskets, profile = _basket_allocation(out, total_mv)
    return {
        "funds": out,
        "baskets": baskets,
        "profile": profile,
        "summary": {
            "count": len(out),
            "watch_count": profile.get("watch_count", 0),
            "total_market_value": total_mv,
            "total_cost": total_cost,
            "total_pnl": total_pnl,
            "total_pnl_pct": round(total_pnl / total_cost * 100, 2) if total_cost else None,
            "cash_amount": profile["cash_amount"],
            "cash_pct": profile["cash_pct"],
            "total_assets": profile["total_assets"],
            "invested_pct": profile["invested_pct"],
            "missing_price": [x["code"] for x in out if x["price"] is None],
        },
        "errors": errors,
        "fetched_at": _now_str(),
    }


def indices_payload() -> dict:
    quotes = fetch_quotes([c for c, _ in INDEXES])
    data = [{**quotes[c], "name": n} for c, n in INDEXES if c in quotes]
    snaps = _read("snapshots.json", {})
    recent: dict[str, list] = {}
    for day in sorted(snaps.keys())[-12:]:
        for idx in snaps[day].get("indices") or []:
            recent.setdefault(idx["code"], []).append({"date": day, "close": idx["close"]})
    return {"indices": data, "recent_closes": recent, "fetched_at": _now_str()}


def build_snapshot() -> dict:
    today = _today()
    iq = indices_payload()["indices"]
    enriched = enrich_funds()
    payload = {
        "date": today,
        "created_at": _now_str(),
        "indices": [
            {k: i.get(k) for k in ("code", "name", "close", "pct", "change", "open", "high", "low", "amount_wan")}
            for i in [{"code": x["code"], "name": x["name"], "close": x["price"], "pct": x["pct"], "change": x["change"], "open": x["open"], "high": x["high"], "low": x["low"], "amount_wan": x["amount_wan"]} for x in iq]
        ],
        "funds": [
            {k: x.get(k) for k in ("code", "name", "category", "basket", "watch", "shares", "cost", "nav", "nav_date", "nav_pct", "est_pct", "price", "price_date", "price_pct", "price_src", "market_value", "pnl", "pnl_pct", "weight")}
            for x in enriched["funds"]
        ],
        "summary": enriched["summary"],
        "errors": enriched["errors"],
    }
    with LOCK:
        snaps = _read("snapshots.json", {})
        snaps[today] = payload
        _write("snapshots.json", snaps)
        for x in enriched["funds"]:
            if x.get("nav") and x.get("nav_date"):
                _save_nav_history(x["code"], [{"date": x["nav_date"], "nav": x["nav"], "acc_nav": x.get("est_nav"), "pct": x.get("nav_pct")}])
    return payload


def export_daily() -> dict:
    enriched = enrich_funds()
    idx = indices_payload()
    snaps = _read("snapshots.json", {})
    days = sorted(snaps.keys())
    recent_idx: dict[str, list] = {}
    for d in days[-5:]:
        for i in snaps[d].get("indices") or []:
            recent_idx.setdefault(i["code"], []).append({"date": d, "close": i["close"], "pct": i.get("pct")})
    advices = _read("advices.json", [])
    return {
        "date": _today(),
        "generated_at": _now_str(),
        "indices": idx["indices"],
        "recent_index_closes": recent_idx,
        "holdings": enriched["funds"],
        "summary": enriched["summary"],
        "profile": {**enriched["profile"], "readonly_hint": "现金、目标配比 N1、规则来自 market-app 账本，只读；调仓建议按此口径给出"},
        "baskets": enriched["baskets"],
        "etf_tech": etf_tech_payload(),
        "strategy": get_strategy()["content"],
        "strategy_updated_at": get_strategy()["updated_at"],
        "data_errors": enriched["errors"],
        "snapshots": [{"date": d, "created_at": snaps[d].get("created_at"), "summary": snaps[d].get("summary")} for d in days[-5:]],
        "recent_advices": [{k: a.get(k) for k in ("id", "date", "agent", "role", "title", "created_at")} for a in sorted(advices, key=lambda x: -x["id"])[:12]],
        "instructions": {
            "role": "你是个人基金投研助理。只基于本数据包与每日快照做分析，缺失数据必须注明'数据缺失'，不得编造。holdings 带 basket 篮子字段；profile 为账本口径的现金、目标方案与规则；baskets 为各篮子当前占比 vs 目标占比（含现金总资产口径）。",
            "write_back": "POST http://127.0.0.1:3018/api/custom/fund-desk/advices，JSON 字段: agent, role(市场研判/基金诊断/调仓策略/风控复核), title, content(Markdown), date(YYYY-MM-DD)。若接口要求登录，先看 docs/ai-integration.md 用 Open API Token 或本机会话。",
            "disclaimer": "所有内容仅供参考，不构成投资建议。",
        },
    }


# --------------------------------------------------------------------------- extension
def setup(registrar: BackendExtensionRegistrar) -> None:
    router = APIRouter(prefix="/api/custom/fund-desk", tags=["custom-fund-desk"])

    @router.get("/health")
    def health() -> dict:
        return {"ok": True, "time": _now_str(), "data_root": str(_root())}

    @router.get("/indices")
    def indices() -> dict:
        return {"ok": True, **indices_payload()}

    @router.get("/funds")
    def funds() -> dict:
        return {"ok": True, **enrich_funds()}

    @router.get("/search")
    def search(q: str = Query("")) -> dict:
        if not q.strip():
            return {"ok": True, "items": []}
        try:
            return {"ok": True, "items": search_funds(q)}
        except Exception as e:
            return {"ok": False, "error": f"搜索失败: {e}", "items": []}

    @router.post("/funds")
    async def save_fund(request: Request) -> JSONResponse:
        body = await request.json()
        code = str(body.get("code") or "").strip()
        if not re.fullmatch(r"\d{6}", code):
            return JSONResponse({"ok": False, "error": "基金代码必须是 6 位数字"}, status_code=400)
        shares = _to_float(body.get("shares"), 0.0) or 0.0
        cost = _to_float(body.get("cost"), 0.0) or 0.0
        if shares < 0 or cost < 0:
            return JSONResponse({"ok": False, "error": "份额和成本不能为负数"}, status_code=400)
        category = body.get("category") or "auto"
        if category == "auto":
            category = _guess_category(code)
        name = (body.get("name") or "").strip()
        if not name:
            try:
                found = search_funds(code, 5)
                hit = next((x for x in found if x["code"] == code), None)
                name = hit["name"] if hit else ((fetch_fund_navs([code]).get(code) or {}).get("name") or "")
            except Exception:
                name = ""
        note = (body.get("note") or "").strip()
        watch = bool(body.get("watch"))
        basket = (body.get("basket") or "").strip()
        ts = _now_str()
        with LOCK:
            items = _funds()
            cur = next((f for f in items if f["code"] == code), None)
            if cur:
                cur.update({"name": name or cur.get("name", ""), "category": category, "shares": shares, "cost": cost, "watch": watch, "note": note, "updated_at": ts})
                if basket:
                    cur["basket"] = basket
                action = "updated"
            else:
                items.append({"code": code, "name": name or code, "category": category, "shares": shares, "cost": cost, "watch": watch, "note": note, "created_at": ts, "updated_at": ts})
                action = "created"
            _write("funds.json", items)
        return JSONResponse({"ok": True, "action": action, "code": code, "name": name})

    @router.post("/funds/delete")
    async def delete_fund(request: Request) -> dict:
        body = await request.json()
        code = str(body.get("code") or "").strip()
        with LOCK:
            _write("funds.json", [f for f in _funds() if f["code"] != code])
        return {"ok": True}

    @router.get("/history")
    def history(code: str = Query(""), size: int = Query(120)) -> dict:
        if not re.fullmatch(r"\d{6}", code):
            return {"ok": False, "error": "基金代码必须是 6 位数字"}
        try:
            rows = fetch_fund_history(code, min(max(size, 10), 1000))
            _save_nav_history(code, rows)
            return {"ok": True, "code": code, "history": rows, "src": "eastmoney"}
        except Exception as e:
            return {"ok": True, "code": code, "history": _nav_history(code), "src": "local", "warning": f"东财历史净值接口失败，已用本地记录: {e}"}

    @router.post("/snapshot")
    def snapshot() -> dict:
        return {"ok": True, **build_snapshot()}

    @router.get("/snapshots")
    def snapshots(limit: int = Query(60)) -> dict:
        snaps = _read("snapshots.json", {})
        items = []
        for d in sorted(snaps.keys(), reverse=True)[: max(1, limit)]:
            s = snaps[d]
            items.append({"date": d, "created_at": s.get("created_at"), "summary": s.get("summary"), "index_count": len(s.get("indices") or [])})
        return {"ok": True, "items": items}

    @router.get("/snapshots/{day}")
    def snapshot_detail(day: str) -> JSONResponse:
        s = _read("snapshots.json", {}).get(day)
        if not s:
            return JSONResponse({"ok": False, "error": "该日期没有快照"}, status_code=404)
        return JSONResponse({"ok": True, **s})

    @router.get("/advices")
    def advices(date: str = Query(""), limit: int = Query(50)) -> dict:
        items = _read("advices.json", [])
        if date:
            items = [a for a in items if a.get("date") == date]
        items = sorted(items, key=lambda x: -x["id"])[: max(1, limit)]
        return {"ok": True, "items": items}

    @router.post("/advices")
    async def add_advice(request: Request) -> JSONResponse:
        body = await request.json()
        content = (body.get("content") or "").strip()
        if not content:
            return JSONResponse({"ok": False, "error": "建议内容不能为空"}, status_code=400)
        with LOCK:
            items = _read("advices.json", [])
            new_id = max([a["id"] for a in items], default=0) + 1
            items.append(
                {
                    "id": new_id,
                    "date": (body.get("date") or _today()).strip(),
                    "agent": (body.get("agent") or "").strip(),
                    "role": (body.get("role") or "").strip(),
                    "title": (body.get("title") or "").strip(),
                    "content": content,
                    "created_at": _now_str(),
                }
            )
            _write("advices.json", items)
        return JSONResponse({"ok": True, "id": new_id})

    @router.post("/advices/delete")
    async def delete_advice(request: Request) -> dict:
        body = await request.json()
        aid = body.get("id")
        with LOCK:
            _write("advices.json", [a for a in _read("advices.json", []) if str(a["id"]) != str(aid)])
        return {"ok": True}

    @router.get("/export/daily")
    def export_daily_api() -> dict:
        return {"ok": True, **export_daily()}

    # ---------- 我的策略（用户可编辑，注入 dsh 事实包）
    @router.get("/strategy")
    def strategy_get() -> dict:
        return {"ok": True, **get_strategy()}

    @router.post("/strategy")
    async def strategy_save(request: Request) -> JSONResponse:
        body = await request.json()
        try:
            return JSONResponse({"ok": True, **save_strategy(body.get("content") or "")})
        except ValueError as e:
            return JSONResponse({"ok": False, "error": str(e)}, status_code=400)

    # ---------- 场外基金 → 场内参考 ETF 映射与 K 线
    @router.get("/etf-map")
    def etf_map(refresh: int = Query(0)) -> dict:
        return {"ok": True, "items": _etf_map_all(bool(refresh))}

    @router.post("/etf-map")
    async def etf_map_save(request: Request) -> JSONResponse:
        body = await request.json()
        try:
            rec = _set_etf_map(str(body.get("fund_code") or "").strip(), str(body.get("etf_code") or ""), str(body.get("note") or ""))
            return JSONResponse({"ok": True, **rec})
        except ValueError as e:
            return JSONResponse({"ok": False, "error": str(e)}, status_code=400)

    @router.get("/etf-tech")
    def etf_tech() -> dict:
        return {"ok": True, "items": etf_tech_payload(), "fetched_at": _now_str()}

    @router.get("/kline")
    def kline(code: str = Query(""), days: int = Query(120), fqt: int = Query(1)) -> JSONResponse:
        try:
            data = fetch_kline(code, days, fqt)
        except Exception as e:
            return JSONResponse({"ok": False, "error": f"K线获取失败: {e}"}, status_code=502)
        if not data["klines"]:
            return JSONResponse({"ok": False, "error": "没有取到K线（代码可能不是场内 ETF/LOF）"}, status_code=404)
        return JSONResponse({"ok": True, **data})

    registrar.include_router(router)


def startup(context: ExtensionContext) -> None:
    global _DATA_DIR
    try:
        _DATA_DIR = Path(context.data_dir)
        _root()
    except Exception:
        _DATA_DIR = None