"""模块 D 增强：每个角色的分析思路(logic) + 整体研判(overview) + 方法论(method)。"""
import os, sys
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend"))
import research_agents as ra


def test_each_role_has_logic():
    d = ra.analyze("600519")
    assert d["ok"], "analyze 应返回 ok"
    assert len(d["roles"]) == 7, "应有 7 个角色"
    for v in d["roles"]:
        assert isinstance(v.get("logic"), str) and len(v["logic"]) > 20, \
            f"{v['role']} 应给出分析思路(logic)"
        assert "分析思路" in v["logic"], "logic 应以『分析思路』开头"


def test_overview_and_method_present():
    d = ra.analyze("600519")
    ov = d["overview"]
    assert isinstance(ov, str) and len(ov) > 50, "overview 应为非空叙述"
    assert "综合裁决" in ov and "分歧点" in ov or "一致性" in ov, \
        "overview 应含综合裁决与分歧/共识提示"
    mt = d["method"]
    assert "投资委员会" in mt and "流派" in mt, "method 应说明委员会与流派权重"


def test_overview_school_summary_has_all_four():
    d = ra.analyze("600519")
    for s in ra.SCHOOLS:
        assert s in d["overview"], f"overview 应逐一点评四流派，缺：{s}"
