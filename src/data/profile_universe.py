"""个股档案建立范围过滤（首板擒龙策略的低价中小盘活跃股池）。

档案建立仅针对可交易标的，排除：
- 代码段：300/301（创业板）、688/689/988（科创板/CDR）、920/8/4（北交所/老三板）、200/900（B股）
- 名称：ST / *ST / S（未股改）/ 退
- 板块：银行/证券/保险/券商 + 35 个低价值板块（酒、养殖、种植、出版、租赁、期货等）
- 价格：4~15 元（开盘价有效）
- 流通市值：< 250 亿

纯函数、无 IO，供批量建档入口与选股复用；不依赖通达信公式引擎。
"""
from typing import Any, Dict, Iterable, List

PRICE_MIN = 4.0
PRICE_MAX = 15.0
FLOAT_MV_MAX = 25_000_000_000  # 250 亿

EXCLUDED_CODE_PREFIXES = ("300", "301", "688", "689", "988", "920", "8", "4", "200", "900")

# 板块剔除（银行/证券/保险/券商 + 用户公式新增的 35 个板块，去重）
EXCLUDED_SECTORS = (
    "银行", "证券", "保险", "券商",
    "租赁", "期货", "投资管理", "非货币银行", "农商行", "城商行", "股份制银行", "国有大型银行",
    "广播电视", "其他出版", "大众出版", "百货", "娱乐用品",
    "白酒", "其他酒类", "黄酒", "葡萄酒",
    "动物保健", "其他农产品加工", "果蔬加工", "粮油加工", "宠物食品",
    "水产饲料", "畜禽饲料", "水产捕捞", "水产养殖", "林业",
    "肉鸡养殖", "生猪养殖", "其他养殖业",
    "谷物种植业", "蔬菜种植业", "油料种植业", "糖料种植业",
)

# 名称关键词（ST / 退 / 银行证券保险券商）；S 股用「以 S 开头」单独判定
EXCLUDED_NAME_KEYWORDS = ("ST", "退", "银行", "证券", "保险", "券商")


def is_excluded_for_profile(code: str = "", name: str = "", sector: str = "",
                            price: Any = None, float_mv: Any = None) -> bool:
    """判断单只股票是否在档案建立范围之外（纯函数）。"""
    code = str(code or "").strip()
    name = str(name or "").strip()
    upper = name.upper()
    sector = str(sector or "").strip()

    if code.startswith(EXCLUDED_CODE_PREFIXES):
        return True
    if upper.startswith("S"):  # S 股（未股改）以及 ST/*ST
        return True
    if any(k.upper() in upper for k in EXCLUDED_NAME_KEYWORDS):
        return True
    if any(s in sector for s in EXCLUDED_SECTORS):
        return True

    if price is not None:
        try:
            p = float(price)
        except (TypeError, ValueError):
            p = None
        if p is not None and not (PRICE_MIN <= p <= PRICE_MAX):
            return True

    if float_mv is not None:
        try:
            mv = float(float_mv)
        except (TypeError, ValueError):
            mv = None
        if mv is not None and mv >= FLOAT_MV_MAX:
            return True
    return False


def filter_profile_universe(rows: Iterable[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """对选股行列表应用档案建立范围过滤，返回命中的行。"""
    out: List[Dict[str, Any]] = []
    for r in rows:
        if is_excluded_for_profile(r.get("code"), r.get("name"), r.get("sector"),
                                   r.get("price"), r.get("float_mv")):
            continue
        out.append(r)
    return out


def profile_universe_query() -> str:
    """档案建立范围的自然语言选股器条件（价格 + 流通市值 + 名称/板块剔除）。"""
    clauses = ["股价4到15元", "流通市值小于250亿", "剔除ST"]
    clauses += [f"剔除{s}" for s in EXCLUDED_SECTORS]
    return " ".join(clauses)


def fetch_profile_universe_codes(client=None, page_size: int = 100) -> List[str]:
    """通过通达信自然语言选股器 + 本地过滤，获取档案建立范围的股票代码列表（尽力而为）。

    注意：tdx_screener 分页上限有限，返回的是「去重后的候选」而非完整 1691 只；
    完整清单建议由通达信公式引擎导出后传给 build_profiles_batch。
    """
    from src.data.tdx_client import TDXClient
    client = client or TDXClient()
    rows = client.screen_stocks(profile_universe_query(), page_size=page_size, exclude_cold=False)
    return [str(r.get("code")) for r in filter_profile_universe(rows)]
