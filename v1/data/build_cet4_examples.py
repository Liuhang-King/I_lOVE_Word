# -*- coding: utf-8 -*-
"""为四级词汇词本批量生成英文例句（供连词成句练习使用）。

规则说明：
- 按词性与中文释义关键词选择句型模板，每个类别多套模板按词形哈希分配；
- 目标词以原形出现在句中，模板刻意避开单复数、第三人称与冠词歧义；
- 句子长度控制在 4~10 个词块，适合「连词成句」点选拼句；
- 幂等：仅补齐 example 为空的词条，已有例句不覆盖；同步写回 CSV 与 SQLite。

用法：
    python v1/data/build_cet4_examples.py --dry-run
    python v1/data/build_cet4_examples.py
"""

import argparse
import csv
import hashlib
import re
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
CSV_PATH = ROOT / "v1" / "data" / "cet4_words.csv"
DB_PATH = ROOT / "v1" / "backend" / "v1.db"

# 语义类别 → 中文释义关键词（沿用 build_hints.py 的分类思路）
SEMANTIC_GROUPS = [
    ("animal", ("猫", "狗", "鸟", "鱼", "马", "牛", "羊", "猪", "虎", "狮", "象", "动物",
                "野兽", "昆虫", "猴", "兔", "蛇", "熊猫", "斑马", "鸡", "鸭", "狼", "鼠",
                "熊", "鹿", "骆驼", "鲸", "海豚", "鹰", "蝴蝶", "蚂蚁", "蜜蜂", "宠物")),
    ("person", ("父亲", "母亲", "人们", "人员", "老师", "学生", "工人", "朋友", "客人",
                "家人", "伙伴", "孩子", "儿童", "男人", "女人", "医生", "司机", "父母",
                "经理", "记者", "科学家", "乘客", "顾客", "邻居", "士兵", "农民")),
    ("place", ("房屋", "房间", "街道", "城市", "村庄", "国家", "广场", "商店", "学校",
               "医院", "楼房", "道路", "桥梁", "地方", "场所", "港口", "机场", "公园",
               "图书馆", "教室", "办公室", "车站", "剧院", "博物馆", "农场", "花园")),
    ("food", ("食品", "食物", "饭菜", "肉类", "面包", "饮料", "水果", "糖果", "餐点",
              "味道", "米饭", "咖啡", "茶", "西瓜", "草莓", "奶酪", "冰淇淋", "蔬菜",
              "鸡蛋", "牛奶", "汤", "盐", "糖")),
    ("plant", ("树木", "花草", "树叶", "果实", "森林", "植物", "稻米", "小麦", "种子",
               "花朵", "青草", "树", "灌木", "叶子", "根")),
    ("object", ("书本", "纸张", "桌子", "椅子", "门", "窗户", "车辆", "船只", "机器",
                "衣服", "帽子", "鞋子", "杯子", "碗", "刀", "工具", "器具", "物品",
                "电脑", "电话", "钟表", "照片", "信件", "钱包", "钥匙", "床")),
    ("time", ("时间", "日子", "夜晚", "年份", "月份", "星期", "早晨", "傍晚", "季节",
              "时刻", "钟点", "小时", "分钟", "周末", "假期", "未来", "过去")),
    ("action", ("奔跑", "行走", "跳跃", "飞行", "游泳", "拿取", "放下", "推动", "拉扯",
                "观察", "倾听", "说话", "书写", "阅读", "购买", "赠送", "寻找", "询问",
                "回答", "学习", "教授", "打开", "关闭", "改变", "建造", "修理", "保护")),
    ("quality", ("快速", "缓慢", "高大", "低矮", "巨大", "微小", "众多", "稀少", "长短",
                 "新旧", "美丽", "丑陋", "寒冷", "炎热", "沉重", "轻盈", "坚硬", "柔软",
                 "明亮", "黑暗", "遥远", "附近", "安静", "危险", "重要", "容易", "困难")),
]

# 各词性/语义类别的句型模板，{} 为目标词占位
TEMPLATES = {
    "animal": [
        "I saw a {} near the river yesterday.",
        "A small {} was resting under the tree.",
        "We watched a {} move slowly across the field.",
        "The children fed a {} in the park.",
    ],
    "person": [
        "I spoke with {} about the new plan.",
        "The teacher asked {} to join the discussion.",
        "We invited {} to dinner last night.",
        "Many people know {} from the local story.",
    ],
    "place": [
        "We walked near the {} after lunch.",
        "The old {} stands beside the river.",
        "I found a quiet corner inside the {}.",
        "They arrived at the {} early in the morning.",
    ],
    "food": [
        "We talked about {} during dinner.",
        "My mother prepared {} for the whole family.",
        "I would like to try {} this evening.",
        "The taste of {} reminded me of home.",
    ],
    "plant": [
        "We studied {} in our science class.",
        "The rain helped {} grow near the window.",
        "I saw {} along the small garden path.",
        "People often use {} to make paper and tools.",
    ],
    "object": [
        "This lesson teaches us about {}.",
        "I noticed {} on the shelf in the room.",
        "We use {} in our daily work.",
        "The teacher showed {} to the whole class.",
    ],
    "time": [
        "We discussed {} in class today.",
        "I remember {} as a very busy period.",
        "The plan was finished before {}.",
        "She wrote down {} in her notebook.",
    ],
    "n": [
        "The teacher explained {} in class today.",
        "I want to learn more about {}.",
        "We often talk about {} in daily life.",
        "I learned something new about {} today.",
    ],
    "v": [
        "We can {} together after school.",
        "They plan to {} this weekend.",
        "It is helpful to {} every day.",
        "I hope to {} before the summer ends.",
    ],
    "adj": [
        "The old story sounds very {}.",
        "This place seems quite {} to us.",
        "We found the answer {} and clear.",
        "The weather became {} near the evening.",
    ],
    "adv": [
        "She finished the work {} and went home.",
        "He spoke {} during the meeting.",
        "The children ran {} across the yard.",
        "We waited {} for the train to arrive.",
    ],
    "prep": [
        "We placed the small book {} the table.",
        "The cat sat quietly {} the window.",
        "She put her bag {} the chair.",
        "The bridge goes {} the wide river.",
    ],
    "conj": [
        "I stayed at home {} the rain was heavy.",
        "We began the work {} everyone arrived.",
        "She smiled {} she read the letter.",
        "You may rest {} you feel tired.",
    ],
    "pron": [
        "We use {} to refer to someone in the story.",
        "The word {} appears in the first sentence.",
        "Please read {} aloud in class.",
        "I wrote {} on the blackboard.",
    ],
    "fallback": [
        "We learned the word {} in this lesson.",
        "Please circle {} in the short passage.",
        "The teacher wrote {} on the board.",
        "I remember {} from an old textbook.",
    ],
}

POS_ORDER = ("n", "v", "adj", "adv", "prep", "conj", "pron", "det", "num", "int",
             "aux", "abbr", "art")


def semantic_group(pos: str, translation: str) -> str:
    """按词性与中文释义判定模板类别。"""
    if pos != "n":
        return pos if pos in TEMPLATES else "fallback"
    for key, keywords in SEMANTIC_GROUPS:
        if any(kw in translation for kw in keywords):
            return key
    return "n"


def pick_template(word: str, pos: str, translation: str) -> str:
    group = semantic_group(pos, translation)
    pool = TEMPLATES.get(group) or TEMPLATES["fallback"]
    digest = hashlib.sha256((word + "|" + group).encode("utf-8")).digest()
    return pool[digest[0] % len(pool)].format(word)


def valid_example(word: str, sentence: str) -> bool:
    """校验目标词原形出现一次、词块数适中、不含中文。"""
    tokens = sentence.split()
    if not (4 <= len(tokens) <= 10):
        return False
    if re.search(r"[\u4e00-\u9fff]", sentence):
        return False
    pattern = re.compile(r"(?<![A-Za-z])" + re.escape(word) + r"(?![A-Za-z])", re.IGNORECASE)
    return len(pattern.findall(sentence)) == 1


def main():
    parser = argparse.ArgumentParser(description="为四级词汇批量生成连词成句例句")
    parser.add_argument("--dry-run", action="store_true", help="只统计与预览，不写文件")
    args = parser.parse_args()

    with CSV_PATH.open("r", encoding="utf-8-sig", newline="") as f:
        reader = csv.reader(f)
        header = next(reader)
        rows = list(reader)
    example_idx = header.index("example")
    pos_idx = header.index("part_of_speech")
    trans_idx = header.index("translation1")

    planned = {}
    for row in rows:
        if row[example_idx].strip():
            continue
        word = row[0].strip()
        sentence = pick_template(word, row[pos_idx].strip(), row[trans_idx])
        if not valid_example(word, sentence):
            sentence = TEMPLATES["fallback"][0].format(word)
        if not valid_example(word, sentence):
            raise ValueError("例句生成失败：%s -> %s" % (word, sentence))
        planned[word] = sentence

    print("CSV 词条 %d 条，待补例句 %d 条，已有例句 %d 条" %
          (len(rows), len(planned), len(rows) - len(planned)))
    for row in rows[:5]:
        w = row[0]
        if w in planned:
            print("  预览：%s -> %s" % (w, planned[w]))
    if args.dry_run:
        return

    with CSV_PATH.open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(header)
        for row in rows:
            w = row[0].strip()
            if w in planned:
                row[example_idx] = planned[w]
            writer.writerow(row)

    conn = sqlite3.connect(DB_PATH)
    updated = 0
    for word, sentence in planned.items():
        cur = conn.execute(
            "UPDATE words SET example = ? WHERE wordbook_id = 3 AND word = ? AND (example IS NULL OR example = '')",
            (sentence, word),
        )
        updated += cur.rowcount
    conn.commit()
    empty = conn.execute(
        "SELECT COUNT(*) FROM words WHERE wordbook_id = 3 AND (example IS NULL OR example = '')"
    ).fetchone()[0]
    conn.close()
    print("SQLite 更新 %d 条，四级词汇剩余空例句 %d 条" % (updated, empty))


if __name__ == "__main__":
    main()
