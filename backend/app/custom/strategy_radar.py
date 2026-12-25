# -*- coding: utf-8 -*-
"""策略情报站 StrategyRadar（TSP 后端扩展，自动发现加载）。

每天 20:00 定时（也可手动刷新）抓取公开策略社区的「最新帖子 / 最新仓库」：
- 聚宽 JoinQuant 社区：最新发帖列表（公开接口，先访问列表页拿会话 cookie，再低频拉 2 页）
- 果仁网学习社区：知识共享 / 公众号 / 精华 帖（公开列表接口）
- GitHub：近 10 天有推送的量化策略相关仓库（公开搜索 API，无 token 时限速 10 次/分钟，本模块只用 3 次）

只抓公开页面/公开接口、低频限速、不绕过登录与验证码；抓到的内容仅作为「策略思路候选」，
是否值得借鉴由人工判断（社区策略常见未计手续费 / 过拟合问题）。

数据落在 <DATA_DIR>/ext_data/strategy_radar/：items.json、runs.json。
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import threading
import time
import uuid
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.request import Request as UReq, urlopen

from fastapi import APIRouter, Query, Request
from fastapi.responses import JSONResponse

from app.extensions import BACKEND_EXTENSION_API_VERSION, BackendExtensionRegistrar, ExtensionContext

EXTENSION_ID = "strategy-radar.workbench"
EXTENSION_API_VERSION = BACKEND_EXTENSION_API_VERSION

try:  # requests 通常在部署环境里（GitHub 的证书链需要 certifi）
    import requests as _RQ  # type: ignore
except Exception:  # noqa: BLE001
    _RQ = None

_TZ = timedelta(hours=8)
_LOCK = threading.RLock()
_DIR: Path | None = None
_JOBS: dict[str, dict] = {}
_JOBS_LOCK = threading.Lock()
_SCHED_STARTED = False
_SCHEDULED_TIME = "20:00"
_SCHEDULED_WEEKDAYS_ONLY = False
_KEEP_ITEMS = 1200
_KEEP_RUNS = 30

_UA = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36",
    "Accept-Language": "zh-CN,zh;q=0.9",
}
_SOURCE_LABELS = {"joinquant": "聚宽社区", "guorn": "果仁社区", "github": "GitHub"}
_GUORN_TAG_LABELS = {"share": "知识共享", "elite": "精华", "wechat": "公众号文章", "activity": "活动"}


# --------------------------------------------------------------------------- storage
def _root() -> Path:
    global _DIR
    if _DIR is None:
        raise RuntimeError("strategy_radar 数据目录未初始化")
    _DIR.mkdir(parents=True, exist_ok=True)
    return _DIR


def _read(name: str, default: Any) -> Any:
    p = _root() / name
    if not p.exists():
        return default
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return default


def _write(name: str, data: Any) -> None:
    p = _root() / name
    tmp = p.with_suffix(p.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(p)


def _now() -> datetime:
    return datetime.utcnow() + _TZ


def _now_str() -> str:
    return _now().strftime("%Y-%m-%d %H:%M:%S")


def _today() -> str:
    return _now().strftime("%Y-%m-%d")


# --------------------------------------------------------------------------- http
def _get(url: str, *, headers: dict | None = None, session: Any = None, timeout: int = 20) -> tuple[int, str]:
    h = {**_UA, **(headers or {})}
    if _RQ is not None:
        r = (session or _RQ).get(url, headers=h if session is None else None, timeout=timeout)
        return r.status_code, r.text
    req = UReq(url, headers=h)
    with urlopen(req, timeout=timeout) as resp:  # noqa: S310
        return resp.status, resp.read().decode("utf-8", "ignore")


def _clean(text: str, limit: int = 220) -> str:
    t = re.sub(r"!\[[^\]]*\]\([^)]+\)", " ", text or "")  # 去图片
    t = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", t)  # 链接留文字
    t = re.sub(r"[#>*`~_\-]+", " ", t)
    t = re.sub(r"\s+", " ", t).strip()
    return t[:limit] + ("…" if len(t) > limit else "")


def _item_id(source: str, key: str) -> str:
    return hashlib.sha1(f"{source}:{key}".encode("utf-8")).hexdigest()[:16]


# --------------------------------------------------------------------------- fetchers
def fetch_joinquant(pages: int = 2, limit: int = 20) -> list[dict]:
    """聚宽社区最新发帖（cate=3）。先访问列表页拿到匿名会话 cookie，再请求公开 JSON 接口。"""
    out: list[dict] = []
    base = "https://www.joinquant.com"
    headers = {
        "Accept": "application/json, text/plain, */*",
        "Referer": f"{base}/view/community/list",
        "X-Requested-With": "XMLHttpRequest",
    }
    sess = _RQ.Session() if _RQ is not None else None
    if sess is not None:
        sess.headers.update({**_UA, **headers})
        sess.get(f"{base}/view/community/list", timeout=20)
    for page in range(1, pages + 1):
        url = f"{base}/community/post/listV2?limit={limit}&page={page}&cate=3&type=isNew"
        lst: list = []
        j: dict = {}
        for attempt in range(3):  # 聚宽接口偶发返回 data=null（风控/瞬断），退避重试
            st, body = _get(url, headers=headers, session=sess)
            if st != 200:
                raise RuntimeError(f"joinquant HTTP {st}")
            j = json.loads(body)
            lst = (j.get("data") or {}).get("list") or []
            if lst:
                break
            time.sleep(2.0 + attempt * 1.5)
        if not lst:
            if page == 1:
                raise RuntimeError(f"joinquant 空列表: {str(j)[:120]}")
            break
        for it in lst:
            tags = [str(t.get("name") or "") for t in (it.get("tagInfo") or []) if isinstance(t, dict)]
            title = str(it.get("title") or "").strip()
            if not title or "互点" in title or tags == ["通知"]:
                continue
            pid = str(it.get("postId") or "")
            if not pid:
                continue
            u = it.get("user") if isinstance(it.get("user"), dict) else {}
            out.append(
                {
                    "id": _item_id("joinquant", pid),
                    "source": "joinquant",
                    "source_label": _SOURCE_LABELS["joinquant"],
                    "title": title,
                    "summary": _clean(str(it.get("content") or "")),
                    "url": f"{base}/view/community/detail/{pid}",
                    "author": str(u.get("alias") or u.get("name") or u.get("nickName") or u.get("username") or ""),
                    "published_at": str(it.get("addTime") or ""),
                    "tags": [t for t in tags if t][:5],
                    "stats": {
                        "view": int(it.get("viewCount") or 0),
                        "reply": int(it.get("replyCount") or 0),
                        "like": int(it.get("likeCount") or 0),
                        "clone": int(it.get("backtestCloneCount") or 0),
                    },
                }
            )
        if page < pages:
            time.sleep(1.5)  # 低频限速
    return out


def _guorn_detail_brief(pid: str) -> str:
    """果仁帖子详情页是服务端渲染的，取 <div class="post-content"> 正文前 220 字做介绍。"""
    try:
        st, html = _get(f"https://guorn.com/forum/post/{pid}", headers={"Referer": "https://guorn.com/forum"}, timeout=15)
        if st != 200:
            return ""
        i = html.find('class="post-content"')
        if i < 0:
            return ""
        gt = html.find(">", i)
        seg = html[gt + 1 : gt + 1 + 12000] if gt >= 0 else html[i : i + 12000]
        seg = re.sub(r"<script[\s\S]*?</script>|<style[\s\S]*?</style>", " ", seg)
        seg = re.sub(r"<[^>]+>", " ", seg)
        seg = seg.replace("&nbsp;", " ").replace("&amp;", "&").replace("&lt;", "<").replace("&gt;", ">").replace("&quot;", '"')
        return _clean(seg)
    except Exception:  # noqa: BLE001
        return ""


def fetch_guorn(pages: int = 2) -> list[dict]:
    """果仁网学习社区帖子列表（只保留 知识共享 / 公众号文章 / 精华，过滤券商指引类使用问题）。"""
    out: list[dict] = []
    for page in range(1, pages + 1):
        url = f"https://guorn.com/forum/post/list?page={page}&_={int(time.time() * 1000)}"
        st, body = _get(url, headers={"Referer": "https://guorn.com/forum"})
        if st != 200:
            raise RuntimeError(f"guorn HTTP {st}")
        j = json.loads(body)
        lst = (j.get("data") or {}).get("post_list") or []
        if not lst:
            if page == 1:
                raise RuntimeError(f"guorn 空列表: {str(j)[:120]}")
            break
        for it in lst:
            tag = str(it.get("tag") or "")
            if tag and tag not in _GUORN_TAG_LABELS:
                continue
            title = str(it.get("title") or "").strip()
            pid = str(it.get("pid") or "")
            if not title or not pid:
                continue
            u = it.get("user") if isinstance(it.get("user"), dict) else {}
            tags = [_GUORN_TAG_LABELS.get(tag, tag)] if tag else []
            if int(it.get("elite") or 0):
                tags.insert(0, "精华")
            summary = _clean(str(it.get("content") or it.get("summary") or ""))
            if not summary and len(out) < 12:  # 列表接口不带正文：进详情页取一段简介（最多补 12 条，低频）
                summary = _guorn_detail_brief(pid)
            out.append(
                {
                    "id": _item_id("guorn", pid),
                    "source": "guorn",
                    "source_label": _SOURCE_LABELS["guorn"],
                    "title": title,
                    "summary": summary,
                    "url": f"https://guorn.com/forum/post/{pid}",
                    "author": str(u.get("username") or ""),
                    "published_at": str(it.get("create_time") or ""),
                    "tags": tags[:4],
                    "stats": {
                        "view": int(it.get("view_count") or 0),
                        "reply": int(it.get("reply_count") or 0),
                    },
                }
            )
        if page < pages:
            time.sleep(1.5)
    return out


_GITHUB_QUERIES = [
    ("量化策略", "quant strategy"),
    ("A股 量化", "stock strategy"),
]


def fetch_github(days: int = 10, per_page: int = 15) -> list[dict]:
    """GitHub 近 N 天有推送的量化策略相关仓库（公开搜索 API，只发 2 次请求，远低于匿名限速）。"""
    out: list[dict] = []
    seen: set[str] = set()
    since = _now() - timedelta(days=days)
    for q, _hint in _GITHUB_QUERIES:
        url = "https://api.github.com/search/repositories"
        params = f"?q={_urlq(q)}&sort=updated&order=desc&per_page={per_page}"
        gh_headers = {"Accept": "application/vnd.github+json", "Referer": "https://github.com"}
        token = (os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN") or "").strip()
        if token:  # 可选：设置了 GITHUB_TOKEN 时匿名限速问题消失（30 次/分钟）
            gh_headers["Authorization"] = f"Bearer {token}"
        st, body = _get(url + params, headers=gh_headers)
        if st == 403 or st == 429:
            raise RuntimeError(f"github 限流 HTTP {st}（匿名搜索限速；可在环境变量 GITHUB_TOKEN 配一个只读 token）")
        if st != 200:
            raise RuntimeError(f"github HTTP {st}")
        j = json.loads(body)
        for repo in j.get("items") or []:
            full = str(repo.get("full_name") or "")
            if not full or full in seen:
                continue
            pushed = str(repo.get("pushed_at") or "")
            try:
                dt = datetime.strptime(pushed[:19], "%Y-%m-%dT%H:%M:%S") + _TZ
            except Exception:  # noqa: BLE001
                dt = None
            if dt is not None and dt < since:
                continue
            seen.add(full)
            stars = int(repo.get("stargazers_count") or 0)
            desc = str(repo.get("description") or "")
            lang = str(repo.get("language") or "")
            if re.search(r"https?://|www\.", desc) or stars == 0 and not desc:
                continue  # 过滤带推广链接的垃圾仓库 / 完全空白的仓库
            out.append(
                {
                    "id": _item_id("github", full),
                    "source": "github",
                    "source_label": _SOURCE_LABELS["github"],
                    "title": full,
                    "summary": _clean(f"{desc} {'· ' + lang if lang else ''}", 200) or "（无描述）",
                    "url": str(repo.get("html_url") or f"https://github.com/{full}"),
                    "author": str((repo.get("owner") or {}).get("login") or ""),
                    "published_at": (dt.strftime("%Y-%m-%d %H:%M:%S") if dt else pushed[:10]),
                    "tags": [t for t in [lang, "开源"] if t],
                    "stats": {"stars": stars, "forks": int(repo.get("forks_count") or 0)},
                }
            )
        time.sleep(1.2)
    return out


def _urlq(s: str) -> str:
    from urllib.parse import quote_plus

    return quote_plus(s)


# --------------------------------------------------------------------------- refresh
def _merge(old_items: list[dict], fetched: list[dict], now: str) -> tuple[list[dict], dict]:
    by_id = {str(x.get("id")): x for x in old_items if x.get("id")}
    added = updated = 0
    for f in fetched:
        iid = f["id"]
        cur = by_id.get(iid)
        if cur is None:
            f.update({"first_seen": now, "last_seen": now, "starred": False, "status": "new", "note": ""})
            by_id[iid] = f
            added += 1
        else:
            cur.update({"summary": f.get("summary") or cur.get("summary") or "", "stats": f.get("stats") or cur.get("stats") or {},
                        "tags": f.get("tags") or cur.get("tags") or [], "title": f.get("title") or cur.get("title") or "",
                        "last_seen": now})
            updated += 1
        # published_at 固定为源站时间（首次抓到即记录）
    # 清理：GitHub 推广链接垃圾仓库、空描述仓库；同一来源同标题同时间（源站重复/转载）去重
    cleaned: list[dict] = []
    seen_key: dict[tuple, int] = {}
    for x in by_id.values():
        if x.get("source") == "github":
            sm = str(x.get("summary") or "")
            if re.search(r"https?://|www\.", sm) or sm in ("", "（无描述）"):
                continue
        key = (x.get("source"), str(x.get("title") or "").strip(), str(x.get("published_at") or "")[:16])
        if key in seen_key:
            keep = cleaned[seen_key[key]]
            if x.get("starred") and not keep.get("starred"):
                keep["starred"] = True
            continue
        seen_key[key] = len(cleaned)
        cleaned.append(x)
    items = sorted(cleaned, key=lambda x: (str(x.get("published_at") or ""), str(x.get("first_seen") or "")), reverse=True)
    return items[:_KEEP_ITEMS], {"added": added, "updated": updated}


def _do_refresh(trigger: str = "manual") -> dict:
    old = _read("items.json", [])
    fetched: list[dict] = []
    per_source: dict[str, Any] = {}
    errors: dict[str, str] = {}
    t0 = time.time()
    for key, fn in (("joinquant", fetch_joinquant), ("guorn", fetch_guorn), ("github", fetch_github)):
        s0 = time.time()
        got: list[dict] = []
        last_err = ""
        for attempt in range(3):  # 社区站点偶发超时/空数据，最多 3 次退避重试
            try:
                got = fn()
                last_err = ""
                break
            except Exception as e:  # noqa: BLE001
                last_err = f"{type(e).__name__}: {str(e)[:160]}"
                if key == "github" and "限流" in last_err:
                    break  # 限流重试无意义，直接标记失败（可配 GITHUB_TOKEN 解决）
                time.sleep(2.5 + attempt * 2.0)
        if last_err:
            errors[key] = last_err
            per_source[key] = {"count": len(got), "seconds": round(time.time() - s0, 1), "error": last_err}
        else:
            per_source[key] = {"count": len(got), "seconds": round(time.time() - s0, 1)}
        fetched.extend(got)
        time.sleep(0.8)
    now = _now_str()
    with _LOCK:
        items, extra = _merge(old, fetched, now)
        _write("items.json", items)
        run = {
            "at": now,
            "trigger": trigger,
            "duration_s": round(time.time() - t0, 1),
            "status": "ok" if not errors else ("partial" if fetched else "error"),
            "fetched": len(fetched),
            "added": extra["added"],
            "updated": extra["updated"],
            "total": len(items),
            "sources": per_source,
            "errors": errors,
        }
        runs = _read("runs.json", [])
        runs.insert(0, run)
        _write("runs.json", runs[:_KEEP_RUNS])
    return run


def _bg_refresh(job_id: str, trigger: str) -> None:
    job = _JOBS[job_id]
    try:
        run = _do_refresh(trigger)
        with _JOBS_LOCK:
            job.update({"status": "ok", "run": run, "finished_at": _now_str()})
    except Exception as e:  # noqa: BLE001
        with _JOBS_LOCK:
            job.update({"status": "error", "error": f"{type(e).__name__}: {str(e)[:200]}", "finished_at": _now_str()})


def _start_refresh(trigger: str) -> str:
    job_id = uuid.uuid4().hex[:12]
    with _JOBS_LOCK:
        _JOBS[job_id] = {"job_id": job_id, "status": "running", "trigger": trigger, "created_at": _now_str()}
        for k in list(_JOBS.keys())[:-10]:
            if _JOBS[k].get("status") != "running":
                _JOBS.pop(k, None)
    threading.Thread(target=_bg_refresh, args=(job_id, trigger), daemon=True, name=f"strategy-radar-{job_id}").start()
    return job_id


# --------------------------------------------------------------------------- scheduler
def _scheduler_tick() -> str:
    """每天 20:00 后自动抓一次；启动时也调用，实现关机/休眠后的当日补跑。"""
    now = _now()
    if _SCHEDULED_WEEKDAYS_ONLY and now.weekday() >= 5:
        return "weekend"
    if now.strftime("%H:%M") < _SCHEDULED_TIME:
        return "not_due"
    today = now.strftime("%Y-%m-%d")
    runs = _read("runs.json", [])
    if runs and str(runs[0].get("at") or "")[:10] == today:
        return "already_ran"
    with _JOBS_LOCK:
        if any(j.get("status") == "running" for j in _JOBS.values()):
            return "busy"
    _start_refresh("auto")
    return "started"


def _scheduler_loop() -> None:
    while True:
        try:
            _scheduler_tick()
        except Exception:  # noqa: BLE001
            pass
        time.sleep(30)


# --------------------------------------------------------------------------- endpoints
router = APIRouter(prefix="/api/custom/strategy-radar", tags=["strategy-radar"])


@router.get("/items")
def list_items(
    source: str = Query(""),
    range: str = Query("all"),  # all | today | 3d | 7d | starred
    q: str = Query(""),
    limit: int = Query(200),
) -> dict:
    items = _read("items.json", [])
    runs = _read("runs.json", [])
    if source:
        items = [x for x in items if x.get("source") == source]
    if range == "starred":
        items = [x for x in items if x.get("starred")]
    elif range in ("today", "3d", "7d"):
        days = {"today": 0, "3d": 2, "7d": 6}[range]
        cutoff = (_now() - timedelta(days=days)).strftime("%Y-%m-%d")
        items = [x for x in items if str(x.get("published_at") or x.get("first_seen") or "")[:10] >= cutoff]
    if q:
        kw = q.lower()
        items = [x for x in items if kw in str(x.get("title") or "").lower() or kw in str(x.get("summary") or "").lower()]
    all_items = _read("items.json", [])
    today = _today()
    stats = {
        "total": len(all_items),
        "today": sum(1 for x in all_items if str(x.get("published_at") or "")[:10] == today),
        "new_today": sum(1 for x in all_items if str(x.get("first_seen") or "")[:10] == today),
        "starred": sum(1 for x in all_items if x.get("starred")),
        "by_source": {k: sum(1 for x in all_items if x.get("source") == k) for k in _SOURCE_LABELS},
    }
    return {"ok": True, "items": items[: max(1, limit)], "matched": len(items), "stats": stats, "last_run": runs[0] if runs else None}


@router.post("/items/update")
async def update_item(request: Request) -> JSONResponse:
    body = await request.json()
    iid = str(body.get("id") or "")
    if not iid:
        return JSONResponse({"ok": False, "error": "缺少 id"}, status_code=400)
    with _LOCK:
        items = _read("items.json", [])
        hit = next((x for x in items if x.get("id") == iid), None)
        if hit is None:
            return JSONResponse({"ok": False, "error": "条目不存在"}, status_code=404)
        if "starred" in body:
            hit["starred"] = bool(body.get("starred"))
        if "status" in body:
            st = str(body.get("status") or "")
            if st not in ("new", "adopted", "ignored"):
                return JSONResponse({"ok": False, "error": "status 只能是 new/adopted/ignored"}, status_code=400)
            hit["status"] = st
        if "note" in body:
            hit["note"] = str(body.get("note") or "")[:500]
        _write("items.json", items)
    return JSONResponse({"ok": True, "item": hit})


@router.post("/refresh")
def refresh() -> JSONResponse:
    with _JOBS_LOCK:
        if any(j.get("status") == "running" for j in _JOBS.values()):
            running = next(j for j in _JOBS.values() if j.get("status") == "running")
            return JSONResponse({"ok": True, "job_id": running["job_id"], "status": "running", "reused": True}, status_code=202)
    job_id = _start_refresh("manual")
    return JSONResponse({"ok": True, "job_id": job_id, "status": "running"}, status_code=202)


@router.get("/refresh/{job_id}")
def refresh_status(job_id: str) -> JSONResponse:
    with _JOBS_LOCK:
        job = dict(_JOBS.get(job_id) or {})
    if not job:
        return JSONResponse({"ok": False, "error": "任务不存在或已过期"}, status_code=404)
    job["ok"] = True
    return JSONResponse(job)


# --------------------------------------------------------------------------- registration
def setup(registrar: BackendExtensionRegistrar) -> None:
    registrar.include_router(router)


def startup(context: ExtensionContext) -> None:
    global _DIR, _SCHED_STARTED
    try:
        _DIR = Path(context.data_dir) / "ext_data" / "strategy_radar"
        _root()
    except Exception:  # noqa: BLE001
        _DIR = None
    if not _SCHED_STARTED:
        _SCHED_STARTED = True
        threading.Thread(target=_scheduler_loop, daemon=True, name="strategy-radar-scheduler").start()