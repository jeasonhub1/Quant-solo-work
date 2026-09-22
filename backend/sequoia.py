# -*- coding: utf-8 -*-
"""Sequoia-X 形态选股策略引擎（本地复刻 · 真实日K · 无 mock）

源项目：https://github.com/sngyai/Sequoia-X
    A 股量化选股系统 V2，内置 6 个技术形态策略，基于 baostock 后复权日K，
    收盘后自动扫描并推送飞书。

本模块在**本工作台自己的数据底座**（新浪/腾讯日K，collector.get_long_kline）
上复刻这 6 个策略的判定逻辑。与原项目的差异必须如实披露：

| 维度         | Sequoia-X 原版              | 本模块（工作台）                |
|--------------|-----------------------------|---------------------------------|
| 数据源       | baostock 后复权日K          | 新浪/腾讯 日K（未复权）         |
| 扫描范围     | 全市场 ~5200 只             | **自选 + 持仓**（沙箱内东财全市场列表不可达） |
| RPS 基准     | 全市场排名百分位            | **池内排名百分位**（非全市场）  |
| 推送         | 飞书 Webhook                | 页面展示                        |

据此，本模块**不做「全市场选股」的表述**：任何 RPS、排名类指标都明确标注
为「池内相对值」，避免用局部样本冒充全市场结论。

数据约定（与全局硬约定一致）：
  · 涨红跌绿，金额 ¥，百分比 2 位小数；
  · 数据不足（如上市不足 60 日、K 线拉取失败）→ 标注 MISSING 并跳过，绝不填充估算值；
  · 所有输出为「技术形态命中」，不是买卖建议，必须带免责声明。
"""
from __future__ import annotations

import time
from typing import Dict, List, Optional

MISSING = "[数据不足]"

# ---------------------------------------------------------------- 策略元数据
# 每个策略的判定口径全部显式列出，前端原样展示 —— 用户有权知道「凭什么命中」
STRATEGIES: List[Dict] = [
    {
        "key": "turtle",
        "name": "TurtleTrade",
        "cn": "海龟突破",
        "desc": "20 日新高 + 成交额过亿 + 阳线防诱多",
        "rules": [
            "今日收盘价创 20 日新高（不含今日的前 20 日内最高价被突破）",
            "今日成交额 ≥ 1 亿元（过滤流动性差的冷门股）",
            "今日收阳（收盘 > 开盘），防止冲高回落的诱多",
        ],
    },
    {
        "key": "ma_volume",
        "name": "MaVolume",
        "cn": "均线放量突破",
        "desc": "上穿 MA20 且成交量显著放大",
        "rules": [
            "昨日收盘 ≤ MA20，今日收盘 > MA20（刚刚站上 20 日线）",
            "今日成交量 ≥ 过去 5 日均量的 1.5 倍",
            "MA20 向上（今日 MA20 > 5 日前 MA20），确认中期趋势不向下",
        ],
    },
    {
        "key": "high_tight_flag",
        "name": "HighTightFlag",
        "cn": "高而窄旗形",
        "desc": "前期急涨后窄幅整理，再突破",
        "rules": [
            "过去 20 日累计涨幅 ≥ 20%（先有一波像样的拉升）",
            "最近 5 日振幅（最高/最低 − 1）≤ 12%（整理够窄）",
            "今日收盘价突破最近 5 日最高价（整理结束、向上选择方向）",
        ],
    },
    {
        "key": "limit_up_shakeout",
        "name": "LimitUpShakeout",
        "cn": "涨停洗盘回踩",
        "desc": "涨停后回踩不破，再度走强",
        "rules": [
            "过去 15 日内出现过涨停（涨幅 ≥ 9.8%，创业板/科创板 ≥ 19.5%）",
            "涨停后最低价未跌破「涨停日最低价」（洗盘未破位）",
            "今日涨幅 > 0 且收盘价 > 涨停日收盘价（重新走强）",
        ],
    },
    {
        "key": "uptrend_limit_down",
        "name": "UptrendLimitDown",
        "cn": "上升趋势跌停反包",
        "desc": "上升趋势中遭遇跌停，次日阳线收复",
        "rules": [
            "今日之前处于上升趋势（MA20 > MA60 且 MA20 向上）",
            "最近 3 日内出现过跌停（跌幅 ≤ −9.8%，创业板/科创板 ≤ −19.5%）",
            "今日收阳且收盘价 > 跌停日收盘价（完成反包）",
        ],
    },
    {
        "key": "rps_breakout",
        "name": "RpsBreakout",
        "cn": "RPS 相对强度突破",
        "desc": "欧奈尔 RPS 强势股突破新高",
        "rules": [
            "RPS60（池内 60 日涨幅排名百分位）≥ 87（欧奈尔强势股门槛）",
            "今日收盘价创 20 日新高",
            "⚠ RPS 为**扫描池内**排名，非全市场排名（沙箱无全市场列表源）",
        ],
    },
]

_CACHE: Dict[str, tuple] = {}
_TTL = 600  # 收盘后日K 不再变化，10 分钟足够


# ---------------------------------------------------------------- 工具
def _f(x):
    try:
        if x is None or x == "":
            return None
        return float(x)
    except Exception:
        return None


def _limit_threshold(code: str) -> float:
    """涨跌停阈值：创业板(30x)/科创板(688)为 20%，其余 10%。

    用 9.8 / 19.5 而非整数，兼容价格取整导致的实际涨幅偏差。
    """
    c = (code or "").lower().replace("sh", "").replace("sz", "")
    if c.startswith(("30", "688")):
        return 19.5
    return 9.8


def _ma(vals: List[float], n: int) -> Optional[float]:
    if len(vals) < n:
        return None
    return sum(vals[-n:]) / n


def _prepare(kline: List[Dict]) -> Optional[Dict]:
    """把原始 K 线整理成向量计算所需的序列；数据不足返回 None。"""
    if not kline or len(kline) < 61:
        return None
    try:
        d = {
            "date": [x.get("date") for x in kline],
            "open": [_f(x.get("open")) for x in kline],
            "high": [_f(x.get("high")) for x in kline],
            "low": [_f(x.get("low")) for x in kline],
            "close": [_f(x.get("close")) for x in kline],
            "vol": [_f(x.get("vol")) for x in kline],
        }
    except Exception:
        return None
    if any(v is None for v in d["close"][-61:]) or any(v is None for v in d["open"][-61:]):
        return None
    closes = d["close"]
    # 涨跌幅 / 成交额（vol 为手数，× 均价近似成交额；新浪日K vol 单位是手）
    d["pct"] = [None] + [
        (closes[i] / closes[i - 1] - 1) * 100 if closes[i - 1] else None
        for i in range(1, len(closes))
    ]
    # 成交额：新浪日K 的 volume 单位为「股」（非手），实测与实时接口 amount 吻合
    # （茅台 2026-09-09：3,222,611 股 × 1290.88 = 41.6 亿，实时接口 41.68 亿）。
    # 早期版本误按「手」×100，导致成交额被放大 100 倍（出现千亿级荒谬值）。
    d["amount"] = [
        (d["vol"][i] * closes[i]) if (d["vol"][i] is not None and closes[i]) else None
        for i in range(len(closes))
    ]
    return d


# ---------------------------------------------------------------- 六个策略
def _turtle(d: Dict) -> Optional[Dict]:
    """海龟突破：20 日新高 + 成交额过亿 + 阳线。"""
    c, hi = d["close"], d["high"]
    if len(c) < 21:
        return None
    today, prev20_high = c[-1], max(hi[-21:-1])
    if today <= prev20_high:
        return None
    amt = d["amount"][-1]
    if amt is None or amt < 1e8:
        return None
    if not (c[-1] > d["open"][-1]):
        return None
    return {
        "detail": "收盘 %.2f 突破 20 日高点 %.2f，成交额 %.2f 亿，收阳" %
                  (today, prev20_high, amt / 1e8),
        "metrics": {"20日高点": round(prev20_high, 2), "成交额(亿)": round(amt / 1e8, 2)},
    }


def _ma_volume(d: Dict) -> Optional[Dict]:
    """均线放量突破：上穿 MA20 + 量能 1.5 倍 + MA20 向上。"""
    c, v = d["close"], d["vol"]
    if len(c) < 26:
        return None
    ma20_t = _ma(c, 20)
    ma20_y = _ma(c[:-1], 20)
    ma20_5ago = _ma(c[:-5], 20)
    if None in (ma20_t, ma20_y, ma20_5ago):
        return None
    if not (c[-2] <= ma20_y and c[-1] > ma20_t):
        return None
    v5 = _ma(v[-6:-1], 5)
    if v5 is None or v5 <= 0 or (v[-1] or 0) < v5 * 1.5:
        return None
    if not (ma20_t > ma20_5ago):
        return None
    return {
        "detail": "站上 MA20（%.2f），量能 %.2f 倍 5 日均量，MA20 向上" %
                  (ma20_t, (v[-1] or 0) / v5),
        "metrics": {"MA20": round(ma20_t, 2), "量比(5日)": round((v[-1] or 0) / v5, 2)},
    }


def _high_tight_flag(d: Dict) -> Optional[Dict]:
    """高而窄旗形：20 日涨幅 ≥20% + 近 5 日振幅 ≤12% + 突破 5 日高点。"""
    c, hi, lo = d["close"], d["high"], d["low"]
    if len(c) < 26:
        return None
    gain20 = (c[-1] / c[-21] - 1) * 100 if c[-21] else None
    if gain20 is None or gain20 < 20:
        return None
    h5, l5 = max(hi[-5:]), min(lo[-5:])
    if not l5 or (h5 / l5 - 1) * 100 > 12:
        return None
    if c[-1] <= max(hi[-6:-1]):
        return None
    return {
        "detail": "20 日涨 %.1f%%，近 5 日振幅仅 %.1f%%，今日突破 5 日高点 %.2f" %
                  (gain20, (h5 / l5 - 1) * 100, h5),
        "metrics": {"20日涨幅(%)": round(gain20, 2), "5日振幅(%)": round((h5 / l5 - 1) * 100, 2)},
    }


def _limit_up_shakeout(d: Dict, thr: float = 9.8) -> Optional[Dict]:
    """涨停洗盘回踩：15 日内涨停 + 回踩不破涨停日最低 + 今日重新走强。

    :param thr: 涨停阈值（创业板/科创板 19.5，其余 9.8）
    """
    c, lo, pct = d["close"], d["low"], d["pct"]
    if len(c) < 17:
        return None
    idx = None
    for i in range(len(c) - 15, len(c) - 1):
        if pct[i] is not None and pct[i] >= thr:
            idx = i
            break
    if idx is None:
        return None
    lu_low, lu_close = lo[idx], c[idx]
    after_lows = [lo[j] for j in range(idx + 1, len(c)) if lo[j] is not None]
    if after_lows and min(after_lows) < lu_low:
        return None
    if not (pct[-1] is not None and pct[-1] > 0 and c[-1] > lu_close):
        return None
    return {
        "detail": "%s 涨停后回踩未破 %.2f，今日收 %.2f（涨 %.2f%%）重新走强" %
                  (d["date"][idx], lu_low, c[-1], pct[-1]),
        "metrics": {"涨停日": d["date"][idx], "涨停日最低": round(lu_low, 2)},
    }


def _uptrend_limit_down(d: Dict, thr: float = 9.8) -> Optional[Dict]:
    """上升趋势跌停反包：MA20>MA60 且向上 + 3 日内跌停 + 今日阳线反包。

    :param thr: 跌停阈值（创业板/科创板 19.5，其余 9.8）
    """
    c, pct = d["close"], d["pct"]
    if len(c) < 66:
        return None
    ma20, ma60 = _ma(c, 20), _ma(c, 60)
    ma20_5ago = _ma(c[:-5], 20)
    if None in (ma20, ma60, ma20_5ago):
        return None
    if not (ma20 > ma60 and ma20 > ma20_5ago):
        return None
    idx = None
    for i in range(len(c) - 3, len(c)):
        if pct[i] is not None and pct[i] <= -thr:
            idx = i
            break
    if idx is None:
        return None
    if not (c[-1] > d["open"][-1] and c[-1] > c[idx]):
        return None
    return {
        "detail": "MA20(%.2f)>MA60(%.2f) 且向上，%s 跌停后今日收 %.2f 完成反包" %
                  (ma20, ma60, d["date"][idx], c[-1]),
        "metrics": {"MA20": round(ma20, 2), "MA60": round(ma60, 2), "跌停日": d["date"][idx]},
    }


def _rps_breakout(d: Dict, rps: Optional[float]) -> Optional[Dict]:
    """RPS 突破：池内 RPS60 ≥ 87 + 20 日新高。"""
    if rps is None or rps < 87:
        return None
    c, hi = d["close"], d["high"]
    if len(c) < 21:
        return None
    if c[-1] <= max(hi[-21:-1]):
        return None
    return {
        "detail": "池内 RPS60 = %.0f（≥87），且收盘 %.2f 创 20 日新高" % (rps, c[-1]),
        "metrics": {"RPS60(池内)": round(rps, 1)},
    }


_DISPATCH = {
    "turtle": _turtle,
    "ma_volume": _ma_volume,
    "high_tight_flag": _high_tight_flag,
    "limit_up_shakeout": _limit_up_shakeout,
    "uptrend_limit_down": _uptrend_limit_down,
}


# ---------------------------------------------------------------- 主扫描
def scan(codes: List[str], kline_getter, force: bool = False) -> Dict:
    """对给定代码池跑全部 6 个策略。

    :param codes: 代码列表（sh/sz 前缀或裸代码）
    :param kline_getter: fn(code) -> List[Dict]，由调用方注入（便于测试与换数据源）
    :param force: True 时忽略 TTL 缓存，强制重新扫描
    :return: {ok, scanned, hits, missing, strategies, disclaimer, ...}
    """
    key = ",".join(sorted(codes or []))
    now = time.time()
    if not force and key in _CACHE and now - _CACHE[key][0] < _TTL:
        return _CACHE[key][1]

    prepared: Dict[str, Dict] = {}
    missing: List[Dict] = []
    for c in (codes or []):
        try:
            kl = kline_getter(c)
        except Exception:
            kl = None
        p = _prepare(kl or [])
        if p:
            prepared[c] = p
        else:
            missing.append({"code": c, "reason": "日K 不足 61 根或拉取失败"})

    # RPS60：池内 60 日涨幅排名百分位（明确非全市场）
    rps_map: Dict[str, Optional[float]] = {}
    gains = {}
    for c, d in prepared.items():
        cl = d["close"]
        if len(cl) >= 61 and cl[-61]:
            gains[c] = (cl[-1] / cl[-61] - 1) * 100
    n = len(gains)
    if n >= 2:
        ordered = sorted(gains.items(), key=lambda kv: kv[1])
        for rank, (c, _) in enumerate(ordered):
            rps_map[c] = round(rank / (n - 1) * 100, 1) if n > 1 else 100.0
    else:
        for c in prepared:
            rps_map[c] = None

    hits: List[Dict] = []
    for c, d in prepared.items():
        # 涨跌停阈值随板块（创业板 30x / 科创板 688 为 20%）调整
        thr = _limit_threshold(c)
        for s in STRATEGIES:
            k = s["key"]
            try:
                if k == "rps_breakout":
                    r = _rps_breakout(d, rps_map.get(c))
                elif k in ("limit_up_shakeout", "uptrend_limit_down"):
                    r = _DISPATCH[k](d, thr)
                else:
                    r = _DISPATCH[k](d)
            except Exception:
                r = None
            if not r:
                continue
            pct = d["pct"][-1]
            hits.append({
                "code": c,
                "strategy": s["name"],
                "strategy_cn": s["cn"],
                "strategy_key": k,
                "detail": r["detail"],
                "metrics": r["metrics"],
                "close": round(d["close"][-1], 2),
                "pct": round(pct, 2) if pct is not None else None,
                "rps60": rps_map.get(c),
                "as_of": d["date"][-1],
            })

    # 同一只股票命中多策略时，按策略在 STRATEGIES 中的顺序稳定排序
    order = {s["key"]: i for i, s in enumerate(STRATEGIES)}
    hits.sort(key=lambda x: (x["code"], order.get(x["strategy_key"], 99)))

    out = {
        "ok": True,
        "scanned": len(prepared),
        "total_input": len(codes or []),
        "hits": hits,
        "missing": missing,
        "strategies": STRATEGIES,
        "rps_note": "RPS60 为扫描池内排名百分位（池子仅 %d 只有效样本），非全市场排名。" % n,
        "source": "新浪/腾讯 日K（未复权）· 策略逻辑复刻自 github.com/sngyai/Sequoia-X",
        "caveats": [
            "扫描范围为「自选 + 持仓」，非全市场 5200 只 —— 沙箱内东财全市场列表接口不可达。",
            "本工作台日K 未复权，与 Sequoia-X 的后复权口径存在差异，除权日附近可能有偏差。",
            "技术形态仅描述价格/成交行为，不代表基本面判断。",
        ],
        "disclaimer": "本页仅为技术形态扫描结果，仅供参考，不构成投资建议。",
        "ts": int(now),
    }
    if hits:
        _CACHE[key] = (now, out)
    return out
