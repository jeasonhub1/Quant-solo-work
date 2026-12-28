# -*- coding: utf-8 -*-
"""dsh 内核 AI 助手扩展 — 把 dsh（DeepSeek Harness）作为平台内嵌 AI 助手的内核。

两种模式：
  - stock（股票模式）：挂载平台股票数据 MCP（backend/dsh_bridge/stock_bridge.py），
    工具转发本地平台只读 HTTP API（市场总览/宽度/板块/期货基差/个股K线技术面/自选/连板梯队）。
  - fund（基金模式）：挂载基金投研专家 MCP（backend/dsh_bridge/fund_experts.py，5 位专家），
    每轮注入基金工作台最新事实包（与 /export/daily 同源）。

多轮对话：利用 dsh headless 的 `--session-id <id>` 恢复既有会话，前端会话 id ↔ dsh sessionId
映射持久化在 data/ext_data/dsh_chat/sessions.json。

事件流（NDJSON，兼容 assistant 前端协议）：
  {"type":"notice","message"}
  {"type":"tool_call","call_id","name","args"}
  {"type":"tool_result","call_id","name","ok","summary","elapsed_ms"}
  {"type":"assistant_context","reasoning_content","reasoning_context"}
  {"type":"delta","content"}
  {"type":"error","kind","message","hint"?}
  {"type":"done"}
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Iterator

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, Field

from app.custom import fund_desk_dsh as FD
from app.extensions import BACKEND_EXTENSION_API_VERSION, BackendExtensionRegistrar, ExtensionContext

EXTENSION_ID = "dsh.chat"
EXTENSION_API_VERSION = BACKEND_EXTENSION_API_VERSION

router = APIRouter(prefix="/api/custom/dsh-chat", tags=["dsh-chat"])

_DATA_DIR: Path | None = None
_BACKEND_DIR = Path(__file__).resolve().parents[2]
_STOCK_BRIDGE = _BACKEND_DIR / "dsh_bridge" / "stock_bridge.py"
_LOCK = threading.RLock()
_RUN_TIMEOUT_S = 300


def _root() -> Path:
    base = Path(_DATA_DIR) if _DATA_DIR else (FD._PROJECT_DIR / "data")
    p = base / "ext_data" / "dsh_chat"
    p.mkdir(parents=True, exist_ok=True)
    return p


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _load_sessions() -> dict[str, dict]:
    p = _root() / "sessions.json"
    if p.exists():
        try:
            d = json.loads(p.read_text(encoding="utf-8"))
            return d if isinstance(d, dict) else {}
        except Exception:  # noqa: BLE001
            return {}
    return {}


def _save_sessions(d: dict[str, dict]) -> None:
    p = _root() / "sessions.json"
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(d, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(p)


# --------------------------------------------------------------------------- patches
def _fund_patch(facts: dict | None = None) -> Path:
    ids = [e["id"] for e in FD.EXPERTS]
    facts_file = None
    if facts is not None:
        fp = FD._DSH_HOME / "fund_facts_latest.json"
        fp.write_text(json.dumps(facts, ensure_ascii=False), encoding="utf-8")
        facts_file = str(fp)
    p = FD._DSH_HOME / "dsh_chat_fund.patch.yml"
    p.write_text(FD._patch_text(ids, facts_file), encoding="utf-8")
    return p


def _stock_patch(cookie: str) -> Path:
    py = str(Path(sys.executable).resolve()).replace("\\", "/")
    script = str(_STOCK_BRIDGE.resolve()).replace("\\", "/")
    cookie_yaml = cookie.replace("'", "''")
    text = "\n".join([
        "# dsh 对话助手 · 股票模式平台数据 MCP（运行时生成）",
        "- insert:",
        "    - id: dsh-mcp-stock",
        "      name: '@deepseek-ai/dsh-mcp-client'",
        "      config:",
        "        serverName: platform_stock",
        "        transport: stdio",
        f"        command: '{py}'",
        f"        args: ['{script}']",
        "        env:",
        "          TSP_API_BASE: 'http://127.0.0.1:3018'",
        f"          TSP_COOKIE: '{cookie_yaml}'",
        "        toolLoading: eager",
        "        failOnStartupError: false",
        "      # 平台股票数据只读 MCP",
        "",
        FD._lean_patch_text().rstrip("\n"),
    ]) + "\n"
    p = FD._DSH_HOME / "dsh_chat_stock.patch.yml"
    p.write_text(text, encoding="utf-8")
    return p


# --------------------------------------------------------------------------- prompts
def _fund_facts_compact(facts: dict) -> dict:
    holds = []
    for h in facts.get("holdings") or []:
        holds.append({k: h.get(k) for k in (
            "code", "name", "basket", "watch", "shares", "cost", "price", "price_date", "price_pct",
            "market_value", "pnl", "pnl_pct", "weight", "day_pnl", "day_pnl_pct", "day_pnl_estimated",
        ) if h.get(k) is not None})
    prof = facts.get("profile") or {}
    return {
        "date": facts.get("date"),
        "summary": facts.get("summary") or {},
        "profile": {
            "cash_amount": prof.get("cash_amount"),
            "plan": prof.get("plan"),
            "rules": prof.get("rules"),
            "exit_policy": prof.get("exit_policy"),
        },
        "baskets": facts.get("baskets") or [],
        "holdings": holds,
        "etf_tech": facts.get("etf_tech") or [],
        "strategy": (facts.get("strategy") or "")[:6000],
        "market_daily": facts.get("market_daily"),
        "recent_trades": (facts.get("recent_trades") or [])[-5:],
        "recent_advices": [a.get("title") for a in (facts.get("recent_advices") or [])][:8],
    }


_FUND_RULES = (
    "硬性红线：只做分析研判与调仓建议，不下单、不执行资金操作、不承诺收益、不预测确定性涨跌；\n"
    "口径：holdings 带 basket 篮子；profile 含现金 cash_amount、目标配比 N1（plan.targets）、规则 rules 与 exit_policy（已过期则仅作历史记录）；\n"
    "baskets 是各篮子当前占比 vs 目标占比（含现金总资产口径，±10 个百分点只是参考均衡带，不是必须交易的指令）；\n"
    "strategy 字段是用户亲手写的投资策略，必须逐条遵守；专家草案与用户策略冲突时以用户策略为准，并在回答中指出；\n"
    "watch=true 的是「观察仓」，只跟踪/小仓试水，不参与六篮子目标偏离，不要当作低配/超配去补仓或清仓；\n"
    "recent_trades 是用户最近在基金工作台「调仓操作台」记录的真实交易（trade_date/code/name/side/amount/shares_delta/price/note；status=pending 表示在途未到账、expected_date 为预计到账日、confirmed_at 非空表示用户已确认到账），判断持仓变化与调仓效果时以此为准；卖出在途回款尚未计入可用现金，pending_cash 为在途回款合计；\n"
    "etf_tech 是每只场外基金对应场内参考 ETF 的日K技术指标（ma5/10/20/60、macd、rsi14、vol_ratio5、ret5/20/60、high20/low20 等）；涉及「能不能加/该不该减、买点卖点」时须引用其读数（注明是场内参考ETF、非场外净值），债券等无映射的写「无场内技术面」；\n"
    "需要热点/政策/消息面时调用 market_news 工具（可联网财经快讯：东方财富/新浪 7×24，支持 keyword 过滤），不要声称没有联网新闻源；快讯里没有的日期或事件就如实说缺失，不编造；\n"
    "只使用事实包与专家返回里的数字，缺失写「数据缺失」；不虚构；每次涉及操作建议的结尾写「以上仅供参考，不构成投资建议。」；\n"
    "这是多轮对话：回答直接用中文 Markdown，先给结论再给依据，篇幅按问题需要（简单问题简短回答，不必每次都输出长篇报告）。\n"
)


def _fund_prompt(question: str, facts: dict, follow_up: bool) -> str:
    tools = "、".join(f"{e['tool']}（{e['name']}）" for e in FD.EXPERTS)
    fact_json = json.dumps(facts, ensure_ascii=False)
    head = (
        "你是个人理财工作台「基金模式」的 AI 助手，内核为 dsh。你可以按需调用已挂载的基金投研专家 MCP 工具：\n"
        f"{tools}\n"
        "调用方式：只填 question 参数（用户问题或你想让专家分析的具体子问题），context_json 留空即可——专家会自动读取与下方相同的最新事实包；\n"
        "工具调用纪律：按问题挑需要的专家，通常 1-3 个足够；同一专家最多调用一次，禁止重复调用已给出结论的专家，不要为凑数把全部专家都调一遍；"
        "简单问题可以直接依据事实包回答，不必调用专家。\n"
    )
    if follow_up:
        return (
            head
            + "这是一次多轮追问（沿用本会话前文）。以下是最新刷新的事实包（可能比前文更新，持仓/现金/篮子以这份为准）：\n"
            + f"【最新事实包 JSON（date={facts.get('date')}）】\n{fact_json}\n"
            + _FUND_RULES
            + f"【用户追问】\n{question}"
        )
    return (
        head
        + _FUND_RULES
        + f"【事实包 JSON（与基金工作台 export/daily 同源，date={facts.get('date')}）】\n{fact_json}\n"
        + f"【用户问题】\n{question or '请基于以上事实给出今日调仓建议。'}"
    )


_STOCK_RULES = (
    "硬性红线：只做分析、只做技术面/数据解读，不下单、不承诺收益、不预测确定性涨跌；\n"
    "必须先用工具取真实数据再回答，禁止凭空编造价格、指标或涨跌幅；工具返回数据缺失就写「数据缺失」；\n"
    "可用工具：market_snapshot（市场总览/宽度MCL ARMS/两融/实时快照/板块/期货基差）、search_stock（搜代码）、"
    "stock_kline（日K技术面：MA/MACD/RSI/量比/区间高低）、stock_levels（关键支撑压力位）、watchlist（自选股）、limit_ladder（连板梯队）、"
    "market_news（最新财经快讯，可联网，支持关键词过滤；要看周末/昨夜等更早新闻把 pages 调到 2-5 并看返回的 oldest_time；解读新闻/政策/板块消息面时使用）；\n"
    "股票代码格式如 600519.SH、000001.SZ、159327.SZ（ETF）；不确定代码先用 search_stock 查询；\n"
    "回答用中文 Markdown，先给结论再给依据；涉及个股判断时注明所用数据日期/来源工具；结尾写「以上仅供参考，不构成投资建议。」；\n"
    "这是多轮对话：简单问题简短回答，不必每次输出长报告。\n"
)


def _stock_prompt(question: str, context: dict | None, follow_up: bool) -> str:
    ctx = ""
    if context:
        page = context.get("page") or ""
        symbol = context.get("symbol") or ""
        if page or symbol:
            ctx = f"（用户当前页面：{page or '未知'}{'；当前标的：' + symbol if symbol else ''}）\n"
    if follow_up:
        return f"{ctx}【用户追问】\n{question}"
    return (
        "你是个人理财工作台「股票模式」的 AI 助手，内核为 dsh。\n"
        + _STOCK_RULES
        + ctx
        + f"【用户问题】\n{question}"
    )


# --------------------------------------------------------------------------- dsh run
def _tool_label(name: str) -> str:
    n = name or ""
    for e in FD.EXPERTS:
        if e["tool"] == n or e["server"] in n:
            return e["name"]
    mapping = [
        ("market_snapshot", "市场总览"), ("search_stock", "搜索标的"), ("stock_kline", "日K技术面"),
        ("stock_levels", "关键价位"), ("watchlist", "自选股"), ("limit_ladder", "连板梯队"), ("market_news", "财经快讯"),
    ]
    low = n.lower()
    for key, label in mapping:
        if key in low:
            return label
    if "mcp__" in n:
        return n.split("__")[-1]
    return n or "工具"


def _dsh_env(cookie: str) -> dict[str, str]:
    env = dict(os.environ)
    key = FD._api_key()
    env.update({
        "DEEPSEEK_API_KEY": key,
        "DSH_HOME": str(FD._DSH_HOME),
        "PYTHONUTF8": "1",
        "PYTHONIOENCODING": "utf-8",
    })
    if cookie:
        env["TSP_COOKIE"] = cookie
        env["TSP_API_BASE"] = "http://127.0.0.1:3018"
    return env


def _sid_invalid(err: str) -> bool:
    low = (err or "").lower()
    return any(k in low for k in ("session", "unknown", "not found", "enoent"))


def _stream_dsh(mode: str, question: str, conv_id: str, cookie: str, context: dict | None) -> Iterator[str]:
    """调用 dsh headless，并把 dsh --json 事件映射为助手协议的 NDJSON 行。"""
    def emit(obj: dict) -> str:
        return json.dumps(obj, ensure_ascii=False)

    if not FD._api_key():
        yield emit({"type": "error", "kind": "no_key", "message": "未找到 DeepSeek API Key（~/.dsh/.credentials.yaml 或环境变量 DEEPSEEK_API_KEY）"})
        yield emit({"type": "done"})
        return
    dsh = FD._dsh_bin()
    if not dsh.exists():
        yield emit({"type": "error", "kind": "no_cli", "message": f"未找到 dsh CLI：{dsh}"})
        yield emit({"type": "done"})
        return

    sock_map = _load_sessions()
    rec = sock_map.get(conv_id) or {}
    sid0 = str(rec.get("dsh_session_id") or "") if rec.get("mode") == mode else ""
    follow_up = bool(sid0)

    try:
        if mode == "fund":
            full_facts = FD._load_facts()
            facts = _fund_facts_compact(full_facts)
            prompt = _fund_prompt(question, facts, follow_up)
            patch = _fund_patch(full_facts)
        else:
            prompt = _stock_prompt(question, context, follow_up)
            patch = _stock_patch(cookie)
    except Exception as e:  # noqa: BLE001
        yield emit({"type": "error", "kind": "prepare", "message": f"准备上下文失败：{type(e).__name__}: {str(e)[:200]}"})
        yield emit({"type": "done"})
        return
    if mode == "stock" and not cookie:
        yield emit({"type": "notice", "message": "未检测到登录态，部分行情工具可能返回未授权；请刷新页面重新登录后再试。"})

    state: dict[str, Any] = {"sid": sid0, "emitted": False, "err": ""}

    def run(use_sid: str | None) -> Iterator[str]:
        cmd = [FD._node_exe(), str(dsh), "--patch", str(patch), "--profile", "headless", "--json"]
        if use_sid:
            cmd += ["--session-id", use_sid]
        cmd += ["-"]
        cwd = str(FD._PROJECT_DIR / "dsh_home" if (FD._PROJECT_DIR / "dsh_home").exists() else FD._PROJECT_DIR)
        env = _dsh_env(cookie)
        proc = None
        timed_out = {"v": False}
        stderr_chunks: list[bytes] = []
        thinking_buf: list[str] = []
        thinking_sent = {"v": False}
        call_names: dict[str, str] = {}

        def flush_thinking() -> str | None:
            if thinking_buf and not thinking_sent["v"]:
                thinking_sent["v"] = True
                return emit({"type": "assistant_context", "reasoning_content": "\n".join(thinking_buf)[:6000], "reasoning_context": "dsh"})
            return None

        try:
            proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                    cwd=cwd, env=env, bufsize=0)

            def _drain() -> None:
                try:
                    for chunk in iter(lambda: proc.stderr.read(4096), b""):
                        stderr_chunks.append(chunk)
                except Exception:  # noqa: BLE001
                    pass

            th = threading.Thread(target=_drain, daemon=True)
            th.start()

            def _killer() -> None:
                timed_out["v"] = True
                try:
                    proc.kill()
                except Exception:  # noqa: BLE001
                    pass

            timer = threading.Timer(_RUN_TIMEOUT_S, _killer)
            timer.daemon = True
            timer.start()
            try:
                assert proc.stdin is not None and proc.stdout is not None
                proc.stdin.write(prompt.encode("utf-8"))
                proc.stdin.close()
                for raw in iter(proc.stdout.readline, b""):
                    line = raw.decode("utf-8", errors="replace").strip()
                    if not line.startswith("{"):
                        continue
                    try:
                        ev = json.loads(line)
                    except Exception:  # noqa: BLE001
                        continue
                    tp = str(ev.get("type") or "")
                    if tp == "session":
                        new_sid = str(ev.get("sessionId") or "")
                        if new_sid:
                            state["sid"] = new_sid
                    elif tp == "thinking":
                        t = str(ev.get("text") or "")
                        if t:
                            thinking_buf.append(t)
                    elif tp == "text":
                        t = str(ev.get("text") or "")
                        if t.strip():
                            ft = flush_thinking()
                            if ft:
                                yield ft
                            state["emitted"] = True
                            yield emit({"type": "delta", "content": t})
                    elif tp == "tool_call":
                        data = ev.get("data") if isinstance(ev.get("data"), dict) else ev
                        name = str(data.get("name") or data.get("tool") or data.get("toolName") or ev.get("name") or "")
                        cid = str(data.get("callId") or data.get("id") or data.get("toolCallId") or f"c{len(call_names) + 1}")
                        args_raw = data.get("arguments") or data.get("input") or data.get("args") or {}
                        if isinstance(args_raw, str):
                            try:
                                args_raw = json.loads(args_raw)
                            except Exception:  # noqa: BLE001
                                args_raw = {"raw": args_raw[:300]}
                        if not isinstance(args_raw, dict):
                            args_raw = {"raw": str(args_raw)[:300]}
                        call_names[cid] = name
                        yield emit({"type": "tool_call", "call_id": cid, "name": _tool_label(name), "args": args_raw})
                    elif tp == "tool_result":
                        data = ev.get("data") if isinstance(ev.get("data"), dict) else ev
                        name = str(data.get("name") or data.get("tool") or data.get("toolName") or ev.get("name") or "")
                        cid = str(data.get("callId") or data.get("id") or data.get("toolCallId") or "")
                        if name:
                            call_names.setdefault(cid, name)
                        if cid in call_names and call_names[cid]:
                            name = call_names[cid]
                        if not cid or cid not in call_names:
                            cid = next((k for k, v in call_names.items() if v == name), cid or name)
                        res = data.get("result") or data.get("output") or data.get("text") or ev.get("result") or ""
                        try:
                            res_s = json.dumps(res, ensure_ascii=False) if isinstance(res, (dict, list)) else str(res)
                        except Exception:  # noqa: BLE001
                            res_s = str(res)
                        summary = res_s.strip().replace("\n", " ")[:180]
                        ok_flag = str(data.get("status") or "completed") != "error"
                        yield emit({"type": "tool_result", "call_id": cid, "name": _tool_label(name), "ok": ok_flag, "summary": summary, "elapsed_ms": 0})
                    elif tp == "final":
                        txt = str(ev.get("text") or "")
                        reason = ev.get("reason")
                        if isinstance(reason, dict) and reason.get("kind") not in (None, "completed"):
                            state["err"] = str(reason.get("kind"))
                        if not state["emitted"] and txt.strip():
                            ft = flush_thinking()
                            if ft:
                                yield ft
                            state["emitted"] = True
                            yield emit({"type": "delta", "content": txt})
                    elif tp == "error":
                        state["err"] = str(ev.get("message") or ev.get("error") or ev.get("text") or "dsh error")[:400]
                rc = proc.wait()
            finally:
                timer.cancel()
                try:
                    if proc.stdout:
                        proc.stdout.close()
                except Exception:  # noqa: BLE001
                    pass
                th.join(timeout=3)
            if timed_out["v"]:
                state["err"] = f"dsh 运行超过 {_RUN_TIMEOUT_S} 秒已终止"
            elif rc not in (0, None) and not state["emitted"] and not state["err"]:
                state["err"] = (b"".join(stderr_chunks).decode("utf-8", errors="replace")).strip()[-400:] or f"dsh exit code {rc}"
            elif not state["emitted"] and not state["err"]:
                err_txt = (b"".join(stderr_chunks).decode("utf-8", errors="replace")).strip()[-300:]
                state["err"] = err_txt or f"dsh 无输出（exit {rc}，node {FD._node_exe()}）；若 node 版本低于 v22.23 会静默退出"
        except Exception as e:  # noqa: BLE001
            if proc is not None and proc.poll() is None:
                try:
                    proc.kill()
                except Exception:  # noqa: BLE001
                    pass
            if not state["err"]:
                state["err"] = f"启动 dsh 失败: {type(e).__name__}: {str(e)[:200]}"

    yield from run(state["sid"] or None)
    if not state["emitted"] and state["sid"] and _sid_invalid(str(state["err"])):
        yield emit({"type": "notice", "message": "dsh 会话已失效，已自动开启新会话重试…"})
        state["sid"] = ""
        state["err"] = ""
        yield from run(None)
    if not state["emitted"]:
        yield emit({"type": "error", "kind": "dsh_error", "message": str(state["err"] or "dsh 未返回内容")[:500],
                    "hint": "可稍后重试；若持续失败请在设置页确认 DeepSeek Key 可用"})
    if conv_id and state["sid"]:
        try:
            with _LOCK:
                m = _load_sessions()
                old_turns = int((m.get(conv_id) or {}).get("turns") or 0) if (m.get(conv_id) or {}).get("mode") == mode else 0
                m[conv_id] = {"mode": mode, "dsh_session_id": state["sid"], "updated_at": _now(), "turns": old_turns + 1}
                if len(m) > 300:
                    for k in sorted(m.keys(), key=lambda k: str(m[k].get("updated_at") or ""))[:-300]:
                        m.pop(k, None)
                _save_sessions(m)
        except Exception:  # noqa: BLE001
            pass
    yield emit({"type": "done"})


# --------------------------------------------------------------------------- API
class ChatMessage(BaseModel):
    role: str = "user"
    content: str = Field(default="", max_length=20000)


class DshChatRequest(BaseModel):
    mode: str = "stock"
    messages: list[ChatMessage] = Field(default_factory=list, max_length=200)
    session_id: str = ""
    context: dict | None = None


@router.get("/status")
def status() -> dict:
    dsh = FD._dsh_bin()
    return {
        "ok": True,
        "kernel": "dsh (DeepSeek Harness) headless",
        "available": bool(dsh.exists() and FD._api_key()),
        "cli_exists": dsh.exists(),
        "key_present": bool(FD._api_key()),
        "stock_bridge_exists": _STOCK_BRIDGE.exists(),
        "modes": [
            {"id": "stock", "label": "股票", "desc": "市场总览/宽度/板块/期货基差/个股K线技术面/连板梯队"},
            {"id": "fund", "label": "基金", "desc": "基金工作台事实包 + 5 位投研专家 MCP，多轮对话"},
        ],
    }


@router.post("/chat")
async def chat(request: Request, req: DshChatRequest):
    mode = req.mode if req.mode in ("stock", "fund") else "stock"
    history = [m for m in req.messages if m.content.strip()]
    question = history[-1].content.strip() if history else ""
    if not question:
        return JSONResponse({"ok": False, "error": "消息不能为空"}, status_code=400)
    token = request.cookies.get("tf_session", "")
    cookie = f"tf_session={token}" if token else ""
    conv_id = (req.session_id or "").strip()[:80]
    context = req.context or {}

    def gen():
        try:
            for line in _stream_dsh(mode, question, conv_id, cookie, context):
                yield line + "\n"
        except Exception as e:  # noqa: BLE001
            yield json.dumps({"type": "error", "kind": "internal", "message": f"{type(e).__name__}: {str(e)[:200]}"}, ensure_ascii=False) + "\n"
            yield json.dumps({"type": "done"}) + "\n"

    return StreamingResponse(gen(), media_type="application/x-ndjson", headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


def setup(registrar: BackendExtensionRegistrar) -> None:
    registrar.include_router(router)


def startup(context: ExtensionContext) -> None:
    global _DATA_DIR
    try:
        _DATA_DIR = Path(context.data_dir)
    except Exception:  # noqa: BLE001
        _DATA_DIR = None