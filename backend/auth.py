# -*- coding: utf-8 -*-
"""认证模块（M0）：PBKDF2 密码哈希、注册、登录与 token 会话。"""

import hashlib
import hmac
import secrets
from datetime import datetime, timedelta

from .constants import (
    ERR_PARAM,
    ERR_UNAUTHORIZED,
    ERR_USERNAME_EXISTS,
    PBKDF2_ITERATIONS,
    SESSION_TOKEN_TTL_DAYS,
)
from .errors import ApiError

DATETIME_FMT = "%Y-%m-%d %H:%M:%S"


def now_str() -> str:
    """返回本地当前时间字符串 YYYY-MM-DD HH:MM:SS。"""
    return datetime.now().strftime(DATETIME_FMT)


def today_str() -> str:
    """返回本地当前日期字符串 YYYY-MM-DD。"""
    return datetime.now().strftime("%Y-%m-%d")


def hash_password(password: str, salt: str = None):
    """PBKDF2-HMAC-SHA256 派生密码哈希，返回 (哈希十六进制, 盐十六进制)。"""
    salt_bytes = secrets.token_bytes(16) if salt is None else bytes.fromhex(salt)
    digest = hashlib.pbkdf2_hmac(
        "sha256", (password or "").encode("utf-8"), salt_bytes, PBKDF2_ITERATIONS
    )
    return digest.hex(), salt_bytes.hex()


def verify_password(password: str, salt: str, password_hash: str) -> bool:
    """恒定时间校验密码与存储的哈希是否一致。"""
    try:
        expected = hash_password(password, salt)[0]
        return hmac.compare_digest(expected, password_hash)
    except (ValueError, TypeError):
        return False


def register_user(db, username: str, password: str, nickname: str = "") -> dict:
    """注册新用户：校验用户名唯一，生成随机盐与 PBKDF2 哈希。"""
    username = str(username or "").strip()
    password = str(password or "")
    nickname = str(nickname or "").strip()
    if len(username) < 2 or len(username) > 32:
        raise ApiError(ERR_PARAM, "用户名长度须为 2~32 个字符")
    if not password:
        raise ApiError(ERR_PARAM, "密码不能为空")
    exists = db.fetchone("SELECT id FROM users WHERE is_deleted = 0 AND lower(username) = lower(?)", (username,))
    if exists:
        raise ApiError(ERR_USERNAME_EXISTS, "用户名已存在")

    password_hash, salt = hash_password(password)
    with db.transaction():
        cur = db.execute(
            """
            INSERT INTO users (username, password_hash, salt, nickname)
            VALUES (?, ?, ?, ?)
            """,
            (username, password_hash, salt, nickname),
        )
        users_id = cur.lastrowid
    row = db.fetchone("SELECT created_at FROM users WHERE is_deleted = 0 AND id = ?", (users_id,))
    return {
        "users_id": users_id,
        "username": username,
        "nickname": nickname,
        "created_at": row["created_at"] if row else now_str(),
    }


def login_user(db, username: str, password: str) -> dict:
    """校验凭据并签发 7 天有效期的 token，写入 auth_sessions。"""
    username = str(username or "").strip()
    password = str(password or "")
    if not username or not password:
        raise ApiError(ERR_PARAM, "用户名和密码不能为空")
    user = db.fetchone("SELECT * FROM users WHERE is_deleted = 0 AND lower(username) = lower(?)", (username,))
    if not user or user["is_active"] != 1 or not verify_password(password, user["salt"], user["password_hash"]):
        raise ApiError(ERR_UNAUTHORIZED, "用户名或密码错误")

    token = secrets.token_urlsafe(32)
    expires_at = (datetime.now() + timedelta(days=SESSION_TOKEN_TTL_DAYS)).strftime(DATETIME_FMT)
    with db.transaction():
        db.execute(
            "DELETE FROM auth_sessions WHERE expires_at <= ?",
            (now_str(),),
        )
        db.execute(
            "INSERT INTO auth_sessions (token, users_id, expires_at) VALUES (?, ?, ?)",
            (token, user["id"], expires_at),
        )
        db.execute("UPDATE users SET last_login_at = ? WHERE id = ?", (now_str(), user["id"]))
    return {
        "token": token,
        "expires_at": expires_at,
        "user": {
            "users_id": user["id"],
            "username": user["username"],
            "nickname": user["nickname"],
        },
    }


def get_current_user(db, token: str):
    """校验 token 存在与未过期，返回当前用户字典或 None。"""
    if not token:
        return None
    row = db.fetchone(
        """
        SELECT u.id AS users_id, u.username, u.nickname, u.created_at, u.last_login_at,
               s.expires_at
        FROM auth_sessions s
        JOIN users u ON u.id = s.users_id AND u.is_deleted = 0
        WHERE s.token = ? AND s.is_deleted = 0 AND u.is_active = 1
        """,
        (token,),
    )
    if not row:
        return None
    if row["expires_at"] <= now_str():
        return None
    return {
        "users_id": row["users_id"],
        "username": row["username"],
        "nickname": row["nickname"],
        "created_at": row["created_at"],
        "last_login_at": row["last_login_at"],
    }


def logout_user(db, token: str) -> bool:
    """删除 token 对应的会话记录。"""
    with db.transaction():
        cur = db.execute("DELETE FROM auth_sessions WHERE token = ?", (token,))
    return cur.rowcount > 0


def require_auth(db, token: str) -> dict:
    """认证守卫：未登录或 token 失效时抛出 2001。"""
    user = get_current_user(db, token)
    if not user:
        raise ApiError(ERR_UNAUTHORIZED, "未登录或登录已失效，请重新登录")
    return user
