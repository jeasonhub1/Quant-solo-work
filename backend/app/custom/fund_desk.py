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
        g = group_map.get(f.get("basket") or "", f.get("basket") or "未分篮子")
        alloc[g] = alloc.get(g, 0.0) + mv
    rows = []
    for g in list(targets.keys()) + [k for k in alloc if k not in targets]:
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
            }
        )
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
            {k: x.get(k) for k in ("code", "name", "category", "shares", "cost", "nav", "nav_date", "nav_pct", "est_pct", "price", "price_date", "price_pct", "price_src", "market_value", "pnl", "pnl_pct", "weight")}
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
        ts = _now_str()
        with LOCK:
            items = _funds()
            cur = next((f for f in items if f["code"] == code), None)
            if cur:
                cur.update({"name": name or cur.get("name", ""), "category": category, "shares": shares, "cost": cost, "note": note, "updated_at": ts})
                action = "updated"
            else:
                items.append({"code": code, "name": name or code, "category": category, "shares": shares, "cost": cost, "note": note, "created_at": ts, "updated_at": ts})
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

    registrar.include_router(router)


def startup(context: ExtensionContext) -> None:
    global _DATA_DIR
    try:
        _DATA_DIR = Path(context.data_dir)
        _root()
    except Exception:
        _DATA_DIR = None