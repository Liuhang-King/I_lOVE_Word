# -*- coding: utf-8 -*-
"""《我爱背单词》Pandas 词典读取与清洗模块（v3，M1 导入模块的 MySQL 方案实现）。

与 SQLite 方案 backend/dictionary.py 使用同一套清洗口径：
  - word 仅允许 ASCII 字母，strip().lower()
  - 释义按 ; / ； / / 拆分、去重；入库按 seq 软删除旧义项后写入 word_translations 子表，
    表结构对义项数量无上限；导出 CSV 仍保留 translation1~4 兼容列以对齐指导书格式
  - 业务表统一带 is_deleted / deleted_at 软删除审计列，查询仅取 is_deleted = 0
  - 词性前缀（n./v./adj. 等）提取到 part_of_speech
  - CSV 第 9 列 / TXT 第 6 段读取 meaning_hint（中文大概表示/形象助记）
  - 初始难度按字母数定级：<=4 -> 1, 5~6 -> 2, 7~8 -> 3, 9~10 -> 4, >=11 -> 5

依赖：pandas>=2.0
用法：
  python pandas_clean.py --input sample_dict_fixed.csv --out-csv cleaned.csv
  python pandas_clean.py --input sample_dict_fixed.txt --format txt --summary-json summary.json
"""

from __future__ import annotations

import argparse
import json
import re
from pathlib import Path

import pandas as pd

CSV_HEADERS = (
    "word", "translation1", "translation2", "translation3", "translation4",
    "part_of_speech", "phonetic", "example", "meaning_hint",
)
TXT_HEADERS = (
    "word", "translation1", "part_of_speech", "phonetic", "example", "meaning_hint",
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
POS_PREFIX_RE = re.compile(
    r"^\s*(n\.|v\.|vt\.|vi\.|adj\.|adv\.|prep\.|conj\.|pron\.|num\.|art\.|int\.)\s*",
    re.IGNORECASE,
)
EN_WORD_RE = re.compile(r"^[A-Za-z]+$")
SPLIT_TRANS_RE = re.compile(r"[;；/]+")
PUNCT_RE = re.compile(r"[\s,，.。;；:：/\\()（）\[\]【】!！?？\-_'\"“”‘’]+")
DIFFICULTY_LETTER_MAX = {1: 4, 2: 6, 3: 8, 4: 10, 5: 999}


def decode_text(path: str | Path) -> str:
    """按 UTF-8-BOM -> UTF-8 -> GB18030 顺序解码，兼容指导书与现有实现。"""
    data = Path(path).read_bytes()
    for enc in ("utf-8-sig", "utf-8", "gb18030"):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", errors="replace")


def strip_pos_prefix(text: str) -> tuple[str, str]:
    """去掉中文释义开头的词性前缀，返回 (纯释义, 词性)。"""
    raw = (text or "").strip()
    match = POS_PREFIX_RE.match(raw)
    if not match:
        return raw, ""
    return raw[match.end():].strip(), match.group(1).lower().rstrip(".")


def normalize_translation(text: str) -> str:
    """归一化中文释义，用于同义组判定与中查英匹配（与 SQLite 方案一致）。"""
    clean, _ = strip_pos_prefix(text)
    return PUNCT_RE.sub("", clean)


def calc_initial_difficulty(word: str) -> int:
    """按英文字母数计算初始难度等级 1~5。"""
    length = len("".join(ch for ch in (word or "") if ch.isalpha()))
    for level in range(1, 6):
        if length <= DIFFICULTY_LETTER_MAX[level]:
            return level
    return 5


def _split_translations(raw: str) -> list[str]:
    parts = [p.strip() for p in SPLIT_TRANS_RE.split(raw or "") if p.strip()]
    if len(parts) > 4:
        parts = parts[:3] + [";".join(parts[3:])]
    return parts


def read_csv_df(path: str | Path) -> pd.DataFrame:
    """用 pandas 读取 CSV，自动识别表头别名；无表头按固定 9 列顺序解析。"""
    text = decode_text(path)
    # 用 csv 模块处理引号转义后再交给 DataFrame，保持与 RFC 4180 一致
    import csv
    import io

    rows = list(csv.reader(io.StringIO(text)))
    if not rows:
        return pd.DataFrame(columns=list(CSV_HEADERS) + ["source_line"])
    first = [str(c).strip() for c in rows[0]]
    normalized = [HEADER_ALIASES.get(c.lower(), c.lower()) for c in first]
    has_header = "word" in normalized and any(
        c in normalized for c in ("translation1", "translation", "meaning", "中文")
    )
    if has_header:
        col_map = {name: idx for idx, name in enumerate(normalized) if name in CSV_HEADERS}
        data_rows = rows[1:]
        start_line = 2
    else:
        col_map = {name: idx for idx, name in enumerate(CSV_HEADERS)}
        data_rows = rows
        start_line = 1

    records = []
    for offset, cols in enumerate(data_rows):
        if not any(str(c).strip() for c in cols):
            continue
        record = {"source_line": start_line + offset}
        for name in CSV_HEADERS:
            idx = col_map.get(name)
            record[name] = str(cols[idx]).strip() if idx is not None and idx < len(cols) else ""
        records.append(record)
    return pd.DataFrame(records, columns=list(CSV_HEADERS) + ["source_line"])


def read_txt_df(path: str | Path) -> pd.DataFrame:
    """用 pandas 构造 TXT 词条 DataFrame；分隔符优先级 \\t > , > = > :。"""
    text = decode_text(path)
    records = []
    for line_no, line in enumerate(text.splitlines(), start=1):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        sep = next((s for s in ("\t", ",", "=", ":") if s in line), "")
        cols = line.split(sep) if sep else [line]
        record = {"source_line": line_no}
        for idx, name in enumerate(TXT_HEADERS):
            record[name] = str(cols[idx]).strip() if idx < len(cols) else ""
        records.append(record)
    return pd.DataFrame(records, columns=list(TXT_HEADERS) + ["source_line"])


def clean_dataframe(raw_df: pd.DataFrame) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Pandas DataFrame 清洗归一化，返回 (合法词条表, 非法行表)。"""
    clean_rows, fail_rows = [], []
    for raw in raw_df.to_dict("records"):
        line_no = int(raw.get("source_line") or 0)
        word = str(raw.get("word") or "").strip().lower()
        if not word or not EN_WORD_RE.match(word):
            fail_rows.append({"source_line": line_no, "word": word, "reason": "英文单词为空或含非法字符"})
            continue

        translations: list[str] = []
        for key in ("translation1", "translation2", "translation3", "translation4"):
            val = raw.get(key)
            if val is not None and str(val).strip():
                translations.extend(_split_translations(str(val)))
        unique, seen = [], set()
        for item in translations:
            norm = normalize_translation(item)
            if norm and norm not in seen:
                seen.add(norm)
                unique.append(item)
        if not unique:
            fail_rows.append({"source_line": line_no, "word": word, "reason": "中文释义为空"})
            continue

        pos = str(raw.get("part_of_speech") or "").strip()
        clean_first, extracted_pos = strip_pos_prefix(unique[0])
        if not pos and extracted_pos:
            pos = extracted_pos
        if clean_first:
            unique[0] = clean_first

        clean_rows.append({
            "word": word,
            "translation1": unique[0],
            "translation2": unique[1] if len(unique) > 1 else "",
            "translation3": unique[2] if len(unique) > 2 else "",
            "translation4": unique[3] if len(unique) > 3 else "",
            "translations": unique,
            "part_of_speech": pos,
            "phonetic": str(raw.get("phonetic") or "").strip(),
            "example": str(raw.get("example") or "").strip(),
            "meaning_hint": str(raw.get("meaning_hint") or "").strip(),
            "difficulty_level": calc_initial_difficulty(word),
            "source_line": line_no,
        })

    clean_df = pd.DataFrame(
        clean_rows,
        columns=list(CSV_HEADERS) + ["translations", "difficulty_level", "source_line"],
    )
    if not clean_df.empty:
        # 词本内按 (wordbooks_id, word) 去重 upsert，保留后出现的一行（与 SQLite 导入覆盖一致）
        clean_df = clean_df.drop_duplicates(subset=["word"], keep="last").reset_index(drop=True)
    fail_df = pd.DataFrame(fail_rows, columns=["source_line", "word", "reason"])
    return clean_df, fail_df


def clean_file(path: str | Path, fmt: str | None = None) -> tuple[pd.DataFrame, pd.DataFrame, dict]:
    """读取并清洗单个词典文件，返回 (clean_df, fail_df, summary)。"""
    suffix = Path(path).suffix.lower().lstrip(".")
    fmt = (fmt or suffix).lower()
    if fmt not in ("txt", "csv"):
        raise ValueError("仅支持 txt / csv 格式，当前为：%s" % fmt)
    raw_df = read_txt_df(path) if fmt == "txt" else read_csv_df(path)
    clean_df, fail_df = clean_dataframe(raw_df)
    summary = {
        "file": Path(path).name,
        "format": fmt,
        "total_rows": int(len(raw_df)),
        "success_rows": int(len(clean_df)),
        "failed_rows": int(len(fail_df)),
        "duplicate_rows": int(len(raw_df) - len(clean_df) - len(fail_df)),
        "status": "success" if len(fail_df) == 0 else ("partial" if len(clean_df) else "failed"),
    }
    return clean_df, fail_df, summary


def main() -> None:
    parser = argparse.ArgumentParser(description="Pandas 读取并清洗 TXT/CSV 词典文件")
    parser.add_argument("--input", required=True, help="词典文件路径（.txt 或 .csv）")
    parser.add_argument("--format", choices=("txt", "csv"), default=None, help="强制指定格式")
    parser.add_argument("--out-csv", default=None, help="输出清洗后的 9 列标准 CSV")
    parser.add_argument("--fail-csv", default=None, help="输出非法行明细 CSV")
    parser.add_argument("--summary-json", default=None, help="输出导入统计 JSON")
    args = parser.parse_args()

    clean_df, fail_df, summary = clean_file(args.input, args.format)
    if args.out_csv:
        clean_df[list(CSV_HEADERS)].to_csv(args.out_csv, index=False, encoding="utf-8-sig")
    if args.fail_csv:
        fail_df.to_csv(args.fail_csv, index=False, encoding="utf-8-sig")
    if args.summary_json:
        Path(args.summary_json).write_text(
            json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8"
        )
    print(json.dumps(summary, ensure_ascii=False))
    if not clean_df.empty:
        print("样例：")
        print(clean_df[["word", "translations", "part_of_speech", "meaning_hint", "difficulty_level"]]
              .head(5).to_string(index=False))


if __name__ == "__main__":
    main()
