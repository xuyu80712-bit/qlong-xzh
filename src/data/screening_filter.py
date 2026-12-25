"""选股冷门股排除规则（默认开启）。

排除范围：
- 代码段：300/301（创业板）、688/689（科创板）、920/43/83/87/8/4（北交所/老三板）、200/900（B股）
- 行业：银行、证券、保险（券商）
- 名称：ST / *ST / 退市

双层生效：
1) 在通达信自然语言选股条件后追加「剔除 ...」让上游服务端过滤；
2) 对返回结果做本地代码/名称/行业二次过滤，防止上游语义偏差。
"""
from typing import Any, Dict, Iterable, List

EXCLUDE_CLAUSE = "剔除科创板 创业板 北交所 银行 证券 保险 ST"
EXCLUDE_DESCRIPTION = "已排除：创业板(300/301)、科创板(688/689)、北交所(920/8/4)、B股、银行/证券/保险、ST/退市"

EXCLUDED_CODE_PREFIXES = ("300", "301", "688", "689", "920", "8", "4", "200", "900")
EXCLUDED_NAME_KEYWORDS = ("ST", "退", "银行", "证券", "保险", "券商")
EXCLUDED_SECTOR_KEYWORDS = ("银行", "证券", "保险", "券商")


def build_query(query: str, exclude_cold: bool = True) -> str:
    """在用户条件后追加排除语句；已包含完整排除语句时不重复追加。"""
    base = (query or "").strip()
    if not exclude_cold or not base:
        return base
    if "剔除" in base and all(k in base for k in ("科创板", "创业板", "北交所", "银行", "证券", "保险")):
        return base
    return f"{base} {EXCLUDE_CLAUSE}"


def is_excluded(code: str = "", name: str = "", sector: str = "") -> bool:
    """判断单只股票是否命中排除规则。"""
    code = str(code or "").strip()
    name = str(name or "").strip().upper()
    sector = str(sector or "").strip()
    if code.startswith(EXCLUDED_CODE_PREFIXES):
        return True
    if any(k.upper() in name for k in EXCLUDED_NAME_KEYWORDS):
        return True
    if any(k in sector for k in EXCLUDED_SECTOR_KEYWORDS):
        return True
    return False


def filter_rows(rows: Iterable[Dict[str, Any]], exclude_cold: bool = True) -> List[Dict[str, Any]]:
    """对选股结果按代码去重；exclude_cold=True 时做本地二次过滤。"""
    out: List[Dict[str, Any]] = []
    seen = set()
    for r in rows:
        code = str(r.get("code", ""))
        if not code or code in seen:
            continue
        if exclude_cold and is_excluded(code, str(r.get("name", "")), str(r.get("sector", ""))):
            continue
        seen.add(code)
        out.append(r)
    return out
