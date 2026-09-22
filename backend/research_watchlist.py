"""
研究自选股（Augur 式 watchlist）：
- 自选股列表存本地 JSON（research_watchlist.json），支持增删与查询；
- refresh_all() 对每只自选股重跑 research_agents.analyze，缓存评级/共识/时间；
- 后台调度线程按间隔重算，并在已配置推送的用户上发送汇总（复用 pusher.send）。
纯数据驱动，无 LLM 依赖；推送失败不影响数据更新。
"""
from __future__ import annotations
import os, json, threading, time

try:
    import research_agents
    import pusher
except Exception as e:  # 独立运行/测试时允许缺失
    research_agents = None
    pusher = None
    _IMPORT_ERR = e

_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "research_watchlist.json")
INTERVAL_SEC = int(os.environ.get("RESEARCH_WL_INTERVAL_SEC", "1800"))  # 默认 30 分钟
PUSH_USER = os.environ.get("RESEARCH_WL_PUSH_USER", "alice")            # 默认推送目标用户
_lock = threading.Lock()
_started = False


def load_data() -> dict:
    try:
        with open(_PATH, "r", encoding="utf-8") as f:
            d = json.load(f)
        if isinstance(d, dict) and "codes" in d:
            d.setdefault("results", {})
            return d
    except Exception:
        pass
    return {"codes": [], "results": {}}


def save_data(d: dict):
    with _lock:
        tmp = _PATH + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(d, f, ensure_ascii=False, indent=2)
        os.replace(tmp, _PATH)


def add_code(code: str) -> dict:
    code = (code or "").strip().upper()
    if not code:
        return {"ok": False, "reason": "代码为空"}
    d = load_data()
    if code not in d["codes"]:
        d["codes"].append(code)
        save_data(d)
    return {"ok": True, "codes": d["codes"]}


def remove_code(code: str) -> dict:
    code = (code or "").strip().upper()
    d = load_data()
    if code in d["codes"]:
        d["codes"].remove(code)
        d["results"].pop(code, None)
        save_data(d)
    return {"ok": True, "codes": d["codes"]}


def get_codes() -> list:
    return load_data()["codes"]


def refresh_all() -> dict:
    """重算全部自选股，更新 results。返回汇总。"""
    if research_agents is None:
        return {"ok": False, "reason": "research_agents 未加载：%s" % _IMPORT_ERR}
    d = load_data()
    codes = d["codes"]
    results = d.get("results", {})
    now = time.strftime("%Y-%m-%d %H:%M", time.localtime())
    for code in codes:
        try:
            r = research_agents.analyze(code)
            results[code] = {
                "rating": r.get("rating"), "score": r.get("score"),
                "consensus": r.get("consensus"),
                "distribution": r.get("distribution"), "at": now,
            }
        except Exception as e:
            results[code] = {"rating": "—", "score": None,
                             "consensus": "计算异常", "at": now, "error": str(e)[:120]}
    d["results"] = results
    d["last_refresh"] = now
    save_data(d)
    return {"ok": True, "codes": codes, "results": results, "at": now}


def build_content() -> str:
    d = load_data()
    res = d.get("results", {})
    if not res:
        return "研究自选股：暂无测算结果（请先“批量测算”）。"
    lines = ["📡 研究自选股定时研判", ""]
    for code, r in res.items():
        dist = r.get("distribution") or {}
        dstr = "看多%s/观望%s/看空%s" % (dist.get("bull", 0), dist.get("neutral", 0), dist.get("bear", 0)) if dist else ""
        lines.append("• %s　%s（%s）%s　%s" % (
            code, r.get("rating", "—"), r.get("score", "—"), dstr, r.get("consensus", "")))
    lines.append("")
    lines.append("数据来自公开行情接口，仅供研究参考，不构成投资建议。")
    return "\n".join(lines)


def maybe_push() -> dict:
    """若 PUSH_USER 已启用并配置密钥，则推送汇总。"""
    if pusher is None:
        return {"ok": False, "skipped": True, "reason": "pusher 未加载"}
    try:
        cfg = pusher.load_config(PUSH_USER)
    except Exception as e:
        return {"ok": False, "skipped": True, "reason": "读取推送配置失败：%s" % e}
    if not (cfg.get("enabled") and cfg.get("key")):
        return {"ok": False, "skipped": True, "reason": "未启用或未配置推送"}
    content = build_content()
    ok, detail = pusher.send(cfg.get("channel", "serverchan"), cfg["key"],
                             "研究自选股研判", content)
    return {"ok": ok, "detail": detail, "channel": cfg.get("channel")}


def _scheduler_loop():
    while True:
        time.sleep(INTERVAL_SEC)
        try:
            refresh_all()
            maybe_push()
        except Exception as e:
            print("[research-watchlist] 调度异常：%s" % e, flush=True)


def start_scheduler(interval_sec: int = None, user: str = None):
    """幂等启动后台调度线程（仅一次）。"""
    global _started, INTERVAL_SEC, PUSH_USER
    if interval_sec:
        INTERVAL_SEC = int(interval_sec)
    if user:
        PUSH_USER = user
    if _started:
        return
    _started = True
    t = threading.Thread(target=_scheduler_loop, daemon=True)
    t.start()
    print("[research-watchlist] 调度已启动，间隔 %ss，推送用户 %s" % (INTERVAL_SEC, PUSH_USER), flush=True)
