# 《我爱背单词》v1 P0 后端

Python 标准库 + SQLite 虚拟数据库实现的 REST/JSON 服务，零第三方依赖，严格对齐 `v1/docs/00-P0契约.md`（8 张表、17 个 API、错误码与算法常量）。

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
| `db.py` | `Database`（execute / executemany / transaction）、契约 §2 全部 8 表 DDL 与索引、`init_schema()`（幂等，`PRAGMA user_version = 1`）、首次启动初始化 |
| `services.py` | 词典解析（优先复用 `v1/data/parser.py`，内置回退）、导入、词本、双向查询、4 种题型出题与判分、进度与学习报告、按日期记忆记录、连词成句出题与提交即记 |
| `app.py` | `ThreadingHTTPServer` 路由分发、multipart/form-data 二进制安全解析、`create_server()` 与 `main()` |

## 契约要点

- 统一响应 `{"code": 0, "message": "ok", "data": ...}`；错误码 `0/1001/1002/2001/2002/3001/3002/4001/5000`。
- 除注册/登录外全部接口需 `Authorization: Bearer <token>`；业务 SQL 均带 `user_id` 隔离，仅 `is_system=1` 公共词本与词条跨用户只读。
- 首次启动初始化公共词本 `id=1`、演示用户，并在 `v1/data/sample_dict.csv` 存在时导入示例词到公共词本。
- 导入仅支持 `.txt`/`.csv` 且 ≤10MB（超限 4001）；词条与 `import_logs` 在同一事务内写入；公共词本不可作为导入目标（2002）。
- 题型 1/2 中文选英文（单选/多选），3/4 英文选中文（单选/多选），`question_type=0` 混合；干扰项来自同词本；多选需所选键集合与正确集合完全一致；同义组或多释义不足时降级为对应单选。
- `next.question` 与 `answers` 反馈均含 `meaning_hint`；选项 `text` 保持纯单词或纯释义。
- 初始难度按字母数上界定级 `{1:4,2:6,3:8,4:10,5:999}`，得分取答题时等级快照 `SCORE_BY_LEVEL`；`streak_correct >= 3` 置 `mastery_status=2`，答错清零。

## 17 个 API

认证：`POST /api/auth/register`、`POST /api/auth/login`、`POST /api/auth/logout`、`GET /api/auth/me`；
词本：`GET /api/wordbooks`、`POST /api/wordbooks`；
导入：`POST /api/wordbooks/{book_id}/import`、`GET /api/import/logs`；
查询：`GET /api/words/query`；
背词：`POST /api/study/sessions`（支持 `word_ids` 定向复习）、`GET /api/study/sessions/{session_id}/next`、`POST /api/study/sessions/{session_id}/answers`、`POST /api/study/sessions/{session_id}/finish`、`GET /api/study/sessions/{session_id}/report`；
记忆记录：`GET /api/memory/words`；
连词成句：`GET /api/sentence/practice`、`POST /api/sentence/records`。
