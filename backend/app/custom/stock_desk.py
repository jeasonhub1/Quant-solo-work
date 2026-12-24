# -*- coding: utf-8 -*-
"""个股观察台 StockDesk（TSP 后端扩展，自动发现加载）。

- 观察股列表（腾讯实时行情 + 东财日K技术指标：均线/MACD/RSI/量能/关键位）
- dsh（DeepSeek Harness）内核逐股分析：一次任务对每只观察股输出独立分析段落，
  按代码拆分后分别存档，页面按股票展示；支持每天定时自动跑（交易日、可配置时间）。

数据落在 <DATA_DIR>/stock_desk/：stocks.json、analyses.json、config.json。
红线：只做分析研判，不下单、不预测确定性涨跌、不构成投资建议。
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import threading
import time
import uuid
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.request import Request as UReq, urlopen

from fastapi import APIRouter, Query, Request
from fastapi.responses import JSONResponse

from app.custom import fund_desk as FD
from app.custom import fund_desk_dsh as DSH
from app.custom import market_desk as MK
from app.extensions import BACKEND_EXTENSION_API_VERSION, BackendExtensionRegistrar, ExtensionContext

EXTENSION_ID = "stock-desk.workbench"
EXTENSION_API_VERSION = BACKEND_EXTENSION_API_VERSION

_TZ = timedelta(hours=8)
_LOCK = threading.RLock()
_DIR: Path | None = None
_JOBS: dict[str, dict] = {}
_JOBS_LOCK = threading.Lock()
_JOBS_KEEP = 10
_BATCH = 4  # 单次 dsh 调用最多分析几只（兼顾输出长度与稳定性）
_SCHED_STARTED = False


# --------------------------------------------------------------------------- storage helpers
def _now() -> datetime:
    return datetime.utcnow() + _TZ


def _now_str() -> str:
    return _now().strftime("%Y-%m-%d %H:%M:%S")


def _today() -> str:
    return _now().strftime("%Y-%m-%d")


def _root() -> Path:
    global _DIR
    if _DIR is None:
        env = os.environ.get("DATA_DIR")
        base = Path(env).expanduser() if env else Path(__file__).resolve().parents[3] / "data"
        if not base.is_absolute():
            base = (Path(__file__).resolve().parents[3] / base).resolve()
        _DIR = base / "stock_desk"
    _DIR.mkdir(parents=True, exist_ok=True)
    return _DIR


def _read(name: str, default: Any) -> Any:
    p = _root() / name
    if not p.exists():
        return default
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return default


def _write(name: str, data: Any) -> None:
    r = _root()
    tmp = r / f"{name}.tmp"
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(r / name)


# --------------------------------------------------------------------------- market data
def _sym(code: str) -> str:
    if code[0] in ("6", "9", "5"):
        return "sh" + code
    if code[0] in ("4", "8"):
        return "bj" + code
    return "sz" + code


def _quote(code: str) -> dict | None:
    try:
        q = FD.fetch_quotes([_sym(code)]).get(_sym(code))
    except Exception:
        return None
    if not q:
        return None
    return {
        "name": q.get("name"),
        "price": q.get("price"),
        "prev_close": q.get("prev_close"),
        "open": q.get("open"),
        "high": q.get("high"),
        "low": q.get("low"),
        "change": q.get("change"),
        "pct": q.get("pct"),
        "amount_wan": q.get("amount_wan"),
        "turnover": q.get("turnover"),
        "time": q.get("time"),
    }


def _stock_tech(code: str) -> dict | None:
    try:
        k = FD.fetch_kline(code, 120, 1)
    except Exception:
        return None
    tech = FD.compute_tech(k.get("klines") or [])
    if tech:
        tech["kline_name"] = k.get("name")
        tech["src"] = {"eastmoney": "东财日K·前复权", "tencent": "腾讯日K·前复权", "sina": "新浪日K"}.get(k.get("src") or "", k.get("src") or "")
    return tech


def _stocks() -> list[dict]:
    return _read("stocks.json", [])


def stocks_payload() -> list[dict]:
    analyses = _read("analyses.json", [])
    last_by_code: dict[str, dict] = {}
    for a in sorted(analyses, key=lambda x: -x.get("id", 0)):
        last_by_code.setdefault(a["code"], {"date": a.get("date"), "id": a.get("id"), "created_at": a.get("created_at")})
    out = []
    for s in _stocks():
        code = s["code"]
        q = _quote(code)
        out.append(
            {
                **s,
                "name": s.get("name") or (q or {}).get("name") or code,
                "quote": q,
                "tech": _stock_tech(code),
                "last_analysis": last_by_code.get(code),
            }
        )
    return out


# --------------------------------------------------------------------------- dsh runner
def _stage_from_event(ev: dict) -> str:
    tp = str(ev.get("type") or "")
    if tp == "session":
        return "dsh 会话已建立"
    if tp == "thinking":
        return "模型思考中…"
    if tp == "text":
        return "模型撰写分析中…"
    if tp == "status" and ev.get("phase") == "step_end":
        return f"第 {ev.get('step', '?')} 步完成，继续…"
    return ""


def _run_dsh_text(task: str, timeout: int = 300, on_progress=None) -> dict:
    """用官方 dsh CLI（headless profile，无 MCP 补丁）跑一次纯文本任务，返回 final 文本。"""
    key = DSH._api_key()
    dsh = DSH._dsh_bin()
    node = DSH._node_exe()
    if not key:
        return {"status": "no_key", "error": "未找到 DeepSeek API Key（~/.dsh/.credentials.yaml 或 DEEPSEEK_API_KEY）"}
    if not dsh.exists():
        return {"status": "no_cli", "error": f"未找到 dsh CLI：{dsh}"}
    DSH._DSH_HOME.mkdir(parents=True, exist_ok=True)
    env = dict(os.environ)
    env.update({"DEEPSEEK_API_KEY": key, "DSH_HOME": str(DSH._DSH_HOME), "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"})
    task_path = _root() / "task_latest.txt"
    task_path.write_text(task, encoding="utf-8")
    cmd = [node, str(dsh), "--profile", "headless", "--json", "-"]
    final, err, timed_out = "", "", {"v": False}
    p0 = time.time()
    proc = None
    try:
        with open(task_path, "rb") as fin:
            proc = subprocess.Popen(cmd, stdin=fin, stdout=subprocess.PIPE, stderr=subprocess.PIPE, cwd=str(DSH._DSH_HOME), env=env, bufsize=0)
            err_chunks: list[bytes] = []
            threading.Thread(target=lambda: [err_chunks.append(c) for c in iter(lambda: proc.stderr.read(4096), b"")], daemon=True).start()

            def _kill():
                timed_out["v"] = True
                try:
                    proc.kill()
                except Exception:
                    pass

            timer = threading.Timer(timeout, _kill)
            timer.daemon = True
            timer.start()
            try:
                for raw in iter(proc.stdout.readline, b""):
                    line = raw.decode("utf-8", errors="replace").strip()
                    if not line.startswith("{"):
                        continue
                    try:
                        ev = json.loads(line)
                    except Exception:
                        continue
                    tp = ev.get("type")
                    if tp == "final":
                        final = str(ev.get("text") or "")
                        reason = ev.get("reason") or {}
                        if isinstance(reason, dict) and reason.get("kind") not in (None, "completed"):
                            err = str(reason.get("kind"))
                    elif tp == "error":
                        err = str(ev.get("message") or ev.get("error") or ev.get("text") or "error")[:300]
                    if on_progress is not None:
                        try:
                            on_progress(_stage_from_event(ev))
                        except Exception:
                            pass
                rc = proc.wait()
            finally:
                timer.cancel()
                try:
                    proc.stdout.close()
                except Exception:
                    pass
        dur = round(time.time() - p0, 1)
        if timed_out["v"]:
            return {"status": "timeout", "error": f"dsh 运行超过 {timeout} 秒已终止", "duration_s": dur}
        stderr = b"".join(err_chunks).decode("utf-8", errors="replace").strip()
        ok = rc == 0 and bool(final)
        return {"status": "ok" if ok else "error", "final": final, "error": "" if ok else (err or stderr[-300:] or f"exit code {rc}"), "duration_s": dur}
    except Exception as e:  # noqa: BLE001
        if proc is not None and proc.poll() is None:
            try:
                proc.kill()
            except Exception:
                pass
        return {"status": "error", "error": f"启动 dsh 失败: {e}", "duration_s": round(time.time() - p0, 1)}


def _fact_lines(facts: dict) -> str:
    f = []
    q = facts.get("quote") or {}
    t = facts.get("tech") or {}
    f.append(f"代码 {facts['code']} {facts.get('name') or ''}")
    if q:
        f.append(
            f"  实时行情({q.get('time') or '—'}): 现价 {q.get('price')}，今日 {q.get('pct')}%（{q.get('change')}），开 {q.get('open')} 高 {q.get('high')} 低 {q.get('low')}，"
            f"昨收 {q.get('prev_close')}，成交额 {q.get('amount_wan')} 万元，换手率 {q.get('turnover')}%"
        )
    else:
        f.append("  实时行情：数据缺失")
    if t:
        mac = t.get("macd") or {}
        f.append(
            f"  技术面({t.get('as_of')}, {t.get('bars')}根日K): 收 {t.get('last')} ({t.get('pct')}%)；MA5 {t.get('ma5')} MA10 {t.get('ma10')} MA20 {t.get('ma20')} MA60 {t.get('ma60')} → {t.get('ma_align')}；"
            f"vsMA20 {t.get('vs_ma20_pct')}% vsMA60 {t.get('vs_ma60_pct')}%；MACD DIF {mac.get('dif')} DEA {mac.get('dea')} 柱 {mac.get('hist')}（前值 {mac.get('hist_prev')}）；"
            f"RSI14 {t.get('rsi14')}；量比(当日/前5日均量) {t.get('vol_ratio5')}；近5/20/60日 {t.get('ret5')}%/{t.get('ret20')}%/{t.get('ret60')}%；"
            f"20日区间位置 {t.get('pos20_pct')}%（低 {t.get('low20')} 高 {t.get('high20')}）；60日低/高 {t.get('low60')}/{t.get('high60')}"
        )
        rec = t.get("recent") or []
        if rec:
            f.append("  最近日K: " + "；".join(f"{r['date']} {r['close']} ({r.get('pct')}%)" for r in rec))
    else:
        f.append("  技术面：K线获取失败或数据不足（数据缺失）")
    if facts.get("note"):
        f.append(f"  关注备注: {facts['note']}")
    return "\n".join(f)


def _task_prompt(date: str, facts_list: list[dict]) -> str:
    codes_block = "\n".join(f"【{x['code']} {x.get('name') or ''}】" for x in facts_list)
    data_block = "\n\n".join(_fact_lines(x) for x in facts_list)
    market_block = ""
    try:
        brief = MK._market_brief(MK.latest_snapshot())
        if brief:
            market_block = brief + "\n\n"
    except Exception:  # noqa: BLE001
        market_block = ""
    return (
        f"你是个人股票观察台的 dsh 内核投研助手。今天是 {date}。下面给出 {len(facts_list)} 只观察股的实时行情与日K技术指标（东方财富/腾讯，前复权）。\n"
        "每只股票的分析需结合当日大盘环境（若下附市场快照）判断相对强弱；市场快照缺失时不要臆造大盘数据。\n"
        "请对每只股票【分别】给出独立分析，不要合并、不要遗漏。输出必须严格按以下格式：每只股票先单独一行标题（原样照抄下面的标题行，只允许这几种字符），再写正文：\n"
        f"{codes_block}\n\n"
        "每只股票正文用 Markdown，固定四个小节：\n"
        "## 结论\n（一句话：偏强观察 / 中性观察 / 偏弱回避 三选一 + 核心依据，不得承诺收益或预测确定性涨跌）\n"
        "## 技术面\n（均线排列、现价与MA20/MA60关系、MACD 多空与柱变化、RSI14 区间、量比、20日区间位置、近5/20/60日涨跌；只用给定数字，缺失写「数据缺失」）\n"
        "## 关键位与情景\n（支撑位：20日低点/MA20；压力位：20日高点；给出向上观察条件「若放量站上X…」与向下风险条件「若跌破Y…」，用价位区间表述）\n"
        "## 风险与观察点\n（2-3 条，含技术面失效条件与仓位/情绪风险）\n\n"
        "硬性红线：只做分析研判，不给具体买卖金额指令、不下单、不承诺收益、不预测确定性涨跌；最后每只股票段落末尾单独一行写：以上仅供参考，不构成投资建议。\n\n"
        "【市场环境】\n"
        f"{market_block or '（当日市场快照缺失）'}\n\n"
        "【股票数据】\n"
        f"{data_block}"
    )


_SECTION_RE = re.compile(r"(?m)^【(\d{6})\s*([^】\n]*)】\s*$")


def _split_sections(text: str, codes: list[str]) -> dict[str, str]:
    """按【代码 名称】标题行拆分每只股票的分析正文；容忍模型加了粗体 **【...】** 之类的轻微装饰。"""
    clean = re.sub(r"(?m)^\s*\*\*(【.*】)\*\*\s*$", r"\1", text or "")
    clean = re.sub(r"(?m)^\s*#{1,4}\s*(【\d{6}[^】]*】)\s*$", r"\1", clean)
    matches = list(_SECTION_RE.finditer(clean))
    out: dict[str, str] = {}
    for i, m in enumerate(matches):
        code = m.group(1)
        if code not in codes or code in out:
            continue
        start = m.end()
        end = matches[i + 1].start() if i + 1 < len(matches) else len(clean)
        body = clean[start:end].strip()
        out[code] = body
    return out


def _chunks(seq: list, n: int):
    return [seq[i : i + n] for i in range(0, len(seq), n)]


def _save_analyses(parsed: dict[str, str], name_by_code: dict[str, str], date: str, run_id: str, model: str) -> list[dict]:
    saved = []
    with _LOCK:
        items = _read("analyses.json", [])
        next_id = max([a.get("id", 0) for a in items], default=0) + 1
        for code, body in parsed.items():
            rec = {
                "id": next_id,
                "date": date,
                "code": code,
                "name": name_by_code.get(code) or code,
                "content": body,
                "created_at": _now_str(),
                "run_id": run_id,
                "model": model,
            }
            items.append(rec)
            saved.append(rec)
            next_id += 1
        _write("analyses.json", items)
    return saved


def _bg_analyze(job_id: str, codes: list[str], source: str) -> None:
    job = _JOBS[job_id]
    date = job["date"]
    try:
        all_stocks = {s["code"]: s for s in _stocks()}
        targets = [all_stocks[c] for c in codes if c in all_stocks]
        facts_list = []
        for s in targets:
            q = _quote(s["code"])
            tech = _stock_tech(s["code"])
            facts_list.append({"code": s["code"], "name": s.get("name") or (q or {}).get("name") or s["code"], "note": s.get("note") or "", "quote": q, "tech": tech, "as_of": date})
        name_by_code = {f["code"]: f["name"] for f in facts_list}
        parsed: dict[str, str] = {}
        errors: list[str] = []
        batches = _chunks(facts_list, _BATCH)
        t0 = time.time()
        for bi, batch in enumerate(batches):
            prefix = f"第 {bi + 1}/{len(batches)} 批：" if len(batches) > 1 else ""
            labels = "、".join(f"{x['name']}" for x in batch)
            with _JOBS_LOCK:
                job["stage"] = f"{prefix}分析 {labels}…"

            def on_prog(stage: str, prefix=prefix, labels=labels):
                with _JOBS_LOCK:
                    if stage:
                        job["stage"] = f"{prefix}{labels} · {stage}"

            res = _run_dsh_text(_task_prompt(date, batch), timeout=360, on_progress=on_prog)
            if res.get("status") != "ok":
                errors.append(f"第 {bi + 1} 批失败：{res.get('error') or res.get('status')}")
                continue
            got = _split_sections(res.get("final") or "", [x["code"] for x in batch])
            parsed.update(got)
            missing = [x["code"] for x in batch if x["code"] not in got]
            if missing and not got:
                errors.append(f"第 {bi + 1} 批输出没有按【代码】格式分段，已跳过：{','.join(missing)}")
        missing_all = [f["code"] for f in facts_list if f["code"] not in parsed]
        saved = _save_analyses(parsed, name_by_code, date, job_id, "dsh 默认模型 (deepseek-flash)") if parsed else []
        dur = round(time.time() - t0, 1)
        with _JOBS_LOCK:
            job.update(
                {
                    "status": "ok" if parsed else "error",
                    "stage": "完成" if parsed else "失败",
                    "results": [{"code": r["code"], "name": r["name"], "id": r["id"], "content": r["content"]} for r in saved],
                    "missing": missing_all,
                    "error": "；".join(errors) if (errors and not parsed) else "",
                    "warnings": errors,
                    "duration_s": dur,
                    "finished_at": _now_str(),
                }
            )
    except Exception as e:  # noqa: BLE001
        with _JOBS_LOCK:
            job.update({"status": "error", "stage": "失败", "error": f"分析异常: {type(e).__name__}: {str(e)[:200]}", "finished_at": _now_str()})
    with _LOCK:
        runs = _read("runs.json", [])
        runs.insert(0, {"job_id": job_id, "date": date, "codes": codes, "source": source, "status": job.get("status"), "duration_s": job.get("duration_s"), "created_at": job.get("created_at"), "warnings": job.get("warnings") or []})
        _write("runs.json", runs[:50])


def _start_job(codes: list[str], source: str = "manual") -> dict:
    with _JOBS_LOCK:
        running = [j for j in _JOBS.values() if j.get("status") == "running"]
        if running:
            j = running[0]
            return {"job_id": j["job_id"], "status": "running", "stage": j.get("stage"), "reused": True}
    job_id = uuid.uuid4().hex[:12]
    job = {"job_id": job_id, "status": "running", "stage": "准备股票数据…", "created_at": _now_str(), "date": _today(), "codes": codes, "source": source, "results": [], "missing": [], "error": "", "duration_s": None}
    with _JOBS_LOCK:
        _JOBS[job_id] = job
        if len(_JOBS) > _JOBS_KEEP:
            for k in list(_JOBS.keys())[:-_JOBS_KEEP]:
                if _JOBS[k].get("status") != "running":
                    _JOBS.pop(k, None)
    threading.Thread(target=_bg_analyze, args=(job_id, codes, source), daemon=True, name=f"stock-dsh-{job_id}").start()
    return {"job_id": job_id, "status": "running", "stage": job["stage"]}


def _config() -> dict:
    cfg = _read("config.json", {})
    return {"auto_enabled": bool(cfg.get("auto_enabled", False)), "auto_time": cfg.get("auto_time") or "15:10", "last_auto_date": cfg.get("last_auto_date") or ""}


def _scheduler_loop() -> None:
    """交易日定时自动分析：周一到周五，到达 auto_time 后每个自然日只自动跑一次。"""
    while True:
        try:
            time.sleep(30)
            cfg = _config()
            if not cfg["auto_enabled"]:
                continue
            now = _now()
            if now.weekday() >= 5:
                continue
            if now.strftime("%H:%M") < cfg["auto_time"]:
                continue
            if cfg.get("last_auto_date") == now.strftime("%Y-%m-%d"):
                continue
            with _JOBS_LOCK:
                if any(j.get("status") == "running" for j in _JOBS.values()):
                    continue
            codes = [s["code"] for s in _stocks()]
            if not codes:
                continue
            if not DSH._api_key():
                continue
            # 先标记今日已自动执行，避免失败后每 30 秒重复触发
            _write("config.json", {**cfg, "last_auto_date": now.strftime("%Y-%m-%d")})
            _start_job(codes, source="auto")
        except Exception:
            continue


# --------------------------------------------------------------------------- endpoints
def setup(registrar: BackendExtensionRegistrar) -> None:
    router = APIRouter(prefix="/api/custom/stock-desk", tags=["custom-stock-desk"])

    @router.get("/health")
    def health() -> dict:
        return {"ok": True, "time": _now_str(), "data_root": str(_root())}

    @router.get("/stocks")
    def list_stocks() -> dict:
        return {"ok": True, "items": stocks_payload(), "fetched_at": _now_str()}

    @router.post("/stocks")
    async def add_stock(request: Request) -> JSONResponse:
        body = await request.json()
        code = str(body.get("code") or "").strip()
        if not re.fullmatch(r"\d{6}", code):
            return JSONResponse({"ok": False, "error": "股票代码必须是 6 位数字"}, status_code=400)
        q = _quote(code)
        if not q or not q.get("name"):
            return JSONResponse({"ok": False, "error": f"未取到 {code} 的行情（请确认是 A 股 6 位代码，如 600519 / 000001 / 300750）"}, status_code=400)
        note = str(body.get("note") or "").strip()
        with _LOCK:
            items = _stocks()
            cur = next((s for s in items if s["code"] == code), None)
            if cur:
                cur.update({"name": q["name"], "note": note or cur.get("note", ""), "updated_at": _now_str()})
                action = "updated"
            else:
                items.append({"code": code, "name": q["name"], "note": note, "created_at": _now_str()})
                action = "created"
            _write("stocks.json", items)
        return JSONResponse({"ok": True, "action": action, "code": code, "name": q["name"]})

    @router.post("/stocks/delete")
    async def delete_stock(request: Request) -> dict:
        body = await request.json()
        code = str(body.get("code") or "").strip()
        with _LOCK:
            _write("stocks.json", [s for s in _stocks() if s["code"] != code])
        return {"ok": True}

    @router.post("/analyze")
    async def analyze(request: Request) -> JSONResponse:
        try:
            body = await request.json()
        except Exception:
            body = {}
        codes = body.get("codes") or [s["code"] for s in _stocks()]
        if isinstance(codes, str):
            codes = [c.strip() for c in codes.split(",") if c.strip()]
        owned = {s["code"] for s in _stocks()}
        codes = [c for c in codes if c in owned]
        if not codes:
            return JSONResponse({"ok": False, "error": "还没有观察股，请先添加股票代码"}, status_code=400)
        res = _start_job(codes, source="manual")
        return JSONResponse({"ok": True, **res}, status_code=202 if not res.get("reused") else 200)

    @router.get("/analyze/{job_id}")
    def analyze_status(job_id: str) -> JSONResponse:
        with _JOBS_LOCK:
            job = _JOBS.get(job_id)
            snap = dict(job) if job else None
        if not snap:
            return JSONResponse({"ok": False, "error": "任务不存在或已过期（后端重启会丢失进行中的任务）"}, status_code=404)
        snap["ok"] = True
        return JSONResponse(snap)

    @router.get("/analyses")
    def analyses(code: str = Query(""), date: str = Query(""), limit: int = Query(60)) -> dict:
        items = _read("analyses.json", [])
        if code:
            items = [a for a in items if a.get("code") == code]
        if date:
            items = [a for a in items if a.get("date") == date]
        # 按日期倒序、同日按 id 倒序
        items = sorted(items, key=lambda a: (a.get("date") or "", a.get("id") or 0), reverse=True)[: max(1, limit)]
        for a in items:
            a["snippet"] = " ".join((a.get("content") or "").replace("\n", " ").split())[:120]
        return {"ok": True, "items": items}

    @router.post("/analyses/delete")
    async def delete_analysis(request: Request) -> dict:
        body = await request.json()
        aid = body.get("id")
        with _LOCK:
            _write("analyses.json", [a for a in _read("analyses.json", []) if str(a.get("id")) != str(aid)])
        return {"ok": True}

    @router.get("/config")
    def get_config() -> dict:
        return {"ok": True, **_config()}

    @router.post("/config")
    async def save_config(request: Request) -> JSONResponse:
        body = await request.json()
        cur = _config()
        t = str(body.get("auto_time") or cur["auto_time"]).strip()
        if not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", t):
            return JSONResponse({"ok": False, "error": "定时时间格式应为 HH:MM，如 15:10"}, status_code=400)
        cfg = {"auto_enabled": bool(body.get("auto_enabled", cur["auto_enabled"])), "auto_time": t, "last_auto_date": cur.get("last_auto_date") or ""}
        _write("config.json", cfg)
        return JSONResponse({"ok": True, **cfg})

    @router.get("/runs")
    def runs(limit: int = Query(10)) -> dict:
        return {"ok": True, "items": _read("runs.json", [])[: max(1, limit)]}

    registrar.include_router(router)


def startup(context: ExtensionContext) -> None:
    global _DIR, _SCHED_STARTED
    try:
        _DIR = Path(context.data_dir) / "stock_desk"
        _root()
    except Exception:
        _DIR = None
    if not _SCHED_STARTED:
        _SCHED_STARTED = True
        threading.Thread(target=_scheduler_loop, daemon=True, name="stock-desk-scheduler").start()