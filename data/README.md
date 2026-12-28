# 《我爱背单词》示例词典与解析辅助

本目录只提供数据与纯标准库解析辅助，不含数据库建表 SQL 或业务接口；字段与格式严格对齐 `docs/00-契约.md` 第 2、4、5 节及 `docs/02-模块与数据库设计.md` 第 3 节。

## 1. 文件清单

| 文件 | 说明 |
| --- | --- |
| `sample_dict.csv` | 129 条英语单词示例词典，UTF-8（含 BOM），标准 9 列表头 |
| `sample_dict.txt` | 与 CSV 逐条对应的 TXT 示例，UTF-8，含注释行、空行与多种分隔符演示 |
| `parser.py` | 纯标准库解析模块，提供 `parse_dict_file(path)` |

两个示例文件解析后内容完全一致（129 条，9 个字段逐条相同，129/129 条 `meaning_hint` 非空且互不相同），均保留指导书示例行 `algole,n.脚的；体质弱的` 与用户举例行 `cell`（`被一圈边界围住的小格子，像在一个圈圈里面`）；原有词条全部零改动，追加 65 个真实英语词。

## 2. 字段含义

每个词条统一为 9 个字符串字段，与 `words` 表字段一一对应（不含 `id`、`wordbook_id`、`difficulty_level` 等由后端生成/计算的字段）：

| 字段 | 含义 | 真实数据举例 |
| --- | --- | --- |
| `word` | 英文单词，清洗为 `strip().lower()`，必须为纯 ASCII 字母 | `apple`、`algorithm`、`algole` |
| `translation1` ~ `translation4` | 最多 4 个中文释义槽位；可带词性前缀 | `apple`：`n.苹果` / `苹果树` / `苹果色`；`abandon`：`v.放弃` / `抛弃` / `遗弃` / `放纵` |
| `part_of_speech` | 词性缩写，若为空会自动从 `translation1` 前缀 `n.`/`v.`/`adj.` 等提取 | `apple`：`n`；`big`：`adj`；`algole`：`adj`（显式列优先于释义前缀 `n.`） |
| `phonetic` | 音标字符串，可为空 | `/ˈæpl/`、`/ˈælɡərɪðəm/`；`algole` 为空 |
| `example` | 英文例句，可为空 | `I eat an apple every day.` |
| `meaning_hint` | 中文大概表示／形象化助记：用一句通俗、具体、有画面感的中文描述这个词"大概是什么样、什么感觉"，帮助理解与记忆，**不是标准释义的简单重复**；数据库列定义 `TEXT NOT NULL DEFAULT ''`，缺省为空串 | `cell`：`被一圈边界围住的小格子，像在一个圈圈里面`（用户举例）；`apple`：`圆圆红红、咬起来脆脆的常见果子`；`algorithm`：`一步一步按固定套路把问题解出来的清单`；`abandon`：`把手里的东西彻底放下、转身走开`；`algole`：`脚底发软、身子单薄，像风一吹就要晃两下的样子` |

**难度与题型支撑**：`difficulty_level` 由后端按 `DIFFICULTY_LETTER_MAX = {1:4, 2:6, 3:8, 4:10, 5:999}` 依字母长度初始定级。本词典覆盖 1~5 级：1 级 28 条（如 `big`/`cat`/`cell`）、2 级 45 条（如 `apple`/`smart`/`algole`）、3 级 30 条（如 `careful`/`abandon`）、4 级 16 条（如 `algorithm`/`knowledge`）、5 级 10 条（如 `information`/`responsibility`），合计 129 条。全部 129 条均含 ≥2 条不同归一化释义（2 条 14 条、3 条 107 条、4 条 8 条，如 `abandon`、`start`、`work`、`knowledge`、`understand`、`information`），因此题型 4 降级词数为 0（无需降级为题型 3），支撑题型 3/4 的多选中文。

**同义组（`translation1` 归一化中文释义相同且组内 ≥2 词，支撑题型 2 多选英文）**：由原 6 组/15 词扩充至 **33 组/101 词**；题型 2 降级词数为 27（剩余为唯一概念词，按 FR-17 降级为题型 1）。主要预置 6 组扩充为：

| 归一化释义 | 对应英文单词 |
| --- | --- |
| 大的 | `big`、`huge`、`large`、`enormous`、`vast`、`massive` |
| 聪明的 | `smart`、`clever`、`bright`、`wise` |
| 开始 | `begin`、`start`、`commence`、`initiate`、`launch` |
| 重要的 | `vital`、`important`、`essential`、`crucial`、`significant`、`major` |
| 快的 | `fast`、`rapid`、`swift`、`speedy` |
| 学习 | `study`、`learn` |

解析一致性结论：`sample_dict.csv` 严格 9 列并保留 UTF-8 BOM；`sample_dict.txt` 严格 6 段并保留注释行、空行与逗号/等号/冒号分隔符演示；两文件经 `parse_dict_file` 解析后 129 条词条、9 个字段逐字段一致，`meaning_hint` 全部非空且互不相同，保持 `algole` 与 `cell` 原文案不变。

> 文档内嵌的严格样例对照见 `mysql_pandas/sample_dict_fixed.csv`（9 列）与 `sample_dict_fixed.txt`（严格 6 段 TAB 分隔），其中 `algole` 行补齐 6 段以通过自身解析规则；Pandas 清洗结果与 `parse_dict_file` 逐字段一致。

## 3. 示例文件格式

### 3.1 CSV

表头严格为：

```csv
word,translation1,translation2,translation3,translation4,part_of_speech,phonetic,example,meaning_hint
```

真实行示例：

```csv
apple,n.苹果,苹果树,苹果色,,n,/ˈæpl/,I eat an apple every day.,圆圆红红、咬起来脆脆的常见果子
algole,n.脚的,体质弱的,,,adj,,,脚底发软、身子单薄，像风一吹就要晃两下的样子
algorithm,n.算法,运算法则,计算方法,,n,/ˈælɡərɪðəm/,Sorting uses an algorithm.,一步一步按固定套路把问题解出来的清单
cell,n.细胞,小房间,格子,,n,/sel/,A plant cell has a nucleus.,被一圈边界围住的小格子，像在一个圈圈里面
```

必需列为 `word` 与 `translation1`（别名 `translation`、`meaning`、`中文`）；其余列可缺。第 9 列 `meaning_hint` 可选，缺失时补空串 `""`，支持别名 `hint`、`中文大概表示`、`助记`、`形象解释`。释义列中的 `;` / `；` / `/` 会继续拆分为多条释义，填满 `translation1~4`。无表头时按上述 9 列顺序解析。示例中的例句不含逗号，便于简单按行切分；标准 RFC 4180 带引号字段同样支持。

### 3.2 TXT

UTF-8，每行一词，以 `\t` 分隔：

```text
# 《我爱背单词》示例词典 TXT（UTF-8）
# 每行一词：word<TAB>中文释义(用;或；分隔)[<TAB>词性<TAB>音标<TAB>例句<TAB>中文大概表示]

apple	n.苹果；苹果树；苹果色	n	/ˈæpl/	I eat an apple every day.	圆圆红红、咬起来脆脆的常见果子
algole	n.脚的；体质弱的	adj		脚底发软、身子单薄，像风一吹就要晃两下的样子
cell	n.细胞;小房间;格子	n	/sel/	A plant cell has a nucleus.	被一圈边界围住的小格子，像在一个圈圈里面
```

- 注释行（`#` 开头）与空行忽略；
- 分隔符优先级：`\t` > `,` > `=` > `:`；示例文件特意用 `book`（逗号）、`easy`（等号）、`dog`（冒号）演示容错；
- 第 2 列按 `;` / `；` / `/` 拆至 `translation1~4`，可选第 3~6 列依次为 `part_of_speech`、`phonetic`、`example`、`meaning_hint`（第 6 列缺失时补空串 `""`）。

## 4. 预置公共词本与演示用户约定

初始化数据由后端建库时写入（本目录不直接写 SQL），以契约第 2、4.2 节为准：

- 系统公共词本：`id = 1`，`name = "公共基础词本"`，`owner_user_id = NULL`，`is_system = 1`，`description` 可写"内置基础示例词本"；`source_file` 可记 `data/sample_dict.csv`。该词本与其中词条对所有用户可读，但不可删除或重命名（删除返回 `2002`）。
- 演示用户：`username = "209030235"`，`nickname = "示例用户"`；登录密码以 team-lead / 后端初始化约定为准（本次任务约定与契约 4.2 记录不一致，请统一后配置；密码须 PBKDF2 + 随机盐存储，可指定 `id = 209030235` 对照指导书图 1-2）。
- 推荐初始化流程：创建系统公共词本 → 用 `parse_dict_file("data/sample_dict.csv")` 解析并导入 public 词本词条（按 `difficulty_level` 规则定级）→ 创建演示用户。

## 5. `parse_dict_file` 用法

```python
import sys
sys.path.insert(0, r"D:/I_lOVE_Word/data")
from parser import parse_dict_file

entries = parse_dict_file(r"D:/I_lOVE_Word/data/sample_dict.csv")
# 或 parse_dict_file(r"D:/I_lOVE_Word/data/sample_dict.txt")
for item in entries:
    print(item["word"], item["translation1"], item["part_of_speech"], item["meaning_hint"])
```

函数签名：`parse_dict_file(path) -> list[dict[str, str]]`，`path` 支持 `str` 或 `pathlib.Path`。返回每项固定 9 个字符串键：`word`、`translation1`、`translation2`、`translation3`、`translation4`、`part_of_speech`、`phonetic`、`example`、`meaning_hint`（缺省为空串 `""`）。

- 编码回退：`utf-8-sig`（兼容 BOM）→ `gbk` → `gb18030`；
- 清洗：`word.strip().lower()`；释义前缀 `n.`/`v.`/`vt.`/`vi.`/`adj.`/`adv.` 等自动提取到 `part_of_speech`（显式词性列非空时不覆盖）；
- 非法行跳过：英文列为空或非纯 ASCII 字母、4 个释义全为空；
- 异常处理：文件不存在、不可读、编码无法识别、内容为空或无合法词条时返回 `[]`，**不抛出未处理异常**；后端可据此返回错误码 `4001`（"文件格式或解析错误"）或执行回退解析。
