"""因子归因（衡泰多因子）模块测试：真实接口 + 结构契约。

注意：需已授权（~/.workbuddy/.mfm_token 存在）。无 Token 时跳过联网断言。
"""
import os, sys
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend"))
import factor_model as fm


def test_token_present_or_skip():
    # 本环境已授权；若未授权，后续联网测试自动跳过
    assert isinstance(fm.have_token(), bool)


def test_exposure_structure():
    if not fm.have_token():
        return
    d = fm.get_exposure("600519", beg="2026-08-01", end="2026-09-10")
    assert d["ok"], d.get("reason")
    assert d["code"] == "600519"
    assert len(d["factors"]) == 10, "应有 10 个风格因子"
    for f in d["factors"]:
        assert f["label"] and "key" in f
    # 收益拆解存在且自洽
    dec = d["decomp"]
    assert dec is not None
    assert abs((dec["systematic"] + dec["specific"]) - dec["total"]) < 1e-9, "系统性+特异应等于总收益"
    assert d["source"] and d["disclaimer"]


def test_factor_returns_structure():
    if not fm.have_token():
        return
    r = fm.get_factor_returns("2026-08-01", "2026-09-10", scope="style")
    assert r["ok"], r.get("reason")
    assert len(r["cols"]) == 10, "风格因子应为 10 个"
    assert r["n"] >= 1 and len(r["series"]) == r["n"]
    assert set(r["cum"].keys()) == set(r["cols"])


def test_bad_token_graceful():
    # 错误的代码也应优雅返回（不抛异常）
    d = fm.get_exposure("", beg="2026-08-01", end="2026-09-10")
    assert d["ok"] is False and d.get("reason")
