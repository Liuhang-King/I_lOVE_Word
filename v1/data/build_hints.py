# -*- coding: utf-8 -*-
"""为「四级词汇」生成形象/构词助记（meaning_hint），避免直接照搬中文义项泄题。

分层策略：
1. 继承公共示例词本中已手工写好的高质量形象助记
2. 高频词 / 源库缺义项词使用手写形象助记
3. 可拆词按「前缀 + 词根/词干 + 后缀」生成画面化构词提示
4. 其余按词性 + 语义大类生成间接画面提示
5. 泄题检测：与中文释义出现 2 字以上连续重合时，降级为纯词形提示

用法：
    python v1/data/build_hints.py
"""

import csv
import json
import re
import sqlite3
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SOURCE = Path(r"D:\Learn English\app\data\words.json")
SAMPLE_CSV = ROOT / "data" / "sample_dict.csv"
OUT_CSV = ROOT / "v1" / "data" / "cet4_words.csv"
DBS = [ROOT / "v1" / "backend" / "v1.db", ROOT / "backend" / "app.db"]
BOOK_NAME = "四级词汇"

# ---------------------------------------------------------------------------
# 词形构件：中文提示一律描述画面/动作，不直接照搬中文义项
# ---------------------------------------------------------------------------
PREFIXES = [
    ("counter", "对着来", "迎面抵住另一股力"),
    ("inter", "两边之间", "在两者之间来回搭桥"),
    ("trans", "跨过去", "从这一头扛到那一头"),
    ("super", "更高一层", "叠到顶上再高一截"),
    ("under", "垫在底下", "藏在下层托着"),
    ("over", "盖过头顶", "越过界限或多出一截"),
    ("semi", "只到半程", "切到一半就停住"),
    ("multi", "好多份", "一大堆叠在一起"),
    ("micro", "很小", "小到要凑近了看"),
    ("macro", "很大", "大到要退远了看"),
    ("tele", "隔得远", "隔着老远传过来"),
    ("anti", "反着来", "顶着某物往相反方向使劲"),
    ("auto", "靠自己", "不用外力，自己转起来"),
    ("pre", "提前一步", "把时间线往前挪"),
    ("post", "随后一步", "把时间线往后挪"),
    ("fore", "最前头", "站到队伍最前面"),
    ("mid", "正中间", "卡在两端之间"),
    ("dis", "拆开", "把整体分开或翻到反面"),
    ("mis", "走偏", "差了一点没对准"),
    ("non", "划到圈外", "归到「不是」那一栏"),
    ("out", "往外", "从里头推到外面"),
    ("sub", "在下面", "压在下层的一层"),
    ("re", "再来一遍", "绕回原处重新走"),
    ("un", "翻到反面", "把原来是的那层揭掉"),
    ("im", "往里贴", "紧贴着词根，或把肯定翻过来"),
    ("in", "往里收", "跨过边界进到里侧"),
    ("ex", "向外去", "从里头走出去，或已经退场"),
    ("en", "放进状态", "把某物装进一种状态里"),
    ("em", "包进状态", "被一层东西裹住"),
    ("de", "往下剥", "往下压，或把一层揭掉"),
    ("con", "聚一处", "散开的都收到一块儿"),
    ("com", "合一块", "几股并到一起"),
    ("pro", "往前推", "朝前头送出一步"),
    ("ab", "离开原处", "从原来的位置挪开"),
    ("ad", "朝它靠", "往某个目标凑过去"),
    ("be", "裹上状态", "给词根披上一层状态"),
    ("up", "往上抬", "往高处提起来"),
    ("down", "往下落", "往低处沉下去"),
    ("with", "相抵", "两股力顶在一起"),
    ("bi", "成双", "两份并排出现"),
    ("tri", "三份", "三样排成一列"),
    ("co", "一同", "并排搭伙"),
    ("circum", "绕一圈", "沿着外围兜了一个圈"),
    ("intro", "往里引", "带头引进门里"),
    ("intra", "在内部", "不出边界，全在里侧"),
    ("extra", "超出外头", "多出到界线之外"),
    ("ultra", "越过极限", "一直推到寻常界限以外"),
    ("hyper", "过高", "比平常高出一大截"),
    ("hypo", "偏低", "压在平常线以下"),
    ("retro", "往回看", "倒着往回退一步"),
    ("self", "自身", "不靠别人，由自己发出"),
    ("bio", "生命", "和活着的迹象有关"),
    ("geo", "大地", "脚底下这一整片"),
    ("astro", "星辰", "抬头望见的天上"),
    ("hydro", "水", "和水流打交道"),
    ("aero", "空气", "在气流里穿行"),
    ("electro", "电", "顺着线路传走的那一股"),
    ("thermo", "热", "带着温度在变"),
    ("poly", "许多", "好些个凑在一起"),
    ("omni", "全都", "四面八方都网进去"),
    ("pan", "遍及各处", "铺开到每一角"),
    ("mono", "单一", "只留一条线、一个音"),
    ("equi", "等长", "两边拉得一样齐"),
    ("homo", "同类", "归到一模一样的那一组"),
    ("hetero", "不同类", "偏偏混进别的那一组"),
    ("syn", "一起合", "几股同时拧成一股"),
    ("sym", "一同", "两边对称地靠着"),
    ("para", "在旁边", "贴着主线另开一道"),
    ("dia", "穿过", "从这一头斜穿到那一头"),
    ("peri", "绕周围", "沿着边缘转一圈"),
    ("vice", "副手", "站在正位旁边顶班"),
    ("col", "同一处", "并到一处收拢"),
    ("cor", "一同", "几股合在一起"),
    ("ob", "迎面顶", "对着目标压过去"),
    ("op", "正对着", "面对面挡在跟前"),
    ("sup", "从下面顶", "在底下托着往上送"),
    ("sur", "盖在上", "从上面覆过去"),
    ("off", "离开", "从原处脱开"),
    ("by", "在近旁", "顺着边儿擦过去"),
    ("neo", "新", "刚翻出的新一页"),
    ("proto", "最初", "排在最前头的那个原型"),
]

SUFFIXES = [
    ("ation", "把动作收成一件名词"),
    ("ition", "把过程收成一件名词"),
    ("sion", "把动作收成一件名词"),
    ("tion", "把动作收成一件名词"),
    ("ment", "把状态固定成一件东西"),
    ("ness", "把性质裹成一层程度"),
    ("ity", "把性质收成一种抽象"),
    ("able", "带「做得了」的味道"),
    ("ible", "带「做得了」的味道"),
    ("less", "把那层东西拿走"),
    ("ful", "装得满满当当"),
    ("ous", "身上带着这种气息"),
    ("ive", "有一股往前推的劲"),
    ("ish", "带一点这种味道"),
    ("al", "归到这一类里"),
    ("ic", "带着这一类的特征"),
    ("ist", "指做这件事的那个人"),
    ("ism", "指一整套做法或主张"),
    ("or", "指做这个动作的一方"),
    ("er", "指做这个动作的一方"),
    ("ward", "面朝那个方向"),
    ("wise", "按那种方式来看"),
    ("ize", "把它做成那种样子"),
    ("ise", "把它做成那种样子"),
    ("ify", "一层层做成那种性质"),
    ("ly", "把这个状态铺到动作上"),
    ("ing", "动作还正在进行"),
    ("ed", "动作已经落定"),
    ("est", "堆到最高一级"),
    ("ation", "把动作收成一件名词"),
    ("ance", "把状态收成一件名词"),
    ("ence", "把状态收成一件名词"),
    ("ancy", "把状态收成一件名词"),
    ("ency", "把状态收成一件名词"),
    ("ant", "指做这件事的一方"),
    ("ent", "指做这件事的一方"),
    ("ial", "归到这一类里"),
    ("ual", "归到这一类里"),
    ("ious", "身上带着这种气息"),
    ("eous", "身上带着这种气息"),
    ("ative", "有一股往前推的劲"),
    ("itive", "有一股往前推的劲"),
    ("ary", "和这一路有关"),
    ("ory", "和这一路有关"),
    ("ate", "把它做成那种样子"),
    ("ess", "把性质收成一种抽象"),
    ("dom", "圈出一片自管的范围"),
    ("hood", "裹上一段人生阶段"),
    ("ship", "指这一段关系或身份"),
    ("some", "带着一点这种味道"),
    ("like", "像那一类那样"),
    ("wards", "面朝那个方向"),
    ("ways", "顺着那种路子"),
]

ROOTS = [
    ("spect", "把目光投过去看"),
    ("spic", "把目光投过去看"),
    ("vis", "眼睛扫过的那一瞬"),
    ("vid", "眼前看得见的"),
    ("aud", "侧起耳朵去接"),
    ("phon", "耳朵接住的声响"),
    ("son", "响出来的一串音"),
    ("port", "扛着往别处走"),
    ("fer", "从一处带到另一处"),
    ("mit", "把东西打发过去"),
    ("miss", "把东西打发过去"),
    ("ject", "朝前抛出去"),
    ("duct", "牵着往前引"),
    ("duc", "牵着往前引"),
    ("tract", "往自己这边拽"),
    ("pel", "从背后推一把"),
    ("puls", "一下一下地推"),
    ("vert", "拧个方向"),
    ("vers", "拧个方向"),
    ("flect", "折出一道弯"),
    ("flex", "折出一道弯"),
    ("rupt", "啪地裂开"),
    ("frag", "碎成好几块"),
    ("fract", "碎成好几块"),
    ("struct", "一块块垒起来"),
    ("form", "捏出个轮廓"),
    ("pos", "稳稳搁下"),
    ("pon", "稳稳搁下"),
    ("sid", "坐下来定住"),
    ("sist", "立在那儿不动"),
    ("stat", "立在那儿不动"),
    ("stant", "立在那儿不动"),
    ("pend", "悬着挂住"),
    ("pens", "悬着挂住"),
    ("ten", "攥在手心里"),
    ("tain", "攥住不放"),
    ("cap", "顶在最上头"),
    ("capit", "顶在最上头"),
    ("ped", "靠脚一步步走"),
    ("pod", "靠脚一步步走"),
    ("man", "靠手去摆弄"),
    ("chir", "靠手去摆弄"),
    ("cor", "从心里发出来"),
    ("cogn", "心里认得出来"),
    ("gnos", "心里认得出来"),
    ("sci", "分得清对错"),
    ("mem", "留在脑子里"),
    ("sens", "心里收到信号"),
    ("sent", "心里收到信号"),
    ("path", "心里被触动"),
    ("phil", "心里向着它"),
    ("soph", "想得透亮"),
    ("cred", "愿意相信"),
    ("fid", "把心交出去"),
    ("voc", "张口喊出来"),
    ("clam", "张口喊出来"),
    ("dict", "把话讲出来"),
    ("log", "把话理成条理"),
    ("graph", "笔尖留下痕迹"),
    ("scrib", "笔尖划过纸面"),
    ("script", "笔尖划过纸面"),
    ("leg", "照着条文来"),
    ("lect", "挑出来读"),
    ("norm", "照着尺子量"),
    ("reg", "拉成直线管起来"),
    ("rect", "拉直校正"),
    ("greg", "凑成一堆"),
    ("serv", "守着不放"),
    ("viv", "有气息在里头"),
    ("vit", "有气息在里头"),
    ("gen", "生出来的根源"),
    ("nov", "刚冒出来"),
    ("mort", "生命走到收尾"),
    ("ann", "一年转一轮"),
    ("chron", "顺着时间线走"),
    ("terr", "脚底下的土地"),
    ("aqu", "和水打交道"),
    ("sol", "晒得到光"),
    ("lun", "夜里那一轮"),
    ("luc", "透出亮来"),
    ("lum", "透出亮来"),
    ("clar", "亮到看得清"),
    ("photo", "借着光留影"),
    ("therm", "带着温度"),
    ("migr", "换个地方安顿"),
    ("loc", "落在某个位置"),
    ("ven", "朝这边走来"),
    ("vent", "朝这边走来"),
    ("ced", "一步步走"),
    ("cess", "一步步走"),
    ("grad", "一级一级迈"),
    ("gress", "一级一级迈"),
    ("curr", "像水一样赶路"),
    ("cur", "来回转着照看"),
    ("flu", "像水一样淌过去"),
    ("fus", "一股脑倾出去"),
    ("clud", "把门合上"),
    ("clus", "把门合上"),
    ("bar", "横着挡一道"),
    ("oper", "动手做起来"),
    ("labor", "费力气做"),
    ("fact", "做出来的成品"),
    ("fect", "把它做成这样"),
    ("fic", "把它做成这样"),
    ("pur", "洗得干干净净"),
    ("san", "完好没损伤"),
    ("cid", "落下去、切开"),
    ("cis", "切下一刀"),
    ("tang", "手碰得到"),
    ("tact", "手碰得到"),
    ("corpor", "聚成一个整体"),
    ("clin", "把身子往一侧倾"),
    ("und", "像波浪一层层涌"),
    ("alt", "换个高度或样子"),
    ("part", "分出一块来"),
    ("sec", "顺次切下一段"),
    ("sequ", "一个紧跟着一个"),
    ("tempor", "跟着时辰走"),
    ("ord", "排出先后"),
    ("fin", "走到尽头"),
    ("init", "从起点开步"),
    ("termin", "划下边界"),
    ("fund", "垫在最底下的基础"),
    ("mont", "往上隆起的一座"),
    ("mar", "连成一片水"),
    ("torr", "干得发烫"),
    ("sic", "干到裂开"),
    ("plac", "平平地摆好"),
    ("ple", "填满或叠满"),
    ("plen", "装得满满"),
    ("vac", "空出来"),
    ("tegr", "拼回完整"),
    ("grat", "心里乐起来"),
    ("dul", "甜到心里"),
    ("magn", "大得显眼"),
    ("min", "小到细微"),
    ("brev", "短短一截"),
    ("fort", "硬扛得住"),
    ("val", "有力气"),
    ("pot", "能顶得住"),
    ("lax", "松开来"),
    ("strict", "拉得紧紧"),
    ("her", "黏住不放"),
    ("hes", "黏住不放"),
]

# 类别关键词 -> 间接画面描述（不含类别原词，避免与选项撞字）
CATEGORY_RULES = [
    (("猫", "狗", "鸟", "鱼", "马", "牛", "羊", "老虎", "狮子", "大象", "长颈鹿", "老鼠",
      "动物", "野兽", "昆虫", "猴子", "兔子", "蛇", "熊猫", "斑马"),
     "有生命、会自己动弹的那类，想想它跑起来或安静趴着时的样子"),
    (("树木", "花草", "树叶", "果实", "森林", "植物", "稻米", "小麦", "种子", "花朵", "青草"),
     "扎根在土里、慢慢生长的那类，想想它从发芽到长成的样子"),
    (("食品", "食物", "饭菜", "肉类", "面包", "饮料", "水果", "糖果", "餐点", "味道",
      "米饭", "咖啡", "茶水", "西瓜", "草莓", "奶酪", "冰淇淋"),
     "和端上桌、入口的那一类有关，想想它的气味与口感"),
    (("父亲", "母亲", "人们", "人员", "老师", "学生", "工人", "朋友", "客人", "家人",
      "伙伴", "孩子", "儿童", "男人", "女人", "医生", "司机", "父母"),
     "有血有肉、能说话做事的那类，想想某个人站在面前的样子"),
    (("房屋", "房间", "街道", "城市", "村庄", "国家", "广场", "商店", "学校", "医院",
      "楼房", "道路", "桥梁", "地方", "场所", "港口", "机场"),
     "有边界、能走进去或站在里头的那类空间，想想四周的景物"),
    (("书本", "纸张", "桌子", "椅子", "门扇", "窗户", "车辆", "船只", "机器", "衣服",
      "帽子", "鞋子", "杯子", "碗", "刀子", "工具", "器具", "物品"),
     "拿得起、放得下或能摆在某处的那类东西，想想它的轮廓和用途"),
    (("奔跑", "行走", "跳跃", "飞行", "游泳", "拿取", "放下", "推动", "拉扯", "观察",
      "倾听", "说话", "书写", "阅读", "购买", "赠送", "寻找", "询问", "回答", "学习",
      "教授", "打开", "关闭", "改变"),
     "闭眼把这套动作慢慢演一遍，留意手、脚和身体怎么配合"),
    (("快速", "缓慢", "高大", "低矮", "巨大", "微小", "众多", "稀少", "长短", "新旧",
      "美丽", "丑陋", "寒冷", "炎热", "沉重", "轻盈", "坚硬", "柔软", "明亮", "黑暗",
      "遥远", "附近"),
     "拿两样反差明显的东西并排一比，这种性质一下就显出来了"),
    (("时间", "日子", "夜晚", "年份", "月份", "星期", "早晨", "傍晚", "季节", "时刻", "钟点"),
     "顺着一条线往前数，想想它落在日程表上的哪一段"),
    (("一个", "两个", "三个", "一半", "成双", "数百", "数千", "数量", "多少"),
     "伸出手指点数一遍，把数量和具体物件绑在一起记"),
]

POS_HINT = {
    "n": "先读出它的音节，再挑一个具体物件或场景，把这幅画面安上去",
    "v": "先读出它的音节，再把它演成一个动作，留意身体怎么动",
    "adj": "先读出它的音节，再找两样反差明显的东西，把这种性质套上去",
    "adv": "先读出它的音节，再把它放进一句短句里，看它怎样修饰动作",
    "prep": "先读出它的音节，再摆两样东西，看它把谁和谁连起来",
    "pron": "先读出它的音节，再想想它替谁站到句子里",
    "conj": "先读出它的音节，再想想它把前后两截话怎么扣在一起",
    "det": "先读出它的音节，再想想它把某一样东西指得多确定",
    "": "先读出它的音节，再把这幅声音和某个具体画面绑在一起",
}

# 手工精修：高频词 + 源库缺义项词
CURATED = {
    "indoors": "in 往里 + doors 门扇：人已经跨过那道门，待在门背后的一侧",
    "outdoors": "out 向外 + doors 门扇：推开门扇，走到门外面去",
    "cell": "被一圈边界围住的小格子，像在一个圈圈里面",
    "giraffe": "脖子长到能探头够着高枝，身上还印着一块块斑纹",
    "zebra": "一身黑白条纹像披了道移动的路标，在草原上成群跑",
    "octopus": "八条腕足向四面摊开，像撑开的一把软伞",
    "watermelon": "滚圆的外皮带着深绿花纹，切开是一瓤红红的甜水",
    "strawberry": "红红的小果子上点着一粒粒籽，顶着一圈绿蒂",
    "mango": "黄澄澄的椭圆果子，剥开皮是软糯香甜的果肉",
    "pineapple": "一身菱形鳞甲，头顶还竖着一撮尖叶",
    "icecream": "甜奶冻成软软的一团，天热时握在手里会慢慢化",
    "clock": "圆圆的表盘上两根针滴滴答答转，提醒时间走过",
    "parents": "把孩子拉扯大的那两个人，一左一右守着家",
    "math": "纸上列着算式与数字，一步步推出结果",
    "unlucky": "偏偏赶上坏运道，像刚出门就一脚踩进水坑",
    "slowly": "像蜗牛挪步，一分一秒地磨过去",
    "quickly": "像箭离弦，一眨眼就到了另一头",
    "carefully": "手里捧着易碎的东西，一步一步放稳",
    "sadly": "低着头、嘴角往下撇，连说话都慢了半拍",
    "quietly": "踮着脚走路，连翻书都怕惊动旁边的人",
    "important": "分量重到不能随手搁下，得先给它腾出位置",
    "different": "并排摆开时，一眼就能挑出不一样的那道痕迹",
    "difficult": "像卡在半山腰的陡坡，得换几口气才攀得上去",
    "understand": "把散开的零件在脑子里拼成一台能转的机器",
    "remember": "把一幅画面收进抽屉，过些日子还能原样翻出来",
    "forget": "那张便签被风吹走，脑子里便空出一角",
    "possible": "门还留着一道缝，试着推一下未必推不开",
    "probably": "天边积了云，十有八九要落雨，但还没真下",
    "usually": "像每天固定经过的那条路，闭着眼也猜得到",
    "between": "两样东西中间留出的那道空隙",
    "among": "被一圈同伴围在当中，前后左右都有人",
    "through": "从一头穿进去、另一头钻出来，整个身子都过去了",
    "although": "前头先让一步，后头却把话锋拐了回来",
    "because": "顺着结果往回追，找到最初点亮的那个引信",
    "however": "话说到一半忽然转了个弯，换个方向往下走",
    "enough": "装到刚好齐平，再多一点就溢出来了",
    "common": "随手一抓就能碰到，随处可见不稀奇",
    "special": "在一堆寻常里被单独挑出来，自带一道光",
    "clear": "像擦干净的玻璃窗，一眼望过去不挡视线",
    "ready": "背包已经扣好，只等门外那一声招呼",
    "able": "手上有了趁手的家伙，这件事就做得来",
    "become": "一点点褪去旧模样，慢慢长成另一个样子",
    "happen": "没预约就撞上的那一桩事，像路上忽然飘来一阵雨",
    "decide": "在岔路口站定，把另外几条路先关掉",
    "choose": "摊开几样摆在眼前，伸手只拿走其中一样",
    "improve": "在原来的基础上再磨一道，比先前顺手些",
    "increase": "水位一格格往上涨，越过原先的刻线",
    "reduce": "把堆高的那一摞一层层拿掉，矮下去一截",
    "provide": "提前把需要的东西备齐，递到对方手边",
    "require": "少了这一样就办不成，非得把它补齐不可",
    "include": "把这一项也圈进名单里，一个都不落",
    "consider": "拿在手里翻来覆去掂量，不急着下结论",
    "suggest": "不替你拍板，只把一条路轻轻指给你看",
    "imagine": "闭上眼，在脑子里搭出一座还没存在的屋子",
    "realize": "原先蒙着的一层忽然掀开，啊，原来是这么回事",
    "explain": "把缠成一团线的来龙去脉，一根根捋直摆开",
    "describe": "不下判断，只把看见的样子一笔笔描出来",
    "support": "从底下稳稳托住，不让它往下塌",
    "achieve": "隔着一段路，终于把先前定下的那面旗插上去",
    "succeed": "试了几回之后，最后一道关总算被推开",
    "avoid": "看见前头有水洼，脚步先绕开半步",
    "allow": "把门拉开一条缝，点头放它过去",
    "against": "两股力顶在一起，谁也不肯先让",
    "without": "把随身那一样整个卸下，空着手往前走",
    "within": "画好的圈还没跨出去，人仍待在边界里头",
    "beyond": "越过那道看得见的线，继续往更远去",
    "through": "从一头穿进去、另一头钻出来，整个身子都过去了",
    "across": "贴着表面从这岸横着划到那岸",
    "behind": "挪到某人的后背那一侧，被挡住半边",
    "beside": "并排挨着站，肩膀几乎碰到一起",
    "except": "整堆里单独把这一样拎出来放在圈外",
    "unless": "先把这个条件悬起来，不满足就走另一条路",
    "until": "一直沿着这条线走，走到那个点才停",
    "since": "从那个起点算起，一路牵到现在",
    "during": "整段时间像一条袋子，把发生的事都装进去",
}

STOP_BIGRAMS = {
    "一个", "一种", "一类", "一样", "一些", "这层", "这类", "这套", "这两", "那样",
    "时候", "一带", "样子", "动作", "状态", "性质", "方式", "场景", "东西", "方向",
    "里面", "外面", "相对", "自己", "高度", "程度", "接触", "画面", "联想", "跨过",
    "过去", "出来", "进去", "起来", "下来", "一起", "一块", "一边", "前后", "中间",
    "手上", "手里", "眼前", "心里", "身上", "旁边", "那一", "这个", "某个", "具体",
    "有人", "生命", "那类", "几回", "半拍", "一瞬", "把门", "走开",
    "音节", "自己", "己的", "于自", "属于", "画面", "读准", "按音", "它自", "只属",
    "一幅", "一桩", "一件", "那幅", "体的", "具体", "的样", "样子", "清楚",
    "归到", "拼出", "构件", "一块", "先想", "想清", "把它", "它具", "着这",
    "这种", "这一", "来做", "一面", "分别", "两幅", "合起", "安上", "上去",
    "演成", "留意", "身体", "手脚", "哪段", "反差", "并排", "摆开", "顺着",
    "线条", "日程", "表里", "手指", "点数", "物件", "绑在", "起头",
}


def clean_text(s: str) -> str:
    return re.sub(r"\s+", " ", str(s or "")).strip()


def han_bigrams(text: str) -> set[str]:
    runs = re.findall(r"[\u4e00-\u9fff]+", text or "")
    bigrams = set()
    for run in runs:
        for i in range(len(run) - 1):
            bg = run[i:i + 2]
            if bg not in STOP_BIGRAMS:
                bigrams.add(bg)
    return bigrams


def is_leaking(hint: str, translations: list[str]) -> bool:
    hb = han_bigrams(hint)
    if not hb:
        return False
    for t in translations:
        if t and (hb & han_bigrams(t)):
            return True
    return False


def load_curated_from_csv() -> dict[str, str]:
    """继承公共示例词本中已手工写好的形象助记。"""
    result = {}
    if SAMPLE_CSV.is_file():
        with SAMPLE_CSV.open(encoding="utf-8-sig", newline="") as f:
            for row in csv.DictReader(f):
                w = clean_text(row.get("word", "")).lower()
                h = clean_text(row.get("meaning_hint", ""))
                if w and h:
                    result[w] = h
    return result


def parse_affixes(word: str, vocab: set[str]) -> str | None:
    """按前缀 + 词根/词干 + 后缀生成画面化构词提示。"""
    w = word.lower()
    rest = w
    prefix_cue = None
    suffix_cues = []
    prefixes = sorted(PREFIXES, key=lambda x: -len(x[0]))
    suffixes = sorted(SUFFIXES, key=lambda x: -len(x[0]))
    roots = sorted(ROOTS, key=lambda x: -len(x[0]))

    for prefix, label, image in prefixes:
        if rest.startswith(prefix) and len(rest) - len(prefix) >= 3:
            prefix_cue = f"{prefix}（{label}）"
            rest = rest[len(prefix):]
            break

    # 后缀最多剥两层（如 -ful + -ly）
    for _ in range(2):
        matched = False
        for suffix, image in suffixes:
            if rest.endswith(suffix) and len(rest) - len(suffix) >= 3:
                suffix_cues.insert(0, f"-{suffix}：{image}")
                rest = rest[:-len(suffix)]
                matched = True
                break
        if not matched:
            break

    cues = []
    # 词根必须在剩余部分开头，避免 personal 误命中 son 这类中间子串
    root_hit = next(
        ((r, img) for r, img in roots
         if rest.startswith(r) and (rest == r or len(rest) - len(r) >= 2)),
        None,
    )
    if root_hit:
        root, image = root_hit
        cues.append(f"{root}：{image}")
    elif (prefix_cue or suffix_cues) and rest in vocab:
        cues.append(f"{rest}（词干）：先把它具体的样子想清楚")
    else:
            compound = None
            for i in range(2, len(rest) - 1):
                left, right = rest[:i], rest[i:]
                if left in vocab and right in vocab and len(left) >= 2 and len(right) >= 2:
                    compound = (left, right)
                    break
            if compound:
                left, right = compound
                return f"{left} + {right}：把两幅画面并到一起，先分别想清楚再合起来记"
            # 前缀没有词根或词干佐证时撤回，避免误拆
            prefix_cue = None

    if prefix_cue:
        cues.insert(0, prefix_cue)
    cues.extend(suffix_cues)
    # 只有后缀没有词干/词根/前缀佐证时，提示过于单薄，交给类别画面
    if not prefix_cue and len(cues) == len(suffix_cues):
        return None
    if not cues:
        return None
    return " / ".join(cues) + "：按构件一块块拼出画面来记"


def category_image(pos: str, translations: list[str], word: str) -> str:
    text = translations[0] if translations else ""
    for keywords, image in CATEGORY_RULES:
        if any(k in text for k in keywords):
            return f"读准 {word} 的音节，再往这一类靠：{image}"
    return POS_HINT.get(pos, POS_HINT[""])


def pure_form_fallback(word: str) -> str:
    """纯词形提示：完全不含中文义项，用于泄题兜底。"""
    syllables = re.findall(r"[^aeiouy]*[aeiouy]+[^aeiouy]*", word.lower())
    rhythm = "-".join(syllables) if syllables else word
    return f"先按音节读 {word}（{rhythm}），再给它配一幅只属于自己的具体画面"


def build_hint(word: str, pos: str, translations: list[str], vocab: set[str],
               inherited: dict[str, str]) -> tuple[str, str]:
    key = word.lower()
    if key in inherited:
        hint = inherited[key]
        if not is_leaking(hint, translations):
            return hint, "继承"
    if key in CURATED:
        hint = CURATED[key]
        if not is_leaking(hint, translations):
            return hint, "精修"
    affix = parse_affixes(word, vocab)
    if affix and not is_leaking(affix, translations):
        return affix, "构词"
    cat = category_image(pos, translations, word)
    if not is_leaking(cat, translations):
        return cat, "类别"
    return pure_form_fallback(word), "词形兜底"


def main() -> None:
    with SOURCE.open(encoding="utf-8") as f:
        raw = json.load(f)
    inherited = load_curated_from_csv()
    vocab = {clean_text(x.get("word", "")).lower() for x in raw if clean_text(x.get("word", ""))}

    # 与 convert_cet4.py 一致的字段转换
    import sys
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from convert_cet4 import FALLBACK_ZH, CSV_HEADER, split_translations

    rows = []
    stats = {}
    leak_fixed = 0
    seen = set()
    for item in raw:
        word = clean_text(item.get("word", ""))
        if not word or word.lower() in seen:
            continue
        seen.add(word.lower())
        pos = clean_text(item.get("pos", "")).rstrip(".")
        zh = clean_text(item.get("zh", "")) or FALLBACK_ZH.get(word.lower(), "")
        trans = split_translations(zh)
        hint, kind = build_hint(word, pos, trans, vocab, inherited)
        if kind == "词形兜底":
            leak_fixed += 1
        stats[kind] = stats.get(kind, 0) + 1
        rows.append({
            "word": word,
            "translation1": trans[0],
            "translation2": trans[1],
            "translation3": trans[2],
            "translation4": trans[3],
            "part_of_speech": pos,
            "phonetic": "",
            "example": "",
            "meaning_hint": hint,
            "difficulty_level": 1,
        })

    with OUT_CSV.open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=CSV_HEADER, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)

    for db_path in DBS:
        if not db_path.is_file():
            print("跳过不存在的库:", db_path)
            continue
        conn = sqlite3.connect(str(db_path))
        try:
            book = conn.execute(
                "SELECT id FROM wordbooks WHERE name = ? AND is_system = 1", (BOOK_NAME,)
            ).fetchone()
            if not book:
                print("跳过无四级词本的库:", db_path)
                continue
            bid = book[0]
            with conn:
                conn.executemany(
                    "UPDATE words SET meaning_hint = ? WHERE wordbooks_id = ? AND word = ?",
                    [(r["meaning_hint"], bid, r["word"]) for r in rows],
                )
            print("已更新助记:", db_path, len(rows))
        finally:
            conn.close()

    print("分布:", stats, "泄题兜底数:", leak_fixed)
    for sample in ["indoors", "cat", "dog", "cell", "giraffe", "carefully", "transport", "unhappy", "important"]:
        hit = next((r for r in rows if r["word"] == sample), None)
        if hit:
            print(f"  {sample}: {hit['meaning_hint']}")


if __name__ == "__main__":
    main()
