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


def _node_exe() -> str:
    """优先使用 PATH 中实测可用的 node（v22.23+）；Program Files 里的旧版 v22.17 跑 dsh 会静默退出。"""
    env = os.environ.get("DSH_NODE", "").strip()
    if env and Path(env).exists():
        return env
    import shutil

    found = shutil.which("node")
    if found:
        return found
    for c in (r"C:\Program Files\nodejs\node.exe", r"C:\Program Files (x86)\nodejs\node.exe"):
        if Path(c).exists():
            return c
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


def _patch_text(expert_ids: list[str]) -> str:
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
            f"      # {e['name']} · {e['desc']}",
        ]
    return "\n".join(lines) + "\n"


def _task_prompt(question: str, date: str, fact_json: str, picked: list[dict]) -> str:
    tools = "、".join(f"{e['tool']}（{e['name']}）" for e in picked)
    return (
        "你是个人基金投研平台的 dsh 内核调度者。请按需调用已挂载的基金工作台专家 MCP 工具：\n"
        f"{tools}\n"
        "调用时把下面【事实包 JSON】原样填入 context_json 参数；然后把各专家结论与你自己的核对综合成最终中文回答。\n"
        "硬性红线：只做分析研判与调仓建议，不下单、不执行资金操作、不承诺收益、不预测确定性涨跌；\n"
        "口径：持仓带 basket 篮子；profile 含现金 cash_amount、目标配比 N1（plan.targets）、规则 rules 与 exit_policy；\n"
        "baskets 是各篮子当前占比 vs 目标占比（含现金总资产口径），请重点对照目标偏离与现金比例给建议（偏离 band 约 ±10 个百分点内视为均衡）；\n"
        "只用事实包里的数字，缺失写「数据缺失」；结尾必须写「以上仅供参考，不构成投资建议。」\n"
        "最终回答用 Markdown，结构：\n"
        "## 今日结论\n（一句话：持有观望 / 小幅加仓 / 小幅减仓 / 结构调整 四选一）\n"
        "## 市场环境\n## 持仓诊断\n## 操作建议\n（如有：1-3 条，写代码、名称、方向、幅度区间、依据、执行时点；不改动则写无）\n"
        "## 触发复核条件\n"
        f"【事实包 JSON（与基金工作台 export/daily 同源，date={date}）】\n{fact_json}\n"
        f"【用户问题】\n{question or '请基于以上事实给出今日调仓建议。'}"
    )


def _summarize_events(stdout: str) -> dict:
    """解析 dsh --json 的 NDJSON 事件流。"""
    out: dict = {"final": "", "session_id": "", "tool_calls": [], "usage": None, "error": "", "event_count": 0}
    tool_names: dict[str, str] = {}
    for raw in stdout.splitlines():
        raw = raw.strip()
        if not raw.startswith("{"):
            continue
        try:
            ev = json.loads(raw)
        except Exception:
            continue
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
    return out


def _compact_facts(payload: dict) -> dict:
    """给 dsh 的事实包：去掉冗余键，保留分析必需字段。"""
    keep_idx = ("code", "name", "price", "pct", "change", "amount_wan")
    keep_hold = (
        "code", "name", "category", "basket", "shares", "cost", "nav", "nav_date", "nav_pct", "est_pct",
        "price", "price_date", "price_pct", "market_value", "pnl", "pnl_pct", "weight",
    )
    return {
        "date": payload.get("date"),
        "generated_at": payload.get("generated_at"),
        "indices": [{k: x.get(k) for k in keep_idx} for x in payload.get("indices") or []],
        "recent_index_closes": payload.get("recent_index_closes") or {},
        "holdings": [{k: x.get(k) for k in keep_hold} for x in payload.get("holdings") or []],
        "summary": payload.get("summary") or {},
        "profile": payload.get("profile") or {},
        "baskets": payload.get("baskets") or [],
        "data_errors": payload.get("data_errors") or [],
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


def _run_dsh(question: str, expert_ids: list[str], timeout: int = 300) -> dict:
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
    patch_path.write_text(_patch_text([e["id"] for e in picked]), encoding="utf-8")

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
    t0 = time.time()
    # 注意：Windows 下用管道喂 8KB 以上任务文本给 node，子进程会读不到 stdin 而静默退出；
    # 改为写任务文件 + stdin 重定向，实测稳定。
    task_path = _DSH_HOME / "task_latest.txt"
    task_path.write_text(task, encoding="utf-8")
    try:
        with open(task_path, "rb") as fin:
            proc = subprocess.run(
                cmd,
                stdin=fin,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                cwd=str(_PROJECT_DIR / "dsh_home" if (_PROJECT_DIR / "dsh_home").exists() else _PROJECT_DIR),
                env=env,
                timeout=timeout,
            )
        stdout = proc.stdout.decode("utf-8", errors="replace")
        stderr = proc.stderr.decode("utf-8", errors="replace")
        info = _summarize_events(stdout)
        duration = round(time.time() - t0, 1)
        status = "ok" if (proc.returncode == 0 and info["final"]) else "error"
        err = info.get("error") or ("" if status == "ok" else (stderr.strip()[-500:] or f"exit code {proc.returncode}"))
        return {
            "status": status,
            "final": info["final"],
            "session_id": info["session_id"],
            "tool_calls": info["tool_calls"],
            "usage": info["usage"],
            "event_count": info["event_count"],
            "duration_s": duration,
            "error": err,
            "model": "dsh 默认模型 (deepseek-flash)",
        }
    except subprocess.TimeoutExpired:
        return {"status": "timeout", "error": f"dsh 运行超过 {timeout} 秒已终止", "duration_s": round(time.time() - t0, 1)}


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
        body = await request.json()
        question = (body.get("question") or "").strip()
        exp_ids = body.get("experts") or [e["id"] for e in EXPERTS]
        if isinstance(exp_ids, str):
            exp_ids = [x.strip() for x in exp_ids.split(",") if x.strip()]
        valid = {e["id"] for e in EXPERTS}
        exp_ids = [x for x in exp_ids if x in valid] or [e["id"] for e in EXPERTS]
        save_advice = bool(body.get("save_advice", True))

        res = _run_dsh(question, exp_ids)
        rec = {
            "id": uuid.uuid4().hex[:12],
            "created_at": _now(),
            "date": (body.get("date") or _today()).strip(),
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
        advice_id = None
        if rec["status"] == "ok" and rec["final"] and save_advice:
            # 标题取结论正文的第一行（跳过 ## 小标题），让列表一眼能看出今天是加仓/减仓/观望
            lines = [ln.strip() for ln in rec["final"].splitlines() if ln.strip()]
            title = next((ln.replace("**", "") for ln in lines if not ln.startswith("#")), "dsh 综合研判")
            title = title[:80] or "dsh 综合研判"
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
        code = 200 if rec["status"] == "ok" else 502
        return JSONResponse({"ok": rec["status"] == "ok", **rec}, status_code=code)

    registrar.include_router(router)


def startup(context: ExtensionContext) -> None:
    global _FD_DIR
    try:
        _FD_DIR = Path(context.data_dir) / "fund_desk"
        _DSH_HOME.mkdir(parents=True, exist_ok=True)
    except Exception:
        _FD_DIR = None