"""四路提交检查 + 联系文件夹自动汇报测试。"""
import json

from src.experiment import contacts


def _write(root, channel, date, picks):
    """按 CHANNEL_PATHS 写一份最小提交档案（通道实际路径）。"""
    from src.experiment.config import CHANNEL_PATHS

    tpl = CHANNEL_PATHS[channel]["morning"]
    path = root / tpl.format(date=date.replace("-", ""))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({
        "channel": channel, "trade_date": date, "status": "ok",
        "picks": picks,
    }, ensure_ascii=False), encoding="utf-8")


def test_check_notifies_each_channel(tmp_path):
    _write(tmp_path, "LocModel", "2027-01-05", [{"code": "600519", "name": "贵州茅台"}])
    r = contacts.check_and_notify("2027-01-05", out_dir=tmp_path / "contacts",
                                  root=tmp_path, ledger=False)
    # LocModel 已交，其余缺交
    assert r["channels"]["LocModel"]["status"] == "已交"
    assert set(r["missing"]) == {"QwenGoStocks", "RaccoonStocks", "finance-select"}
    # 每个通道都有联系文件夹 inbox
    for ch in r["channels"]:
        assert (tmp_path / "contacts" / ch / "inbox.json").exists()
        assert (tmp_path / "contacts" / ch / "inbox.md").exists()


def test_missing_channel_inbox_has_note(tmp_path):
    contacts.check_and_notify("2027-01-05", out_dir=tmp_path / "contacts",
                              root=tmp_path, ledger=False)
    inbox = json.loads((tmp_path / "contacts" / "RaccoonStocks" / "inbox.json")
                       .read_text(encoding="utf-8"))
    assert inbox["status"] == "缺交"
    assert "建议自查" in inbox["note"]


def test_empty_picks_is_not_missing(tmp_path):
    """空仓（picks=[] 但档案存在）算已交，不算缺交。"""
    from src.experiment.config import CHANNEL_PATHS

    tpl = CHANNEL_PATHS["RaccoonStocks"]["morning"]
    p = tmp_path / tpl.format(date="20270105")
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps({"channel": "RaccoonStocks", "picks": [], "status": "ok"}),
                 encoding="utf-8")
    r = contacts.check_and_notify("2027-01-05", out_dir=tmp_path / "contacts",
                                  root=tmp_path, ledger=False)
    assert r["channels"]["RaccoonStocks"]["status"] == "已交"
    assert "RaccoonStocks" not in r["missing"]
