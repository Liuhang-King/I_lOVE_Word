"""《我爱背单词》词典文件解析辅助模块（纯 Python 标准库）。

遵循 `docs/00-契约.md` 第 4.1 节与 `docs/02-模块与数据库设计.md` 第 3 节：

- 支持 UTF-8（含 BOM）与 GBK 回退编码；
- TXT：每行一词，分隔符优先级 ``\\t`` > ``,`` > ``=`` > ``:``；
  第 1 列 word，第 2 列中文释义（按 ``;`` / ``；`` / ``/`` 拆到 ``translation1~4``），
  可选第 3~6 列为 ``part_of_speech``、``phonetic``、``example``、``meaning_hint``；
  ``#`` 开头注释行与空行忽略；
- CSV：表头 ``word,translation1,translation2,translation3,translation4,
  part_of_speech,phonetic,example,meaning_hint``；``translation1`` 允许别名
  ``translation`` / ``meaning`` / ``中文``；第 9 列 ``meaning_hint`` 允许别名
  ``hint`` / ``中文大概表示`` / ``助记`` / ``形象解释``；无表头时按列顺序解析；
- 清洗：``word.strip().lower()``；释义前缀形如 ``n.`` / ``v.`` / ``adj.`` /
  ``adv.`` 时提取词性到 ``part_of_speech``（已显式提供词性时不覆盖）；
  英文列为空或非纯字母、释义全空的行判为非法并跳过。

函数签名
--------
``parse_dict_file(path) -> list[dict[str, str]]``

``path`` 可为字符串或 ``pathlib.Path``。返回列表每项均包含 9 个字符串键：
``word``、``translation1``、``translation2``、``translation3``、``translation4``、
``part_of_speech``、``phonetic``、``example``、``meaning_hint``。

异常处理约定
------------
本函数**不向上抛出未处理异常**：文件不存在、不可读、编码无法识别、内容为空、
格式无法解析或没有任何合法词条时返回空列表 ``[]``。调用方（后端导入模块）
可据此返回错误码 ``4001`` 及中文提示 "文件格式或解析错误"，或执行回退解析。
"""

from __future__ import annotations

import csv
import io
import re
from pathlib import Path
from typing import Any

__all__ = ["parse_dict_file", "DICT_FIELDS"]

DICT_FIELDS = (
    "word",
    "translation1",
    "translation2",
    "translation3",
    "translation4",
    "part_of_speech",
    "phonetic",
    "example",
    "meaning_hint",
)

# 英文单词必须为非空的纯 ASCII 字母（契约 4.1）
_WORD_RE = re.compile(r"^[A-Za-z]+$")
# 常见词性前缀，用于从中文释义开头提取词性
_POS_PREFIX_RE = re.compile(
    r"^\s*((?:n|v|vt|vi|adj|adv|prep|conj|pron|num|art|int|aux|modal|abbr)\.)\s*",
    re.IGNORECASE,
)
# 释义分隔符：英文分号、中文分号、斜杠
_MEANING_SPLIT_RE = re.compile(r"[;；/]")
# TXT 分隔符优先级
_TXT_SEPARATORS = ("\t", ",", "=", ":")

# CSV 表头别名（键为规范化后的表头名）
_HEADER_ALIASES = {
    "word": "word",
    "英文": "word",
    "单词": "word",
    "英文单词": "word",
    "translation1": "translation1",
    "translation": "translation1",
    "meaning": "translation1",
    "中文": "translation1",
    "中文释义": "translation1",
    "释义": "translation1",
    "translation2": "translation2",
    "translation3": "translation3",
    "translation4": "translation4",
    "part_of_speech": "part_of_speech",
    "pos": "part_of_speech",
    "词性": "part_of_speech",
    "phonetic": "phonetic",
    "音标": "phonetic",
    "example": "example",
    "例句": "example",
    "meaning_hint": "meaning_hint",
    "hint": "meaning_hint",
    "中文大概表示": "meaning_hint",
    "助记": "meaning_hint",
    "形象解释": "meaning_hint",
}


def _read_text(path: Any) -> str | None:
    """按 UTF-8(BOM) -> GBK -> GB18030 顺序读取文本，失败返回 None。"""
    try:
        raw = Path(path).read_bytes()
    except (OSError, TypeError, ValueError):
        return None
    for encoding in ("utf-8-sig", "gbk", "gb18030"):
        try:
            return raw.decode(encoding)
        except UnicodeDecodeError:
            continue
    return None


def _clean(value: Any) -> str:
    """单元格清洗：去首尾空白与 BOM。"""
    if value is None:
        return ""
    return str(value).replace("\ufeff", "").strip()


def _split_meanings(*values: Any) -> list[str]:
    """把若干释义单元格按 ; / ； / / 拆分并压平，最多返回 4 条非空释义。"""
    result: list[str] = []
    for value in values:
        text = _clean(value)
        if not text:
            continue
        for piece in _MEANING_SPLIT_RE.split(text):
            piece = piece.strip()
            if piece:
                result.append(piece)
                if len(result) >= 4:
                    return result
    return result


def _extract_pos(meanings: list[str]) -> str:
    """从释义前缀（如 ``n.`` / ``adj.``）提取词性缩写，未匹配返回空串。"""
    if not meanings:
        return ""
    match = _POS_PREFIX_RE.match(meanings[0])
    return match.group(1)[:-1].lower() if match else ""


def _build_entry(
    word_raw: Any,
    meanings: list[str],
    pos: str = "",
    phonetic: str = "",
    example: str = "",
    meaning_hint: str = "",
) -> dict[str, str] | None:
    """清洗并校验一行词条，非法行返回 None。"""
    word = _clean(word_raw).lower()
    if not word or not _WORD_RE.match(word):
        return None
    meanings = [m for m in meanings if m]
    if not meanings:
        return None
    entry = {field: "" for field in DICT_FIELDS}
    entry["word"] = word
    for idx, meaning in enumerate(meanings[:4], start=1):
        entry[f"translation{idx}"] = meaning
    entry["part_of_speech"] = _clean(pos) or _extract_pos(meanings)
    entry["phonetic"] = _clean(phonetic)
    entry["example"] = _clean(example)
    entry["meaning_hint"] = _clean(meaning_hint)
    return entry


def _detect_header(row: list[str]) -> dict[str, int] | None:
    """识别 CSV 表头并返回 {规范字段名: 列索引}；不是表头返回 None。"""
    mapping: dict[str, int] = {}
    for index, cell in enumerate(row):
        key = _HEADER_ALIASES.get(_clean(cell).lower())
        if key and key not in mapping:
            mapping[key] = index
    if "word" in mapping and "translation1" in mapping:
        return mapping
    return None


def _parse_csv(text: str) -> list[dict[str, str]]:
    """解析 CSV 内容：有表头按别名映射，无表头按固定列顺序解析。"""
    try:
        rows = list(csv.reader(io.StringIO(text, newline="")))
    except csv.Error:
        return []

    entries: list[dict[str, str]] = []
    column_map: dict[str, int] | None = None
    for row in rows:
        if not row:
            continue
        first = _clean(row[0])
        if not first or first.startswith("#"):
            continue
        if column_map is None:
            detected = _detect_header(row)
            if detected is not None:
                column_map = detected
                continue
            column_map = {field: idx for idx, field in enumerate(DICT_FIELDS)}
        if "word" not in column_map or "translation1" not in column_map:
            continue

        def cell(field: str) -> str:
            idx = column_map.get(field, -1)  # type: ignore[union-attr]
            return row[idx] if 0 <= idx < len(row) else ""

        meanings = _split_meanings(
            cell("translation1"),
            cell("translation2"),
            cell("translation3"),
            cell("translation4"),
        )
        entry = _build_entry(
            cell("word"),
            meanings,
            pos=cell("part_of_speech"),
            phonetic=cell("phonetic"),
            example=cell("example"),
            meaning_hint=cell("meaning_hint"),
        )
        if entry is not None:
            entries.append(entry)
    return entries


def _parse_txt(text: str) -> list[dict[str, str]]:
    """解析 TXT 内容：按分隔符优先级切分，忽略注释行与空行。"""
    entries: list[dict[str, str]] = []
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        separator = next((sep for sep in _TXT_SEPARATORS if sep in line), None)
        parts = line.split(separator, 5) if separator else [line]
        word = parts[0] if len(parts) > 0 else ""
        meanings = _split_meanings(parts[1]) if len(parts) > 1 else []
        pos = parts[2] if len(parts) > 2 else ""
        phonetic = parts[3] if len(parts) > 3 else ""
        example = parts[4] if len(parts) > 4 else ""
        meaning_hint = parts[5] if len(parts) > 5 else ""
        entry = _build_entry(
            word,
            meanings,
            pos=pos,
            phonetic=phonetic,
            example=example,
            meaning_hint=meaning_hint,
        )
        if entry is not None:
            entries.append(entry)
    return entries


def _looks_like_csv(path: Path, text: str) -> bool:
    """根据扩展名与首行内容判断文件类型。"""
    ext = path.suffix.lower()
    if ext == ".csv":
        return True
    if ext == ".txt":
        return False
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if "\t" in line:
            return False
        if _detect_header(next(csv.reader([line]))) is not None:
            return True
        return "," in line and ":" not in line and "=" not in line
    return False


def parse_dict_file(path: Any) -> list[dict[str, str]]:
    """解析词典 TXT/CSV 文件并返回标准化词条列表。

    参数
    ----
    path : str | pathlib.Path
        词典文件路径（.txt 或 .csv）。

    返回
    ----
    list[dict[str, str]]
        每项包含 ``word``、``translation1``~``translation4``、
        ``part_of_speech``、``phonetic``、``example``、``meaning_hint``
        共 9 个字符串字段。
        非法行自动跳过；无合法词条或文件不可读时返回 ``[]``，不抛异常。
    """
    try:
        text = _read_text(path)
        if not text or not text.strip():
            return []
        file_path = Path(path)
        entries = _parse_csv(text) if _looks_like_csv(file_path, text) else _parse_txt(text)
        return entries
    except Exception:
        return []
