# -*- coding: utf-8 -*-
"""SQLite 虚拟数据库：连接管理、契约 §2 全部 10 表 DDL、v1→v4 自动迁移与首次启动初始化。

设计要点（对应课程设计评审整改）：
1. 词义一范式化：words 不再保留固定数量 translation1~4 列，改为 word_translations 子表（1:N），
   消除稀疏空值，词条义项数量不再受上限约束。
2. 统计一致性：user_word_progress 与 study_sessions 的累计统计均以 study_records 明细为唯一事实源，
   由 AFTER INSERT / UPDATE / DELETE 触发器同步维护，另提供 reconcile_progress 启动校准。
3. 并发可用性：文件模式启用 WAL journal、synchronous=NORMAL、busy_timeout=5000，
   进程内 RLock + BEGIN IMMEDIATE 串行化写事务，允许「多读一写」并发。
4. 软删除与审计：全部 10 张业务表增加 is_deleted / deleted_at，删除转为 UPDATE 标记，
   提供 soft_delete / restore_deleted / list_deleted 与审计恢复接口；唯一索引改为仅约束未删除行。
5. 高频复合索引与 JSON 规范化：study_records 按真实查询场景建立复合索引；
   options_json / user_answer_json 由触发器展开到 study_record_options 子表，避免高频 json_extract 扫描。
6. v4 外键命名统一：所有外键列统一为「引用表名_主键名」（对应 表.字段 语义），
   主键统一为 id（auth_sessions 为自然主键 token），唯一键 username 显式标识 UK。
"""

import os
import re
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

SCHEMA_VERSION = 4

# v3→v4 外键列统一映射：列名 = 引用表名 + "_" + 引用主键名（对应「表.字段」语义）
V4_FK_RENAMES = {
    'auth_sessions': {'user_id': 'users_id'},
    'import_logs': {'user_id': 'users_id', 'wordbook_id': 'wordbooks_id'},
    'study_record_options': {'record_id': 'study_records_id'},
    'study_records': {'session_id': 'study_sessions_id', 'user_id': 'users_id', 'word_id': 'words_id'},
    'study_sessions': {'user_id': 'users_id', 'wordbook_id': 'wordbooks_id'},
    'user_word_progress': {'user_id': 'users_id', 'word_id': 'words_id'},
    'word_translations': {'word_id': 'words_id'},
    'wordbooks': {'owner_user_id': 'users_id'},
    'words': {'wordbook_id': 'wordbooks_id'},
}

# 带软删除审计列的业务表（auth_sessions 的过期令牌仍按物理删除清理；study_record_options 随明细派生）
SOFT_DELETE_TABLES = (
    'users', 'auth_sessions', 'wordbooks', 'words', 'word_translations',
    'user_word_progress', 'study_sessions', 'study_records', 'import_logs',
)

# 契约 §2 完整 DDL、索引、软删除视图与一致性触发器
SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    username TEXT NOT NULL UNIQUE,
    password_hash TEXT NOT NULL,
    salt TEXT NOT NULL,
    nickname TEXT NOT NULL DEFAULT '',
    is_active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    last_login_at TEXT,
    is_deleted INTEGER NOT NULL DEFAULT 0 CHECK (is_deleted IN (0,1)),
    deleted_at TEXT
);

CREATE TABLE IF NOT EXISTS auth_sessions (
    token TEXT PRIMARY KEY,
    users_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    created_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    expires_at TEXT NOT NULL,
    is_deleted INTEGER NOT NULL DEFAULT 0 CHECK (is_deleted IN (0,1)),
    deleted_at TEXT
);

CREATE TABLE IF NOT EXISTS wordbooks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    users_id INTEGER REFERENCES users(id) ON DELETE CASCADE,
    is_system INTEGER NOT NULL DEFAULT 0,
    description TEXT NOT NULL DEFAULT '',
    source_file TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    is_deleted INTEGER NOT NULL DEFAULT 0 CHECK (is_deleted IN (0,1)),
    deleted_at TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS ux_wordbooks_owner_name
    ON wordbooks(users_id, name) WHERE is_deleted = 0 AND users_id IS NOT NULL;
CREATE UNIQUE INDEX IF NOT EXISTS ux_wordbooks_system_name
    ON wordbooks(name) WHERE is_deleted = 0 AND is_system = 1;

CREATE TABLE IF NOT EXISTS words (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    wordbooks_id INTEGER NOT NULL REFERENCES wordbooks(id) ON DELETE CASCADE,
    word TEXT NOT NULL,
    part_of_speech TEXT NOT NULL DEFAULT '',
    phonetic TEXT NOT NULL DEFAULT '',
    example TEXT NOT NULL DEFAULT '',
    meaning_hint TEXT NOT NULL DEFAULT '',
    difficulty_level INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    is_deleted INTEGER NOT NULL DEFAULT 0 CHECK (is_deleted IN (0,1)),
    deleted_at TEXT,
    UNIQUE(wordbooks_id, word)
);

CREATE TABLE IF NOT EXISTS word_translations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    words_id INTEGER NOT NULL REFERENCES words(id) ON DELETE CASCADE,
    seq INTEGER NOT NULL,
    translation TEXT NOT NULL,
    is_deleted INTEGER NOT NULL DEFAULT 0 CHECK (is_deleted IN (0,1)),
    deleted_at TEXT,
    UNIQUE(words_id, seq)
);

CREATE TABLE IF NOT EXISTS user_word_progress (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    users_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    words_id INTEGER NOT NULL REFERENCES words(id) ON DELETE CASCADE,
    mastery_status INTEGER NOT NULL DEFAULT 0,
    streak_correct INTEGER NOT NULL DEFAULT 0,
    difficulty_level INTEGER NOT NULL DEFAULT 1,
    total_attempts INTEGER NOT NULL DEFAULT 0,
    correct_count INTEGER NOT NULL DEFAULT 0,
    next_review_date TEXT,
    updated_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    is_deleted INTEGER NOT NULL DEFAULT 0 CHECK (is_deleted IN (0,1)),
    deleted_at TEXT,
    UNIQUE(users_id, words_id)
);

CREATE TABLE IF NOT EXISTS study_sessions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    users_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    wordbooks_id INTEGER NOT NULL REFERENCES wordbooks(id) ON DELETE CASCADE,
    question_type INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'in_progress',
    total_questions INTEGER NOT NULL DEFAULT 0,
    correct_count INTEGER NOT NULL DEFAULT 0,
    total_score INTEGER NOT NULL DEFAULT 0,
    started_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    ended_at TEXT,
    is_deleted INTEGER NOT NULL DEFAULT 0 CHECK (is_deleted IN (0,1)),
    deleted_at TEXT
);

CREATE TABLE IF NOT EXISTS study_records (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    study_sessions_id INTEGER NOT NULL REFERENCES study_sessions(id) ON DELETE CASCADE,
    users_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    words_id INTEGER NOT NULL REFERENCES words(id) ON DELETE CASCADE,
    question_type INTEGER NOT NULL,
    difficulty_level INTEGER NOT NULL DEFAULT 1,
    options_json TEXT NOT NULL DEFAULT '[]',
    user_answer_json TEXT NOT NULL DEFAULT '[]',
    correct_keys_json TEXT NOT NULL DEFAULT '[]',
    is_correct INTEGER NOT NULL DEFAULT 0,
    score INTEGER NOT NULL DEFAULT 0,
    duration_ms INTEGER NOT NULL DEFAULT 0,
    study_date TEXT NOT NULL DEFAULT (date('now','localtime')),
    is_deleted INTEGER NOT NULL DEFAULT 0 CHECK (is_deleted IN (0,1)),
    deleted_at TEXT
);

-- JSON 选项快照规范化子表：is_correct = -1 表示历史明细未记录正确答案键
CREATE TABLE IF NOT EXISTS study_record_options (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    study_records_id INTEGER NOT NULL REFERENCES study_records(id) ON DELETE CASCADE,
    option_key TEXT NOT NULL,
    option_text TEXT NOT NULL DEFAULT '',
    is_correct INTEGER NOT NULL DEFAULT -1 CHECK (is_correct IN (-1,0,1)),
    is_selected INTEGER NOT NULL DEFAULT 0 CHECK (is_selected IN (0,1)),
    is_deleted INTEGER NOT NULL DEFAULT 0 CHECK (is_deleted IN (0,1)),
    deleted_at TEXT,
    UNIQUE(study_records_id, option_key)
);

CREATE TABLE IF NOT EXISTS import_logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    users_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    wordbooks_id INTEGER NOT NULL REFERENCES wordbooks(id) ON DELETE CASCADE,
    file_name TEXT NOT NULL,
    file_format TEXT NOT NULL,
    total_rows INTEGER NOT NULL DEFAULT 0,
    success_rows INTEGER NOT NULL DEFAULT 0,
    failed_rows INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'success',
    error_detail TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    is_deleted INTEGER NOT NULL DEFAULT 0 CHECK (is_deleted IN (0,1)),
    deleted_at TEXT
);

-- 基础与高频复合索引（CASE 场景见 explain_indexes.py）
CREATE INDEX IF NOT EXISTS idx_words_wordbook ON words(wordbooks_id, word) WHERE is_deleted = 0;
CREATE INDEX IF NOT EXISTS idx_words_difficulty ON words(wordbooks_id, difficulty_level) WHERE is_deleted = 0;
CREATE INDEX IF NOT EXISTS idx_trans_word ON word_translations(words_id, seq) WHERE is_deleted = 0;
CREATE INDEX IF NOT EXISTS idx_trans_text ON word_translations(translation) WHERE is_deleted = 0;
CREATE INDEX IF NOT EXISTS idx_progress_user ON user_word_progress(users_id, words_id) WHERE is_deleted = 0;
CREATE INDEX IF NOT EXISTS idx_sessions_user ON study_sessions(users_id, status) WHERE is_deleted = 0;
-- Q1/Q2 按日期记忆记录与词本统计覆盖索引
CREATE INDEX IF NOT EXISTS idx_records_user_date_word
    ON study_records(users_id, study_date, words_id, is_correct, score) WHERE is_deleted = 0;
-- Q3 动态难度最近答题窗口与连对统计
CREATE INDEX IF NOT EXISTS idx_records_user_word_correct
    ON study_records(users_id, words_id, is_correct, id DESC) WHERE is_deleted = 0;
-- Q5 会话逐题明细
CREATE INDEX IF NOT EXISTS idx_records_session_user
    ON study_records(study_sessions_id, users_id, id) WHERE is_deleted = 0;
-- Q4 错题按题型与日期筛选
CREATE INDEX IF NOT EXISTS idx_records_user_type_date
    ON study_records(users_id, question_type, study_date, words_id) WHERE is_deleted = 0;
CREATE INDEX IF NOT EXISTS idx_import_user ON import_logs(users_id, created_at) WHERE is_deleted = 0;
-- 审计恢复：按删除时间检索已软删除行
CREATE INDEX IF NOT EXISTS idx_users_deleted ON users(deleted_at DESC) WHERE is_deleted = 1;
CREATE INDEX IF NOT EXISTS idx_wordbooks_deleted ON wordbooks(deleted_at DESC) WHERE is_deleted = 1;
CREATE INDEX IF NOT EXISTS idx_words_deleted ON words(deleted_at DESC) WHERE is_deleted = 1;
CREATE INDEX IF NOT EXISTS idx_trans_deleted ON word_translations(deleted_at DESC) WHERE is_deleted = 1;
CREATE INDEX IF NOT EXISTS idx_progress_deleted ON user_word_progress(deleted_at DESC) WHERE is_deleted = 1;
CREATE INDEX IF NOT EXISTS idx_sessions_deleted ON study_sessions(deleted_at DESC) WHERE is_deleted = 1;
CREATE INDEX IF NOT EXISTS idx_records_deleted ON study_records(deleted_at DESC) WHERE is_deleted = 1;
CREATE INDEX IF NOT EXISTS idx_sro_deleted ON study_record_options(deleted_at DESC) WHERE is_deleted = 1;
CREATE INDEX IF NOT EXISTS idx_import_deleted ON import_logs(deleted_at DESC) WHERE is_deleted = 1;
-- JSON 展开子表：选项键定位与明细回填
CREATE INDEX IF NOT EXISTS idx_sro_record ON study_record_options(study_records_id) WHERE is_deleted = 0;
CREATE INDEX IF NOT EXISTS idx_sro_key ON study_record_options(option_key, is_correct, is_selected)
    WHERE is_deleted = 0;

-- JSON 选项快照展开触发器（替代高频 json_extract 扫描）
CREATE TRIGGER IF NOT EXISTS trg_study_records_options_ai AFTER INSERT ON study_records
BEGIN
    INSERT INTO study_record_options (study_records_id, option_key, option_text, is_correct, is_selected)
    SELECT NEW.id,
           je.value ->> 'key',
           COALESCE(je.value ->> 'text', ''),
           CASE WHEN NEW.correct_keys_json = '[]' THEN -1
                WHEN je.value ->> 'key' IN (SELECT value FROM json_each(NEW.correct_keys_json)) THEN 1
                ELSE 0 END,
           CASE WHEN je.value ->> 'key' IN (SELECT value FROM json_each(NEW.user_answer_json)) THEN 1
                ELSE 0 END
      FROM json_each(NEW.options_json) je
     WHERE json_type(NEW.options_json) = 'array'
       AND json_type(NEW.user_answer_json) = 'array';
END;

-- 唯一事实源触发器：新增答题明细时同步累计进度与会话统计
CREATE TRIGGER IF NOT EXISTS trg_study_records_ai AFTER INSERT ON study_records
BEGIN
    INSERT INTO user_word_progress (
        users_id, words_id, mastery_status, streak_correct, difficulty_level,
        total_attempts, correct_count, updated_at
    ) VALUES (
        NEW.users_id, NEW.words_id, 1,
        CASE WHEN NEW.is_correct = 1 THEN 1 ELSE 0 END,
        NEW.difficulty_level, 1,
        CASE WHEN NEW.is_correct = 1 THEN 1 ELSE 0 END,
        datetime('now','localtime')
    )
    ON CONFLICT(users_id, words_id) DO UPDATE SET
        is_deleted = 0,
        deleted_at = NULL,
        mastery_status = CASE
            WHEN NEW.is_correct = 1 AND user_word_progress.streak_correct + 1 >= 3 THEN 2
            ELSE 1 END,
        streak_correct = CASE
            WHEN NEW.is_correct = 1 THEN user_word_progress.streak_correct + 1
            ELSE 0 END,
        total_attempts = user_word_progress.total_attempts + 1,
        correct_count = user_word_progress.correct_count + NEW.is_correct,
        updated_at = datetime('now','localtime');

    UPDATE study_sessions
       SET total_questions = total_questions + 1,
           correct_count = correct_count + NEW.is_correct,
           total_score = total_score + NEW.score
     WHERE id = NEW.study_sessions_id AND users_id = NEW.users_id AND NEW.question_type != 5;
END;

-- 软删除/恢复答题明细时，按未删除明细重算进度与会话派生列
CREATE TRIGGER IF NOT EXISTS trg_study_records_au
AFTER UPDATE OF is_deleted ON study_records
WHEN NEW.is_deleted != OLD.is_deleted
BEGIN
    UPDATE study_record_options
       SET is_deleted = NEW.is_deleted,
           deleted_at = NEW.deleted_at
     WHERE study_records_id = NEW.id;

    UPDATE user_word_progress
       SET total_attempts = (
               SELECT COUNT(*) FROM study_records
                WHERE users_id = NEW.users_id AND words_id = NEW.words_id AND is_deleted = 0
           ),
           correct_count = (
               SELECT COALESCE(SUM(is_correct), 0) FROM study_records
                WHERE users_id = NEW.users_id AND words_id = NEW.words_id AND is_deleted = 0
           ),
           streak_correct = COALESCE((
               SELECT COUNT(*) FROM study_records
                WHERE users_id = NEW.users_id AND words_id = NEW.words_id AND is_deleted = 0
                  AND id > COALESCE((
                      SELECT MAX(id) FROM study_records
                       WHERE users_id = NEW.users_id AND words_id = NEW.words_id
                         AND is_deleted = 0 AND is_correct = 0
                  ), 0)
           ), 0),
           mastery_status = CASE WHEN COALESCE((
               SELECT COUNT(*) FROM study_records
                WHERE users_id = NEW.users_id AND words_id = NEW.words_id AND is_deleted = 0
                  AND id > COALESCE((
                      SELECT MAX(id) FROM study_records
                       WHERE users_id = NEW.users_id AND words_id = NEW.words_id
                         AND is_deleted = 0 AND is_correct = 0
                  ), 0)
           ), 0) >= 3 THEN 2 ELSE 1 END,
           is_deleted = CASE WHEN EXISTS (
               SELECT 1 FROM study_records
                WHERE users_id = NEW.users_id AND words_id = NEW.words_id AND is_deleted = 0
           ) THEN 0 ELSE is_deleted END,
           updated_at = datetime('now','localtime')
     WHERE users_id = NEW.users_id AND words_id = NEW.words_id;

    UPDATE study_sessions
       SET total_questions = (
               SELECT COUNT(*) FROM study_records
                WHERE study_sessions_id = NEW.study_sessions_id AND users_id = NEW.users_id
                  AND is_deleted = 0 AND question_type != 5
           ),
           correct_count = (
               SELECT COALESCE(SUM(is_correct), 0) FROM study_records
                WHERE study_sessions_id = NEW.study_sessions_id AND users_id = NEW.users_id
                  AND is_deleted = 0 AND question_type != 5
           ),
           total_score = (
               SELECT COALESCE(SUM(score), 0) FROM study_records
                WHERE study_sessions_id = NEW.study_sessions_id AND users_id = NEW.users_id
                  AND is_deleted = 0 AND question_type != 5
           )
     WHERE id = NEW.study_sessions_id AND users_id = NEW.users_id;
END;

-- 物理删除明细时从剩余未删除明细重算（审计清理/彻底清除场景）
CREATE TRIGGER IF NOT EXISTS trg_study_records_ad AFTER DELETE ON study_records
BEGIN
    DELETE FROM user_word_progress
     WHERE users_id = OLD.users_id AND words_id = OLD.words_id
       AND NOT EXISTS (
           SELECT 1 FROM study_records
            WHERE users_id = OLD.users_id AND words_id = OLD.words_id AND is_deleted = 0
       );

    UPDATE user_word_progress
       SET total_attempts = (
               SELECT COUNT(*) FROM study_records
                WHERE users_id = OLD.users_id AND words_id = OLD.words_id AND is_deleted = 0
           ),
           correct_count = (
               SELECT COALESCE(SUM(is_correct), 0) FROM study_records
                WHERE users_id = OLD.users_id AND words_id = OLD.words_id AND is_deleted = 0
           ),
           streak_correct = COALESCE((
               SELECT COUNT(*) FROM study_records
                WHERE users_id = OLD.users_id AND words_id = OLD.words_id AND is_deleted = 0
                  AND id > COALESCE((
                      SELECT MAX(id) FROM study_records
                       WHERE users_id = OLD.users_id AND words_id = OLD.words_id
                         AND is_deleted = 0 AND is_correct = 0
                  ), 0)
           ), 0),
           mastery_status = CASE WHEN COALESCE((
               SELECT COUNT(*) FROM study_records
                WHERE users_id = OLD.users_id AND words_id = OLD.words_id AND is_deleted = 0
                  AND id > COALESCE((
                      SELECT MAX(id) FROM study_records
                       WHERE users_id = OLD.users_id AND words_id = OLD.words_id
                         AND is_deleted = 0 AND is_correct = 0
                  ), 0)
           ), 0) >= 3 THEN 2 ELSE 1 END,
           updated_at = datetime('now','localtime')
     WHERE users_id = OLD.users_id AND words_id = OLD.words_id;

    UPDATE study_sessions
       SET total_questions = MAX(0, total_questions - 1),
           correct_count = MAX(0, correct_count - OLD.is_correct),
           total_score = MAX(0, total_score - OLD.score)
     WHERE id = OLD.study_sessions_id AND users_id = OLD.users_id AND OLD.question_type != 5;
END;
"""

# v1（words 内嵌 translation1~4）→ v2（word_translations 子表）迁移 SQL
MIGRATE_V1_TO_V2_SQL = """
DROP INDEX IF EXISTS idx_words_trans1;
CREATE TABLE IF NOT EXISTS word_translations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    words_id INTEGER NOT NULL REFERENCES words(id) ON DELETE CASCADE,
    seq INTEGER NOT NULL,
    translation TEXT NOT NULL,
    UNIQUE(words_id, seq)
);
INSERT INTO word_translations (words_id, seq, translation)
SELECT id, 1, translation1 FROM words WHERE TRIM(COALESCE(translation1, '')) != ''
UNION ALL
SELECT id, 2, translation2 FROM words WHERE TRIM(COALESCE(translation2, '')) != ''
UNION ALL
SELECT id, 3, translation3 FROM words WHERE TRIM(COALESCE(translation3, '')) != ''
UNION ALL
SELECT id, 4, translation4 FROM words WHERE TRIM(COALESCE(translation4, '')) != '';
ALTER TABLE words DROP COLUMN translation4;
ALTER TABLE words DROP COLUMN translation3;
ALTER TABLE words DROP COLUMN translation2;
ALTER TABLE words DROP COLUMN translation1;
"""

# v2→v3 需要重建的索引与触发器（软删除列加入后生效）
V3_RECREATE_INDEXES = (
    'idx_words_wordbook', 'idx_words_difficulty', 'idx_trans_word', 'idx_trans_text',
    'idx_progress_user', 'idx_records_session', 'idx_records_user_date',
    'idx_records_user_word', 'idx_import_user',
)
V3_RECREATE_TRIGGERS = ('trg_study_records_ai', 'trg_study_records_ad')


class Database:
    """线程安全的 SQLite 数据访问层，提供 execute / executemany / transaction 与软删除审计。"""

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
        if db_path != ":memory:":
            # WAL 允许多读一写并发，NORMAL 在 WAL 下兼顾安全与写入吞吐
            mode = self.execute("PRAGMA journal_mode = WAL").fetchone()[0]
            self.wal_mode = mode
            self.execute("PRAGMA synchronous = NORMAL")
        else:
            self.wal_mode = "memory"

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

    # ------------------------------------------------------------------
    # 软删除与审计恢复
    # ------------------------------------------------------------------
    @staticmethod
    def _check_soft_delete_table(table: str):
        if table not in SOFT_DELETE_TABLES:
            raise ValueError("不支持软删除的表：%s" % table)

    def soft_delete(self, table: str, row_id, where_extra: str = '', params=()) -> bool:
        """将业务记录标记为已删除（不物理移除），供恢复与审计。"""
        self._check_soft_delete_table(table)
        pk = 'token' if table == 'auth_sessions' else 'id'
        sql = ("UPDATE %s SET is_deleted = 1, deleted_at = datetime('now','localtime') "
               "WHERE %s = ? AND is_deleted = 0 %s" % (table, pk, ('AND ' + where_extra) if where_extra else ''))
        cur = self.execute(sql, (row_id,) + tuple(params))
        return cur.rowcount > 0

    def restore_deleted(self, table: str, row_id) -> bool:
        """恢复已软删除的业务记录，同时清理 deleted_at 标记。"""
        self._check_soft_delete_table(table)
        pk = 'token' if table == 'auth_sessions' else 'id'
        cur = self.execute(
            "UPDATE %s SET is_deleted = 0, deleted_at = NULL WHERE %s = ? AND is_deleted = 1" % (table, pk),
            (row_id,),
        )
        return cur.rowcount > 0

    def list_deleted(self, table: str, limit: int = 50) -> list:
        """列出已软删除的记录，供审计页面核对与恢复。"""
        self._check_soft_delete_table(table)
        return self.fetchall(
            "SELECT * FROM %s WHERE is_deleted = 1 ORDER BY deleted_at DESC, id DESC LIMIT ?" % table,
            (limit,),
        )

    # ------------------------------------------------------------------
    # 结构初始化与迁移
    # ------------------------------------------------------------------
    def init_schema(self):
        """幂等执行全部建表、索引、触发器 DDL，完成 v1→v4 迁移并校准统计。"""
        from . import services

        with self._lock:
            c = self.conn
            version = c.execute("PRAGMA user_version").fetchone()[0]
            cols = {r[1] for r in c.execute("PRAGMA table_info(words)")}
            if "translation1" in cols:
                # 外键在事务外临时关闭，DROP COLUMN 不重建 words 表，不伤及子表数据
                c.execute("PRAGMA foreign_keys = OFF")
                try:
                    c.executescript(MIGRATE_V1_TO_V2_SQL)
                finally:
                    c.execute("PRAGMA foreign_keys = ON")
                self._tx_depth = 0
            self._ensure_soft_delete_columns()
            c.executescript(SCHEMA_SQL)
            self._tx_depth = 0
            if version < 3:
                self._migrate_v2_to_v3()
            if version < 4:
                self._migrate_v3_to_v4()
            c.execute("PRAGMA user_version = %d" % SCHEMA_VERSION)
        services.reconcile_progress(self)

    def _migrate_v3_to_v4(self):
        """v3→v4：外键列名统一为「引用表名_主键名」，重建表保留数据并重建索引/触发器。"""
        c = self.conn
        c.execute("PRAGMA foreign_keys = OFF")
        try:
            for typ, name in c.execute(
                "SELECT type, name FROM sqlite_master "
                "WHERE type IN ('index','trigger','view') AND name NOT LIKE 'sqlite_%'"
            ).fetchall():
                c.execute('DROP %s IF EXISTS "%s"' % (typ.upper(), name))
            tables = [r[0] for r in c.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'").fetchall()]
            for t in tables:
                mapping = V4_FK_RENAMES.get(t, {})
                if not mapping:
                    continue
                cols = [r[1] for r in c.execute('PRAGMA table_info("%s")' % t)]
                if not (set(mapping) & set(cols)):
                    continue
                sql = c.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name=?", (t,)).fetchone()[0]
                for old, new in mapping.items():
                    sql = re.sub(r'\b%s\b' % old, new, sql)
                tmp = '__v4_%s' % t
                c.execute('DROP TABLE IF EXISTS "%s"' % tmp)
                sql = re.sub(r'^CREATE\s+TABLE\s+(?:"?%s"?|\\[%s\\])' % (t, t),
                             'CREATE TABLE "%s"' % tmp, sql, count=1, flags=re.I)
                c.execute(sql)
                new_cols = [mapping.get(col, col) for col in cols]
                c.execute('INSERT INTO "%s" (%s) SELECT %s FROM "%s"' % (
                    tmp, ', '.join('"%s"' % x for x in new_cols),
                    ', '.join('"%s"' % x for x in cols), t))
                c.execute('DROP TABLE "%s"' % t)
                c.execute('ALTER TABLE "%s" RENAME TO "%s"' % (tmp, t))
            c.executescript(SCHEMA_SQL)
            self._tx_depth = 0
        finally:
            c.execute("PRAGMA foreign_keys = ON")
        bad = c.execute("PRAGMA foreign_key_check").fetchall()
        if bad:
            raise RuntimeError("v4 外键迁移校验失败: %s" % bad[:3])

    def _ensure_soft_delete_columns(self):
        """为已有表补充 is_deleted / deleted_at 与正确答案键列（幂等）。"""
        c = self.conn
        for table in SOFT_DELETE_TABLES:
            cols = {r[1] for r in c.execute("PRAGMA table_info(%s)" % table)}
            if cols and 'is_deleted' not in cols:
                c.execute("ALTER TABLE %s ADD COLUMN is_deleted INTEGER NOT NULL DEFAULT 0 "
                          "CHECK (is_deleted IN (0,1))" % table)
            if cols and 'deleted_at' not in cols:
                c.execute("ALTER TABLE %s ADD COLUMN deleted_at TEXT" % table)
        rec_cols = {r[1] for r in c.execute("PRAGMA table_info(study_records)")}
        if rec_cols and 'correct_keys_json' not in rec_cols:
            c.execute("ALTER TABLE study_records ADD COLUMN correct_keys_json TEXT NOT NULL DEFAULT '[]'")

    def _migrate_v2_to_v3(self):
        """v2→v3：重建旧索引与触发器、回填 JSON 选项子表。"""
        c = self.conn
        for idx in V3_RECREATE_INDEXES:
            c.execute("DROP INDEX IF EXISTS %s" % idx)
        for trg in V3_RECREATE_TRIGGERS:
            c.execute("DROP TRIGGER IF EXISTS %s" % trg)
        # 重新执行 DDL：以 v3 定义补齐全部复合索引、部分唯一索引与新触发器
        c.executescript(SCHEMA_SQL)
        self._tx_depth = 0
        # 历史明细回填选项快照：历史无正确答案键，is_correct 记 -1（未知）
        c.execute("""
            INSERT OR IGNORE INTO study_record_options
                (study_records_id, option_key, option_text, is_correct, is_selected)
            SELECT r.id, je.value ->> 'key', COALESCE(je.value ->> 'text', ''), -1,
                   CASE WHEN json_type(r.user_answer_json) = 'array'
                          AND je.value ->> 'key' IN (SELECT value FROM json_each(r.user_answer_json))
                        THEN 1 ELSE 0 END
              FROM study_records r, json_each(r.options_json) je
             WHERE json_type(r.options_json) = 'array'
        """)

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
            INSERT OR IGNORE INTO wordbooks (id, name, users_id, is_system, description)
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
                    users_id, wordbooks_id, file_name, file_format,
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
    """建立数据库连接、执行 DDL 与迁移、初始化系统数据，返回 Database 实例。"""
    if db_path is None:
        db_path = os.environ.get("WORD_DB", DEFAULT_DB_PATH)
    db = Database(db_path)
    db.init_schema()
    _seed_initial_data(db)
    return db
