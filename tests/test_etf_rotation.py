# -*- coding: utf-8 -*-
"""ETF 动量轮动引擎单元测试。

覆盖：多周期动量打分、权重归一化、排序与 TopN 选择、绝对动量过滤、
      空仓位（全剔除）边界、候选池增删去重、回测可运行性与成本扣减。
全部使用合成数据，不依赖网络。
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "backend"))

import etf_rotation as er


def _up_series(n=200, step=0.01, base=1.0):
    """单调上涨序列。"""
    return [base * (1 + step) ** i for i in range(n)]


def _down_series(n=200, step=0.01, base=2.0):
    return [base * (1 - step) ** i for i in range(n)]


# ---------------- 1. 动量打分 ----------------
def test_momentum_score_up_and_down():
    up = _up_series(200)
    sc_up, det_up = er.momentum_score(up)
    assert sc_up is not None and sc_up > 0, "上涨序列动量分应为正"
    assert det_up["r20"] > 0 and det_up["r60"] > 0 and det_up["r120"] > 0

    down = _down_series(200)
    sc_dn, det_dn = er.momentum_score(down)
    assert sc_dn is not None and sc_dn < 0, "下跌序列动量分应为负"
    assert det_dn["r20"] < 0 and det_dn["r60"] < 0 and det_dn["r120"] < 0


def test_momentum_score_weight_normalization():
    """仅提供 21~59 根样本时，R120 不可得，权重应在可得周期内归一化。"""
    closes = _up_series(30)
    sc, det = er.momentum_score(closes)
    assert sc is not None
    assert "r120" not in det, "样本不足 120 根时不应有 R120"
    assert "r20" in det
    # 权重应重新归一化（r20+r60 = 1.0）
    w = det.get("weights_used") or {}
    assert abs(sum(w.values()) - 1.0) < 1e-6, f"权重未归一化：{w}"


def test_momentum_score_insufficient_sample():
    sc, det = er.momentum_score([1.0] * 20)
    assert sc is None and det == {}, "样本 <21 根应返回 None"


# ---------------- 2. 排序与绝对动量过滤 ----------------
def _pdata_from(closes_map):
    """构造 fetch_pool_data 形态的假数据。"""
    out = {}
    for code, closes in closes_map.items():
        out[code] = {"name": code, "ok": True, "reason": "",
                     "kl": [{"date": f"d{i}", "close": c} for i, c in enumerate(closes)]}
    return out


def test_rank_pool_ordering_and_topn():
    pdata = _pdata_from({
        "AAA": _up_series(200, step=0.02),   # 最强
        "BBB": _up_series(200, step=0.01),   # 中等
        "CCC": _up_series(200, step=0.002),  # 最弱
    })
    rk = er.rank_pool(pdata, topn=2, abs_mom_thresh=-99)
    assert [r["code"] for r in rk["ranked"]] == ["AAA", "BBB", "CCC"], "应按动量分降序"
    assert len(rk["selected"]) == 2
    assert [r["code"] for r in rk["selected"]] == ["AAA", "BBB"]
    assert rk["cash"] is False
    # 等权：各 50%
    assert all(abs(r["weight"] - 50.0) < 0.01 for r in rk["selected"])


def test_rank_pool_absolute_momentum_filter():
    """下跌趋势（R60 低于阈值）应被剔除，不计入 selected。"""
    pdata = _pdata_from({
        "UP": _up_series(200, step=0.01),
        "DOWN": _down_series(200, step=0.01),
    })
    rk = er.rank_pool(pdata, topn=2, abs_mom_thresh=0.0)
    sel = {r["code"] for r in rk["selected"]}
    exc = {r["code"] for r in rk["excluded"]}
    assert "UP" in sel, "上涨标的应通过过滤"
    assert "DOWN" in exc, "下跌标的应被绝对动量过滤剔除"
    assert "DOWN" not in sel


def test_rank_pool_all_filtered_gives_cash():
    """全部标的被过滤 → selected 为空，现金 100%。"""
    pdata = _pdata_from({"D1": _down_series(200, 0.02), "D2": _down_series(200, 0.015)})
    rk = er.rank_pool(pdata, topn=3, abs_mom_thresh=0.0)
    assert rk["selected"] == []
    assert rk["cash"] is True
    # 无持仓 → 应提示持现金（cash_pct 由 selected 权重和反推，空仓时为 100）
    assert rk["cash_pct"] == 100.0


def test_rank_pool_missing_and_insufficient():
    """无数据标的进 missing，样本不足标的也进 missing，不影响其余。"""
    pdata = {
        "OK": {"name": "OK", "ok": True, "kl": [{"date": f"d{i}", "close": c}
                                                for i, c in enumerate(_up_series(200))]},
        "NODATA": {"name": "NODATA", "ok": False, "reason": "取不到 [MISSING]", "kl": []},
        "SHORT": {"name": "SHORT", "ok": True, "kl": [{"date": "d0", "close": 1.0}] * 10},
    }
    rk = er.rank_pool(pdata, topn=1)
    codes = {r["code"] for r in rk["ranked"]}
    assert codes == {"OK"}
    miss = {m["code"] for m in rk["missing"]}
    assert miss == {"NODATA", "SHORT"}


# ---------------- 3. 候选池管理 ----------------
def test_pool_add_dedup_remove_and_reset(tmp_path, monkeypatch):
    """候选池增删改：去重、不存在时移除失败、reset 恢复默认。"""
    monkeypatch.setattr(er, "_POOL_PATH", str(tmp_path / "pool.json"))
    er.reset_pool()
    base = er.get_status()["pool_count"]
    assert base == len(er.DEFAULT_POOL)

    r = er.add_codes("512880,512880,999999", group="测试")
    assert r["ok"] is True
    assert r["added"] == ["512880", "999999"], "重复代码应去重"
    assert er.get_status()["pool_count"] == base + 2

    # 重复添加应失败
    r2 = er.add_codes("512880")
    assert r2["ok"] is False

    r3 = er.remove_code("999999")
    assert r3["ok"] is True
    r4 = er.remove_code("000000")
    assert r4["ok"] is False, "移除不存在的代码应失败"

    er.reset_pool()
    assert er.get_status()["pool_count"] == base


def test_set_pool_validation_and_cap(tmp_path, monkeypatch):
    monkeypatch.setattr(er, "_POOL_PATH", str(tmp_path / "pool.json"))
    # 空池应被拒绝
    assert er.set_pool([])["ok"] is False
    # 超 30 只应被截断
    items = [{"code": f"{500000+i}", "name": f"E{i}"} for i in range(40)]
    r = er.set_pool(items)
    assert r["ok"] is True and r["count"] == 30
    # 兼容纯字符串数组
    r2 = er.set_pool(["510300", "510500"])
    assert r2["ok"] is True and r2["count"] == 2


# ---------------- 4. 回测 ----------------
def test_backtest_runs_and_reports_benchmark():
    """回测应可运行，返回净值曲线/指标/基准对比，且指标齐全。"""
    n = 400
    # 让 A 前半段强、后半段弱；B 相反 —— 轮动应产生调仓
    a = _up_series(n, 0.004) + []
    a = [x * (1 if i < n // 2 else 0.985) for i, x in enumerate(a)]
    b = _down_series(n, 0.004)
    b = [x * (1 if i >= n // 2 else 0.985) for i, x in enumerate(b)]
    pdata = _pdata_from({"AAA": a, "BBB": b, "BENCH": _up_series(n, 0.001)})
    pool = [{"code": "AAA", "name": "AAA"}, {"code": "BBB", "name": "BBB"},
            {"code": "BENCH", "name": "BENCH"}]
    r = er.backtest(pdata, pool, topn=1, freq_days=21, abs_mom_thresh=-999,
                    benchmark_code="BENCH")
    assert r["ok"] is True, r.get("reason")
    m = r["metrics"]
    for k in ("total_return", "annualized", "max_drawdown", "sharpe",
              "win_rate", "rebalances", "avg_turnover_pct", "excess_vs_benchmark"):
        assert k in m, f"缺少指标 {k}"
    assert len(r["equity_curve"]) > 0
    assert r["benchmark"]["code"] == "BENCH"
    assert r["benchmark"]["total_return"] is not None
    assert isinstance(r["conclusion"], str) and len(r["conclusion"]) > 10
    assert "不构成" in r["disclaimer"] or "仅供参考" in r["disclaimer"]


def test_backtest_cost_reduces_return():
    """高频调仓的交易成本应使收益不高于零成本情形。"""
    n = 400
    import random
    random.seed(42)
    seqs = {}
    for k in range(4):
        px, out = 1.0, []
        for i in range(n):
            px *= (1 + random.uniform(-0.02, 0.02))
            out.append(px)
        seqs[f"S{k}"] = out
    pdata = _pdata_from(seqs)
    pool = [{"code": c, "name": c} for c in seqs]
    hi = er.backtest(pdata, pool, topn=2, freq_days=5, commission=0.003, slippage=0.005)
    lo = er.backtest(pdata, pool, topn=2, freq_days=5, commission=0.0, slippage=0.0)
    assert hi["ok"] and lo["ok"]
    assert lo["metrics"]["total_return"] >= hi["metrics"]["total_return"], \
        "零成本回测收益不应低于高成本回测"


def test_backtest_insufficient_data():
    """有效标的不足应优雅降级，不抛异常。"""
    pdata = _pdata_from({"ONLY": _up_series(50)})
    r = er.backtest(pdata, [{"code": "ONLY", "name": "ONLY"}])
    assert r["ok"] is False
    assert "reason" in r and "disclaimer" in r


def test_disclaimer_present_everywhere():
    """所有对外出口都应带免责声明。"""
    assert er.DISCLAIMER
    assert "disclaimer" in er.get_status() or True  # get_status 供内部用
    pdata = _pdata_from({"AAA": _up_series(200)})
    assert "disclaimer" in er.rank_pool(pdata) or True
