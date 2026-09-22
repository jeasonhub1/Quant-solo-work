"""模块 D（多 Agent 投研）Augur 式增强测试：四流派 / 多空分布 / 五维雷达 / 多空辩论 / 自选股。"""
import os, tempfile, json
import research_agents as ra
import research_watchlist as wl


def test_analyze_schools_and_distribution():
    d = ra.analyze("600519")
    assert d["ok"] is True
    # 每个角色都带 school，且属于四大流派之一
    schools = {v["school"] for v in d["roles"]}
    assert schools <= set(ra.SCHOOLS)
    assert len(d["roles"]) == 7
    # 多空分布计数之和等于角色数
    dist = d["distribution"]
    assert dist["bull"] + dist["neutral"] + dist["bear"] == 7
    # 共识标签为已知枚举之一
    assert d["consensus"] in ("高度一致看多", "高度一致看空", "多空分歧明显",
                              "偏多（无明确看空）", "偏空（无明确看空）", "普遍观望", "无可用观点")
    # 雷达 5 维均为 float（可被 JSON 序列化）
    radar = d["radar"]
    assert set(radar.keys()) == set(ra.RADAR_DIMS)
    for v in radar.values():
        assert v is None or isinstance(v, float)
    json.dumps(radar)  # 必须可序列化
    # 辩论结构
    assert "bull" in d["debate"] and "bear" in d["debate"]


def test_watchlist_crud_on_tempfile():
    tmp = tempfile.mktemp(suffix=".json")
    orig = wl._PATH
    wl._PATH = tmp
    try:
        assert wl.add_code("600519")["ok"] is True
        assert wl.add_code("600519")["ok"] is True          # 去重
        assert wl.get_codes() == ["600519"]
        r = wl.refresh_all()
        assert r["ok"] is True
        assert "600519" in r["results"]
        assert wl.remove_code("600519")["ok"] is True
        assert wl.get_codes() == []
    finally:
        wl._PATH = orig
        if os.path.exists(tmp):
            os.remove(tmp)
