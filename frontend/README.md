# 《我爱背单词》控制台前端

仅依赖 Python 标准库（`urllib.request`、`json`、`getpass`、`pathlib` 等），零第三方依赖。

## 启动方式

1. 先启动后端服务（默认监听 `http://127.0.0.1:8000`）。
2. 在项目根目录运行：

```bash
python frontend/main.py
```

如需指定其他后端地址，可设置环境变量 `API_BASE_URL`：

```bash
# Windows CMD
set API_BASE_URL=http://127.0.0.1:8000 && python frontend/main.py
# Windows PowerShell
$env:API_BASE_URL="http://127.0.0.1:8000"; python frontend/main.py
```

## 文件说明

| 文件 | 职责 |
| --- | --- |
| `api_client.py` | 封装契约第 3 节全部 30 个 REST API；集中定义第 5 节枚举与算法常量；统一解析 `{"code","message","data"}` 并处理 `Authorization: Bearer <token>` 与 multipart 文件上传 |
| `menu.py` | 控制台主菜单与 9 个子菜单、逐题作答与即时反馈、分页浏览、中文错误提示 |
| `main.py` | 程序入口，兼容 `python frontend/main.py` 与 `python -m frontend.main` |

## 菜单结构

- 未登录：注册 / 登录 / 退出程序
- 登录后主菜单：
  1. 词典导入（TXT/CSV 上传、导入日志）
  2. 单词查询（英查中 / 中查英 / 自动识别）
  3. 背单词（0 混合或 1~4 题型、单选与多选、即时反馈、单次报告）
  4. 查询学习效果（总体、按天/周/月、掌握清单、单字详情）
  5. 进度与难度设置（规则、进度列表、手动调整难度、难度分布）
  6. 复习功能（今日到期、1/3/7/14/30/60 天周期分布、复习专项练习）
  7. 词本管理（列表、新建、改名/改描述、删除）
  8. 每日计划（新建、列表、修改状态/参数、删除、今日任务）
  9. 查看当前用户
  0. 退出登录 / 结束程序

背词时单选输入一个字母（如 `A`），多选输入逗号分隔字母（如 `A,C`），输入 `q` 可提前结束并生成单次报告；各级菜单输入 `b` 返回上级。
