"""命令行入口：python -m src.strategy"""
import json

from src.strategy import run_strategy

if __name__ == "__main__":
    result = run_strategy()
    out = {
        "主线池": [{"板块": m["sector"], "强度": m["strength"]} for m in result["mainlines"]],
        "出票": [{"代码": p["code"], "名称": p["name"], "板块": p["sector"],
                  "分数": p["score"], "价格": p["price"]} for p in result["picks"]],
    }
    print(json.dumps(out, ensure_ascii=False, indent=2))
