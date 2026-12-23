import pytest

from src.strategy import load_config, run_strategy


class FakeClient:
    """模拟 TDX 客户端：涨停股（无行业字段）+ 公司基本资料（行业）+ 资金流向"""

    INDUSTRY = {
        "600001": "机械设备—机器人",
        "600002": "机械设备—机器人",
        "000001": "食品饮料—酿酒",
    }

    def call(self, tool, arguments):
        if tool == "tdx_screener":
            rows = [
                {"sec_code": "600001", "sec_name": "机器人A", "now_price": "10.5", "chg0#": "5", "所属通达信行业": ""},
                {"sec_code": "600002", "sec_name": "机器人B", "now_price": "8.0", "chg0#": "3", "所属通达信行业": ""},
                {"sec_code": "000001", "sec_name": "白酒C", "now_price": "30.0", "chg0#": "1", "所属通达信行业": ""},
            ]
            return {"data": rows, "meta": {"total": len(rows)}}
        if tool == "tdx_api_data":
            entry = arguments.get("entry")
            if entry == "TdxSharePCCW.tdxf10_gg_gsgk":
                industry = self.INDUSTRY.get(arguments["code"], "未分类")
                return {"response": {"transformed": {"tables": [{"rows": [{"通达信研究行业": industry}]}]}}}
            return {"response": {"transformed": {"tables": [{"rows": [{"主力净额金额(元)": 1000000}]}]}}}
        raise AssertionError(f"unexpected tool {tool}")


def test_run_strategy_pipeline():
    result = run_strategy("config/nonexistent.json", client=FakeClient())
    assert result["count"] >= 1
    sectors = [m["sector"] for m in result["mainlines"]]
    assert any("机器人" in s for s in sectors)      # 行业归属补上了，政策关键词命中
    codes = [p["code"] for p in result["picks"]]
    assert "600001" in codes                        # 机器人 10.5 元，符合价格区间
    assert "000001" not in codes                    # 白酒 30 元，被价格风控过滤


def test_load_config_merges_defaults():
    cfg = load_config("config/nonexistent.json")
    assert cfg["scoring"]["weights"]["mainline"] == 0.4
    assert cfg["scoring"]["price_min"] == 5.0


def test_risk_filters_low_funds():
    class NoFundsClient(FakeClient):
        def call(self, tool, arguments):
            if tool == "tdx_api_data" and arguments.get("entry") != "TdxSharePCCW.tdxf10_gg_gsgk":
                return {"response": {"transformed": {"tables": [{"rows": [{"主力净额金额(元)": -500000}]}]}}}
            return super().call(tool, arguments)

    result = run_strategy("config/nonexistent.json", client=NoFundsClient())
    assert result["count"] == 0                     # 资金全为负 → 风控 funds>0 过滤掉全部
