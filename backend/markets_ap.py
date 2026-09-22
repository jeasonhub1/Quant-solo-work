# -*- coding: utf-8 -*-
"""data/ap_sectors.py — 亚太/日韩关键指数实时行情（真实数据源 · 2026-09-02 新建）

【数据合规 —— 务必遵守】
  本模块**只抓取真实行情**，不做编造、插值或用过期值冒充实时。
  取数失败时向上层返回 empty 标记，由接口层统一输出"暂无数据"占位。

【需求】
  用户要求「在日报上加日韩的实时分析，韩国指数和富时A50」。
  覆盖三类核心亚太/日韩指数：
    · 韩国综合股价指数 KOSPI      （韩国，KRX）
    · 富时中国A50 指数            （新加坡 SGX，挂钩 A 股核心资产）
    · 日经225 指数                （日本，TSE）——补全「日韩」中的「日」

【数据源】
  东方财富 push2delay 节点（主）：
    https://push2delay.eastmoney.com/api/qt/stock/get?secid=<secid>&fields=f43,f44,f45,f46,f57,f58,f60,f170
  字段比例因子 100（f43/100=真实点位，f170/100=涨跌幅%，已反推验证）。
  可用 secid：
    韩国 KOSPI   → 100.KS11
    富时中国A50  → 100.XIN9
    日经225      → 100.N225

【时间】
  统一标注 HKT（默认）+ 各市场本地时区（KST / JST / SGT），并给出盘中/休市状态。
"""
import json
import time
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

try:
    from zoneinfo import ZoneInfo
    _HKT = ZoneInfo("Asia/Hong_Kong")
    _KST = ZoneInfo("Asia/Seoul")
    _JST = ZoneInfo("Asia/Tokyo")
    _SGT = ZoneInfo("Asia/Singapore")
except Exception:            # 极端环境无 tzdata 时退回固定偏移
    _HKT = timezone(timedelta(hours=8))
    _KST = timezone(timedelta(hours=9))
    _JST = timezone(timedelta(hours=9))
    _SGT = timezone(timedelta(hours=8))

BASE = Path(__file__).resolve().parent
CACHE = BASE / ".cache"
CACHE.mkdir(parents=True, exist_ok=True)
SNAP_F = CACHE / "ap_sectors_snapshot.json"

UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                    "(KHTML, like Gecko) Chrome/120.0 Safari/537.36",
      "Referer": "https://quote.eastmoney.com/"}
SNAP_TTL = 30          # 快照缓存秒数（盘中 30s 足够，避免打爆数据源）
SCALE = 100            # 东方财富点位/涨跌幅比例因子
TIMEOUT = 10

# ── 亚太/日韩关键指数（用户指定：韩国指数 + 富时A50 + 日韩补全的日经225）──
INDICES = [
    {"secid": "100.KS11", "code": "KS11",  "cn": "韩国综合指数(KOSPI)", "en": "KOSPI",
     "region": "韩国",   "tz": _KST, "tz_name": "KST(UTC+9)",   "market": "KRX"},
    {"secid": "100.XIN9", "code": "XIN9",  "cn": "富时中国A50",        "en": "FTSE China A50",
     "region": "新加坡", "tz": _SGT, "tz_name": "SGT(UTC+8)",   "market": "SGX"},
    {"secid": "100.N225", "code": "N225",  "cn": "日经225",            "en": "Nikkei 225",
     "region": "日本",   "tz": _JST, "tz_name": "JST(UTC+9)",   "market": "TSE"},
]
SOURCE_LABEL = "东方财富（push2delay 实时行情）"
API_BASE = "https://push2delay.eastmoney.com/api/qt/stock/get"


# ────────────────────────── 基础工具 ──────────────────────────
def _get(url, retry=2):
    last = None
    for i in range(retry + 1):
        try:
            req = urllib.request.Request(url, headers=UA)
            with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
                return r.read().decode("utf-8", errors="replace")
        except Exception as e:      # noqa: BLE001 — 网络类异常统一重试
            last = e
            time.sleep(0.4 * (i + 1))
    raise last


def _f(v, default=None):
    """安全转 float：空/异常一律返回 default，绝不臆造数值。"""
    if v is None:
        return default
    try:
        return float(v)
    except Exception:
        return default


def market_phase(region, now_local):
    """按各市场本地交易时段判定盘中/休市。

    返回 (phase, phase_cn, is_live)。
    """
    wd = now_local.weekday()
    if wd >= 5:
        return "closed", "休市（周末）", False
    m = now_local.hour * 60 + now_local.minute
    if region == "韩国":                       # KRX 连续交易 09:00–15:30
        if 9 * 60 <= m < 15 * 60 + 30:
            return "live", "盘中（实时行情）", True
    elif region == "日本":                     # TSE 09:00–11:30 / 12:30–15:00（午休）
        if (9 * 60 <= m < 11 * 60 + 30) or (12 * 60 + 30 <= m < 15 * 60):
            return "live", "盘中（实时行情）", True
    elif region == "新加坡":                   # SGX A50 双时段 09:00–16:30 / 17:00–次日04:45
        if (9 * 60 <= m < 16 * 60 + 30) or (17 * 60 <= m or m < 4 * 60 + 45):
            return "live", "盘中（实时行情）", True
    return "closed", "休市（取最近收盘/盘后价）", False


# ────────────────────────── 实时快照 ──────────────────────────
def fetch_snapshot(force=False):
    """抓取全部亚太/日韩关键指数的实时快照。结果写入缓存（TTL 30s）。"""
    if not force and SNAP_F.exists():
        age = time.time() - SNAP_F.stat().st_mtime
        if age < SNAP_TTL:
            try:
                return json.loads(SNAP_F.read_text(encoding="utf-8"))
            except Exception:
                pass

    quotes = {}
    missing = []
    now_utc = datetime.now(timezone.utc)
    for meta in INDICES:
        fields = "f43,f44,f45,f46,f57,f58,f60,f170"
        url = "%s?secid=%s&fields=%s&_=%d" % (API_BASE, meta["secid"], fields, int(time.time() * 1000))
        try:
            d = json.loads(_get(url))
            f = (d.get("data") or {})
            if not f or f.get("f43") in (None, ""):
                missing.append(meta["code"])
                continue
            last = _f(f.get("f43")) / SCALE
            prev = _f(f.get("f60")) / SCALE
            pct = _f(f.get("f170")) / SCALE
            chg = _f(f.get("f171")) / SCALE if f.get("f171") not in (None, "") else None
            high = _f(f.get("f44")) / SCALE
            low = _f(f.get("f45")) / SCALE
            open_ = _f(f.get("f46")) / SCALE
            if chg is None and last is not None and prev is not None:
                chg = round(last - prev, 2)
            amp = None
            if high is not None and low is not None and prev:
                amp = round((high - low) / prev * 100, 2)
            now_local = now_utc.astimezone(meta["tz"])
            phase, phase_cn, is_live = market_phase(meta["region"], now_local)
            quotes[meta["code"]] = {
                "code": meta["code"], "cn": meta["cn"], "en": meta["en"],
                "region": meta["region"], "market": meta["market"],
                "name": (f.get("f58") or meta["cn"]),
                "last": last, "prev_close": prev, "pct": pct, "chg": chg,
                "open": open_, "high": high, "low": low, "amp": amp,
                "phase": phase, "phase_cn": phase_cn, "is_live": is_live,
                "quote_time_local": now_local.strftime("%Y-%m-%d %H:%M") + " " + meta["tz_name"],
            }
        except Exception:
            missing.append(meta["code"])

    if not quotes:
        raise RuntimeError("行情源不可用（东方财富 push2delay 节点不可达）")

    live = any(q.get("is_live") for q in quotes.values())
    snap = {
        "ok": True,
        "source": "东方财富",
        "source_detail": SOURCE_LABEL,
        "fetched_at_hkt": now_utc.astimezone(_HKT).strftime("%Y-%m-%d %H:%M:%S"),
        "fetched_at_kst": now_utc.astimezone(_KST).strftime("%Y-%m-%d %H:%M:%S"),
        "tz_hkt": "HKT(UTC+8)",
        "tz_kst": "KST(UTC+9) / JST(UTC+9) / SGT(UTC+8)",
        "is_live": live,
        "phase_cn": "亚太盘中（实时行情）" if live else "亚太休市（取最近收盘/盘后价）",
        "quotes": quotes,
        "missing": missing,
    }
    SNAP_F.write_text(json.dumps(snap, ensure_ascii=False), encoding="utf-8")
    return snap


# ────────────────────────── 组装输出 ──────────────────────────
def build(force=False):
    """组装接口输出：指数榜 + 市场状态 + 溯源信息。"""
    try:
        snap = fetch_snapshot(force=force)
    except Exception as e:
        return {
            "ok": False, "empty": True, "indices": [],
            "msg": "暂无数据：亚太/日韩指数行情未取到",
            "howto": "数据源（东方财富 push2delay）不可用或网络异常，请稍后重试；本模块不编造数据。",
            "source_detail": SOURCE_LABEL,
            "fetched_at_hkt": datetime.now(_HKT).strftime("%Y-%m-%d %H:%M:%S"),
        }

    q = snap["quotes"]
    indices = [q[c] for c in (m["code"] for m in INDICES) if c in q]
    # 按涨跌幅降序（与美股板块一致：领涨在上）
    indices.sort(key=lambda x: (x["pct"] is None, -(x["pct"] or 0)))

    up = sum(1 for x in indices if (x.get("pct") or 0) > 0)
    down = sum(1 for x in indices if (x.get("pct") or 0) < 0)
    live = sum(1 for x in indices if x.get("is_live"))

    return {
        "ok": True,
        "empty": False,
        "source": snap["source"],
        "source_detail": snap["source_detail"],
        "source_url": "https://quote.eastmoney.com/",
        "fetched_at_hkt": snap["fetched_at_hkt"],
        "fetched_at_kst": snap["fetched_at_kst"],
        "tz_hkt": snap["tz_hkt"],
        "tz_kst": snap["tz_kst"],
        "is_live": snap["is_live"],
        "phase_cn": snap["phase_cn"],
        "count": len(indices),
        "breadth": {"up": up, "down": down, "flat": len(indices) - up - down, "live": live},
        "indices": indices,
        "missing": snap["missing"],
        "disclaimer": "本页数据来自公开行情接口，仅供研究参考，不构成投资建议。",
    }


if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser(description="亚太/日韩关键指数行情")
    ap.add_argument("--snapshot", action="store_true", help="打印实时快照")
    ap.add_argument("--json", action="store_true", help="以 JSON 输出")
    a = ap.parse_args()

    d = build(force=True)
    if a.json:
        print(json.dumps(d, ensure_ascii=False, indent=2))
    elif a.snapshot:
        print("【亚太/日韩指数】%s HKT · %s · 来源：%s"
              % (d["fetched_at_hkt"], d["phase_cn"], d["source"]))
        for x in d["indices"]:
            print("%-22s %-6s %12.2f %+8.2f%%  振幅 %6.2f%%  [%s %s]"
                  % (x["cn"], x["code"], x["last"] or 0, x["pct"] or 0, x["amp"] or 0,
                     x["region"], "盘中" if x["is_live"] else "休市"))
        print("市场宽度：涨 %d / 跌 %d / 平 %d" % (d["breadth"]["up"], d["breadth"]["down"], d["breadth"]["flat"]))
    else:
        ap.print_help()
