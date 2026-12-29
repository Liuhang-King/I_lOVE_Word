# 《我爱背单词》v1 P0 后端

Python 标准库 + SQLite 虚拟数据库实现的 REST/JSON 服务，零第三方依赖，严格对齐 `v1/docs/00-P0契约.md`（v3：10 张表、24 条索引、4 个触发器、19 个 API、错误码与算法常量）。

## 启动

```bash
# 默认数据库 v1/backend/v1.db，端口 8050
python -m v1.backend.app

# 内存数据库与自定义端口
WORD_DB=:memory: PORT=8051 python -m v1.backend.app
```

演示账号：`209030235 / 677731`。按 `Ctrl+C` 优雅退出。

## 文件说明

| 文件 | 职责 |
|---|---|
| `constants.py` | 枚举、难度/分值阈值、错误码、路径与预置账号常量 |
| `errors.py` | `ApiError` 业务异常与 5000 内部错误包装 |
| `auth.py` | PBKDF2-HMAC-SHA256 密码哈希、注册/登录/登出与 7 天 token 会话 |
| `db.py` | `Database`（execute / executemany / transaction / soft_delete / restore_deleted / list_deleted）、契约 §2 全部 10 表 DDL 与 24 条索引与 4 个触发器、`init_schema()`（幂等，`PRAGMA user_version = 4`，含 v1→v2→v3→v4→v4 自动迁移与历史选项回填）、WAL 并发配置与首次启动初始化 |
| `services.py` | 词典解析（优先复用 `v1/data/parser.py`，内置回退）、导入、词本、双向查询、4 种题型出题与判分、进度与学习报告、按日期记忆记录、连词成句出题与提交即记、软删除审计与恢复、`reconcile_progress` 一致性校准 |
| `app.py` | `ThreadingHTTPServer` 路由分发、multipart/form-data 二进制安全解析、`create_server()` 与 `main()` |

## 契约要点

- 统一响应 `{"code": 0, "message": "ok", "data": ...}`；错误码 `0/1001/1002/2001/2002/3001/3002/4001/5000`。
- 除注册/登录外全部接口需 `Authorization: Bearer <token>`；业务 SQL 均带 `users_id` 隔离，仅 `is_system=1` 公共词本与词条跨用户只读。
- 首次启动初始化公共词本 `id=1`、演示用户，并在 `v1/data/sample_dict.csv` 存在时导入示例词到公共词本。
- 导入仅支持 `.txt`/`.csv` 且 ≤10MB（超限 4001）；词条与 `import_logs` 在同一事务内写入；公共词本不可作为导入目标（2002）。
- 题型 1/2 中文选英文（单选/多选），3/4 英文选中文（单选/多选），`question_type=0` 混合；干扰项来自同词本；多选需所选键集合与正确集合完全一致；同义组或多释义不足时降级为对应单选。
- `next.question` 与 `answers` 反馈均含 `meaning_hint`；选项 `text` 保持纯单词或纯释义。
- 初始难度按字母数上界定级 `{1:4,2:6,3:8,4:10,5:999}`，得分取答题时等级快照 `SCORE_BY_LEVEL`；`streak_correct >= 3` 置 `mastery_status=2`，答错清零。
- 词义存于 `word_translations` 子表（`words_id, seq, translation`），义项数量无上限；服务层批量加载义项映射避免 N+1。
- 软删除审计：9 张业务表与派生表 `study_record_options` 统一带 `is_deleted / deleted_at`；业务删除转为 `UPDATE`，全部查询过滤 `is_deleted = 0`；审计接口按用户可见范围列出与恢复已删除行，并支持 `study_records` 恢复后按其明细回补进度与会话统计。
- 高频复合索引：`idx_records_user_date_word`、`idx_records_user_word_correct`、`idx_records_user_type_date`、`idx_records_session_user` 与 9 条 `idx_*_deleted` 审计索引；`EXPLAIN QUERY PLAN` 实测记忆记录、词本统计、动态难度、错题筛选与会话明细均命中索引（覆盖索引免回表）。
- JSON 选项规范化：`study_records.options_json / user_answer_json / correct_keys_json` 仅作审计归档，`trg_study_records_options_ai` 自动展开至 `study_record_options`，选项键高频检索走 `idx_sro_key` 索引 JOIN，避免 `json_extract` 全表函数扫描。
- 一致性：业务层只向 `study_records` 写入明细，`trg_study_records_ai` / `trg_study_records_au` / `trg_study_records_ad` 同步维护 `user_word_progress` 与 `study_sessions` 累计统计及选项子表删除标记，启动时 `reconcile_progress` 全量校准。
- 并发：文件库启用 WAL + `synchronous=NORMAL` + `busy_timeout=5000`，进程内 `RLock` + `BEGIN IMMEDIATE` 串行化写事务。

## 19 个 API

认证：`POST /api/auth/register`、`POST /api/auth/login`、`POST /api/auth/logout`、`GET /api/auth/me`；
词本：`GET /api/wordbooks`、`POST /api/wordbooks`；
导入：`POST /api/wordbooks/{book_id}/import`、`GET /api/import/logs`；
查询：`GET /api/words/query`；
背词：`POST /api/study/sessions`（支持 `word_ids` 定向复习）、`GET /api/study/sessions/{study_sessions_id}/next`、`POST /api/study/sessions/{study_sessions_id}/answers`、`POST /api/study/sessions/{study_sessions_id}/finish`、`GET /api/study/sessions/{study_sessions_id}/report`；
记忆记录：`GET /api/memory/words`；
连词成句：`GET /api/sentence/practice`、`POST /api/sentence/records`；
软删除审计与恢复：`GET /api/audit/deleted`、`POST /api/audit/restore`。

## v4 主键与外键命名统一

**v4 主键与外键命名规范（表.字段 → 表名_主键名）**：主键统一为 `id`（`auth_sessions` 为自然主键 `token`，唯一键 `username` 标 `UK`）；所有外键列统一按「引用表名_引用主键名」命名，与「表.字段」一一对应：`users.id → users_id`、`wordbooks.id → wordbooks_id`、`words.id → words_id`、`study_sessions.id → study_sessions_id`、`study_records.id → study_records_id`。旧库打开时自动执行 v3→v4 无损迁移：重建表并保留全部数据、同步更新外键定义、重建全部索引与触发器，数据行数与统计口径不变。
