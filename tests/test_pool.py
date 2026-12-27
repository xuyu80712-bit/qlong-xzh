import numpy as np
import pandas as pd
import pytest

from src.data.pool import TDXPoolDataSource, backtest_board, backtest_pool, score_board, score_pool


def make_kline(n=80, drift=0.5):
    idx = pd.date_range("2024-01-01", periods=n, freq="B")
    return pd.DataFrame({"open": np.linspace(10, 10 + drift * n, n),
                         "high": np.linspace(10.1, 10.1 + drift * n, n),
                         "low": np.linspace(9.9, 9.9 + drift * n, n),
                         "close": np.linspace(10, 10 + drift * n, n),
                         "volume": np.full(n, 1e6), "amount": np.full(n, 1e7)}, index=idx)


class FakeClient:
    configured = True

    def __init__(self):
        self.caps = {"A": 1e11, "B": 2e11}

    def kline(self, code, setcode="1", period="4", want_num=250, adjust="1"):
        drift = {"A": 0.5, "B": -0.05}[code]   # 均保持正价格
        return make_kline(drift=drift)

    def quotes(self, code, setcode="1"):
        return {"ExtInfo": {"ZSZ": self.caps[code]}}


@pytest.fixture
def fake():
    return FakeClient()


def test_fetch_pool_kline_returns_dict(fake):
    ds = TDXPoolDataSource(fake)
    klines = ds.fetch_pool_kline(["A", "B"])
    assert set(klines) == {"A", "B"}
    assert all("close" in df.columns for df in klines.values())


def test_build_scoring_frame_is_long_format(fake):
    ds = TDXPoolDataSource(fake)
    frame = ds.build_scoring_frame(["A", "B"])
    assert list(frame.columns) == ["stock", "close", "volume", "market_cap"]
    assert isinstance(frame.index, pd.DatetimeIndex)
    assert set(frame["stock"]) == {"A", "B"}
    # 市值仅填最新交易日，历史 bar 为 NaN（避免用当前市值回填历史造成前视偏差）
    a = frame[frame["stock"] == "A"].sort_index()
    assert a["market_cap"].iloc[-1] == 1e11
    assert a["market_cap"].iloc[:-1].isna().all()


def test_score_pool_ranks_two_stocks(fake):
    result = score_pool(["A", "B"], engine=None, client=fake)
    by_code = {r.universe_id: r for r in result.results}
    assert set(by_code) == {"A", "B"}
    assert all(r.is_valid for r in result.results)
    assert by_code["A"].factor_scores["market_cap"] == 1e11
    assert by_code["A"].factor_scores["momentum"] > by_code["B"].factor_scores["momentum"]  # 上涨 > 下跌
    assert len(result.ranked()) == 2 and result.ranked()[0].score >= result.ranked()[1].score


def test_backtest_pool_returns_one_result_per_code(fake):
    results = backtest_pool(["A", "B"], signal_fn=lambda k: (k["close"] > k["close"].rolling(20).mean()).astype(int),
                            rolling_window=30, sample_out_sizes=[30], client=fake)
    assert [r.code for r in results] == ["A", "B"]
    assert all(r.ok for r in results)
    assert all(len(r.results) == 1 for r in results)
    assert results[0].results[0].total_return != 0.0


def test_backtest_pool_collects_error_without_aborting(fake):
    def boom(k):
        raise ValueError("bad signal")

    results = backtest_pool(["A"], signal_fn=boom, rolling_window=30, sample_out_sizes=[30], client=fake)
    assert results[0].ok is False and "bad signal" in results[0].error


# ---------------------------------------------------------------- 板块入口
class BoardFakeClient:
    configured = True

    _CONSTITUENTS = [
        {"code": "600519", "name": "贵州茅台", "market": 1, "setcode": "1"},
        {"code": "000858", "name": "五粮液", "market": 0, "setcode": "0"},
    ]

    def screener_constituents(self, name, page_size=100, max_constituents=None):
        return list(self._CONSTITUENTS)

    def board_constituents(self, code, max_constituents=None):
        assert code == "881135"
        return list(self._CONSTITUENTS)

    def kline(self, code, setcode="1", period="4", want_num=250, adjust="1"):
        drift = {"600519": 0.5, "000858": -0.05}[code]
        return make_kline(drift=drift)

    def quotes(self, code, setcode="1"):
        return {"ExtInfo": {"ZSZ": {"600519": 2e11, "000858": 1e11}[code]}}


@pytest.fixture
def board_fake():
    return BoardFakeClient()


def test_get_board_constituents_by_name_and_code(board_fake):
    ds = TDXPoolDataSource(board_fake)
    by_name = ds.get_board_constituents("白酒")       # 名称 → 选股接口
    by_code = ds.get_board_constituents("881135")     # 代码 → board_detail 接口
    assert [c["code"] for c in by_name] == ["600519", "000858"]
    assert by_code == by_name
    assert by_name[0]["setcode"] == "1" and by_name[1]["setcode"] == "0"


def test_score_board(board_fake):
    result = score_board("白酒", client=board_fake)
    by_code = {r.universe_id: r for r in result.results}
    assert set(by_code) == {"600519", "000858"}
    assert by_code["600519"].factor_scores["momentum"] > by_code["000858"].factor_scores["momentum"]


def test_backtest_board(board_fake):
    results = backtest_board("白酒", rolling_window=30, sample_out_sizes=[30], client=board_fake)
    assert [r.code for r in results] == ["600519", "000858"]
    assert all(r.ok and len(r.results) == 1 for r in results)


def test_screener_pagination_and_limit():
    from src.data.tdx_client import TDXClient
    client = TDXClient.__new__(TDXClient)
    calls = []

    def fake_call(tool, arguments):
        calls.append(arguments["pageNo"])
        page = int(arguments["pageNo"])
        codes = ["600001", "600002", "600003", "600004", "600005"]
        batch = codes[(page - 1) * 2:(page - 1) * 2 + 2]
        return {"data": [{"market": "1", "sec_code": c, "sec_name": c} for c in batch],
                "meta": {"total": len(codes)}}

    client.call = fake_call
    out = client.screener_constituents("测试", page_size=2)
    assert [c["code"] for c in out] == ["600001", "600002", "600003", "600004", "600005"]
    assert calls == ["1", "2", "3"]

    calls.clear()
    out2 = client.screener_constituents("测试", page_size=2, max_constituents=3)
    assert [c["code"] for c in out2] == ["600001", "600002", "600003"]
    assert calls == ["1", "2"]        # 取到 3 只即停，不再翻第 3 页


def test_pool_falls_back_to_mx_on_quota_error():
    import pandas as pd

    from src.data.pool import TDXPoolDataSource

    class _QuotaTDX:
        def kline(self, *a, **kw):
            raise RuntimeError("MCP error -32603: Your usage quota has been reached")

        def quotes(self, *a, **kw):
            raise RuntimeError("MCP error -32603: Your usage quota has been reached")

    class _MXFallback:
        configured = True

        def kline(self, code, want_num=60):
            return pd.DataFrame({"close": [10.0, 11.0], "volume": [100.0, 120.0]},
                                index=pd.date_range("2026-12-23", periods=2, freq="B"))

        def quote(self, code):
            return {"HQInfo": {"Close": 11.0}, "ExtInfo": {"ZSZ": 1e11}}

    ds = TDXPoolDataSource(client=_QuotaTDX(), fallback=_MXFallback())
    assert len(ds.fetch_kline("600519")) == 2
    assert ds.fetch_quotes("600519")["HQInfo"]["Close"] == 11.0

    # 非配额类错误不回退
    class _BadTDX:
        def kline(self, *a, **kw):
            raise ValueError("日期参数不合法")

    class _UnusedFallback:
        configured = True

        def kline(self, *a, **kw):
            raise AssertionError("不应回退")

    ds2 = TDXPoolDataSource(client=_BadTDX(), fallback=_UnusedFallback())
    with pytest.raises(ValueError, match="日期参数不合法"):
        ds2.fetch_kline("600519")
