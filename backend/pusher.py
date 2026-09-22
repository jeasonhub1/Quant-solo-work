# -*- coding: utf-8 -*-
"""每日推送 · 多通道（Server酱 / PushPlus / 企业微信 / 钉钉）

设计目标：把「每日复盘」的内容（A股日报 + 美股板块 + 美股主题 + 亚太日韩
+ 用户自定义关注）在每天指定时间推送到微信。

通道说明（均为用户自带密钥，服务端不硬编码任何凭据）：
- serverchan : Server酱 Turbo，个人微信可直接收到（需 SendKey，形如 SCT...）
- pushplus   : PushPlus，微信公众号推送（需 token）
- wecom      : 企业微信群机器人（需 webhook URL，含 key= 参数）
- dingtalk   : 钉钉群机器人（需 webhook URL，含 access_token= 参数）

约束（项目红线）：
- 只依赖标准库；推送失败不影响主流程，返回明确错误原因
- 内容取自真实行情接口，绝不编造；过长按通道上限截断
- 未配置密钥时执行 dry-run，返回将要推送的内容预览，便于用户先确认
"""

import json
import os
import re
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

BASE = Path(__file__).resolve().parent
USERS_DIR = BASE / "data" / "users"
PUSH_LOG = BASE / "data" / "push_log.json"
HKT = timezone(timedelta(hours=8))

UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"}

CHANNELS = [
    {"id": "serverchan", "name": "Server酱（个人微信）", "hint": "SendKey，形如 SCT123456xxxx",
     "url": "https://sct.ftqq.com/"},
    {"id": "pushplus", "name": "PushPlus（微信公众号）", "hint": "token，32 位字符串",
     "url": "https://www.pushplus.plus/"},
    {"id": "wecom", "name": "企业微信群机器人", "hint": "完整 webhook URL（含 key=）",
     "url": "https://work.weixin.qq.com/"},
    {"id": "dingtalk", "name": "钉钉群机器人", "hint": "完整 webhook URL（含 access_token=）",
     "url": "https://open.dingtalk.com/"},
]

# 各通道正文上限（字节，保守取值，避免被拒）
LIMITS = {"serverchan": 28000, "pushplus": 28000, "wecom": 3800, "dingtalk": 18000}

DEFAULT_CFG = {
    "enabled": False,
    "channel": "serverchan",
    "key": "",
    "time": "08:00",       # 24h，HKT
    "parts": {             # 推送内容组成
        "daily": True,     # A股日报
        "us": True,        # 美股板块
        "us_themes": True, # 美股主题
        "ap": True,        # 亚太/日韩
        "custom": True,    # 我的自定义关注
    },
    "last_push": "",      # 上次推送日期 YYYY-MM-DD（防当天重复）
}


# ────────────────────────── 配置读写 ──────────────────────────
def _safe_user(user):
    return re.sub(r"[^0-9A-Za-z_.-]", "_", str(user or "")).strip("._") or "default"


def _cfg_path(user):
    p = USERS_DIR / _safe_user(user)
    try:
        p.mkdir(parents=True, exist_ok=True)
    except Exception:
        pass
    return p / "push_config.json"


def load_config(user):
    cfg = json.loads(json.dumps(DEFAULT_CFG))
    try:
        with open(_cfg_path(user), encoding="utf-8") as f:
            saved = json.load(f)
        if isinstance(saved, dict):
            cfg["enabled"] = bool(saved.get("enabled", False))
            cfg["channel"] = str(saved.get("channel", "serverchan"))[:24]
            cfg["key"] = str(saved.get("key", ""))[:512]
            cfg["time"] = str(saved.get("time", "08:00"))[:5]
            cfg["last_push"] = str(saved.get("last_push", ""))[:16]
            p = saved.get("parts")
            if isinstance(p, dict):
                for k in cfg["parts"]:
                    cfg["parts"][k] = bool(p.get(k, True))
    except Exception:
        pass
    return cfg


def save_config(user, cfg):
    out = json.loads(json.dumps(DEFAULT_CFG))
    c = cfg if isinstance(cfg, dict) else {}
    out["enabled"] = bool(c.get("enabled", False))
    ch = str(c.get("channel", "serverchan"))
    out["channel"] = ch if ch in [x["id"] for x in CHANNELS] else "serverchan"
    out["key"] = str(c.get("key", "")).strip()[:512]
    t = str(c.get("time", "08:00")).strip()[:5]
    out["time"] = t if re.match(r"^\d{2}:\d{2}$", t) else "08:00"
    p = c.get("parts")
    if isinstance(p, dict):
        for k in out["parts"]:
            out["parts"][k] = bool(p.get(k, True))
    out["last_push"] = str(c.get("last_push", ""))[:16]
    with open(_cfg_path(user), "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=2)
    return out


def _log(entry):
    """追加推送日志（仅保留最近 200 条）。"""
    try:
        rows = []
        if PUSH_LOG.exists():
            with open(PUSH_LOG, encoding="utf-8") as f:
                rows = json.load(f)
        if not isinstance(rows, list):
            rows = []
        rows.append(entry)
        rows = rows[-200:]
        PUSH_LOG.parent.mkdir(parents=True, exist_ok=True)
        with open(PUSH_LOG, "w", encoding="utf-8") as f:
            json.dump(rows, f, ensure_ascii=False, indent=2)
    except Exception:
        pass


def push_log(limit=20):
    try:
        with open(PUSH_LOG, encoding="utf-8") as f:
            rows = json.load(f)
        return (rows or [])[-limit:]
    except Exception:
        return []


# ────────────────────────── 消息构建 ──────────────────────────
def _fp(v):
    if v is None:
        return "—"
    try:
        return "%+.2f%%" % float(v)
    except Exception:
        return "—"


def _price(v, cur=None):
    if v is None:
        return "—"
    try:
        n = float(v)
    except Exception:
        return "—"
    if cur in ("JPY", "KRW"):
        return "{:,.0f}".format(n)
    return "{:,.2f}".format(n)


def build_message(user, cfg=None):
    """按用户配置组装推送正文（纯文本 Markdown）。"""
    cfg = cfg if isinstance(cfg, dict) else load_config(user)
    parts = cfg.get("parts") or {}
    now = datetime.now(HKT)
    L = []
    # 标题按时段自适应：早间=晨报，其余=复盘（同花顺每日总结的两套模板）
    try:
        import a_session as _as
        _ses = _as.session_of(now)
        # 页面/调用方可强制指定模板（?mode=morning|evening），标题必须跟随，
        # 否则会出现「A股复盘」标题下挂「A股晨报」正文的两个 H1。
        if cfg.get("mode") in ("morning", "evening") and cfg["mode"] != _ses["mode"]:
            _ses = dict(_ses)
            _ses["mode"] = cfg["mode"]
            _ses["title"] = "A股晨报" if cfg["mode"] == "morning" else "A股复盘"
            _ses["phase"] = "盘中" if _ses.get("is_trading") else (
                "盘前" if now.hour < 9 else "盘后")
    except Exception:
        _ses = {"title": "每日复盘"}
    L.append("# %s · %s（%s）· %s" % (_ses.get("title") or "每日复盘",
                                     now.strftime("%Y-%m-%d"),
                                     _ses.get("weekday") or "",
                                     _ses.get("phase") or ""))
    L.append("> 自动生成于 %s (HKT) · 数据来自公开行情接口，仅供参考，不构成投资建议。"
             % now.strftime("%H:%M"))

    if parts.get("daily", True):
        try:
            # 同花顺风格「晨报 / 复盘」（按时段自动切换，也可用 cfg["mode"] 指定）。
            # 取数失败时回退到旧版 A股日报，保证推送不空。
            try:
                import a_session
                _embed_custom = not parts.get("custom", True)
                d = a_session.build_session_report(
                    mode=cfg.get("mode") or "auto",
                    user=user,
                    include_custom=_embed_custom,
                    skip_ap_indices=parts.get("ap", True),
                    # 默认 True：推送仍含海外小节，行为完全不变。
                    # /daily A股页传 False，把海外内容整体迁到 /overseas。
                    include_global=cfg.get("include_global", True),
                )
                md = d.get("markdown") or ""
                # a_session 自带 H1 标题；上面已有统一标题，此处去掉避免两个 H1
                if md.startswith("# "):
                    md = md.split("\n", 1)[1].lstrip("\n")
                if md and not d.get("empty"):
                    L.append("\n" + md)
                else:
                    raise RuntimeError("空快照")
            except Exception:
                import a_daily
                _embed_custom = not parts.get("custom", True)
                d = a_daily.build_daily_report(
                    user=user,
                    include_custom=_embed_custom,
                    skip_ap_indices=parts.get("ap", True),
                )
                md = d.get("markdown") or ""
                if md and not d.get("empty"):
                    L.append("\n" + md)
                else:
                    L.append("\n**A股日报**：暂无数据（%s）" % (d.get("msg") or "未生成"))
        except Exception as e:
            L.append("\n**A股日报**：暂无数据（%s）" % e)

    if parts.get("us", True):
        try:
            import markets_us
            d = markets_us.build()
            s = sorted((d.get("sectors") or []), key=lambda x: -(x.get("pct") or 0))
            if s:
                L.append("\n## 美股板块")
                for x in s[:11]:
                    L.append("- %s %s  %s" % (x.get("cn", ""), _price(x.get("last")),
                                              _fp(x.get("pct"))))
            b = d.get("benchmarks") or []
            if b:
                L.append("> 宽基：" + " / ".join(
                    "%s %s" % (x.get("cn", ""), _fp(x.get("pct"))) for x in b))
        except Exception as e:
            L.append("\n**美股板块**：暂无数据（%s）" % e)

    if parts.get("us_themes", True):
        try:
            import markets_us
            d = markets_us.build_themes()
            t = d.get("themes") or []
            if t:
                L.append("\n## 美股主题概念")
                for x in t:
                    ld = x.get("leader") or {}
                    L.append("- %s **%s**（涨%d/跌%d）领涨 %s"
                             % (x.get("cn", ""), _fp(x.get("agg_pct")),
                                x.get("up", 0), x.get("down", 0), ld.get("code", "—")))
        except Exception as e:
            L.append("\n**美股主题**：暂无数据（%s）" % e)

    # 记录「亚太 / 日韩指数」段已展示过的指数代码。用户自定义里常会配置
    # 同样的 KOSPI / 日经225，不去重的话同一指数会在一条消息里出现两次。
    _ap_shown = set()

    if parts.get("ap", True):
        try:
            import markets_ap
            d = markets_ap.build()
            idx = d.get("indices") or []
            if idx:
                L.append("\n## 亚太 / 日韩指数")
                for x in idx:
                    _ap_shown.add(str(x.get("code", "")).upper())
                    L.append("- %s **%s** %s（%s）"
                             % (x.get("cn", ""), _price(x.get("last")), _fp(x.get("pct")),
                                "盘中" if x.get("is_live") else "休市"))
        except Exception as e:
            L.append("\n**亚太指数**：暂无数据（%s）" % e)

    if parts.get("custom", True):
        try:
            import markets_custom
            c = markets_custom.load_cfg(user)
            if any((c.get(k) or []) for k in
                   ("us_themes", "us_stocks", "jp_stocks", "kr_stocks", "ap_indices")):
                d = markets_custom.build_custom(user, c)
                L.append("\n## 我的自定义关注")
                for x in (d.get("us_themes") or []):
                    L.append("- 主题【%s】**%s**（%d 只）"
                             % (x.get("cn", ""), _fp(x.get("agg_pct")),
                                x.get("member_count", 0)))
                _skipped = 0
                for key, label in (("us_stocks", "美股"), ("jp_stocks", "日股"),
                                   ("kr_stocks", "韩股"), ("ap_indices", "亚太")):
                    for x in (d.get(key) or []):
                        cur = x.get("currency")
                        if key == "ap_indices" and _ap_shown:
                            # 自定义里的指数代码形如 100.KS11，去掉前缀后比对
                            bare = str(x.get("code", "")).split(".")[-1].upper()
                            if bare in _ap_shown:
                                _skipped += 1
                                continue        # 上方亚太段已展示，避免重复
                        unit = (" " + cur) if (cur and cur != "点") else ""
                        L.append("- %s %s(%s) **%s** %s"
                                 % (label, x.get("name", ""), x.get("code", ""),
                                    _price(x.get("last"), cur) + unit, _fp(x.get("pct"))))
                if _skipped:
                    L.append("> 另有 %d 项亚太指数已在上方「亚太 / 日韩指数」展示，此处不再重复。"
                             % _skipped)
        except Exception as e:
            L.append("\n**自定义关注**：暂无数据（%s）" % e)

    L.append("\n---\n> 本消息由个人金融理财工作台自动生成，数据可能存在延迟，"
             "仅供研究参考，不构成投资建议。")
    return "\n".join(L)


# ────────────────────────── 各通道发送 ──────────────────────────
def _post(url, data=None, headers=None, timeout=15):
    body = None
    hdr = dict(UA)
    if headers:
        hdr.update(headers)
    if isinstance(data, dict):
        body = json.dumps(data, ensure_ascii=False).encode("utf-8")
        hdr["Content-Type"] = "application/json; charset=utf-8"
    elif isinstance(data, (bytes, str)):
        body = data.encode("utf-8") if isinstance(data, str) else data
        hdr.setdefault("Content-Type", "application/json; charset=utf-8")
    req = urllib.request.Request(url, data=body, headers=hdr)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read().decode("utf-8", errors="replace")


def _clip(text, channel):
    limit = LIMITS.get(channel, 28000)
    b = text.encode("utf-8")
    if len(b) <= limit:
        return text
    cut = b[:limit].decode("utf-8", errors="ignore")
    return cut + "\n\n…（内容过长已截断，完整内容请登录工作台查看）"


def send(channel, key, title, content):
    """发送推送。返回 (ok: bool, detail: str)。"""
    channel = (channel or "").lower()
    key = (key or "").strip()
    if not key:
        return False, "未配置推送密钥"
    body = _clip(content, channel)
    try:
        if channel == "serverchan":
            # https://sctapi.ftqq.com/<SENDKEY>.send
            url = "https://sctapi.ftqq.com/%s.send" % key
            r = _post(url, {"title": title[:100], "desp": body})
            try:
                j = json.loads(r)
                if j.get("code") == 0 or j.get("success"):
                    return True, "Server酱推送成功"
                return False, "Server酱返回：%s" % (j.get("message") or r[:120])
            except Exception:
                return True, "Server酱已发送（响应非 JSON：%s）" % r[:80]

        elif channel == "pushplus":
            r = _post("https://www.pushplus.plus/send",
                      {"token": key, "title": title[:100], "content": body,
                       "template": "markdown"})
            try:
                j = json.loads(r)
                if j.get("code") == 200:
                    return True, "PushPlus 推送成功"
                return False, "PushPlus 返回：%s" % (j.get("msg") or r[:120])
            except Exception:
                return True, "PushPlus 已发送（响应非 JSON：%s）" % r[:80]

        elif channel == "wecom":
            r = _post(key, {"msgtype": "markdown", "markdown": {"content": body}})
            try:
                j = json.loads(r)
                if j.get("errcode") == 0:
                    return True, "企业微信推送成功"
                return False, "企业微信返回：%s" % (j.get("errmsg") or r[:120])
            except Exception:
                return False, "企业微信响应异常：%s" % r[:120]

        elif channel == "dingtalk":
            r = _post(key, {"msgtype": "markdown",
                            "markdown": {"title": title[:100], "text": body}})
            try:
                j = json.loads(r)
                if j.get("errcode") == 0:
                    return True, "钉钉推送成功"
                return False, "钉钉返回：%s" % (j.get("errmsg") or r[:120])
            except Exception:
                return False, "钉钉响应异常：%s" % r[:120]
        else:
            return False, "不支持的推送通道：%s" % channel
    except Exception as e:
        return False, "%s 推送失败：%s" % (channel, e)


def push_user(user, force=False, dry_run=False):
    """执行一次推送。dry_run=True 时只返回预览，不真正发送。"""
    cfg = load_config(user)
    if not cfg["enabled"] and not force:
        return {"ok": False, "skipped": True, "reason": "未启用推送"}
    if not cfg["key"] and not dry_run:
        return {"ok": False, "skipped": True, "reason": "未配置推送密钥"}
    try:
        content = build_message(user, cfg)
    except Exception as e:
        return {"ok": False, "reason": "内容生成失败：" + str(e)}
    now = datetime.now(HKT)
    title = "每日复盘 %s" % now.strftime("%m-%d")

    if dry_run:
        return {"ok": True, "dry_run": True, "channel": cfg["channel"],
                "time": cfg["time"], "title": title, "chars": len(content),
                "preview": content[:1200]}

    ok, detail = send(cfg["channel"], cfg["key"], title, content)
    res = {"ok": ok, "detail": detail, "channel": cfg["channel"],
           "chars": len(content), "at": now.strftime("%Y-%m-%d %H:%M:%S")}
    if ok:
        cfg["last_push"] = now.strftime("%Y-%m-%d")
        try:
            save_config(user, cfg)
        except Exception:
            pass
    _log({"user": user, "at": res.get("at"), "ok": ok, "channel": cfg["channel"],
          "detail": detail[:200], "chars": len(content)})
    return res


def all_users():
    """列出所有存在推送配置的用户。"""
    try:
        return [d.name for d in USERS_DIR.iterdir()
                if d.is_dir() and (d / "push_config.json").exists()]
    except Exception:
        return []


def due_users(now=None):
    """返回当前应推送的用户（启用 + 到点 + 当天未推送）。"""
    now = now or datetime.now(HKT)
    hhmm = now.strftime("%H:%M")
    today = now.strftime("%Y-%m-%d")
    out = []
    for u in all_users():
        try:
            cfg = load_config(u)
            if not cfg["enabled"] or not cfg["key"]:
                continue
            if not _time_match(cfg["time"], hhmm):
                continue
            if cfg.get("last_push") == today:
                continue
            out.append(u)
        except Exception:
            continue
    return out


def _time_match(target, hhmm):
    """到点判定：当前分钟落在 [目标, 目标+5分钟) 窗口内。

    保留 5 分钟补偿窗口，避免常驻守护因沙箱休眠被唤醒时正好错过整点。
    """
    try:
        th, tm = [int(x) for x in target.split(":")]
        ch, cm = [int(x) for x in hhmm.split(":")]
        t = th * 60 + tm
        c = ch * 60 + cm
        return t <= c < t + 5
    except Exception:
        return False


# ────────────────────────── CLI ──────────────────────────
if __name__ == "__main__":
    import sys
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    import argparse
    ap = argparse.ArgumentParser(description="每日复盘推送")
    ap.add_argument("--user", default="alice")
    ap.add_argument("--preview", action="store_true", help="预览内容（不发送）")
    ap.add_argument("--send", action="store_true", help="立即推送（无视启用状态）")
    ap.add_argument("--due", action="store_true", help="列出当前应推送用户")
    ap.add_argument("--log", action="store_true", help="查看推送日志")
    a = ap.parse_args()

    if a.due:
        print("应推送用户:", due_users())
    elif a.log:
        for r in push_log():
            print(" ", r)
    elif a.send:
        print(json.dumps(push_user(a.user, force=True), ensure_ascii=False, indent=2))
    else:
        r = push_user(a.user, force=True, dry_run=True)
        print("通道:", r.get("channel"), "| 时间:", r.get("time"),
              "| 字符数:", r.get("chars"))
        print("--- 预览 ---")
        print(r.get("preview", ""))
