"""板块目录：为回测 / 决策信号等页面提供可选板块清单。

通达信 MCP 没有「板块列表」接口，这里维护一份常用板块目录（行业 / 概念 / 宽基），
供前端下拉选择；用户仍可自由输入自定义板块名或板块代码（如 880766）。

若本机存在益盟本地板块数据（emSuperStock），会额外并入其板块名，扩大可选范围。
"""
from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)

# 行业板块（申万一级 / 通达信常用行业名）
INDUSTRY_BOARDS: List[str] = [
    "银行", "证券", "保险", "多元金融",
    "白酒", "啤酒", "食品饮料", "乳制品", "调味品",
    "医药", "医疗保健", "生物制药", "化学制药", "中药", "医疗器械", "CXO", "创新药",
    "半导体", "电子元件", "消费电子", "光学光电子", "PCB",
    "通信设备", "通信服务", "计算机设备", "软件服务", "互联网", "传媒娱乐", "影视音像",
    "汽车整车", "汽车零部件", "新能源汽车", "摩托车",
    "光伏设备", "风电设备", "储能", "电池", "电力设备", "电机",
    "电力", "燃气", "水务", "环保", "公用事业",
    "煤炭", "石油石化", "化工", "化纤", "农药化肥", "橡胶制品", "塑料制品",
    "有色金属", "钢铁", "小金属", "黄金", "稀土永磁",
    "建材", "水泥", "玻璃", "建筑装饰", "工程机械", "专用设备", "通用设备", "自动化设备",
    "房地产", "房产服务", "物业服务",
    "交通运输", "航运港口", "航空机场", "公路铁路", "物流",
    "农林牧渔", "养殖业", "种植业", "渔业", "饲料",
    "家用电器", "白色家电", "纺织服装", "商贸零售", "旅游酒店", "餐饮", "教育",
    "国防军工", "航天航空", "船舶制造", "兵器兵装",
]

# 概念板块（热门题材）
CONCEPT_BOARDS: List[str] = [
    "人工智能", "算力", "ChatGPT", "AIGC", "多模态", "DeepSeek",
    "机器人", "人形机器人", "减速器", "工业母机", "智能制造",
    "华为", "华为鸿蒙", "鸿蒙概念", "华为汽车", "星闪概念",
    "国产软件", "信创", "网络安全", "数据要素", "数字货币", "区块链",
    "元宇宙", "VR/AR", "游戏", "短剧", "文化传媒",
    "芯片", "半导体设备", "光刻机", "存储芯片", "第三代半导体", "碳化硅", "先进封装",
    "CPO", "光模块", "5G", "6G", "卫星导航", "商业航天", "低空经济", "无人机", "飞行汽车",
    "固态电池", "钠离子电池", "氢能源", "燃料电池", "充电桩", "智能驾驶", "汽车芯片", "一体压铸",
    "光伏", "HJT电池", "TOPCon电池", "储能", "虚拟电厂", "特高压", "智能电网", "核能核电", "可控核聚变",
    "锂矿", "盐湖提锂", "磷化工", "氟化工", "煤化工", "可降解塑料",
    "预制菜", "免税概念", "跨境电商", "新零售", "医美", "减肥药", "疫苗", "养老概念", "三胎概念",
    "城中村改造", "基建", "水利", "一带一路", "中特估", "高股息", "破净股",
    "并购重组", "国企改革", "参股金融", "举牌", "股权转让",
    "ST板块", "次新股", "科创板", "创业板", "北交所", "沪深300", "上证50", "中证500", "中证1000",
]

GROUPS: List[Dict[str, Any]] = [
    {"name": "行业板块", "boards": INDUSTRY_BOARDS},
    {"name": "概念板块", "boards": CONCEPT_BOARDS},
]


def _em_boards() -> List[str]:
    """并入益盟本地板块名（若本机存在该数据源）。失败时静默返回空列表。"""
    try:
        from src.data.em_stock_codes import build_concept_membership
        mem = build_concept_membership()
    except Exception:
        return []
    names: List[str] = []
    for cat in ("概念板块", "二级概念", "行业板块", "二级行业"):
        for bname in (mem.get(cat) or {}):
            names.append(str(bname))
    return names


def list_boards(include_local: bool = True) -> Dict[str, Any]:
    """返回分组板块清单：{groups: [{name, boards}], total}。"""
    groups = [{"name": g["name"], "boards": list(dict.fromkeys(g["boards"]))} for g in GROUPS]
    seen = {b for g in groups for b in g["boards"]}

    if include_local:
        extra = [b for b in _em_boards() if b and b not in seen]
        if extra:
            groups.append({"name": "本地板块（益盟）", "boards": extra[:400]})

    total = sum(len(g["boards"]) for g in groups)
    return {"groups": groups, "total": total}


def resolve_board_name(name: str) -> Optional[str]:
    """把板块名规范化：去空白、去「板块」后缀；空字符串返回 None。"""
    s = str(name or "").strip()
    if not s:
        return None
    if s.endswith("板块") and len(s) > 2:
        s = s[:-2]
    return s or None
