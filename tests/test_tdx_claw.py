"""tdx_claw 备用数据路径测试。

说明：
- .day 测试为「格式规范 → 合成文件 → 解析回读」的全链路校验
  （格式依据见 tdx_claw.py 模块 docstring）。
- .lc1 测试为「假定布局 → 合成文件 → 解析回读」的自洽性校验，
  不能证明布局与真实通达信文件一致（本机无通达信安装），仅验证
  解析框架 + 校验器 + 异常路径的行为正确。
"""
import datetime as dt
import os
import struct

import pandas as pd
import pytest

from src.components.tdx_claw import (
    DAY_RECORD_SIZE,
    LC_RECORD_SIZE,
    TdxDataNotFoundError,
    TdxFormatError,
    TdxClaw,
    dump_records,
    infer_market,
    parse_day_file,
    parse_lc_file,
    resolve_data_path,
)


# ---------------------------------------------------------------- 合成数据工具
def pack_day(date, o, h, l, c, amount, vol):
    return struct.pack("<IIIIIfII", date,
                       int(round(o * 100)), int(round(h * 100)),
                       int(round(l * 100)), int(round(c * 100)),
                       float(amount), int(vol), 0)


def pack_lc(date_yyyymmdd, hour, minute, o, h, l, c, amount, vol_lots):
    amount = int(amount)
    d = (date_yyyymmdd.year - 2004) * 2048 + date_yyyymmdd.month * 100 + date_yyyymmdd.day
    t = hour * 60 + minute
    alo = amount & 0xFFFF
    ahi = (amount >> 16) & 0xFFFFFFFF
    return struct.pack("<HHHHHHHHIH",
                       t,
                       int(round(o * 1000)), int(round(h * 1000)),
                       int(round(l * 1000)), int(round(c * 1000)),
                       alo, int(vol_lots), 0, ahi, d) + b"\x00" * 10


# ---------------------------------------------------------------- 市场推断
def test_infer_market():
    assert infer_market("sh600000") == "sh"
    assert infer_market("sz000001") == "sz"
    assert infer_market("600000") == "sh"
    assert infer_market("000001") == "sz"
    assert infer_market("300750") == "sz"
    assert infer_market("688111") == "sh"
    assert infer_market("bj430047") == "bj"
    assert infer_market("430047") == "bj"
    assert infer_market("") is None


# ---------------------------------------------------------------- .day 解析
def test_parse_day_roundtrip(tmp_path):
    f = tmp_path / "sh600000.day"
    f.write_bytes(
        pack_day(20260105, 10.00, 10.50, 9.80, 10.20, 1_200_000_000.0, 12_000_000)
        + pack_day(20260106, 10.20, 10.80, 10.10, 10.60, 1_500_000_000.0, 15_000_000)
    )
    df = parse_day_file(str(f))
    assert list(df.index) == [pd.Timestamp("2026-01-05"), pd.Timestamp("2026-01-06")]
    assert df.index.name == "date"
    assert set(df.columns) == {"open", "high", "low", "close", "volume", "amount"}
    assert df.iloc[0]["open"] == pytest.approx(10.00)
    assert df.iloc[0]["close"] == pytest.approx(10.20)
    assert df.iloc[1]["high"] == pytest.approx(10.80)
    assert df.iloc[0]["volume"] == pytest.approx(12_000_000)
    assert df.iloc[0]["amount"] == pytest.approx(1_200_000_000.0, rel=1e-4)


def test_parse_day_sorted_even_if_input_unsorted(tmp_path):
    f = tmp_path / "sz000001.day"
    f.write_bytes(
        pack_day(20260107, 11.0, 11.2, 10.9, 11.1, 1e8, 1_000_000)
        + pack_day(20260105, 10.0, 10.2, 9.9, 10.1, 1e8, 1_000_000)
    )
    df = parse_day_file(str(f))
    assert list(df.index) == [pd.Timestamp("2026-01-05"), pd.Timestamp("2026-01-07")]


def test_parse_day_max_records_keeps_tail(tmp_path):
    f = tmp_path / "sh600519.day"
    blob = b"".join(
        pack_day(20260100 + i, 10.0 + i * 0.01, 10.5, 9.9, 10.2, 1e8, 1_000_000)
        for i in range(1, 6)  # 5 条：0101..0105
    )
    f.write_bytes(blob)
    df = parse_day_file(str(f), max_records=2)
    assert len(df) == 2
    assert list(df.index)[-1] == pd.Timestamp("2026-01-05")  # 保留尾部


def test_parse_day_strict_raises_on_bad_ohlc(tmp_path):
    f = tmp_path / "bad.day"
    # high < low：故意违反 OHLC 自洽
    f.write_bytes(pack_day(20260105, 10.0, 9.0, 11.0, 10.2, 1e8, 1_000_000))
    with pytest.raises(TdxFormatError):
        parse_day_file(str(f), strict=True)


def test_parse_day_non_strict_skips_violations(tmp_path):
    f = tmp_path / "bad2.day"
    f.write_bytes(
        pack_day(20260105, 10.0, 10.5, 9.8, 10.2, 1e8, 1_000_000)
        + pack_day(20260106, 10.0, 9.0, 11.0, 10.2, 1e8, 1_000_000)  # 坏记录
    )
    df = parse_day_file(str(f), strict=False)
    assert len(df) == 1  # 坏记录被跳过


def test_parse_day_bad_date_strict(tmp_path):
    f = tmp_path / "baddate.day"
    f.write_bytes(pack_day(12345, 10.0, 10.5, 9.8, 10.2, 1e8, 1_000_000))
    with pytest.raises(TdxFormatError):
        parse_day_file(str(f))


def test_parse_day_empty_file(tmp_path):
    f = tmp_path / "empty.day"
    f.write_bytes(b"")
    df = parse_day_file(str(f))
    assert df.empty
    assert list(df.columns) == ["open", "high", "low", "close", "volume", "amount"]


# ---------------------------------------------------------------- 路径解析
def test_resolve_data_path_with_fake_vipdoc(tmp_path):
    root = tmp_path / "fake_tdx"
    (root / "vipdoc" / "sh" / "lday").mkdir(parents=True)
    (root / "vipdoc" / "sh" / "fzline").mkdir(parents=True)
    (root / "vipdoc" / "sh" / "lday" / "sh600000.day").write_bytes(b"\x00" * 32)
    (root / "vipdoc" / "sh" / "fzline" / "sh600000.lc1").write_bytes(b"\x00" * 32)

    p = resolve_data_path("600000", "day", root=str(root))
    assert p is not None and p.endswith("sh600000.day")
    p1 = resolve_data_path("sh600000", "lc1", root=str(root))
    assert p1 is not None and p1.endswith(os.path.join("fzline", "sh600000.lc1"))
    # 不存在的文件返回 None（不抛异常）
    assert resolve_data_path("000001", "day", root=str(root)) is None


def test_read_daily_raises_when_no_root(monkeypatch, tmp_path):
    monkeypatch.delenv("TDX_ROOT", raising=False)
    import src.components.tdx_claw as mod
    monkeypatch.setattr(mod, "_CANDIDATE_ROOTS", (str(tmp_path / "nope"),))
    with pytest.raises(TdxDataNotFoundError):
        mod.read_daily("600000")


def test_resolve_bj_raises(tmp_path):
    root = tmp_path / "fake_tdx"
    (root / "vipdoc" / "sh" / "lday").mkdir(parents=True)
    with pytest.raises(TdxDataNotFoundError):
        resolve_data_path("bj430047", "day", root=str(root))


# ---------------------------------------------------------------- .lc1 解析（自洽性）
def test_parse_lc_roundtrip_assumed_layout(tmp_path):
    f = tmp_path / "sh600000.lc1"
    d = dt.date(2026, 12, 25)
    f.write_bytes(
        pack_lc(d, 9, 31, 10.00, 10.30, 9.95, 10.20, 500_000_000, 50_000)
        + pack_lc(d, 14, 55, 10.20, 10.40, 10.10, 10.35, 600_000_000, 60_000)
    )
    df = parse_lc_file(str(f), kind="lc1")
    assert list(df.index) == [
        pd.Timestamp("2026-12-25 09:31"), pd.Timestamp("2026-12-25 14:55")]
    assert df.iloc[0]["open"] == pytest.approx(10.00)
    assert df.iloc[1]["close"] == pytest.approx(10.35)
    assert df.iloc[0]["volume"] == pytest.approx(50_000)


def test_parse_lc_strict_raises_on_garbage(tmp_path):
    f = tmp_path / "garbage.lc5"
    f.write_bytes(b"\xff" * LC_RECORD_SIZE)  # 全 0xFF：日期/时间解码必失败
    with pytest.raises(TdxFormatError) as exc_info:
        parse_lc_file(str(f), kind="lc5")
    assert "hex" in str(exc_info.value)  # 报错应附带原始字节便于标定


def test_parse_lc_non_strict_skips(tmp_path):
    f = tmp_path / "mixed.lc1"
    d = dt.date(2026, 12, 25)
    f.write_bytes(
        pack_lc(d, 10, 0, 10.0, 10.3, 9.9, 10.2, 1e8, 10_000)
        + b"\xff" * LC_RECORD_SIZE  # 坏记录
    )
    df = parse_lc_file(str(f), kind="lc1", strict=False)
    assert len(df) == 1


def test_dump_records_hex(tmp_path):
    f = tmp_path / "x.lc1"
    f.write_bytes(b"\x01\x02" * LC_RECORD_SIZE)
    out = dump_records(str(f), n=2)
    assert "#0:" in out and "#1:" in out
    assert out.splitlines()[0].split(": ")[1] == ("0102" * 16)


# ---------------------------------------------------------------- 门面类
def test_tdx_claw_facade(tmp_path):
    root = tmp_path / "fake_tdx"
    (root / "vipdoc" / "sh" / "lday").mkdir(parents=True)
    (root / "vipdoc" / "sh" / "lday" / "sh600000.day").write_bytes(
        pack_day(20260105, 10.0, 10.5, 9.8, 10.2, 1e8, 1_000_000))
    claw = TdxClaw(tdx_path=str(root))
    df = claw.parse_day_file("sh600000")
    assert len(df) == 1
    assert df.iloc[0]["close"] == pytest.approx(10.2)
