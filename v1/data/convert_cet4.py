# -*- coding: utf-8 -*-
"""将外部四级词库 JSON 转换为《我爱背单词》9 列 CSV 并写入 SQLite。

源格式：[{"word": "cat", "pos": "n.", "zh": "猫，猫科动物"}, ...]
目标字段：word, translation1~4, part_of_speech, phonetic, example,
          meaning_hint, difficulty_level

字段补齐规则（源库缺音标/例句/助记）：
- pos 去尾点 -> part_of_speech
- zh 按分号拆为最多 4 条释义，超出部分并入 translation4
- meaning_hint 取首个义项的首个逗号片段，作为「大概表示」
- phonetic / example 留空，difficulty_level 默认 1

用法：
    python v1/data/convert_cet4.py --source "D:/Learn English/app/data/words.json" --db "v1/backend/v1.db"
"""

import argparse
import csv
import json
import os
import re
import sqlite3
import sys
from pathlib import Path

CSV_HEADER = [
    "word", "translation1", "translation2", "translation3", "translation4",
    "part_of_speech", "phonetic", "example", "meaning_hint",
]
BOOK_NAME = "四级词汇"
BOOK_DESC = "CET-4 四级词汇（源自 words.json，6293 词）"
SOURCE_FILE = "words.json"

# 源 JSON 中 17 条中文释义为空，按基础词义补齐，保证释义与大概表示不缺失
FALLBACK_ZH = {
    "giraffe": "长颈鹿",
    "zebra": "斑马",
    "octopus": "章鱼",
    "watermelon": "西瓜",
    "strawberry": "草莓",
    "mango": "芒果",
    "pineapple": "菠萝",
    "icecream": "冰淇淋",
    "clock": "时钟，钟",
    "parents": "父母，双亲",
    "math": "数学",
    "unlucky": "不幸的，倒霉的",
    "slowly": "缓慢地，慢慢地",
    "quickly": "迅速地，快地",
    "carefully": "仔细地，小心地",
    "sadly": "悲伤地，遗憾地",
    "quietly": "安静地，轻轻地",
}


def clean_text(text: str) -> str:
    return re.sub(r"\s+", " ", str(text or "")).strip()


def split_translations(zh: str) -> list[str]:
    parts = [clean_text(p) for p in re.split(r"[；;]", zh or "")]
    parts = [p for p in parts if p]
    if not parts:
        return [""] * 4
    if len(parts) > 4:
        parts = parts[:3] + ["；".join(parts[3:])]
    return (parts + [""] * 4)[:4]


def build_hint(zh: str) -> str:
    first = clean_text(re.split(r"[；;]", zh or "")[0])
    first = re.sub(r"<[^>]*>", "", first)
    first = re.sub(r"[（(][^）)]*[）)]", "", first)
    first = clean_text(re.split(r"[，,]", first)[0])
    return first[:80]


def convert(rows: list[dict]) -> list[dict]:
    result = []
    seen = set()
    for item in rows:
        word = clean_text(item.get("word", ""))
        if not word or word.lower() in seen:
            continue
        seen.add(word.lower())
        pos = clean_text(item.get("pos", "")).rstrip(".")
        zh = clean_text(item.get("zh", "")) or FALLBACK_ZH.get(word.lower(), "")
        t1, t2, t3, t4 = split_translations(zh)
        result.append({
            "word": word,
            "translation1": t1,
            "translation2": t2,
            "translation3": t3,
            "translation4": t4,
            "part_of_speech": pos,
            "phonetic": "",
            "example": "",
            "meaning_hint": build_hint(zh) or t1[:80],
            "difficulty_level": 1,
        })
    return result


def write_csv(rows: list[dict], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=CSV_HEADER, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)


def write_db(rows: list[dict], db_path: Path) -> int:
    conn = sqlite3.connect(str(db_path))
    conn.execute("PRAGMA foreign_keys = ON")
    try:
        with conn:
            book = conn.execute(
                "SELECT id FROM wordbooks WHERE name = ? AND is_system = 1",
                (BOOK_NAME,),
            ).fetchone()
            if book:
                book_id = book[0]
                conn.execute("DELETE FROM words WHERE wordbook_id = ?", (book_id,))
                conn.execute(
                    "UPDATE wordbooks SET description = ?, source_file = ? WHERE id = ?",
                    (BOOK_DESC, SOURCE_FILE, book_id),
                )
            else:
                cur = conn.execute(
                    "INSERT INTO wordbooks (name, owner_user_id, is_system, description, source_file) "
                    "VALUES (?, NULL, 1, ?, ?)",
                    (BOOK_NAME, BOOK_DESC, SOURCE_FILE),
                )
                book_id = cur.lastrowid
            conn.executemany(
                "INSERT INTO words (wordbook_id, word, translation1, translation2, translation3, "
                "translation4, part_of_speech, phonetic, example, meaning_hint, difficulty_level) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                [
                    (
                        book_id, r["word"], r["translation1"], r["translation2"],
                        r["translation3"], r["translation4"], r["part_of_speech"],
                        r["phonetic"], r["example"], r["meaning_hint"], r["difficulty_level"],
                    )
                    for r in rows
                ],
            )
        count = conn.execute("SELECT COUNT(*) FROM words WHERE wordbook_id = ?", (book_id,)).fetchone()[0]
        return count
    finally:
        conn.close()


def main() -> int:
    parser = argparse.ArgumentParser(description="四级词库 JSON -> CSV / SQLite")
    parser.add_argument("--source", required=True, help="源 words.json 路径")
    parser.add_argument("--csv", default="", help="输出 CSV 路径（可选）")
    parser.add_argument("--db", default="", help="目标 SQLite 数据库路径（可选）")
    args = parser.parse_args()

    with open(args.source, encoding="utf-8") as f:
        raw = json.load(f)
    rows = convert(raw)
    print(f"源记录={len(raw)} 去重后={len(rows)}")
    print("示例:", json.dumps(rows[:2], ensure_ascii=False))

    if args.csv:
        write_csv(rows, Path(args.csv))
        print(f"CSV 已写入: {args.csv}")
    if args.db:
        db_path = Path(args.db)
        if not db_path.is_file():
            print(f"数据库不存在: {db_path}", file=sys.stderr)
            return 1
        count = write_db(rows, db_path)
        print(f"入库完成: {db_path} / 词本「{BOOK_NAME}」 / {count} 词")
    return 0


if __name__ == "__main__":
    sys.exit(main())
