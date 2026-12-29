# 《我爱背单词》v1 示例词典与解析模块

本目录提供 P0 初版示例词库与纯标准库解析函数，依据 `v1/docs/00-P0契约.md` 第 4 节实现，不含第三方依赖。

## 文件清单

| 文件 | 编码 | 说明 |
|---|---|---|
| `sample_dict.csv` | UTF-8-BOM | 40 条真实英语词，首行严格 9 列表头 |
| `sample_dict.txt` | UTF-8 | 与 CSV 逐条逐字段一致的 40 条，含 `#` 注释行、空行与分隔符容错演示 |
| `parser.py` | UTF-8 | `parse_dict_file(path) -> list[dict[str, str]]` |
| `README.md` | UTF-8 | 本文档 |

## 一、CSV 格式（9 列）

表头严格为：

```text
word,translation1,translation2,translation3,translation4,part_of_speech,phonetic,example,meaning_hint
```

| 列 | 字段名 | 含义 |
|---|---|---|
| 1 | `word` | 英文单词，解析时统一 `strip().lower()`，须为纯字母 |
| 2~5 | `translation1` ~ `translation4` | 中文释义，第 1 条常用于主释义与同义组匹配；允许以 `n.`/`v.`/`adj.`/`adv.` 开头标注词性 |
| 6 | `part_of_speech` | 词性缩写（`n`、`v`、`adj`、`adv` 等），为空时可从释义前缀提取 |
| 7 | `phonetic` | 音标，如 `/sel/` |
| 8 | `example` | 英文例句 |
| 9 | `meaning_hint` | 形象化「中文大概表示」，用于提示与形象记忆，**不是标准释义重复**；支持别名 `hint`/`中文大概表示`/`助记`/`形象解释` |

真实行示例（`sample_dict.csv`）：

```csv
algole,n.脚的,体质弱的,,,adj,,,脚底发软、身子单薄，像风一吹就要晃两下的样子
cell,n.细胞,小房间,格子,,n,/sel/,A plant cell has a nucleus.,被一圈边界围住的小格子，像在一个圈圈里面
```

- `algole` 为指导书示例行：释义前缀 `n.` 与显式词性 `adj` 并存时，**显式词性优先**；音标与例句留空属合法情形；提示语「脚底发软、身子单薄，像风一吹就要晃两下的样子」是画面化描述。
- `cell` 有 3 条中文释义，词性 `n`，音标 `/sel/`，例句 `A plant cell has a nucleus.`，提示语用「被一圈边界围住的小格子」形象说明「细胞 / 小房间 / 格子」的共同意象。

## 二、TXT 格式（6 段）

每行一词，`\t` 分隔，共 6 段：

```text
word<TAB>中文释义(用;或；或/分隔)<TAB>词性<TAB>音标<TAB>例句<TAB>中文大概表示
```

- 第 3~6 段可选，第 6 段对应 `meaning_hint`；`#` 开头注释行与空行忽略。
- 分隔符优先级：`\t` > `,` > `=` > `:`；第 2 段按 `;` / `；` / `/` 拆分义项。
- 解析输出仍保持 9 键兼容既有格式；入库时由 `services.upsert_words` 将各列义项汇总去重后按 `seq` 写入 `word_translations` 子表，单条义项数不再受 4 条上限约束。
- `sample_dict.txt` 中 `book` 用英文逗号、`easy` 用等号、`dog` 用冒号，演示分隔符容错；这些行内部字段不含所选分隔符，保证切分准确。

## 三、解析函数用法

```python
from pathlib import Path
from v1.data.parser import parse_dict_file

entries = parse_dict_file(Path("v1/data/sample_dict.csv"))
# 或 parse_dict_file("v1/data/sample_dict.txt")
# entries: list[dict[str, str]]，每项恒定 9 个字符串键，缺失列为空串
```

解析规则：

- 编码按 UTF-8（含 BOM）→ GBK → GB18030 顺序回退；
- CSV 有表头时按列名（含别名）映射，无表头时按 9 列固定顺序解析；
- 英文列为空或非纯字母、中文释义全空的行跳过；释义前缀形如 `n.`/`v.`/`adj.`/`adv.` 时提取词性（已有显式词性不覆盖）；
- 文件不存在、编码无法识别或格式损坏时返回 `[]`，不抛未处理异常；后端导入模块可复用并据此返回 `4001`。

## 四、示例词库约束

- 共 40 条，按字母长度覆盖 5 个难度档（≤4、5~6、7~8、9~10、>10 各 7~9 词），对应 `DIFFICULTY_LETTER_MAX = {1: 4, 2: 6, 3: 8, 4: 10, 5: 999}`；
- 必含 `algole` 与 `cell` 两条指导书示例行；
- 全部 40 条 `meaning_hint` 非空且互不相同，均为形象化画面描述；
- 按 `translation1` 归一化后有 10 组多词同义组（「大的」3 词，其余 9 组各 2 词），支撑题型 2/4 多选题；
- CSV 与 TXT 经 `parse_dict_file` 解析后逐字段完全一致。

## 五、公共词本与演示用户约定

- 首次启动创建系统公共词本 `id=1`，`name="公共基础词本"`，`owner_user_id=NULL`，`is_system=1`；若 `v1/data/sample_dict.csv` 存在，则将其 40 条示例词导入该词本（以 `backend` 初始化逻辑为准）。
- 仅 `is_system=1` 的公共词本与其中词条允许跨用户读取，普通用户不可修改公共词本。
- 演示用户：`username="209030235"`、`password="677731"`、`nickname="示例用户"`、`id=209030235`；口令以 `v1/backend/constants.py` 为最终准绳（契约 §2 记录为 `677731`）。
