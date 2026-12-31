"""统一主线只读裁决层（QILONG-NEXT）。

背景：系统内存在三套「主线」口径，历史上容易在不同报告里给出互相矛盾的结论。
本模块建立**唯一主线权威**，只读取已落盘快照，不修改任何生产策略、评分或出票规则。

三源角色（冻结口径）：
  HOT_MAINLINE      -> 唯一主线权威：四路评分、四档评级、个股题材归属。
                       数据：var/hot_mainline/hot_mainline_<YYYYMMDD>.json
  MAINLINE_INTEL    -> 大盘档位与资金兑现/脉冲风险提示，不产出主线清单。
                       数据：var/mainline_intel/intel_<YYYYMMDD>.json
  STRATEGY_KEYWORDS -> config/strategy.json 静态/动态关键词，仅供历史回测兼容，
                       不参与当日主线裁决。
  EM_FENGKOU        -> 益盟「当日风口」人工交叉校验源；依赖客户端登录态，
                       不作为自动依赖，也不写入主线裁决字段。

裁决规则：
  1. 当日 HOT_MAINLINE 快照存在 -> 以其中 rating >= 主线候选(70) 的板块为主线清单；
     mainline_count 沿用快照原值（>=70 的 xu_plates 数量），不重新造分。
  2. 当日快照缺失 -> 返回 SNAPSHOT_UNAVAILABLE，不回退旧快照冒充当日；
     旧快照仅可作为 MAINLINE_STALE 提示单独列出。
  3. MAINLINE_INTEL 的 regime 仅作为 regime_hint，不混入主线清单或个股主线评级。
"""
from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

ROOT = Path(__file__).resolve().parents[2]
HOT_DIR = ROOT / "var" / "hot_mainline"
INTEL_DIR = ROOT / "var" / "mainline_intel"

AUTHORITY = "HOT_MAINLINE"
MAINLINE_MIN_SCORE = 70.0
CANDIDATE_MIN_SCORE = 50.0
SOURCE_ROLES = {
    "HOT_MAINLINE": "唯一主线权威（题材/板块评级/个股归属）",
    "MAINLINE_INTEL": "大盘档位与资金风险提示，不产出主线清单",
    "STRATEGY_KEYWORDS": "历史回测兼容，不参与当日主线裁决",
    "EM_FENGKOU": "益盟当日风口人工交叉校验，不作为自动依赖",
}


def _compact(as_of: str) -> str:
    return as_of.replace("-", "")


def _read_json(path: Path) -> Optional[Dict[str, Any]]:
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except (ValueError, OSError):
        return None


def _rating_of(plate: Dict[str, Any]) -> str:
    return str(plate.get("rating") or "").strip("【】[]")


def resolve(as_of: Optional[str] = None) -> Dict[str, Any]:
    """返回统一主线只读视图。

    as_of 格式 YYYY-MM-DD 或 YYYYMMDD；省略时读取 latest.json 的 date。
    """
    latest = _read_json(HOT_DIR / "latest.json")
    if as_of is None:
        as_of = str((latest or {}).get("date") or "")
    if not as_of:
        return {"status": "SNAPSHOT_UNAVAILABLE", "authority": AUTHORITY,
                "as_of": None, "reason": "未提供 as_of 且 latest.json 缺失"}
    compact = _compact(as_of)
    snap = _read_json(HOT_DIR / f"hot_mainline_{compact}.json")
    if snap is None:
        return {"status": "SNAPSHOT_UNAVAILABLE", "authority": AUTHORITY,
                "as_of": as_of, "source_file": None,
                "reason": f"当日主线快照缺失：var/hot_mainline/hot_mainline_{compact}.json",
                "source_roles": SOURCE_ROLES}

    plates = snap.get("xu_plates") or []
    mainlines: List[Dict[str, Any]] = []
    for p in plates:
        strength = float(p.get("strength") or 0.0)
        rating = _rating_of(p)
        if strength >= MAINLINE_MIN_SCORE or rating in ("核心主线", "主线候选"):
            mainlines.append({"name": p.get("name"), "strength": strength,
                              "rating": rating, "flow": p.get("flow")})
    mainlines.sort(key=lambda x: -x["strength"])

    intel = _read_json(INTEL_DIR / f"intel_{compact}.json") or {}
    regime = intel.get("regime") or {}
    generated_at = snap.get("generated_at")

    return {
        "status": "OK",
        "authority": AUTHORITY,
        "as_of": as_of,
        "source_file": f"var/hot_mainline/hot_mainline_{compact}.json",
        "generated_at": generated_at,
        "mainline_count": int(snap.get("mainline_count") or len(mainlines)),
        "mainlines": mainlines,
        "stock_mainline": snap.get("stock_mainline") or {},
        "data_gaps": snap.get("data_gaps") or [],
        "regime_hint": {
            "source": f"var/mainline_intel/intel_{compact}.json",
            "generated_at": intel.get("generated_at"),
            "regime": regime.get("regime"),
            "regime_label": regime.get("regime_label"),
            "up_ratio": regime.get("up_ratio"),
            "note": "仅作大盘环境提示，不参与主线清单与个股主线评级",
        },
        "source_roles": SOURCE_ROLES,
    }


def stock_mainline_of(code: str, as_of: Optional[str] = None) -> Optional[Dict[str, Any]]:
    """取单只个股的统一主线归属（无当日权威快照返回 None，不回退旧快照）。"""
    view = resolve(as_of)
    if view.get("status") != "OK":
        return None
    return (view.get("stock_mainline") or {}).get(code)


if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser(description="只读输出统一主线视图")
    ap.add_argument("--as-of", default=None)
    args = ap.parse_args()
    print(json.dumps(resolve(args.as_of), ensure_ascii=False, indent=2))
