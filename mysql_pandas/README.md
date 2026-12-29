# 《我爱背单词》MySQL + Pandas 可运行脚本（v4）

满足课程设计任务对 **MySQL 数据库设计** 与 **Pandas 数据处理** 的要求；与 SQLite 方案在表结构、清洗规则、统计口径、软删除审计与索引策略上保持一致，可独立运行或作为对照实现。

## 文件清单

| 文件 | 作用 |
| --- | --- |
| `schema_mysql.sql` | MySQL 5.7+ 建库与 11 张业务表 DDL、软删除审计列、高频复合索引、外键、3 个统计一致性触发器、公共词本初始化 |
| `pandas_clean.py` | Pandas 读取 TXT（6 段）/ CSV（9 列）并清洗归一化，输出标准 9 列 DataFrame 与 `translations` 原子义项列表 |
| `import_to_mysql.py` | 调用 `pandas_clean` 后经 pymysql 单事务批量 upsert，按 `seq` 软删除旧义项并复用现存行，写 `import_logs` |
| `sample_dict_fixed.txt` / `sample_dict_fixed.csv` | 严格符合各自规范、内容一一对应的修正样例 |
| `requirements.txt` | 第三方依赖声明 |

## 快速开始

```bash
pip install -r requirements.txt

# 1. 仅清洗校验（无需 MySQL）
python pandas_clean.py --input sample_dict_fixed.csv --out-csv cleaned.csv
python import_to_mysql.py --input sample_dict_fixed.csv sample_dict_fixed.txt --dry-run

# 2. 初始化表结构并导入示例词表（密码通过环境变量传入，不写入脚本）
set MYSQL_PASSWORD=你的密码
python import_to_mysql.py --init-schema --input sample_dict_fixed.csv sample_dict_fixed.txt --wordbook 公共基础词本

# 3. 导入到个人词本
python import_to_mysql.py --input my_words.csv --wordbook 我的四级词本 --owner 209030235
```

> 若 MySQL 服务端口或账号不同，可用 `--host / --port / --user / --database` 或对应 `MYSQL_*` 环境变量覆盖。
> `--init-schema` 会重建 `iloveword` 库中本方案的 11 张表与 3 个触发器，仅用于初始化/教学演示。

## v4 数据库设计要点

### 1. 词义一范式化

- `words` 表不设固定 4 个 `translation1~4` 槽位，中文释义统一落在 `word_translations(words_id, seq, translation)` 子表，义项数量无上限、无稀疏空列。
- CSV/TXT 源文件仍按指导书 9 列 / 6 段解析，清洗后以 `translations` 列表传给导入脚本；`translation1~4` 仅在导出 CSV 时保留兼容列。

### 2. 统计唯一事实源与触发器

- `study_records` 是学习明细的唯一事实源，`user_word_progress` 与 `study_sessions` 的累计字段由三个触发器维护：
  - `trg_study_records_ai`：新增明细时累加进度与会话统计；
  - `trg_study_records_au`：软删除标记翻转时按未删除明细全量重算进度、会话统计与选项子表删除标记；
  - `trg_study_records_ad`：物理删除时重算并清理孤立进度行。
- 三个触发器只统计 `is_deleted = 0` 的明细，保证软删除后统计自动回退、恢复后自动回补。

### 3. 软删除审计

- 全部 11 张业务表统一带 `is_deleted TINYINT(1) NOT NULL DEFAULT 0` 与 `deleted_at DATETIME NULL`。
- 业务删除一律改写 `UPDATE ... SET is_deleted = 1, deleted_at = NOW()`；恢复时置 `is_deleted = 0, deleted_at = NULL`。
- 唯一键包含 `is_deleted`，例如 `uk_wordbooks_owner_name (users_id, name, is_deleted)`、`ux_words_book_word (wordbooks_id, word, is_deleted)`，保证同一时刻仅一条未删除同名记录，历史删除行可留作审计。
- 每张表建立 `idx_*_deleted (deleted_at)` 审计检索索引，且导入脚本所有查询显式过滤 `is_deleted = 0`。

### 4. 高频场景复合索引

`study_records` 按真实高频查询设计复合索引，全部覆盖 `is_deleted = 0` 过滤条件：

| 索引 | 对应高频场景 |
| --- | --- |
| `idx_records_user_date (users_id, study_date, is_deleted)` | 按日期查看「今天记忆了哪些单词」 |
| `idx_records_user_book_date (users_id, wordbooks_id, study_date, is_deleted)` | 词本维度按日统计未学/已学 |
| `idx_records_session_user (study_sessions_id, users_id, id)` | 会话逐题明细回放 |
| `idx_records_user_word_id (users_id, words_id, id DESC, is_correct, is_deleted)` | 动态难度取最近答题窗口 |
| `idx_records_user_type_date (users_id, question_type, study_date, words_id, is_deleted)` | 错题本按题型与日期筛选 |
| `idx_records_stats_cover (...)` | 统计报表覆盖索引，避免回表 |

### 5. JSON 选项快照规范化

- `study_records.options_json` / `user_answer_json` / `correct_answer_json` 保留为审计归档文本。
- 高频选项级检索下沉至 `study_record_options` 子表，字段 `(study_records_id, option_key, option_text, is_correct, is_selected, is_deleted, deleted_at)`，通过 `idx_sro_key (option_key, is_correct, is_selected, is_deleted)` 直接索引 JOIN，避免对 TEXT 列做 `JSON_EXTRACT` / `JSON_TABLE` 全表函数扫描。
- MySQL 5.7 不支持 `JSON_TABLE`，由应用写入层在单事务内同步展开选项子表；MySQL 8.0+ 可改用触发器自动展开。

## 与 SQLite 方案的一致性

| 维度 | SQLite 方案 | MySQL 方案 | 一致性保证 |
| --- | --- | --- | --- |
| 表数量与字段 | 完整版 11 张表（`backend/db.py`）；v1 P0 为去掉 `study_plans` 的 10 表子集 | 11 张表（`schema_mysql.sql`） | 字段名、类型语义、主外键、级联策略逐项对应；v1 的 `correct_keys_json` 对应 `correct_answer_json` |
| 词典清洗 | `backend/dictionary.py:normalize_word_row` | `pandas_clean.py:clean_dataframe` | 同样的英文正则、词性前缀提取、释义拆分去重、4 槽位兼容导出、`meaning_hint` 别名、字母数难度定级 |
| 导入去重 | `UNIQUE(wordbooks_id, word)` + `ON CONFLICT DO UPDATE` | 同唯一键 + `ON DUPLICATE KEY UPDATE` | 同词本内按单词覆盖更新，保留后出现行 |
| 义项更新 | 按 `seq` 软删除旧义项并复用现存行 | 同逻辑 | 重复导入不产生重复义项、保留审计痕迹 |
| 导入反馈 | `total_rows / success_rows / failed_rows / status / error_detail` | 同字段写入 `import_logs` | 口径一致，失败行摘要最多 20 条 |
| 统计日期口径 | `study_records.study_date TEXT ('YYYY-MM-DD')` | `study_records.study_date DATE ('YYYY-MM-DD')` | 按 `DATE_FORMAT(study_date,'%Y-%m-%d')` 聚合与 SQLite `substr(study_date,1,10)` 等价 |
| 正确率 | `correct_count / total_attempts`，空为 0.0 | 同公式 | `ROUND(SUM(is_correct)/COUNT(*), 4)`，空结果返回 0.0 |
| 学习时长 | `ROUND(SUM(duration_ms)/60000, 1)` | 同公式 | `ROUND(SUM(duration_ms)/60000, 1)` 分钟 |
| 复习间隔 | `[1, 3, 7, 14, 30, 60]` 天 | 同常量 | 业务层统一维护，存储层仅保存 `review_step` 与 `next_review_date` |

### MySQL 5.7 与 SQLite 的受控差异

1. **CHECK 约束**：MySQL 5.7 解析但忽略 `CHECK`，1~5 难度、1~4 题型、枚举状态等由业务层校验（与 SQLite 方案一致）。
2. **部分唯一索引**：SQLite 使用 `CREATE UNIQUE INDEX ... WHERE is_deleted = 0`；MySQL 5.7 不支持部分索引，改用唯一键末列加入 `is_deleted` 与生成列 `public_name VARCHAR(120) GENERATED ALWAYS AS (IF(is_system=1 AND is_deleted=0, name, NULL)) STORED`，语义等价。
3. **时间与默认值**：SQLite 的 `datetime('now','localtime')` 对应 MySQL 的 `DEFAULT CURRENT_TIMESTAMP` / `ON UPDATE CURRENT_TIMESTAMP`；`last_login_at`、`next_review_date`、`ended_at` 允许 `NULL`。
4. **日期字段类型**：SQLite 以 `TEXT` 存 `YYYY-MM-DD`，MySQL 用 `DATE`；业务层统一格式化为 `YYYY-MM-DD` 字符串传递。
5. **JSON 展开**：SQLite 用 `AFTER INSERT` 触发器 + `json_each` 自动展开 `study_record_options`；MySQL 5.7 无 `JSON_TABLE`，由应用写入层在导入/答题事务内同步展开，MySQL 8.0+ 可迁移至触发器。

## v4 主键与外键命名统一

**v4 主键与外键命名规范（表.字段 → 表名_主键名）**：主键统一为 `id`（`auth_sessions` 为自然主键 `token`，唯一键 `username` 标 `UK`）；所有外键列统一按「引用表名_引用主键名」命名，与「表.字段」一一对应：`users.id → users_id`、`wordbooks.id → wordbooks_id`、`words.id → words_id`、`study_sessions.id → study_sessions_id`、`study_records.id → study_records_id`、`study_plans.id → study_plans_id`。旧库打开时自动执行 v3→v4 无损迁移：重建表并保留全部数据、同步更新外键定义、重建全部索引与触发器，数据行数与统计口径不变。
