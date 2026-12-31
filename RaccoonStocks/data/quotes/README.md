# Tushare 连接器日线落盘目录

`review.py` 会优先读取本目录的 `YYYYMMDD.json`，用于 T+1 验证；缺失的代码再由 `var/factor_cache/raw/YYYYMMDD.parquet` 补齐。

由定时任务调用 Tushare 连接器的 `daily` 接口后写入，格式：

```json
{
  "trade_date": "20261231",
  "source": "tushare.mcp.daily",
  "fetched_at": "2026-12-31T16:35:00+08:00",
  "rows": [
    {
      "ts_code": "002829.SZ",
      "trade_date": "20261231",
      "open": 13.0,
      "high": 14.2,
      "low": 12.9,
      "close": 13.8
    }
  ]
}
```

只写入本通道目录；不保存 token，不修改系统缓存。
