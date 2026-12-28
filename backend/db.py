# -*- coding: utf-8 -*-
"""SQLite 虚拟数据库：连接管理、DDL 建表、结构版本迁移与首次启动初始化。"""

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
    SAMPLE_DICT_TXT,
    SYSTEM_WORDBOOK_ID,
    SYSTEM_WORDBOOK_NAME,
)
from .dictionary import parse_dict_file_with_diagnostics, upsert_words

# 结构版本（对齐 docs/00-契约.md §2 与 PRAGMA user_version）
SCHEMA_VERSION = 1

# 契约第 2 节完整 DDL 与索引
SCHEMA_SQL = """
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    username TEXT NOT NULL UNIQUE,
    password_hash TEXT NOT NULL,
    salt TEXT NOT NULL,
    nickname TEXT NOT NULL DEFAULT '',
    is_active INTEGER NOT NULL DEFAULT 1 CHECK (is_active IN (0,1)),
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
    is_system INTEGER NOT NULL DEFAULT 0 CHECK (is_system IN (0,1)),
    description TEXT NOT NULL DEFAULT '',
    source_file TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);
CREATE UNIQUE INDEX IF NOT EXISTS ux_wordbooks_owner_name
    ON wordbooks(owner_user_id, name) WHERE owner_user_id IS NOT NULL;
CREATE UNIQUE INDEX IF NOT EXISTS ux_wordbooks_system_name
    ON wordbooks(name) WHERE is_system = 1;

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
    difficulty_level INTEGER NOT NULL DEFAULT 1 CHECK (difficulty_level BETWEEN 1 AND 5),
    created_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    UNIQUE(wordbook_id, word)
);

CREATE TABLE IF NOT EXISTS user_word_progress (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    word_id INTEGER NOT NULL REFERENCES words(id) ON DELETE CASCADE,
    mastery_status INTEGER NOT NULL DEFAULT 0 CHECK (mastery_status IN (0,1,2)),
    streak_correct INTEGER NOT NULL DEFAULT 0 CHECK (streak_correct >= 0),
    difficulty_level INTEGER NOT NULL DEFAULT 1 CHECK (difficulty_level BETWEEN 1 AND 5),
    total_attempts INTEGER NOT NULL DEFAULT 0 CHECK (total_attempts >= 0),
    correct_count INTEGER NOT NULL DEFAULT 0 CHECK (correct_count >= 0),
    accuracy_rate REAL NOT NULL DEFAULT 0.0 CHECK (accuracy_rate >= 0.0 AND accuracy_rate <= 1.0),
    review_step INTEGER NOT NULL DEFAULT 0 CHECK (review_step BETWEEN 0 AND 6),
    next_review_date TEXT,
    last_study_at TEXT,
    updated_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    UNIQUE(user_id, word_id)
);

CREATE TABLE IF NOT EXISTS study_plans (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    wordbook_id INTEGER NOT NULL REFERENCES wordbooks(id) ON DELETE CASCADE,
    name TEXT NOT NULL DEFAULT '',
    total_words INTEGER NOT NULL CHECK (total_words > 0),
    start_date TEXT NOT NULL,
    end_date TEXT NOT NULL,
    plan_days INTEGER NOT NULL CHECK (plan_days > 0),
    daily_new_count INTEGER NOT NULL CHECK (daily_new_count > 0),
    status TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active','paused','completed')),
    created_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);

CREATE TABLE IF NOT EXISTS study_sessions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    wordbook_id INTEGER NOT NULL REFERENCES wordbooks(id) ON DELETE CASCADE,
    plan_id INTEGER REFERENCES study_plans(id) ON DELETE SET NULL,
    status TEXT NOT NULL DEFAULT 'ongoing' CHECK (status IN ('ongoing','finished')),
    total_questions INTEGER NOT NULL DEFAULT 0 CHECK (total_questions >= 0),
    correct_count INTEGER NOT NULL DEFAULT 0 CHECK (correct_count >= 0),
    total_score INTEGER NOT NULL DEFAULT 0 CHECK (total_score >= 0),
    started_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    ended_at TEXT
);

CREATE TABLE IF NOT EXISTS study_records (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    session_id INTEGER NOT NULL REFERENCES study_sessions(id) ON DELETE CASCADE,
    wordbook_id INTEGER NOT NULL REFERENCES wordbooks(id) ON DELETE CASCADE,
    word_id INTEGER NOT NULL REFERENCES words(id) ON DELETE CASCADE,
    question_type INTEGER NOT NULL CHECK (question_type BETWEEN 1 AND 4),
    source_type TEXT NOT NULL DEFAULT 'plan'
        CHECK (source_type IN ('new','review','plan','practice')),
    difficulty_level INTEGER NOT NULL CHECK (difficulty_level BETWEEN 1 AND 5),
    options_json TEXT NOT NULL DEFAULT '[]',
    user_answer_json TEXT NOT NULL DEFAULT '[]',
    correct_answer_json TEXT NOT NULL DEFAULT '[]',
    is_correct INTEGER NOT NULL CHECK (is_correct IN (0,1)),
    score INTEGER NOT NULL DEFAULT 0 CHECK (score >= 0),
    duration_ms INTEGER NOT NULL DEFAULT 0 CHECK (duration_ms >= 0),
    study_date TEXT NOT NULL,
    studied_at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);

CREATE TABLE IF NOT EXISTS import_logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    wordbook_id INTEGER REFERENCES wordbooks(id) ON DELETE SET NULL,
    file_name TEXT NOT NULL,
    file_format TEXT NOT NULL CHECK (file_format IN ('txt','csv')),
    total_rows INTEGER NOT NULL DEFAULT 0 CHECK (total_rows >= 0),
    success_rows INTEGER NOT NULL DEFAULT 0 CHECK (success_rows >= 0),
    failed_rows INTEGER NOT NULL DEFAULT 0 CHECK (failed_rows >= 0),
    status TEXT NOT NULL CHECK (status IN ('success','partial','failed')),
    error_detail TEXT NOT NULL DEFAULT '',
    imported_at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);

CREATE INDEX IF NOT EXISTS idx_auth_sessions_expires ON auth_sessions(expires_at);
CREATE INDEX IF NOT EXISTS idx_words_translation1 ON words(translation1);
CREATE INDEX IF NOT EXISTS idx_words_difficulty ON words(wordbook_id, difficulty_level);
CREATE INDEX IF NOT EXISTS idx_progress_due ON user_word_progress(user_id, mastery_status, next_review_date);
CREATE INDEX IF NOT EXISTS idx_progress_mastered ON user_word_progress(user_id, mastery_status);
CREATE INDEX IF NOT EXISTS idx_records_user_date ON study_records(user_id, study_date);
CREATE INDEX IF NOT EXISTS idx_records_user_book_date ON study_records(user_id, wordbook_id, study_date);
CREATE INDEX IF NOT EXISTS idx_records_session ON study_records(session_id);
CREATE INDEX IF NOT EXISTS idx_records_user_word ON study_records(user_id, word_id, studied_at DESC);
-- 统计聚合覆盖索引：#17/#18 的 COUNT/SUM/COUNT(DISTINCT word_id) 可免回表
CREATE INDEX IF NOT EXISTS idx_records_stats_cover
    ON study_records(user_id, study_date, word_id, wordbook_id, is_correct, score, duration_ms);
CREATE INDEX IF NOT EXISTS idx_sessions_user_started ON study_sessions(user_id, started_at DESC);
CREATE INDEX IF NOT EXISTS idx_plans_user_status ON study_plans(user_id, status);
CREATE INDEX IF NOT EXISTS idx_import_logs_user ON import_logs(user_id, imported_at DESC);
"""


def _get_schema_version(conn) -> int:
    """读取 PRAGMA user_version，作为数据库结构版本标识。"""
    row = conn.execute("PRAGMA user_version").fetchone()
    return int(row[0]) if row else 0


def _set_schema_version(conn, version: int):
    """写入 PRAGMA user_version（PRAGMA 不接受参数绑定，仅允许整数）。"""
    conn.execute("PRAGMA user_version = %d" % int(version))


def _ensure_meaning_hint_column(conn):
    """旧库平滑迁移：缺 meaning_hint 列时补齐，历史词条该列为空串。"""
    columns = {r[1] for r in conn.execute("PRAGMA table_info(words)").fetchall()}
    if "meaning_hint" not in columns:
        conn.execute(
            "ALTER TABLE words ADD COLUMN meaning_hint TEXT NOT NULL DEFAULT ''"
        )


# 按目标版本号顺序登记的迁移步骤；新增结构变更时追加版本并在此登记
_MIGRATION_STEPS = {
    1: _ensure_meaning_hint_column,
}


def _migrate_schema(conn_or_db, current_version=None) -> int:
    """通用迁移入口：兼容旧库缺列迁移，按版本顺序执行并写入 PRAGMA user_version。

    接受 Database 实例或 sqlite3.Connection；current_version 省略时从 PRAGMA 读取。
    """
    conn = conn_or_db.conn if hasattr(conn_or_db, "conn") else conn_or_db
    version = int(current_version if current_version is not None else _get_schema_version(conn))

    # 先保留既有 PRAGMA table_info(words) 检测与 ALTER TABLE 兼容迁移
    _ensure_meaning_hint_column(conn)

    # 再按版本顺序执行迁移并逐步写入结构版本
    while version < SCHEMA_VERSION:
        target = version + 1
        step = _MIGRATION_STEPS.get(target)
        if step is not None:
            step(conn)
        version = target
        _set_schema_version(conn, version)

    # 兼容旧库未被打标或外部已建表但 user_version=0 的场景
    if _get_schema_version(conn) == 0:
        _set_schema_version(conn, SCHEMA_VERSION)
    return _get_schema_version(conn)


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
        """显式事务上下文；支持同一线程内嵌套（SAVEPOINT）。"""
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
        """幂等执行全部建表与索引 DDL、旧库平滑迁移并写入结构版本标识。"""
        with self._lock:
            self.conn.executescript(SCHEMA_SQL)
            self._tx_depth = 0
            _migrate_schema(self.conn)

    def close(self):
        with self._lock:
            self.conn.close()


def _seed_initial_data(db: Database):
    """初始化公共词本、演示用户，并导入示例词典（文件不存在则跳过）。"""
    from .auth import hash_password  # 延迟导入避免循环依赖

    with db.transaction():
        db.execute(
            """
            INSERT OR IGNORE INTO wordbooks (id, name, owner_user_id, is_system, description, source_file)
            VALUES (?, ?, NULL, 1, ?, '')
            """,
            (SYSTEM_WORDBOOK_ID, SYSTEM_WORDBOOK_NAME, "系统内置公共基础词本"),
        )
        password_hash, salt = hash_password(DEMO_PASSWORD)
        try:
            db.execute(
                """
                INSERT INTO users (id, username, password_hash, salt, nickname)
                VALUES (?, ?, ?, ?, ?)
                """,
                (DEMO_USER_ID, DEMO_USERNAME, password_hash, salt, DEMO_NICKNAME),
            )
        except sqlite3.IntegrityError:
            # 已存在同名或同 ID 用户时跳过，不覆盖用户数据
            pass
        demo = db.fetchone("SELECT id FROM users WHERE username = ?", (DEMO_USERNAME,))
        demo_user_id = demo["id"] if demo else DEMO_USER_ID

    sample_path = SAMPLE_DICT_CSV if os.path.isfile(SAMPLE_DICT_CSV) else SAMPLE_DICT_TXT
    if not os.path.isfile(sample_path):
        return
    try:
        rows, total_rows, failures = parse_dict_file_with_diagnostics(sample_path)
        success_rows = upsert_words(db, SYSTEM_WORDBOOK_ID, rows)
        failed_rows = max(total_rows - len(rows), len(failures))
        status = "success" if failed_rows == 0 else ("partial" if success_rows > 0 else "failed")
        with db.transaction():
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
                    os.path.basename(sample_path),
                    os.path.splitext(sample_path)[1].lower().lstrip("."),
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
