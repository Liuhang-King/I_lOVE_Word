# -*- coding: utf-8 -*-
"""SQLite 虚拟数据库：连接管理、DDL 建表、结构版本迁移与首次启动初始化。"""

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
    SAMPLE_DICT_TXT,
    SYSTEM_WORDBOOK_ID,
    SYSTEM_WORDBOOK_NAME,
)
from .dictionary import parse_dict_file_with_diagnostics, upsert_words

# 结构版本（对齐 docs/00-契约.md §2 与 PRAGMA user_version）
SCHEMA_VERSION = 4

# v3→v4 外键列统一映射：列名 = 引用表名 + "_" + 引用主键名（对应「表.字段」语义）
V4_FK_RENAMES = {
    'auth_sessions': {'user_id': 'users_id'},
    'import_logs': {'user_id': 'users_id', 'wordbook_id': 'wordbooks_id'},
    'study_plans': {'user_id': 'users_id', 'wordbook_id': 'wordbooks_id'},
    'study_record_options': {'record_id': 'study_records_id'},
    'study_records': {'session_id': 'study_sessions_id', 'user_id': 'users_id',
                      'word_id': 'words_id', 'wordbook_id': 'wordbooks_id'},
    'study_sessions': {'plan_id': 'study_plans_id', 'user_id': 'users_id',
                       'wordbook_id': 'wordbooks_id'},
    'user_word_progress': {'user_id': 'users_id', 'word_id': 'words_id'},
    'word_translations': {'word_id': 'words_id'},
    'wordbooks': {'owner_user_id': 'users_id'},
    'words': {'wordbook_id': 'wordbooks_id'},
}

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
    is_system INTEGER NOT NULL DEFAULT 0 CHECK (is_system IN (0,1)),
    description TEXT NOT NULL DEFAULT '',
    source_file TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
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
    difficulty_level INTEGER NOT NULL DEFAULT 1 CHECK (difficulty_level BETWEEN 1 AND 5),
    created_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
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
    is_deleted INTEGER NOT NULL DEFAULT 0 CHECK (is_deleted IN (0,1)),
    deleted_at TEXT,
    UNIQUE(users_id, words_id)
);

CREATE TABLE IF NOT EXISTS study_plans (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    users_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    wordbooks_id INTEGER NOT NULL REFERENCES wordbooks(id) ON DELETE CASCADE,
    name TEXT NOT NULL DEFAULT '',
    total_words INTEGER NOT NULL CHECK (total_words > 0),
    start_date TEXT NOT NULL,
    end_date TEXT NOT NULL,
    plan_days INTEGER NOT NULL CHECK (plan_days > 0),
    daily_new_count INTEGER NOT NULL CHECK (daily_new_count > 0),
    status TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active','paused','completed')),
    created_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    is_deleted INTEGER NOT NULL DEFAULT 0 CHECK (is_deleted IN (0,1)),
    deleted_at TEXT
);

CREATE TABLE IF NOT EXISTS study_sessions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    users_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    wordbooks_id INTEGER NOT NULL REFERENCES wordbooks(id) ON DELETE CASCADE,
    study_plans_id INTEGER REFERENCES study_plans(id) ON DELETE SET NULL,
    status TEXT NOT NULL DEFAULT 'ongoing' CHECK (status IN ('ongoing','finished')),
    total_questions INTEGER NOT NULL DEFAULT 0 CHECK (total_questions >= 0),
    correct_count INTEGER NOT NULL DEFAULT 0 CHECK (correct_count >= 0),
    total_score INTEGER NOT NULL DEFAULT 0 CHECK (total_score >= 0),
    started_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    ended_at TEXT,
    is_deleted INTEGER NOT NULL DEFAULT 0 CHECK (is_deleted IN (0,1)),
    deleted_at TEXT
);

CREATE TABLE IF NOT EXISTS study_records (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    users_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    study_sessions_id INTEGER NOT NULL REFERENCES study_sessions(id) ON DELETE CASCADE,
    wordbooks_id INTEGER NOT NULL REFERENCES wordbooks(id) ON DELETE CASCADE,
    words_id INTEGER NOT NULL REFERENCES words(id) ON DELETE CASCADE,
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
    studied_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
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
    wordbooks_id INTEGER REFERENCES wordbooks(id) ON DELETE SET NULL,
    file_name TEXT NOT NULL,
    file_format TEXT NOT NULL CHECK (file_format IN ('txt','csv')),
    total_rows INTEGER NOT NULL DEFAULT 0 CHECK (total_rows >= 0),
    success_rows INTEGER NOT NULL DEFAULT 0 CHECK (success_rows >= 0),
    failed_rows INTEGER NOT NULL DEFAULT 0 CHECK (failed_rows >= 0),
    status TEXT NOT NULL CHECK (status IN ('success','partial','failed')),
    error_detail TEXT NOT NULL DEFAULT '',
    imported_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    is_deleted INTEGER NOT NULL DEFAULT 0 CHECK (is_deleted IN (0,1)),
    deleted_at TEXT
);

CREATE INDEX IF NOT EXISTS idx_auth_sessions_expires ON auth_sessions(expires_at);
CREATE INDEX IF NOT EXISTS idx_trans_word ON word_translations(words_id, seq) WHERE is_deleted = 0;
CREATE INDEX IF NOT EXISTS idx_trans_text ON word_translations(translation) WHERE is_deleted = 0;
CREATE INDEX IF NOT EXISTS idx_words_difficulty ON words(wordbooks_id, difficulty_level) WHERE is_deleted = 0;
CREATE INDEX IF NOT EXISTS idx_progress_due
    ON user_word_progress(users_id, mastery_status, next_review_date) WHERE is_deleted = 0;
CREATE INDEX IF NOT EXISTS idx_progress_mastered
    ON user_word_progress(users_id, mastery_status) WHERE is_deleted = 0;
CREATE INDEX IF NOT EXISTS idx_records_user_date ON study_records(users_id, study_date) WHERE is_deleted = 0;
CREATE INDEX IF NOT EXISTS idx_records_user_book_date
    ON study_records(users_id, wordbooks_id, study_date) WHERE is_deleted = 0;
CREATE INDEX IF NOT EXISTS idx_records_session ON study_records(study_sessions_id) WHERE is_deleted = 0;
CREATE INDEX IF NOT EXISTS idx_records_user_word
    ON study_records(users_id, words_id, studied_at DESC) WHERE is_deleted = 0;
-- 统计聚合覆盖索引：#17/#18 的 COUNT/SUM/COUNT(DISTINCT words_id) 可免回表
CREATE INDEX IF NOT EXISTS idx_records_stats_cover
    ON study_records(users_id, study_date, words_id, wordbooks_id, is_correct, score, duration_ms)
    WHERE is_deleted = 0;
-- 高频场景复合索引（最近答题窗口、错题按题型筛选、会话逐题明细）
CREATE INDEX IF NOT EXISTS idx_records_user_word_id
    ON study_records(users_id, words_id, id DESC, is_correct) WHERE is_deleted = 0;
CREATE INDEX IF NOT EXISTS idx_records_session_user
    ON study_records(study_sessions_id, users_id, id) WHERE is_deleted = 0;
CREATE INDEX IF NOT EXISTS idx_records_user_type_date
    ON study_records(users_id, question_type, study_date, words_id) WHERE is_deleted = 0;
CREATE INDEX IF NOT EXISTS idx_sessions_user_started
    ON study_sessions(users_id, started_at DESC) WHERE is_deleted = 0;
CREATE INDEX IF NOT EXISTS idx_plans_user_status ON study_plans(users_id, status) WHERE is_deleted = 0;
CREATE INDEX IF NOT EXISTS idx_import_logs_user
    ON import_logs(users_id, imported_at DESC) WHERE is_deleted = 0;
-- 审计恢复：按删除时间检索已软删除行
CREATE INDEX IF NOT EXISTS idx_users_deleted ON users(deleted_at DESC) WHERE is_deleted = 1;
CREATE INDEX IF NOT EXISTS idx_wordbooks_deleted ON wordbooks(deleted_at DESC) WHERE is_deleted = 1;
CREATE INDEX IF NOT EXISTS idx_words_deleted ON words(deleted_at DESC) WHERE is_deleted = 1;
CREATE INDEX IF NOT EXISTS idx_trans_deleted ON word_translations(deleted_at DESC) WHERE is_deleted = 1;
CREATE INDEX IF NOT EXISTS idx_progress_deleted ON user_word_progress(deleted_at DESC) WHERE is_deleted = 1;
CREATE INDEX IF NOT EXISTS idx_plans_deleted ON study_plans(deleted_at DESC) WHERE is_deleted = 1;
CREATE INDEX IF NOT EXISTS idx_sessions_deleted ON study_sessions(deleted_at DESC) WHERE is_deleted = 1;
CREATE INDEX IF NOT EXISTS idx_records_deleted ON study_records(deleted_at DESC) WHERE is_deleted = 1;
CREATE INDEX IF NOT EXISTS idx_sro_deleted ON study_record_options(deleted_at DESC) WHERE is_deleted = 1;
CREATE INDEX IF NOT EXISTS idx_import_deleted ON import_logs(deleted_at DESC) WHERE is_deleted = 1;
-- JSON 展开子表索引
CREATE INDEX IF NOT EXISTS idx_sro_record ON study_record_options(study_records_id) WHERE is_deleted = 0;
CREATE INDEX IF NOT EXISTS idx_sro_key ON study_record_options(option_key, is_correct, is_selected)
    WHERE is_deleted = 0;

-- JSON 选项快照展开触发器
CREATE TRIGGER IF NOT EXISTS trg_study_records_options_ai AFTER INSERT ON study_records
BEGIN
    INSERT INTO study_record_options (study_records_id, option_key, option_text, is_correct, is_selected)
    SELECT NEW.id,
           je.value ->> 'key',
           COALESCE(je.value ->> 'text', ''),
           CASE WHEN je.value ->> 'key' IN (SELECT value FROM json_each(NEW.correct_answer_json)) THEN 1
                ELSE 0 END,
           CASE WHEN je.value ->> 'key' IN (SELECT value FROM json_each(NEW.user_answer_json)) THEN 1
                ELSE 0 END
      FROM json_each(NEW.options_json) je
     WHERE json_type(NEW.options_json) = 'array'
       AND json_type(NEW.user_answer_json) = 'array'
       AND json_type(NEW.correct_answer_json) = 'array';
END;

-- 唯一事实源触发器：study_records 明细同步维护派生统计
CREATE TRIGGER IF NOT EXISTS trg_study_records_ai AFTER INSERT ON study_records
BEGIN
    INSERT INTO user_word_progress (
        users_id, words_id, mastery_status, streak_correct, difficulty_level,
        total_attempts, correct_count, accuracy_rate, last_study_at
    ) VALUES (
        NEW.users_id, NEW.words_id, 1,
        CASE WHEN NEW.source_type != 'practice' AND NEW.is_correct = 1 THEN 1 ELSE 0 END,
        NEW.difficulty_level, 1,
        CASE WHEN NEW.is_correct = 1 THEN 1 ELSE 0 END,
        CASE WHEN NEW.is_correct = 1 THEN 1.0 ELSE 0.0 END,
        NEW.studied_at
    )
    ON CONFLICT(users_id, words_id) DO UPDATE SET
        is_deleted = 0,
        deleted_at = NULL,
        mastery_status = CASE
            WHEN NEW.source_type = 'practice' THEN user_word_progress.mastery_status
            WHEN NEW.is_correct = 1 AND user_word_progress.streak_correct + 1 >= 3 THEN 2
            ELSE 1 END,
        streak_correct = CASE
            WHEN NEW.source_type = 'practice' THEN user_word_progress.streak_correct
            WHEN NEW.is_correct = 1 THEN user_word_progress.streak_correct + 1
            ELSE 0 END,
        total_attempts = user_word_progress.total_attempts + 1,
        correct_count = user_word_progress.correct_count + NEW.is_correct,
        accuracy_rate = CAST(user_word_progress.correct_count + NEW.is_correct AS REAL)
                        / (user_word_progress.total_attempts + 1),
        last_study_at = NEW.studied_at,
        updated_at = datetime('now','localtime');

    UPDATE study_sessions
       SET total_questions = total_questions + 1,
           correct_count = correct_count + NEW.is_correct,
           total_score = total_score + NEW.score
     WHERE id = NEW.study_sessions_id AND users_id = NEW.users_id;
END;

-- 软删除/恢复明细时按未删除明细重算派生统计
CREATE TRIGGER IF NOT EXISTS trg_study_records_au
AFTER UPDATE OF is_deleted ON study_records
WHEN NEW.is_deleted != OLD.is_deleted
BEGIN
    UPDATE study_record_options
       SET is_deleted = NEW.is_deleted, deleted_at = NEW.deleted_at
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
           accuracy_rate = COALESCE((
               SELECT CAST(SUM(is_correct) AS REAL) / COUNT(*) FROM study_records
                WHERE users_id = NEW.users_id AND words_id = NEW.words_id AND is_deleted = 0
           ), 0.0),
           streak_correct = COALESCE((
               SELECT COUNT(*) FROM study_records
                WHERE users_id = NEW.users_id AND words_id = NEW.words_id AND is_deleted = 0
                  AND id > COALESCE((
                      SELECT MAX(id) FROM study_records
                       WHERE users_id = NEW.users_id AND words_id = NEW.words_id
                         AND is_deleted = 0 AND is_correct = 0
                  ), 0)
           ), 0),
           is_deleted = CASE WHEN EXISTS (
               SELECT 1 FROM study_records
                WHERE users_id = NEW.users_id AND words_id = NEW.words_id AND is_deleted = 0
           ) THEN 0 ELSE is_deleted END,
           updated_at = datetime('now','localtime')
     WHERE users_id = NEW.users_id AND words_id = NEW.words_id;

    UPDATE user_word_progress
       SET mastery_status = CASE WHEN streak_correct >= 3 THEN 2 ELSE 1 END
     WHERE users_id = NEW.users_id AND words_id = NEW.words_id;

    UPDATE study_sessions
       SET total_questions = (
               SELECT COUNT(*) FROM study_records
                WHERE study_sessions_id = NEW.study_sessions_id AND users_id = NEW.users_id AND is_deleted = 0
           ),
           correct_count = (
               SELECT COALESCE(SUM(is_correct), 0) FROM study_records
                WHERE study_sessions_id = NEW.study_sessions_id AND users_id = NEW.users_id AND is_deleted = 0
           ),
           total_score = (
               SELECT COALESCE(SUM(score), 0) FROM study_records
                WHERE study_sessions_id = NEW.study_sessions_id AND users_id = NEW.users_id AND is_deleted = 0
           )
     WHERE id = NEW.study_sessions_id AND users_id = NEW.users_id;
END;

-- 物理删除明细时从剩余未删除明细重算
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
           accuracy_rate = COALESCE((
               SELECT CAST(SUM(is_correct) AS REAL) / COUNT(*) FROM study_records
                WHERE users_id = OLD.users_id AND words_id = OLD.words_id AND is_deleted = 0
           ), 0.0),
           streak_correct = COALESCE((
               SELECT COUNT(*) FROM study_records
                WHERE users_id = OLD.users_id AND words_id = OLD.words_id AND is_deleted = 0
                  AND id > COALESCE((
                      SELECT MAX(id) FROM study_records
                       WHERE users_id = OLD.users_id AND words_id = OLD.words_id
                         AND is_deleted = 0 AND is_correct = 0
                  ), 0)
           ), 0),
           updated_at = datetime('now','localtime')
     WHERE users_id = OLD.users_id AND words_id = OLD.words_id;

    UPDATE user_word_progress
       SET mastery_status = CASE WHEN streak_correct >= 3 THEN 2 ELSE 1 END
     WHERE users_id = OLD.users_id AND words_id = OLD.words_id;

    UPDATE study_sessions
       SET total_questions = MAX(0, total_questions - 1),
           correct_count = MAX(0, correct_count - OLD.is_correct),
           total_score = MAX(0, total_score - OLD.score)
     WHERE id = OLD.study_sessions_id AND users_id = OLD.users_id;
END;
"""


def _get_schema_version(conn) -> int:
    """读取 PRAGMA user_version，作为数据库结构版本标识。"""
    row = conn.execute("PRAGMA user_version").fetchone()
    return int(row[0]) if row else 0


def _set_schema_version(conn, version: int):
    """写入 PRAGMA user_version（PRAGMA 不接受参数绑定，仅允许整数）。"""
    conn.execute("PRAGMA user_version = %d" % int(version))


def _ensure_meaning_hint_column(conn):
    """旧库平滑迁移：缺 meaning_hint 列时补齐，历史词条该列为空串；空库跳过。"""
    if not conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'words'"
    ).fetchone():
        return
    columns = {r[1] for r in conn.execute("PRAGMA table_info(words)").fetchall()}
    if "meaning_hint" not in columns:
        conn.execute(
            "ALTER TABLE words ADD COLUMN meaning_hint TEXT NOT NULL DEFAULT ''"
        )


def _migrate_v2_translations(conn):
    """v1→v2：words 固定 translation1~4 无损搬迁至 word_translations 子表并删除旧列。"""
    columns = {r[1] for r in conn.execute("PRAGMA table_info(words)").fetchall()}
    if "translation1" not in columns:
        return
    conn.execute("PRAGMA foreign_keys = OFF")
    try:
        conn.executescript("""
        DROP INDEX IF EXISTS idx_words_translation1;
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
        """)
    finally:
        conn.execute("PRAGMA foreign_keys = ON")


SOFT_DELETE_TABLES = (
    'users', 'auth_sessions', 'wordbooks', 'words', 'word_translations',
    'user_word_progress', 'study_plans', 'study_sessions', 'study_records', 'import_logs',
)

V3_RECREATE_INDEXES = (
    'idx_words_difficulty', 'idx_progress_due', 'idx_progress_mastered',
    'idx_records_user_date', 'idx_records_user_book_date', 'idx_records_session',
    'idx_records_user_word', 'idx_records_stats_cover', 'idx_sessions_user_started',
    'idx_plans_user_status', 'idx_import_logs_user',
    'ux_wordbooks_owner_name', 'ux_wordbooks_system_name',
)
V3_RECREATE_TRIGGERS = ('trg_study_records_ai', 'trg_study_records_ad')


def _ensure_soft_delete_columns(conn):
    """v2→v3：为已有业务表补齐软删除审计列（幂等）。"""
    for table in SOFT_DELETE_TABLES:
        cols = {r[1] for r in conn.execute("PRAGMA table_info(%s)" % table)}
        if not cols:
            continue
        if 'is_deleted' not in cols:
            conn.execute("ALTER TABLE %s ADD COLUMN is_deleted INTEGER NOT NULL DEFAULT 0 "
                         "CHECK (is_deleted IN (0,1))" % table)
        if 'deleted_at' not in cols:
            conn.execute("ALTER TABLE %s ADD COLUMN deleted_at TEXT" % table)


def _migrate_v3(conn):
    """v2→v3：重建旧索引与触发器并回填历史 JSON 选项快照。"""
    for idx in V3_RECREATE_INDEXES:
        conn.execute("DROP INDEX IF EXISTS %s" % idx)
    for trg in V3_RECREATE_TRIGGERS:
        conn.execute("DROP TRIGGER IF EXISTS %s" % trg)
    conn.executescript(SCHEMA_SQL)
    conn.execute("""
        INSERT OR IGNORE INTO study_record_options
            (study_records_id, option_key, option_text, is_correct, is_selected)
        SELECT r.id, je.value ->> 'key', COALESCE(je.value ->> 'text', ''), -1,
               CASE WHEN je.value ->> 'key' IN (SELECT value FROM json_each(r.user_answer_json))
                    THEN 1 ELSE 0 END
          FROM study_records r, json_each(r.options_json) je
         WHERE json_type(r.options_json) = 'array'
           AND json_type(r.user_answer_json) = 'array'
    """)


def _migrate_v4(conn):
    """v3→v4：外键列名统一为「引用表名_主键名」，重建表保留数据并重建索引/触发器。"""
    conn.execute("PRAGMA foreign_keys = OFF")
    try:
        for typ, name in conn.execute(
            "SELECT type, name FROM sqlite_master "
            "WHERE type IN ('index','trigger','view') AND name NOT LIKE 'sqlite_%'"
        ).fetchall():
            conn.execute('DROP %s IF EXISTS "%s"' % (typ.upper(), name))
        tables = [r[0] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'").fetchall()]
        for t in tables:
            mapping = V4_FK_RENAMES.get(t, {})
            if not mapping:
                continue
            cols = [r[1] for r in conn.execute('PRAGMA table_info("%s")' % t)]
            if not (set(mapping) & set(cols)):
                continue
            sql = conn.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name=?", (t,)).fetchone()[0]
            for old, new in mapping.items():
                sql = re.sub(r'\b%s\b' % old, new, sql)
            tmp = '__v4_%s' % t
            conn.execute('DROP TABLE IF EXISTS "%s"' % tmp)
            sql = re.sub(r'^CREATE\s+TABLE\s+(?:"?%s"?|\\[%s\\])' % (t, t),
                         'CREATE TABLE "%s"' % tmp, sql, count=1, flags=re.I)
            conn.execute(sql)
            new_cols = [mapping.get(col, col) for col in cols]
            conn.execute('INSERT INTO "%s" (%s) SELECT %s FROM "%s"' % (
                tmp, ', '.join('"%s"' % x for x in new_cols),
                ', '.join('"%s"' % x for x in cols), t))
            conn.execute('DROP TABLE "%s"' % t)
            conn.execute('ALTER TABLE "%s" RENAME TO "%s"' % (tmp, t))
        conn.executescript(SCHEMA_SQL)
    finally:
        conn.execute("PRAGMA foreign_keys = ON")
    bad = conn.execute("PRAGMA foreign_key_check").fetchall()
    if bad:
        raise RuntimeError("v4 外键迁移校验失败: %s" % bad[:3])


# 按目标版本号顺序登记的迁移步骤；新增结构变更时追加版本并在此登记
_MIGRATION_STEPS = {
    1: _ensure_meaning_hint_column,
    2: _migrate_v2_translations,
    3: _migrate_v3,
    4: _migrate_v4,
}


def _migrate_schema(conn_or_db, current_version=None) -> int:
    """通用迁移入口：兼容旧库缺列迁移，按版本顺序执行并写入 PRAGMA user_version。

    接受 Database 实例或 sqlite3.Connection；current_version 省略时从 PRAGMA 读取。
    """
    conn = conn_or_db.conn if hasattr(conn_or_db, "conn") else conn_or_db
    version = int(current_version if current_version is not None else _get_schema_version(conn))

    # 先保留既有 PRAGMA table_info(words) 检测与 ALTER TABLE 兼容迁移
    _ensure_meaning_hint_column(conn)
    _ensure_soft_delete_columns(conn)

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
        if db_path != ":memory:":
            self.wal_mode = self.execute("PRAGMA journal_mode = WAL").fetchone()[0]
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
        """幂等执行全部建表、索引、触发器 DDL、旧库平滑迁移并校准派生统计。"""
        with self._lock:
            self.conn.executescript(SCHEMA_SQL)
            self._tx_depth = 0
            _ensure_meaning_hint_column(self.conn)
            _ensure_soft_delete_columns(self.conn)
            _migrate_schema(self.conn)
        from . import services
        if hasattr(services, "reconcile_progress"):
            services.reconcile_progress(self)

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
        with self._lock:
            return self.conn.execute(sql, (row_id,) + tuple(params)).rowcount > 0

    def restore_deleted(self, table: str, row_id) -> bool:
        """恢复已软删除的业务记录，同时清理 deleted_at 标记。"""
        self._check_soft_delete_table(table)
        pk = 'token' if table == 'auth_sessions' else 'id'
        with self._lock:
            return self.conn.execute(
                "UPDATE %s SET is_deleted = 0, deleted_at = NULL WHERE %s = ? AND is_deleted = 1" % (table, pk),
                (row_id,),
            ).rowcount > 0

    def list_deleted(self, table: str, limit: int = 50) -> list:
        """列出已软删除的记录，供审计页面核对与恢复。"""
        self._check_soft_delete_table(table)
        return self.fetchall(
            "SELECT * FROM %s WHERE is_deleted = 1 ORDER BY deleted_at DESC, id DESC LIMIT ?" % table,
            (limit,),
        )

    def close(self):
        with self._lock:
            self.conn.close()


def _seed_initial_data(db: Database):
    """初始化公共词本、演示用户，并导入示例词典（文件不存在则跳过）。"""
    from .auth import hash_password  # 延迟导入避免循环依赖

    with db.transaction():
        db.execute(
            """
            INSERT OR IGNORE INTO wordbooks (id, name, users_id, is_system, description, source_file)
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
                    users_id, wordbooks_id, file_name, file_format,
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
