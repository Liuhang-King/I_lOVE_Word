# -*- coding: utf-8 -*-
"""《我爱背单词》Pandas + MySQL 词典导入脚本（v4 可运行版）。

流程：Pandas 读取 TXT/CSV -> 清洗归一化 -> pymysql 单事务批量 upsert -> 写 import_logs。
与 SQLite 方案共用同一套清洗口径与 v3 软删除/词义一范式化口径，可直接替代 M1 导入模块的落库层：
  - words / word_translations 采用软删除旧义项并按 seq 复用，保留审计痕迹；
  - 所有业务查询过滤 is_deleted = 0；
  - schema_mysql.sql 与 SQLite 完整版 11 表逐字段对齐（含 study_record_options 与复合索引）。

依赖：pip install -r requirements.txt
运行示例：
  # 1) 仅清洗校验（不需要 MySQL 服务）
  python import_to_mysql.py --input sample_dict_fixed.csv --dry-run

  # 2) 初始化 MySQL 表结构并导入示例词表
  set MYSQL_PASSWORD=你的密码
  python import_to_mysql.py --init-schema --input sample_dict_fixed.txt --wordbook 公共基础词本

  # 3) 导入多个文件到指定个人词本
  python import_to_mysql.py --input a.csv b.txt --wordbook 我的四级词本 --owner 209030235
"""

from __future__ import annotations

import argparse
import json
import os
from datetime import datetime
from pathlib import Path

import pymysql

from pandas_clean import clean_file

BASE_DIR = Path(__file__).resolve().parent
SCHEMA_FILE = BASE_DIR / "schema_mysql.sql"


def parse_mysql_statements(sql_text: str) -> list[str]:
    """按 DELIMITER 指令切分 MySQL DDL（支持 ; 与 $$ 两种结束符），忽略 -- 注释行。"""
    statements: list[str] = []
    buffer: list[str] = []
    delimiter = ";"
    for raw_line in sql_text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if line.upper().startswith("DELIMITER "):
            delimiter = line.split(None, 1)[1].strip()
            continue
        if line.startswith("--"):
            continue
        buffer.append(raw_line)
        if raw_line.rstrip().endswith(delimiter):
            stmt = "\n".join(buffer).rstrip()
            if stmt.endswith(delimiter):
                stmt = stmt[: -len(delimiter)].strip()
            if stmt:
                statements.append(stmt)
            buffer = []
    tail = "\n".join(buffer).strip()
    if tail:
        statements.append(tail)
    return statements


def init_schema(conn: pymysql.connections.Connection) -> None:
    """执行 schema_mysql.sql 建库、建表与触发器。"""
    statements = parse_mysql_statements(SCHEMA_FILE.read_text(encoding="utf-8"))
    with conn.cursor() as cur:
        for stmt in statements:
            cur.execute(stmt)
    conn.commit()
    print("MySQL schema initialized: %d statements" % len(statements))


def get_or_create_wordbook(
    conn: pymysql.connections.Connection, name: str, owner_username: str | None
) -> int:
    """按与 SQLite 一致的 v3 软删除规则获取或创建词本，返回 wordbooks_id。"""
    with conn.cursor() as cur:
        if owner_username is None:
            cur.execute(
                "SELECT id FROM wordbooks WHERE is_system = 1 AND name = %s AND is_deleted = 0",
                (name,),
            )
            row = cur.fetchone()
            if row:
                return int(row[0])
            cur.execute(
                "INSERT INTO wordbooks (name, users_id, is_system, description) "
                "VALUES (%s, NULL, 1, %s)",
                (name, "系统预置的共享基础词表，所有登录用户可用"),
            )
            return int(cur.lastrowid)

        cur.execute(
            "SELECT id FROM users WHERE username = %s AND is_deleted = 0", (owner_username,)
        )
        user = cur.fetchone()
        if not user:
            raise ValueError("用户不存在：%s（请先注册）" % owner_username)
        users_id = int(user[0])
        cur.execute(
            "SELECT id FROM wordbooks WHERE users_id = %s AND name = %s AND is_deleted = 0",
            (users_id, name),
        )
        row = cur.fetchone()
        if row:
            return int(row[0])
        cur.execute(
            "INSERT INTO wordbooks (name, users_id, is_system, description) "
            "VALUES (%s, %s, 0, %s)",
            (name, users_id, "由 Pandas 导入脚本创建的个人词本"),
        )
        return int(cur.lastrowid)


def get_import_operator_id(conn: pymysql.connections.Connection, owner_username: str | None) -> int:
    """import_logs.users_id 非空；个人词本取属主，公共词本取当前首个有效用户。"""
    with conn.cursor() as cur:
        if owner_username:
            cur.execute(
                "SELECT id FROM users WHERE username = %s AND is_deleted = 0", (owner_username,)
            )
        else:
            cur.execute("SELECT id FROM users WHERE is_deleted = 0 ORDER BY id LIMIT 1")
        row = cur.fetchone()
    if not row:
        raise ValueError("导入公共词本需要至少存在一个有效用户，请先注册或指定 --owner")
    return int(row[0])


UPSERT_WORD_SQL = """
INSERT INTO words (
  wordbooks_id, word, part_of_speech, phonetic, example, meaning_hint, difficulty_level
) VALUES (%s, %s, %s, %s, %s, %s, %s)
ON DUPLICATE KEY UPDATE
  part_of_speech = VALUES(part_of_speech),
  phonetic = VALUES(phonetic),
  example = VALUES(example),
  meaning_hint = VALUES(meaning_hint),
  difficulty_level = VALUES(difficulty_level),
  is_deleted = 0,
  deleted_at = NULL,
  updated_at = CURRENT_TIMESTAMP
"""


def upsert_translations(
    cur: pymysql.cursors.Cursor, words_id: int, translations: list[str]
) -> None:
    """软删除旧义项并按 seq 复用现存行，与 backend/dictionary.py 口径一致。"""
    cur.execute(
        "SELECT id, seq FROM word_translations WHERE words_id = %s AND is_deleted = 0",
        (words_id,),
    )
    existing = {int(seq): int(tid) for tid, seq in cur.fetchall()}
    cur.execute(
        "UPDATE word_translations SET is_deleted = 1, deleted_at = NOW() "
        "WHERE words_id = %s AND is_deleted = 0",
        (words_id,),
    )
    for seq, text in enumerate(translations, start=1):
        if seq in existing:
            cur.execute(
                "UPDATE word_translations SET translation = %s, is_deleted = 0, deleted_at = NULL "
                "WHERE id = %s",
                (text, existing[seq]),
            )
        else:
            cur.execute(
                "INSERT INTO word_translations (words_id, seq, translation) VALUES (%s, %s, %s)",
                (words_id, seq, text),
            )


def import_cleaned_words(
    conn: pymysql.connections.Connection,
    clean_df,
    fail_df,
    summary: dict,
    wordbooks_id: int,
    users_id: int,
) -> dict:
    """单事务写入词条、义项与导入日志，返回 import_logs 口径的结果字典。"""
    sql_values = [
        (
            wordbooks_id,
            r["word"],
            r["part_of_speech"],
            r["phonetic"],
            r["example"],
            r["meaning_hint"],
            int(r["difficulty_level"]),
        )
        for r in clean_df.to_dict("records")
    ]
    error_lines = "; ".join(
        "第 %d 行：%s" % (int(r["source_line"]), r["reason"])
        for r in fail_df.head(20).to_dict("records")
    )
    status = summary["status"]
    try:
        with conn.cursor() as cur:
            if sql_values:
                cur.executemany(UPSERT_WORD_SQL, sql_values)
                cur.execute(
                    "SELECT id, word FROM words WHERE wordbooks_id = %s AND is_deleted = 0",
                    (wordbooks_id,),
                )
                id_map = {w: wid for wid, w in cur.fetchall()}
                for r in clean_df.to_dict("records"):
                    words_id = id_map.get(r["word"])
                    if words_id is not None:
                        upsert_translations(cur, int(words_id), r.get("translations") or [])
            cur.execute(
                """
                INSERT INTO import_logs (
                  users_id, wordbooks_id, file_name, file_format, total_rows,
                  success_rows, failed_rows, status, error_detail
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                """,
                (
                    users_id,
                    wordbooks_id,
                    summary["file"],
                    summary["format"],
                    summary["total_rows"],
                    summary["success_rows"],
                    summary["failed_rows"],
                    status,
                    error_lines,
                ),
            )
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    result = dict(summary)
    result["wordbooks_id"] = wordbooks_id
    result["imported_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description="Pandas 清洗 + MySQL 导入《我爱背单词》词典（v4）")
    parser.add_argument("--input", nargs="+", required=True, help="一个或多个 TXT/CSV 文件路径")
    parser.add_argument("--format", choices=("txt", "csv"), default=None, help="强制指定格式")
    parser.add_argument("--wordbook", default="公共基础词本", help="目标词本名称")
    parser.add_argument("--owner", default=None, help="个人词本所属用户名；缺省表示公共词本")
    parser.add_argument("--host", default=os.environ.get("MYSQL_HOST", "127.0.0.1"))
    parser.add_argument("--port", type=int, default=int(os.environ.get("MYSQL_PORT", "3306")))
    parser.add_argument("--user", default=os.environ.get("MYSQL_USER", "root"))
    parser.add_argument("--password", default=os.environ.get("MYSQL_PASSWORD", ""))
    parser.add_argument("--database", default=os.environ.get("MYSQL_DATABASE", "iloveword"))
    parser.add_argument("--init-schema", action="store_true", help="导入前先执行 schema_mysql.sql")
    parser.add_argument("--dry-run", action="store_true", help="仅 Pandas 清洗校验，不连接 MySQL")
    args = parser.parse_args()

    cleaned = []
    for path in args.input:
        df, fail_df, summary = clean_file(path, args.format)
        cleaned.append((df, fail_df, summary))
        print("[清洗] " + json.dumps(summary, ensure_ascii=False))

    if args.dry_run:
        print("dry-run 完成，未写入 MySQL。")
        return

    conn = pymysql.connect(
        host=args.host,
        port=args.port,
        user=args.user,
        password=args.password,
        database=args.database,
        charset="utf8mb4",
        autocommit=False,
    )
    try:
        if args.init_schema:
            init_schema(conn)
        wordbooks_id = get_or_create_wordbook(conn, args.wordbook, args.owner)
        users_id = get_import_operator_id(conn, args.owner)
        for df, fail_df, summary in cleaned:
            result = import_cleaned_words(conn, df, fail_df, summary, wordbooks_id, users_id)
            print("[入库] " + json.dumps(result, ensure_ascii=False))
    finally:
        conn.close()


if __name__ == "__main__":
    main()
