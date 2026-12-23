import pytest

from src.strategy import load_config, run_strategy


class FakeClient:
    """模拟 TDX 客户端：返回涨停/首板/连板股票 + 资金流向"""

    def call(self, tool, arguments):
        if tool == "tdx_screener":
            rows = [
                {"sec_code": "600001", "sec_name": "机 器 人A", "now_price": "10.5", "chg0#": "5", "所属通达信行业": "@机器人@"},
                {"sec_code": "600002", "sec_name": "机 器 人B", "now_price": "8.0", "chg0#": "3", "所属通达信行业": "@机器人@"},
                {"sec_code": "000001", "sec_name": "白酒C", "now_price": "30.0", "chg0#": "1", "所属通达信行业": "@白酒@"},
            ]
            return {"data": rows, "meta": {"total": len(rows)}}
        if tool == "tdx_api_data":
            return {"response": {"transformed": {"tables": [{"rows": [{"主力净额金额(元)": 1000000}]}]}}}
        raise AssertionError(f"unexpected tool {tool}")


def test_run_strategy_pipeline():
    result = run_strategy("config/nonexistent.json", client=FakeClient())
    assert result["count"] >= 1
    sectors = [m["sector"] for m in result["mainlines"]]
    assert "机器人" in sectors           # 政策关键词 + 涨停家数 → 主线
    codes = [p["code"] for p in result["picks"]]
    assert "600001" in codes             # 机器人 10.5 元，符合价格区间
    assert "000001" not in codes         # 白酒 30 元，被价格风控过滤


def test_load_config_merges_defaults():
    cfg = load_config("config/nonexistent.json")
    assert cfg["scoring"]["weights"]["mainline"] == 0.4
    assert cfg["scoring"]["price_min"] == 5.0


def test_risk_filters_low_funds():
    class NoFundsClient(FakeClient):
        def call(self, tool, arguments):
            if tool == "tdx_api_data":
                return {"response": {"transformed": {"tables": [{"rows": [{"主力净额金额(元)": -500000}]}]}}}
            return super().call(tool, arguments)

    result = run_strategy("config/nonexistent.json", client=NoFundsClient())
    # 资金维度全为 0 → 风控 funds>0 过滤掉全部
    assert result["count"] == 0
