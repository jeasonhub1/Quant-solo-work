# -*- coding: utf-8 -*-
"""基金工作台 · dsh（DeepSeek Harness）内核驱动层。

内核 = 官方 @deepseek-ai/dsh CLI（headless profile + --json 事件流）；
4 位投研专家 = 4 个独立 MCP server（backend/dsh_bridge/fund_experts.py），
通过 @deepseek-ai/dsh-mcp-client 挂到 dsh 的工具上下文，工具名 mcp__expert_<id>__analyze。

红线：只做分析研判与调仓建议，不下单；事实包唯一来源（export_daily）；Key 只经 env 传入、不落盘。
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import threading
import time
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Query, Request
from fastapi.responses import JSONResponse

from app.extensions import BACKEND_EXTENSION_API_VERSION, BackendExtensionRegistrar, ExtensionContext

EXTENSION_ID = "fund-desk.dsh"
EXTENSION_API_VERSION = BACKEND_EXTENSION_API_VERSION

_BACKEND_DIR = Path(__file__).resolve().parents[2]
_PROJECT_DIR = _BACKEND_DIR.parent
_WORK_PARENT = _PROJECT_DIR.parent
_EXPERT_SCRIPT = _BACKEND_DIR / "dsh_bridge" / "fund_experts.py"
_LOCK = threading.Lock()
_FD_DIR: Path | None = None
_DSH_HOME: Path = _PROJECT_DIR / "dsh_home"

EXPERTS = [
    {"id": "market", "name": "市场研判", "server": "expert_market", "tool": "mcp__expert_market__analyze", "desc": "A股8大指数、成交额、风格强弱"},
    {"id": "technical", "name": "技术分析", "server": "expert_technical", "tool": "mcp__expert_technical__analyze", "desc": "场内参考ETF日K：均线/MACD/RSI/量能/支撑压力"},
    {"id": "diagnose", "name": "基金诊断", "server": "expert_diagnose", "tool": "mcp__expert_diagnose__analyze", "desc": "自选基金涨跌、盈亏、集中度、缺失"},
    {"id": "strategy", "name": "调仓策略", "server": "expert_strategy", "tool": "mcp__expert_strategy__analyze", "desc": "四选一方向与条件化动作"},
    {"id": "risk", "name": "风控复核", "server": "expert_risk", "tool": "mcp__expert_risk__analyze", "desc": "挑错：集中度、约束、绝对化表述"},
]


# --------------------------------------------------------------------------- runtime helpers
def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _today() -> str:
    return datetime.now().strftime("%Y-%m-%d")


def _dsh_bin() -> Path:
    env = os.environ.get("DSH_BIN", "").strip()
    candidates = []
    if env:
        candidates.append(Path(env))
    candidates.append(_WORK_PARENT / "dsh-runtime" / "node_modules" / "@deepseek-ai" / "dsh" / "lib" / "bin.js")
    candidates.append(_PROJECT_DIR / "dsh-runtime" / "node_modules" / "@deepseek-ai" / "dsh" / "lib" / "bin.js")
    for c in candidates:
        if c.exists():
            return c
    return candidates[0]


_NODE_MIN_VERSION = (22, 23, 0)
_NODE_CACHE: dict[str, Any] = {}


def _node_version(exe: str) -> tuple[int, int, int] | None:
    """返回 node 可执行文件的版本号；不可执行时返回 None。"""
    try:
        out = subprocess.run([exe, "-v"], capture_output=True, timeout=6, text=True)
        m = re.search(r"v?(\d+)\.(\d+)\.(\d+)", (out.stdout or "").strip())
        if m and out.returncode == 0:
            return int(m.group(1)), int(m.group(2)), int(m.group(3))
    except Exception:  # noqa: BLE001
        pass
    return None


def _node_candidates() -> list[str]:
    import shutil

    cands: list[str] = []
    seen: set[str] = set()

    def add(p: str | None) -> None:
        if p and p not in seen and Path(p).exists():
            seen.add(p)
            cands.append(p)

    # 1) 显式配置
    add(os.environ.get("DSH_NODE", "").strip())
    # 2) PATH 中的 node
    add(shutil.which("node"))
    # 3) 常用安装目录
    for c in (r"C:\Program Files\nodejs\node.exe", r"C:\Program Files (x86)\nodejs\node.exe"):
        add(c)
    # 4) 项目自带固定 node（由 setup 复制，版本 v22.23+，避免依赖 PATH / 沙箱目录）
    add(str(_WORK_PARENT / "node-runtime" / "node.exe"))
    # 5) 沙箱/运行时自带的较新 node（v22.23+），按路径排序保证结果稳定
    roots = [
        Path(os.environ.get("LOCALAPPDATA", "")) / "Doubao" / "User Data" / "sandbox_runtime" / "bases",
        Path.home() / "AppData" / "Local" / "Doubao" / "User Data" / "sandbox_runtime" / "bases",
    ]
    found: list[str] = []
    for root in roots:
        try:
            if root.exists():
                for exe in root.glob("*/node/node.exe"):
                    found.append(str(exe))
        except Exception:  # noqa: BLE001
            pass
    for p in sorted(set(found)):
        add(p)
    return cands


def _node_exe() -> str:
    """返回可用的 node（需 v22.23+）：旧版 v22.17 跑 dsh 会静默退出、无 stderr。

    注意：后端由桌面 exe（explorer 环境）启动时，PATH 里的 node 可能指向
    Program Files 的旧版本，因此必须逐个候选实测版本号，不能只看 PATH。
    """
    cached = _NODE_CACHE.get("node")
    if cached and Path(cached).exists() and (_node_version(cached) or (0, 0, 0)) >= _NODE_MIN_VERSION:
        return cached
    fallback = ""
    for exe in _node_candidates():
        ver = _node_version(exe)
        if ver is None:
            continue
        if ver >= _NODE_MIN_VERSION:
            _NODE_CACHE["node"] = exe
            return exe
        fallback = fallback or exe
    if fallback:
        return fallback
    return "node"


def _api_key() -> str:
    key = os.environ.get("DEEPSEEK_API_KEY", "").strip()
    if key:
        return key
    cred = Path.home() / ".dsh" / ".credentials.yaml"
    try:
        txt = cred.read_text(encoding="utf-8")
        m = re.search(r"DEEPSEEK_API_KEY:\s*(\S+)", txt)
        if m:
            return m.group(1).strip("'\"")
    except Exception:
        pass
    # 兼容 .env 中配置的 AI_API_KEY（若为 DeepSeek 官方 key）
    try:
        envp = _PROJECT_DIR / ".env"
        if envp.exists():
            for line in envp.read_text(encoding="utf-8").splitlines():
                if line.strip().startswith("AI_API_KEY="):
                    v = line.split("=", 1)[1].strip().strip("'\"")
                    if v:
                        return v
    except Exception:
        pass
    return ""


def _data_dir() -> Path:
    if _FD_DIR is not None:
        return _FD_DIR
    base = os.environ.get("DATA_DIR", str(_PROJECT_DIR / "data"))
    return Path(base) / "fund_desk"


def _read(name: str, default: Any) -> Any:
    p = _data_dir() / name
    if not p.exists():
        return default
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return default


def _write(name: str, data: Any) -> None:
    d = _data_dir()
    d.mkdir(parents=True, exist_ok=True)
    tmp = d / f"{name}.tmp"
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(d / name)


def _lean_patch_text() -> str:
    """成本控制补丁（所有 dsh 调用共用）：
    - reasoningEffort 默认 low（原默认 high，单步思考动辄 1-2 万输出 token）；
      可用环境变量 DSH_REASONING_EFFORT=off|low|high|max 覆盖；
    - 关闭与投研无关的通用工具（shell/文件/技能/子 agent/web/MCP 资源列表），
      避免模型误调 pwsh/skill/list_mcp_resources 白烧 token；
    - 关闭会话标题 LLM 调用（每次新会话少一次请求）。
    注意：dsh patch 会整体替换目标行 config，这里只改必要字段。"""
    eff = (os.environ.get("DSH_REASONING_EFFORT") or "low").strip().lower()
    if eff not in ("off", "low", "high", "max"):
        eff = "low"
    disabled = (
        "tool-plugin-manager", "tool-bash", "tool-pwsh", "tool-jobs", "tool-fs", "tool-fs-search",
        "tool-skill", "tool-agent-team", "tool-subagent-control", "tool-subagent", "tool-subagent-fork",
        "tool-workflow", "tool-todo", "tool-goal", "tool-web", "mcp-resources",
    )
    lines = [
        "# 成本控制（运行时生成）：限制思考强度 + 关闭通用工具",
        "- id: agent-default-model",
        "  config:",
        "    provider: deepseek-official",
        "    model: deepseek-flash",
        f"    reasoningEffort: {eff}",
        "- id: session-title-llm",
        "  disabled: true",
    ]
    for tid in disabled:
        lines += [f"- id: {tid}", "  disabled: true"]
    return "\n".join(lines) + "\n"


def _patch_text(expert_ids: list[str], facts_file: str | None = None) -> str:
    py = str(Path(sys.executable).resolve()).replace("\\", "/")
    script = str(_EXPERT_SCRIPT.resolve()).replace("\\", "/")
    lines = [
        "# 基金工作台 dsh 内核：投研专家 MCP 挂载（运行时生成）",
        "- insert:",
    ]
    for e in EXPERTS:
        if e["id"] not in expert_ids:
            continue
        lines += [
            f"    - id: fd-mcp-{e['id']}",
            "      name: '@deepseek-ai/dsh-mcp-client'",
            "      config:",
            f"        serverName: {e['server']}",
            "        transport: stdio",
            f"        command: '{py}'",
            f"        args: ['{script}', '--expert', '{e['id']}']",
            "        toolLoading: eager",
            "        failOnStartupError: false",
        ]
        if facts_file:
            ff = facts_file.replace("\\", "/").replace("'", "''")
            lines += [
                "        env:",
                f"          FD_FACTS_FILE: '{ff}'",
            ]
        lines += [f"      # {e['name']} · {e['desc']}"]
    return "\n".join(lines) + "\n" + _lean_patch_text()


def _task_prompt(question: str, date: str, fact_json: str, picked: list[dict]) -> str:
    tools = "、".join(f"{e['tool']}（{e['name']}）" for e in picked)
    return (
        "你是个人基金投研平台的 dsh 内核调度者。请按需调用已挂载的基金工作台专家 MCP 工具：\n"
        f"{tools}\n"
        "调用时只填 question（用户问题或你想让专家分析的具体子问题），context_json 留空即可——专家会自动读取同一份最新事实包；\n"
        "工具调用纪律：按问题挑需要的专家，通常 1-3 个足够，同一专家最多调用一次，禁止重复调用已给出结论的专家，不要为凑数把全部专家都调一遍；\n"
        "下面的事实包供你核对与综合结论用，无需回传；最后把专家结论与你自己的核对综合成最终中文回答。\n"
        "硬性红线：只做分析研判与调仓建议，不下单、不执行资金操作、不承诺收益、不预测确定性涨跌；\n"
        "口径：持仓带 basket 篮子；profile 含现金 cash_amount、目标配比 N1（plan.targets）、规则 rules 与 exit_policy；\n"
        "baskets 是各篮子当前占比 vs 目标占比（含现金总资产口径，±10 个百分点只是参考均衡带，不是必须交易的指令）；\n"
        "事实包 strategy 字段是用户亲手写的投资策略（目标、偏离处理、观察仓、风控红线、执行纪律），必须逐条遵守；专家草案与用户策略冲突时以用户策略为准，并在回答中指出；\n"
        "holdings 中 watch=true 的是「观察仓」，只跟踪/小仓试水，不参与六篮子目标偏离，不要把它当作低配/超配去补仓或清仓；baskets 里「观察仓」一行无目标占比；\n"
        "etf_tech 是每只场外基金对应场内参考 ETF 的日K技术指标（前复权：ma5/10/20/60、ma_align、macd、rsi14、vol_ratio5、ret5/20/60、pos20_pct 20日区间位置、high20/low20 支撑压力）；"
        "涉及「现在能不能加/该不该减、买点卖点、趋势走坏没有」等判断时，必须调用技术分析专家并引用其读数（注明是场内参考ETF、非场外净值）；债券等无场内映射的写「无场内技术面」；技术面只作辅助，不预测确定性涨跌；\n"
        "站在用户利益上判断「今天到底值不值得动」：若偏离在参考带内、现金充裕、数据不足，或交易成本/赎回费/持有期约束不划算，\n"
        "或没有明显优势，就明确选「持有观望（不调仓）」并说明复核条件；只有偏离或机会足够大时才给具体动作，不要为了给建议而硬凑调仓。\n"
        "只用事实包里的数字，缺失写「数据缺失」；结尾必须写「以上仅供参考，不构成投资建议。」\n"
        "【约束预检（必须先做，再做结论）】动手给任何动作前，逐条对照用户策略原文与 profile.rules / profile.exit_policy（后者已过期为历史记录，不再作为当日纪律）：\n"
        "  1) 单只基金/单篮子上限；2) 观察仓（watch=true）不参与六篮子偏离、不加不减；3) 现金下限；4) 持有期/赎回费/7天内惩罚性赎回费等交易成本；5) 当日盈亏与盘中估算（标 estimated）仅供参考，不据此追涨杀跌。\n"
        "  每条写成「通过 / 触发（写明具体数字）/ 策略未写」；任何一条触发红线时，当日结论必须是「持有观望（不调仓）」或仅给不触碰红线的调整。\n"
        "事实包新增：market_daily 为当日市场快照（指数、两市成交额、涨跌家数、情绪温度；可能为 null）；portfolio_change 为相对上一快照日的市值/浮动盈亏变化；holdings 含 day_pnl（当日盈亏，estimated=true 为估算）；recent_advices 仅标题。\n"
        "最终回答用 Markdown，结构：\n"
        "## 今日结论\n（一句话：持有观望（不调仓） / 小幅加仓 / 小幅减仓 / 结构调整 四选一，并说明「今天动/不动的核心理由」）\n"
        "## 约束预检\n（逐条：单只/篮子上限、观察仓、现金下限、持有期与费用 → 通过 / 触发 / 策略未写；要点名策略或 rules 里的具体条款与数字）\n"
        "## 市场环境\n## 持仓诊断\n## 技术面（场内参考ETF的K线读数：趋势/动能/量能/关键支撑压力位，按基金分条；无场内映射的略过）\n## 专家意见摘要\n（按实际调用的专家分条：市场研判 / 技术分析 / 基金诊断 / 调仓策略 / 风控复核，各写 1-2 句结论；未调用的写「未调用」）\n## 操作建议\n（1-3 条或写「今天不调仓」；如给动作：写代码、名称、方向、幅度区间、依据、执行时点；每条单独一行，格式「- 动作｜代码 名称｜幅度｜依据」）\n"
        "## 触发复核条件\n"
        "（若与【用户策略】中的红线/预算/观察仓规则有关，请点名对应条款）\n"
        f"【事实包 JSON（与基金工作台 export/daily 同源，date={date}）】\n{fact_json}\n"
        f"【用户问题】\n{question or '请基于以上事实给出今日调仓建议。'}"
    )


def _new_state() -> dict:
    return {"final": "", "session_id": "", "tool_calls": [], "usage": None, "error": "", "event_count": 0}


def _consume_event(ev: dict, out: dict, tool_names: dict) -> None:
    """把单条 dsh --json 事件并入 out（整段解析与流式进度共用）。"""
    out["event_count"] += 1
    tp = str(ev.get("type") or "")
    if tp == "session":
        out["session_id"] = str(ev.get("sessionId") or "")
    elif tp == "final":
        out["final"] = str(ev.get("text") or "")
        reason = ev.get("reason") or {}
        if isinstance(reason, dict) and reason.get("kind") not in (None, "completed"):
            out["error"] = str(reason.get("kind"))
    elif tp == "error":
        out["error"] = str(ev.get("message") or ev.get("error") or ev.get("text") or "error")[:400]
    elif tp == "status":
        usage = ev.get("usage")
        if isinstance(usage, dict):
            acc = out.get("usage") or {"inputTokens": 0, "outputTokens": 0, "cacheReadTokens": 0, "totalTokens": 0}
            for k in ("inputTokens", "outputTokens", "cacheReadTokens", "totalTokens"):
                if isinstance(usage.get(k), (int, float)):
                    acc[k] = acc.get(k, 0) + int(usage.get(k))
            out["usage"] = acc
    # 工具调用事件：不同版本字段略有差异，做宽松兼容
    if any(k in tp.lower() for k in ("tool", "mcp")):
        data = ev.get("data") if isinstance(ev.get("data"), dict) else ev
        name = str(
            data.get("name") or data.get("toolName") or data.get("tool") or data.get("tool_name") or ev.get("name") or ""
        )
        call_id = str(data.get("callId") or data.get("id") or data.get("toolCallId") or "")
        if name:
            if "call" in tp.lower() or "start" in tp.lower() or "request" in tp.lower():
                tool_names[call_id or name] = name
                out["tool_calls"].append({"name": name, "kind": "call", "args": str(data.get("arguments") or data.get("input") or "")[:400]})
            elif "result" in tp.lower() or "end" in tp.lower() or "response" in tp.lower():
                res = data.get("result") or data.get("output") or data.get("text") or ""
                out["tool_calls"].append({"name": name, "kind": "result", "text": str(res)[:600]})


def _summarize_events(stdout: str) -> dict:
    """解析整段 dsh --json 的 NDJSON 事件流（非流式场景用）。"""
    out = _new_state()
    tool_names: dict[str, str] = {}
    for raw in stdout.splitlines():
        raw = raw.strip()
        if not raw.startswith("{"):
            continue
        try:
            ev = json.loads(raw)
        except Exception:
            continue
        _consume_event(ev, out, tool_names)
    return out


def _tool_label(name: str) -> str:
    if name == "skill":
        return "投研技能 daily-rebalance"
    for e in EXPERTS:
        if e["tool"] == name or e["server"] in name:
            return e["name"]
    return name


def _stage_from_event(ev: dict) -> str:
    """把事件翻成给页面看的中文进度短语。"""
    tp = str(ev.get("type") or "")
    if tp == "session":
        return "dsh 会话已建立"
    if tp == "thinking":
        return "模型思考中…"
    if tp == "text":
        return "模型撰写结论中…"
    if tp == "tool_call":
        data = ev if isinstance(ev.get("input"), (dict, str)) else (ev.get("data") if isinstance(ev.get("data"), dict) else ev)
        name = str(data.get("name") or data.get("tool") or data.get("toolName") or ev.get("name") or "").strip()
        return f"调用 {_tool_label(name)} 中…" if name else "调用工具中…"
    if tp == "tool_result":
        data = ev if isinstance(ev.get("result"), str) else (ev.get("data") if isinstance(ev.get("data"), dict) else ev)
        name = str(data.get("name") or data.get("tool") or data.get("toolName") or ev.get("name") or "").strip()
        return f"{_tool_label(name)} 已返回，继续分析…" if name else "工具已返回，继续分析…"
    if tp == "status":
        phase = str(ev.get("phase") or "")
        if phase == "step_end":
            return f"第 {ev.get('step', '?')} 步完成，继续…"
    return ""


def _compact_facts(payload: dict) -> dict:
    """给 dsh 的事实包：去掉冗余键，保留分析必需字段。"""
    keep_idx = ("code", "name", "price", "pct", "change", "amount_wan")
    keep_hold = (
        "code", "name", "category", "basket", "watch", "shares", "cost", "nav", "nav_date", "nav_pct", "est_pct",
        "price", "price_date", "price_pct", "market_value", "pnl", "pnl_pct", "weight",
        "day_pnl", "day_pnl_pct", "day_pnl_date", "day_pnl_src", "day_pnl_estimated",
    )
    strategy = payload.get("strategy") or ""
    if isinstance(strategy, str) and len(strategy) > 8000:
        strategy = strategy[:8000] + "\n\n（策略原文过长，已截断至 8000 字）"
    return {
        "date": payload.get("date"),
        "generated_at": payload.get("generated_at"),
        "indices": [{k: x.get(k) for k in keep_idx} for x in payload.get("indices") or []],
        "recent_index_closes": payload.get("recent_index_closes") or {},
        "market_daily": payload.get("market_daily"),
        "portfolio_change": payload.get("portfolio_change") or {},
        "holdings": [{k: x.get(k) for k in keep_hold} for x in payload.get("holdings") or []],
        "summary": payload.get("summary") or {},
        "profile": payload.get("profile") or {},
        "baskets": payload.get("baskets") or [],
        "etf_tech": payload.get("etf_tech") or [],
        "strategy": strategy,
        "data_errors": payload.get("data_errors") or [],
        "recent_trades": (payload.get("recent_trades") or [])[-5:],
        "recent_advices": payload.get("recent_advices") or [],
    }


def _load_facts() -> dict:
    try:
        from app.custom import fund_desk as FD  # 与基金工作台同一事实源

        payload = FD.export_daily()
        payload.setdefault("date", _today())
        return _compact_facts(payload)
    except Exception as e:  # noqa: BLE001
        # 兜底：直接读本地最新快照
        snaps = _read("snapshots.json", {})
        if snaps:
            day = sorted(snaps.keys())[-1]
            s = snaps[day]
            return {
                "date": day,
                "indices": s.get("indices") or [],
                "holdings": s.get("funds") or [],
                "summary": s.get("summary") or {},
                "recent_advices": _read("advices.json", [])[-12:],
                "_warning": f"实时取数失败，已用本地快照: {e}",
            }
        return {"date": _today(), "indices": [], "holdings": [], "summary": {}, "data_errors": [f"取数失败: {e}"]}


def _run_dsh(question: str, expert_ids: list[str], timeout: int = 300, on_progress=None) -> dict:
    key = _api_key()
    dsh = _dsh_bin()
    node = _node_exe()
    picked = [e for e in EXPERTS if e["id"] in expert_ids] or EXPERTS
    if not key:
        return {"status": "no_key", "error": "未找到 DeepSeek API Key（~/.dsh/.credentials.yaml 或环境变量 DEEPSEEK_API_KEY）"}
    if not dsh.exists():
        return {"status": "no_cli", "error": f"未找到 dsh CLI：{dsh}"}
    if not _EXPERT_SCRIPT.exists():
        return {"status": "no_bridge", "error": f"未找到专家 MCP server：{_EXPERT_SCRIPT}"}

    facts = _load_facts()
    date = facts.get("date") or _today()
    fact_json = json.dumps(facts, ensure_ascii=False)
    task = _task_prompt(question, date, fact_json, picked)

    _DSH_HOME.mkdir(parents=True, exist_ok=True)
    patch_path = _DSH_HOME / "fund_desk_mcp.patch.yml"
    # 专家直接从文件读取同一份事实包，prompt 里不再重复塞 20KB context_json 参数
    facts_path = _DSH_HOME / "fund_facts_latest.json"
    facts_path.write_text(json.dumps(facts, ensure_ascii=False), encoding="utf-8")
    patch_path.write_text(_patch_text([e["id"] for e in picked], str(facts_path)), encoding="utf-8")

    env = dict(os.environ)
    env.update(
        {
            "DEEPSEEK_API_KEY": key,
            "DSH_HOME": str(_DSH_HOME),
            "PYTHONUTF8": "1",
            "PYTHONIOENCODING": "utf-8",
            "FD_DATA_DIR": str(_data_dir()),
        }
    )
    # 注意：--patch 必须放在 --profile 之前，否则会被当作 headless app 的参数而报 unknown option
    cmd = [node, str(dsh), "--patch", str(patch_path), "--profile", "headless", "--json", "-"]
    task_path = _DSH_HOME / "task_latest.txt"
    task_path.write_text(task, encoding="utf-8")
    cwd = str(_PROJECT_DIR / "dsh_home" if (_PROJECT_DIR / "dsh_home").exists() else _PROJECT_DIR)
    out = _new_state()
    tool_names: dict[str, str] = {}
    stderr_chunks: list[bytes] = []
    timed_out = {"v": False}
    p0 = time.time()
    proc = None
    try:
        with open(task_path, "rb") as fin:
            proc = subprocess.Popen(
                cmd, stdin=fin, stdout=subprocess.PIPE, stderr=subprocess.PIPE, cwd=cwd, env=env, bufsize=0
            )

            def _drain_err() -> None:
                try:
                    for chunk in iter(lambda: proc.stderr.read(4096), b""):
                        stderr_chunks.append(chunk)
                except Exception:
                    pass

            t_err = threading.Thread(target=_drain_err, daemon=True)
            t_err.start()

            def _killer() -> None:
                timed_out["v"] = True
                try:
                    proc.kill()
                except Exception:
                    pass

            timer = threading.Timer(timeout, _killer)
            timer.daemon = True
            timer.start()
            try:
                # 逐行读 NDJSON，实时更新进度（前端轮询可见「正在调用 市场研判…」）
                for raw in iter(proc.stdout.readline, b""):
                    line = raw.decode("utf-8", errors="replace").strip()
                    if not line.startswith("{"):
                        continue
                    try:
                        ev = json.loads(line)
                    except Exception:
                        continue
                    _consume_event(ev, out, tool_names)
                    if on_progress is not None:
                        try:
                            on_progress(_stage_from_event(ev), list(out["tool_calls"]))
                        except Exception:
                            pass
                rc = proc.wait()
            finally:
                timer.cancel()
                try:
                    proc.stdout.close()
                except Exception:
                    pass
                t_err.join(timeout=3)
        stderr = b"".join(stderr_chunks).decode("utf-8", errors="replace")
        duration = round(time.time() - p0, 1)
        if timed_out["v"]:
            return {"status": "timeout", "error": f"dsh 运行超过 {timeout} 秒已终止", "duration_s": duration, "tool_calls": out["tool_calls"]}
        status = "ok" if (rc == 0 and out["final"]) else "error"
        err = out.get("error") or ("" if status == "ok" else (stderr.strip()[-500:] or f"exit code {rc}"))
        return {
            "status": status,
            "final": out["final"],
            "session_id": out["session_id"],
            "tool_calls": out["tool_calls"],
            "usage": out["usage"],
            "event_count": out["event_count"],
            "duration_s": duration,
            "error": err,
            "model": "dsh 默认模型 (deepseek-flash)",
        }
    except Exception as e:  # noqa: BLE001
        if proc is not None and proc.poll() is None:
            try:
                proc.kill()
            except Exception:
                pass
        return {"status": "error", "error": f"启动 dsh 失败: {e}", "duration_s": round(time.time() - p0, 1)}


# --------------------------------------------------------------------------- 运行任务（异步，避免前端长时间等待超时）
_JOBS: dict[str, dict] = {}
_JOBS_LOCK = threading.Lock()
_JOBS_KEEP = 20


def _extract_action(text: str) -> str:
    """从最终文本「今日结论」里提取四选一动作标签，便于建议列表筛选。"""
    head = (text or "")[:600]
    for kw in ("结构调整", "小幅加仓", "小幅减仓", "持有观望"):
        if kw in head:
            return kw
    return ""


def _persist_run(rec: dict, save_advice: bool) -> int | None:
    """把一次运行结果写入 advices.json（可选）与 dsh_runs.json，返回 advice_id。"""
    advice_id = None
    if rec.get("status") == "ok" and rec.get("final") and save_advice:
        # 标题取结论正文的第一行（跳过 ## 小标题），让列表一眼能看出今天是加仓/减仓/观望
        lines = [ln.strip() for ln in rec["final"].splitlines() if ln.strip()]
        title = next((ln.replace("**", "") for ln in lines if not ln.startswith("#")), "dsh 综合研判")
        title = title[:80] or "dsh 综合研判"
        outputs: list[dict] = []
        for tc in rec.get("tool_calls") or []:
            if tc.get("kind") != "result":
                continue
            nm = str(tc.get("name") or "")
            label = _tool_label(nm)
            txt = str(tc.get("text") or "").strip()
            if not txt:
                continue
            if outputs and outputs[-1]["name"] == label:
                outputs[-1]["text"] = (outputs[-1]["text"] + "\n" + txt)[:2500]
            else:
                outputs.append({"name": label, "text": txt[:2500]})
        rec["expert_outputs"] = outputs
        with _LOCK:
            items = _read("advices.json", [])
            new_id = max([a.get("id", 0) for a in items], default=0) + 1
            items.append(
                {
                    "id": new_id,
                    "date": rec["date"],
                    "agent": "dsh 内核",
                    "role": "综合研判",
                    "title": title,
                    "content": rec["final"],
                    "action": _extract_action(rec["final"]),
                    "status": "pending",
                    "expert_outputs": outputs,
                    "created_at": _now(),
                }
            )
            _write("advices.json", items)
            advice_id = new_id
    rec["advice_id"] = advice_id
    with _LOCK:
        items = _read("dsh_runs.json", [])
        items.insert(0, rec)
        _write("dsh_runs.json", items[:50])
    return advice_id


def _bg_run(job_id: str, question: str, exp_ids: list[str], save_advice: bool, date: str) -> None:
    job = _JOBS[job_id]

    def on_progress(stage: str, tool_calls: list) -> None:
        with _JOBS_LOCK:
            if stage:
                job["stage"] = stage
            job["tool_calls"] = tool_calls

    res = _run_dsh(question, exp_ids, on_progress=on_progress)
    rec = {
        "id": uuid.uuid4().hex[:12],
        "job_id": job_id,
        "created_at": job["created_at"],
        "date": date,
        "question": question,
        "experts": exp_ids,
        "status": res.get("status"),
        "final": res.get("final", ""),
        "error": res.get("error", ""),
        "session_id": res.get("session_id", ""),
        "tool_calls": res.get("tool_calls") or [],
        "usage": res.get("usage"),
        "duration_s": res.get("duration_s"),
        "model": res.get("model", ""),
    }
    advice_id = _persist_run(rec, save_advice)
    with _JOBS_LOCK:
        job.update(
            {
                "status": rec["status"],
                "stage": "完成" if rec["status"] == "ok" else "失败",
                "final": rec["final"],
                "error": rec["error"],
                "session_id": rec["session_id"],
                "tool_calls": rec["tool_calls"],
                "expert_outputs": rec.get("expert_outputs") or [],
                "usage": rec["usage"],
                "duration_s": rec["duration_s"],
                "advice_id": advice_id,
                "finished_at": _now(),
            }
        )
        # 只保留最近若干条任务，防止内存里无限堆积
        if len(_JOBS) > _JOBS_KEEP:
            for k in list(_JOBS.keys())[:-_JOBS_KEEP]:
                if _JOBS[k].get("status") != "running":
                    _JOBS.pop(k, None)


# --------------------------------------------------------------------------- extension
def setup(registrar: BackendExtensionRegistrar) -> None:
    router = APIRouter(prefix="/api/custom/fund-desk/dsh", tags=["custom-fund-desk-dsh"])

    @router.get("/status")
    def status() -> dict:
        dsh = _dsh_bin()
        key = _api_key()
        runs = _read("dsh_runs.json", [])
        return {
            "ok": True,
            "kernel": "dsh (DeepSeek Harness) · headless + MCP experts",
            "cli": str(dsh),
            "cli_exists": dsh.exists(),
            "node": _node_exe(),
            "key_present": bool(key),
            "dsh_home": str(_DSH_HOME),
            "experts": EXPERTS,
            "orchestration": "官方 dsh 内核调度，专家以独立 MCP server（stdio）挂载，工具名 mcp__expert_<id>__analyze",
            "redlines": ["只提议不执行、不下单", "事实包唯一事实源", "Key 只经 env 传入、不落盘"],
            "runs": len(runs),
            "last_run": runs[0] if runs else None,
        }

    @router.get("/runs")
    def runs(limit: int = Query(10)) -> dict:
        items = _read("dsh_runs.json", [])
        return {"ok": True, "items": items[: max(1, limit)]}

    @router.post("/run")
    async def run(request: Request) -> JSONResponse:
        """启动一次 dsh 内核研判。

        默认异步：立即返回 {job_id, status:"running"}，前端轮询 GET /dsh/run/{job_id} 取进度与结果
        （一次研判约 60~120 秒，同步等待容易被浏览器/代理判超时）。
        传 {"sync": true} 时仍按老方式同步返回完整结果（脚本/调试用）。
        """
        body = await request.json()
        question = (body.get("question") or "").strip()
        exp_ids = body.get("experts") or [e["id"] for e in EXPERTS]
        if isinstance(exp_ids, str):
            exp_ids = [x.strip() for x in exp_ids.split(",") if x.strip()]
        valid = {e["id"] for e in EXPERTS}
        exp_ids = [x for x in exp_ids if x in valid] or [e["id"] for e in EXPERTS]
        save_advice = bool(body.get("save_advice", True))
        date = (body.get("date") or _today()).strip()

        if body.get("sync"):
            res = _run_dsh(question, exp_ids)
            rec = {
                "id": uuid.uuid4().hex[:12],
                "created_at": _now(),
                "date": date,
                "question": question,
                "experts": exp_ids,
                "status": res.get("status"),
                "final": res.get("final", ""),
                "error": res.get("error", ""),
                "session_id": res.get("session_id", ""),
                "tool_calls": res.get("tool_calls") or [],
                "usage": res.get("usage"),
                "duration_s": res.get("duration_s"),
                "model": res.get("model", ""),
            }
            _persist_run(rec, save_advice)
            code = 200 if rec["status"] == "ok" else 502
            return JSONResponse({"ok": rec["status"] == "ok", **rec}, status_code=code)

        with _JOBS_LOCK:
            running = [j for j in _JOBS.values() if j.get("status") == "running"]
            if running:
                # 同一时间只跑一个 dsh（同 DSH_HOME 并发会互相干扰），直接返回正在跑的那个
                job = running[0]
                return JSONResponse({"ok": True, "job_id": job["job_id"], "status": "running", "stage": job.get("stage", ""), "reused": True})
            job_id = uuid.uuid4().hex[:12]
            _JOBS[job_id] = {
                "job_id": job_id,
                "status": "running",
                "stage": "准备事实包…",
                "created_at": _now(),
                "date": date,
                "question": question,
                "experts": exp_ids,
                "tool_calls": [],
                "final": "",
                "error": "",
                "duration_s": None,
                "advice_id": None,
            }
        threading.Thread(target=_bg_run, args=(job_id, question, exp_ids, save_advice, date), daemon=True, name=f"dsh-{job_id}").start()
        return JSONResponse({"ok": True, "job_id": job_id, "status": "running", "stage": "准备事实包…"}, status_code=202)

    @router.get("/run/{job_id}")
    def run_status(job_id: str) -> JSONResponse:
        with _JOBS_LOCK:
            job = _JOBS.get(job_id)
            snap = dict(job) if job else None
        if not snap:
            return JSONResponse({"ok": False, "error": "任务不存在或已过期（后端重启会丢失进行中的任务）"}, status_code=404)
        snap["ok"] = True
        return JSONResponse(snap)

    registrar.include_router(router)


def startup(context: ExtensionContext) -> None:
    global _FD_DIR
    try:
        _FD_DIR = Path(context.data_dir) / "fund_desk"
        _DSH_HOME.mkdir(parents=True, exist_ok=True)
    except Exception:
        _FD_DIR = None