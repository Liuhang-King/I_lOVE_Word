# -*- coding: utf-8 -*-
"""SQLite 虚拟数据库：连接管理、契约 §2 全部 8 表 DDL 与首次启动初始化。"""

import os
import sqlite3
import threading
from contextlib import contextmanager

from .constants import (
    DEFAULT_DB_PATH,
    DEMO_NICKNAME,
    DEMO_PASSWORD,
    DEMO_USER_ID,
    DEMO_USERNAME,
    SAMPLE_DICT_CSV,
    SYSTEM_WORDBOOK_ID,
    SYSTEM_WORDBOOK_NAME,
)

SCHEMA_VERSION = 1

# 契约 §2 完整 DDL 与索引
SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    username TEXT NOT NULL UNIQUE,
    password_hash TEXT NOT NULL,
    salt TEXT NOT NULL,
    nickname TEXT NOT NULL DEFAULT '',
    is_active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    last_login_at TEXT
);

CREATE TABLE IF NOT EXISTS auth_sessions (
    token TEXT PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    created_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    expires_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS wordbooks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    owner_user_id INTEGER REFERENCES users(id) ON DELETE CASCADE,
    is_system INTEGER NOT NULL DEFAULT 0,
    description TEXT NOT NULL DEFAULT '',
    source_file TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);

CREATE TABLE IF NOT EXISTS words (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    wordbook_id INTEGER NOT NULL REFERENCES wordbooks(id) ON DELETE CASCADE,
    word TEXT NOT NULL,
    translation1 TEXT NOT NULL DEFAULT '',
    translation2 TEXT NOT NULL DEFAULT '',
    translation3 TEXT NOT NULL DEFAULT '',
    translation4 TEXT NOT NULL DEFAULT '',
    part_of_speech TEXT NOT NULL DEFAULT '',
    phonetic TEXT NOT NULL DEFAULT '',
    example TEXT NOT NULL DEFAULT '',
    meaning_hint TEXT NOT NULL DEFAULT '',
    difficulty_level INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    UNIQUE(wordbook_id, word)
);

CREATE TABLE IF NOT EXISTS user_word_progress (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    word_id INTEGER NOT NULL REFERENCES words(id) ON DELETE CASCADE,
    mastery_status INTEGER NOT NULL DEFAULT 0,
    streak_correct INTEGER NOT NULL DEFAULT 0,
    difficulty_level INTEGER NOT NULL DEFAULT 1,
    total_attempts INTEGER NOT NULL DEFAULT 0,
    correct_count INTEGER NOT NULL DEFAULT 0,
    next_review_date TEXT,
    updated_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    UNIQUE(user_id, word_id)
);

CREATE TABLE IF NOT EXISTS study_sessions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    wordbook_id INTEGER NOT NULL REFERENCES wordbooks(id) ON DELETE CASCADE,
    question_type INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'in_progress',
    total_questions INTEGER NOT NULL DEFAULT 0,
    correct_count INTEGER NOT NULL DEFAULT 0,
    total_score INTEGER NOT NULL DEFAULT 0,
    started_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    ended_at TEXT
);

CREATE TABLE IF NOT EXISTS study_records (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id INTEGER NOT NULL REFERENCES study_sessions(id) ON DELETE CASCADE,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    word_id INTEGER NOT NULL REFERENCES words(id) ON DELETE CASCADE,
    question_type INTEGER NOT NULL,
    difficulty_level INTEGER NOT NULL DEFAULT 1,
    options_json TEXT NOT NULL DEFAULT '[]',
    user_answer_json TEXT NOT NULL DEFAULT '[]',
    is_correct INTEGER NOT NULL DEFAULT 0,
    score INTEGER NOT NULL DEFAULT 0,
    duration_ms INTEGER NOT NULL DEFAULT 0,
    study_date TEXT NOT NULL DEFAULT (date('now','localtime'))
);

CREATE TABLE IF NOT EXISTS import_logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    wordbook_id INTEGER NOT NULL REFERENCES wordbooks(id) ON DELETE CASCADE,
    file_name TEXT NOT NULL,
    file_format TEXT NOT NULL,
    total_rows INTEGER NOT NULL DEFAULT 0,
    success_rows INTEGER NOT NULL DEFAULT 0,
    failed_rows INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'success',
    error_detail TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);

CREATE INDEX IF NOT EXISTS idx_words_wordbook ON words(wordbook_id, word);
CREATE INDEX IF NOT EXISTS idx_words_trans1 ON words(translation1);
CREATE INDEX IF NOT EXISTS idx_words_difficulty ON words(wordbook_id, difficulty_level);
CREATE INDEX IF NOT EXISTS idx_progress_user ON user_word_progress(user_id, word_id);
CREATE INDEX IF NOT EXISTS idx_records_session ON study_records(session_id);
CREATE INDEX IF NOT EXISTS idx_records_user_date ON study_records(user_id, study_date);
CREATE INDEX IF NOT EXISTS idx_import_user ON import_logs(user_id, created_at);
"""


class Database:
    """线程安全的 SQLite 数据访问层，提供 execute / executemany / transaction。"""

    def __init__(self, db_path: str = DEFAULT_DB_PATH):
        self.db_path = db_path
        if db_path != ":memory:":
            parent = os.path.dirname(os.path.abspath(db_path))
            if parent:
                os.makedirs(parent, exist_ok=True)
        self._lock = threading.RLock()
        self._tx_depth = 0
        self.conn = sqlite3.connect(db_path, check_same_thread=False, isolation_level=None)
        self.conn.row_factory = sqlite3.Row
        self.execute("PRAGMA foreign_keys = ON")
        self.execute("PRAGMA busy_timeout = 5000")

    def execute(self, sql: str, params=()):
        """执行单条 SQL 并返回游标。"""
        with self._lock:
            return self.conn.execute(sql, params)

    def executemany(self, sql: str, seq_of_params):
        """批量执行 SQL 并返回游标。"""
        with self._lock:
            return self.conn.executemany(sql, seq_of_params)

    def fetchone(self, sql: str, params=()):
        """查询单行并以字典返回，无结果返回 None。"""
        with self._lock:
            row = self.conn.execute(sql, params).fetchone()
        return dict(row) if row is not None else None

    def fetchall(self, sql: str, params=()):
        """查询多行并以字典列表返回。"""
        with self._lock:
            rows = self.conn.execute(sql, params).fetchall()
        return [dict(r) for r in rows]

    @contextmanager
    def transaction(self):
        """显式事务上下文；支持同线程嵌套（SAVEPOINT）。"""
        with self._lock:
            nested = self._tx_depth > 0
            savepoint = "sp_%d" % self._tx_depth
            if nested:
                self.conn.execute("SAVEPOINT %s" % savepoint)
                self._tx_depth += 1
            else:
                self.conn.execute("BEGIN IMMEDIATE")
                self._tx_depth = 1
            try:
                yield self.conn
            except Exception:
                if nested:
                    self.conn.execute("ROLLBACK TO SAVEPOINT %s" % savepoint)
                    self.conn.execute("RELEASE SAVEPOINT %s" % savepoint)
                else:
                    self.conn.execute("ROLLBACK")
                self._tx_depth -= 1
                raise
            else:
                if nested:
                    self.conn.execute("RELEASE SAVEPOINT %s" % savepoint)
                else:
                    self.conn.execute("COMMIT")
                self._tx_depth -= 1

    def init_schema(self):
        """幂等执行全部建表与索引 DDL，并写入 PRAGMA user_version = 1。"""
        with self._lock:
            self.conn.executescript(SCHEMA_SQL)
            self._tx_depth = 0
            self.conn.execute("PRAGMA user_version = %d" % SCHEMA_VERSION)

    def close(self):
        with self._lock:
            self.conn.close()


def _seed_initial_data(db: Database):
    """初始化公共词本、演示用户，并导入示例词典（文件不存在则跳过）。"""
    from . import services
    from .auth import hash_password

    with db.transaction():
        db.execute(
            """
            INSERT OR IGNORE INTO wordbooks (id, name, owner_user_id, is_system, description)
            VALUES (?, ?, NULL, 1, ?)
            """,
            (SYSTEM_WORDBOOK_ID, SYSTEM_WORDBOOK_NAME, "系统内置公共基础词本"),
        )
        password_hash, salt = hash_password(DEMO_PASSWORD)
        try:
            db.execute(
                "INSERT INTO users (id, username, password_hash, salt, nickname) VALUES (?, ?, ?, ?, ?)",
                (DEMO_USER_ID, DEMO_USERNAME, password_hash, salt, DEMO_NICKNAME),
            )
        except sqlite3.IntegrityError:
            # 已存在同名或同 ID 用户时跳过，不覆盖用户数据
            pass
        demo = db.fetchone("SELECT id FROM users WHERE username = ?", (DEMO_USERNAME,))
        demo_user_id = demo["id"] if demo else DEMO_USER_ID

    if not os.path.isfile(SAMPLE_DICT_CSV):
        return
    try:
        rows, total_rows, failures = services.parse_dict_file_with_diagnostics(SAMPLE_DICT_CSV)
        with db.transaction():
            success_rows = services.upsert_words(db, SYSTEM_WORDBOOK_ID, rows)
            failed_rows = max(total_rows - success_rows, len(failures))
            status = "success" if failed_rows == 0 else ("partial" if success_rows > 0 else "failed")
            db.execute(
                """
                INSERT INTO import_logs (
                    user_id, wordbook_id, file_name, file_format,
                    total_rows, success_rows, failed_rows, status, error_detail
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    demo_user_id,
                    SYSTEM_WORDBOOK_ID,
                    os.path.basename(SAMPLE_DICT_CSV),
                    "csv",
                    total_rows,
                    success_rows,
                    failed_rows,
                    status,
                    "；".join(failures[:20]),
                ),
            )
    except Exception as exc:  # 示例词典异常不影响服务启动
        print("[提示] 示例词典导入跳过：%s" % exc)


def init_app(db_path: str = None) -> Database:
    """建立数据库连接、执行 DDL 并初始化系统数据，返回 Database 实例。"""
    if db_path is None:
        db_path = os.environ.get("WORD_DB", DEFAULT_DB_PATH)
    db = Database(db_path)
    db.init_schema()
    _seed_initial_data(db)
    return db
