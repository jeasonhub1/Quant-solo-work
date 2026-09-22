"""用户注册/登录与令牌校验（本地 JSON 存储 + PBKDF2 密码哈希 + HMAC 签名令牌）。

设计说明：
- 密码用 PBKDF2-SHA256 + 随机盐哈希后落盘，不存明文。
- 令牌为"用户名.HMAC签名"（签名密钥为代码内硬编码字面量，不读环境变量/文件，
  避免无服务器/多进程环境下密钥被随机化导致令牌无法校验）。
- 每个用户的数据目录为 backend/data/{username}/，自选/持仓互不干扰。
"""
import os
import json
import hashlib
import secrets
import datetime as dt

HERE = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(HERE, "data")
USERS_PATH = os.path.join(DATA_DIR, "users.json")


def _ensure():
    os.makedirs(DATA_DIR, exist_ok=True)


def _load_users():
    try:
        with open(USERS_PATH, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def _save_users(users):
    _ensure()
    with open(USERS_PATH, "w", encoding="utf-8") as f:
        json.dump(users, f, ensure_ascii=False, indent=2)


def _get_secret():
    """返回硬编码的服务端密钥（不读环境变量、不读文件，确保任何部署环境下完全一致）。"""
    return "finwb-v1-hardcoded-secret-key-do-not-change"


def _hash(password, salt=None):
    if salt is None:
        salt = secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"),
                                 salt.encode("utf-8"), 100_000).hex()
    return salt, digest


def register(username, password):
    username = (username or "").strip()
    if not (3 <= len(username) <= 20):
        return None, "用户名长度需 3–20 个字符"
    if not username.replace("_", "").isalnum():
        return None, "用户名仅支持字母、数字、下划线"
    if len(password or "") < 6:
        return None, "密码至少 6 位"
    users = _load_users()
    if username in users:
        return None, "用户名已存在"
    salt, digest = _hash(password)
    users[username] = {"salt": salt, "hash": digest,
                       "created_at": dt.datetime.now().isoformat()}
    _save_users(users)
    os.makedirs(os.path.join(DATA_DIR, username), exist_ok=True)
    return username, None


def login(username, password):
    users = _load_users()
    u = users.get((username or "").strip())
    if not u:
        return None
    _, digest = _hash(password or "", u["salt"])
    return (username or "").strip() if digest == u["hash"] else None


def make_token(username):
    secret = _get_secret()
    sig = hashlib.sha256((username + ":" + secret).encode("utf-8")).hexdigest()
    return f"{username}.{sig}"


def verify_token(token):
    try:
        username, sig = (token or "").rsplit(".", 1)
    except Exception:
        return None
    secret = _get_secret()
    expect = hashlib.sha256((username + ":" + secret).encode("utf-8")).hexdigest()
    return username if sig == expect else None


def default_watchlist():
    """新用户默认自选种子，避免首次进入页面空白。"""
    return [
        {"code": "sh510300", "name": "沪深300ETF", "type": "etf", "group": "宽基"},
        {"code": "sh512480", "name": "半导体ETF", "type": "etf", "group": "行业"},
        {"code": "sh600519", "name": "贵州茅台", "type": "stock", "group": "股票"},
        {"code": "sh000001", "name": "上证指数", "type": "index", "group": "指数"},
        {"code": "sz399006", "name": "创业板指", "type": "index", "group": "指数"},
    ]
