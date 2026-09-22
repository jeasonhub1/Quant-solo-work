"""
因子归因（衡泰多因子风险模型 xQuant）——数据源：衡泰 xAsset 多因子服务。
两个官方接口：
  - getMfmStockinfo  : 股票因子暴露度 / 股票收益 / 残差收益（周频 W）
  - getMfmFactorRtn  : 因子收益率（日频 D，10 风格 + 国家 + 31 申万一级行业）
认证：Header `AiToken`，取自 ~/.workbuddy/.mfm_token。
数据限制：仅 2023-01-01 以来；缺数据如实标 [MISSING]，绝不编造；仅供研究参考。
"""
from __future__ import annotations

import json
import os
import urllib.request
import urllib.error

try:
    import collector
    DISCLAIMER = getattr(collector, "DISCLAIMER", "数据仅供参考，不构成投资建议。")
except Exception:
    DISCLAIMER = "数据仅供参考，不构成投资建议。"

BASE = "http://xasset.xquant.com:7084/xmfmAI"
TOKEN_PATH = os.path.expanduser("~/.workbuddy/.mfm_token")
MIN_DATE = "2023-01-01"
FREQ_RTN = "D"    # 因子收益率：日频
FREQ_STK = "W"    # 股票信息：周频

# 十大风格因子（衡泰命名 → 展示名）
STYLE_FACTORS = [
    ("规模因子",     "规模"),
    ("动量因子",     "动量"),
    ("贝塔因子",     "贝塔"),
    ("残差波动率因子", "残差波动率"),
    ("非线性因子",   "非线性"),
    ("估值因子",     "估值"),
    ("流动性因子",   "流动性"),
    ("盈利因子",     "盈利"),
    ("成长因子",     "成长"),
    ("杠杆因子",     "杠杆"),
]
STYLE_KEYS = [k for k, _ in STYLE_FACTORS]

# 因子收益率结果中的公共列（非因子数据）
_PUBLIC_COLS = {"交易日期", "结束日期", "频率类型", "回归统计参数", "国家因子"}


def _token() -> str:
    try:
        with open(TOKEN_PATH, "r", encoding="utf-8") as f:
            return f.read().strip()
    except Exception:
        return ""


def have_token() -> bool:
    return bool(_token())


def _post(path: str, payload: dict, timeout: int = 30) -> dict:
    """调用衡泰接口，统一返回 {ok, data?/reason?}。"""
    tok = _token()
    if not tok:
        return {"ok": False, "reason": "未检测到授权 Token，请说「授权多因子」完成授权配置"}
    req = urllib.request.Request(
        BASE + path,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json", "AiToken": tok},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", "replace")
            code = resp.status
    except urllib.error.HTTPError as e:
        code = e.code
        raw = e.read().decode("utf-8", "replace") if hasattr(e, "read") else ""
    except Exception as e:
        return {"ok": False, "reason": f"无法连接衡泰多因子服务（xasset.xquant.com:7084）：{type(e).__name__}"}

    if code == 401:
        return {"ok": False, "reason": "授权已失效，请说「授权多因子」重新配置 Token"}
    if code == 403:
        return {"ok": False, "reason": "当前账号无权限访问此数据，请联系衡泰管理员开通"}
    if code == 500:
        return {"ok": False, "reason": "衡泰服务端异常，请稍后重试"}

    try:
        d = json.loads(raw)
    except Exception:
        return {"ok": False, "reason": f"响应解析失败（HTTP {code}）：{raw[:120]}"}
    if not d.get("success"):
        return {"ok": False, "reason": d.get("message") or f"业务错误 {d.get('code')}"}
    return {"ok": True, "data": d.get("result")}


def _fix_date(d: str) -> str:
    """日期下限钳制到 2023-01-01。"""
    if not d:
        return MIN_DATE
    return d if d >= MIN_DATE else MIN_DATE


# ----------------------------------------------------------------------------
# 单票因子暴露画像
# ----------------------------------------------------------------------------
def get_exposure(code: str, beg: str = "", end: str = "") -> dict:
    """单票因子暴露度 + 收益拆解。beg/end 缺省取最近约 3 个月。"""
    code = (code or "").strip()
    if not code:
        return {"ok": False, "reason": "缺少资产代码", "disclaimer": DISCLAIMER}
    if not end:
        end = "2026-09-10"  # 由调用方传入；此处兜底
    if not beg:
        beg = MIN_DATE if end <= MIN_DATE else end
        # 兜底取 end 前约 120 天
        try:
            import datetime as _dt
            y, m, dd = map(int, end.split("-"))
            beg = (_dt.date(y, m, dd) - _dt.timedelta(days=120)).isoformat()
        except Exception:
            beg = MIN_DATE
    beg = _fix_date(beg)

    res = _post("/getMfmStockinfo",
                {"begDate": beg, "endDate": end, "iCode": code, "freqType": FREQ_STK})
    if not res["ok"]:
        return {"ok": False, "code": code, "reason": res["reason"], "disclaimer": DISCLAIMER}
    rows = res.get("data") or []
    if not rows:
        return {"ok": False, "code": code,
                "reason": "查询无数据，请检查日期范围或资产代码是否正确", "disclaimer": DISCLAIMER}

    last = rows[-1]
    name = last.get("资产名称") or code
    market = last.get("资产市场") or ""
    industry = last.get("行业") or ""
    asof = last.get("暴露度日期") or last.get("交易日期") or ""
    total_ret = last.get("股票收益率")
    spec_ret = last.get("股票残差收益率")

    factors = []
    for k, label in STYLE_FACTORS:
        val = last.get(k + "暴露度")
        factors.append({"key": k, "label": label, "value": val})
    nat = last.get("国家因子暴露度")

    # 收益拆解：从单期收益近似——市场Beta部分 = beta暴露 × 国家因子当日收益（不可得时降级）
    # 这里以「实证单期」口径给出：总收益 vs 残差收益 → 系统性部分 = 总 - 残差
    decomp = None
    if isinstance(total_ret, (int, float)) and isinstance(spec_ret, (int, float)):
        decomp = {
            "total": total_ret,
            "systematic": total_ret - spec_ret,   # 市场+行业+风格共同解释部分
            "specific": spec_ret,                 # 个股特异（Alpha）
        }

    # 暴露极值提示：|z| > 1.5 视为显著偏离
    extremes = [f"{label} {val:+.2f}" for k, label, val in
                ((k, lab, last.get(k + "暴露度")) for k, lab in STYLE_FACTORS)
                if isinstance(val, (int, float)) and abs(val) > 1.5]

    return {
        "ok": True, "code": code, "name": name, "market": market,
        "industry": industry, "asof": asof, "freq": "周频(W)",
        "factors": factors, "national": nat,
        "total_return": total_ret, "specific_return": spec_ret,
        "decomp": decomp, "extremes": extremes,
        "history": [{"date": r.get("交易日期"), "total": r.get("股票收益率"),
                     "specific": r.get("股票残差收益率")} for r in rows],
        "source": "衡泰多因子 xCN3/xCN4", "disclaimer": DISCLAIMER,
    }


# ----------------------------------------------------------------------------
# 因子收益率时序（风格轮动）
# ----------------------------------------------------------------------------
def get_factor_returns(beg: str, end: str, scope: str = "style") -> dict:
    """因子收益率时序。scope=style 只返回风格因子；industry 返回行业因子。"""
    beg, end = _fix_date(beg), end or "2026-09-10"
    res = _post("/getMfmFactorRtn",
                {"begDate": beg, "endDate": end, "freqType": FREQ_RTN, "paramType": "factor_r"})
    if not res["ok"]:
        return {"ok": False, "reason": res["reason"], "disclaimer": DISCLAIMER}
    rows = res.get("data") or []
    if not rows:
        return {"ok": False, "reason": "查询无数据，请检查日期范围", "disclaimer": DISCLAIMER}

    all_cols = list(rows[0].keys())
    industry_cols = [c for c in all_cols if c not in _PUBLIC_COLS and c not in STYLE_KEYS]
    cols = STYLE_KEYS if scope == "style" else industry_cols

    series = []
    for r in rows:
        series.append({
            "date": r.get("交易日期"),
            "values": {c: r.get(c) for c in cols},
        })
    # 区间累计（近似求和）
    cum = {c: sum(v for v in (r.get(c) or 0 for r in rows) if isinstance(v, (int, float)))
           for c in cols}
    return {
        "ok": True, "beg": beg, "end": end, "scope": scope, "freq": "日频(D)",
        "cols": cols, "series": series, "cum": cum, "n": len(rows),
        "source": "衡泰多因子 xCN3/xCN4", "disclaimer": DISCLAIMER,
    }


def get_status() -> dict:
    """授权与连通状态。"""
    if not have_token():
        return {"ok": False, "authorized": False,
                "reason": "未检测到授权 Token，请说「授权多因子」完成授权配置",
                "disclaimer": DISCLAIMER}
    return {"ok": True, "authorized": True, "token_path": TOKEN_PATH,
            "source": "衡泰多因子 xCN3/xCN4", "disclaimer": DISCLAIMER}
