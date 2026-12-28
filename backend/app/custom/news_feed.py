"""财经快讯（可联网新闻源）— 东方财富 7×24 快讯 + 新浪财经 7×24 直播。

免费公开接口，无需 key；服务端带 40 秒内存缓存与失败时回退到旧缓存。
供前端「财经快讯」页面与股票模式 AI 助手（MCP 工具 market_news）共用。

接口：
  GET /api/custom/news-feed/sources
  GET /api/custom/news-feed/list?source=eastmoney|sina&limit=60&keyword=&important=0&force=0

免责：快讯内容来自公开财经媒体，仅作信息展示，不构成投资建议。
"""
from __future__ import annotations

import html
import json
import re
import threading
import time
import urllib.parse
import urllib.request
from datetime import datetime
from typing import Any

from fastapi import APIRouter, Query
from fastapi.responses import JSONResponse

from app.extensions import BACKEND_EXTENSION_API_VERSION, BackendExtensionRegistrar, ExtensionContext

EXTENSION_ID = "news-feed.workbench"
EXTENSION_API_VERSION = BACKEND_EXTENSION_API_VERSION

router = APIRouter(prefix="/api/custom/news-feed", tags=["news-feed"])

_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"
)
_TTL_S = 40.0
_CACHE: dict[str, dict[str, Any]] = {}
_LOCK = threading.RLock()

SOURCES: list[dict[str, str]] = [
    {"id": "eastmoney", "name": "东方财富 7×24", "desc": "东方财富全球财经快讯（A股/宏观/行业）"},
    {"id": "sina", "name": "新浪财经 7×24", "desc": "新浪财经 7×24 直播快讯"},
]

# 关键词加权：命中这些词的快讯标为「重要」
_IMPORTANT_WORDS = (
    "央行", "证监会", "国务院", "国常会", "降准", "降息", "加息", "LPR", "MLF", "逆回购",
    "财政部", "发改委", "工信部", "商务部", "关税", "制裁", "重磅", "突发", "暂停", "终止",
    "印花税", "IPO", "平准基金", "汇金", "国家队", "公募", "ETF", "北向", "主力",
)


def _now_str() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _fetch_json(url: str, referer: str = "", timeout: float = 12.0) -> Any:
    headers = {"User-Agent": _UA, "Accept": "application/json, text/plain, */*"}
    if referer:
        headers["Referer"] = referer
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        raw = r.read().decode("utf-8", errors="replace")
    return json.loads(raw)


def _clean(text: Any) -> str:
    s = str(text or "")
    s = re.sub(r"<[^>]+>", "", s)
    s = html.unescape(s)
    return re.sub(r"\s+", " ", s).strip()


def _maybe_important(title: str, summary: str, flag: bool = False) -> bool:
    if flag:
        return True
    blob = f"{title} {summary}"
    return any(w in blob for w in _IMPORTANT_WORDS)


def _split_title(text: str) -> tuple[str, str]:
    """「【标题】正文」→ (标题, 正文)。"""
    t = _clean(text)
    m = re.match(r"^【(.+?)】\s*(.*)$", t)
    if m:
        return m.group(1).strip(), m.group(2).strip()
    if len(t) <= 48:
        return t, ""
    cut = re.split(r"[。！？]", t, maxsplit=1)[0]
    return (cut[:60] + ("…" if len(cut) > 60 else "")).strip(), t[len(cut):].lstrip("。！？ ").strip()


def _fetch_eastmoney(limit: int, pages: int = 1) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    sort_end = ""
    for _ in range(max(1, min(pages, 8))):
        qs = urllib.parse.urlencode(
            {
                "client": "web",
                "biz": "web_724",
                "fastColumn": "102",
                "sortEnd": sort_end,
                "pageSize": max(1, min(limit, 100)),
                "req_trace": str(int(time.time() * 1000000)),
            }
        )
        j = _fetch_json(f"https://np-listapi.eastmoney.com/comm/web/getFastNewsList?{qs}", referer="https://kuaixun.eastmoney.com/")
        arr = ((j or {}).get("data") or {}).get("fastNewsList") or []
        if not arr:
            break
        sort_end = str(arr[-1].get("realSort") or "")
        for it in arr:
            code = str(it.get("code") or "")
            if code and code in seen:
                continue
            if code:
                seen.add(code)
            title = _clean(it.get("title") or "")
            summary = _clean(it.get("summary") or "")
            if title and summary.startswith(title):
                summary = summary[len(title):].strip()
            if not title:
                title, summary = _split_title(summary)
            if not title:
                continue
            try:
                flag = int(it.get("titleColor") or 0) != 0
            except (TypeError, ValueError):
                flag = False
            out.append(
                {
                    "id": f"em-{code}",
                    "time": str(it.get("showTime") or ""),
                    "title": title,
                    "summary": summary,
                    "url": f"https://finance.eastmoney.com/a/{code}.html" if code else "",
                    "important": _maybe_important(title, summary, flag),
                    "tags": ["东方财富"],
                }
            )
        if not sort_end:
            break
    return out


def _fetch_sina(limit: int, pages: int = 1) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for page in range(1, max(1, min(pages, 8)) + 1):
        qs = urllib.parse.urlencode(
            {
                "page": page,
                "page_size": max(1, min(limit, 50)),
                "zhibo_id": 152,
                "tag_id": 0,
                "dire": "f",
                "dpc": 1,
            }
        )
        j = _fetch_json(f"https://zhibo.sina.com.cn/api/zhibo/feed?{qs}", referer="https://finance.sina.com.cn/7x24/")
        arr = (((j or {}).get("result") or {}).get("data") or {}).get("feed", {}).get("list") or []
        if not arr:
            break
        for it in arr:
            nid = str(it.get("id") or "")
            if nid and nid in seen:
                continue
            if nid:
                seen.add(nid)
            raw = _clean(it.get("rich_text") or "")
            title, summary = _split_title(raw)
            if not title:
                continue
            url = str(it.get("docurl") or "")
            if not url:
                try:
                    ext = json.loads(it.get("ext") or "{}")
                    url = str(ext.get("docurl") or "")
                except Exception:  # noqa: BLE001
                    url = ""
            tags = [str(t.get("name")) for t in (it.get("tag") or []) if isinstance(t, dict) and t.get("name")]
            out.append(
                {
                    "id": f"sn-{nid}",
                    "time": str(it.get("create_time") or ""),
                    "title": title,
                    "summary": summary,
                    "url": url,
                    "important": _maybe_important(title, summary),
                    "tags": tags or ["新浪财经"],
                }
            )
    return out


_FETCHERS = {"eastmoney": _fetch_eastmoney, "sina": _fetch_sina}


def _get_items(source: str, limit: int, force: bool = False, pages: int = 1) -> dict[str, Any]:
    now = time.time()
    key = f"{source}:{max(1, min(pages, 8))}"
    with _LOCK:
        c = _CACHE.get(key)
        if c and not force and now - float(c.get("ts") or 0) < _TTL_S and len(c.get("items") or []) >= limit:
            return {"items": list(c["items"]), "ts": c["ts"], "cached": True, "stale": False}
    fn = _FETCHERS.get(source)
    if fn is None:
        raise ValueError(f"未知来源: {source}")
    try:
        items = fn(limit, pages)
        with _LOCK:
            _CACHE[key] = {"ts": now, "items": items}
        return {"items": items, "ts": now, "cached": False, "stale": False}
    except Exception:
        with _LOCK:
            c = _CACHE.get(key)
            if c and c.get("items"):
                return {"items": list(c["items"]), "ts": float(c.get("ts") or 0), "cached": True, "stale": True}
        raise


def query(
    source: str = "eastmoney",
    limit: int = 60,
    keyword: str = "",
    important: bool = False,
    force: bool = False,
    pages: int = 1,
) -> dict[str, Any]:
    """核心查询：返回 {source, source_name, updated_at, cached, stale, count, items}。

    pages > 1 时用游标翻页向更早时间回溯（东方财富每页 100 条、新浪每页 50 条），
    可用于回看周末/昨夜等近期但不在第一页的新闻。
    """
    src = source if source in _FETCHERS else "eastmoney"
    pg = max(1, min(int(pages or 1), 5))
    base = 100 if src == "eastmoney" else 50
    pool = base * pg
    got = _get_items(src, pool, force=force, pages=pg)
    items = got["items"]
    kw = (keyword or "").strip().lower()
    if kw:
        items = [
            x for x in items
            if kw in (x.get("title") or "").lower()
            or kw in (x.get("summary") or "").lower()
            or any(kw in str(t).lower() for t in (x.get("tags") or []))
        ]
    if important:
        items = [x for x in items if x.get("important")]
    items = items[: max(1, min(int(limit or 60), 500))]
    return {
        "ok": True,
        "source": src,
        "source_name": next((s["name"] for s in SOURCES if s["id"] == src), src),
        "updated_at": datetime.fromtimestamp(got["ts"]).strftime("%Y-%m-%d %H:%M:%S"),
        "cached": got["cached"],
        "stale": got["stale"],
        "pages": pg,
        "oldest_time": items[-1]["time"] if items else "",
        "count": len(items),
        "items": items,
        "disclaimer": "快讯来自公开财经媒体，仅作信息展示，不构成投资建议。",
    }


@router.get("/sources")
def sources() -> JSONResponse:
    return JSONResponse({"ok": True, "items": SOURCES})


@router.get("/list")
def list_news(
    source: str = Query("eastmoney"),
    limit: int = Query(60, ge=1, le=500),
    keyword: str = Query("", max_length=40),
    important: int = Query(0),
    force: int = Query(0),
    pages: int = Query(1, ge=1, le=5),
) -> JSONResponse:
    try:
        return JSONResponse(query(source=source, limit=limit, keyword=keyword, important=bool(important), force=bool(force), pages=pages))
    except Exception as e:  # noqa: BLE001
        return JSONResponse({"ok": False, "error": f"{type(e).__name__}: {str(e)[:200]}", "items": []}, status_code=502)


def setup(registrar: BackendExtensionRegistrar) -> None:
    registrar.include_router(router)


def startup(context: ExtensionContext) -> None:  # noqa: ARG001
    return None