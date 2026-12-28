# 《我爱背单词》v1 · 浏览器端界面

面向大学生的词卡学习工具 P0 初版，采用纯原生 HTML + CSS + JavaScript（ES6+），零第三方依赖、零构建步骤，离线可用。

## 设计 DNA

- **气质**：暖纸书房 / 人文编辑，温润有书卷气。
- **配色**：暖米白纸感底色 `#F7F3EA` / `#FBF8F1`，深墨绿主色 `#1F4E43`，朱砂点缀 `#C85A3A`，赭石与中性灰阶辅助，共 12 个语义色令牌。
- **字体**：中文衬线标题 `'Noto Serif SC','Songti SC','STSong',Georgia,serif`，英文单词衬线展示 `Georgia` 系列，正文 `'PingFang SC','Microsoft YaHei',system-ui,sans-serif`；不依赖外网字体 CDN。
- **质感**：极轻点阵纸纹、一层克制阴影、统一 8pt 间距与 8/12/18px 圆角、交错淡入入场动效，完整的 hover / active / focus-visible 状态。
- **布局**：顶部两行页眉（第一行品牌 + 用户信息/退出，第二行左侧为横向导航 01 词本管理 / 02 背单词、最右侧为查找输入框）+ 居中宽幅主内容区；词本管理页按「公共词本 → 我的词本 → 新建个人词本 → 词典导入」排列，词典导入归并在词本管理页内；多级响应式栅格，窄屏导航可横向滚动。

## 启动方式

1. 启动后端服务（默认 `127.0.0.1:8050`，已支持同源静态托管与 CORS）：

   ```bash
   python -m v1.backend.app
   ```

2. 浏览器打开 `http://127.0.0.1:8050/`。

若单独以静态方式打开页面，可用 URL 参数指定后端地址，例如 `index.html?api=http://127.0.0.1:8050`；也可在脚本加载前设置 `window.API_BASE_URL`。默认使用同源相对路径 `/api`。

演示账号：`209030235` / `677731`。

## 功能与 API 覆盖（契约 #1~#17）

| 模块 | 接口 | 说明 |
|---|---|---|
| 登录注册 | #1 `POST /api/auth/register`、#2 `POST /api/auth/login`、#3 `POST /api/auth/logout`、#4 `GET /api/auth/me` | token 存 localStorage；401 / 2001 自动退回登录态并提示 |
| 词本管理（含词典导入） | #5 `GET /api/wordbooks`、#6 `POST /api/wordbooks`、#7 `POST /api/wordbooks/{book_id}/import`、#8 `GET /api/import/logs` | 公共词本与我的词本分组展示词数，概览汇总未学词条，每张词本卡片附「未学 X 词 / 已学 Y / 共 Z」进度记录条；新建个人词本；页内集成导入区：公共词本只读提示、拖拽/选文件、本地 10MB 与后缀校验、FormData 上传进度与结果反馈、导入日志分页 |
| 单词查询 | #9 `GET /api/words/query` | 关键词 + auto/en2zh/zh2en 方向 + 词本筛选 + 分页；结果展示单词、音标、词性、释义标签、**大概表示**、难度与掌握状态 |
| 背单词 | #10 `POST /api/study/sessions`、#11 `GET /api/study/sessions/{id}/next`、#12 `POST /api/study/sessions/{id}/answers`、#13 `POST /api/study/sessions/{id}/finish`、#14 `GET /api/study/sessions/{id}/report` | 词本/题型/题量配置与**助记模式开关（Web 界面默认勾选，可取消关闭；API 契约未传参时仍默认 `false`）**；开启时题干与反馈显示**大概表示：{meaning_hint}**，关闭时常规测试不显示提示；单选即时提交、多选勾选后提交；即时反馈正确/错误、正确答案、得分、连续正确次数、掌握状态；题型降级中文提示；提前结束；单次学习报告与逐题明细；支持 `word_ids` 指定词条发起专项复习 |
| 记忆记录 | #15 `GET /api/memory/words` | 每张词本卡片「记忆了哪些单词」按钮打开按日期分组的记录弹窗，展示当天记忆的词、释义、大概表示、答对次数与掌握状态，支持按日期标签筛选；「复习这些词」按钮按当前筛选发起一轮定向背词，报告中标注「记忆复习」且「再来一轮」复用同一批词 |
| 连词成句 | #16 `GET /api/sentence/practice`、#17 `POST /api/sentence/records` | 背单词页「连词成句」模式：取带例句词条，打乱词序后点选拼回原句；支持撤回、重置、提示下一词、逐词正误反馈与本轮成绩回顾；覆盖公共基础词本 39 句与四级词汇 6293 句（由 `v1/data/build_cet4_examples.py` 按词性与语义类别生成）；每句提交即通过 #17 记入目标词（拼错也算接触过），同步「记忆了哪些单词」与词本已学进度 |

## 文件说明

- `index.html`：语义化页面骨架、登录卡片与主框架、可访问性属性。
- `styles.css`：设计令牌、组件样式、响应式布局与动效。
- `app.js`：状态管理、统一 `fetch` 封装、错误码中文映射与 17 个 API 的全部交互逻辑。
