# -*- coding: utf-8 -*-
"""核心业务服务层：词典解析导入、词本、查询、背单词与连词成句（P0 17 接口支撑）。

所有业务 SQL 均带 users_id 隔离；仅 is_system=1 的公共词本与其中词条可跨用户只读访问。
"""

import csv
import importlib.util
import io
import itertools
import json
import os
import random
import re
import threading
from datetime import datetime

from .auth import now_str, today_str
from .constants import (
    DATA_PARSER_PATH,
    DEFAULT_PAGE,
    DEFAULT_PAGE_SIZE,
    ERR_CONFLICT,
    ERR_FILE_FORMAT,
    ERR_FORBIDDEN,
    ERR_NOT_FOUND,
    ERR_PARAM,
    IMPORT_FORMATS,
    IMPORT_MAX_BYTES,
    MASTERY_STREAK_THRESHOLD,
    MAX_PAGE_SIZE,
    QUESTION_OPTION_COUNT,
    QUERY_DIRECTIONS,
    SCORE_BY_LEVEL,
    calc_initial_difficulty,
)
from .errors import ApiError

CHINESE_RE = re.compile(r"[\u4e00-\u9fff]")
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
POS_PREFIX_RE = re.compile(
    r"^\s*(n\.|v\.|vt\.|vi\.|adj\.|adv\.|prep\.|conj\.|pron\.|num\.|art\.|int\.)\s*",
    re.IGNORECASE,
)
EN_WORD_RE = re.compile(r"^[A-Za-z]+$")
SPLIT_TRANS_RE = re.compile(r"[;；/]+")
PUNCT_RE = re.compile(r"[\s,，.。;；:：/\\()（）\[\]【】!！?？\-_'\"“”‘’]+")
CSV_HEADERS = (
    "word", "translation1", "translation2", "translation3", "translation4",
    "part_of_speech", "phonetic", "example", "meaning_hint",
)
HEADER_ALIASES = {
    "translation": "translation1",
    "meaning": "translation1",
    "中文": "translation1",
    "hint": "meaning_hint",
    "中文大概表示": "meaning_hint",
    "助记": "meaning_hint",
    "形象解释": "meaning_hint",
    "meaning_hint": "meaning_hint",
}
KEYS = "ABCDEF"

# 会话抽题队列与题目快照（内存态）
_SESSION_LOCK = threading.RLock()
_SESSION_META = {}
_SESSION_QUESTIONS = {}
_SESSION_CORRECT = {}
_SENTENCE_SESSIONS = {}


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


def parse_pagination(page=None, page_size=None):
    """解析分页参数：page >= 1，page_size 1~100。"""
    p = parse_int(page, "page", DEFAULT_PAGE, min_val=1)
    s = parse_int(page_size, "page_size", DEFAULT_PAGE_SIZE, min_val=1, max_val=MAX_PAGE_SIZE)
    return p, s


def strip_pos_prefix(text: str):
    """去掉中文释义开头的词性前缀，返回 (纯释义, 词性)。"""
    raw = (text or "").strip()
    match = POS_PREFIX_RE.match(raw)
    if not match:
        return raw, ""
    return raw[match.end():].strip(), match.group(1).lower().rstrip(".")


def normalize_translation(text: str) -> str:
    """归一化中文释义，用于同义组判定与中查英匹配。"""
    clean, _ = strip_pos_prefix(text)
    return PUNCT_RE.sub("", clean)


def translations_of(row: dict):
    """提取词条的非空中文义项（来自 word_translations 子表挂载的 translations）。"""
    value = row.get("translations")
    if isinstance(value, (list, tuple)):
        return [str(t or "").strip() for t in value if str(t or "").strip()]
    return [str(row.get("translation1") or "").strip()] if row.get("translation1") else []


def load_translation_map(db, word_ids=None):
    """批量读取词义映射 {words_id: [义项1, 义项2, ...]}，按 seq 升序，避免 N+1 查询。"""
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
    ids = [r["id"] for r in rows] if all("id" in r for r in rows) else [r["words_id"] for r in rows]
    mapping = translate_map if translate_map is not None else load_translation_map(db, ids)
    key = "id" if all("id" in r for r in rows) else "words_id"
    for r in rows:
        r["translations"] = mapping.get(r[key], [])
    return rows


def reconcile_progress(db) -> int:
    """从 study_records 明细全量重算 user_word_progress 与 study_sessions 统计，返回修复行数。"""
    with db.transaction():
        # 清理无明细的孤儿进度行
        db.execute(
            """
            UPDATE user_word_progress
               SET is_deleted = 1, deleted_at = datetime('now','localtime')
             WHERE is_deleted = 0 AND NOT EXISTS (
                 SELECT 1 FROM study_records r
                  WHERE r.is_deleted = 0
                    AND r.users_id = user_word_progress.users_id
                    AND r.words_id = user_word_progress.words_id
             )
            """
        )
        # 补齐缺失进度行
        db.execute(
            """
            INSERT OR IGNORE INTO user_word_progress (
                users_id, words_id, mastery_status, streak_correct, difficulty_level,
                total_attempts, correct_count
            )
            SELECT DISTINCT r.users_id, r.words_id, 1, 0, r.difficulty_level, 0, 0
              FROM study_records r
             WHERE r.is_deleted = 0
            """
        )
        # 按明细重算累计值与连续正确次数（末次错误之后的正确条数）
        db.execute(
            """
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
                   mastery_status = CASE WHEN COALESCE((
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
                   ), 0) >= 3 THEN 2 ELSE 1 END,
                   is_deleted = 0,
                   deleted_at = NULL
            """
        )
        # 会话汇总同样以明细为准（连词成句隐藏会话 question_type=5 不参与）
        db.execute(
            """
            UPDATE study_sessions
               SET total_questions = (
                       SELECT COUNT(*) FROM study_records r
                        WHERE r.is_deleted = 0
                          AND r.study_sessions_id = study_sessions.id AND r.question_type != 5
                   ),
                   correct_count = (
                       SELECT COALESCE(SUM(r.is_correct), 0) FROM study_records r
                        WHERE r.is_deleted = 0
                          AND r.study_sessions_id = study_sessions.id AND r.question_type != 5
                   ),
                   total_score = (
                       SELECT COALESCE(SUM(r.score), 0) FROM study_records r
                        WHERE r.is_deleted = 0
                          AND r.study_sessions_id = study_sessions.id AND r.question_type != 5
                   )
            """
        )
    return 0


def clean_translations(row: dict):
    """提取去除词性前缀后的非空纯释义列表。"""
    result = []
    for text in translations_of(row):
        clean, _ = strip_pos_prefix(text)
        if clean:
            result.append(clean)
    return result


def wordbook_scope_sql(alias: str = "b"):
    """词本可见性 SQL 片段（仅公共词本与本人词本）。"""
    return "(%s.is_deleted = 0 AND (%s.is_system = 1 OR %s.users_id = ?))" % (alias, alias, alias)


def accessible_wordbook(db, users_id: int, wordbooks_id: int, writable: bool = False) -> dict:
    """校验词本可见性/可写性，返回词本字典。"""
    book = db.fetchone("SELECT * FROM wordbooks WHERE id = ? AND is_deleted = 0", (wordbooks_id,))
    if not book:
        raise ApiError(ERR_NOT_FOUND, "词本不存在")
    is_owner = book["is_system"] == 0 and book["users_id"] == users_id
    if not is_owner and book["is_system"] != 1:
        raise ApiError(ERR_FORBIDDEN, "无权访问该词本")
    if writable and not is_owner:
        raise ApiError(ERR_FORBIDDEN, "系统公共词本为只读，不可写入")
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


def _get_progress(db, users_id: int, words_id: int):
    return db.fetchone(
        "SELECT * FROM user_word_progress WHERE is_deleted = 0 AND users_id = ? AND words_id = ?",
        (users_id, words_id),
    )


# ---------------------------------------------------------------------------
# 词典解析与批量入库（优先复用 v1/data/parser.py，内置等价回退）
# ---------------------------------------------------------------------------

def _split_translations(raw: str):
    """将一段释义按 ; / ； / / 拆分为任意多条（义项数量不再受固定列限制）。"""
    return [p.strip() for p in SPLIT_TRANS_RE.split(raw or "") if p.strip()]


def normalize_word_row(raw: dict):
    """将原始行清洗为规范词条；非法行返回 None。"""
    if not isinstance(raw, dict):
        return None
    word = str(raw.get("word") or "").strip().lower()
    if not word or not EN_WORD_RE.match(word):
        return None

    translations = []
    for key in CSV_HEADERS[1:5] + ("translation", "meaning", "中文"):
        val = raw.get(key)
        if val is None or val == "":
            continue
        translations.extend(_split_translations(str(val)))
    if not translations:
        return None
    unique, seen = [], set()
    for item in translations:
        norm = normalize_translation(item)
        if norm and norm not in seen:
            seen.add(norm)
            unique.append(item)
    if not unique:
        return None

    pos = str(raw.get("part_of_speech") or "").strip()
    clean_first, extracted_pos = strip_pos_prefix(unique[0])
    if not pos and extracted_pos:
        pos = extracted_pos
    if clean_first:
        unique[0] = clean_first if extracted_pos else unique[0]

    row = {
        "word": word,
        "translations": unique,
        "part_of_speech": pos,
        "phonetic": str(raw.get("phonetic") or "").strip(),
        "example": str(raw.get("example") or "").strip(),
        "meaning_hint": str(raw.get("meaning_hint") or "").strip(),
    }
    row["difficulty_level"] = calc_initial_difficulty(word)
    return row


def _decode_bytes(data: bytes) -> str:
    """按 UTF-8-BOM、UTF-8、GB18030 顺序解码文本。"""
    for enc in ("utf-8-sig", "utf-8", "gb18030"):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", errors="replace")


def _choose_delimiter(line: str) -> str:
    """TXT 分隔符优先级：制表符 > 逗号 > 等号 > 冒号。"""
    for sep in ("\t", ",", "=", ":"):
        if sep in line:
            return sep
    return ""


def _parse_txt_with_diagnostics(path: str):
    """内置 TXT 解析，返回 (规范词条, 总行数, 失败说明)。"""
    with open(path, "rb") as fh:
        text = _decode_bytes(fh.read())
    rows, failures, total = [], [], 0
    for line_no, line in enumerate(text.splitlines(), start=1):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        total += 1
        sep = _choose_delimiter(line)
        cols = line.split(sep) if sep else [line]
        raw = {
            "word": cols[0] if len(cols) > 0 else "",
            "translation1": cols[1] if len(cols) > 1 else "",
            "part_of_speech": cols[2] if len(cols) > 2 else "",
            "phonetic": cols[3] if len(cols) > 3 else "",
            "example": cols[4] if len(cols) > 4 else "",
            "meaning_hint": cols[5] if len(cols) > 5 else "",
        }
        norm = normalize_word_row(raw)
        if norm:
            rows.append(norm)
        else:
            failures.append("第 %d 行：英文单词或中文释义非法" % line_no)
    return rows, total, failures


def _parse_csv_with_diagnostics(path: str):
    """内置 CSV 解析，返回 (规范词条, 总行数, 失败说明)。"""
    with open(path, "rb") as fh:
        text = _decode_bytes(fh.read())
    all_lines = list(csv.reader(io.StringIO(text)))
    if not all_lines:
        return [], 0, []

    first = [c.strip() for c in all_lines[0]]
    normalized_first = [HEADER_ALIASES.get(c.lower(), c.lower()) for c in first]
    has_header = "word" in normalized_first and any(
        c in normalized_first for c in ("translation1", "translation", "meaning", "中文")
    )
    col_map = {}
    if has_header:
        for idx, name in enumerate(normalized_first):
            if name in CSV_HEADERS:
                col_map[name] = idx
        data_lines = all_lines[1:]
    else:
        for idx, name in enumerate(CSV_HEADERS):
            col_map[name] = idx
        data_lines = all_lines

    rows, failures, total = [], [], 0
    for line_no, cols in enumerate(data_lines, start=2 if has_header else 1):
        if not any(str(c).strip() for c in cols):
            continue
        total += 1
        raw = {name: (cols[idx] if idx < len(cols) else "") for name, idx in col_map.items()}
        norm = normalize_word_row(raw)
        if norm:
            rows.append(norm)
        else:
            failures.append("第 %d 行：英文单词或中文释义非法" % line_no)
    return rows, total, failures


def _load_data_parser():
    """动态加载 v1/data/parser.py 中的 parse_dict_file，不可用时返回 None。"""
    if not os.path.isfile(DATA_PARSER_PATH):
        return None
    try:
        spec = importlib.util.spec_from_file_location("v1_word_data_parser", DATA_PARSER_PATH)
        if spec is None or spec.loader is None:
            return None
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        fn = getattr(module, "parse_dict_file", None)
        return fn if callable(fn) else None
    except Exception:
        return None


def parse_dict_file(path: str):
    """优先复用 data/parser.py 的 parse_dict_file(path)，失败时回退内置解析。"""
    loader = _load_data_parser()
    if loader is not None:
        try:
            result = loader(path)
            if isinstance(result, list):
                return [norm for item in result if (norm := normalize_word_row(item))]
        except Exception:
            pass
    ext = os.path.splitext(path)[1].lower()
    if ext == ".csv":
        rows, _, _ = _parse_csv_with_diagnostics(path)
    else:
        rows, _, _ = _parse_txt_with_diagnostics(path)
    return rows


def parse_dict_file_with_diagnostics(path: str):
    """返回 (规范词条列表, 总行数, 失败说明前 20 条)，供导入日志统计。"""
    ext = os.path.splitext(path)[1].lower()
    loader = _load_data_parser()
    if loader is not None:
        try:
            result = loader(path)
            if isinstance(result, list):
                rows, failures = [], []
                for idx, item in enumerate(result, start=1):
                    norm = normalize_word_row(item)
                    if norm:
                        rows.append(norm)
                    else:
                        failures.append("第 %d 条：英文单词或中文释义非法" % idx)
                # data/parser.py 已忽略表头、空行与非法行，按解析结果条目数统计
                return rows, len(result), failures[:20]
        except Exception:
            pass
    if ext == ".csv":
        return _parse_csv_with_diagnostics(path)
    return _parse_txt_with_diagnostics(path)


def upsert_words(db, wordbooks_id: int, rows: list):
    """单事务批量写入词条与任意多条中文义项；同词本同词重复时覆盖更新。返回成功条数。"""
    sql = """
        INSERT INTO words (
            wordbooks_id, word, part_of_speech, phonetic, example, meaning_hint, difficulty_level
        ) VALUES (?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(wordbooks_id, word) DO UPDATE SET
            part_of_speech = excluded.part_of_speech,
            phonetic = excluded.phonetic,
            example = excluded.example,
            meaning_hint = excluded.meaning_hint,
            difficulty_level = excluded.difficulty_level
    """
    params = []
    trans_by_word = {}
    for row in rows:
        level = row.get("difficulty_level") or calc_initial_difficulty(row["word"])
        if not isinstance(level, int) or level < 1 or level > 5:
            level = calc_initial_difficulty(row["word"])
        params.append((
            wordbooks_id,
            row["word"],
            row.get("part_of_speech", ""),
            row.get("phonetic", ""),
            row.get("example", ""),
            str(row.get("meaning_hint") or "").strip(),
            level,
        ))
        trans = [str(t or "").strip() for t in (row.get("translations") or []) if str(t or "").strip()]
        if not trans:
            trans = [t for t in translations_of(row) if t]
        trans_by_word[row["word"]] = trans
    if not params:
        return 0
    with db.transaction():
        db.executemany(sql, params)
        id_map = {
            r["word"]: r["id"]
            for r in db.fetchall("SELECT id, word FROM words WHERE wordbooks_id = ? AND is_deleted = 0",
                                 (wordbooks_id,))
        }
        word_ids = [(id_map[w],) for w in trans_by_word if w in id_map]
        trans_params = []
        for word, texts in trans_by_word.items():
            wid = id_map.get(word)
            if wid is None:
                continue
            existing = {
                r["seq"]: r["id"]
                for r in db.fetchall(
                    "SELECT id, seq FROM word_translations WHERE words_id = ? AND is_deleted = 0", (wid,)
                )
            }
            for seq, text in enumerate(texts, start=1):
                if seq in existing:
                    db.execute(
                        "UPDATE word_translations SET translation = ?, is_deleted = 0, deleted_at = NULL "
                        "WHERE id = ?", (text, existing[seq])
                    )
                else:
                    trans_params.append((wid, seq, text))
            for seq, tid in existing.items():
                if seq > len(texts):
                    db.execute(
                        "UPDATE word_translations SET is_deleted = 1, "
                        "deleted_at = datetime('now','localtime') WHERE id = ?", (tid,)
                    )
        if trans_params:
            db.executemany(
                "INSERT INTO word_translations (words_id, seq, translation) VALUES (?, ?, ?)",
                trans_params,
            )
    return len(params)


# ---------------------------------------------------------------------------
# 词本（#5、#6）
# ---------------------------------------------------------------------------

def list_wordbooks(db, users_id: int) -> list:
    """列出系统公共词本与当前用户个人词本，附带词条数与未学习词数。"""
    rows = db.fetchall(
        """
        SELECT b.id, b.name, b.is_system, b.users_id, b.description,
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
    """新建个人词本；系统公共词本不可写（2002），同名个人词本冲突（3002）。"""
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
    return {"id": book_id, "name": name, "is_system": 0, "word_count": 0}


# ---------------------------------------------------------------------------
# 导入（#7、#8）
# ---------------------------------------------------------------------------

def import_dictionary(db, users_id: int, wordbooks_id: int, file_path: str, file_name: str = None) -> dict:
    """识别格式→解析→单事务批量 upsert→写 import_logs。"""
    accessible_wordbook(db, users_id, wordbooks_id, writable=True)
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

    # 词条写入与导入日志在同一事务内完成
    with db.transaction():
        success_rows = upsert_words(db, wordbooks_id, rows)
        failed_rows = max(total_rows - success_rows, len(failures))
        if total_rows == 0 or success_rows == 0:
            status, error_detail = "failed", "；".join(failures[:20]) or "未解析到有效词条"
        elif failed_rows > 0:
            status, error_detail = "partial", "；".join(failures[:20])
        else:
            status, error_detail = "success", ""
        db.execute("UPDATE wordbooks SET source_file = ? WHERE id = ?", (base_name, wordbooks_id))
        db.execute(
            """
            INSERT INTO import_logs (
                users_id, wordbooks_id, file_name, file_format,
                total_rows, success_rows, failed_rows, status, error_detail
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (users_id, wordbooks_id, base_name, ext, total_rows, success_rows, failed_rows, status, error_detail),
        )
    return {
        "total_rows": total_rows,
        "success_rows": success_rows,
        "failed_rows": failed_rows,
        "status": status,
        "error_detail": error_detail,
    }


def get_import_logs(db, users_id: int, page: int = 1, page_size: int = 20) -> dict:
    """分页查询当前用户的导入历史。"""
    p, s = parse_pagination(page, page_size)
    total = db.fetchone("SELECT COUNT(*) AS c FROM import_logs WHERE is_deleted = 0 AND users_id = ?",
                        (users_id,))["c"]
    rows = db.fetchall(
        """
        SELECT id, file_name, file_format, total_rows, success_rows, failed_rows,
               status, error_detail, created_at
        FROM import_logs
        WHERE is_deleted = 0 AND users_id = ?
        ORDER BY id DESC LIMIT ? OFFSET ?
        """,
        (users_id, s, (p - 1) * s),
    )
    return {"total": total, "page": p, "page_size": s, "items": rows}


# ---------------------------------------------------------------------------
# 单词查询（#9）
# ---------------------------------------------------------------------------

def _detect_direction(keyword: str) -> str:
    return "zh2en" if CHINESE_RE.search(keyword or "") else "en2zh"


def _query_item(r: dict) -> dict:
    """将查询结果行转为契约 #9 返回项。"""
    return {
        "words_id": r["id"],
        "word": r["word"],
        "translations": translations_of(r),
        "part_of_speech": r["part_of_speech"],
        "phonetic": r["phonetic"],
        "example": r["example"],
        "meaning_hint": r["meaning_hint"] or "",
        "difficulty_level": r["progress_level"] or r["difficulty_level"],
        "mastery_status": r["mastery_status"] or 0,
    }


_QUERY_COLUMNS = (
    "w.id, w.wordbooks_id, w.word, w.part_of_speech, w.phonetic, w.example, w.meaning_hint, "
    "w.difficulty_level, p.mastery_status, p.difficulty_level AS progress_level"
)


def query_word(
    db, users_id: int, keyword: str, direction: str = "auto",
    wordbooks_id: int = None, page: int = 1, page_size: int = 20,
) -> dict:
    """英查中、中查英或双向自动识别，附带用户掌握状态与 meaning_hint。"""
    keyword = str(keyword or "").strip()
    if not keyword:
        raise ApiError(ERR_PARAM, "查询关键词 keyword 不能为空")
    direction = direction or "auto"
    if direction not in QUERY_DIRECTIONS:
        raise ApiError(ERR_PARAM, "direction 须为 auto、en2zh 或 zh2en")
    real_dir = _detect_direction(keyword) if direction == "auto" else direction
    p, s = parse_pagination(page, page_size)

    # 依次为 LEFT JOIN 的 users_id 与词本可见性条件中的 users_id
    params = [users_id, users_id]
    where = [wordbook_scope_sql("b")]
    if wordbooks_id is not None:
        bid = parse_int(wordbooks_id, "wordbooks_id", min_val=1)
        accessible_wordbook(db, users_id, bid)
        where.append("w.wordbooks_id = ?")
        params.append(bid)

    if real_dir == "en2zh":
        kw = keyword.lower()
        escaped = kw.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        where.append("(w.word = ? OR w.word LIKE ? ESCAPE '\\')")
        params.extend([kw, "%" + escaped + "%"])
        prefix_like = escaped + "%"
        order_sql = (
            "CASE WHEN w.word = ? THEN 0 "
            "WHEN w.word LIKE ? ESCAPE '\\' THEN 1 ELSE 2 END, w.word"
        )
    else:
        like = "%" + keyword + "%"
        where.append(
            "EXISTS (SELECT 1 FROM word_translations t WHERE t.is_deleted = 0 "
            "AND t.words_id = w.id AND t.translation LIKE ?)"
        )
        params.append(like)

    where.append("w.is_deleted = 0 AND b.is_deleted = 0")
    from_sql = (
        "FROM words w JOIN wordbooks b ON b.id = w.wordbooks_id "
        "LEFT JOIN user_word_progress p ON p.is_deleted = 0 AND p.words_id = w.id AND p.users_id = ? "
        "WHERE %s" % " AND ".join(where)
    )

    if real_dir == "en2zh":
        total = db.fetchone("SELECT COUNT(*) AS c " + from_sql, params)["c"]
        rows = db.fetchall(
            "SELECT %s %s ORDER BY %s LIMIT ? OFFSET ?" % (_QUERY_COLUMNS, from_sql, order_sql),
            params + [kw, prefix_like, s, (p - 1) * s],
        )
    else:
        rows = db.fetchall("SELECT %s %s ORDER BY w.word" % (_QUERY_COLUMNS, from_sql), params)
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
        total = len(matched)
        rows = [r for _, r in matched[(p - 1) * s:(p - 1) * s + s]]

    attach_translations(db, rows)
    return {
        "total": total,
        "page": p,
        "page_size": s,
        "items": [_query_item(r) for r in rows],
        "direction": real_dir,
    }


# ---------------------------------------------------------------------------
# 背单词（#10~#14）
# ---------------------------------------------------------------------------

_QUESTION_COLUMNS = (
    "w.id, w.word, w.difficulty_level, w.meaning_hint, "
    "COALESCE(p.difficulty_level, w.difficulty_level) AS progress_level"
)


def _load_question_pool(db, users_id: int, wordbooks_id: int):
    """加载同词本轻量候选集及其全部义项，供干扰项抽样与同义组判定复用。"""
    rows = db.fetchall(
        """
        SELECT %s
        FROM words w
        LEFT JOIN user_word_progress p ON p.is_deleted = 0 AND p.words_id = w.id AND p.users_id = ?
        WHERE w.is_deleted = 0 AND w.wordbooks_id = ?
        """ % _QUESTION_COLUMNS,
        (users_id, wordbooks_id),
    )
    return attach_translations(db, rows)


def _iter_similar(pool, target_level: int, exclude_ids: set):
    """按与目标难度接近程度依次产出候选词，同等级内随机。"""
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


def _synonym_index(pool):
    """构造归一化中文释义倒排索引，支撑多选同义组判定。"""
    by_any = {}
    for r in pool:
        norms = {normalize_translation(t) for t in translations_of(r)}
        norms.discard("")
        for norm in norms:
            by_any.setdefault(norm, []).append(r)
    return by_any


def _options_with_keys(texts: list):
    """打乱选项并分配 A~F 键位。"""
    shuffled = list(texts)
    random.shuffle(shuffled)
    return [{"key": KEYS[i], "text": text} for i, text in enumerate(shuffled)]


def build_question_options(db, users_id: int, word: dict, question_type: int, pool: list = None):
    """构造 4 种题型选项与正确键；同义组/多释义不足时降级为对应单选。

    返回 (实际题型, 题干, 选项列表, 正确键列表)；选项 text 仅含纯单词或纯释义。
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
    prompt_zh = target_trans[0] if target_trans else target_norm

    # 题型 1：中文选英文（单选）
    if question_type == 1:
        need = QUESTION_OPTION_COUNT["single"] - 1
        distractors = [
            r["word"] for r in itertools.islice(_iter_similar(pool, level, {word["id"]}), need)
        ]
        if len(distractors) < need or not prompt_zh:
            raise ApiError(ERR_PARAM, "词本可用词条不足，无法生成题目")
        options = _options_with_keys([word["word"]] + distractors)
        correct = [o["key"] for o in options if o["text"] == word["word"]]
        return 1, prompt_zh, options, correct

    # 题型 2：中文选英文（多选），同义组不足降级题型 1
    if question_type == 2:
        by_any = _synonym_index(pool)
        group = [word]
        if target_norm:
            group.extend(r for r in by_any.get(target_norm, []) if r["id"] != word["id"])
        if len(group) < 2 or not prompt_zh:
            return build_question_options(db, users_id, word, 1, pool=pool)
        want_correct = min(len(group), 3)
        chosen = [word] + random.sample(group[1:], want_correct - 1)
        chosen_ids = {r["id"] for r in chosen}
        total_count = min(
            QUESTION_OPTION_COUNT["multi_max"],
            max(QUESTION_OPTION_COUNT["multi_min"], len(chosen) + 2),
        )
        need = total_count - len(chosen)
        chosen_words = {r["word"] for r in chosen}
        distractors = []
        for r in _iter_similar(pool, level, chosen_ids):
            r_norms = {normalize_translation(t) for t in clean_translations(r)}
            if target_norm not in r_norms and r["word"] not in chosen_words:
                distractors.append(r["word"])
                if len(distractors) >= need:
                    break
        if len(distractors) < need:
            return build_question_options(db, users_id, word, 1, pool=pool)
        options = _options_with_keys([r["word"] for r in chosen] + distractors[:need])
        correct = [o["key"] for o in options if o["text"] in chosen_words]
        return 2, prompt_zh, options, correct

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
            raise ApiError(ERR_PARAM, "词本可用释义不足，无法生成题目")
        options = _options_with_keys([target_text] + distractors)
        correct = [o["key"] for o in options if o["text"] == target_text]
        return 3, word["word"], options, correct

    # 题型 4：英文选中文（多选），多释义/同义组不足降级题型 3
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
            by_any = _synonym_index(pool)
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
        total_count = min(
            QUESTION_OPTION_COUNT["multi_max"],
            max(QUESTION_OPTION_COUNT["multi_min"], len(correct_texts) + 2),
        )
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
            return build_question_options(db, users_id, word, 3, pool=pool)
        options = _options_with_keys(correct_texts + distractors[:need])
        correct = [o["key"] for o in options if o["text"] in correct_texts]
        return 4, word["word"], options, correct

    raise ApiError(ERR_PARAM, "题型须为 0~4")


def start_study_session(db, users_id: int, wordbooks_id: int, question_type: int = 0, count: int = 20,
                        mnemonic_mode: bool = False, word_ids=None) -> dict:
    """创建背词会话并初始化抽题队列；word_ids 用于指定复习词条集合。"""
    accessible_wordbook(db, users_id, wordbooks_id)
    qtype = parse_int(question_type, "question_type", 0, min_val=0, max_val=4)
    requested = parse_int(count, "count", 20, min_val=1, max_val=200)
    clauses = ["w.wordbooks_id = ?"]
    params = [users_id, wordbooks_id]
    if word_ids is not None:
        if not isinstance(word_ids, list) or not word_ids:
            raise ApiError(ERR_PARAM, "word_ids 须为非空数组")
        picked = []
        for raw in word_ids:
            wid = parse_int(raw, "word_ids", min_val=1)
            if wid not in picked:
                picked.append(wid)
        if len(picked) > 200:
            raise ApiError(ERR_PARAM, "word_ids 最多支持 200 个词条")
        clauses.append("w.id IN (%s)" % ",".join("?" * len(picked)))
        params.extend(picked)
    rows = db.fetchall(
        """
        SELECT w.id, w.difficulty_level, COALESCE(p.difficulty_level, w.difficulty_level) AS progress_level
        FROM words w
        LEFT JOIN user_word_progress p ON p.is_deleted = 0 AND p.words_id = w.id AND p.users_id = ?
        WHERE w.is_deleted = 0 AND %s
        ORDER BY progress_level ASC, w.id ASC
        """ % " AND ".join(clauses),
        tuple(params),
    )
    if not rows:
        raise ApiError(ERR_PARAM, "所选词条不可学习" if word_ids is not None else "该词本暂无可学习词条")
    random.shuffle(rows)
    rows.sort(key=lambda r: r["progress_level"] or r["difficulty_level"])
    queue = [r["id"] for r in rows[:requested]]
    with db.transaction():
        cur = db.execute(
            "INSERT INTO study_sessions (users_id, wordbooks_id, question_type) VALUES (?, ?, ?)",
            (users_id, wordbooks_id, qtype),
        )
        study_sessions_id = cur.lastrowid
    with _SESSION_LOCK:
        _SESSION_META[(users_id, study_sessions_id)] = {
            "question_type": qtype,
            "queue": queue,
            "seq": 0,
            "mnemonic_mode": bool(mnemonic_mode),
        }
    return {
        "study_sessions_id": study_sessions_id,
        "wordbooks_id": wordbooks_id,
        "question_type": qtype,
        "count": len(queue),
        "mnemonic_mode": bool(mnemonic_mode),
        "status": "in_progress",
    }


def generate_question(db, users_id: int, study_sessions_id: int):
    """生成下一道题；队列耗尽或会话已结束时返回 None。"""
    session = db.fetchone(
        "SELECT * FROM study_sessions WHERE is_deleted = 0 AND id = ? AND users_id = ?", (study_sessions_id, users_id)
    )
    if not session:
        raise ApiError(ERR_NOT_FOUND, "学习会话不存在")
    if session["status"] == "finished":
        return None

    with _SESSION_LOCK:
        meta = _SESSION_META.get((users_id, study_sessions_id))
        if meta is None:
            # 服务重启兜底：按词本剩余未作答词条重建队列
            answered = {
                r["words_id"] for r in db.fetchall(
                    "SELECT words_id FROM study_records WHERE is_deleted = 0 AND study_sessions_id = ? AND users_id = ?",
                    (study_sessions_id, users_id),
                )
            }
            ids = [
                r["id"] for r in db.fetchall(
                    "SELECT id FROM words WHERE is_deleted = 0 AND wordbooks_id = ? "
                    "ORDER BY difficulty_level, id",
                    (session["wordbooks_id"],),
                )
                if r["id"] not in answered
            ]
            meta = {"question_type": session["question_type"], "queue": ids, "seq": len(answered),
                    "mnemonic_mode": False}
            _SESSION_META[(users_id, study_sessions_id)] = meta
        queue = meta["queue"]
        qtype = meta["question_type"]
        answered = {
            r["words_id"] for r in db.fetchall(
                "SELECT words_id FROM study_records WHERE is_deleted = 0 AND study_sessions_id = ? AND users_id = ?",
                (study_sessions_id, users_id),
            )
        }
        pool = _load_question_pool(db, users_id, session["wordbooks_id"])
        while queue:
            words_id = queue.pop(0)
            if words_id in answered:
                continue
            word = db.fetchone("SELECT * FROM words WHERE is_deleted = 0 AND id = ? AND wordbooks_id = ?",
                               (words_id, session["wordbooks_id"]))
            if not word:
                continue
            chosen_type = qtype if qtype else random.randint(1, 4)
            try:
                actual_type, prompt, options, correct_keys = build_question_options(
                    db, users_id, word, chosen_type, pool=pool
                )
            except ApiError:
                continue
            meta["seq"] += 1
            question_id = "q%d" % meta["seq"]
            progress = _get_progress(db, users_id, words_id)
            level = (progress["difficulty_level"] if progress else word["difficulty_level"]) or 1
            snapshot = {
                "question_id": question_id,
                "question_type": actual_type,
                "prompt": prompt,
                "multi_select": actual_type in (2, 4),
                "meaning_hint": (word["meaning_hint"] or "") if meta.get("mnemonic_mode") else "",
                "options": options,
                "correct_keys": correct_keys,
                "words_id": words_id,
                "word": word["word"],
                "difficulty_level": level,
                "score": SCORE_BY_LEVEL[level],
            }
            _SESSION_QUESTIONS[(users_id, study_sessions_id, question_id)] = snapshot
            return dict(snapshot)
    return None


def submit_answer(db, users_id: int, study_sessions_id: int, question_id: str, answer: list, duration_ms: int = 0) -> dict:
    """单事务：判分→写 study_records→更新掌握进度与会话统计。"""
    session = db.fetchone(
        "SELECT * FROM study_sessions WHERE is_deleted = 0 AND id = ? AND users_id = ?", (study_sessions_id, users_id)
    )
    if not session:
        raise ApiError(ERR_NOT_FOUND, "学习会话不存在")
    if session["status"] == "finished":
        raise ApiError(ERR_PARAM, "学习会话已结束，无法提交答案")
    if not isinstance(answer, list):
        raise ApiError(ERR_PARAM, "answer 须为选项键数组")
    keys = []
    for item in answer:
        key = str(item or "").strip().upper()
        if key and key not in keys:
            keys.append(key)
    duration = parse_int(duration_ms, "duration_ms", 0, min_val=0)
    question_id = str(question_id or "").strip()

    with _SESSION_LOCK:
        snapshot = _SESSION_QUESTIONS.pop((users_id, study_sessions_id, question_id), None)
    if snapshot is None:
        raise ApiError(ERR_PARAM, "题目不存在或已过期，请重新获取题目")

    word = accessible_word(db, users_id, snapshot["words_id"])
    if word["wordbooks_id"] != session["wordbooks_id"]:
        raise ApiError(ERR_PARAM, "单词不属于本会话词本")
    correct_keys = snapshot["correct_keys"]
    is_correct = set(keys) == set(correct_keys) and len(keys) == len(correct_keys)

    progress = _get_progress(db, users_id, word["id"])
    level_snapshot = (progress["difficulty_level"] if progress else word["difficulty_level"]) or 1
    score = SCORE_BY_LEVEL[level_snapshot] if is_correct else 0

    # 仅写明细；累计进度与会话统计由 trg_study_records_ai 触发器同步维护
    with db.transaction():
        db.execute(
            """
            INSERT INTO study_records (
                study_sessions_id, users_id, words_id, question_type, difficulty_level,
                options_json, user_answer_json, correct_keys_json,
                is_correct, score, duration_ms, study_date
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                study_sessions_id,
                users_id,
                word["id"],
                snapshot["question_type"],
                level_snapshot,
                json.dumps(snapshot["options"], ensure_ascii=False),
                json.dumps(keys, ensure_ascii=False),
                json.dumps(correct_keys, ensure_ascii=False),
                1 if is_correct else 0,
                score,
                duration,
                today_str(),
            ),
        )
        progress_after = _get_progress(db, users_id, word["id"])
    streak = progress_after["streak_correct"] if progress_after else (1 if is_correct else 0)
    mastery = progress_after["mastery_status"] if progress_after else 1

    with _SESSION_LOCK:
        _SESSION_CORRECT[(users_id, study_sessions_id, word["id"])] = correct_keys
    return {
        "is_correct": bool(is_correct),
        "correct_keys": correct_keys,
        "score": score,
        "streak_correct": streak,
        "mastery_status": mastery,
        "meaning_hint": (word["meaning_hint"] or "")
        if _SESSION_META.get((users_id, study_sessions_id), {}).get("mnemonic_mode") else "",
    }


def _session_summary(db, users_id: int, study_sessions_id: int) -> dict:
    """汇总单次会话的答题数、正确率、总分与时长（分钟）。"""
    session = db.fetchone(
        "SELECT * FROM study_sessions WHERE is_deleted = 0 AND id = ? AND users_id = ?", (study_sessions_id, users_id)
    )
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
        "duration_minutes": round((agg["duration_ms"] if agg else 0) / 60000.0, 2),
    }


def finish_study_session(db, users_id: int, study_sessions_id: int) -> dict:
    """结束会话（幂等）并返回汇总。"""
    session = db.fetchone(
        "SELECT id FROM study_sessions WHERE is_deleted = 0 AND id = ? AND users_id = ?", (study_sessions_id, users_id)
    )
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
        _SESSION_META.pop((users_id, study_sessions_id), None)
        for key in list(_SESSION_QUESTIONS):
            if key[0] == users_id and key[1] == study_sessions_id:
                _SESSION_QUESTIONS.pop(key, None)
    return _session_summary(db, users_id, study_sessions_id)


def get_session_report(db, users_id: int, study_sessions_id: int) -> dict:
    """返回单次会话汇总与逐题明细（含 meaning_hint）。"""
    summary = _session_summary(db, users_id, study_sessions_id)
    rows = db.fetchall(
        """
        SELECT r.*, w.word, w.meaning_hint
        FROM study_records r
        JOIN words w ON w.id = r.words_id
        WHERE r.is_deleted = 0 AND w.is_deleted = 0
          AND r.study_sessions_id = ? AND r.users_id = ?
        ORDER BY r.id ASC
        """,
        (study_sessions_id, users_id),
    )
    tmap = load_translation_map(db, {r["words_id"] for r in rows})
    records = []
    for r in rows:
        try:
            options = json.loads(r["options_json"] or "[]")
        except ValueError:
            options = []
        try:
            user_answer = json.loads(r["user_answer_json"] or "[]")
        except ValueError:
            user_answer = []
        with _SESSION_LOCK:
            correct_keys = _SESSION_CORRECT.get((users_id, study_sessions_id, r["words_id"]))
        if correct_keys is None:
            correct_keys = user_answer if r["is_correct"] else []
        records.append({
            "id": r["id"],
            "words_id": r["words_id"],
            "word": r["word"],
            "translations": tmap.get(r["words_id"], []),
            "meaning_hint": r["meaning_hint"] or "",
            "question_type": r["question_type"],
            "difficulty_level": r["difficulty_level"],
            "options": options,
            "user_answer": user_answer,
            "correct_keys": correct_keys,
            "is_correct": bool(r["is_correct"]),
            "score": r["score"],
            "duration_ms": r["duration_ms"],
            "study_date": r["study_date"],
        })
    summary["records"] = records
    return summary


def get_memory_log(db, users_id: int, wordbooks_id=None, study_date=None, limit: int = 500) -> dict:
    """按日期返回用户记忆过的单词（来源 study_records），可按词本与日期筛选。"""
    clauses = ["r.users_id = ?"]
    params = [users_id]
    if wordbooks_id is not None:
        accessible_wordbook(db, users_id, wordbooks_id)
        clauses.append("w.wordbooks_id = ?")
        params.append(wordbooks_id)
    if study_date:
        clauses.append("r.study_date = ?")
        params.append(study_date)
    params.append(limit)
    rows = db.fetchall(
        """
        SELECT r.id, r.study_date, r.words_id, r.is_correct, r.score, r.question_type,
               w.word, w.meaning_hint,
               COALESCE(p.mastery_status, 0) AS mastery_status
        FROM study_records r
        JOIN words w ON w.id = r.words_id
        LEFT JOIN user_word_progress p
               ON p.is_deleted = 0 AND p.users_id = r.users_id AND p.words_id = r.words_id
        WHERE r.is_deleted = 0 AND w.is_deleted = 0 AND %s
        ORDER BY r.study_date DESC, r.id DESC
        LIMIT ?
        """ % " AND ".join(clauses),
        tuple(params),
    )
    tmap = load_translation_map(db, {r["words_id"] for r in rows})
    days = {}
    for r in rows:
        day = days.setdefault(r["study_date"], {"study_date": r["study_date"], "words": {}, "record_count": 0})
        day["record_count"] += 1
        item = day["words"].get(r["words_id"])
        if item is None:
            item = {
                "words_id": r["words_id"],
                "word": r["word"],
                "translations": tmap.get(r["words_id"], []),
                "meaning_hint": r["meaning_hint"] or "",
                "mastery_status": r["mastery_status"],
                "attempts": 0,
                "correct_count": 0,
                "last_is_correct": bool(r["is_correct"]),
            }
            day["words"][r["words_id"]] = item
        item["attempts"] += 1
        item["correct_count"] += 1 if r["is_correct"] else 0
    result_days = []
    for date_key in sorted(days.keys(), reverse=True):
        day = days[date_key]
        words = list(day["words"].values())
        result_days.append({
            "study_date": date_key,
            "word_count": len(words),
            "record_count": day["record_count"],
            "words": words,
        })
    return {
        "wordbooks_id": wordbooks_id,
        "total_records": len(rows),
        "total_days": len(result_days),
        "days": result_days,
    }


def get_sentence_practice(db, users_id: int, wordbooks_id=None, count: int = 10, seed=None):
    """连词成句练习：取带例句的词条，打乱词序后供用户拼回原句。"""
    import random

    clauses = ["w.is_deleted = 0", "TRIM(w.example) != ''"]
    params = []
    if wordbooks_id is not None:
        accessible_wordbook(db, users_id, wordbooks_id)
        clauses.append("w.wordbooks_id = ?")
        params.append(wordbooks_id)
    rows = db.fetchall(
        """
        SELECT w.id, w.wordbooks_id, w.word, w.example, w.meaning_hint
        FROM words w
        WHERE %s
        ORDER BY w.id ASC
        """ % " AND ".join(clauses),
        tuple(params),
    )
    usable = []
    for r in rows:
        answer = r["example"].split()
        if len(answer) >= 3:
            usable.append((r, answer))
    total_available = len(usable)
    book_stats = {}
    for r, _ in usable:
        book_stats[r["wordbooks_id"]] = book_stats.get(r["wordbooks_id"], 0) + 1
    if not usable:
        return {
            "wordbooks_id": wordbooks_id,
            "total_available": 0,
            "book_stats": [],
            "items": [],
        }

    tmap = load_translation_map(db, [r["id"] for r, _ in usable])
    rng = random.Random(seed)
    rng.shuffle(usable)
    picked = usable[:count]
    items = []
    for r, answer in picked:
        tokens = list(answer)
        for _ in range(8):
            rng.shuffle(tokens)
            if tokens != answer:
                break
        if tokens == answer:
            tokens = list(reversed(answer))
        items.append({
            "words_id": r["id"],
            "wordbooks_id": r["wordbooks_id"],
            "word": r["word"],
            "translations": tmap.get(r["id"], []),
            "meaning_hint": r["meaning_hint"] or "",
            "example": r["example"],
            "answer_tokens": answer,
            "tokens": tokens,
        })
    return {
        "wordbooks_id": wordbooks_id,
        "total_available": total_available,
        "book_stats": [{"wordbooks_id": k, "count": v} for k, v in sorted(book_stats.items())],
        "items": items,
    }


def _sentence_session_id(db, users_id: int, wordbooks_id: int) -> int:
    """为连词成句记录复用一条隐藏会话，作为 study_records.study_sessions_id 的外键载体。"""
    key = (users_id, wordbooks_id)
    with _SESSION_LOCK:
        cached = _SENTENCE_SESSIONS.get(key)
        if cached:
            row = db.fetchone("SELECT id FROM study_sessions WHERE is_deleted = 0 AND id = ? AND users_id = ?",
                              (cached, users_id))
            if row:
                return row["id"]
        row = db.fetchone(
            """
            SELECT id FROM study_sessions
            WHERE is_deleted = 0 AND users_id = ? AND wordbooks_id = ? AND status = 'finished'
              AND total_questions = 0 AND correct_count = 0 AND total_score = 0
            ORDER BY id DESC LIMIT 1
            """,
            (users_id, wordbooks_id),
        )
        if row:
            _SENTENCE_SESSIONS[key] = row["id"]
            return row["id"]
        cur = db.execute(
            "INSERT INTO study_sessions (users_id, wordbooks_id, question_type, status) VALUES (?, ?, 0, 'finished')",
            (users_id, wordbooks_id),
        )
        study_sessions_id = cur.lastrowid
        _SENTENCE_SESSIONS[key] = study_sessions_id
        return study_sessions_id


def record_sentence_study(db, users_id: int, words_id: int, is_correct: bool,
                          user_answer: str = "", answer: str = "") -> dict:
    """连词成句提交即记：目标词计入 study_records 与 user_word_progress，拼错算接触过。"""
    word = accessible_word(db, users_id, words_id)
    study_sessions_id = _sentence_session_id(db, users_id, word["wordbooks_id"])
    correct = bool(is_correct)
    answer_text = str(answer or "")[:2000]
    user_text = str(user_answer or "")[:2000]
    progress = _get_progress(db, users_id, word["id"])
    level = (progress["difficulty_level"] if progress else word["difficulty_level"]) or 1
    # 仅写明细；进度统计由触发器同步维护
    with db.transaction():
        db.execute(
            """
            INSERT INTO study_records (
                study_sessions_id, users_id, words_id, question_type, difficulty_level,
                options_json, user_answer_json, correct_keys_json,
                is_correct, score, duration_ms, study_date
            ) VALUES (?, ?, ?, 5, ?, ?, ?, '[]', ?, 0, 0, ?)
            """,
            (
                study_sessions_id, users_id, word["id"], level,
                json.dumps(answer_text, ensure_ascii=False),
                json.dumps(user_text, ensure_ascii=False),
                1 if correct else 0,
                today_str(),
            ),
        )
        progress_after = _get_progress(db, users_id, word["id"])
    return {
        "words_id": word["id"],
        "word": word["word"],
        "is_correct": correct,
        "mastery_status": progress_after["mastery_status"] if progress_after else 1,
        "streak_correct": progress_after["streak_correct"] if progress_after else 0,
        "study_date": today_str(),
    }


# ---------------------------------------------------------------------------
# 软删除审计与恢复（#18、#19）
# ---------------------------------------------------------------------------

_AUDIT_TABLES = {
    'users', 'wordbooks', 'words', 'word_translations', 'user_word_progress',
    'study_sessions', 'study_records', 'import_logs',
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
