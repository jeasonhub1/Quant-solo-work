# -*- coding: utf-8 -*-
"""每日复盘 · 用户自定义市场数据（美股 / 日本 / 韩国 / 亚太指数）

设计目标：让用户在工作台「每日复盘」里自行决定要看什么——
    ① 美股自定义主题（自选成分股，等权聚合）
    ② 美股个股
    ③ 日本个股（东京证券交易所）
    ④ 韩国个股（KOSPI / KOSDAQ）
    ⑤ 亚太指数（东方财富 secid）

数据源（均为公开行情接口，真实数据）：
- 美股个股 / 主题：新浪 gb_<code>（实时），失败自动切腾讯 us<CODE>
  复用 markets_us.fetch_tickers / markets_us.build_themes
- 日本个股：腾讯 jp<code>，如 7203（丰田汽车）、9984（软银集团）
- 韩国个股：腾讯 kr<code>，如 005930（三星电子）、000660（SK海力士）
  腾讯 jp/kr 字段索引（已实测，与美股一致）：
    [1] 名称  [3] 现价  [4] 昨收  [5] 开盘  [30] 行情时间
    [31] 涨跌额  [32] 涨跌幅  [33] 最高  [34] 最低
- 亚太指数：东方财富 push2delay，secid 如 100.N225，字段比例因子 100
    f43/100=点位  f170/100=涨跌幅%  f58=名称  f60=昨收  f44=高  f45=低

约束（项目红线）：
- 只使用标准库；取数失败返回 ok=False + 「暂无数据」，绝不编造、绝不填 0
- 金额为当地货币（美元 USD / 日元 JPY / 韩元 KRW），展示时按币种标注
"""

import json
import os
import re
import time
import urllib.request
from datetime import datetime, timezone, timedelta
from pathlib import Path

BASE = Path(__file__).resolve().parent
USERS_DIR = BASE / "data" / "users"
CFG_NAME = "market_custom.json"

UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"}
EM_SCALE = 100          # 东方财富字段比例因子
HKT = timezone(timedelta(hours=8))

# 亚太指数候选（东方财富 secid；已实测可用的仅此三项，KOSDAQ/TOPIX 该节点无数据）
AP_INDEX_PRESET = [
    {"secid": "100.N225", "name": "日经225", "region": "日本"},
    {"secid": "100.KS11", "name": "韩国KOSPI", "region": "韩国"},
    {"secid": "100.XIN9", "name": "富时中国A50", "region": "中国"},
]


# ────────────────────────── 基础工具 ──────────────────────────
def _get(url, encoding="utf-8", timeout=10, retry=2):
    last = None
    for _ in range(max(1, retry)):
        try:
            req = urllib.request.Request(url, headers=UA)
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.read().decode(encoding, errors="replace")
        except Exception as e:      # noqa: BLE001
            last = e
    raise RuntimeError(str(last) if last else "请求失败")


def _f(v, default=None):
    try:
        if v in (None, "", "-"):
            return default
        return float(v)
    except Exception:               # noqa: BLE001
        return default


def _safe_user(user):
    """用户名安全化，防止路径穿越。"""
    return re.sub(r"[^0-9A-Za-z_.-]", "_", str(user or "")).strip("._") or "default"


def _cfg_path(user):
    p = USERS_DIR / _safe_user(user)
    try:
        p.mkdir(parents=True, exist_ok=True)
    except Exception:               # noqa: BLE001
        pass
    return p / CFG_NAME


def _now_hkt():
    return datetime.now(HKT).strftime("%Y-%m-%d %H:%M")


# ────────────────────────── 配置读写（按用户隔离） ──────────────────────────
DEFAULT_CFG = {
    "us_themes": [],     # [{"id","cn","stocks":[...]}]
    "us_stocks": [],     # [{"code","name"}]
    "jp_stocks": [],     # [{"code","name"}]
    "kr_stocks": [],     # [{"code","name"}]
    "ap_indices": [],    # [{"secid","name"}]
    "show": {            # 各分组是否展示
        "us_themes": True, "us_stocks": True,
        "jp_stocks": True, "kr_stocks": True, "ap_indices": True,
    },
}


def load_cfg(user):
    """读取用户配置；无配置时返回空配置（不报错）。"""
    cfg = json.loads(json.dumps(DEFAULT_CFG))   # 深拷贝，避免共享可变默认值
    try:
        with open(_cfg_path(user), encoding="utf-8") as f:
            saved = json.load(f)
        if isinstance(saved, dict):
            for k in DEFAULT_CFG:
                if k in saved:
                    if k == "show" and isinstance(saved[k], dict):
                        cfg["show"].update(saved[k])
                    elif isinstance(saved[k], list):
                        cfg[k] = saved[k]
    except Exception:               # noqa: BLE001
        pass
    return cfg


def save_cfg(user, cfg):
    """保存用户配置，仅接受已知字段并做类型清洗。"""
    out = json.loads(json.dumps(DEFAULT_CFG))
    show = cfg.get("show") if isinstance(cfg, dict) else None
    if isinstance(show, dict):
        for k in out["show"]:
            out["show"][k] = bool(show.get(k, True))

    def _clean_list(items, keys, limit=60, code_key="code"):
        res = []
        for it in (items or []):
            if not isinstance(it, dict):
                continue
            code = str(it.get(code_key, "")).strip()
            if not code:
                continue
            row = {code_key: code[:32]}
            if "cn" in keys:
                row["cn"] = str(it.get("cn", code))[:40]
            if "name" in keys:
                row["name"] = str(it.get("name", code))[:40]
            if "stocks" in keys:
                st = [str(s).strip().upper()[:16] for s in (it.get("stocks") or [])
                      if str(s).strip()]
                row["stocks"] = st[:40]
            if "secid" in keys:
                row["secid"] = str(it.get("secid", code))[:32]
            if "id" in keys:
                row["id"] = str(it.get("id") or (code_key + "_" + code))[:64]
            res.append(row)
        return res[:limit]

    c = cfg if isinstance(cfg, dict) else {}
    out["us_themes"] = _clean_list(c.get("us_themes"), ("id", "cn", "stocks"), limit=20,
                                   code_key="id")
    out["us_stocks"] = _clean_list(c.get("us_stocks"), ("code", "name"))
    out["jp_stocks"] = _clean_list(c.get("jp_stocks"), ("code", "name"))
    out["kr_stocks"] = _clean_list(c.get("kr_stocks"), ("code", "name"))
    out["ap_indices"] = _clean_list(c.get("ap_indices"), ("secid", "name"),
                                    code_key="secid")

    with open(_cfg_path(user), "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=2)
    return out


# ────────────────────────── 行情抓取 ──────────────────────────
def _parse_tencent_ap(txt):
    """解析腾讯 jp<code> / kr<code> 返回（日本 / 韩国个股）。"""
    out = {}
    for m in re.finditer(r'v_(jp\w+|kr\w+)="([^"]*)"', txt):
        raw, body = m.group(1), m.group(2)
        f = body.split("~")
        if len(f) < 35 or not f[3]:
            continue
        market = "日本" if raw.startswith("jp") else "韩国"
        prefix = "jp" if raw.startswith("jp") else "kr"
        code = raw[len(prefix):]
        out[raw.upper()] = {
            "code": code,
            "market": market,
            "currency": "JPY" if market == "日本" else "KRW",
            "name": f[1].strip(),
            "last": _f(f[3]),
            "prev_close": _f(f[4]),
            "open": _f(f[5]),
            "chg": _f(f[31]),
            "pct": _f(f[32]),
            "high": _f(f[33]),
            "low": _f(f[34]),
            "quote_time": f[30].strip() if len(f) > 30 else "",
        }
    return out


def fetch_ap_stocks(market, codes):
    """抓取日本 / 韩国个股行情。

    market: "jp" 或 "kr"；codes 为当地证券代码列表（如 ["7203"] / ["005930"]）。
    返回 (rows, missing)；rows 键为 "JP7203" / "KR005930"。
    """
    market = "jp" if str(market).lower().startswith("jp") else "kr"
    codes = [re.sub(r"[^0-9A-Za-z]", "", str(c)).strip() for c in (codes or [])]
    codes = [c for c in codes if c]
    if not codes:
        return {}, []
    tx = ",".join(market + c for c in codes)
    try:
        txt = _get("https://qt.gtimg.cn/q=" + tx, encoding="gbk")
    except Exception as e:          # noqa: BLE001
        raise RuntimeError("腾讯行情请求失败：%s" % e)
    rows = _parse_tencent_ap(txt)
    got = {k[len(market):].upper() for k in rows}
    missing = [c for c in codes if c.upper() not in got]
    return rows, missing


def fetch_ap_indices(secids):
    """抓取亚太指数（东方财富 push2delay）。返回 (rows, missing)。"""
    secids = [str(s).strip() for s in (secids or []) if str(s).strip()]
    rows, missing = [], []
    for sid in secids:
        # 必须带 &_=<毫秒时间戳>：否则会命中中间缓存返回旧值（表现为指数长时间不刷新）
        url = ("https://push2delay.eastmoney.com/api/qt/stock/get?secid=%s"
               "&fields=f43,f44,f45,f46,f57,f58,f60,f169,f170&_=%d"
               % (sid, int(time.time() * 1000)))
        try:
            txt = _get(url, timeout=8, retry=3)
            import json as _j
            data = _j.loads(txt).get("data")
            if not data or data.get("f43") in (None, ""):
                missing.append(sid)
                continue
            last = _f(data.get("f43")) / EM_SCALE
            pct = _f(data.get("f170")) / EM_SCALE
            rows.append({
                "secid": sid,
                "name": data.get("f58") or sid,
                "last": last,
                "pct": pct,
                "chg": _f(data.get("f169")) / EM_SCALE if data.get("f169") not in (None, "") else None,
                "prev_close": _f(data.get("f60")) / EM_SCALE if data.get("f60") not in (None, "") else None,
                "high": _f(data.get("f44")) / EM_SCALE if data.get("f44") not in (None, "") else None,
                "low": _f(data.get("f45")) / EM_SCALE if data.get("f45") not in (None, "") else None,
                "currency": "点",
            })
        except Exception:           # noqa: BLE001
            missing.append(sid)
    return rows, missing


def validate(market, codes):
    """校验代码是否可取到真实行情。

    market: us | jp | kr | ap
    返回 {"ok": [...], "missing": [...]}，ok 中含代码与名称，便于前端回显。
    """
    codes = [str(c).strip().upper() for c in (codes or []) if str(c).strip()]
    if not codes:
        return {"ok": [], "missing": []}
    market = str(market or "us").lower()

    ok, missing = [], []
    if market == "us":
        try:
            import markets_us
            rows, _src = markets_us.fetch_tickers(codes)
        except Exception as e:      # noqa: BLE001
            raise RuntimeError("美股行情校验失败：%s" % e)
        for c in codes:
            r = rows.get(c)
            # 注意：新浪对无效代码会返回脏数据（如 last=1.0 / prev_close=0.0），
            # 仅凭 last 非空会误判为有效，故要求 last 与 prev_close 均 > 0。
            if r and (r.get("last") or 0) > 0 and (r.get("prev_close") or 0) > 0:
                ok.append({"code": c, "name": r.get("name") or c})
            else:
                missing.append(c)
    elif market in ("jp", "kr"):
        rows, miss = fetch_ap_stocks(market, codes)
        for c in codes:
            key = (market + c).upper()
            r = rows.get(key)
            if r and r.get("last") is not None:
                ok.append({"code": c, "name": r.get("name") or c})
            else:
                missing.append(c)
    elif market == "ap":
        rows, miss = fetch_ap_indices(codes)
        got = {str(r["secid"]) for r in rows}
        for c in codes:
            if c in got:
                nm = next((r["name"] for r in rows if str(r["secid"]) == c), c)
                ok.append({"code": c, "name": nm})
            else:
                missing.append(c)
    else:
        missing = codes
    return {"ok": ok, "missing": missing}


# ────────────────────────── 聚合构建 ──────────────────────────
def build_custom(user, cfg=None):
    """按用户配置聚合全部自定义市场数据。永不抛异常，失败分组返回暂无数据。"""
    cfg = cfg if isinstance(cfg, dict) else load_cfg(user)
    show = cfg.get("show") or {}
    out = {
        "ok": True,
        "fetched_at_hkt": _now_hkt(),
        "us_themes": [], "us_stocks": [],
        "jp_stocks": [], "kr_stocks": [], "ap_indices": [],
        "missing": {}, "msgs": {},
        "disclaimer": "自定义数据来自公开行情接口，仅供研究参考，不构成投资建议；行情可能存在延迟。",
    }

    # ① 美股自定义主题（等权聚合 + 宽度 + 领涨领跌）
    if show.get("us_themes", True) and cfg.get("us_themes"):
        try:
            import markets_us
            th = markets_us.build_themes(custom=cfg["us_themes"])
            # build_themes 会同时返回内置主题，此处仅保留用户自定义项
            out["us_themes"] = [t for t in th.get("themes", []) if t.get("custom")]
            if th.get("missing"):
                out["missing"]["us_themes"] = th["missing"]
        except Exception as e:      # noqa: BLE001
            out["msgs"]["us_themes"] = "暂无数据：" + str(e)

    # ② 美股个股
    if show.get("us_stocks", True) and cfg.get("us_stocks"):
        codes = [s["code"] for s in cfg["us_stocks"]]
        try:
            import markets_us
            rows, _src = markets_us.fetch_tickers(codes)
            for s in cfg["us_stocks"]:
                r = rows.get(s["code"].upper())
                # 同 validate：排除新浪对无效代码返回的脏数据（prev_close=0）
                if r and (r.get("last") or 0) > 0 and (r.get("prev_close") or 0) > 0:
                    out["us_stocks"].append({
                        "code": s["code"], "name": s.get("name") or r.get("name") or s["code"],
                        "last": r.get("last"), "pct": r.get("pct"), "chg": r.get("chg"),
                        "currency": "USD",
                    })
                else:
                    out["missing"].setdefault("us_stocks", []).append(s["code"])
        except Exception as e:      # noqa: BLE001
            out["msgs"]["us_stocks"] = "暂无数据：" + str(e)

    # ③④ 日本 / 韩国个股
    for key, market in (("jp_stocks", "jp"), ("kr_stocks", "kr")):
        if show.get(key, True) and cfg.get(key):
            codes = [s["code"] for s in cfg[key]]
            try:
                rows, miss = fetch_ap_stocks(market, codes)
                for s in cfg[key]:
                    r = rows.get((market + s["code"]).upper())
                    if r and r.get("last") is not None:
                        out[key].append({
                            "code": s["code"], "name": s.get("name") or r.get("name") or s["code"],
                            "last": r.get("last"), "pct": r.get("pct"), "chg": r.get("chg"),
                            "currency": r.get("currency"), "quote_time": r.get("quote_time"),
                        })
                    else:
                        out["missing"].setdefault(key, []).append(s["code"])
            except Exception as e:  # noqa: BLE001
                out["msgs"][key] = "暂无数据：" + str(e)

    # ⑤ 亚太指数
    if show.get("ap_indices", True) and cfg.get("ap_indices"):
        secids = [s.get("secid") or s.get("code") for s in cfg["ap_indices"]]
        try:
            rows, miss = fetch_ap_indices(secids)
            for s in cfg["ap_indices"]:
                sid = s.get("secid") or s.get("code")
                r = next((x for x in rows if x["secid"] == sid), None)
                if r:
                    out["ap_indices"].append({
                        "code": sid, "name": s.get("name") or r["name"],
                        "last": r["last"], "pct": r["pct"], "chg": r.get("chg"),
                        "currency": "点",
                    })
                else:
                    out["missing"].setdefault("ap_indices", []).append(sid)
        except Exception as e:      # noqa: BLE001
            out["msgs"]["ap_indices"] = "暂无数据：" + str(e)

    return out


# ────────────────────────── CLI 自测 ──────────────────────────
if __name__ == "__main__":
    import sys
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    print("=== validate us ===")
    print(validate("us", ["NVDA", "ZZZZ"]))
    print("=== validate jp ===")
    print(validate("jp", ["7203", "999999"]))
    print("=== validate kr ===")
    print(validate("kr", ["005930", "999999"]))
    print("=== validate ap ===")
    print(validate("ap", ["100.N225", "100.KS11"]))
    cfg = {
        "us_themes": [{"id": "t1", "cn": "我的AI组合", "stocks": ["NVDA", "AMD"]}],
        "us_stocks": [{"code": "TSLA", "name": "特斯拉"}],
        "jp_stocks": [{"code": "7203", "name": "丰田汽车"}],
        "kr_stocks": [{"code": "005930", "name": "三星电子"}],
        "ap_indices": [{"secid": "100.N225", "name": "日经225"}],
        "show": {"us_themes": True, "us_stocks": True, "jp_stocks": True,
                 "kr_stocks": True, "ap_indices": True},
    }
    d = build_custom("__selftest__", cfg)
    print("=== build_custom ===")
    for k in ("us_themes", "us_stocks", "jp_stocks", "kr_stocks", "ap_indices"):
        for it in d[k]:
            if k == "us_themes":
                print(" ", k, it["cn"], it.get("agg_pct"))
            else:
                print(" ", k, it["code"], it["name"], it["last"], it.get("pct"),
                      it.get("currency"))
    print("missing:", d["missing"], "msgs:", d["msgs"])
