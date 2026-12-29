# -*- coding: utf-8 -*-
"""词典文件解析、清洗归一化与批量入库（M1 导入模块支撑）。

优先复用 data/parser.py 的 parse_dict_file(path)，不可用时自动回退到内置等价解析。
"""

import csv
import importlib.util
import io
import os
import re

from .constants import (
    DATA_PARSER_PATH,
    DIFFICULTY_LETTER_MAX,
    calc_initial_difficulty,
)

# 词性前缀，如 n. / v. / adj. 等
POS_PREFIX_RE = re.compile(
    r"^\s*(n\.|v\.|vt\.|vi\.|adj\.|adv\.|prep\.|conj\.|pron\.|num\.|art\.|int\.)\s*",
    re.IGNORECASE,
)
EN_WORD_RE = re.compile(r"^[A-Za-z]+$")
SPLIT_TRANS_RE = re.compile(r"[;；/]+")
PUNCT_RE = re.compile(r"[\s,，.。;；:：/\\()（）\[\]【】!！?？\-_'\"“”‘’]+")
CSV_HEADERS = ("word", "translation1", "translation2", "translation3", "translation4",
               "part_of_speech", "phonetic", "example", "meaning_hint")
TRANSLATION_ALIASES = {"translation": "translation1", "meaning": "translation1", "中文": "translation1"}
MEANING_HINT_ALIASES = {
    "hint": "meaning_hint",
    "中文大概表示": "meaning_hint",
    "助记": "meaning_hint",
    "形象解释": "meaning_hint",
    "meaning_hint": "meaning_hint",
}
HEADER_ALIASES = dict(TRANSLATION_ALIASES, **MEANING_HINT_ALIASES)


def strip_pos_prefix(text: str):
    """去掉中文释义开头的词性前缀，返回 (纯释义, 词性)。"""
    raw = (text or "").strip()
    match = POS_PREFIX_RE.match(raw)
    if not match:
        return raw, ""
    pos = match.group(1).lower().rstrip(".")
    return raw[match.end():].strip(), pos


def normalize_translation(text: str) -> str:
    """归一化中文释义：去词性前缀、标点与空白，用于同义组判定与中查英匹配。"""
    clean, _ = strip_pos_prefix(text)
    return PUNCT_RE.sub("", clean)


def _split_translations(raw: str):
    """将一段释义按 ; / ； / / 拆分为最多 4 条，多余部分并入第 4 条。"""
    parts = [p.strip() for p in SPLIT_TRANS_RE.split(raw or "") if p.strip()]
    if len(parts) > 4:
        parts = parts[:3] + [";".join(parts[3:])]
    return parts


def normalize_word_row(raw: dict):
    """将原始行清洗为规范词条；非法行返回 None。"""
    if not isinstance(raw, dict):
        return None
    word = str(raw.get("word") or "").strip().lower()
    if not word or not EN_WORD_RE.match(word):
        return None

    translations = []
    for key in CSV_HEADERS[1:5] + tuple(TRANSLATION_ALIASES.keys()):
        val = raw.get(key)
        if val is None or val == "":
            continue
        translations.extend(_split_translations(str(val)))
    if not translations:
        return None
    # 去重且最多保留 4 条
    unique = []
    seen = set()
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
    """解析 TXT，返回 (规范词条列表, 总行数, 失败说明列表)。"""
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
    """解析 CSV，返回 (规范词条列表, 总行数, 失败说明列表)。"""
    with open(path, "rb") as fh:
        text = _decode_bytes(fh.read())
    reader = csv.reader(io.StringIO(text))
    all_lines = list(reader)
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
        raw = {}
        for name, idx in col_map.items():
            raw[name] = cols[idx] if idx < len(cols) else ""
        norm = normalize_word_row(raw)
        if norm:
            rows.append(norm)
        else:
            failures.append("第 %d 行：英文单词或中文释义非法" % line_no)
    return rows, total, failures


def _parse_dict_file_fallback(path: str):
    """内置等价解析：按扩展名分发 TXT / CSV，返回规范词条列表。"""
    ext = os.path.splitext(path)[1].lower()
    if ext == ".csv":
        rows, _, _ = _parse_csv_with_diagnostics(path)
    else:
        rows, _, _ = _parse_txt_with_diagnostics(path)
    return rows


def _load_data_parser():
    """动态加载 data/parser.py 中的 parse_dict_file，不可用时返回 None。"""
    if not os.path.isfile(DATA_PARSER_PATH):
        return None
    try:
        spec = importlib.util.spec_from_file_location("word_data_parser", DATA_PARSER_PATH)
        if spec is None or spec.loader is None:
            return None
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        fn = getattr(module, "parse_dict_file", None)
        return fn if callable(fn) else None
    except Exception:
        return None


def parse_dict_file(path: str):
    """解析词典文件，优先复用 data/parser.py，失败时回退内置解析。"""
    loader = _load_data_parser()
    if loader is not None:
        try:
            result = loader(path)
            if isinstance(result, list):
                rows = []
                for item in result:
                    norm = normalize_word_row(item)
                    if norm:
                        rows.append(norm)
                return rows
        except Exception:
            pass
    return _parse_dict_file_fallback(path)


def parse_dict_file_with_diagnostics(path: str):
    """返回 (规范词条, 总行数, 失败说明前 20 条)，供导入日志使用。"""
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
                # 总行数按实际文件非空行统计
                with open(path, "rb") as fh:
                    text = _decode_bytes(fh.read())
                total = sum(1 for line in text.splitlines() if line.strip() and not line.strip().startswith("#"))
                return rows, max(total, len(result)), failures[:20]
        except Exception:
            pass
    if ext == ".csv":
        return _parse_csv_with_diagnostics(path)
    return _parse_txt_with_diagnostics(path)


def upsert_words(db, wordbooks_id: int, rows: list, in_transaction: bool = False):
    """批量写入词条：(wordbooks_id, word) 重复时覆盖更新。返回成功条数。

    in_transaction=True 时复用调用方既有事务（不再开启嵌套事务/保存点），
    供 import_dictionary 将词条、wordbooks.source_file 与 import_logs 合并为单事务。
    """
    sql = """
        INSERT INTO words (
            wordbooks_id, word, part_of_speech, phonetic, example,
            meaning_hint, difficulty_level, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, datetime('now','localtime'))
        ON CONFLICT(wordbooks_id, word) DO UPDATE SET
            part_of_speech = excluded.part_of_speech,
            phonetic = excluded.phonetic,
            example = excluded.example,
            meaning_hint = excluded.meaning_hint,
            difficulty_level = excluded.difficulty_level,
            updated_at = excluded.updated_at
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
            trans = [str(row.get("translation%d" % i) or "").strip() for i in range(1, 5)]
            trans = [t for t in trans if t]
        trans_by_word[row["word"]] = trans
    if not params:
        return 0

    def _write():
        db.executemany(sql, params)
        id_map = {
            r["word"]: r["id"]
            for r in db.fetchall(
                "SELECT id, word FROM words WHERE wordbooks_id = ? AND is_deleted = 0", (wordbooks_id,)
            )
        }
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

    if in_transaction:
        _write()
    else:
        with db.transaction():
            _write()
    return len(params)
