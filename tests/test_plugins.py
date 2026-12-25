import asyncio
from datetime import datetime

import numpy as np
import pandas as pd
import pytest

from src.plugins.lazy_load_factor import FactorComputationError, LazyLoadFactorPlugin
from src.plugins.market_stage_detector import MarketStageDetectorPlugin, classify
from src.plugins.momentum_factor import MomentumFactor
from src.plugins.multi_disk_snapshot import MultiDiskSnapshotPlugin
from src.plugins.tdx_local import TDXLocalDataSource

IDX = pd.date_range("2024-01-01", periods=80, freq="B")


def run(coro):
    return asyncio.run(coro)


def market(trend: float) -> pd.DataFrame:
    bull = trend > 0
    return pd.DataFrame({
        "close": np.linspace(100, 100 + trend * 30, 80),
        "volume": np.full(80, 1000.0),
        "limit_up": np.full(80, 90.0 if bull else 10.0),
        "limit_down": np.full(80, 10.0 if bull else 90.0),
        "up_count": np.full(80, 3500.0 if bull else 500.0),
        "down_count": np.full(80, 500.0 if bull else 3500.0),
    }, index=IDX)


# ---------------------------------------------------------------- 市场阶段
def test_bull_and_bear_data_are_distinguished():
    det = MarketStageDetectorPlugin()
    bull = run(det.detect_market_stage(market(1), IDX[-1]))
    bear = run(det.detect_market_stage(market(-1), IDX[-1]))
    assert bull.stage_name == "BULLISH" and bull.net_score > 0.5
    assert bear.stage_name == "BEARISH" and bear.net_score < -0.5
    assert bull.confidence == pytest.approx(abs(bull.net_score))


def test_stage_uses_the_as_of_row_and_timestamp():
    df = market(1).copy()
    df.loc[IDX[-1], "close"] = 130.0
    stage = run(MarketStageDetectorPlugin().detect_market_stage(df, IDX[-1]))
    assert stage.indicators["index_close"] == 130.0
    assert stage.timestamp == IDX[-1].to_pydatetime()


def test_stage_errors_are_explicit():
    det = MarketStageDetectorPlugin()
    with pytest.raises(ValueError, match="不在数据范围"):
        run(det.detect_market_stage(market(1), IDX[-1] + pd.Timedelta(days=30)))
    with pytest.raises(ValueError, match="缺少必需的输入列"):
        run(det.detect_market_stage(market(1).drop(columns=["limit_up", "limit_down"]), IDX[-1]))
    stage = run(det.detect_market_stage(market(1).drop(columns=["volume"]), IDX[-1]))
    assert stage.missing_inputs == ("volume",)


def test_classify_ignores_unavailable_inputs():
    base = {"close_vs_ma20": 0.05, "limit_ratio": 0.9, "up_down_ratio": 0.8, "close_vs_ma60": 0.05}
    assert classify(base, has_volume=False)[0] == "BULLISH"
    bear = {"close_vs_ma20": -0.05, "limit_ratio": 0.1, "up_down_ratio": 0.2, "close_vs_ma60": -0.05}
    assert classify(bear, has_volume=False)[0] == "BEARISH"
    assert classify({**base, "volume_vs_ma20": -0.5}, has_volume=True)[0] == "BULLISH"


# ---------------------------------------------------------------- 惰性因子
def test_lazy_factor_supports_sync_and_async_and_caches():
    lp = LazyLoadFactorPlugin()
    data = pd.DataFrame({"close": np.linspace(100, 130, 80)}, index=IDX)
    lp.register_factor("m", "20 日动量", lambda d, c: d["close"].iloc[-1] / d["close"].iloc[-21] - 1)

    async def a_mom(d, c):
        return 42

    lp.register_factor("a", "异步", a_mom)
    assert run(lp.compute_lazy_factor("m", data)) == pytest.approx(np.linspace(100, 130, 80)[-1] / np.linspace(100, 130, 80)[-21] - 1)
    assert run(lp.compute_lazy_factor("a", data)) == 42.0
    assert len(lp._compute_cache) == 2


def test_lazy_factor_errors():
    lp = LazyLoadFactorPlugin()
    with pytest.raises(ValueError):
        lp.register_factor("x")
    with pytest.raises(KeyError):
        run(lp.compute_lazy_factor("ghost", pd.DataFrame({"a": [1]})))
    lp.register_factor("bad", "会出错", lambda d, c: 1 / 0)
    with pytest.raises(FactorComputationError):
        run(lp.compute_lazy_factor("bad", pd.DataFrame({"a": [1]})))
    lp.register_factor("nan", "非有限", lambda d, c: float("nan"))
    with pytest.raises(FactorComputationError):
        run(lp.compute_lazy_factor("nan", pd.DataFrame({"a": [1]})))


# ---------------------------------------------------------------- 多盘快照
def test_multi_disk_merge_restores_original_data():
    mp = MultiDiskSnapshotPlugin()
    df = pd.DataFrame({"v": range(25)})
    key = run(mp.create_multi_disk_snapshot(df, "s", disk_count=2, chunk_size=10, as_of=datetime(2024, 1, 1)))[0].snapshot_key
    merged = run(mp.merge_disk_snapshots(key))
    assert len(merged) == 25 and list(merged["v"]) == list(range(25))
    assert mp.get_snapshot_summary(key)["rows_per_disk"] == {"disk_0": 15, "disk_1": 10}


def test_multi_disk_no_fixed_limit_and_errors():
    mp = MultiDiskSnapshotPlugin()
    run(mp.create_multi_disk_snapshot(pd.DataFrame({"v": range(150)}), "big", disk_count=2, chunk_size=10, as_of=datetime(2024, 1, 1)))
    run(mp.create_multi_disk_snapshot(pd.DataFrame({"v": range(5)}), "many", disk_count=12, chunk_size=10, as_of=datetime(2024, 1, 1)))
    with pytest.raises(ValueError):
        run(mp.create_multi_disk_snapshot(pd.DataFrame({"v": range(5)}), "many", disk_count=12, chunk_size=10, as_of=datetime(2024, 1, 1)))
    with pytest.raises(ValueError):
        run(mp.create_multi_disk_snapshot(pd.DataFrame({"v": range(5)}), "x", disk_count=0, chunk_size=10, as_of=datetime(2024, 1, 1)))
    with pytest.raises(KeyError):
        mp.get_snapshot_summary("nope")


# ---------------------------------------------------------------- 动量因子 / TDX
def test_momentum_factor_has_no_future_column_and_uses_dsl():
    mf = MomentumFactor(window=2)
    out = mf.compute(pd.DataFrame({"close": [1.0, 2.0, 4.0, 8.0]}))
    assert list(out.columns) == ["momentum"]
    assert out["momentum"].iloc[2:].tolist() == pytest.approx([3.0, 3.0])
    assert "close.shift(20)" in mf.natural_language_to_dsl("动量")
    with pytest.raises(ValueError):
        mf.from_dsl("a +")
    with pytest.raises(ValueError):
        mf.natural_language_to_dsl("随便写点")
    with pytest.raises(ValueError):
        MomentumFactor(window=0)


def test_tdx_plugin_delegates_to_client():
    calls = {}

    class FakeClient:
        configured = True

        def kline(self, code, setcode="1", period="4", want_num=250, adjust="1"):
            calls["kline"] = (code, setcode, period, want_num, adjust)
            return pd.DataFrame()

        def quotes(self, code, setcode="1"):
            calls["quotes"] = (code, setcode)
            return {"ok": True}

        def f10(self, entry, code, **kwargs):
            calls["f10"] = (entry, code)
            return {}

    ds = TDXLocalDataSource(client=FakeClient())
    assert ds.metadata["type"] == "data_source" and ds.metadata["connected"] is True
    ds.get_kline("600519", want_num=100, adjust="0")
    assert calls["kline"] == ("600519", "1", "4", 100, "0")
    ds.get_quotes("600519")
    assert calls["quotes"] == ("600519", "1")
    ds.f10("TdxSharePCCW.tdxf10_gg_gsgk", "600519")
    assert calls["f10"][0] == "TdxSharePCCW.tdxf10_gg_gsgk"


def test_tdx_plugin_without_key_is_not_connected(monkeypatch):
    import src.data.tdx_client as tc
    monkeypatch.setattr(tc, "_load_env", lambda *a, **k: None)
    monkeypatch.delenv("TDX_API_KEY", raising=False)
    ds = TDXLocalDataSource(api_key=None)
    assert ds.metadata["connected"] is False


# ---------------------------------------------------------------- 通知插件
def test_notifier_payload_formats():
    from src.plugins.notifier import NotifierPlugin
    feishu = NotifierPlugin(channel="feishu")._payload("hi")
    assert feishu == {"msg_type": "text", "content": {"text": "hi"}}
    wecom = NotifierPlugin(channel="wecom")._payload("hi")
    assert wecom == {"msgtype": "text", "text": {"content": "hi"}}


def test_notifier_requires_webhook_and_valid_channel():
    from src.plugins.notifier import NotifierPlugin
    with pytest.raises(ValueError):
        NotifierPlugin().send("hi")          # 未配置 webhook
    with pytest.raises(ValueError):
        NotifierPlugin(channel="slack")      # 未知渠道
    assert NotifierPlugin().configured is False


def test_notifier_async_send_uses_async_client(monkeypatch):
    import httpx
    from src.plugins.notifier import NotifierPlugin

    class FakeResponse:
        status_code = 200

    class FakeAsyncClient:
        def __init__(self, *a, **kw):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def post(self, url, **kw):
            assert url == "https://example.com/hook"
            return FakeResponse()

    monkeypatch.setattr(httpx, "AsyncClient", FakeAsyncClient)
    n = NotifierPlugin(webhook_url="https://example.com/hook", channel="feishu")
    assert run(n.async_send("hello")) is True
    with pytest.raises(ValueError):
        run(NotifierPlugin().async_send("hi"))


def test_email_notifier_config_and_requires_credentials(monkeypatch):
    import src.plugins.email_notifier as en
    n = en.EmailNotifier(smtp_host="smtp.qq.com", smtp_port=465,
                         username="a@qq.com", password="code", to="a@qq.com")
    assert n.configured is True
    assert n.smtp_host == "smtp.qq.com" and n.smtp_port == 465 and n.to == "a@qq.com"
    monkeypatch.setattr(en, "_load_env", lambda *a, **k: None)   # 屏蔽 .env 读取
    monkeypatch.delenv("SMTP_USER", raising=False)
    monkeypatch.delenv("SMTP_PASS", raising=False)
    with pytest.raises(ValueError):
        en.EmailNotifier().send("subject", "body")
