import json
import os

import pytest
from fastapi.testclient import TestClient

from src.data import stock_news
from src.services.api import app

SAMPLE_MD = """# 2026年12月24日 个股利好消息细化报告

- **数据日期**：2026-12-24
- **数据窗口**：最近 24 小时（滚动窗口，截至 2026-12-24 18:26）
- **生成方式**：手动提取（个股利好提取器 v1.3，利好五级 + 利空三级）
- **抓取来源**：东方财富、巨潮公告；失败源：华尔街见闻(URLError)
- **识别范围**：联网更新 5946 只
- **统计**：窗口内消息 306 条；个股利好 2 条（订单落地 1 / 概念发酵 1）；个股利空 1 条（N3 重大 1）

## 一、跟踪概览

| 利好评级 | 条数 |
|---|---|
| L5 硬利好 | 1 |
| L3 强催化 | 1 |

| 利空等级 | 条数 |
|---|---|
| N3 重大利空 | 1 |

**利好事件类别分布**

| 类别 | 条数 |
|---|---|
| 订单/合同 | 1 |
| 扩产/投资 | 1 |

**利空事件类别分布**

| 类别 | 条数 |
|---|---|
| 处罚/监管措施 | 1 |

## 二、个股利好明细

### 订单/合同

| 评级 | 层级 | 个股 | 代码 | 事件摘要 | 来源 |
|---|---|---|---|---|---|
| L5 硬利好 | 订单落地 | 宁波建工 | 601789 | 子公司中标施工公告 | 巨潮公告 |

### 扩产/投资

| 评级 | 层级 | 个股 | 代码 | 事件摘要 | 来源 |
|---|---|---|---|---|---|
| L3 强催化 | 概念发酵 | 伟明环保 | 603568 | 参股公司获注册同意 | 东方财富 |

## 四、当日利好主线

1. **股东回报**（51 条）；**新能源**（5 条）

## 五、个股利空跟踪（三级警示）

### N3 重大利空（1 条）

| 个股 | 代码 | 利空类别 | 事件摘要 | 命中关键词 | 来源 |
|---|---|---|---|---|---|
| 天晟新材 | 300169 | 处罚/监管措施 | 收到行政处罚决定书 | 罚款、处罚 | 新浪财经 |

## 六、风险与甄别提示

- 传闻/计划类信息未证实，需以公司公告为准；

## 七、结论

窗口内提取个股利好 2 条；个股利空 1 条（N3 重大 1 条）。

---

## 八、代码清单（方便复制，仅沪深主板）

> 已剔除 ST/*ST/退市、科创板、创业板、北交所、港股。

**利好·订单落地（1 只）**

```
601789
```

**利好·概念发酵（1 只）**

```
603568
```

**利空（1 只）**

```
300169
```

**代码+名称对照表**

| 代码 | 名称 | 类型 |
|---|---|---|
| 601789 | 宁波建工 | 利好·订单落地 |
| 603568 | 伟明环保 | 利好·概念发酵 |
| 300169 | 天晟新材 | 利空 |
"""


def _write_report(d, date="20261224", ts="2026-12-24 18:26:47", text=SAMPLE_MD):
    day = f"{date[:4]}-{date[4:6]}-{date[6:]}"
    text = text.replace("2026-12-24", day) if day != "2026-12-24" else text
    md = os.path.join(d, f"{date}_个股利好细化报告.md")
    with open(md, "w", encoding="utf-8") as f:
        f.write(text)
    hist = {"ts": ts, "mode": "手动", "report_date": day,
            "report_file": os.path.basename(md), "report_html": "", "status": "ok"}
    with open(os.path.join(d, "历史提取记录.jsonl"), "a", encoding="utf-8") as f:
        f.write(json.dumps(hist, ensure_ascii=False) + "\n")
    return md


def test_parse_markdown_full_structure():
    d = stock_news.parse_markdown(SAMPLE_MD)
    assert d["date"] == "2026-12-24"
    assert d["stats"] == {"news_count": 306, "positive_count": 2, "landed": 1,
                          "concept": 1, "negative_count": 1, "n3": 1}
    assert d["level_counts"] == {"L5": 1, "L3": 1}
    assert d["neg_level_counts"] == {"N3": 1}
    assert d["positive_categories"] == {"订单/合同": 1, "扩产/投资": 1}
    assert d["negative_categories"] == {"处罚/监管措施": 1}
    assert d["sources_ok"] == ["东方财富", "巨潮公告"]
    assert d["sources_fail"] == ["华尔街见闻(URLError)"]
    assert len(d["positives"]) == 2
    assert d["positives"][0]["code"] == "601789" and d["positives"][0]["level"] == 5
    assert d["positives"][1]["category"] == "扩产/投资"
    assert d["negatives"][0]["code"] == "300169" and d["negatives"][0]["level"] == 3
    assert d["themes"] == [{"name": "股东回报", "count": 51}, {"name": "新能源", "count": 5}]
    assert d["code_lists"] == {"landed": ["601789"], "concept": ["603568"], "negative": ["300169"]}
    assert d["code_names"][0]["name"] == "宁波建工"
    assert len(d["risk_tips"]) == 1
    assert "个股利空 1 条" in d["conclusion"]


def test_read_reports_dedup_and_order(tmp_path):
    src = tmp_path / "reports"
    src.mkdir()
    _write_report(str(src), "20261224", "2026-12-24 18:26:47")
    _write_report(str(src), "20261223", "2026-12-23 18:26:47")
    _write_report(str(src), "20261224", "2026-12-24 20:00:00", SAMPLE_MD.replace("18:26", "20:00"))
    items = stock_news.read_reports(str(src))
    assert [x["date"] for x in items] == ["2026-12-24", "2026-12-23"]
    assert items[0]["generated_at"] == "2026-12-24 20:00:00"
    assert "20:00" in items[0]["window"]


def test_sync_incremental_and_missing_dir(tmp_path):
    src = tmp_path / "reports"
    src.mkdir()
    store = str(tmp_path / "stock_news.json")
    assert stock_news.sync_stock_news(store, str(tmp_path / "missing"))["available"] is False
    _write_report(str(src))
    r1 = stock_news.sync_stock_news(store, str(src))
    assert (r1["added"], r1["updated"], r1["total"]) == (1, 0, 1)
    r2 = stock_news.sync_stock_news(store, str(src))
    assert (r2["added"], r2["updated"]) == (0, 0)
    _write_report(str(src), "20261224", "2026-12-24 21:00:00", SAMPLE_MD.replace("18:26", "21:00"))
    r3 = stock_news.sync_stock_news(store, str(src))
    assert (r3["added"], r3["updated"]) == (0, 1)
    assert stock_news.get_report("2026-12-24", store)["generated_at"] == "2026-12-24 21:00:00"
    assert stock_news.get_report("2026-01-01", store) is None


def test_api_routes(monkeypatch, tmp_path):
    store = str(tmp_path / "stock_news.json")
    src = tmp_path / "reports"
    src.mkdir()
    _write_report(str(src))
    stock_news.sync_stock_news(store, str(src))
    orig_get, orig_load, orig_sync = stock_news.get_report, stock_news.load_reports, stock_news.sync_stock_news
    monkeypatch.setattr(stock_news, "get_report", lambda date=None: orig_get(date, store, str(src)))
    monkeypatch.setattr(stock_news, "load_reports",
                        lambda store_path=store, report_dir=str(src), auto_sync=True:
                        orig_load(store_path, report_dir, auto_sync))
    monkeypatch.setattr(stock_news, "sync_stock_news",
                        lambda store_path=store, report_dir=str(src): orig_sync(store_path, report_dir))
    c = TestClient(app)
    r = c.get("/api/stock-news")
    assert r.status_code == 200 and r.json()["stats"]["positive_count"] == 2
    assert c.get("/api/stock-news/history").json()["total"] == 1
    assert c.get("/api/stock-news?date=2026-01-01").status_code == 404
    sync = c.post("/api/stock-news/sync", json={})
    assert sync.status_code == 200 and sync.json()["available"] is True
    monkeypatch.setattr(stock_news, "run_extractor", lambda: {"added": 1, "updated": 0, "total": 2, "available": True})
    assert c.post("/api/stock-news/sync", json={"run_extractor": True}).status_code == 200


def test_run_extractor_invokes_exe(monkeypatch, tmp_path):
    calls = []

    class _Proc:
        returncode = 0
        stdout = "[完成] 提取成功".encode("utf-8")
        stderr = b""

    monkeypatch.setattr(stock_news, "resolve_exe_path", lambda: "fake_exe.exe")
    monkeypatch.setattr(stock_news.subprocess, "run",
                        lambda args, **kw: calls.append((args, kw)) or _Proc())
    src = tmp_path / "reports"
    src.mkdir()
    _write_report(str(src))
    store = str(tmp_path / "stock_news.json")
    out = stock_news.run_extractor(store_path=store, report_dir=str(src))
    assert calls[0][0] == ["fake_exe.exe", "--run"]
    assert out["total"] == 1 and out["extractor_output"] == ["[完成] 提取成功"]
