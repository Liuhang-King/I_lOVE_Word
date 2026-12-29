# -*- coding: utf-8 -*-
"""核心业务服务层（M1~M6）：词本、导入、查询、背词、报告、难度、复习与每日计划。

所有业务 SQL 均带 users_id 隔离；仅 is_system=1 的公共词本与词条可跨用户读取。
"""

import itertools
import json
import os
import random
import re
import threading
from datetime import date, datetime, timedelta

from .auth import now_str, today_str
from .constants import (
    DEFAULT_PAGE,
    DEFAULT_PAGE_SIZE,
    DIFFICULTY_DOWN_THRESHOLD,
    DIFFICULTY_UP_THRESHOLD,
    DYNAMIC_DIFFICULTY_WINDOW,
    ERR_CONFLICT,
    ERR_FILE_FORMAT,
    ERR_FORBIDDEN,
    ERR_NOT_FOUND,
    ERR_PARAM,
    IMPORT_FORMATS,
    IMPORT_MAX_BYTES,
    MASTERY_STREAK_THRESHOLD,
    MAX_PAGE_SIZE,
    PLAN_DEFAULT_DAYS,
    PLAN_STATUSES,
    QUESTION_OPTION_COUNT,
    QUESTION_TYPES,
    QUERY_DIRECTIONS,
    REPORT_GRANULARITIES,
    REVIEW_INTERVALS_DAYS,
    SCORE_BY_LEVEL,
    SOURCE_TYPES,
    calc_daily_new_count,
    calc_initial_difficulty,
)
from .dictionary import (
    normalize_translation,
    parse_dict_file_with_diagnostics,
    strip_pos_prefix,
    upsert_words,
)
from .errors import ApiError

# 会话抽题队列与题目快照（仅保存内存态，重启后由最近题目兜底）
_SESSION_LOCK = threading.RLock()
_SESSION_QUEUES = {}
_SESSION_META = {}
_SESSION_QUESTIONS = {}

CHINESE_RE = re.compile(r"[\u4e00-\u9fff]")
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
KEYS = "ABCDEF"


# ---------------------------------------------------------------------------
# 通用工具
# ---------------------------------------------------------------------------

def parse_int(value, name: str, default=None, min_val=None, max_val=None):
    """校验并转换整数参数。"""
    if value is None or value == "":
        return default
    try:
        result = int(value)
    except (ValueError, TypeError):
        raise ApiError(ERR_PARAM, "%s 须为整数" % name)
    if min_val is not None and result < min_val:
        raise ApiError(ERR_PARAM, "%s 不能小于 %d" % (name, min_val))
    if max_val is not None and result > max_val:
        raise ApiError(ERR_PARAM, "%s 不能大于 %d" % (name, max_val))
    return result


def parse_date(value, name: str, default=None):
    """校验 YYYY-MM-DD 日期参数。"""
    if value is None or value == "":
        return default
    if not isinstance(value, str) or not DATE_RE.match(value):
        raise ApiError(ERR_PARAM, "%s 须为 YYYY-MM-DD 格式" % name)
    try:
        datetime.strptime(value, "%Y-%m-%d")
    except ValueError:
        raise ApiError(ERR_PARAM, "%s 不是有效日期" % name)
    return value


def parse_pagination(page=None, page_size=None):
    """解析分页参数：page >= 1，page_size 1~100。"""
    p = parse_int(page, "page", DEFAULT_PAGE, min_val=1)
    s = parse_int(page_size, "page_size", DEFAULT_PAGE_SIZE, min_val=1, max_val=MAX_PAGE_SIZE)
    return p, s


def add_days(date_str: str, days: int) -> str:
    """日期字符串加 N 天。"""
    return (datetime.strptime(date_str, "%Y-%m-%d") + timedelta(days=days)).strftime("%Y-%m-%d")


def paginate(items: list, page: int, page_size: int) -> dict:
    """对内存列表分页。"""
    total = len(items)
    start = (page - 1) * page_size
    return {"total": total, "page": page, "page_size": page_size, "items": items[start:start + page_size]}


def translations_of(row: dict):
    """提取词条的非空中文义项（来自 word_translations 子表挂载的 translations）。"""
    value = row.get("translations")
    if isinstance(value, (list, tuple)):
        return [str(t or "").strip() for t in value if str(t or "").strip()]
    return [str(row.get("translation1") or "").strip()] if row.get("translation1") else []


def load_translation_map(db, word_ids=None):
    """批量读取词义映射 {words_id: [义项1, ...]}，按 seq 升序，避免 N+1 查询。"""
    sql = "SELECT words_id, translation FROM word_translations WHERE is_deleted = 0"
    params = ()
    if word_ids is not None:
        ids = [int(w) for w in word_ids]
        if not ids:
            return {}
        sql += " AND words_id IN (%s)" % ",".join("?" * len(ids))
        params = tuple(ids)
    sql += " ORDER BY words_id ASC, seq ASC, id ASC"
    result = {}
    for r in db.fetchall(sql, params):
        result.setdefault(r["words_id"], []).append(r["translation"])
    return result


def attach_translations(db, rows: list, translate_map: dict = None):
    """给词条行列表挂载 translations 字段，原地返回。"""
    if not rows:
        return rows
    key = "id" if all("id" in r for r in rows) else "words_id"
    ids = [r[key] for r in rows]
    mapping = translate_map if translate_map is not None else load_translation_map(db, ids)
    for r in rows:
        r["translations"] = mapping.get(r[key], [])
    return rows


def reconcile_progress(db) -> int:
    """从 study_records 明细全量重算 user_word_progress 与 study_sessions 派生统计。"""
    with db.transaction():
        db.execute("""
            UPDATE user_word_progress
               SET is_deleted = 1, deleted_at = datetime('now','localtime')
             WHERE is_deleted = 0 AND NOT EXISTS (
                 SELECT 1 FROM study_records r
                  WHERE r.is_deleted = 0
                    AND r.users_id = user_word_progress.users_id
                    AND r.words_id = user_word_progress.words_id
             )
        """)
        db.execute("""
            INSERT OR IGNORE INTO user_word_progress (
                users_id, words_id, mastery_status, streak_correct, difficulty_level,
                total_attempts, correct_count, accuracy_rate
            )
            SELECT DISTINCT r.users_id, r.words_id, 1, 0, r.difficulty_level, 0, 0, 0.0
              FROM study_records r
             WHERE r.is_deleted = 0
        """)
        db.execute("""
            UPDATE user_word_progress
               SET total_attempts = (
                       SELECT COUNT(*) FROM study_records r
                        WHERE r.is_deleted = 0
                          AND r.users_id = user_word_progress.users_id
                          AND r.words_id = user_word_progress.words_id
                   ),
                   correct_count = (
                       SELECT COALESCE(SUM(r.is_correct), 0) FROM study_records r
                        WHERE r.is_deleted = 0
                          AND r.users_id = user_word_progress.users_id
                          AND r.words_id = user_word_progress.words_id
                   ),
                   accuracy_rate = COALESCE((
                       SELECT CAST(SUM(r.is_correct) AS REAL) / COUNT(*) FROM study_records r
                        WHERE r.is_deleted = 0
                          AND r.users_id = user_word_progress.users_id
                          AND r.words_id = user_word_progress.words_id
                   ), 0.0),
                   streak_correct = COALESCE((
                       SELECT COUNT(*) FROM study_records r
                        WHERE r.is_deleted = 0
                          AND r.users_id = user_word_progress.users_id
                          AND r.words_id = user_word_progress.words_id
                          AND r.id > COALESCE((
                              SELECT MAX(r2.id) FROM study_records r2
                               WHERE r2.is_deleted = 0
                                 AND r2.users_id = user_word_progress.users_id
                                 AND r2.words_id = user_word_progress.words_id
                                 AND r2.is_correct = 0
                          ), 0)
                   ), 0),
                   is_deleted = 0,
                   deleted_at = NULL
        """)
        db.execute("""
            UPDATE user_word_progress
               SET mastery_status = CASE WHEN streak_correct >= 3 THEN 2 ELSE 1 END
             WHERE is_deleted = 0
        """)
        db.execute("""
            UPDATE study_sessions
               SET total_questions = (
                       SELECT COUNT(*) FROM study_records r
                        WHERE r.is_deleted = 0 AND r.study_sessions_id = study_sessions.id
                   ),
                   correct_count = (
                       SELECT COALESCE(SUM(r.is_correct), 0) FROM study_records r
                        WHERE r.is_deleted = 0 AND r.study_sessions_id = study_sessions.id
                   ),
                   total_score = (
                       SELECT COALESCE(SUM(r.score), 0) FROM study_records r
                        WHERE r.is_deleted = 0 AND r.study_sessions_id = study_sessions.id
                   )
        """)
    return 0


def clean_translations(row: dict):
    """提取去除词性前缀后的非空释义列表。"""
    result = []
    for text in translations_of(row):
        clean, _ = strip_pos_prefix(text)
        if clean:
            result.append(clean)
    return result


def accessible_wordbook(db, users_id: int, wordbooks_id: int, writable: bool = False) -> dict:
    """校验词本可见性/可写性，返回词本字典。"""
    book = db.fetchone("SELECT * FROM wordbooks WHERE id = ? AND is_deleted = 0", (wordbooks_id,))
    if not book:
        raise ApiError(ERR_NOT_FOUND, "词本不存在")
    is_owner = book["is_system"] == 0 and book["users_id"] == users_id
    if not is_owner and book["is_system"] != 1:
        raise ApiError(ERR_FORBIDDEN, "无权访问该词本")
    if writable and not is_owner:
        raise ApiError(ERR_FORBIDDEN, "系统公共词本为只读，不可修改")
    return book


def accessible_word(db, users_id: int, words_id: int) -> dict:
    """校验单词所属词本是否对当前用户可见。"""
    row = db.fetchone(
        """
        SELECT w.* FROM words w
        JOIN wordbooks b ON b.id = w.wordbooks_id
        WHERE w.is_deleted = 0 AND b.is_deleted = 0
          AND w.id = ? AND (b.is_system = 1 OR b.users_id = ?)
        """,
        (words_id, users_id),
    )
    if not row:
        raise ApiError(ERR_NOT_FOUND, "单词不存在")
    return row


def wordbook_scope_sql(alias: str = "b", user_id_var: str = "?"):
    """返回词本可见性 SQL 片段。"""
    return "(%s.is_deleted = 0 AND (%s.is_system = 1 OR %s.users_id = %s))" % (
        alias, alias, alias, user_id_var
    )


def _get_progress(db, users_id: int, words_id: int):
    return db.fetchone(
        "SELECT * FROM user_word_progress WHERE is_deleted = 0 AND users_id = ? AND words_id = ?",
        (users_id, words_id),
    )


def _progress_dict(progress: dict = None) -> dict:
    """规范化进度字典，确保字段齐全。"""
    if not progress:
        return {
            "mastery_status": 0,
            "streak_correct": 0,
            "difficulty_level": 1,
            "total_attempts": 0,
            "correct_count": 0,
            "accuracy_rate": 0.0,
            "review_step": 0,
            "next_review_date": None,
            "last_study_at": None,
        }
    return {
        "mastery_status": progress["mastery_status"],
        "streak_correct": progress["streak_correct"],
        "difficulty_level": progress["difficulty_level"],
        "total_attempts": progress["total_attempts"],
        "correct_count": progress["correct_count"],
        "accuracy_rate": progress["accuracy_rate"],
        "review_step": progress["review_step"],
        "next_review_date": progress["next_review_date"],
        "last_study_at": progress["last_study_at"],
    }


# ---------------------------------------------------------------------------
# M1 导入模块
# ---------------------------------------------------------------------------

def import_dictionary(db, users_id: int, wordbooks_id: int, file_path: str, file_name: str = None) -> dict:
    """识别格式→解析→单事务批量 upsert→写 import_logs。"""
    book = accessible_wordbook(db, users_id, wordbooks_id, writable=True)
    base_name = file_name or os.path.basename(file_path)
    ext = os.path.splitext(base_name)[1].lower().lstrip(".")
    if ext not in IMPORT_FORMATS:
        raise ApiError(ERR_FILE_FORMAT, "仅支持 .txt 与 .csv 词典文件")
    if not os.path.isfile(file_path):
        raise ApiError(ERR_FILE_FORMAT, "上传文件不存在或无法读取")
    if os.path.getsize(file_path) > IMPORT_MAX_BYTES:
        raise ApiError(ERR_FILE_FORMAT, "文件大小不能超过 10MB")
    try:
        rows, total_rows, failures = parse_dict_file_with_diagnostics(file_path)
    except Exception as exc:
        raise ApiError(ERR_FILE_FORMAT, "词典文件解析失败：%s" % exc)

    # 单次导入仅一个外层事务：词条写入、source_file 更新与 import_logs 插入同生共死
    with db.transaction():
        success_rows = upsert_words(db, wordbooks_id, rows, in_transaction=True)
        failed_rows = max(total_rows - len(rows), len(failures))
        if total_rows == 0 or success_rows == 0:
            status, err_detail = "failed", "；".join(failures[:20]) or "未解析到有效词条"
        elif failed_rows > 0:
            status, err_detail = "partial", "；".join(failures[:20])
        else:
            status, err_detail = "success", ""

        db.execute(
            """
            UPDATE wordbooks SET source_file = ?, updated_at = datetime('now','localtime')
            WHERE id = ?
            """,
            (base_name, wordbooks_id),
        )
        cur = db.execute(
            """
            INSERT INTO import_logs (
                users_id, wordbooks_id, file_name, file_format,
                total_rows, success_rows, failed_rows, status, error_detail
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (users_id, wordbooks_id, base_name, ext, total_rows, success_rows, failed_rows, status, err_detail),
        )
        log_id = cur.lastrowid
    return {
        "log_id": log_id,
        "file_name": base_name,
        "file_format": ext,
        "total_rows": total_rows,
        "success_rows": success_rows,
        "failed_rows": failed_rows,
        "status": status,
        "error_detail": err_detail,
    }


def get_import_logs(db, users_id: int, wordbooks_id: int = None, page: int = 1, page_size: int = 20) -> dict:
    """分页查询当前用户的导入历史。"""
    p, s = parse_pagination(page, page_size)
    where = ["is_deleted = 0", "users_id = ?"]
    params = [users_id]
    if wordbooks_id is not None:
        where.append("wordbooks_id = ?")
        params.append(parse_int(wordbooks_id, "wordbooks_id", min_val=1))
    clause = " AND ".join(where)
    total = db.fetchone("SELECT COUNT(*) AS c FROM import_logs WHERE %s" % clause, params)["c"]
    rows = db.fetchall(
        """
        SELECT id, wordbooks_id, file_name, file_format, total_rows, success_rows,
               failed_rows, status, error_detail, imported_at
        FROM import_logs WHERE %s
        ORDER BY id DESC LIMIT ? OFFSET ?
        """ % clause,
        params + [s, (p - 1) * s],
    )
    return {"total": total, "page": p, "page_size": s, "items": rows}


# ---------------------------------------------------------------------------
# 词本管理（M6）
# ---------------------------------------------------------------------------

def list_wordbooks(db, users_id: int) -> list:
    """列出系统公共词本与当前用户个人词本，附带词条数与未学习词数。"""
    rows = db.fetchall(
        """
        SELECT b.id, b.name, b.is_system, b.users_id, b.description, b.source_file,
               (SELECT COUNT(*) FROM words w
                  WHERE w.is_deleted = 0 AND w.wordbooks_id = b.id) AS word_count,
               (SELECT COUNT(*) FROM words w
                  WHERE w.is_deleted = 0 AND w.wordbooks_id = b.id
                    AND NOT EXISTS (
                        SELECT 1 FROM user_word_progress p
                        WHERE p.is_deleted = 0 AND p.users_id = ?
                          AND p.words_id = w.id AND p.mastery_status > 0
                    )) AS unlearned_count
        FROM wordbooks b
        WHERE %s
        ORDER BY b.is_system DESC, b.id ASC
        """ % wordbook_scope_sql(),
        (users_id, users_id),
    )
    for row in rows:
        row["learned_count"] = max(0, int(row["word_count"] or 0) - int(row["unlearned_count"] or 0))
    return rows


def create_wordbook(db, users_id: int, name: str, description: str = "") -> dict:
    """新建个人词本。"""
    name = str(name or "").strip()
    description = str(description or "").strip()
    if not name:
        raise ApiError(ERR_PARAM, "词本名称不能为空")
    exists = db.fetchone(
        "SELECT id FROM wordbooks WHERE is_deleted = 0 AND users_id = ? AND name = ?", (users_id, name)
    )
    if exists:
        raise ApiError(ERR_CONFLICT, "同名个人词本已存在")
    with db.transaction():
        try:
            cur = db.execute(
                "INSERT INTO wordbooks (name, users_id, is_system, description) VALUES (?, ?, 0, ?)",
                (name, users_id, description),
            )
        except Exception as exc:
            raise ApiError(ERR_CONFLICT, "同名个人词本已存在：%s" % exc)
        book_id = cur.lastrowid
    return {"id": book_id, "name": name, "is_system": 0, "description": description}


def update_wordbook(db, users_id: int, wordbooks_id: int, name: str = None, description: str = None) -> dict:
    """重命名/修改个人词本，禁止修改公共词本。"""
    book = accessible_wordbook(db, users_id, wordbooks_id, writable=True)
    new_name = str(name).strip() if name is not None else book["name"]
    new_desc = str(description).strip() if description is not None else book["description"]
    if not new_name:
        raise ApiError(ERR_PARAM, "词本名称不能为空")
    with db.transaction():
        try:
            db.execute(
                """
                UPDATE wordbooks SET name = ?, description = ?,
                       updated_at = datetime('now','localtime')
                 WHERE id = ? AND is_deleted = 0
                """,
                (new_name, new_desc, wordbooks_id),
            )
        except Exception as exc:
            raise ApiError(ERR_CONFLICT, "词本名称冲突：%s" % exc)
    return {"id": wordbooks_id, "name": new_name, "description": new_desc}


def delete_wordbook(db, users_id: int, wordbooks_id: int) -> bool:
    """软删除个人词本（标记 is_deleted 并保留审计轨迹），公共词本返回 2002。"""
    accessible_wordbook(db, users_id, wordbooks_id, writable=True)
    with db.transaction():
        db.execute(
            "UPDATE wordbooks SET is_deleted = 1, deleted_at = datetime('now','localtime') "
            "WHERE id = ? AND is_deleted = 0", (wordbooks_id,)
        )
    return True


# ---------------------------------------------------------------------------
# M2 单词查询模块
# ---------------------------------------------------------------------------

def _detect_direction(keyword: str) -> str:
    return "zh2en" if CHINESE_RE.search(keyword or "") else "en2zh"


# 查询/出题轻量列集：避免每次拉取 words.*（含 example/时间戳等大字段）
_QUERY_WORD_COLS = (
    "w.id, w.wordbooks_id, w.word, w.meaning_hint, w.part_of_speech, "
    "w.phonetic, w.example, w.difficulty_level, "
    "p.mastery_status, p.streak_correct, p.next_review_date, "
    "p.difficulty_level AS progress_level"
)
_QUESTION_WORD_COLS = (
    "w.id, w.word, "
    "w.difficulty_level, COALESCE(p.difficulty_level, w.difficulty_level) AS progress_level"
)


def _query_item(r: dict) -> dict:
    """将轻量查询结果行转换为 #11 契约返回项。"""
    return {
        "words_id": r["id"],
        "wordbooks_id": r["wordbooks_id"],
        "word": r["word"],
        "translations": translations_of(r),
        "meaning_hint": r.get("meaning_hint", ""),
        "part_of_speech": r["part_of_speech"],
        "phonetic": r["phonetic"],
        "example": r["example"],
        "difficulty_level": r["progress_level"] or r["difficulty_level"],
        "mastery_status": r["mastery_status"] or 0,
        "streak_correct": r["streak_correct"] or 0,
        "next_review_date": r["next_review_date"],
    }


def query_word(
    db, users_id: int, keyword: str, direction: str = "auto",
    wordbooks_id: int = None, page: int = 1, page_size: int = 20,
) -> dict:
    """英查中、中查英或双向自动识别，附带用户掌握状态与进度字段。"""
    keyword = str(keyword or "").strip()
    if not keyword:
        raise ApiError(ERR_PARAM, "查询关键词 keyword 不能为空")
    direction = direction or "auto"
    if direction not in QUERY_DIRECTIONS:
        raise ApiError(ERR_PARAM, "direction 须为 auto、en2zh 或 zh2en")
    real_dir = _detect_direction(keyword) if direction == "auto" else direction
    p, s = parse_pagination(page, page_size)

    where = [wordbook_scope_sql("b")]
    params = [users_id, users_id]
    if wordbooks_id is not None:
        bid = parse_int(wordbooks_id, "wordbooks_id", min_val=1)
        accessible_wordbook(db, users_id, bid)
        where.append("w.wordbooks_id = ?")
        params.append(bid)

    if real_dir == "en2zh":
        kw = keyword.lower()
        where.append("(w.word = ? OR w.word LIKE ?)")
        params.extend([kw, "%" + kw + "%"])
        where.append("w.is_deleted = 0 AND b.is_deleted = 0")
        from_sql = (
            "FROM words w JOIN wordbooks b ON b.id = w.wordbooks_id "
            "LEFT JOIN user_word_progress p ON p.is_deleted = 0 AND p.words_id = w.id AND p.users_id = ? "
            "WHERE %s" % " AND ".join(where)
        )
        # 精确优先、前缀次之、包含再次之；由 SQL 侧排序并分页，仅传输当前页
        prefix_like = kw.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
        order_sql = (
            "CASE WHEN w.word = ? THEN 0 "
            "WHEN w.word LIKE ? ESCAPE '\\' THEN 1 ELSE 2 END, w.word"
        )
        total = db.fetchone("SELECT COUNT(*) AS c " + from_sql, params)["c"]
        rows = db.fetchall(
            "SELECT %s %s ORDER BY %s LIMIT ? OFFSET ?"
            % (_QUERY_WORD_COLS, from_sql, order_sql),
            params + [kw, prefix_like, s, (p - 1) * s],
        )
        attach_translations(db, rows)
        rows.sort(key=lambda r: (
            0 if r["word"] == kw else (1 if r["word"].startswith(kw) else 2),
            r["word"],
        ))
    else:
        where.append(
            "EXISTS (SELECT 1 FROM word_translations t "
            "WHERE t.is_deleted = 0 AND t.words_id = w.id AND t.translation LIKE ?)"
        )
        like = "%" + keyword + "%"
        params.append(like)
        where.append("w.is_deleted = 0 AND b.is_deleted = 0")
        from_sql = (
            "FROM words w JOIN wordbooks b ON b.id = w.wordbooks_id "
            "LEFT JOIN user_word_progress p ON p.is_deleted = 0 AND p.words_id = w.id AND p.users_id = ? "
            "WHERE %s" % " AND ".join(where)
        )
        # LIKE 为粗筛，去词性前缀/标点后的精确与包含匹配仍在 Python 侧精算；
        # 仅取轻量列集并预排序，避免大字段全表传输。
        rows = db.fetchall(
            "SELECT %s %s ORDER BY w.word" % (_QUERY_WORD_COLS, from_sql),
            params,
        )
        attach_translations(db, rows)
        norm_kw = normalize_translation(keyword)
        matched = []
        for r in rows:
            norms = [normalize_translation(t) for t in translations_of(r)]
            if norm_kw in norms:
                rank = 0
            elif any(norm_kw in n for n in norms if n):
                rank = 1
            else:
                continue
            matched.append((rank, r))
        matched.sort(key=lambda x: (x[0], x[1]["word"]))
        rows = [r for _, r in matched]
        total = len(rows)
        rows = rows[(p - 1) * s:(p - 1) * s + s]

    return {
        "total": total,
        "page": p,
        "page_size": s,
        "items": [_query_item(r) for r in rows],
        "direction": real_dir,
    }


# ---------------------------------------------------------------------------
# M3 背单词子模块
# ---------------------------------------------------------------------------

def _load_question_pool(db, users_id: int, wordbooks_id: int):
    """加载同词本轻量候选集（裁剪大字段，供出题干扰项抽样复用）。"""
    rows = db.fetchall(
        """
        SELECT %s
        FROM words w
        LEFT JOIN user_word_progress p ON p.is_deleted = 0 AND p.words_id = w.id AND p.users_id = ?
        WHERE w.is_deleted = 0 AND w.wordbooks_id = ?
        """ % _QUESTION_WORD_COLS,
        (users_id, wordbooks_id),
    )
    return attach_translations(db, rows)


def _iter_similar(pool, target_level: int, exclude_ids: set):
    """按与目标难度接近程度依次产出候选词，同等级内均匀随机（惰性，支持提前终止）。"""
    buckets = {}
    for r in pool:
        if r["id"] in exclude_ids:
            continue
        eff = r["progress_level"] or r["difficulty_level"] or 1
        buckets.setdefault(abs(eff - target_level), []).append(r)
    for diff in sorted(buckets):
        bucket = buckets[diff]
        random.shuffle(bucket)
        for r in bucket:
            yield r


def _prefer_similar(pool, target_level: int, exclude_ids: set, limit: int = None):
    """按难度接近程度返回候选干扰词；limit 为 None 时返回全量有序列表。"""
    it = _iter_similar(pool, target_level, exclude_ids)
    return list(itertools.islice(it, limit)) if limit is not None else list(it)


def _synonym_index(pool):
    """构造归一化中文释义倒排索引，避免题型 2/4 每次全量扫描同义词。"""
    by_first, by_any = {}, {}
    for r in pool:
        first = translations_of(r)
        n1 = normalize_translation(first[0] if first else "")
        if n1:
            by_first.setdefault(n1, []).append(r)
        norms = {normalize_translation(t) for t in translations_of(r)}
        norms.discard("")
        for norm in norms:
            by_any.setdefault(norm, []).append(r)
    return by_first, by_any


def _options_with_keys(texts: list):
    """打乱选项并分配 A~F 键位。"""
    shuffled = list(texts)
    random.shuffle(shuffled)
    return [{"key": KEYS[i], "text": text} for i, text in enumerate(shuffled)]


def build_question_options(db, users_id: int, word: dict, question_type: int, pool: list = None):
    """构造 4 种题型的选项与正确键；能力不足时按契约降级。返回 (实际题型, 题干, 选项, 正确键)。

    pool 为可选的同词本轻量候选集（由 _load_question_pool 获取），便于调用方复用，
    避免每次出题重复拉取全字段词表；不传时按当前词本即时读取。
    """
    if pool is None:
        pool = _load_question_pool(db, users_id, word["wordbooks_id"])
    if "translations" not in word:
        attach_translations(db, [word])
    if len(pool) < QUESTION_OPTION_COUNT["single"]:
        raise ApiError(ERR_PARAM, "词本可用词条不足，无法生成题目")

    progress = _get_progress(db, users_id, word["id"])
    level = (progress["difficulty_level"] if progress else word["difficulty_level"]) or 1
    target_trans = clean_translations(word)
    target_norm = normalize_translation(target_trans[0] if target_trans else "")

    # 题型 1：中文选英文（单选）
    if question_type == 1:
        first = translations_of(word)
        prompt = target_trans[0] if target_trans else strip_pos_prefix(first[0] if first else "")[0]
        need = QUESTION_OPTION_COUNT["single"] - 1
        distractors = [r["word"] for r in itertools.islice(
            _iter_similar(pool, level, {word["id"]}), need
        )]
        if len(distractors) < need:
            raise ApiError(ERR_PARAM, "词本可用词条不足，无法生成题目")
        options = _options_with_keys([word["word"]] + distractors)
        correct = [o["key"] for o in options if o["text"] == word["word"]]
        return 1, prompt, options, correct

    # 题型 2：中文选英文（多选），依赖同义组（倒排索引 + 惰性难度抽样）
    if question_type == 2:
        _, by_any = _synonym_index(pool)
        group = [word]
        if target_norm:
            group.extend(r for r in by_any.get(target_norm, []) if r["id"] != word["id"])
        if len(group) < 2:
            return build_question_options(db, users_id, word, 1, pool=pool)
        want_correct = min(len(group), 3)
        chosen = [word] + [r for r in random.sample(group[1:], want_correct - 1)]
        chosen_ids = {r["id"] for r in chosen}
        total_count = min(QUESTION_OPTION_COUNT["multi_max"],
                          max(QUESTION_OPTION_COUNT["multi_min"], len(chosen) + 2))
        need = total_count - len(chosen)
        distractors = []
        for r in _iter_similar(pool, level, chosen_ids):
            r_first = translations_of(r)
            r_norm = normalize_translation(r_first[0] if r_first else "")
            if r_norm != target_norm and r["word"] not in distractors:
                distractors.append(r["word"])
                if len(distractors) >= need:
                    break
        if len(distractors) < need:
            raise ApiError(ERR_PARAM, "词本可用词条不足，无法生成题目")
        options = _options_with_keys([r["word"] for r in chosen] + distractors[:need])
        correct_words = {r["word"] for r in chosen}
        correct = [o["key"] for o in options if o["text"] in correct_words]
        return 2, target_norm, options, correct

    # 题型 3：英文选中文（单选）
    if question_type == 3:
        if not target_trans:
            raise ApiError(ERR_PARAM, "该词条缺少中文释义，无法生成题目")
        target_text = target_trans[0]
        target_key = normalize_translation(target_text)
        need = QUESTION_OPTION_COUNT["single"] - 1
        distractors, used = [], {target_key}
        for r in _iter_similar(pool, level, {word["id"]}):
            for text in clean_translations(r):
                norm = normalize_translation(text)
                if norm and norm not in used:
                    used.add(norm)
                    distractors.append(text)
                    break
            if len(distractors) >= need:
                break
        if len(distractors) < need:
            raise ApiError(ERR_PARAM, "词本可用词条不足，无法生成题目")
        options = _options_with_keys([target_text] + distractors)
        correct = [o["key"] for o in options if o["text"] == target_text]
        return 3, word["word"], options, correct

    # 题型 4：英文选中文（多选）
    if question_type == 4:
        correct_texts, used = [], set()
        for text in target_trans:
            norm = normalize_translation(text)
            if norm and norm not in used:
                used.add(norm)
                correct_texts.append(text)
            if len(correct_texts) >= 3:
                break
        if len(correct_texts) < 2 and target_norm:
            _, by_any = _synonym_index(pool)
            peers = [r for r in by_any.get(target_norm, []) if r["id"] != word["id"]]
            peers.sort(key=lambda r: (
                abs((r["progress_level"] or r["difficulty_level"]) - level), random.random()
            ))
            for r in peers:
                for text in clean_translations(r):
                    norm = normalize_translation(text)
                    if norm and norm not in used:
                        used.add(norm)
                        correct_texts.append(text)
                        break
                if len(correct_texts) >= 2:
                    break
        if len(correct_texts) < 2:
            return build_question_options(db, users_id, word, 3, pool=pool)
        total_count = min(QUESTION_OPTION_COUNT["multi_max"],
                          max(QUESTION_OPTION_COUNT["multi_min"], len(correct_texts) + 2))
        need = total_count - len(correct_texts)
        distractors = []
        for r in _iter_similar(pool, level, {word["id"]}):
            for text in clean_translations(r):
                norm = normalize_translation(text)
                if norm and norm not in used:
                    used.add(norm)
                    distractors.append(text)
                    break
            if len(distractors) >= need:
                break
        if len(distractors) < need:
            raise ApiError(ERR_PARAM, "词本可用词条不足，无法生成题目")
        options = _options_with_keys(correct_texts + distractors[:need])
        correct = [o["key"] for o in options if normalize_translation(o["text"]) in used and o["text"] in correct_texts]
        return 4, word["word"], options, correct

    raise ApiError(ERR_PARAM, "题型须为 0~4")


def _select_session_words(db, users_id: int, wordbooks_id: int, source_type: str, study_plans_id, count: int):
    """按来源与优先级构造本次会话的抽题词队列。"""
    rows = db.fetchall(
        """
        SELECT w.*, p.total_attempts, p.mastery_status, p.review_step,
               p.next_review_date, p.difficulty_level AS progress_level
        FROM words w
        LEFT JOIN user_word_progress p ON p.is_deleted = 0 AND p.words_id = w.id AND p.users_id = ?
        WHERE w.is_deleted = 0 AND w.wordbooks_id = ?
        """,
        (users_id, wordbooks_id),
    )
    today = today_str()
    if source_type != "practice":
        # 已掌握词不再进入新词抽取与复习调度
        rows = [r for r in rows if (r["mastery_status"] or 0) != 2]

    due_ids = [
        r["id"] for r in rows
        if r["next_review_date"] and r["next_review_date"] <= today and (r["mastery_status"] or 0) != 2
    ]
    new_ids = [r["id"] for r in rows if (r["total_attempts"] or 0) == 0 and (r["mastery_status"] or 0) == 0]

    if source_type == "plan" and study_plans_id:
        tasks = get_today_tasks(db, users_id, study_plans_id, today)
        priority = [x["words_id"] for x in tasks["review_words"]] + [x["words_id"] for x in tasks["new_words"]]
    elif source_type == "review":
        priority = due_ids
    elif source_type == "new":
        priority = new_ids
    elif source_type == "plan":
        priority = due_ids + new_ids
    else:  # practice：包含已掌握词，随机抽取
        priority = []

    result, seen = [], set()
    for wid in priority:
        if wid not in seen:
            result.append(wid)
            seen.add(wid)
    rest = [r for r in rows if r["id"] not in seen]
    if source_type == "practice":
        random.shuffle(rest)
    else:
        rest.sort(key=lambda r: ((r["progress_level"] or r["difficulty_level"]), random.random()))
    for r in rest:
        result.append(r["id"])
        if len(result) >= count:
            break
    return result[:count]


def start_study_session(
    db, users_id: int, wordbooks_id: int, question_type: int = 0,
    study_plans_id=None, source_type: str = "plan", count: int = 20,
    mnemonic_mode: bool = False,
) -> dict:
    """创建背词会话并初始化抽题队列。"""
    book = accessible_wordbook(db, users_id, wordbooks_id)
    qtype = parse_int(question_type, "question_type", 0, min_val=0, max_val=4)
    total = parse_int(count, "count", 20, min_val=1, max_val=200)
    src = source_type or "plan"
    if src not in SOURCE_TYPES:
        raise ApiError(ERR_PARAM, "source_type 须为 new、review、plan 或 practice")
    pid = None
    if study_plans_id is not None:
        pid = parse_int(study_plans_id, "study_plans_id", min_val=1)
        plan = db.fetchone("SELECT * FROM study_plans WHERE is_deleted = 0 AND id = ? AND users_id = ?",
                           (pid, users_id))
        if not plan:
            raise ApiError(ERR_NOT_FOUND, "学习计划不存在")

    with db.transaction():
        cur = db.execute(
            """
            INSERT INTO study_sessions (users_id, wordbooks_id, study_plans_id, status)
            VALUES (?, ?, ?, 'ongoing')
            """,
            (users_id, wordbooks_id, pid),
        )
        study_sessions_id = cur.lastrowid
    row = db.fetchone("SELECT * FROM study_sessions WHERE is_deleted = 0 AND id = ?", (study_sessions_id,))
    queue = _select_session_words(db, users_id, wordbooks_id, src, pid, total)
    with _SESSION_LOCK:
        _SESSION_QUEUES[(users_id, study_sessions_id)] = queue
        _SESSION_META[(users_id, study_sessions_id)] = {
            "question_type": qtype,
            "source_type": src,
            "count": total,
            "mnemonic_mode": bool(mnemonic_mode),
        }
    return {
        "study_sessions_id": study_sessions_id,
        "wordbooks_id": wordbooks_id,
        "question_type": qtype,
        "study_plans_id": pid,
        "mnemonic_mode": bool(mnemonic_mode),
        "started_at": row["started_at"],
    }


def _make_question_snapshot(db, users_id: int, study_sessions_id: int, word: dict, qtype: int, source_type: str):
    """生成题目快照并记录到内存，供判分使用。"""
    actual_type, prompt, options, correct_keys = build_question_options(db, users_id, word, qtype)
    progress = _get_progress(db, users_id, word["id"])
    level = (progress["difficulty_level"] if progress else word["difficulty_level"]) or 1
    snapshot = {
        "question_type": actual_type,
        "prompt": prompt,
        "meaning_hint": word.get("meaning_hint", "")
        if _SESSION_META.get((users_id, study_sessions_id), {}).get("mnemonic_mode") else "",
        "multi_select": actual_type in (2, 4),
        "options": options,
        "correct_keys": correct_keys,
        "words_id": word["id"],
        "difficulty_level": level,
        "score": SCORE_BY_LEVEL[level],
        "source_type": source_type,
    }
    with _SESSION_LOCK:
        _SESSION_QUESTIONS[(users_id, study_sessions_id, word["id"])] = snapshot
    return snapshot


def generate_question(db, users_id: int, study_sessions_id: int):
    """从会话队列生成下一道题，队列耗尽返回 None。"""
    session = db.fetchone("SELECT * FROM study_sessions WHERE is_deleted = 0 AND id = ? AND users_id = ?",
                          (study_sessions_id, users_id))
    if not session:
        raise ApiError(ERR_NOT_FOUND, "学习会话不存在")
    if session["status"] == "finished":
        return None
    with _SESSION_LOCK:
        meta = _SESSION_META.get((users_id, study_sessions_id), {})
        queue = _SESSION_QUEUES.get((users_id, study_sessions_id), [])
        qtype = meta.get("question_type", 0)
        src = meta.get("source_type", "plan")
        while queue:
            words_id = queue.pop(0)
            word = db.fetchone("SELECT * FROM words WHERE is_deleted = 0 AND id = ? AND wordbooks_id = ?",
                               (words_id, session["wordbooks_id"]))
            if not word:
                continue
            # 已掌握词在非主动练习模式下跳过
            if src != "practice":
                prog = _get_progress(db, users_id, words_id)
                if prog and prog["mastery_status"] == 2:
                    continue
            chosen_type = qtype if qtype else random.randint(1, 4)
            try:
                snapshot = _make_question_snapshot(db, users_id, study_sessions_id, word, chosen_type, src)
                return {k: v for k, v in snapshot.items() if k != "correct_keys"}
            except ApiError:
                continue
    return None


def schedule_next_review(progress: dict, is_correct: bool, study_date: str, source_type: str = "plan") -> dict:
    """按 1/3/7/14/30/60 天复习排期并处理连续 3 次正确掌握；主动练习不改变掌握状态。"""
    if source_type == "practice":
        return {
            "streak_correct": progress["streak_correct"],
            "mastery_status": progress["mastery_status"],
            "review_step": progress["review_step"],
            "next_review_date": progress["next_review_date"],
        }
    streak = (progress["streak_correct"] or 0) + 1 if is_correct else 0
    if streak >= MASTERY_STREAK_THRESHOLD:
        return {
            "streak_correct": streak,
            "mastery_status": 2,
            "review_step": len(REVIEW_INTERVALS_DAYS),
            "next_review_date": None,
        }
    step = progress["review_step"] or 0
    first_study = (progress["total_attempts"] or 0) == 0 or step == 0
    if first_study or not is_correct:
        new_step = 1
    else:
        new_step = min(step + 1, len(REVIEW_INTERVALS_DAYS))
    return {
        "streak_correct": streak,
        "mastery_status": 1,
        "review_step": new_step,
        "next_review_date": add_days(study_date, REVIEW_INTERVALS_DAYS[new_step - 1]),
    }


def submit_answer(
    db, users_id: int, study_sessions_id: int, words_id: int,
    question_type: int, selected_keys: list, duration_ms: int = 0,
) -> dict:
    """单事务：判分→写 study_records→动态难度与复习排期→更新会话统计。"""
    session = db.fetchone("SELECT * FROM study_sessions WHERE is_deleted = 0 AND id = ? AND users_id = ?",
                          (study_sessions_id, users_id))
    if not session:
        raise ApiError(ERR_NOT_FOUND, "学习会话不存在")
    if session["status"] == "finished":
        raise ApiError(ERR_PARAM, "学习会话已结束，无法提交答案")
    word = accessible_word(db, users_id, words_id)
    if word["wordbooks_id"] != session["wordbooks_id"]:
        raise ApiError(ERR_PARAM, "单词不属于本会话词本")
    qtype = parse_int(question_type, "question_type", min_val=1, max_val=4)
    if not isinstance(selected_keys, list):
        raise ApiError(ERR_PARAM, "selected_keys 须为数组")
    keys = [str(k).strip().upper() for k in selected_keys if str(k).strip()]
    duration = parse_int(duration_ms, "duration_ms", 0, min_val=0)

    with _SESSION_LOCK:
        snapshot = _SESSION_QUESTIONS.get((users_id, study_sessions_id, words_id))
        meta = _SESSION_META.get((users_id, study_sessions_id), {})
    if snapshot is None:
        # 未先调用 /next 时按题型兜底重建题目，确保判分一致
        snapshot = _make_question_snapshot(db, users_id, study_sessions_id, word, qtype, meta.get("source_type", "plan"))
    correct_keys = snapshot["correct_keys"]
    is_correct = set(keys) == set(correct_keys) and len(keys) == len(correct_keys)
    source_type = snapshot["source_type"]
    study_date = today_str()
    studied_at = now_str()

    with db.transaction():
        progress = _get_progress(db, users_id, words_id)
        level_snapshot = (progress["difficulty_level"] if progress else word["difficulty_level"]) or 1
        score = SCORE_BY_LEVEL[level_snapshot] if is_correct else 0

        db.execute(
            """
            INSERT INTO study_records (
                users_id, study_sessions_id, wordbooks_id, words_id, question_type, source_type,
                difficulty_level, options_json, user_answer_json, correct_answer_json,
                is_correct, score, duration_ms, study_date, studied_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                users_id, study_sessions_id, word["wordbooks_id"], words_id,
                snapshot["question_type"], source_type, level_snapshot,
                json.dumps(snapshot["options"], ensure_ascii=False),
                json.dumps(keys, ensure_ascii=False),
                json.dumps(correct_keys, ensure_ascii=False),
                1 if is_correct else 0, score, duration, study_date, studied_at,
            ),
        )

        # 最近 10 次作答窗口正确率（含本次）
        recent = db.fetchall(
            """
            SELECT is_correct FROM study_records
            WHERE is_deleted = 0 AND users_id = ? AND words_id = ?
            ORDER BY studied_at DESC, id DESC LIMIT ?
            """,
            (users_id, words_id, DYNAMIC_DIFFICULTY_WINDOW),
        )
        recent_accuracy = sum(r["is_correct"] for r in recent) / len(recent) if recent else 0.0

        base_level = progress["difficulty_level"] if progress else word["difficulty_level"]
        new_level = base_level
        if recent_accuracy >= DIFFICULTY_UP_THRESHOLD and new_level < 5:
            new_level += 1
        elif recent_accuracy <= DIFFICULTY_DOWN_THRESHOLD and new_level > 1:
            new_level -= 1

        sched = schedule_next_review(progress or {
            "streak_correct": 0, "mastery_status": 0, "review_step": 0,
            "next_review_date": None, "total_attempts": 0,
        }, is_correct, study_date, source_type)
        # 累计次数、正确率、连续正确与掌握状态由 trg_study_records_ai 触发器同步维护
        db.execute(
            """
            UPDATE user_word_progress
            SET difficulty_level = ?, review_step = ?, next_review_date = ?,
                last_study_at = ?, updated_at = datetime('now','localtime')
            WHERE users_id = ? AND words_id = ?
            """,
            (new_level, sched["review_step"], sched["next_review_date"],
             studied_at, users_id, words_id),
        )

    updated = _get_progress(db, users_id, words_id)
    return {
        "is_correct": bool(is_correct),
        "score": score,
        "correct_keys": correct_keys,
        "meaning_hint": word.get("meaning_hint", "")
        if _SESSION_META.get((users_id, study_sessions_id), {}).get("mnemonic_mode") else "",
        "progress": {
            "streak_correct": updated["streak_correct"],
            "mastery_status": updated["mastery_status"],
            "difficulty_level": updated["difficulty_level"],
            "accuracy_rate": updated["accuracy_rate"],
            "review_step": updated["review_step"],
            "next_review_date": updated["next_review_date"],
        },
    }


def get_session_report(db, users_id: int, study_sessions_id: int) -> dict:
    """从 study_sessions 与 study_records 读取单次学习报告。"""
    session = db.fetchone("SELECT * FROM study_sessions WHERE is_deleted = 0 AND id = ? AND users_id = ?",
                          (study_sessions_id, users_id))
    if not session:
        raise ApiError(ERR_NOT_FOUND, "学习会话不存在")
    agg = db.fetchone(
        "SELECT COALESCE(SUM(duration_ms), 0) AS duration_ms FROM study_records "
        "WHERE is_deleted = 0 AND study_sessions_id = ? AND users_id = ?",
        (study_sessions_id, users_id),
    )
    total = session["total_questions"]
    return {
        "study_sessions_id": study_sessions_id,
        "total_questions": total,
        "correct_count": session["correct_count"],
        "accuracy_rate": round(session["correct_count"] / total, 4) if total else 0.0,
        "total_score": session["total_score"],
        "duration_ms": agg["duration_ms"] if agg else 0,
        "started_at": session["started_at"],
        "ended_at": session["ended_at"],
    }


def finish_study_session(db, users_id: int, study_sessions_id: int) -> dict:
    """结束会话（幂等），返回单次报告。"""
    session = db.fetchone("SELECT * FROM study_sessions WHERE is_deleted = 0 AND id = ? AND users_id = ?",
                          (study_sessions_id, users_id))
    if not session:
        raise ApiError(ERR_NOT_FOUND, "学习会话不存在")
    with db.transaction():
        db.execute(
            """
            UPDATE study_sessions
            SET status = 'finished', ended_at = COALESCE(ended_at, ?)
            WHERE id = ? AND users_id = ?
            """,
            (now_str(), study_sessions_id, users_id),
        )
    with _SESSION_LOCK:
        _SESSION_QUEUES.pop((users_id, study_sessions_id), None)
        _SESSION_META.pop((users_id, study_sessions_id), None)
    return get_session_report(db, users_id, study_sessions_id)


# ---------------------------------------------------------------------------
# M4 学习效果报告模块
# ---------------------------------------------------------------------------

def _record_filters(users_id: int, wordbooks_id=None, start_date=None, end_date=None):
    where = ["is_deleted = 0", "users_id = ?"]
    params = [users_id]
    if wordbooks_id is not None:
        where.append("wordbooks_id = ?")
        params.append(parse_int(wordbooks_id, "wordbooks_id", min_val=1))
    if start_date:
        where.append("study_date >= ?")
        params.append(start_date)
    if end_date:
        where.append("study_date <= ?")
        params.append(end_date)
    return " AND ".join(where), params


def _aggregate(rows: list, field_date: str = "study_date"):
    total = len(rows)
    correct = sum(int(r["is_correct"]) for r in rows)
    score = sum(int(r["score"]) for r in rows)
    duration = sum(int(r["duration_ms"]) for r in rows)
    return {
        "total_questions": total,
        "correct_count": correct,
        "accuracy_rate": round(correct / total, 4) if total else 0.0,
        "total_score": score,
        "study_minutes": round(duration / 60000.0, 1),
        "unique_words": len({r["words_id"] for r in rows}),
        "_by_date": {r[field_date]: rows_by_date(r, field_date, rows) for r in rows} if False else None,
    }


def _aggregate_sql(db, clause: str, params: list) -> dict:
    """SQL 侧聚合 study_records，命中 idx_records_user_date / idx_records_user_book_date。"""
    row = db.fetchone(
        """
        SELECT COUNT(*) AS total_questions,
               COALESCE(SUM(is_correct), 0) AS correct_count,
               COALESCE(SUM(score), 0) AS total_score,
               COALESCE(SUM(duration_ms), 0) AS duration_ms,
               COUNT(DISTINCT words_id) AS unique_words
        FROM study_records WHERE %s
        """ % clause,
        params,
    )
    total = int(row["total_questions"] or 0)
    correct = int(row["correct_count"] or 0)
    return {
        "total_questions": total,
        "correct_count": correct,
        "accuracy_rate": round(correct / total, 4) if total else 0.0,
        "total_score": int(row["total_score"] or 0),
        "study_minutes": round(int(row["duration_ms"] or 0) / 60000.0, 1),
        "unique_words": int(row["unique_words"] or 0),
    }


def _period_of(date_str: str, granularity: str):
    """按 ISO 周一至周日 / 自然月 / 自然日返回 (period, start_date, end_date)。"""
    dt = datetime.strptime(date_str, "%Y-%m-%d")
    if granularity == "day":
        return date_str, date_str, date_str
    if granularity == "week":
        monday = dt - timedelta(days=dt.weekday())
        return monday.strftime("%G-W%V"), monday.strftime("%Y-%m-%d"), (monday + timedelta(days=6)).strftime("%Y-%m-%d")
    period = date_str[:7]
    p_start = dt.strftime("%Y-%m-01")
    next_month = (dt.replace(day=28) + timedelta(days=4)).replace(day=1)
    return period, p_start, (next_month - timedelta(days=1)).strftime("%Y-%m-%d")


# 与 _period_of 等价的 SQLite 分组键：周分组返回 ISO 周一日期，月分组返回 YYYY-MM
_PERIOD_SQL_EXPR = {
    "day": "study_date",
    "week": "date(study_date, '-' || ((CAST(strftime('%w', study_date) AS INTEGER) + 6) % 7) || ' days')",
    "month": "substr(study_date, 1, 7)",
}


def _period_from_sql_key(key: str, granularity: str):
    """将 SQL 周期分组键映射回 (period, start_date, end_date)。"""
    if granularity == "month":
        return _period_of(key + "-01", "month")
    return _period_of(key, granularity)


def _build_summary(db, users_id: int, wordbooks_id=None, start_date=None, end_date=None) -> dict:
    clause, params = _record_filters(users_id, wordbooks_id, start_date, end_date)
    summary = _aggregate_sql(db, clause, params)

    prog_where = ["p.is_deleted = 0", "w.is_deleted = 0", "p.users_id = ?"]
    prog_params = [users_id]
    if wordbooks_id is not None:
        prog_where.append("w.wordbooks_id = ?")
        prog_params.append(wordbooks_id)
    prog_rows = db.fetchall(
        """
        SELECT p.mastery_status FROM user_word_progress p
        JOIN words w ON w.id = p.words_id
        WHERE %s
        """ % " AND ".join(prog_where),
        prog_params,
    )
    summary["mastered_count"] = sum(1 for r in prog_rows if r["mastery_status"] == 2)
    summary["progress_word_count"] = len(prog_rows)
    return summary


def get_reports_summary(db, users_id: int, wordbooks_id=None, start_date=None, end_date=None) -> dict:
    """学习效果总览：统一按 study_date 口径统计。"""
    start_date = parse_date(start_date, "start_date")
    end_date = parse_date(end_date, "end_date")
    if start_date and end_date and start_date > end_date:
        raise ApiError(ERR_PARAM, "start_date 不能晚于 end_date")
    return _build_summary(db, users_id, wordbooks_id, start_date, end_date)


def generate_study_report(
    db, users_id: int, granularity: str = "day",
    start_date: str = None, end_date: str = None, wordbooks_id: int = None,
) -> dict:
    """按天/周/月聚合答题数、正确数、正确率、总分、学习分钟数与独立词数。"""
    granularity = granularity or "day"
    if granularity not in REPORT_GRANULARITIES:
        raise ApiError(ERR_PARAM, "granularity 须为 day、week 或 month")
    start_date = parse_date(start_date, "start_date")
    end_date = parse_date(end_date, "end_date")
    if start_date and end_date and start_date > end_date:
        raise ApiError(ERR_PARAM, "start_date 不能晚于 end_date")
    if wordbooks_id is not None:
        accessible_wordbook(db, users_id, wordbooks_id)

    clause, params = _record_filters(users_id, wordbooks_id, start_date, end_date)
    bounds = db.fetchone(
        "SELECT MIN(study_date) AS first, MAX(study_date) AS last FROM study_records WHERE %s" % clause,
        params,
    )
    if start_date and end_date:
        first, last = start_date, end_date
    elif bounds and bounds["first"]:
        first, last = bounds["first"], bounds["last"]
    else:
        first = last = today_str()

    # 仅生成日期边界序列，不读取 study_records 明细行
    cur = datetime.strptime(first, "%Y-%m-%d")
    final = datetime.strptime(last, "%Y-%m-%d")
    span = (final - cur).days
    if span <= 3660:
        date_list = [(cur + timedelta(days=i)).strftime("%Y-%m-%d") for i in range(span + 1)]
    else:
        date_list = [r[0] for r in db.execute(
            "SELECT DISTINCT study_date FROM study_records WHERE %s ORDER BY study_date" % clause,
            params,
        ).fetchall()]

    # SQL 侧按周期聚合（COUNT / SUM / COUNT(DISTINCT words_id)），命中日期索引
    agg_rows = db.fetchall(
        """
        SELECT %s AS period_key,
               COUNT(*) AS total_questions,
               COALESCE(SUM(is_correct), 0) AS correct_count,
               COALESCE(SUM(score), 0) AS total_score,
               COALESCE(SUM(duration_ms), 0) AS duration_ms,
               COUNT(DISTINCT words_id) AS unique_words
        FROM study_records WHERE %s
        GROUP BY period_key
        """ % (_PERIOD_SQL_EXPR[granularity], clause),
        params,
    )
    agg_by_start = {}
    for r in agg_rows:
        _, p_start, _ = _period_from_sql_key(r["period_key"], granularity)
        total = int(r["total_questions"] or 0)
        correct = int(r["correct_count"] or 0)
        agg_by_start[p_start] = {
            "total_questions": total,
            "correct_count": correct,
            "accuracy_rate": round(correct / total, 4) if total else 0.0,
            "total_score": int(r["total_score"] or 0),
            "study_minutes": round(int(r["duration_ms"] or 0) / 60000.0, 1),
            "unique_words": int(r["unique_words"] or 0),
        }

    periods = []
    seen_starts = set()
    for d in date_list:
        period, p_start, p_end = _period_of(d, granularity)
        if p_start in seen_starts:
            continue
        seen_starts.add(p_start)
        agg = agg_by_start.get(p_start)
        periods.append({
            "period": period,
            "start_date": p_start,
            "end_date": p_end,
            "total_questions": agg["total_questions"] if agg else 0,
            "correct_count": agg["correct_count"] if agg else 0,
            "accuracy_rate": agg["accuracy_rate"] if agg else 0.0,
            "total_score": agg["total_score"] if agg else 0,
            "study_minutes": agg["study_minutes"] if agg else 0.0,
            "unique_words": agg["unique_words"] if agg else 0,
        })
    return {
        "granularity": granularity,
        "summary": _build_summary(db, users_id, wordbooks_id, start_date, end_date),
        "periods": periods,
    }


def query_mastered_list(db, users_id: int, wordbooks_id: int = None, page: int = 1, page_size: int = 20) -> dict:
    """分页查询掌握清单（mastery_status = 2）。"""
    p, s = parse_pagination(page, page_size)
    where = ["p.is_deleted = 0", "w.is_deleted = 0", "p.users_id = ?", "p.mastery_status = 2", wordbook_scope_sql("b")]
    params = [users_id, users_id]
    if wordbooks_id is not None:
        where.append("w.wordbooks_id = ?")
        params.append(parse_int(wordbooks_id, "wordbooks_id", min_val=1))
    clause = " AND ".join(where)
    total = db.fetchone(
        """
        SELECT COUNT(*) AS c FROM user_word_progress p
        JOIN words w ON w.id = p.words_id
        JOIN wordbooks b ON b.id = w.wordbooks_id
        WHERE %s
        """ % clause,
        params,
    )["c"]
    rows = db.fetchall(
        """
        SELECT w.id AS words_id, w.word, w.meaning_hint,
               p.difficulty_level, p.streak_correct, p.accuracy_rate, p.total_attempts
        FROM user_word_progress p
        JOIN words w ON w.id = p.words_id
        JOIN wordbooks b ON b.id = w.wordbooks_id
        WHERE %s
        ORDER BY p.updated_at DESC, w.id ASC LIMIT ? OFFSET ?
        """ % clause,
        params + [s, (p - 1) * s],
    )
    attach_translations(db, rows)
    items = [{
        "words_id": r["words_id"],
        "word": r["word"],
        "translations": translations_of(r),
        "meaning_hint": r.get("meaning_hint", ""),
        "difficulty_level": r["difficulty_level"],
        "streak_correct": r["streak_correct"],
        "accuracy_rate": r["accuracy_rate"],
        "total_attempts": r["total_attempts"],
    } for r in rows]
    return {"total": total, "page": p, "page_size": s, "items": items}


def query_word_detail(db, users_id: int, words_id: int) -> dict:
    """单个单词的难度、进度与最近答题明细。"""
    word = accessible_word(db, users_id, words_id)
    progress = _progress_dict(_get_progress(db, users_id, words_id))
    if progress["difficulty_level"] == 1 and not _get_progress(db, users_id, words_id):
        progress["difficulty_level"] = word["difficulty_level"]
    recent = db.fetchall(
        """
        SELECT studied_at, question_type, is_correct, score, difficulty_level
        FROM study_records WHERE is_deleted = 0 AND users_id = ? AND words_id = ?
        ORDER BY studied_at DESC, id DESC LIMIT 20
        """,
        (users_id, words_id),
    )
    return {
        "word": word["word"],
        "translations": translations_of(word),
        "meaning_hint": word.get("meaning_hint", ""),
        "progress": progress,
        "recent_records": [{
            "studied_at": r["studied_at"],
            "question_type": r["question_type"],
            "is_correct": bool(r["is_correct"]),
            "score": r["score"],
            "difficulty_level": r["difficulty_level"],
        } for r in recent],
    }


# ---------------------------------------------------------------------------
# M5 难度设置模块
# ---------------------------------------------------------------------------

def set_word_difficulty(db, users_id: int, words_id: int, level: int) -> dict:
    """手动覆盖单词当前难度等级（1~5）。"""
    accessible_word(db, users_id, words_id)
    lv = parse_int(level, "difficulty_level", min_val=1, max_val=5)
    with db.transaction():
        progress = _get_progress(db, users_id, words_id)
        if progress is None:
            word = db.fetchone("SELECT difficulty_level FROM words WHERE id = ?", (words_id,))
            db.execute(
                "INSERT INTO user_word_progress (users_id, words_id, difficulty_level) VALUES (?, ?, ?)",
                (users_id, words_id, word["difficulty_level"]),
            )
        db.execute(
            """
            UPDATE user_word_progress
            SET difficulty_level = ?, updated_at = datetime('now','localtime')
            WHERE users_id = ? AND words_id = ?
            """,
            (lv, users_id, words_id),
        )
    return {"words_id": words_id, "difficulty_level": lv}


def get_difficulty_distribution(db, users_id: int, wordbooks_id: int = None) -> list:
    """统计 1~5 级词数、用户进度数、掌握数。"""
    where = [wordbook_scope_sql("b")]
    extra_params = []
    if wordbooks_id is not None:
        where.append("w.wordbooks_id = ?")
        extra_params.append(parse_int(wordbooks_id, "wordbooks_id", min_val=1))
    clause = " AND ".join(where)
    word_counts = db.fetchall(
        """
        SELECT w.difficulty_level AS level, COUNT(*) AS c
        FROM words w JOIN wordbooks b ON b.id = w.wordbooks_id
        WHERE w.is_deleted = 0 AND %s GROUP BY w.difficulty_level
        """ % clause,
        [users_id] + extra_params,
    )
    prog_counts = db.fetchall(
        """
        SELECT p.difficulty_level AS level, COUNT(*) AS c,
               SUM(CASE WHEN p.mastery_status = 2 THEN 1 ELSE 0 END) AS mastered
        FROM user_word_progress p
        JOIN words w ON w.id = p.words_id
        JOIN wordbooks b ON b.id = w.wordbooks_id
        WHERE p.is_deleted = 0 AND p.users_id = ? AND %s
        GROUP BY p.difficulty_level
        """ % clause,
        [users_id, users_id] + extra_params,
    )
    wc = {r["level"]: r["c"] for r in word_counts}
    pc = {r["level"]: (r["c"], r["mastered"] or 0) for r in prog_counts}
    return [{
        "difficulty_level": lv,
        "word_count": wc.get(lv, 0),
        "progress_count": pc.get(lv, (0, 0))[0],
        "mastered_count": pc.get(lv, (0, 0))[1],
    } for lv in range(1, 6)]


# ---------------------------------------------------------------------------
# M6 复习与每日计划模块
# ---------------------------------------------------------------------------

def get_due_words(db, users_id: int, wordbooks_id: int = None, due_date: str = None) -> dict:
    """查询当日及之前到期的复习词（已掌握词不再纳入）。"""
    due_date = parse_date(due_date, "date", today_str())
    where = [
        "p.is_deleted = 0",
        "w.is_deleted = 0",
        "p.users_id = ?",
        "p.mastery_status <> 2",
        "p.next_review_date IS NOT NULL",
        "p.next_review_date <= ?",
        wordbook_scope_sql("b"),
    ]
    params = [users_id, due_date, users_id]
    if wordbooks_id is not None:
        where.append("w.wordbooks_id = ?")
        params.append(parse_int(wordbooks_id, "wordbooks_id", min_val=1))
    rows = db.fetchall(
        """
        SELECT w.id AS words_id, w.word, w.meaning_hint,
               p.review_step, p.next_review_date, p.difficulty_level, p.streak_correct
        FROM user_word_progress p
        JOIN words w ON w.id = p.words_id
        JOIN wordbooks b ON b.id = w.wordbooks_id
        WHERE %s
        ORDER BY p.next_review_date ASC, w.id ASC
        """ % " AND ".join(where),
        params,
    )
    attach_translations(db, rows)
    items = [{
        "words_id": r["words_id"],
        "word": r["word"],
        "translations": translations_of(r),
        "meaning_hint": r.get("meaning_hint", ""),
        "review_step": r["review_step"],
        "next_review_date": r["next_review_date"],
        "difficulty_level": r["difficulty_level"],
        "streak_correct": r["streak_correct"],
    } for r in rows]
    return {"date": due_date, "total": len(items), "items": items}


def get_review_plan_overview(db, users_id: int, wordbooks_id: int = None) -> dict:
    """复习周期分布与今日到期、已掌握数量。"""
    where = ["p.is_deleted = 0", "w.is_deleted = 0", "p.users_id = ?", wordbook_scope_sql("b")]
    params = [users_id, users_id]
    if wordbooks_id is not None:
        where.append("w.wordbooks_id = ?")
        params.append(parse_int(wordbooks_id, "wordbooks_id", min_val=1))
    clause = " AND ".join(where)
    rows = db.fetchall(
        """
        SELECT p.review_step, p.mastery_status, p.next_review_date
        FROM user_word_progress p
        JOIN words w ON w.id = p.words_id
        JOIN wordbooks b ON b.id = w.wordbooks_id
        WHERE %s
        """ % clause,
        params,
    )
    today = today_str()
    distribution = []
    for idx, interval in enumerate(REVIEW_INTERVALS_DAYS, start=1):
        count = sum(
            1 for r in rows
            if r["review_step"] == idx and r["mastery_status"] != 2
        )
        distribution.append({"review_step": idx, "interval_days": interval, "word_count": count})
    due_today = sum(
        1 for r in rows
        if r["mastery_status"] != 2 and r["next_review_date"] and r["next_review_date"] <= today
    )
    mastered_count = sum(1 for r in rows if r["mastery_status"] == 2)
    return {
        "intervals": list(REVIEW_INTERVALS_DAYS),
        "distribution": distribution,
        "due_today": due_today,
        "mastered_count": mastered_count,
    }


def _plan_dict(row: dict) -> dict:
    return {
        "id": row["id"],
        "wordbooks_id": row["wordbooks_id"],
        "name": row["name"],
        "total_words": row["total_words"],
        "start_date": row["start_date"],
        "end_date": row["end_date"],
        "plan_days": row["plan_days"],
        "daily_new_count": row["daily_new_count"],
        "status": row["status"],
    }


def create_study_plan(
    db, users_id: int, wordbooks_id: int, total_words: int,
    start_date: str, plan_days: int = PLAN_DEFAULT_DAYS, name: str = None,
) -> dict:
    """创建每日学习计划：daily_new_count=ceil(total_words/plan_days)。"""
    book = accessible_wordbook(db, users_id, wordbooks_id)
    tw = parse_int(total_words, "total_words", min_val=1)
    sd = parse_date(start_date, "start_date")
    if not sd:
        raise ApiError(ERR_PARAM, "start_date 不能为空")
    days = parse_int(plan_days, "plan_days", PLAN_DEFAULT_DAYS, min_val=1)
    daily = calc_daily_new_count(tw, days)
    end_date = add_days(sd, days - 1)
    plan_name = str(name or "").strip() or ("%s学习计划" % book["name"])
    with db.transaction():
        cur = db.execute(
            """
            INSERT INTO study_plans (
                users_id, wordbooks_id, name, total_words, start_date,
                end_date, plan_days, daily_new_count, status
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'active')
            """,
            (users_id, wordbooks_id, plan_name, tw, sd, end_date, days, daily),
        )
        study_plans_id = cur.lastrowid
    row = db.fetchone("SELECT * FROM study_plans WHERE is_deleted = 0 AND id = ?", (study_plans_id,))
    return _plan_dict(row)


def list_study_plans(db, users_id: int, status: str = None) -> list:
    """列出当前用户的学习计划。"""
    if status is not None and status != "":
        if status not in PLAN_STATUSES:
            raise ApiError(ERR_PARAM, "status 须为 active、paused 或 completed")
        rows = db.fetchall(
            "SELECT * FROM study_plans WHERE is_deleted = 0 AND users_id = ? AND status = ? ORDER BY id DESC",
            (users_id, status),
        )
    else:
        rows = db.fetchall(
            "SELECT * FROM study_plans WHERE is_deleted = 0 AND users_id = ? ORDER BY id DESC",
            (users_id,),
        )
    return [_plan_dict(r) for r in rows]


def update_study_plan(db, users_id: int, study_plans_id: int, **kwargs) -> dict:
    """更新计划并重算 daily_new_count 与 end_date。"""
    plan = db.fetchone("SELECT * FROM study_plans WHERE is_deleted = 0 AND id = ? AND users_id = ?",
                       (study_plans_id, users_id))
    if not plan:
        raise ApiError(ERR_NOT_FOUND, "学习计划不存在")
    status = kwargs.get("status")
    if status is not None:
        if status not in PLAN_STATUSES:
            raise ApiError(ERR_PARAM, "status 须为 active、paused 或 completed")
    else:
        status = plan["status"]
    total_words = parse_int(kwargs.get("total_words"), "total_words", plan["total_words"], min_val=1)
    start_date = parse_date(kwargs.get("start_date"), "start_date", plan["start_date"])
    plan_days = parse_int(kwargs.get("plan_days"), "plan_days", plan["plan_days"], min_val=1)
    name = kwargs.get("name")
    name = str(name).strip() if name is not None else plan["name"]
    daily = calc_daily_new_count(total_words, plan_days)
    end_date = add_days(start_date, plan_days - 1)
    with db.transaction():
        db.execute(
            """
            UPDATE study_plans
            SET status = ?, total_words = ?, start_date = ?, end_date = ?,
                plan_days = ?, daily_new_count = ?, name = ?,
                updated_at = datetime('now','localtime')
            WHERE id = ? AND users_id = ?
            """,
            (status, total_words, start_date, end_date, plan_days, daily, name, study_plans_id, users_id),
        )
    row = db.fetchone("SELECT * FROM study_plans WHERE is_deleted = 0 AND id = ?", (study_plans_id,))
    return _plan_dict(row)


def delete_study_plan(db, users_id: int, study_plans_id: int) -> bool:
    """软删除学习计划，保留审计轨迹，答题记录不受影响。"""
    plan = db.fetchone("SELECT id FROM study_plans WHERE is_deleted = 0 AND id = ? AND users_id = ?",
                       (study_plans_id, users_id))
    if not plan:
        raise ApiError(ERR_NOT_FOUND, "学习计划不存在")
    with db.transaction():
        db.execute(
            "UPDATE study_plans SET is_deleted = 1, deleted_at = datetime('now','localtime'), "
            "updated_at = datetime('now','localtime') WHERE id = ? AND users_id = ?",
            (study_plans_id, users_id),
        )
    return True


def get_today_tasks(db, users_id: int, study_plans_id: int, target_date: str = None) -> dict:
    """汇总计划当日新词与到期复习词，以及当日已完成去重词数。"""
    target_date = parse_date(target_date, "date", today_str())
    plan = db.fetchone("SELECT * FROM study_plans WHERE is_deleted = 0 AND id = ? AND users_id = ?",
                       (study_plans_id, users_id))
    if not plan:
        raise ApiError(ERR_NOT_FOUND, "学习计划不存在")

    new_rows = db.fetchall(
        """
        SELECT w.id AS words_id, w.word, w.meaning_hint,
               COALESCE(p.difficulty_level, w.difficulty_level) AS difficulty_level
        FROM words w
        LEFT JOIN user_word_progress p ON p.is_deleted = 0 AND p.words_id = w.id AND p.users_id = ?
        WHERE w.is_deleted = 0 AND w.wordbooks_id = ?
          AND COALESCE(p.total_attempts, 0) = 0
          AND COALESCE(p.mastery_status, 0) = 0
        ORDER BY COALESCE(p.difficulty_level, w.difficulty_level) ASC, w.id ASC
        LIMIT ?
        """,
        (users_id, plan["wordbooks_id"], plan["daily_new_count"]),
    )
    due = get_due_words(db, users_id, plan["wordbooks_id"], target_date)
    review_rows = db.fetchall(
        """
        SELECT w.id AS words_id, w.word, w.meaning_hint,
               p.difficulty_level AS difficulty_level
        FROM user_word_progress p
        JOIN words w ON w.id = p.words_id
        JOIN wordbooks b ON b.id = w.wordbooks_id
        WHERE p.is_deleted = 0 AND w.is_deleted = 0
          AND p.users_id = ? AND w.wordbooks_id = ? AND p.mastery_status <> 2
          AND p.next_review_date IS NOT NULL AND p.next_review_date <= ?
          AND %s
        ORDER BY p.next_review_date ASC, w.id ASC
        """ % wordbook_scope_sql("b"),
        (users_id, plan["wordbooks_id"], target_date, users_id),
    )

    def _simplify(rows):
        attach_translations(db, rows)
        return [{
            "words_id": r["words_id"],
            "word": r["word"],
            "translations": translations_of(r),
            "meaning_hint": r.get("meaning_hint", ""),
            "difficulty_level": r["difficulty_level"],
        } for r in rows]

    new_items = _simplify(new_rows)
    review_items = _simplify(review_rows)
    completed = db.fetchone(
        """
        SELECT COUNT(DISTINCT words_id) AS c FROM study_records
        WHERE is_deleted = 0 AND users_id = ? AND wordbooks_id = ? AND study_date = ?
        """,
        (users_id, plan["wordbooks_id"], target_date),
    )["c"]
    return {
        "date": target_date,
        "planned_count": len(new_items) + len(review_items),
        "new_words": new_items,
        "review_words": review_items,
        "completed_count": completed,
    }


# ---------------------------------------------------------------------------
# 软删除审计与恢复
# ---------------------------------------------------------------------------

_AUDIT_TABLES = {
    'users', 'auth_sessions', 'wordbooks', 'words', 'word_translations',
    'user_word_progress', 'study_plans', 'study_sessions', 'study_records', 'import_logs',
}


def _audit_scope(db, users_id: int, table: str) -> tuple:
    """构造用户可见的软删除行过滤条件，防止跨用户恢复。"""
    if table not in _AUDIT_TABLES:
        raise ApiError(ERR_PARAM, "不支持审计的表：%s" % table)
    if table == 'users':
        return 'id = ?', (users_id,)
    if table == 'wordbooks':
        return 'is_system = 0 AND users_id = ?', (users_id,)
    if table == 'words':
        ids = [r['id'] for r in db.fetchall(
            "SELECT id FROM wordbooks WHERE is_deleted = 0 AND (is_system = 1 OR users_id = ?)",
            (users_id,),
        )]
        return ('wordbooks_id IN (%s)' % ','.join('?' * len(ids)) if ids else '0', tuple(ids))
    if table == 'word_translations':
        ids = [r['id'] for r in db.fetchall(
            "SELECT t.id FROM word_translations t JOIN words w ON w.id = t.words_id "
            "JOIN wordbooks b ON b.id = w.wordbooks_id "
            "WHERE t.is_deleted = 1 AND (b.is_system = 1 OR b.users_id = ?)",
            (users_id,),
        )]
        return ('id IN (%s)' % ','.join('?' * len(ids)) if ids else '0', tuple(ids))
    return 'users_id = ?', (users_id,)


def list_deleted_audit(db, users_id: int, table: str, limit: int = 50) -> dict:
    """列出当前用户可见的已软删除记录，供审计与恢复。"""
    limit = parse_int(limit, 'limit', 50, min_val=1, max_val=200)
    cond, params = _audit_scope(db, users_id, table)
    rows = db.fetchall(
        "SELECT * FROM %s WHERE is_deleted = 1 AND (%s) "
        "ORDER BY deleted_at DESC, id DESC LIMIT ?" % (table, cond),
        tuple(params) + (limit,),
    )
    return {'table': table, 'total': len(rows), 'items': rows}


def restore_deleted_record(db, users_id: int, table: str, row_id: int) -> dict:
    """恢复一条已软删除的业务记录（严格按用户可见范围校验）。"""
    cond, params = _audit_scope(db, users_id, table)
    row = db.fetchone(
        "SELECT id FROM %s WHERE is_deleted = 1 AND id = ? AND (%s)" % (table, cond),
        (row_id,) + tuple(params),
    )
    if not row:
        raise ApiError(ERR_NOT_FOUND, "待恢复记录不存在或无权操作")
    with db.transaction():
        restored = db.restore_deleted(table, row_id)
    if not restored:
        raise ApiError(ERR_NOT_FOUND, "待恢复记录不存在")
    return {'table': table, 'id': row_id, 'restored': True}
