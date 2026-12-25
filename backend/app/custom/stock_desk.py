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
import urllib.parse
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
    ks = k.get("klines") or []
    tech = FD.compute_tech(ks)
    if tech:
        tech["kline_name"] = k.get("name")
        tech["src"] = {"eastmoney": "东财日K·前复权", "tencent": "腾讯日K·前复权", "sina": "新浪日K"}.get(k.get("src") or "", k.get("src") or "")
        closes = [float(x["close"]) for x in ks if x.get("close") is not None]
        if len(closes) >= 11:
            tech["ret10"] = round((closes[-1] / closes[-11] - 1) * 100, 2)
        vols = [float(x.get("volume") or 0) for x in ks]
        if len(vols) >= 20:
            v5 = sum(vols[-5:]) / 5.0
            v20 = sum(vols[-20:]) / 20.0
            tech["vol5_vol20"] = round(v5 / v20, 2) if v20 > 0 else None
        tech["last_date"] = ks[-1].get("date") if ks else None
    return tech


def _search_stocks(q: str, limit: int = 10) -> list[dict]:
    """腾讯 smartbox 搜索 A 股（名称/拼音/代码），只保留沪深北 A 股。"""
    q = (q or "").strip()
    if not q:
        return []
    url = "https://smartbox.gtimg.cn/s3/?v=2&q=" + urllib.parse.quote(q) + "&t=all"
    try:
        req = UReq(url, headers={"User-Agent": "Mozilla/5.0", "Referer": "https://gu.qq.com/"})
        raw = urlopen(req, timeout=8).read().decode("gbk", errors="replace")
    except Exception:
        return []
    m = re.search(r'v_hint="(.*)"', raw)
    if not m or not m.group(1):
        return []
    try:
        payload = json.loads('"' + m.group(1).replace('"', '\\"') + '"')
    except Exception:
        payload = m.group(1)
    out: list[dict] = []
    seen: set[str] = set()
    for item in payload.split("^"):
        parts = item.split("~")
        if len(parts) < 5:
            continue
        market, code, name, pinyin, kind = parts[0], parts[1], parts[2], parts[3], parts[4]
        if market not in ("sh", "sz", "bj") or not re.fullmatch(r"\d{6}", code):
            continue
        if not kind.startswith("GP-A") and not kind.startswith("GP-"):
            continue
        if kind == "GP" or code in seen:
            continue
        seen.add(code)
        out.append({"code": code, "name": name, "pinyin": pinyin, "market": market, "kind": kind})
        if len(out) >= limit:
            break
    return out


def _prev_conclusion(code: str, date: str) -> dict | None:
    """该股上一交易日（最近一条早于 date）的分析记录与结论行。"""
    items = [a for a in _read("analyses.json", []) if a.get("code") == code and (a.get("date") or "") < date]
    if not items:
        return None
    items.sort(key=lambda a: ((a.get("date") or ""), a.get("id") or 0))
    a = items[-1]
    content = a.get("content") or ""
    m = re.search(r"##\s*结论\s*\n+(.+)", content)
    line = (m.group(1).strip() if m else " ".join(content.strip().splitlines()[:1])).strip()
    line = re.sub(r"^[-*>\s]+", "", line)[:200]
    return {"date": a.get("date"), "conclusion": line, "id": a.get("id")}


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
    # 成本控制：纯文本分析任务同样走 low 思考强度 + 关闭通用工具，避免误调 pwsh/文件工具
    lean_patch = DSH._DSH_HOME / "stock_desk_lean.patch.yml"
    lean_patch.write_text(DSH._lean_patch_text(), encoding="utf-8")
    cmd = [node, str(dsh), "--patch", str(lean_patch), "--profile", "headless", "--json", "-"]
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
            f"RSI14 {t.get('rsi14')}；量比(当日/前5日均量) {t.get('vol_ratio5')}；5日均量/20日均量 {t.get('vol5_vol20')}；"
            f"近5/10/20/60日涨跌 {t.get('ret5')}%/{t.get('ret10')}%/{t.get('ret20')}%/{t.get('ret60')}%；"
            f"20日区间位置 {t.get('pos20_pct')}%（低 {t.get('low20')} 高 {t.get('high20')}）；60日低/高 {t.get('low60')}/{t.get('high60')}"
        )
        rec = t.get("recent") or []
        if rec:
            f.append("  最近日K: " + "；".join(f"{r['date']} {r['close']} ({r.get('pct')}%)" for r in rec))
    else:
        f.append("  技术面：K线获取失败或数据不足（数据缺失）")
    prev = facts.get("prev")
    if prev:
        f.append(f"  上一交易日结论（{prev.get('date')}）: {prev.get('conclusion')}")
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
        "若该股写有「上一交易日结论」，请先对照：延续上一判断时说明「较昨日延续」；若结论与上一日相反（如昨日偏强观察今日偏弱回避，或反之），必须在结论开头写明「较昨日转向」并写出触发条件（哪个价位/指标/量能变化导致）。\n"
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


def _notify(job: dict, saved: list[dict], source: str) -> None:
    """可选完成通知：环境变量 NOTIFY_WEBHOOK 或 config.json 的 notify_webhook（飞书/企业微信 文本消息格式）。"""
    cfg = _read("config.json", {})
    url = (os.environ.get("NOTIFY_WEBHOOK") or cfg.get("notify_webhook") or "").strip()
    if not url:
        return
    label = "自动" if source == "auto" else "手动"
    lines = [f"【个股观察台】{job.get('date')} {label}逐股分析 {job.get('status')}：{len(saved)} 只"]
    for r in saved:
        c = r.get("content") or ""
        m = re.search(r"##\s*结论\s*\n+(.+)", c)
        concl = (m.group(1).strip() if m else "")[:90]
        lines.append(f"- {r.get('name')}({r.get('code')})：{concl or '已生成'}")
    if job.get("warnings"):
        lines.append("提示：" + "；".join(str(x) for x in job["warnings"])[:200])
    if job.get("error"):
        lines.append("错误：" + str(job["error"])[:200])
    lines.append("查看：http://127.0.0.1:3018/stock-desk")
    body = json.dumps({"msgtype": "text", "text": {"content": "\n".join(lines)}}, ensure_ascii=False).encode("utf-8")
    try:
        req = UReq(url, data=body, headers={"Content-Type": "application/json"}, method="POST")
        urlopen(req, timeout=8).read()
    except Exception:
        pass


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
            facts_list.append({"code": s["code"], "name": s.get("name") or (q or {}).get("name") or s["code"], "note": s.get("note") or "", "quote": q, "tech": tech, "prev": _prev_conclusion(s["code"], date), "as_of": date})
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
                with _JOBS_LOCK:
                    job["stage"] = f"{prefix}第 1 次失败，重试中…"
                res = _run_dsh_text(_task_prompt(date, batch), timeout=360, on_progress=on_prog)
            if res.get("status") != "ok":
                errors.append(f"第 {bi + 1} 批失败（已重试 1 次）：{res.get('error') or res.get('status')}")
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
        runs.insert(0, {"job_id": job_id, "date": date, "codes": codes, "source": source, "status": job.get("status"), "duration_s": job.get("duration_s"), "created_at": job.get("created_at"), "finished_at": job.get("finished_at"), "warnings": job.get("warnings") or [], "error": job.get("error") or ""})
        _write("runs.json", runs[:50])
    try:
        _notify(job, [{"code": r["code"], "name": r["name"], "content": r["content"]} for r in saved], source)  # type: ignore[name-defined]
    except Exception:
        pass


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


def _scheduler_tick() -> str:
    """调度一次：返回 skip 原因或 started/``busy``。启动时也会调用，实现关机/休眠后的当日补跑。"""
    cfg = _config()
    if not cfg["auto_enabled"]:
        return "disabled"
    now = _now()
    if now.weekday() >= 5:
        return "weekend"
    if now.strftime("%H:%M") < cfg["auto_time"]:
        return "not_due"
    today = now.strftime("%Y-%m-%d")
    if cfg.get("last_auto_date") == today:
        return "already_ran"
    with _JOBS_LOCK:
        if any(j.get("status") == "running" for j in _JOBS.values()):
            return "busy"
    codes = [s["code"] for s in _stocks()]
    if not codes:
        return "no_stocks"
    if not DSH._api_key():
        return "no_key"
    _write("config.json", {**cfg, "last_auto_date": today, "last_auto_at": _now_str()})
    _start_job(codes, source="auto")
    return "started"


def _scheduler_loop() -> None:
    """交易日定时自动分析：周一到周五，到达 auto_time 后每个自然日只自动跑一次；启动时先补跑一次。"""
    while True:
        try:
            _scheduler_tick()
        except Exception:
            pass
        time.sleep(30)


# --------------------------------------------------------------------------- endpoints
_KADV_JOBS: dict[str, dict] = {}
_KADV_LOCK = threading.Lock()


def _intraday_brief(code: str) -> str:
    """当日分时要点（给个股技术建议用）：均价、现价相对均价、开盘30分钟量占比、分时高低点时间。"""
    try:
        d = FD.fetch_intraday(code, 1)
        day = d["days"][0]
        pts = day.get("points") or []
        if len(pts) < 2:
            return "分时数据缺失"
        last = pts[-1]
        pc = day.get("prev_close")
        first30 = [p for p in pts if p["t"] <= "10:00"]
        v30 = sum(p["vol"] for p in first30)
        tot = last.get("cum_vol") or sum(p["vol"] for p in pts)
        hi = max(pts, key=lambda p: p["price"])
        lo = min(pts, key=lambda p: p["price"])
        avg = last.get("avg")
        parts = [
            f"日期 {day['date']}，已交易 {len(pts)} 分钟（最后 {last['t']}）",
            f"现价 {last['price']}，均价 {avg}，现价相对均价 {'上方' if avg and last['price'] >= avg else '下方'}（{round((last['price'] / avg - 1) * 100, 2) if avg else '—'}%）",
            f"分时最高 {hi['price']}（{hi['t']}），最低 {lo['price']}（{lo['t']}）",
            f"开盘30分钟成交量 {round(v30 / 10000, 2)} 万手，占当前累计成交量 {round(v30 / tot * 100, 1) if tot else '—'}%（越高说明量能越集中在早盘）",
        ]
        return "；".join(parts) + "。"
    except Exception as e:  # noqa: BLE001
        return f"分时数据缺失（{type(e).__name__}）"


def _stock_kline_prompt(code: str, name: str, data: dict, note: str = "") -> str:
    rt = data.get("realtime") or {}
    t = data.get("tech") or {}
    ks = data.get("klines") or []
    mac = t.get("macd") or {}
    rows = "\n".join(
        f"{x['date']} 开{x['open']} 高{x['high']} 低{x['low']} 收{x['close']} 涨跌{x.get('pct')}% 量{x.get('volume')}手" + (f" 额{x.get('amount')}" if x.get("amount") else "") + (" [实时]" if x.get("live") else "")
        for x in ks[-25:]
    )
    return (
        f"你是个人股票观察台的 A 股技术分析专家。今天 {_today()}。\n"
        f"分析对象：{name}（{code}）{('；用户观察备注：' + note) if note else ''}。\n\n"
        "【实时行情（腾讯）】\n"
        f"现价 {rt.get('price')}，涨跌 {rt.get('pct')}%（{rt.get('change')}），今开 {rt.get('open')}，最高 {rt.get('high')}，最低 {rt.get('low')}，昨收 {rt.get('prev_close')}，"
        f"成交量 {rt.get('volume')} 手，成交额 {rt.get('amount_wan')} 万元，换手率 {rt.get('turnover')}%，行情时间 {rt.get('time')} {rt.get('raw_time') or ''}，"
        f"{'已并入今日实时K线' if data.get('live_bar') else '今日尚未开盘/无实时bar，使用最近交易日收盘K线'}。\n\n"
        "【当日分时要点】\n" + _intraday_brief(code) + "\n\n"
        "【日K技术指标（前复权，含实时bar）】\n"
        f"K线日期 {t.get('as_of')}，共 {t.get('bars')} 根；收 {t.get('last')}（{t.get('pct')}%）；MA5 {t.get('ma5')} MA10 {t.get('ma10')} MA20 {t.get('ma20')} MA60 {t.get('ma60')} → {t.get('ma_align')}；"
        f"vsMA20 {t.get('vs_ma20_pct')}% vsMA60 {t.get('vs_ma60_pct')}%；MACD DIF {mac.get('dif')} DEA {mac.get('dea')} 柱 {mac.get('hist')}（前值 {mac.get('hist_prev')}）；"
        f"RSI14 {t.get('rsi14')}；量比(当日量/前5日均量) {t.get('vol_ratio5')}；近5/20/60日 {t.get('ret5')}%/{t.get('ret20')}%/{t.get('ret60')}%；"
        f"20日区间位置 {t.get('pos20_pct')}%（低 {t.get('low20')} 高 {t.get('high20')}）；60日低/高 {t.get('low60')}/{t.get('high60')}。\n\n"
        "【最近日K（成交量单位：手）】\n" + rows + "\n\n"
        "请只依据以上数据，用中文 Markdown 输出，固定结构（第一行必须用「偏强观察 / 中性观察 / 偏弱回避」三选一）：\n"
        "## 技术结论\n（一行：偏强观察 / 中性观察 / 偏弱回避 三选一 + 核心依据 2-3 点；不预测确定性涨跌、不承诺收益）\n"
        "## 趋势与均线\n## 动能（MACD / RSI）\n## 量能\n（量比、今日成交量相对5日均量、分时量能是否集中在早盘、量价配合）\n"
        "## 关键位与情景\n（支撑：MA20 / 20日低点；压力：20日高点；写「若放量站上X…」「若跌破Y…」，给出参考价位）\n"
        "## 风险与观察点\n（2-4 条：含 A 股 T+1、涨跌停/异动、行业与大盘数据缺失等）\n"
        "## 操作参考\n（只给观察/分批/止盈止损的参考条件与仓位节奏原则，不给具体金额指令、不下单）\n\n"
        "硬性红线：只用给定数字，缺失写「数据缺失」；不编造消息面、财务、行业数据；不下单、不承诺收益；结尾单独一行写：以上仅供参考，不构成投资建议。"
    )


def _bg_kline_advice(job_id: str, code: str, name: str, note: str, data: dict) -> None:
    job = _KADV_JOBS[job_id]
    try:
        res = _run_dsh_text(_stock_kline_prompt(code, name, data, note), timeout=240)
        if res.get("status") != "ok":
            with _KADV_LOCK:
                job.update({"status": "error", "error": res.get("error") or res.get("status") or "dsh 失败", "finished_at": _now_str()})
            return
        final = (res.get("final") or "").strip()
        date = _today()
        with _LOCK:
            items = _read("analyses.json", [])
            rec = {
                "id": max([a.get("id", 0) for a in items], default=0) + 1,
                "date": date, "code": code, "name": name, "content": final, "created_at": _now_str(),
                "run_id": f"kline-advice-{job_id}", "model": "dsh-kline-technical", "kind": "kline_advice",
            }
            items.append(rec)
            _write("analyses.json", items)
        with _KADV_LOCK:
            job.update({"status": "ok", "content": final, "advice_id": rec["id"], "duration_s": res.get("duration_s"), "finished_at": _now_str()})
    except Exception as e:  # noqa: BLE001
        with _KADV_LOCK:
            job.update({"status": "error", "error": f"{type(e).__name__}: {str(e)[:200]}", "finished_at": _now_str()})


def setup(registrar: BackendExtensionRegistrar) -> None:
    router = APIRouter(prefix="/api/custom/stock-desk", tags=["custom-stock-desk"])

    @router.get("/health")
    def health() -> dict:
        return {"ok": True, "time": _now_str(), "data_root": str(_root())}

    @router.get("/search")
    def search_stocks(q: str = Query("")) -> dict:
        return {"ok": True, "items": _search_stocks(q)}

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

    @router.get("/kline")
    def kline(code: str = Query(""), days: int = Query(365), fqt: int = Query(1)) -> JSONResponse:
        code = code.strip()
        if not re.fullmatch(r"\d{6}", code):
            return JSONResponse({"ok": False, "error": "股票代码必须是 6 位数字"}, status_code=400)
        try:
            data = FD.fetch_kline_live(code, days, fqt)
        except Exception as e:  # noqa: BLE001
            return JSONResponse({"ok": False, "error": f"K线获取失败: {e}"}, status_code=502)
        if not data.get("klines"):
            return JSONResponse({"ok": False, "error": "没有取到该股票的K线"}, status_code=404)
        return JSONResponse({"ok": True, **data})

    @router.get("/intraday")
    def intraday(code: str = Query(""), days: int = Query(5)) -> JSONResponse:
        code = code.strip()
        if not re.fullmatch(r"\d{6}", code):
            return JSONResponse({"ok": False, "error": "股票代码必须是 6 位数字"}, status_code=400)
        try:
            data = FD.fetch_intraday(code, days)
        except ValueError as e:
            return JSONResponse({"ok": False, "error": str(e)}, status_code=404)
        except Exception as e:  # noqa: BLE001
            return JSONResponse({"ok": False, "error": f"分时获取失败: {e}"}, status_code=502)
        return JSONResponse({"ok": True, **data})

    @router.post("/kline/advice")
    async def stock_kline_advice(request: Request) -> JSONResponse:
        body = await request.json()
        code = str(body.get("code") or "").strip()
        if not re.fullmatch(r"\d{6}", code):
            return JSONResponse({"ok": False, "error": "股票代码必须是 6 位数字"}, status_code=400)
        cur = next((x for x in _stocks() if x.get("code") == code), None)
        note = str(body.get("note") or (cur or {}).get("note") or "").strip()
        try:
            data = FD.fetch_kline_live(code, 120, 1)
        except Exception as e:  # noqa: BLE001
            return JSONResponse({"ok": False, "error": f"K线获取失败: {e}"}, status_code=502)
        if not data.get("klines"):
            return JSONResponse({"ok": False, "error": "没有取到该股票的K线"}, status_code=404)
        name = str(body.get("name") or (cur or {}).get("name") or data.get("name") or code)
        job_id = uuid.uuid4().hex[:12]
        with _KADV_LOCK:
            _KADV_JOBS[job_id] = {"job_id": job_id, "status": "running", "created_at": _now_str(), "code": code, "name": name, "stage": "dsh 个股技术分析中…"}
            for k in list(_KADV_JOBS.keys())[:-20]:
                if _KADV_JOBS[k].get("status") != "running":
                    _KADV_JOBS.pop(k, None)
        threading.Thread(target=_bg_kline_advice, args=(job_id, code, name, note, data), daemon=True, name=f"stock-kadv-{job_id}").start()
        return JSONResponse({"ok": True, "job_id": job_id, "status": "running"}, status_code=202)

    @router.get("/kline/advice/{job_id}")
    def stock_kline_advice_status(job_id: str) -> JSONResponse:
        with _KADV_LOCK:
            job = dict(_KADV_JOBS.get(job_id) or {})
        if not job:
            return JSONResponse({"ok": False, "error": "任务不存在或已过期"}, status_code=404)
        job["ok"] = True
        return JSONResponse(job)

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
        items = _read("runs.json", [])
        with _JOBS_LOCK:
            live = [
                {"job_id": j.get("job_id"), "date": j.get("date"), "source": j.get("source"), "status": "running", "stage": j.get("stage"), "created_at": j.get("created_at"), "duration_s": None}
                for j in _JOBS.values()
                if j.get("status") == "running"
            ]
        return {"ok": True, "items": (live + items)[: max(1, limit)]}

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