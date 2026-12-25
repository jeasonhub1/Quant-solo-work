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
import uuid
import time
import urllib.parse
import urllib.request
from datetime import datetime, timedelta
from pathlib import Path

from fastapi import APIRouter, Query, Request
from fastapi.responses import JSONResponse

from app.custom import market_data as MD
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


_to_float = MD.to_float
_http_get = MD.http_get


# --------------------------------------------------------------------------- data sources
fetch_quotes = MD.fetch_quotes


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
            MD._ok("eastmoney_fund")
        except Exception as e:  # noqa: BLE001
            MD._fail("eastmoney_fund", e)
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


_sym_prefix = MD.sym_prefix
fetch_kline = MD.fetch_kline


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
    if code[0] in ("4", "8", "9"):
        return "bj" + code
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


def _basket_allocation(funds_out: list[dict], total_mv: float, cash_override: float | None = None) -> tuple[list[dict], dict]:
    """篮子配置 vs 目标方案（market-app 账本的现金 + 目标配比 N1），口径为含现金总资产。"""
    prof = _profile()
    cash = _to_float(prof.get("cash_amount"), 0.0) or 0.0
    if cash_override is not None:
        cash = cash_override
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
    today = _today()
    try:
        etf_maps = {m["fund_code"]: m for m in _etf_map_all()}
    except Exception:  # noqa: BLE001
        etf_maps = {}
    if codes:
        try:
            navs = fetch_fund_navs(codes)
        except Exception as e:
            errors.append(f"净值接口失败: {e}")
        syms = {s: f["code"] for f in funds if (s := _exchange_symbol(f["code"]))}
        # 场外基金映射的场内 ETF 也一并取行情，用于盘中/收盘后的当日涨跌估算
        for f in funds:
            mp = etf_maps.get(f["code"]) or {}
            ec = mp.get("etf_code") or ""
            sym = _exchange_symbol(ec) if ec else None
            if sym and sym not in syms:
                syms[sym] = ec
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
        # ---- 当日盈亏（按“今天”的口径，优先级：场内现价 > 今日已公布净值 > 盘中估值 > 映射ETF涨跌估算）
        day_pnl = day_pct = day_date = day_src = None
        day_est = False
        if shares:
            if f.get("category") == "etf" and q and q.get("prev_close"):
                day_pnl = shares * (q["price"] - q["prev_close"])
                day_pct = q.get("pct")
                day_date = (q.get("time") or "")[:10] or today
                day_src = "场内现价"
            elif nav is not None and nav_date == today and nav_pct is not None:
                day_pct = nav_pct
                day_pnl = shares * nav * nav_pct / 100.0
                day_date = nav_date
                day_src = "今日净值"
            elif nav is not None and n.get("est_pct") is not None and (n.get("est_time") or today)[:10] == today:
                day_pct = n.get("est_pct")
                if n.get("est_nav") is not None:
                    day_pnl = shares * (n["est_nav"] - nav)
                else:
                    day_pnl = shares * nav * day_pct / 100.0
                day_date = today
                day_src = "盘中估值"
                day_est = True
            else:
                mp = etf_maps.get(code) or {}
                ec = mp.get("etf_code") or ""
                qe = quotes.get(ec) if ec else None
                if qe and nav is not None and qe.get("pct") is not None and (qe.get("time") or "")[:10] == today:
                    day_pct = qe.get("pct")
                    day_pnl = shares * nav * day_pct / 100.0
                    day_date = today
                    day_src = f"估算·{qe.get('name') or ec}({ec})"
                    day_est = True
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
                "day_pnl": round(day_pnl, 2) if day_pnl is not None else None,
                "day_pnl_pct": round(day_pct, 2) if day_pct is not None else None,
                "day_pnl_date": day_date,
                "day_pnl_src": day_src,
                "day_pnl_estimated": bool(day_est),
            }
        )
    total_mv = round(sum(x["market_value"] for x in out if x["market_value"] is not None), 2)
    total_cost = round(sum((x["shares"] or 0) * (x["cost"] or 0) for x in out), 2)
    for x in out:
        x["weight"] = round(x["market_value"] / total_mv * 100, 2) if (x["market_value"] is not None and total_mv) else None
    total_pnl = round(sum(x["pnl"] for x in out if x["pnl"] is not None), 2) if out else 0.0
    day_cov = [x for x in out if x.get("day_pnl") is not None]
    total_day_pnl = round(sum(x["day_pnl"] for x in day_cov), 2) if day_cov else 0.0
    cov_mv = sum(x["market_value"] for x in day_cov if x.get("market_value") is not None)
    cov_prev_mv = cov_mv - total_day_pnl
    total_day_pnl_pct = round(total_day_pnl / cov_prev_mv * 100, 2) if (day_cov and cov_prev_mv > 0) else None
    st = _settlement_stats()
    cash_avail = round(_to_float(_profile().get("cash_amount"), 0.0) or 0.0, 2)
    pending_cash = st["pending_cash"]
    # 含现金总资产口径：现金 = 可用现金 + 在途赎回款（在途资金仍属于现金类，只是暂不可用）
    baskets, profile = _basket_allocation(out, total_mv, cash_override=round(cash_avail + pending_cash, 2))
    profile["cash_available"] = cash_avail
    profile["pending_cash"] = pending_cash
    profile["pending_count"] = st["pending_count"]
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
            "total_day_pnl": total_day_pnl,
            "total_day_pnl_pct": total_day_pnl_pct,
            "day_pnl_date": today,
            "day_pnl_covered": len(day_cov),
            "day_pnl_estimated_count": sum(1 for x in day_cov if x.get("day_pnl_estimated")),
            "day_pnl_pending": [x["code"] for x in out if x.get("day_pnl") is None and (x.get("shares") or 0) > 0],
            "cash_amount": profile["cash_amount"],
            "cash_pct": profile["cash_pct"],
            "cash_available": cash_avail,
            "pending_cash": pending_cash,
            "pending_count": st["pending_count"],
            "pending_sell_count": st["pending_sell_count"],
            "pending_buy_count": st["pending_buy_count"],
            "pending_next_date": st["pending_next_date"],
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
            {k: x.get(k) for k in ("code", "name", "category", "basket", "watch", "shares", "cost", "nav", "nav_date", "nav_pct", "est_pct", "price", "price_date", "price_pct", "price_src", "market_value", "pnl", "pnl_pct", "weight", "day_pnl", "day_pnl_pct", "day_pnl_date", "day_pnl_src", "day_pnl_estimated")}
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
    market_daily = None
    try:
        from app.custom import market_desk as MK

        market_daily = MK.latest_snapshot()
    except Exception:  # noqa: BLE001
        market_daily = None
    portfolio_change: dict = {}
    if len(days) >= 2:
        prev_s = snaps[days[-2]].get("summary") or {}
        cur_s = enriched["summary"]
        portfolio_change = {
            "prev_date": days[-2],
            "market_value_change": round((cur_s.get("total_market_value") or 0) - (prev_s.get("total_market_value") or 0), 2),
            "total_pnl_change": round((cur_s.get("total_pnl") or 0) - (prev_s.get("total_pnl") or 0), 2),
            "prev_total_pnl_pct": prev_s.get("total_pnl_pct"),
            "total_pnl_pct": cur_s.get("total_pnl_pct"),
        }
    return {
        "date": _today(),
        "generated_at": _now_str(),
        "indices": idx["indices"],
        "recent_index_closes": recent_idx,
        "market_daily": market_daily,
        "portfolio_change": portfolio_change,
        "holdings": enriched["funds"],
        "summary": enriched["summary"],
        "profile": {**enriched["profile"], "readonly_hint": "现金、目标配比 N1、规则来自账本；现金随调仓操作台的交易自动更新；调仓建议按此口径给出"},
        "baskets": enriched["baskets"],
        "etf_tech": etf_tech_payload(),
        "strategy": get_strategy()["content"],
        "strategy_updated_at": get_strategy()["updated_at"],
        "recent_trades": [
            {k: t.get(k) for k in ("id", "trade_date", "code", "name", "side", "amount", "shares_delta", "price", "fee", "note", "status", "settle_stage", "expected_date", "confirmed_at")}
            for t in _trades()[-8:]
            if not t.get("undone")
        ],
        "data_errors": enriched["errors"],
        "snapshots": [{"date": d, "created_at": snaps[d].get("created_at"), "summary": snaps[d].get("summary")} for d in days[-5:]],
        "recent_advices": [{k: a.get(k) for k in ("id", "date", "agent", "role", "title", "created_at")} for a in sorted(advices, key=lambda x: -x["id"])[:12]],
        "instructions": {
            "role": "你是个人基金投研助理。只基于本数据包与每日快照做分析，缺失数据必须注明'数据缺失'，不得编造。holdings 带 basket 篮子字段；profile 为账本口径的现金、目标方案与规则；baskets 为各篮子当前占比 vs 目标占比（含现金总资产口径）。",
            "write_back": "POST http://127.0.0.1:3018/api/custom/fund-desk/advices，JSON 字段: agent, role(市场研判/基金诊断/调仓策略/风控复核), title, content(Markdown), date(YYYY-MM-DD)。若接口要求登录，先看 docs/ai-integration.md 用 Open API Token 或本机会话。",
            "disclaimer": "所有内容仅供参考，不构成投资建议。",
        },
    }


def fetch_kline_live(code: str, days: int = 120, fqt: int = 1) -> dict:
    """日K + 当日实时行情合并（盘中最后一根为实时 bar），并返回实时行情与基于合并K线的技术指标。"""
    fetch_days = days if days >= 120 else 120  # 至少取120根，保证 MA60/RSI/MACD 等指标可算
    data = fetch_kline(code, fetch_days, fqt)
    klines = list(data.get("klines") or [])
    # 统一成交量单位为「手」：新浪日K返回的是股(÷100)，腾讯/东财已是手；实时行情(腾讯)也是手，保证量比/量能可比
    if data.get("src") == "sina":
        for _b in klines:
            if _b.get("volume"):
                _b["volume"] = round(_b["volume"] / 100.0, 2)
    sym = _exchange_symbol(code)
    realtime = None
    live_applied = False
    if sym:
        try:
            q = fetch_quotes([sym]).get(sym)
        except Exception:  # noqa: BLE001
            q = None
        if q and q.get("price"):
            today = _today()
            qdate = str(q.get("time") or "")[:10]
            realtime = {
                "price": q.get("price"), "prev_close": q.get("prev_close"), "open": q.get("open"), "high": q.get("high"), "low": q.get("low"),
                "change": q.get("change"), "pct": q.get("pct"), "volume": q.get("volume"), "amount_wan": q.get("amount_wan"), "turnover": q.get("turnover"),
                "time": q.get("time"), "raw_time": q.get("raw_time"), "src": q.get("src") or "tencent", "is_today": qdate == today,
            }
            # 开盘后（有开盘价）才把今日实时行情并入日K；集合竞价前 open=0 不生成假 bar
            if qdate == today and (q.get("open") or 0) > 0 and q.get("price"):
                bar = {
                    "date": today, "open": q.get("open"), "high": max(q.get("high") or q["price"], q["price"]),
                    "low": min(q.get("low") or q["price"], q["price"]), "close": q["price"],
                    "volume": q.get("volume") if q.get("volume") else (klines[-1].get("volume") if klines else 0),
                    "amount": round((q.get("amount_wan") or 0) * 10000, 2) if q.get("amount_wan") else (klines[-1].get("amount") if klines else None),
                    "turnover": q.get("turnover"), "live": True,
                }
                pc = q.get("prev_close")
                if pc:
                    bar["pct"] = round((q["price"] / pc - 1) * 100, 2)
                    bar["change"] = round(q["price"] - pc, 4)
                if klines and str(klines[-1].get("date")) == today:
                    klines[-1] = {**klines[-1], **{k: v for k, v in bar.items() if v is not None}, "live": True}
                else:
                    klines.append(bar)
                live_applied = True
    tech = compute_tech(klines) if klines else None
    data["klines"] = klines[-days:] if days > 0 else klines
    data["realtime"] = realtime
    data["live_bar"] = live_applied
    data["tech"] = tech
    return data


def fetch_intraday(code: str, days: int = 5) -> dict:
    """当日分时（1分钟）数据：腾讯 5 日分时接口，返回最近 days 个交易日（最新在前）的 1 分钟价/均价/分钟量额/涨跌幅，并附带实时行情。"""
    sym = _exchange_symbol(code)
    if not sym:
        raise ValueError("代码需为 6 位场内 ETF/LOF 代码")
    raw = MD.http_get(f"https://web.ifzq.gtimg.cn/appstock/app/day/query?code={sym}", timeout=15)
    j = json.loads(raw)
    node = ((j.get("data") or {}).get(sym)) or {}
    today = _today()
    out_days: list[dict] = []
    for d in (node.get("data") or [])[: max(1, days)]:
        ds = str(d.get("date") or "")
        date = f"{ds[:4]}-{ds[4:6]}-{ds[6:8]}" if len(ds) == 8 else ds
        try:
            prec = float(d.get("prec") or 0) or None
        except Exception:  # noqa: BLE001
            prec = None
        pts: list[dict] = []
        pv = 0.0
        pa = 0.0
        for line in (d.get("data") or []):
            f = str(line).split()
            if len(f) < 4:
                continue
            try:
                t, price, cv, ca = f[0], float(f[1]), float(f[2]), float(f[3])
            except Exception:  # noqa: BLE001
                continue
            vol = max(0.0, cv - pv)
            amt = max(0.0, ca - pa)
            pv, pa = cv, ca
            pts.append({
                "t": f"{t[:2]}:{t[2:4]}", "price": price,
                "avg": round(ca / (cv * 100), 4) if cv > 0 and ca > 0 else None,
                "vol": round(vol, 1), "amount": round(amt, 2), "cum_vol": round(cv, 1), "cum_amount": round(ca, 2),
                "pct": round((price / prec - 1) * 100, 2) if prec else None,
            })
        if pts:
            out_days.append({"date": date, "is_today": date == today, "prev_close": prec, "points": pts})
    if not out_days:
        raise ValueError("没有取到分时数据（可能非交易时段或代码不支持）")
    quote = None
    try:
        q = fetch_quotes([sym]).get(sym)
        if q:
            quote = {k: q.get(k) for k in ("price", "prev_close", "open", "high", "low", "change", "pct", "volume", "amount_wan", "turnover", "time", "raw_time", "src")}
    except Exception:  # noqa: BLE001
        quote = None
    name = (quote or {}).get("name") or None
    if not name:
        try:
            name = fetch_kline(code, 5, 1).get("name")
        except Exception:  # noqa: BLE001
            name = None
    return {"code": code, "name": name, "src": "tencent", "days": out_days, "realtime": quote}


_ADV_JOBS: dict[str, dict] = {}
_ADV_LOCK = threading.Lock()


def _kline_prompt(fund_code: str, fund_name: str, etf_data: dict) -> str:
    rt = etf_data.get("realtime") or {}
    t = etf_data.get("tech") or {}
    ks = etf_data.get("klines") or []
    mac = t.get("macd") or {}
    recent = ks[-25:]
    rows = "\n".join(
        f"{x['date']} 开{x['open']} 高{x['high']} 低{x['low']} 收{x['close']} 涨跌{x.get('pct')}% 量{x.get('volume')} 额{x.get('amount')}"
        + (" [实时]" if x.get("live") else "")
        for x in recent
    )
    return (
        f"你是个人基金工作台的场内参考 ETF 技术分析专家。今天 {_today()}。\n"
        f"分析对象：{etf_data.get('name')}（{etf_data.get('code')}），作为场外基金 {fund_name}（{fund_code}）的场内参考（场外净值不等于场内价格，结论只作参考）。\n\n"
        "【实时行情（腾讯）】\n"
        f"现价 {rt.get('price')}，涨跌 {rt.get('pct')}%（{rt.get('change')}），今开 {rt.get('open')}，最高 {rt.get('high')}，最低 {rt.get('low')}，昨收 {rt.get('prev_close')}，"
        f"成交量 {rt.get('volume')} 手，成交额 {rt.get('amount_wan')} 万元，换手率 {rt.get('turnover')}%，行情时间 {rt.get('time')} {rt.get('raw_time') or ''}，"
        f"{'已并入今日实时K线' if etf_data.get('live_bar') else '今日尚未开盘/无实时bar，使用最近交易日收盘K线'}。\n\n"
        "【日K技术指标（前复权，含实时bar）】\n"
        f"K线日期 {t.get('as_of')}，共 {t.get('bars')} 根；收 {t.get('last')}（{t.get('pct')}%）；MA5 {t.get('ma5')} MA10 {t.get('ma10')} MA20 {t.get('ma20')} MA60 {t.get('ma60')} → {t.get('ma_align')}；"
        f"vsMA20 {t.get('vs_ma20_pct')}% vsMA60 {t.get('vs_ma60_pct')}%；MACD DIF {mac.get('dif')} DEA {mac.get('dea')} 柱 {mac.get('hist')}（前值 {mac.get('hist_prev')}）；"
        f"RSI14 {t.get('rsi14')}；量比(当日/前5日均量) {t.get('vol_ratio5')}；近5/20/60日 {t.get('ret5')}%/{t.get('ret20')}%/{t.get('ret60')}%；"
        f"20日区间位置 {t.get('pos20_pct')}%（低 {t.get('low20')} 高 {t.get('high20')}）；60日低/高 {t.get('low60')}/{t.get('high60')}。\n\n"
        "【最近日K（含成交量/成交额）】\n"
        f"{rows}\n\n"
        "请只依据以上数据，用中文 Markdown 输出，固定结构：\n"
        "## 技术结论\n（一句话：偏强 / 中性 / 偏弱 三选一 + 核心依据；不承诺收益、不预测确定性涨跌）\n"
        "## 趋势与均线\n（均线排列、现价相对MA20/MA60、短期趋势）\n"
        "## 动能（MACD / RSI）\n## 量能\n（量比、今日成交量相对近期放量/缩量、量价配合）\n"
        "## 关键位与情景\n（支撑：20日低点/MA20；压力：20日高点；写「若放量站上X…」「若跌破Y…」）\n"
        "## 风险与观察点\n（2-3 条）\n"
        "## 对场外基金的操作参考\n（只给观察/加仓/减仓的参考条件，不给具体金额指令；注明场内参考非场外净值）\n\n"
        "硬性红线：只用给定数字，缺失写「数据缺失」；不下单、不承诺收益；结尾单独一行写：以上仅供参考，不构成投资建议。"
    )


def _bg_kline_advice(job_id: str, fund_code: str, fund_name: str, etf_data: dict) -> None:
    job = _ADV_JOBS[job_id]
    try:
        from app.custom import stock_desk as SD

        res = SD._run_dsh_text(_kline_prompt(fund_code, fund_name, etf_data), timeout=240)
        if res.get("status") != "ok":
            with _ADV_LOCK:
                job.update({"status": "error", "error": res.get("error") or res.get("status") or "dsh 失败", "finished_at": _now_str()})
            return
        final = (res.get("final") or "").strip()
        title = "场内ETF技术分析"
        lines = [ln.strip() for ln in final.splitlines() if ln.strip()]
        for i, ln in enumerate(lines):
            if ln.startswith("## 技术结论") and i + 1 < len(lines):
                title = lines[i + 1].replace("**", "")[:80]
                break
        with LOCK:
            items = _read("advices.json", [])
            new_id = max([a.get("id", 0) for a in items], default=0) + 1
            items.append({
                "id": new_id, "date": _today(), "agent": "技术分析 Agent", "role": "技术分析", "title": title, "content": final,
                "target_fund": f"{fund_name}({fund_code})→{etf_data.get('name')}({etf_data.get('code')})", "status": "pending", "created_at": _now_str(),
            })
            _write("advices.json", items)
        with _ADV_LOCK:
            job.update({"status": "ok", "content": final, "title": title, "advice_id": new_id, "duration_s": res.get("duration_s"), "finished_at": _now_str()})
    except Exception as e:  # noqa: BLE001
        with _ADV_LOCK:
            job.update({"status": "error", "error": f"{type(e).__name__}: {str(e)[:200]}", "finished_at": _now_str()})


# --------------------------------------------------------------------------- 调仓操作台（真实交易记账）
def _trades() -> list[dict]:
    items = _read("trades.json", [])
    return items if isinstance(items, list) else []


def _backup_before_trade(tag: str = "trade") -> str:
    root = _root()
    bdir = root / f"_backup_before_{tag}_{_now().strftime('%Y%m%d_%H%M%S')}"
    bdir.mkdir(parents=True, exist_ok=True)
    for name in ("funds.json", "profile.json", "trades.json"):
        src = root / name
        if src.exists():
            (bdir / name).write_bytes(src.read_bytes())
    return bdir.name


def _trade_price_ref(code: str) -> float | None:
    """默认成交参考价：场外=最新单位净值（估算），场内=现价。"""
    try:
        fx = {f["code"]: f for f in enrich_funds()["funds"]}
        return _to_float((fx.get(code) or {}).get("price")) or None
    except Exception:  # noqa: BLE001
        return None


def _add_trading_days(date_str: str, days: int) -> str:
    """从 date_str 起往后数 days 个交易日（仅跳周末，不含法定节假日），返回 YYYY-MM-DD。"""
    try:
        d = datetime.strptime(str(date_str)[:10], "%Y-%m-%d").date()
    except Exception:  # noqa: BLE001
        d = _now().date()
    steps = 0
    while steps < max(0, int(days)):
        d += timedelta(days=1)
        if d.weekday() < 5:
            steps += 1
    return d.strftime("%Y-%m-%d")


_QDII_KEYS = ("QDII", "纳斯达克", "标普", "美国", "全球", "海外", "恒生", "港股", "日经", "德国", "法国", "越南", "印度", "中概", "亚太", "新兴市场", "原油", "石油", "美元债")
_MONEY_KEYS = ("货币", "同业存单", "短融", "现金", "理财")


def _settlement_plan(fund: dict, side: str, trade_date: str) -> dict:
    """按基金类型/篮子估算在途天数（T+N 交易日，仅作预计，到账以用户确认为准）：
    - 买入：份额确认 T+1（QDII 等 T+2；场内 ETF T+1）
    - 卖出：货币/短债类 T+1；场内 ETF T+1；债/固收+ T+2；黄金/A股权益 T+3；QDII/美股/海外等 T+7
    """
    name = str(fund.get("name") or "")
    name_u = name.upper()
    basket = str(fund.get("basket") or "")
    is_etf = fund.get("category") == "etf"
    is_qdii = any(k.upper() in name_u for k in _QDII_KEYS) or basket == "美股"
    is_money = any(k in name for k in _MONEY_KEYS)
    is_bond = basket == "债/固收+" or ("债" in name or "固收" in name)
    if side == "buy":
        n = 2 if (is_qdii and not is_etf) else 1
        stage = "份额确认"
    else:
        stage = "资金到账"
        if is_etf:
            n = 1
        elif is_money:
            n = 1
        elif is_qdii:
            n = 7
        elif is_bond:
            n = 2
        elif basket == "黄金":
            n = 3
        else:
            n = 3
    return {"expected_days": n, "expected_date": _add_trading_days(trade_date, n), "settle_stage": stage}


def pending_cash_amount() -> float:
    """在途回款：已卖出但用户尚未确认到账的净额（成交金额 − 手续费），不计入可用现金但计入总资产/现金口径。"""
    total = 0.0
    for t in _trades():
        if t.get("undone"):
            continue
        if t.get("side") == "sell" and t.get("status") == "pending":
            total += float(t.get("cash_delta_on_settle") if t.get("cash_delta_on_settle") is not None else ((t.get("amount") or 0) - (t.get("fee") or 0)))
    return round(total, 2)


def _settlement_stats() -> dict:
    """在途交易统计（给摘要与前端展示用）。"""
    pending = [t for t in _trades() if not t.get("undone") and t.get("status") == "pending"]
    sells = [t for t in pending if t.get("side") == "sell"]
    buys = [t for t in pending if t.get("side") == "buy"]
    dates = sorted([t.get("expected_date") for t in pending if t.get("expected_date")])
    return {
        "pending_count": len(pending),
        "pending_sell_count": len(sells),
        "pending_buy_count": len(buys),
        "pending_cash": pending_cash_amount(),
        "pending_buy_amount": round(sum(float(t.get("amount") or 0) + float(t.get("fee") or 0) for t in buys), 2),
        "pending_next_date": dates[0] if dates else None,
    }


def execute_trades(payload: dict) -> dict:
    """执行一组真实调仓（买入/卖出），原子写入 funds.json（份额/成本）+ profile.json（现金）+ trades.json（流水）。"""
    raw = payload.get("trades") if isinstance(payload, dict) else None
    if not isinstance(raw, list) or not raw:
        raise ValueError("trades 不能为空：至少填一笔买入或卖出")
    if len(raw) > 50:
        raise ValueError("单次最多执行 50 笔")
    with LOCK:
        funds = [dict(f) for f in _funds()]
        by_code = {f["code"]: f for f in funds}
        prof = dict(_profile())
        cash0 = round(_to_float(prof.get("cash_amount"), 0.0) or 0.0, 2)
        cash = cash0
        trades = _trades()
        next_id = max([int(t.get("id") or 0) for t in trades], default=0) + 1
        ts = _now_str()
        date_default = _today()
        out_trades: list[dict] = []
        touched: dict[str, dict] = {}
        for i, rt in enumerate(raw, 1):
            rt = rt or {}
            code = str(rt.get("code") or "").strip()
            f = by_code.get(code)
            if not f:
                raise ValueError(f"第 {i} 笔：基金 {code or '(空)'} 不在自选列表中")
            fname = f.get("name") or code
            side = str(rt.get("side") or "").strip().lower()
            if side not in ("buy", "sell"):
                raise ValueError(f"第 {i} 笔「{fname}」方向必须是 buy(买入) 或 sell(卖出)")
            mode = str(rt.get("mode") or "amount").strip().lower()
            if side == "buy" and mode not in ("amount", "shares"):
                mode = "amount"
            if mode not in ("amount", "shares", "ratio"):
                raise ValueError(f"第 {i} 笔「{fname}」输入方式无效：{mode}")
            val = _to_float(rt.get("value"))
            unit = {"amount": "金额（元）", "shares": "份额（份）", "ratio": "比例（%）"}[mode]
            if val is None or val <= 0:
                raise ValueError(f"第 {i} 笔「{fname}」请输入大于 0 的{unit}")
            price = _to_float(rt.get("price"))
            if price is None or price <= 0:
                price = _trade_price_ref(code)
            if price is None or price <= 0:
                raise ValueError(f"第 {i} 笔「{fname}」缺少成交价/净值，请手动填写")
            price = round(float(price), 4)
            fee = _to_float(rt.get("fee"), 0.0) or 0.0
            if fee < 0:
                raise ValueError(f"第 {i} 笔「{fname}」手续费不能为负")
            fee = round(fee, 2)
            old_shares = round(_to_float(f.get("shares"), 0.0) or 0.0, 2)
            old_cost = round(_to_float(f.get("cost"), 0.0) or 0.0, 4)
            if side == "buy":
                if mode == "shares":
                    shares_delta = round(val, 2)
                    amount = round(shares_delta * price, 2)
                else:
                    amount = round(val, 2)
                    shares_delta = round(amount / price, 2)
                if shares_delta <= 0:
                    raise ValueError(f"第 {i} 笔「{fname}」买入份额计算结果为 0，请检查输入")
                new_shares = round(old_shares + shares_delta, 2)
                new_cost = round((old_shares * old_cost + amount + fee) / new_shares, 4) if new_shares > 0 else old_cost
                cash_delta_imm = -round(amount + fee, 2)
                cash_delta_settle = 0.0
            else:
                if mode == "amount":
                    shares_delta = round(val / price, 2)
                    amount = round(shares_delta * price, 2)
                elif mode == "shares":
                    shares_delta = round(val, 2)
                    amount = round(shares_delta * price, 2)
                else:
                    ratio = min(float(val), 100.0)
                    shares_delta = round(old_shares * ratio / 100.0, 2)
                    amount = round(shares_delta * price, 2)
                if shares_delta <= 0:
                    raise ValueError(f"第 {i} 笔「{fname}」卖出份额计算结果为 0，请检查输入")
                if shares_delta > old_shares + 0.011:
                    raise ValueError(f"第 {i} 笔「{fname}」卖出份额 {shares_delta:g} 超过持有份额 {old_shares:g}")
                shares_delta = round(min(shares_delta, old_shares), 2)
                new_shares = round(max(old_shares - shares_delta, 0.0), 2)
                new_cost = old_cost
                # 卖出：赎回款到账前不计入可用现金（记在途），用户确认到账后才加到 cash_amount
                cash_delta_imm = 0.0
                cash_delta_settle = round(amount - fee, 2)
            cash = round(cash + cash_delta_imm, 2)
            if cash < -0.005:
                raise ValueError(f"第 {i} 笔「{fname}」执行后可用现金为 {cash:.2f} 元（不足），请检查买入金额/手续费（在途赎回款未到账不可用）")
            tdate = str(rt.get("trade_date") or date_default).strip() or date_default
            plan = _settlement_plan(f, side, tdate)
            rec = {
                "id": next_id,
                "created_at": ts,
                "trade_date": tdate,
                "code": code,
                "name": fname,
                "basket": f.get("basket") or "",
                "side": side,
                "mode": mode,
                "value_in": round(float(val), 4),
                "price": price,
                "fee": fee,
                "amount": amount,
                "shares_delta": shares_delta,
                "note": str(rt.get("note") or "").strip()[:200],
                "before_shares": old_shares,
                "before_cost": old_cost,
                "before_cash": round(cash - cash_delta_imm, 2),
                "after_shares": new_shares,
                "after_cost": new_cost,
                "after_cash": cash,
                "cash_delta_immediate": cash_delta_imm,
                "cash_delta_on_settle": cash_delta_settle,
                # 在途 / 到账：买入=份额确认，卖出=资金到账；均由用户在交易记录里点「确认到账」
                "status": "pending",
                "settle_stage": plan["settle_stage"],
                "expected_days": plan["expected_days"],
                "expected_date": plan["expected_date"],
                "confirmed_at": None,
                "undone": False,
            }
            next_id += 1
            trades.append(rec)
            out_trades.append(rec)
            f["shares"] = new_shares
            f["cost"] = new_cost
            f["updated_at"] = ts
            touched[code] = f
        for code, f in touched.items():
            by_code[code].update(f)
        backup = _backup_before_trade("trade")
        prof["cash_amount"] = round(cash, 2)
        _write("funds.json", funds)
        _write("profile.json", prof)
        _write("trades.json", trades)
        return {"ok": True, "trades": out_trades, "cash_before": cash0, "cash_after": round(cash, 2), "backup": backup}


def revoke_trade(trade_id) -> dict:
    """撤销某只基金最新一笔未撤销的交易（按记录的前后值回滚份额/成本，现金按差额回滚）。"""
    with LOCK:
        trades = _trades()
        t = next((x for x in trades if str(x.get("id")) == str(trade_id)), None)
        if not t:
            raise ValueError("交易记录不存在")
        if t.get("undone"):
            raise ValueError("该笔交易已撤销")
        later = [
            x for x in trades
            if x.get("code") == t.get("code") and not x.get("undone") and int(x.get("id") or 0) > int(t.get("id") or 0)
        ]
        if later:
            raise ValueError("只能撤销该基金最新一笔未撤销的交易")
        funds = _funds()
        f = next((x for x in funds if x.get("code") == t.get("code")), None)
        if not f:
            raise ValueError("自选列表中已找不到该基金，无法撤销")
        prof = dict(_profile())
        cur_cash = round(_to_float(prof.get("cash_amount"), 0.0) or 0.0, 2)
        confirmed = t.get("status") != "pending"
        settle = float(t.get("cash_delta_on_settle") or 0.0)
        # 回滚：立即现金差额 + (已确认到账的卖出回款要扣回)
        cash = round(cur_cash + (float(t.get("before_cash") or 0) - float(t.get("after_cash") or 0)) - (settle if confirmed else 0.0), 2)
        if cash < -0.005:
            raise ValueError(f"撤销后可用现金为 {cash:.2f} 元（不足，回款可能已用于买入），请先撤销相关买入交易")
        backup = _backup_before_trade("revoke")
        f["shares"] = round(float(t.get("before_shares") or 0), 2)
        f["cost"] = round(float(t.get("before_cost") or 0), 4)
        f["updated_at"] = _now_str()
        t["undone"] = True
        t["undone_at"] = _now_str()
        prof["cash_amount"] = cash
        _write("funds.json", funds)
        _write("profile.json", prof)
        _write("trades.json", trades)
        return {"ok": True, "revoked": t, "cash_after": cash, "backup": backup}


def confirm_trades(ids) -> dict:
    """用户确认到账：买入=确认份额到账（不改现金）；卖出=赎回到账，把净额加到可用现金。可批量。"""
    id_list = ids if isinstance(ids, list) else [ids]
    id_list = [str(x).strip() for x in id_list if str(x).strip()]
    if not id_list:
        raise ValueError("缺少要确认到账的交易 id")
    with LOCK:
        trades = _trades()
        prof = dict(_profile())
        cash = round(_to_float(prof.get("cash_amount"), 0.0) or 0.0, 2)
        ts = _now_str()
        done: list[dict] = []
        for tid in id_list:
            t = next((x for x in trades if str(x.get("id")) == tid), None)
            if not t:
                raise ValueError(f"交易 #{tid} 不存在")
            if t.get("undone"):
                raise ValueError(f"交易 #{tid} 已撤销，无法确认到账")
            if t.get("status") != "pending":
                continue
            t["status"] = "confirmed"
            t["confirmed_at"] = ts
            if t.get("side") == "sell":
                settle = t.get("cash_delta_on_settle")
                if settle is None:
                    settle = float(t.get("amount") or 0) - float(t.get("fee") or 0)
                cash = round(cash + float(settle), 2)
            done.append(t)
        backup = None
        if done:
            backup = _backup_before_trade("confirm")
            prof["cash_amount"] = cash
            _write("profile.json", prof)
            _write("trades.json", trades)
        return {"ok": True, "confirmed": done, "cash_available": round(cash, 2), "pending_cash": pending_cash_amount(), "backup": backup}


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
                    "action": (body.get("action") or "").strip(),
                    "target_fund": (body.get("target_fund") or "").strip(),
                    "amount_pct": _to_float(body.get("amount_pct")),
                    "reason": (body.get("reason") or "").strip(),
                    "expert": (body.get("expert") or "").strip(),
                    "status": "pending",
                    "created_at": _now_str(),
                }
            )
            _write("advices.json", items)
        return JSONResponse({"ok": True, "id": new_id})

    @router.post("/advices/status")
    async def advice_status(request: Request) -> JSONResponse:
        body = await request.json()
        aid = body.get("id")
        st = str(body.get("status") or "").strip()
        if st not in ("pending", "adopted", "ignored", "executed"):
            return JSONResponse({"ok": False, "error": "status 只能是 pending/adopted/ignored/executed"}, status_code=400)
        with LOCK:
            items = _read("advices.json", [])
            hit = None
            for a in items:
                if str(a.get("id")) == str(aid):
                    a["status"] = st
                    a["status_at"] = _now_str()
                    hit = a
                    break
            if hit is None:
                return JSONResponse({"ok": False, "error": "建议不存在"}, status_code=404)
            _write("advices.json", items)
        return JSONResponse({"ok": True, "id": hit["id"], "status": st})

    @router.post("/rebalance/preview")
    async def rebalance_preview(request: Request) -> JSONResponse:
        """假设测算：输入每只基金的买卖金额（正=买入，负=卖出，单位元），返回调仓前后六篮子偏离对照。
        只做测算，不修改 funds.json / profile.json，真实持仓是否变动由用户手工更新。"""
        try:
            body = await request.json()
        except Exception:
            body = {}
        changes_in = body.get("changes") or []
        if not isinstance(changes_in, list) or not changes_in:
            return JSONResponse({"ok": False, "error": "请提供 changes: [{code, delta_amount}]"}, status_code=400)
        enriched = enrich_funds()
        funds = [dict(x) for x in enriched["funds"]]
        by_code = {f["code"]: f for f in funds}
        deltas: dict[str, float] = {}
        applied = []
        for c in changes_in:
            code = str((c or {}).get("code") or "").strip()
            amt = _to_float((c or {}).get("delta_amount"))
            if code not in by_code:
                return JSONResponse({"ok": False, "error": f"基金 {code} 不在自选列表中"}, status_code=400)
            if amt is None or amt == 0:
                continue
            deltas[code] = deltas.get(code, 0.0) + amt
        if not deltas:
            return JSONResponse({"ok": False, "error": "没有有效的调仓金额"}, status_code=400)
        prof = _profile()
        cash0 = _to_float(prof.get("cash_amount"), 0.0) or 0.0
        total_mv0 = enriched["summary"]["total_market_value"]
        cash_after = round(cash0 - sum(deltas.values()), 2)
        for code, amt in deltas.items():
            f = by_code[code]
            if f.get("market_value") is None:
                return JSONResponse({"ok": False, "error": f"{code} 缺少价格，无法测算"}, status_code=400)
            f["market_value"] = round(f["market_value"] + amt, 2)
            px = f.get("price")
            if px and f.get("shares") is not None:
                f["shares_after"] = round(f["shares"] + amt / px, 4)
            applied.append({"code": code, "name": f.get("name"), "delta_amount": round(amt, 2), "price": px, "shares_after": f.get("shares_after")})
        new_mv = round(sum(f["market_value"] for f in funds if f.get("market_value") is not None), 2)
        rows_after, info_after = _basket_allocation(funds, new_mv, cash_override=cash_after)
        return JSONResponse(
            {
                "ok": True,
                "before": {"baskets": enriched["baskets"], "total_market_value": total_mv0, "cash_amount": round(cash0, 2), "cash_pct": enriched["profile"].get("cash_pct"), "invested_pct": enriched["profile"].get("invested_pct"), "total_assets": enriched["profile"].get("total_assets")},
                "after": {"baskets": rows_after, "total_market_value": new_mv, "cash_amount": cash_after, "cash_pct": info_after.get("cash_pct"), "invested_pct": info_after.get("invested_pct"), "total_assets": info_after.get("total_assets")},
                "applied": applied,
                "cash_shortfall": cash_after < 0,
                "note": "仅为假设测算，不会修改持仓；如决定执行，请到页面顶部「调仓操作台」录入并确认执行（会更新份额、成本与现金并记流水，可撤销）。",
            }
        )

    @router.post("/advices/delete")
    async def delete_advice(request: Request) -> dict:
        body = await request.json()
        aid = body.get("id")
        with LOCK:
            _write("advices.json", [a for a in _read("advices.json", []) if str(a["id"]) != str(aid)])
        return {"ok": True}

    # ---------- 调仓操作台（真实交易：改份额/成本/现金 + 流水）
    @router.get("/trades")
    def trades_list(limit: int = Query(100)) -> dict:
        items = list(reversed(_trades()))[: max(1, min(limit, 500))]
        prof = _profile()
        st = _settlement_stats()
        return {
            "ok": True,
            "items": items,
            "cash_amount": round(_to_float(prof.get("cash_amount"), 0.0) or 0.0, 2),
            "pending_cash": st["pending_cash"],
            "pending_count": st["pending_count"],
        }

    @router.post("/trades/confirm")
    async def trades_confirm(request: Request) -> JSONResponse:
        try:
            body = await request.json()
        except Exception:  # noqa: BLE001
            body = {}
        try:
            ids = body.get("ids") if isinstance(body.get("ids"), list) else [body.get("id")]
            return JSONResponse(confirm_trades(ids))
        except ValueError as e:
            return JSONResponse({"ok": False, "error": str(e)}, status_code=400)

    @router.post("/trades/execute")
    async def trades_execute(request: Request) -> JSONResponse:
        try:
            body = await request.json()
        except Exception:  # noqa: BLE001
            body = {}
        try:
            return JSONResponse(execute_trades(body))
        except ValueError as e:
            return JSONResponse({"ok": False, "error": str(e)}, status_code=400)

    @router.post("/trades/revoke")
    async def trades_revoke(request: Request) -> JSONResponse:
        try:
            body = await request.json()
        except Exception:  # noqa: BLE001
            body = {}
        try:
            return JSONResponse(revoke_trade(body.get("id")))
        except ValueError as e:
            return JSONResponse({"ok": False, "error": str(e)}, status_code=400)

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
            data = fetch_kline_live(code, days, fqt)
        except Exception as e:
            return JSONResponse({"ok": False, "error": f"K线获取失败: {e}"}, status_code=502)
        if not data["klines"]:
            return JSONResponse({"ok": False, "error": "没有取到K线（代码可能不是场内 ETF/LOF）"}, status_code=404)
        return JSONResponse({"ok": True, **data})

    @router.get("/intraday")
    def intraday(code: str = Query(""), days: int = Query(5)) -> JSONResponse:
        try:
            data = fetch_intraday(code, days)
        except ValueError as e:
            return JSONResponse({"ok": False, "error": str(e)}, status_code=404)
        except Exception as e:  # noqa: BLE001
            return JSONResponse({"ok": False, "error": f"分时获取失败: {e}"}, status_code=502)
        return JSONResponse({"ok": True, **data})

    @router.post("/kline/advice")
    async def kline_advice(request: Request) -> JSONResponse:
        body = await request.json()
        etf_code = str(body.get("code") or "").strip()
        fund_code = str(body.get("fund_code") or "").strip()
        if not re.fullmatch(r"\d{6}", etf_code):
            return JSONResponse({"ok": False, "error": "场内 ETF 代码必须是 6 位数字"}, status_code=400)
        fund_name = str(body.get("fund_name") or "").strip()
        if fund_code:
            cur = next((f for f in _funds() if f["code"] == fund_code), None)
            if cur and not fund_name:
                fund_name = cur.get("name") or fund_code
        try:
            etf_data = fetch_kline_live(etf_code, 120, 1)
        except Exception as e:
            return JSONResponse({"ok": False, "error": f"K线获取失败: {e}"}, status_code=502)
        if not etf_data.get("klines"):
            return JSONResponse({"ok": False, "error": "没有取到该 ETF 的 K 线"}, status_code=404)
        job_id = uuid.uuid4().hex[:12]
        with _ADV_LOCK:
            _ADV_JOBS[job_id] = {"job_id": job_id, "status": "running", "created_at": _now_str(), "code": etf_code, "fund_code": fund_code, "stage": "dsh 技术分析中…"}
            for k in list(_ADV_JOBS.keys())[:-20]:
                if _ADV_JOBS[k].get("status") != "running":
                    _ADV_JOBS.pop(k, None)
        threading.Thread(target=_bg_kline_advice, args=(job_id, fund_code or "-", fund_name or "自选基金", etf_data), daemon=True, name=f"kline-advice-{job_id}").start()
        return JSONResponse({"ok": True, "job_id": job_id, "status": "running"}, status_code=202)

    @router.get("/kline/advice/{job_id}")
    def kline_advice_status(job_id: str) -> JSONResponse:
        with _ADV_LOCK:
            job = dict(_ADV_JOBS.get(job_id) or {})
        if not job:
            return JSONResponse({"ok": False, "error": "任务不存在或已过期"}, status_code=404)
        job["ok"] = True
        return JSONResponse(job)

    registrar.include_router(router)


def startup(context: ExtensionContext) -> None:
    global _DATA_DIR
    try:
        _DATA_DIR = Path(context.data_dir)
        _root()
    except Exception:
        _DATA_DIR = None