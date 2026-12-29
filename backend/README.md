# 《我爱背单词》后端服务

基于 Python 标准库的 SQLite + HTTP 服务，零第三方依赖。业务逻辑见 `services.py`，认证见 `auth.py`，数据访问见 `db.py`，HTTP 路由见 `app.py`；接口契约以 `docs/00-契约.md` 为唯一基线。

## 启动

在项目根目录 `D:/I_lOVE_Word` 执行：

```bash
python -m backend.app
```

或直接用脚本方式启动：

```bash
python backend/app.py
```

两种方式的默认监听地址均为 `http://127.0.0.1:8000`，启动时打印中文提示，按 `Ctrl+C` 优雅退出。

### 环境变量

| 变量 | 默认值 | 说明 |
| --- | --- | --- |
| `PORT` | `8000` | 监听端口，例如 `PORT=8123 python -m backend.app` |
| `HOST` | `127.0.0.1` | 监听地址 |
| `WORD_DB` | `backend/word.db` | SQLite 数据库文件路径，支持 `:memory:` 内存模式 |

示例（内存数据库 + 指定端口）：

```bash
WORD_DB=:memory: PORT=8123 python -m backend.app
```

Windows PowerShell 中可用 `$env:WORD_DB=":memory:"; $env:PORT="8123"; python -m backend.app`。

### 演示账号

`backend/constants.py` 预置演示用户：`username=209030235`，`password=123456`，`nickname=示例用户`（与 `docs/00-契约.md` 第 4.2 节一致）。首次启动会自动建表、创建系统公共词本 `公共基础词本`（id=1）并导入 `data/sample_dict.csv` 示例词典。

## 响应与认证

- 成功：`{"code": 0, "message": "ok", "data": ...}`，HTTP 200。
- 失败：`{"code": !=0, "message": "中文提示", "data": null}`，HTTP 状态按 `constants.HTTP_STATUS_BY_CODE` 映射（400/401/403/404/500）。
- 除 `POST /api/auth/register`、`POST /api/auth/login` 外，所有接口须携带请求头 `Authorization: Bearer <token>`；token 有效期 7 天。
- 分页参数：`page` 从 1 开始，`page_size` 默认 20、上限 100，返回 `{"total", "page", "page_size", "items"}`。

## 32 个接口概览

| 分组 | 方法与路径 | 说明 |
| --- | --- | --- |
| 认证 4 | `POST /api/auth/register` | 注册 `{username, password, nickname?}` |
| | `POST /api/auth/login` | 登录 `{username, password}`，返回 token |
| | `POST /api/auth/logout` | 退出并销毁 token |
| | `GET /api/auth/me` | 当前用户信息 |
| 词本 4 | `GET /api/wordbooks` | 公共词本 + 个人词本（含词条数） |
| | `POST /api/wordbooks` | 新建个人词本 `{name, description?}` |
| | `PUT /api/wordbooks/{book_id}` | 修改个人词本 `{name?, description?}` |
| | `DELETE /api/wordbooks/{book_id}` | 删除个人词本（公共词本返回 2002） |
| 导入 2 | `POST /api/wordbooks/{book_id}/import` | `multipart/form-data` 的 `file` 字段，`.txt`/`.csv`，≤10MB |
| | `GET /api/import/logs` | 导入历史分页 `wordbooks_id?&page?&page_size?` |
| 查询 1 | `GET /api/words/query` | `keyword&direction=auto\|en2zh\|zh2en&wordbooks_id?&page?&page_size?` |
| 背词 5 | `POST /api/study/sessions` | 创建会话 `{wordbooks_id, question_type?, study_plans_id?, source_type?, count?}` |
| | `GET /api/study/sessions/{study_sessions_id}/next` | 下一题或 `{finished:true, question:null}` |
| | `POST /api/study/sessions/{study_sessions_id}/answers` | 提交 `{words_id, question_type, selected_keys, duration_ms?}` |
| | `POST /api/study/sessions/{study_sessions_id}/finish` | 结束会话并返回单次报告 |
| | `GET /api/study/sessions/{study_sessions_id}/report` | 单次学习报告 |
| 报告 4 | `GET /api/reports/summary` | 学习总览 `wordbooks_id?&start_date?&end_date?` |
| | `GET /api/reports/stats` | 按天/周/月统计 `granularity=day\|week\|month&...` |
| | `GET /api/reports/mastered` | 掌握清单分页 |
| | `GET /api/reports/word/{words_id}` | 单词进度与最近答题记录 |
| 进度难度 3 | `GET /api/progress` | 进度分页 `wordbooks_id?&mastery_status=0\|1\|2&page?&page_size?` |
| | `PUT /api/progress/{words_id}/difficulty` | 手动设置难度 `{difficulty_level:1..5}` |
| | `GET /api/difficulty/distribution` | 1~5 级难度分布 |
| 复习 2 | `GET /api/review/due` | 到期复习词 `wordbooks_id?&date?` |
| | `GET /api/review/plan` | 复习周期分布概览 `wordbooks_id?` |
| 每日计划 5 | `POST /api/plans` | 新建 `{wordbooks_id, total_words, start_date, plan_days?, name?}` |
| | `GET /api/plans` | 计划列表 `status?=active\|paused\|completed` |
| | `PUT /api/plans/{study_plans_id}` | 修改计划并重算每日新词数与结束日期 |
| | `DELETE /api/plans/{study_plans_id}` | 删除计划 |
| | `GET /api/plans/{study_plans_id}/today` | 当日新词与复习词 `date?` |
| 审计 2 | `GET /api/audit/deleted` | 已软删除记录 `table?&limit?`（按用户权限隔离） |
| | `POST /api/audit/restore` | 恢复一条已软删除记录 `{table, id}` |

## v3 数据库整改要点

- 结构版本 `SCHEMA_VERSION = 4`（`PRAGMA user_version = 4`），11 张表、31 条索引、4 个触发器；旧库自动执行 v1→v2→v3→v4→v4 迁移，历史明细自动回填选项子表。
- 词义一范式化：`word_translations` 子表替代 `words.translation1~4`，义项数量无上限。
- 统计唯一事实源：`study_records` 为明细事实源，三个统计触发器（AI/AU/AD）与 `reconcile_progress` 保证派生统计一致。
- 软删除审计：业务表统一 `is_deleted / deleted_at`，业务删除改为 `UPDATE`，恢复接口支持按权限回补。
- 高频复合索引与 JSON 规范化：`study_records` 复合索引经 `EXPLAIN QUERY PLAN` 实测命中；选项快照由触发器展开至 `study_record_options`，按选项键检索走 `idx_sro_key`。

## 调用示例

登录并获取 token：

```bash
curl -X POST http://127.0.0.1:8000/api/auth/login \
  -H "Content-Type: application/json" \
  -d '{"username":"209030235","password":"123456"}'
```

携带 token 查询词本：

```bash
curl http://127.0.0.1:8000/api/wordbooks \
  -H "Authorization: Bearer <token>"
```

查询单词：

```bash
curl "http://127.0.0.1:8000/api/words/query?keyword=apple&direction=auto" \
  -H "Authorization: Bearer <token>"
```

导入自定义词典（新建个人词本后导入）：

```bash
curl -X POST http://127.0.0.1:8000/api/wordbooks/2/import \
  -H "Authorization: Bearer <token>" \
  -F "file=@data/sample_dict.csv"
```

创建计划并查看当天任务：

```bash
curl -X POST http://127.0.0.1:8000/api/plans \
  -H "Authorization: Bearer <token>" -H "Content-Type: application/json" \
  -d '{"wordbooks_id":1,"total_words":30,"start_date":"2026-12-28","plan_days":30}'

curl http://127.0.0.1:8000/api/plans/1/today \
  -H "Authorization: Bearer <token>"
```

## v4 主键与外键命名统一

**v4 主键与外键命名规范（表.字段 → 表名_主键名）**：主键统一为 `id`（`auth_sessions` 为自然主键 `token`，唯一键 `username` 标 `UK`）；所有外键列统一按「引用表名_引用主键名」命名，与「表.字段」一一对应：`users.id → users_id`、`wordbooks.id → wordbooks_id`、`words.id → words_id`、`study_sessions.id → study_sessions_id`、`study_records.id → study_records_id`、`study_plans.id → study_plans_id`。旧库打开时自动执行 v3→v4 无损迁移：重建表并保留全部数据、同步更新外键定义、重建全部索引与触发器，数据行数与统计口径不变。
