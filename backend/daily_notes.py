# -*- coding: utf-8 -*-
"""backend/daily_notes.py —— 每日复盘「我的笔记」（感悟 / 操作 / 计划）

【定位】
  行情是客观的，操作与感悟是主观的。这个模块把用户自己写的东西单独存一份，
  按日期挂在日报旁边，既不污染行情数据，也不会在缺数据时被编造出来。

【权限】
  公网 /daily 是免登录可分享的，所以写笔记需要口令：
  读完全公开，写/删需要口令（默认写在 backend/data/note_pass.txt，可用环境变量
  DAILY_NOTES_PASS 覆盖）。口令只做「随手防滥用」，不承担账户安全职责。

【存储】
  backend/daily_notes.json  {"days": {date: [ {id, ts, author, tag, text}, ... ]}}
"""
import datetime as dt
import json
import os
import re
import secrets
import threading

_HERE = os.path.dirname(os.path.abspath(__file__))
NOTES_PATH = os.path.join(_HERE, "daily_notes.json")
PASS_ENV = "DAILY_NOTES_PASS"
PASS_FILE = os.path.join(_HERE, "data", "note_pass.txt")

TAGS = ("操作", "感悟", "计划")
MAX_LEN = 2000
_LOCK = threading.Lock()

# 时区：与其它模块保持一致（HKT）
try:
    from app import HKT  # 复用主程序的时区定义
except Exception:        # 单独 import 本模块时的兜底
    HKT = dt.timezone(dt.timedelta(hours=8))


# ------------------------- 口令 -------------------------
def get_pass():
    """取当前笔记口令；从未设置过则随机生成一个并落盘，保证开箱即用。"""
    env = (os.environ.get(PASS_ENV) or "").strip()
    if env:
        return env
    try:
        with open(PASS_FILE, "r", encoding="utf-8") as f:
            v = (f.read() or "").strip()
            if v:
                return v
    except Exception:
        pass
    v = secrets.token_hex(3)          # 6 位十六进制，好念好输
    try:
        os.makedirs(os.path.dirname(PASS_FILE), exist_ok=True)
        with open(PASS_FILE, "w", encoding="utf-8") as f:
            f.write(v)
    except Exception:
        pass
    return v


def check_pass(p):
    a = str(p or "")
    b = get_pass()
    if not a or len(a) != len(b):
        return False
    return _const_eq(a, b)


def _const_eq(a, b):
    diff = 0
    for x, y in zip(a, b):
        diff |= ord(x) ^ ord(y)
    return diff == 0


# ------------------------- 存储 -------------------------
def _load():
    try:
        with open(NOTES_PATH, "r", encoding="utf-8") as f:
            db = json.load(f)
        if isinstance(db, dict) and isinstance(db.get("days"), dict):
            return db
    except Exception:
        pass
    return {"days": {}}


def _save(db):
    tmp = NOTES_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(db, f, ensure_ascii=False, indent=1)
    os.replace(tmp, NOTES_PATH)


def _clean(s, n=MAX_LEN):
    s = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", str(s or "")).strip()
    return s[:n]


# ------------------------- 读写 API -------------------------
def list_notes(date):
    """某日的全部笔记（按时间正序）。无则空列表。"""
    db = _load()
    return list((db["days"].get(date) or []))


def add_note(date, tag, text, author="我"):
    """写一条笔记。返回保存后的笔记 dict；内容为空则抛 ValueError。"""
    text = _clean(text)
    if not text:
        raise ValueError("笔记内容不能为空")
    tag = _clean(tag, 8) or "感悟"
    if tag not in TAGS:
        tag = "感悟"
    author = _clean(author, 16) or "我"
    note = {
        "id": secrets.token_hex(4),
        "ts": dt.datetime.now(HKT).strftime("%Y-%m-%d %H:%M"),
        "tag": tag,
        "author": author,
        "text": text,
    }
    with _LOCK:
        db = _load()
        db["days"].setdefault(date, []).append(note)
        _save(db)
    return note


def del_note(date, nid):
    """删一条笔记；返回是否真的删掉了。"""
    with _LOCK:
        db = _load()
        arr = db["days"].get(date) or []
        rest = [x for x in arr if x.get("id") != nid]
        if len(rest) == len(arr):
            return False
        if rest:
            db["days"][date] = rest
        else:
            db["days"].pop(date, None)
        _save(db)
    return True


def dates_with_notes():
    """所有写过笔记的日期（新在前）。"""
    db = _load()
    return sorted([d for d, v in db["days"].items() if v], reverse=True)


def to_markdown(date, title="我的复盘笔记"):
    """把某日笔记渲成 Markdown 小节；无笔记则返回空串（不占位、不编造）。"""
    arr = list_notes(date)
    if not arr:
        return ""
    out = ["## %s（%s）" % (title, date), ""]
    for x in arr:
        out.append("- **[%s]** %s（%s）：%s"
                   % (x.get("tag") or "—", x.get("text") or "",
                      x.get("author") or "—", x.get("ts") or ""))
    out.append("")
    return "\n".join(out)


if __name__ == "__main__":
    print("notes file:", NOTES_PATH)
    print("pass:", get_pass())
    print("dates:", dates_with_notes())
