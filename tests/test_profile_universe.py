"""个股档案建立范围过滤单测。"""
from src.data.profile_universe import (
    EXCLUDED_SECTORS, filter_profile_universe, is_excluded_for_profile,
    profile_universe_query,
)


def test_code_and_name_exclusions():
    assert is_excluded_for_profile(code="300750")        # 创业板
    assert is_excluded_for_profile(code="688981")        # 科创板
    assert is_excluded_for_profile(code="301000")        # 创业板
    assert is_excluded_for_profile(code="430047")        # 北交所
    assert is_excluded_for_profile(code="900901")        # B 股
    assert is_excluded_for_profile(name="ST康美")
    assert is_excluded_for_profile(name="*ST海航")
    assert is_excluded_for_profile(name="S佳通")          # S 股（未股改）


def test_sector_exclusions():
    assert is_excluded_for_profile(code="600000", sector="银行")
    assert is_excluded_for_profile(code="600519", sector="白酒")
    assert is_excluded_for_profile(code="000001", sector="生猪养殖")
    assert is_excluded_for_profile(code="000002", sector="租赁")
    assert is_excluded_for_profile(code="000003", sector="期货")


def test_price_and_float_mv_exclusions():
    assert is_excluded_for_profile(code="600001", price=3.0)       # 低于 4
    assert is_excluded_for_profile(code="600001", price=16.0)      # 高于 15
    assert not is_excluded_for_profile(code="600001", price=8.0)   # 区间内
    assert is_excluded_for_profile(code="600001", float_mv=3e10)   # 300亿 >= 250亿
    assert not is_excluded_for_profile(code="600001", float_mv=1e10)  # 100亿


def test_normal_stock_is_included():
    assert not is_excluded_for_profile(code="600001", name="正常股",
                                       sector="汽车零部件", price=8.0, float_mv=1e10)


def test_filter_universe_and_query():
    rows = [
        {"code": "600001", "name": "正常股", "sector": "汽车", "price": 8.0, "float_mv": 1e10},
        {"code": "300750", "name": "宁德时代", "sector": "电池", "price": 200.0, "float_mv": 1e12},
        {"code": "600519", "name": "贵州茅台", "sector": "白酒", "price": 1500.0, "float_mv": 2e12},
        {"code": "601398", "name": "工商银行", "sector": "银行", "price": 5.0, "float_mv": 1e11},
    ]
    assert [r["code"] for r in filter_profile_universe(rows)] == ["600001"]

    q = profile_universe_query()
    assert "股价4到15元" in q and "流通市值小于250亿" in q
    assert "剔除白酒" in q and "剔除租赁" in q and "剔除银行" in q


def test_sector_list_covers_user_boards():
    assert len(EXCLUDED_SECTORS) >= 35
    for s in ("租赁", "期货", "白酒", "生猪养殖", "谷物种植业", "糖料种植业"):
        assert s in EXCLUDED_SECTORS
