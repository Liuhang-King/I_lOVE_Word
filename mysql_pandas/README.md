# 《我爱背单词》MySQL + Pandas 可运行脚本

满足课程设计任务对 **MySQL 数据库设计** 与 **Pandas 数据处理** 的要求；与现有 SQLite 方案在表结构、清洗规则、统计口径上保持一致，可独立运行或作为对照实现。

## 文件清单

| 文件 | 作用 |
| --- | --- |
| `schema_mysql.sql` | MySQL 5.7+ 建库与 9 张业务表 DDL、索引与外键、公共词本初始化 |
| `pandas_clean.py` | Pandas 读取 TXT（6 段）/ CSV（9 列）并清洗归一化，输出标准 9 列 DataFrame |
| `import_to_mysql.py` | 调用 `pandas_clean` 后经 pymysql 单事务批量 upsert，并写入 `import_logs` |
| `sample_dict_fixed.txt` / `sample_dict_fixed.csv` | 严格符合各自规范、内容一一对应的修正样例 |
| `requirements.txt` | 第三方依赖声明 |

## 快速开始

```bash
pip install -r requirements.txt

# 1. 仅清洗校验（无需 MySQL）
python pandas_clean.py --input sample_dict_fixed.csv --out-csv cleaned.csv
python pandas_clean.py --input sample_dict_fixed.txt --format txt --summary-json summary.json

# 2. 初始化表结构并导入示例词表（密码通过环境变量传入，不写入脚本）
set MYSQL_PASSWORD=你的密码
python import_to_mysql.py --init-schema --input sample_dict_fixed.csv sample_dict_fixed.txt --wordbook 公共基础词本

# 3. 导入到个人词本
python import_to_mysql.py --input my_words.csv --wordbook 我的四级词本 --owner 209030235
```

> 若 MySQL 服务端口或账号不同，可用 `--host / --port / --user / --database` 或对应 `MYSQL_*` 环境变量覆盖。

## 与 SQLite 方案的一致性

| 维度 | SQLite 方案 | MySQL 方案 | 一致性保证 |
| --- | --- | --- | --- |
| 表数量与字段 | 9 张业务表（`backend/db.py`） | 9 张业务表（`schema_mysql.sql`） | 字段名、类型语义、主外键、级联策略逐项对应 |
| 词典清洗 | `backend/dictionary.py:normalize_word_row` | `pandas_clean.py:clean_dataframe` | 同样的英文正则、词性前缀提取、释义拆分去重、4 槽位、`meaning_hint` 别名、字母数难度定级 |
| 导入去重 | `UNIQUE(wordbook_id, word)` + `ON CONFLICT DO UPDATE` | 同唯一键 + `ON DUPLICATE KEY UPDATE` | 同词本内按单词覆盖更新，保留后出现行 |
| 导入反馈 | `total_rows / success_rows / failed_rows / status / error_detail` | 同字段写入 `import_logs` | 口径一致，失败行摘要最多 20 条 |
| 统计日期口径 | `study_records.study_date TEXT ('YYYY-MM-DD')` | `study_records.study_date DATE ('YYYY-MM-DD')` | 按 `DATE_FORMAT(study_date,'%Y-%m-%d')` 聚合与 SQLite `substr(study_date,1,10)` 等价 |
| 正确率 | `correct_count / total_questions`，空为 0.0 | 同公式 | `ROUND(SUM(is_correct)/COUNT(*), 4)`，空结果返回 0.0 |
| 学习时长 | `ROUND(SUM(duration_ms)/60000, 1)` | 同公式 | `ROUND(SUM(duration_ms)/60000, 1)` 分钟 |
| 复习间隔 | `[1, 3, 7, 14, 30, 60]` 天 | 同常量 | 业务层统一维护，存储层仅保存 `review_step` 与 `next_review_date` |

### MySQL 5.7 与 SQLite 的受控差异

1. **CHECK 约束**：MySQL 5.7 解析但忽略 `CHECK`，1~5 难度、1~4 题型、枚举状态等由业务层校验（与 SQLite 方案一致）。
2. **公共词本唯一性**：SQLite 使用部分唯一索引 `UNIQUE(name) WHERE is_system=1`；MySQL 5.7 不支持部分索引，改用生成列 `public_name VARCHAR(120) GENERATED ALWAYS AS (IF(is_system=1, name, NULL)) STORED` 上的唯一索引，语义等价。
3. **时间与默认值**：SQLite 的 `datetime('now','localtime')` 对应 MySQL 的 `DEFAULT CURRENT_TIMESTAMP` / `ON UPDATE CURRENT_TIMESTAMP`；`last_login_at`、`next_review_date`、`ended_at` 允许 `NULL`。
4. **日期字段类型**：SQLite 以 `TEXT` 存 `YYYY-MM-DD`，MySQL 用 `DATE`；业务层统一格式化为 `YYYY-MM-DD` 字符串传递。
