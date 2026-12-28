# -*- coding: utf-8 -*-
"""《我爱背单词》v1 P0 枚举与算法常量（严格对齐 v1/docs/00-P0契约.md 第 5 节）。"""

import os

# 项目 v1 根目录与默认数据库路径
PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_DB_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "v1.db")
SAMPLE_DICT_CSV = os.path.join(PROJECT_ROOT, "data", "sample_dict.csv")
SAMPLE_DICT_TXT = os.path.join(PROJECT_ROOT, "data", "sample_dict.txt")
DATA_PARSER_PATH = os.path.join(PROJECT_ROOT, "data", "parser.py")

# 首次启动预置数据
SYSTEM_WORDBOOK_ID = 1
SYSTEM_WORDBOOK_NAME = "公共基础词本"
DEMO_USER_ID = 209030235
DEMO_USERNAME = "209030235"
DEMO_PASSWORD = "677731"
DEMO_NICKNAME = "示例用户"

# 题型枚举
QUESTION_TYPES = {
    1: "根据中文意思选择合适的单词（单选英文）",
    2: "根据中文意思多项选择单词（多选英文）",
    3: "根据英文选择合适的中文意思（单选中文）",
    4: "根据英文多项选择合适的中文意思（多选中文）",
}
QUESTION_OPTION_COUNT = {"single": 4, "multi_min": 4, "multi_max": 6}

MASTERY_STATUS = {0: "未学习", 1: "复习中", 2: "已掌握"}
QUERY_DIRECTIONS = ("auto", "en2zh", "zh2en")
IMPORT_FORMATS = ("txt", "csv")

# 难度、计分与阈值
DIFFICULTY_LETTER_MAX = {1: 4, 2: 6, 3: 8, 4: 10, 5: 999}
SCORE_BY_LEVEL = {1: 10, 2: 20, 3: 30, 4: 40, 5: 50}
MASTERY_STREAK_THRESHOLD = 3
SESSION_TOKEN_TTL_DAYS = 7
IMPORT_MAX_BYTES = 10 * 1024 * 1024

DEFAULT_PAGE = 1
DEFAULT_PAGE_SIZE = 20
MAX_PAGE_SIZE = 100
PBKDF2_ITERATIONS = 100000

# 错误码与 HTTP 状态映射
ERR_OK = 0
ERR_PARAM = 1001
ERR_USERNAME_EXISTS = 1002
ERR_UNAUTHORIZED = 2001
ERR_FORBIDDEN = 2002
ERR_NOT_FOUND = 3001
ERR_CONFLICT = 3002
ERR_FILE_FORMAT = 4001
ERR_INTERNAL = 5000

HTTP_STATUS_BY_CODE = {
    ERR_OK: 200,
    ERR_PARAM: 400,
    ERR_USERNAME_EXISTS: 400,
    ERR_UNAUTHORIZED: 401,
    ERR_FORBIDDEN: 403,
    ERR_NOT_FOUND: 404,
    ERR_CONFLICT: 400,
    ERR_FILE_FORMAT: 400,
    ERR_INTERNAL: 500,
}


def calc_initial_difficulty(word: str) -> int:
    """按英文字母数上界定级（1~5）。"""
    length = len("".join(ch for ch in (word or "") if ch.isalpha()))
    for level in range(1, 6):
        if length <= DIFFICULTY_LETTER_MAX[level]:
            return level
    return 5


def get_difficulty_score(level: int) -> int:
    """返回答题时等级快照对应的分值。"""
    return SCORE_BY_LEVEL.get(int(level), 10)
