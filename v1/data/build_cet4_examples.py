# -*- coding: utf-8 -*-
"""为四级词汇词本批量生成英文例句（供连词成句练习使用）。

规则说明：
- 按词性、英文高频词白名单 + 中文释义语义分类选择句型模板，按词形哈希分配；
- 自动判定 a/an，动词细分不及物 / 互相动作 / 对人 / 反身 / 言语 / 心理 / 驾驶 / 实物宾语，
  避免缺宾语、乱补 something 等硬错误；
- 形容词按「修饰人 / 天气 / 事物」分类，副词按「方式 / 句子 / 地点静态 / 地点趋向 /
  地点不定 / 时间 / 频率 / 程度」分类，无法保证搭配时回退语法安全的词形入句模板；
- 目标词以原形出现一次，句子长度 4~10 个词块，适合连词成句点选拼句；
- 默认幂等只补空；--regenerate 仅重生成四级词汇词本的例句。

用法：
    python v1/data/build_cet4_examples.py --dry-run
    python v1/data/build_cet4_examples.py --regenerate
"""

import argparse
import csv
import hashlib
import re
import sqlite3
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
CSV_PATH = ROOT / "v1" / "data" / "cet4_words.csv"
DB_PATH = ROOT / "v1" / "backend" / "v1.db"

# 名词语义类别 → 中文释义关键词
SEMANTIC_GROUPS = [
    ("person", ("父亲", "母亲", "人们", "人员", "老师", "学生", "工人", "朋友", "客人",
                "家人", "伙伴", "孩子", "儿童", "男人", "女人", "医生", "司机", "父母",
                "经理", "记者", "科学家", "乘客", "顾客", "邻居", "士兵", "农民",
                "人（", "者", "员", "师", "水手", "助手", "选手", "牧牛工", "技工",
                "艺术家", "作家", "画家", "音乐家", "专家", "发明家")),
    ("animal", ("猫", "狗", "鸟", "鱼", "马", "母牛", "奶牛", "公牛", "牛群", "羊", "猪",
                "虎", "狮", "象", "野兽", "昆虫", "猴", "兔", "蛇", "熊猫", "斑马",
                "鸡", "鸭", "狼", "鼠", "熊", "鹿", "骆驼", "鲸", "海豚", "鹰",
                "蝴蝶", "蚂蚁", "蜜蜂", "宠物", "动物")),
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
]

# 动词：英文高频词白名单（按实际用法细分，优先级高于中文释义关键词）
VERB_EN_GROUPS = {
    "v_intransitive": {
        "go", "come", "sit", "look", "seem", "talk", "rise", "fall", "arrive",
        "sleep", "die", "happen", "appear", "disappear", "wait", "walk", "run",
        "jump", "swim", "fly", "breathe", "laugh", "cry", "shout", "stand", "lie",
        "leave", "depart", "fail", "succeed", "hesitate", "complain", "depend",
        "belong", "exist", "last", "grow", "burn", "melt", "freeze", "bloom",
        "gather", "return", "recover", "survive", "collapse", "explode", "tremble",
        "sway", "advance", "retire", "travel", "hurry", "listen", "stare", "glance",
        "nod", "smile", "frown", "cough", "sneeze", "yawn", "sweat", "bleed",
        "evaporate", "sink", "float", "shine", "sparkle", "ring", "echo", "remain",
        "stay", "rest", "relax", "exercise", "bathe", "shower", "originate",
        "emerge", "vanish", "wander", "stroll", "dash", "rush", "climb", "crawl",
        "roll", "slide", "drift", "bounce", "hop", "skip", "march", "pace",
        "sigh", "groan", "whisper", "murmur", "boast", "apologize", "agree",
        "disagree", "react", "respond", "consist", "occur", "result", "tend",
        "contribute", "refer", "aim", "strive", "struggle", "persist",
        "participate", "roar", "buckle", "shiver", "quiver", "shudder",
        "glare", "gaze", "peer", "peek", "weep", "sob", "chuckle", "giggle",
        "mutter", "grumble", "mumble", "stammer", "stutter", "yell", "scream",
        "shriek", "howl", "wail", "moan", "sniff", "snore", "blink", "wink",
        "squint", "stagger", "limp", "leap", "bound", "dive", "plunge", "soar",
        "glide", "hover", "bow", "kneel", "crouch", "recline", "faint", "doze",
        "nap", "muse", "ponder", "grieve", "mourn", "rejoice", "brag", "plead",
        "appeal", "protest", "object", "comply", "yield", "surrender", "shrug",
        "gesture", "signal", "beckon", "tiptoe", "wobble", "quack", "bark",
        "chirp", "hiss", "buzz", "hum", "clap", "knock", "tap", "stamp",
    },
    "v_mutual": {
        "kiss", "hug", "embrace", "greet", "salute", "touch", "meet", "support",
        "encourage", "comfort", "praise", "blame", "thank", "congratulate",
        "help", "fight",
    },
    "v_person": {
        "invite", "tell", "ask", "warn", "teach", "visit", "call", "advise",
        "remind", "persuade", "punish", "interview", "employ", "hire", "welcome",
        "follow", "pay", "surprise", "amaze", "bother", "disturb",
        "interrupt", "obey", "serve", "satisfy", "disappoint", "convince",
        "order", "request", "command", "forbid", "allow", "permit", "refuse",
        "reject", "accept", "choose", "elect", "nominate", "recommend", "trust",
        "protect", "rescue", "save", "defend", "attack", "hit", "strike",
    },
    "v_body": {
        "wash", "shave", "dress", "dry", "comb", "brush", "hurt", "enjoy",
        "behave", "introduce", "prepare", "hide", "relax", "present", "seat",
        "occupy", "express", "commit", "devote", "apply",
    },
    "v_say": {
        "say", "speak", "explain", "discuss", "mention", "describe", "repeat",
        "report", "announce", "declare", "suggest", "promise", "answer", "state",
        "claim", "argue", "debate", "summarize", "translate", "recite", "confirm",
        "deny", "admit", "propose", "request", "remark", "complain",
    },
    "v_mental": {
        "know", "think", "believe", "remember", "forget", "understand", "consider",
        "realize", "imagine", "expect", "hope", "like", "love", "hate", "prefer",
        "want", "wish", "mean", "guess", "doubt", "wonder", "learn", "study",
        "recognize", "appreciate", "value", "respect", "admire", "fear", "dread",
        "agree", "notice", "observe", "predict", "assume", "suppose", "estimate",
    },
    "v_drive_vehicle": {
        "steer", "drive", "ride", "sail", "pilot", "navigate", "operate",
    },
    "v_drive_manage": {
        "direct", "manage", "control", "handle", "lead", "command", "conduct",
        "govern", "regulate", "administer", "guide", "supervise", "run",
    },
    "v_object": {
        "lock", "clean", "repair", "fix", "buy", "sell", "carry", "hold", "put",
        "place", "open", "close", "use", "make", "build", "write", "read", "eat",
        "drink", "cut", "break", "paint", "cover", "fill", "empty", "lift", "drop",
        "throw", "catch", "keep", "save", "spend", "wear", "pick", "check", "test",
        "measure", "weigh", "count", "draw", "sing", "play", "take", "give", "get",
        "find", "show", "bring", "send", "receive", "accept", "offer", "return",
        "move", "push", "pull", "turn", "shake", "hang", "tie", "fasten", "load",
        "unload", "pack", "unpack", "fold", "iron", "polish", "scrub", "sweep",
    },
}

# 词形特殊、难以套统一宾语模板的动词，回退词形入句模板保证语法干净
VERB_EN_EXCLUDE = {
    "be", "am", "is", "are", "was", "were", "been", "being",
    "dispose", "consist", "comment", "account", "cope", "deal", "part",
}

# 动词：明显不及物的中文释义关键词（白名单之后按中文兜底）
INTRANSITIVE_HINTS = (
    "睡觉", "入睡", "到达", "发生", "死亡", "升起", "落下", "出现", "消失", "停留",
    "等待", "行走", "奔跑", "跳跃", "游泳", "飞行", "呼吸", "大笑", "哭泣", "喊叫",
    "坐下", "站立", "躺下", "离开", "出发", "失败", "成功", "犹豫", "抱怨", "依赖",
    "属于", "存在", "持续", "增长", "减少", "漂浮", "下沉", "上升", "下降", "闪烁",
    "燃烧", "融化", "结冰", "生长", "开花", "聚集", "分散", "返回", "恢复", "幸存",
    "倒塌", "爆炸", "破裂", "漏水", "滴落", "颤动", "摇摆", "前进", "退后", "赶来",
    "前往", "走来", "跑去", "说话", "似乎", "看起来", "倾听", "微笑", "点头",
)

# 动词：按中文释义细分的宾语类型关键词
VERB_OBJ_HINTS = (
    ("v_person", ("邀请", "告诉", "询问", "警告", "教", "拜访", "感谢", "祝贺",
                  "提醒", "说服", "鼓励", "安慰", "建议", "允许", "拒绝", "保护",
                  "营救", "保卫", "攻击", "跟随", "带领", "雇用", "采访", "陪伴",
                  "等候", "责备", "惩罚", "推荐", "通知")),
    ("v_mutual", ("互相", "彼此", "亲吻", "拥抱", "握手", "问候")),
    ("v_body", ("自己", " oneself", "梳洗", "刮胡子", "穿衣", "打扮", "洗澡")),
    ("v_say", ("解释", "说明", "讨论", "提到", "描述", "重复", "报告", "宣布",
               "声称", "承诺", "回答", "陈述", "翻译", "背诵", "确认", "否认")),
    ("v_mental", ("相信", "记得", "想起", "忘记", "理解", "认为", "考虑", "意识",
                  "想象", "期待", "希望", "喜欢", "爱", "讨厌", "想要", "意味",
                  "猜测", "怀疑", "知道", "欣赏", "尊重", "钦佩", "害怕", "观察")),
    ("v_drive", ("驾驶", "掌舵", "操纵", "控制", "管理", "指挥", "领导", "引导",
                 "导航", "支配", "调节")),
    ("v_object", ("锁", "清洗", "修理", "购买", "携带", "放置", "打开", "关闭",
                  "使用", "制造", "写", "读", "吃", "喝", "切", "涂", "覆盖",
                  "填满", "举起", "扔", "接住", "保存", "花费", "穿戴", "选择",
                  "检查", "测试", "测量", "称重", "数", "画", "唱", "演奏", "拿",
                  "给", "获得", "找到", "展示", "带来", "寄送", "收到", "提供",
                  "移动", "推", "拉", "转动", "悬挂", "捆", "装", "扫", "擦")),
)

# 形容词：修饰人 / 修饰物的中文释义关键词
ADJ_PERSON_HINTS = (
    "知道", "明白", "意识", "害怕", "高兴", "快乐", "悲伤", "疲惫", "疲倦", "生气",
    "愤怒", "感兴趣", "满意", "担心", "焦虑", "惊讶", "困惑", "迷惑", "诚实", "善良",
    "聪明", "机智", "勤奋", "友好", "耐心", "勇敢", "孤独", "健康", "忙碌", "无聊",
    "兴奋", "紧张", "羞愧", "骄傲", "感激", "失望", "绝望", "同情", "体贴", "慷慨",
    "自私", "粗心", "细心", "严肃", "温和", "亲切", "清醒", "自由", "舒适", "年轻",
    "年老", "漂亮", "英俊", "强壮", "虚弱", "愚蠢", "迟钝", "敏捷", "成熟", "天真",
    "谨慎", "鲁莽", "可靠", "负责", "忠诚", "虚伪", "真诚", "礼貌", "粗鲁", "活泼",
    "安静的", "孤单", "激动", "忧虑", "烦闷", "满足", "确信", "熟悉", "陌生", "惊恐",
)
ADJ_WEATHER_HINTS = (
    "阴冷", "寒冷", "炎热", "酷热", "温暖", "凉爽", "晴朗", "多云", "闷热",
    "严寒", "凛冽", "暖和", "凉快", "阴沉", "潮湿的天气", "冷的", "凉的", "热的",
)
ADJ_THING_HINTS = (
    "重要", "必要", "有用", "无用", "困难", "容易", "简单", "复杂", "昂贵", "便宜",
    "干净", "肮脏", "整齐", "安全", "危险", "美丽", "丑陋", "巨大", "微小", "高大",
    "低矮", "崭新", "陈旧", "漫长", "短暂", "宽阔", "狭窄", "深厚", "浅薄", "光滑",
    "粗糙", "干燥", "潮湿", "清晰", "模糊", "准确", "正确", "错误", "完整", "破碎",
    "明亮", "黑暗", "遥远", "附近", "吵闹", "拥挤",
    "沉重", "轻盈", "坚硬", "柔软", "迅速", "缓慢", "突然", "逐渐", "普通", "特殊",
    "常见", "罕见", "流行", "过时", "现代", "古老", "传统", "正式", "合法", "非法",
    "公平", "合理", "可能", "确定", "明显", "公开", "私人", "免费", "实际", "抽象",
    "具体", "主要", "次要", "基本", "额外", "充足", "丰富", "贫乏", "稳定", "灵活",
    "坚固", "脆弱", "耐用", "方便", "不便", "实用", "美观", "乏味", "有趣", "光滑",
    "锋利", "钝", "满满", "空荡", "高档", "廉价", "豪华", "简朴", "严重", "轻微",
)

# 副词：方式副词 / 句子副词
ADV_MANNER_HINTS = (
    "慢慢地", "仔细地", "快速地", "迅速地", "安静地", "悲伤地", "高兴地", "大声地",
    "轻轻地", "认真地", "容易地", "突然地", "平稳地", "清楚地", "小心地", "温柔地",
    "粗暴地", "自然地", "自由地", "直接地", "私下地", "公开地", "勇敢地", "耐心地",
    "匆忙地", "熟练地", "努力地", "刻苦地", "舒服地", "紧紧地", "深深地", "远远地",
    "高高地", "低低地", "早早地", "迟地", " smoothly", "roughly", "boldly",
    "精力充沛地", "热心地", "艺术方面地", "随意地", "用电子方法", "适当地",
)
ADV_SENTENCE_HINTS = (
    "基本上", "实际上", "事实上", "通常", "一般", "大概", "显然", "明显", "尤其",
    "特别", "确实", "最终", "终于", "幸运地", "不幸地", "当然", "无疑", "可能",
    "或许", "总的来说", "总之", "相反", "同样", "此外", "同时", "然而", "因此",
    "相应地", "据说", "诚然", "不管怎样", "首先", "事先", "顺便", "归根结底",
)
ADV_PLACE_STATIVE_HINTS = (
    "在这里", "在那里", "国外", "到国外", "在楼上", "往楼上", "在楼下", "顺楼梯",
    "外面", "里面", "室内", "室外", "在岸上", "在船上", "在近处",
)
ADV_PLACE_NOWHERE_HINTS = ("无处", "哪里都不")
ADV_PLACE_ANYWHERE_HINTS = ("任何地方", "任何地点")
ADV_PLACE_EVERYWHERE_HINTS = ("到处", "各处")
ADV_PLACE_SOMEWHERE_HINTS = ("在某处", "某个地方", "某处")
ADV_PLACE_MOTION_HINTS = (
    "向前", "向后", "往后", "向左", "向右", "向远处", "离开", "离去", "向下地",
    "往上", "往下", "回家", "向岸上", "朝前", "向外", "向内",
)
ADV_PLACE_ANY_HINTS = ("在某处", "任何地方", "到处", "无处", "某个地方", "任何地点")
ADV_TIME_HINTS = (
    "今天", "昨天", "明天", "现在", "当时", "很快", "以前", "以后", "随后", "永远",
    "最近", "后来", "先前", "目前", "今晚", "今早", "明年", "去年", "立刻", "马上",
    "不久", "从前", "同时", "终于", "最终", "一度", "曾经",
)
ADV_FREQ_HINTS = (
    "总是", "从不", "决不", "常常", "经常", "通常", "有时", "不常", "很少", "偶尔",
    "频繁", "一直", "屡次", "每次", "再", "又", "再一次",
)
ADV_DEGREE_HINTS = (
    "很", "太", "相当", "颇", "非常", "极其", "十分", "特别", "略微", "有点",
    "足够", "如此", "几乎", "完全", "特别地", "相当地", "充分地", "极大地",
)

# 副词英文白名单：地点 / 时间 / 频率 / 程度（优先级高于中文关键词）
ADV_EN_GROUPS = {
    "adv_place_nowhere": {"nowhere"},
    "adv_place_somewhere": {"somewhere", "elsewhere"},
    "adv_place_anywhere": {"anywhere"},
    "adv_place_everywhere": {"everywhere"},
    "adv_place_motion": {
        "away", "back", "ahead", "forward", "onward", "backward", "backwards",
        "forth", "outward", "inward", "sideways", "downwards", "upwards", "off",
    },
    "adv_place_stative": {
        "here", "there", "abroad", "downtown", "upstairs", "downstairs",
        "inside", "outside", "nearby", "indoors", "outdoors",
        "ashore", "aboard",
    },
    "adv_time": {
        "today", "yesterday", "tomorrow", "now", "then", "soon", "ago",
        "afterward", "afterwards", "forever", "recently", "later", "earlier",
        "currently", "tonight", "immediately", "instantly", "once", "anew",
    },
    "adv_sentence": {
        "basically", "actually", "generally", "finally", "eventually", "fortunately",
        "unfortunately", "certainly", "probably", "perhaps", "especially", "particularly",
        "indeed", "similarly", "however", "therefore", "moreover", "besides", "meanwhile",
        "admittedly", "allegedly", "anyway", "accordingly", "firstly", "beforehand",
        "overall", "moreover", "instead", "otherwise",
    },
    "adv_freq": {
        "always", "never", "often", "usually", "sometimes", "seldom", "rarely",
        "occasionally", "frequently", "constantly", "repeatedly", "again",
        "ever",
    },
    "adv_degree": {
        "very", "too", "quite", "rather", "fairly", "extremely", "really",
        "highly", "completely", "almost", "nearly", "slightly", "exceedingly",
        "so",
    },
}

# {a} 按目标词自动补 a/an；其余 {} 为目标词占位
TEMPLATES = {
    "animal": [
        "I saw {a} {} near the river yesterday.",
        "A small {} was resting under the tree.",
        "We watched {a} {} move slowly across the field.",
        "The children fed {a} {} in the park.",
    ],
    "person": [
        "I spoke with the {} about the new plan.",
        "The teacher asked the {} to join the discussion.",
        "We invited the {} to dinner last night.",
        "I met the {} at the train station.",
    ],
    "place": [
        "We walked near the {} after lunch.",
        "The old {} stands beside the river.",
        "I found a quiet corner inside the {}.",
        "They arrived at the {} early in the morning.",
    ],
    "food": [
        "We talked about the {} during dinner.",
        "My mother prepared the {} for the whole family.",
        "I would like to try the {} this evening.",
        "The taste of the {} reminded me of home.",
    ],
    "plant": [
        "We studied the {} in our science class.",
        "The rain helped the {} grow near the window.",
        "I saw the {} along the small garden path.",
        "People often use the {} to make paper and tools.",
    ],
    "object": [
        "This lesson teaches us about the {}.",
        "I noticed the {} on the shelf in the room.",
        "We use the {} in our daily work.",
        "The teacher showed the {} to the whole class.",
    ],
    "time": [
        "We discussed the {} in class today.",
        "I remember the {} as a very busy period.",
        "The plan was finished before the {}.",
        "She wrote down the {} in her notebook.",
    ],
    "n": [
        "The teacher explained the {} in class today.",
        "I want to learn more about the {}.",
        "We often talk about the {} in daily life.",
        "I learned something new about the {} today.",
    ],
    "v_transitive": [
        "We can {} something together after school.",
        "They plan to {} it this weekend.",
        "I want to {} something new this afternoon.",
        "I hope to {} it before the summer ends.",
    ],
    "v_intransitive": [
        "We can {} together after school.",
        "They plan to {} this weekend.",
        "It is helpful to {} every day.",
        "I hope to {} before the summer ends.",
    ],
    "v_mutual": [
        "We saw them {} each other at the station.",
        "They plan to {} each other again next week.",
        "It is natural to {} each other after a long trip.",
        "The children like to {} each other in the yard.",
    ],
    "v_person": [
        "I hope to {} my friend this afternoon.",
        "They plan to {} the teacher after class.",
        "It is kind to {} a friend in trouble.",
        "We can {} the children together after school.",
    ],
    "v_body": [
        "I hope to {} myself before the summer ends.",
        "They plan to {} themselves this weekend.",
        "It is helpful to {} yourself every morning.",
        "We can {} ourselves together after school.",
    ],
    "v_say": [
        "We can {} the plan together after school.",
        "They plan to {} the story this weekend.",
        "I hope to {} the answer before the summer ends.",
        "It is helpful to {} the idea in class.",
    ],
    "v_mental": [
        "I cannot {} the answer without help.",
        "We can {} the story together after school.",
        "It is easy to {} the lesson this weekend.",
        "They plan to {} the idea carefully.",
    ],
    "v_drive_vehicle": [
        "I learned to {} the car on the quiet road.",
        "They plan to {} the boat across the river.",
        "It is not easy to {} in the rain.",
        "He tried to {} the ship into the harbor.",
    ],
    "v_drive_manage": [
        "It is not easy to {} a team well.",
        "We can {} the discussion together after school.",
        "They plan to {} the project this weekend.",
        "It is helpful to {} the plan carefully.",
    ],
    "v_object": [
        "I hope to {} it before the summer ends.",
        "They plan to {} it this weekend.",
        "We can {} it together after school.",
        "It is useful to {} it in our work.",
    ],
    "adj_person": [
        "She felt very {} after the long trip.",
        "The young man seems {} to everyone.",
        "I was {} when I heard the news.",
        "My friend looked {} during the talk.",
    ],
    "adj_weather": [
        "The morning air felt {} near the river.",
        "It became {} during the evening.",
        "We walked outside because the day was {}.",
        "The wind felt {} when we left school.",
    ],
    "adj_thing": [
        "The old book looks very {}.",
        "This question is {} and easy to understand.",
        "We found the room {} and comfortable.",
        "The small garden became {} in spring.",
    ],
    "adj_neutral": [
        "The teacher asked us to explain {}.",
        "We learned the word {} in this lesson.",
        "The word {} appears in the first sentence.",
        "Please circle {} in the short passage.",
    ],
    "adv_manner": [
        "She finished the work {} and went home.",
        "He spoke {} during the meeting.",
        "The children ran {} across the yard.",
        "We waited {} for the train to arrive.",
    ],
    "adv_sentence": [
        "We {} use this word in daily English.",
        "She {} agrees with the teacher's idea.",
        "This is {} a useful way to learn.",
        "I {} remember the story from childhood.",
    ],
    "adv_place_stative": [
        "We spent the afternoon {} with our friends.",
        "The students were reading {} in the evening.",
        "It is very quiet {} after dark.",
        "I have lived {} for three years.",
    ],
    "adv_place_motion": [
        "The children ran {} when the bell rang.",
        "She walked {} along the narrow path.",
        "We decided to move {} before winter.",
        "The train began to move {} in the morning.",
    ],
    "adv_place_nowhere": [
        "There was {} to sit in the crowded room.",
        "They had {} to go after dinner.",
        "I found {} to rest near the river.",
        "The children had {} to play in the rain.",
    ],
    "adv_place_somewhere": [
        "We went {} during the holiday.",
        "She left her bag {} in the room.",
        "I hope to live {} near the sea.",
        "The children played {} after school.",
    ],
    "adv_place_anywhere": [
        "You can sit {} in this room.",
        "You can go {} during the break.",
        "You can put the book {} on the shelf.",
        "We can work {} in the library.",
    ],
    "adv_place_everywhere": [
        "The children ran {} across the yard.",
        "We looked for the dog {} after lunch.",
        "I saw old books {} in the house.",
        "She searched {} for the missing letter.",
    ],
    "adv_time": [
        "We discussed the plan {} at school.",
        "The teacher wrote the word on the board {}.",
        "I read the short story {} at home.",
        "They finished the work together {}.",
    ],
    "adv_freq": [
        "I {} read English after breakfast.",
        "She {} walks to school in the morning.",
        "We {} have dinner at seven.",
        "The children {} play in the park.",
    ],
    "adv_degree": [
        "The story is {} interesting.",
        "The old book seems {} useful.",
        "This question seems {} difficult.",
        "We waited {} long for the bus.",
    ],
    "adv_neutral": [
        "We learned the word {} in this lesson.",
        "The word {} appears in the first sentence.",
        "Please circle {} in the short passage.",
        "The teacher wrote {} on the board.",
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

# 不发音 h / 发 /juː/ 的 a/an 例外
AN_WORDS = {"hour", "honest", "honor", "honour", "heir", "herb", "homage"}
A_PRONOUNCE_YOU = {
    "university", "uniform", "union", "unique", "unit", "universal", "user",
    "usual", "useful", "utility", "european", "europe", "one", "once",
}


def indefinite_article(word: str) -> str:
    w = word.lower()
    if w in AN_WORDS:
        return "an"
    if w in A_PRONOUNCE_YOU:
        return "a"
    return "an" if w[:1] in "aeiou" else "a"


def has_any(text: str, keywords) -> bool:
    return any(kw in text for kw in keywords)


def semantic_group(word: str, pos: str, translation: str) -> str:
    """按英文高频词白名单、词性与中文语义关键词判定模板类别。"""
    w = word.lower()
    if pos == "v":
        if not translation.strip() or translation.startswith("<") or w in VERB_EN_EXCLUDE:
            return "fallback"
        for key, words in VERB_EN_GROUPS.items():
            if w in words:
                return key
        for key, keywords in VERB_OBJ_HINTS:
            if has_any(translation, keywords):
                return key
        return "v_intransitive" if has_any(translation, INTRANSITIVE_HINTS) else "v_transitive"
    if pos == "adv":
        for key, words in ADV_EN_GROUPS.items():
            if w in words:
                return key
        if has_any(translation, ADV_PLACE_NOWHERE_HINTS):
            return "adv_place_nowhere"
        if has_any(translation, ADV_PLACE_ANYWHERE_HINTS):
            return "adv_place_anywhere"
        if has_any(translation, ADV_PLACE_EVERYWHERE_HINTS):
            return "adv_place_everywhere"
        if has_any(translation, ADV_PLACE_SOMEWHERE_HINTS):
            return "adv_place_somewhere"
        if has_any(translation, ADV_PLACE_STATIVE_HINTS):
            return "adv_place_stative"
        if has_any(translation, ADV_PLACE_MOTION_HINTS):
            return "adv_place_motion"
        if has_any(translation, ADV_MANNER_HINTS):
            return "adv_manner"
        if has_any(translation, ADV_SENTENCE_HINTS):
            return "adv_sentence"
        if has_any(translation, ADV_TIME_HINTS):
            return "adv_time"
        if has_any(translation, ADV_FREQ_HINTS):
            return "adv_freq"
        if has_any(translation, ADV_DEGREE_HINTS):
            return "adv_degree"
        return "adv_neutral"
    if pos == "n":
        for key, keywords in SEMANTIC_GROUPS:
            if has_any(translation, keywords):
                return key
        return "n"
    if pos == "adj":
        if has_any(translation, ADJ_PERSON_HINTS):
            return "adj_person"
        if has_any(translation, ADJ_WEATHER_HINTS):
            return "adj_weather"
        if has_any(translation, ADJ_THING_HINTS):
            return "adj_thing"
        return "adj_neutral"
    return pos if pos in TEMPLATES else "fallback"


def pick_template(word: str, pos: str, translation: str) -> tuple:
    """返回 (例句, 是否使用 {a} 冠词占位)。"""
    group = semantic_group(word, pos, translation)
    pool = TEMPLATES.get(group) or TEMPLATES["fallback"]
    digest = hashlib.sha256((word + "|" + group).encode("utf-8")).digest()
    raw = pool[digest[0] % len(pool)]
    uses_article = "{a}" in raw
    return raw.replace("{a}", indefinite_article(word)).format(word), uses_article


def article_ok(sentence: str) -> bool:
    """校验句中 a/an 与后接词发音一致。"""
    for m in re.finditer(r"\b(a|an)\s+([A-Za-z]+)", sentence, re.IGNORECASE):
        art, nxt = m.group(1).lower(), m.group(2).lower()
        if art == "a" and nxt in A_PRONOUNCE_YOU:
            continue
        if art == "an" and nxt in AN_WORDS:
            continue
        expect = "an" if (nxt[0] in "aeiou" and nxt not in A_PRONOUNCE_YOU) or nxt in AN_WORDS else "a"
        if art != expect:
            return False
    return True


def valid_example(word: str, sentence: str, uses_article: bool = False) -> bool:
    """校验目标词原形出现一次、词块数适中、不含中文与未替换占位符。"""
    tokens = sentence.split()
    if not (4 <= len(tokens) <= 10):
        return False
    if "{" in sentence or "}" in sentence or re.search(r"[\u4e00-\u9fff]", sentence):
        return False
    if uses_article and word.lower() not in ("a", "an") and not article_ok(sentence):
        return False
    pattern = re.compile(r"(?<![A-Za-z])" + re.escape(word) + r"(?![A-Za-z])", re.IGNORECASE)
    return len(pattern.findall(sentence)) == 1


def main():
    parser = argparse.ArgumentParser(description="为四级词汇批量生成连词成句例句")
    parser.add_argument("--dry-run", action="store_true", help="只统计与预览，不写文件")
    parser.add_argument("--regenerate", action="store_true", help="重生成全部四级词汇例句")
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
        if row[example_idx].strip() and not args.regenerate:
            continue
        word = row[0].strip()
        sentence, uses_article = pick_template(word, row[pos_idx].strip(), row[trans_idx])
        if not valid_example(word, sentence, uses_article):
            sentence = TEMPLATES["fallback"][0].format(word)
            uses_article = False
        if not valid_example(word, sentence, uses_article):
            raise ValueError("例句生成失败：%s -> %s" % (word, sentence))
        planned[word] = sentence

    print("CSV 词条 %d 条，%s %d 条" %
          (len(rows), "重生成" if args.regenerate else "待补例句", len(planned)))
    for w in ("kiss", "steer", "here", "there", "abroad", "away", "everywhere",
              "today", "often", "very", "go", "sit", "invite", "wash", "explain",
              "eagle", "aware", "residential", "purposeful", "condemn", "trace", "basically"):
        if w in planned:
            print("  核对：%s -> %s" % (w, planned[w]))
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
        if args.regenerate:
            cur = conn.execute(
                "UPDATE words SET example = ? WHERE wordbooks_id = 3 AND word = ?",
                (sentence, word),
            )
        else:
            cur = conn.execute(
                "UPDATE words SET example = ? WHERE wordbooks_id = 3 AND word = ? AND (example IS NULL OR example = '')",
                (sentence, word),
            )
        updated += cur.rowcount
    conn.commit()
    empty = conn.execute(
        "SELECT COUNT(*) FROM words WHERE wordbooks_id = 3 AND (example IS NULL OR example = '')"
    ).fetchone()[0]
    conn.close()
    print("SQLite 更新 %d 条，四级词汇剩余空例句 %d 条" % (updated, empty))


if __name__ == "__main__":
    main()
