# 我爱背单词

重庆工程学院《Python程序设计课程设计（A）》项目四：基于 Python 标准库 + SQLite 虚拟数据库的本地背单词系统，配套 MySQL 5.7+ DDL 与 Pandas 清洗导入脚本。

## 核心功能

- 多用户注册、登录与数据隔离（`users_id` 强制隔离）
- TXT / CSV 词典导入与导入日志；词条支持中文大概表示（meaning_hint，形象助记），CSV 9 列 / TXT 6 段，贯穿查询、报告与清单展示
- 英文查中文、中文查英文、双向自动识别
- 4 种背词题型：中→英单选/多选、英→中单选/多选，即时判分与反馈；**助记模式默认关闭**，可选开启后在题干与反馈显示形象助记，保证常规测试效度
- 5 级难度与差异化分值（10/20/30/40/50 分），按最近 10 次正确率动态升降级
- 连续 3 次答对进入掌握清单，后续不再复习
- 1 / 3 / 7 / 14 / 30 / 60 天复习排期，答错回退至 1 天
- 多词本管理、每日背词计划（自动计算每日新词数）
- 单次学习报告及按天 / 周 / 月统计答题数、正确数、正确率与得分

## 目录结构

| 目录 | 说明 |
| --- | --- |
| `docs/` | 需求分析、模块与数据库设计、三方共享契约 |
| `backend/` | SQLite 虚拟数据库、业务逻辑、30 个 REST API |
| `frontend/` | 控制台菜单交互层与 API 客户端 |
| `data/` | 示例词典（9 列 CSV / 6 段 TXT，含中文大概表示 meaning_hint）、解析模块与格式说明 |
| `v1/` | P0 初版独立实现：8 张表 / 14 个 API / 40 条示例词 + 「四级词汇」公共词本 6293 词，含美观 Web 页面（`v1/web/`）与控制台菜单 |
| `mysql_pandas/` | MySQL 5.7+ 9 表 DDL、Pandas 读取清洗 TXT/CSV、pymysql 批量导入脚本及修正样例，与 SQLite 统计口径一致 |

## 启动方式

```bash
python -m backend.app        # 启动服务，默认 127.0.0.1:8000
python frontend/main.py      # 另开终端启动控制台菜单

# v1 P0 初版（含 Web 页面）：启动后浏览器打开 http://127.0.0.1:8050/
python -m v1.backend.app
python v1/frontend/main.py   # 可选：控制台菜单
```

- 环境变量：`PORT`（默认 8000，v1 为 8050）、`WORD_DB`（默认 `backend/word.db` / `v1/backend/v1.db`，设为 `:memory:` 可切换内存虚拟数据库）、`API_BASE_URL`（前端指向的服务地址）。
- 预置演示账号：`209030235 / 123456`（与 `docs/00-契约.md` 第 4.2 节一致；v1 初版口令见 `v1/backend/constants.py`），首次启动自动建表并导入 129 条示例词（含 `cell` 的中文大概表示示例）。
- 主程序零第三方依赖，仅使用 Python 标准库与原生 HTML/CSS/JS；MySQL/Pandas 配套脚本需安装 `mysql_pandas/requirements.txt`。
- 完整版与 v1 均内置「四级词汇」公共词本 6293 词（`v1/data/convert_cet4.py` 为幂等转换入库脚本，`v1/data/build_hints.py` 为形象助记生成脚本）。

## 设计文档

- `docs/01-需求分析.md`：背景、角色、P0/P1/P2 需求分级、菜单与用例
- `docs/02-模块与数据库设计.md`：1 主模块 + 6 功能模块、函数接口、9 张表字段与 ER 图、业务规则、26 条功能测试用例与 MySQL/Pandas 配套设计
- `docs/00-契约.md`：SQLite DDL、30 个 API 定义、错误码与算法常量
- `docs/10-用户需求说明书.md` ~ `docs/13-需求评审报告.md`：GB/T 9385 SRS（49 条）、RTM、评审报告（含四条评审整改闭环）
- `docs/20-任务拆解清单.json`、`docs/21-任务分配说明.md`：S/M/L 任务拆解与四条线分配
- `v1/docs/00-P0契约.md`：v1 P0 初版共享契约（8 表 / 14 API / 40 词）
