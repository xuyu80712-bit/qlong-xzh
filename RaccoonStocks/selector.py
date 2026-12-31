"""小浣熊并行选股：09:27 竞价、14:30 尾盘独立研究排序；只读系统留痕，不交易。"""
from __future__ import annotations

import argparse
import json
import math
import re
import time
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
HOME = ROOT / "RaccoonStocks"
TZ = ZoneInfo("Asia/Shanghai")
MAIN = ("600", "601", "603", "605", "000", "001", "002", "003")
DISCLAIMER = "仅为研究观察，不构成投资建议；未核实可交易性或最新公告时不应据此交易。"


def load(path: Path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def number(value):
    try:
        result = float(value) if value is not None and value != "" else None
        return result if result is not None and math.isfinite(result) else None
    except (ValueError, TypeError):
        return None


def eligible(code, name, price):
    return bool(re.fullmatch(r"\d{6}", str(code))) and str(code).startswith(MAIN) and \
        not any(token in str(name).upper() for token in ("ST", "退")) and \
        price is not None and 4 <= price <= 15


def parse_stamp(value):
    """解析上游时点；无时区时按北京时间理解，无法解析返回 None。"""
    if not value:
        return None
    text = str(value).strip().replace("Z", "+00:00")
    try:
        stamp = datetime.fromisoformat(text)
    except ValueError:
        return None
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=TZ)
    return stamp.astimezone(TZ)


def stamp_text(value):
    stamp = parse_stamp(value)
    return stamp.strftime("%Y-%m-%d %H:%M:%S") if stamp else None


def age_minutes(stamp, now):
    return (now - stamp).total_seconds() / 60 if stamp else None


def current_rule(day=None):
    """按 active.json 加载规则；仅合并本通道已生效的本地覆盖，未知版本即停止。"""
    pointer = load(HOME / "rules/active.json")
    version = pointer.get("active_version") if isinstance(pointer, dict) else None
    if not version or not re.fullmatch(r"v\d+(?:\.\d+)?", str(version)):
        raise ValueError("选股规则版本未核对；停止运行")
    rule = load(HOME / "rules" / f"{version}.json")
    if not isinstance(rule, dict) or rule.get("version") != version:
        raise ValueError("选股规则文件缺失或版本不一致")
    for mode in ("morning", "tail"):
        section = rule.get(mode)
        if not isinstance(section, dict) or not isinstance(section.get("max_candidates"), int):
            raise ValueError(f"规则缺少 {mode} 配置")
    override = load(HOME / "rules/local_override.json")
    if isinstance(override, dict):
        effective = str(override.get("effective_from") or "")
        if not effective or day is None or effective <= day:
            for key in ("min_score", "max_candidates"):
                if key in override and (key != "max_candidates" or isinstance(override[key], int)):
                    for mode in ("morning", "tail"):
                        rule[mode][key] = override[key]
            rule["local_override"] = override
    return rule


def _source_path(mode, day):
    if mode == "morning":
        return ROOT / "var/auction_picks" / f"{day[:4]}-{day[4:6]}-{day[6:]}_first_board.json"
    return ROOT / "output" / f"尾盘选股_{day}.md"


def _wait_for_source(mode, day, timeout):
    """只等待上游文件落盘且时点不晚于当前；不生成、不补造任何上游数据。"""
    path = _source_path(mode, day)
    deadline = time.monotonic() + max(0, timeout)
    while time.monotonic() <= deadline:
        if path.exists():
            if mode == "morning":
                payload = load(path)
                stamp = parse_stamp(payload.get("generated_at")) if isinstance(payload, dict) else None
            else:
                try:
                    text = path.read_text(encoding="utf-8")
                except OSError:
                    text = ""
                match = re.search(r"生成\s*(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:[+-]\d{2}:\d{2})?)", text)
                stamp = parse_stamp(match.group(1)) if match else None
            if stamp and stamp <= datetime.now(TZ):
                return True
        time.sleep(2)
    return False


def morning(day, now, decision):
    gaps = []
    path = _source_path("morning", day)
    snapshot = load(path)
    max_age = number(decision.get("snapshot_max_age_minutes")) or 20
    price_min, price_max = decision.get("price_range") or (4, 15)
    gap_min, gap_max = decision.get("gap_pct_range") or (0, 6)
    min_vr = number(decision.get("min_volume_ratio")) or 1.0
    min_dist = number(decision.get("min_distance_to_limit_pct")) or 0.5
    min_score = number(decision.get("min_score")) or 0
    max_candidates = int(decision.get("max_candidates") or 3)
    if not isinstance(snapshot, dict):
        return [], ["09:27 首板竞价快照缺失"], {"source": str(path.relative_to(ROOT))}
    if str(snapshot.get("date", "")).replace("-", "") != day or str(snapshot.get("as_of", "")).replace("-", "") != day:
        gaps.append("09:27 竞价快照日期不是当日")
    generated = parse_stamp(snapshot.get("generated_at"))
    if not generated:
        gaps.append("09:27 竞价快照缺少可解析的生成时点")
    else:
        if generated.strftime("%Y%m%d") != day:
            gaps.append("09:27 竞价快照生成时点不是当日")
        if generated > now:
            gaps.append("09:27 竞价快照生成时点晚于运行时间")
        age = age_minutes(generated, now)
        if age is None or not 0 <= age <= max_age:
            gaps.append(f"09:27 竞价快照超过 {max_age:g} 分钟或时点无效")
        if not ("09:25" <= generated.strftime("%H:%M") <= "09:40"):
            gaps.append("09:27 竞价快照不在早盘竞价时段")
    universe = snapshot.get("universe")
    if not isinstance(universe, list) or not universe:
        gaps.append("09:27 首板竞价快照没有候选池")
    if gaps:
        return [], gaps, {"source": str(path.relative_to(ROOT)),
                          "generated_at": stamp_text(snapshot.get("generated_at")),
                          "quote_time": snapshot.get("quote_time")}

    fallback = snapshot.get("data_fallback") or {}
    used_fallback = bool(fallback.get("used"))
    source_note = "09:24 竞价末段采样（非 09:25 最终开盘价）" if used_fallback else "09:25 开盘竞价快照"
    rows = []
    for raw in universe:
        if not isinstance(raw, dict):
            continue
        code = str(raw.get("code", "")).zfill(6)
        name = str(raw.get("name") or "")
        price = number(raw.get("price"))
        gap = number(raw.get("gap_pct"))
        volume_ratio = number(raw.get("volume_ratio"))
        amount_ratio = number(raw.get("auction_amount_ratio_pct"))
        unmatched = number(raw.get("unmatched_buy_ratio"))
        board_gap = number(raw.get("board_avg_gap_pct"))
        distance = number(raw.get("distance_to_limit_up_pct"))
        market_cap = number(raw.get("market_cap_yuan"))
        if not eligible(code, name, price) or not (price_min <= price <= price_max):
            continue
        if raw.get("is_one_word_limit") or raw.get("at_limit_up"):
            continue
        if any(value is None for value in (gap, volume_ratio, amount_ratio, unmatched,
                                           board_gap, distance, market_cap)):
            continue
        if not (gap_min <= gap <= gap_max) or volume_ratio < min_vr or distance < min_dist:
            continue
        if amount_ratio <= 0 or market_cap <= 0:
            continue
        market_cap_yi = market_cap / 1e8
        score = round(
            max(0.0, 20 - 2 * abs(gap - 3))
            + min(volume_ratio, 8) * 2.5
            + min(max(amount_ratio, 0), 1.0) * 20
            + min(max(unmatched, 0), 2.0) * 5
            + min(max(board_gap, 0), 8) * 1.5
            + min(max(distance, 0), 10) * 0.5
            + (10 if market_cap_yi <= 100 else 6 if market_cap_yi <= 250 else 2),
            2,
        )
        if score < min_score:
            continue
        reasons = [
            f"竞价高开 {gap:+.2f}%（0—6% 温和区间）",
            f"量比 {volume_ratio:.2f}",
            f"竞价额/流通市值 {amount_ratio:.2f}%",
            f"净委买/匹配量 {unmatched:+.2f}",
            f"板块竞价 {board_gap:+.2f}%",
            f"距涨停 {distance:.2f}%",
            f"流通市值 {market_cap_yi:.1f}亿",
        ]
        rows.append({
            "code": code, "name": name, "price": price, "score": score,
            "gap_pct": round(gap, 2), "change_pct": round(gap, 2),
            "volume_ratio": round(volume_ratio, 2),
            "auction_amount_ratio_pct": round(amount_ratio, 2),
            "unmatched_buy_ratio": round(unmatched, 2),
            "board_avg_gap_pct": round(board_gap, 2),
            "distance_to_limit_up_pct": round(distance, 2),
            "market_cap_yi": round(market_cap_yi, 2),
            "reasons": reasons,
            "risk": f"{source_note}；需复核盘口可成交性与公告时效",
        })
    rows.sort(key=lambda item: (-item["score"], item["code"]))
    sources = {"source": str(path.relative_to(ROOT)),
               "generated_at": stamp_text(snapshot.get("generated_at")),
               "quote_time": snapshot.get("quote_time"),
               "quote_mode": "09:24竞价末段" if used_fallback else "09:25竞价",
               "universe_count": len(universe)}
    if not rows:
        return [], ["合格候选为零；独立门槛不放宽，也不硬凑三只"], sources
    return rows[:max_candidates], [], sources


def _parse_tail_report(text):
    generated = None
    for line in text.splitlines():
        match = re.search(r"生成\s*(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:[+-]\d{2}:\d{2})?)", line)
        if match:
            generated = parse_stamp(match.group(1))
            break
    rows = []
    in_table = False
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith("| 代码 | 名称 | 现价 |"):
            in_table = True
            continue
        if not in_table:
            continue
        if not stripped.startswith("|"):
            break
        parts = [part.strip() for part in stripped.strip("|").split("|")]
        if len(parts) < 10 or parts[0] in ("代码", "---"):
            continue
        if set(parts[0]) <= set("-: "):
            continue
        rows.append(parts)
    return generated, rows


def _prior_features(day, codes):
    """只用运行日之前的 Tushare 日线缓存，计算 5/10 日趋势与量能。"""
    try:
        import pandas as pd
    except ImportError:
        return {}, ["缺少 pandas，无法计算前日特征"]
    files = sorted((ROOT / "var/factor_cache/raw").glob("????????.parquet"))
    files = [path for path in files if path.stem < day][-25:]
    if not files:
        return {}, ["运行日前缺少 Tushare 日线缓存"]
    try:
        frames = [pd.read_parquet(path, columns=["ts_code", "trade_date", "close", "vol"]) for path in files]
    except (OSError, ValueError) as exc:
        return {}, [f"读取 Tushare 日线缓存失败：{type(exc).__name__}"]
    frame = pd.concat(frames, ignore_index=True)
    frame["code"] = frame["ts_code"].astype(str).str.split(".").str[0]
    features = {}
    for code in codes:
        part = frame[frame["code"] == code].sort_values("trade_date")
        closes = [number(value) for value in part["close"].tolist()]
        volumes = [number(value) for value in part["vol"].tolist()]
        closes = [value for value in closes if value is not None]
        volumes = [value for value in volumes if value is not None]
        if len(closes) < 10 or len(volumes) < 10:
            continue
        ma5 = closes[-1] / (sum(closes[-5:]) / 5) * 100 - 100
        ma10 = closes[-1] / (sum(closes[-10:]) / 10) * 100 - 100
        ret5 = (closes[-1] / closes[-6] - 1) * 100 if len(closes) >= 6 else None
        volume_ratio = (sum(volumes[-5:]) / 5) / (sum(volumes[-20:]) / 20) if len(volumes) >= 20 and sum(volumes[-20:]) else None
        features[code] = {"bars": len(closes), "last_trade_date": str(part["trade_date"].iloc[-1]),
                          "ma5_pct": round(ma5, 2), "ma10_pct": round(ma10, 2),
                          "ret5_pct": round(ret5, 2) if ret5 is not None else None,
                          "vol_ratio_5_20": round(volume_ratio, 2) if volume_ratio is not None else None}
    return features, []


def tail(day, now, decision):
    gaps = []
    path = _source_path("tail", day)
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return [], ["14:30 尾盘候选表缺失"], {"source": str(path.relative_to(ROOT))}
    generated, table = _parse_tail_report(text)
    max_age = number(decision.get("snapshot_max_age_minutes")) or 15
    price_min, price_max = decision.get("price_range") or (4, 15)
    change_min, change_max = decision.get("change_pct_range") or (2, 5)
    min_vr = number(decision.get("min_volume_ratio")) or 1.5
    turnover_min, turnover_max = decision.get("turnover_range") or (3, 15)
    min_score = number(decision.get("min_score")) or 0
    max_candidates = int(decision.get("max_candidates") or 3)
    if not generated:
        gaps.append("14:30 尾盘候选表缺少生成时点")
    else:
        if generated.strftime("%Y%m%d") != day:
            gaps.append("14:30 尾盘候选表生成时点不是当日")
        if generated > now:
            gaps.append("14:30 尾盘候选表生成时点晚于运行时间")
        age = age_minutes(generated, now)
        if age is None or not 0 <= age <= max_age:
            gaps.append(f"14:30 尾盘候选表超过 {max_age:g} 分钟或时点无效")
        if not ("14:25" <= generated.strftime("%H:%M") <= "14:58"):
            gaps.append("14:30 尾盘候选表不在午后尾盘时段")
    if not table:
        gaps.append("14:30 尾盘候选表没有可解析的股票行")
    if gaps:
        return [], gaps, {"source": str(path.relative_to(ROOT)),
                          "generated_at": stamp_text(generated)}

    degraded = "数据降级" in text or "数据回退" in text
    codes = [str(parts[0]).zfill(6) for parts in table]
    features, feature_gaps = _prior_features(day, codes)
    if feature_gaps:
        return [], feature_gaps, {"source": str(path.relative_to(ROOT)),
                                  "generated_at": stamp_text(generated)}
    rows = []
    missing_features = 0
    missing_float_mv = 0
    for parts in table:
        code = str(parts[0]).zfill(6)
        name = str(parts[1])
        price = number(str(parts[2]).replace("元", ""))
        change = number(str(parts[3]).replace("%", "").replace("+", ""))
        volume_ratio = number(parts[4])
        turnover = number(str(parts[5]).replace("%", ""))
        float_mv = number(str(parts[6]).replace("亿", ""))
        matched = str(parts[9])
        if not eligible(code, name, price) or not (price_min <= price <= price_max):
            continue
        if any(value is None for value in (change, volume_ratio, turnover)):
            continue
        if not (change_min <= change <= change_max) or volume_ratio < min_vr:
            continue
        if not (turnover_min <= turnover <= turnover_max):
            continue
        feature = features.get(code)
        if not feature or feature["last_trade_date"] >= day:
            missing_features += 1
            continue
        ret5 = feature["ret5_pct"]
        vol_ratio = feature["vol_ratio_5_20"]
        matched_count = 0
        match = re.match(r"(\d+)\s*/\s*7", matched)
        if match:
            matched_count = min(int(match.group(1)), 7)
        score = round(
            max(0.0, 15 - 3 * abs(change - 3.5))
            + min(volume_ratio, 8) * 2
            + max(0.0, 10 - 1.5 * abs(turnover - 6))
            + (0 if float_mv is None else 10 if float_mv <= 30 else 7 if float_mv <= 60 else 4)
            + (6 if feature["ma5_pct"] > 0 else 0)
            + (6 if feature["ma10_pct"] > 0 else 0)
            + (min(max(ret5, 0), 8) if ret5 is not None else 0)
            + (min(max(vol_ratio, 0), 2) * 4 if vol_ratio is not None else 0)
            + matched_count / 7 * 5,
            2,
        )
        if score < min_score:
            continue
        reasons = [
            f"尾盘涨幅 {change:+.2f}%（2%—5% 区间）",
            f"量比 {volume_ratio:.2f}，换手 {turnover:.2f}%",
            f"流通市值 {float_mv:.1f}亿" if float_mv is not None else "流通市值缺失（系统降级）",
            f"昨收相对5日线 {feature['ma5_pct']:+.2f}%、10日线 {feature['ma10_pct']:+.2f}%",
            f"前5日动量 {ret5:+.2f}%" if ret5 is not None else "前5日动量不可用",
            f"5/20日量能比 {vol_ratio:.2f}" if vol_ratio is not None else "5/20日量能比不可用",
            f"系统匹配 {matched}",
        ]
        risk = ("系统尾盘数据降级（均线多头缺失），仅对系统候选表做独立复排；尾盘盘口与公告需复核"
                if degraded else "尾盘盘口与公告需复核；快照价非成交价")
        if float_mv is None:
            missing_float_mv += 1
            risk += "；系统表缺少流通市值，市值因子未计分"
        rows.append({
            "code": code, "name": name, "price": price, "score": score,
            "change_pct": round(change, 2), "volume_ratio": round(volume_ratio, 2),
            "turnover_pct": round(turnover, 2),
            "float_mv_yi": round(float_mv, 2) if float_mv is not None else None,
            "prior": feature, "reasons": reasons, "risk": risk,
        })
    rows.sort(key=lambda item: (-item["score"], item["code"]))
    sources = {"source": str(path.relative_to(ROOT)),
               "generated_at": stamp_text(generated),
               "degraded": degraded,
               "system_rows": len(table),
               "missing_prior_features": missing_features,
               "missing_float_mv": missing_float_mv}
    if not rows:
        return [], ["合格候选为零；独立门槛不放宽，也不硬凑三只"], sources
    return rows[:max_candidates], [], sources


def render_report(mode, day, result, replay=False):
    title = "回放校验" if replay else "独立观察"
    label = "早盘 09:27" if mode == "morning" else "尾盘 14:30"
    decision = result["adaptive_decision"]
    lines = [f"# 小浣熊 {label} {title}（{day}）", "",
             f"- 状态：{result['status']}｜运行时点：{result['run_at']}",
             f"- 来源时点：{result['sources']}",
             f"- 规则：{result['rule_version']} / {decision['policy_version']}，动作：{decision['action']}，原因：{decision['reason']}",
             f"- 历史可核实：{decision['metrics']['verified_proxy']} / {decision['metrics']['selected']}；收盘代理命中：{decision['metrics']['t1_close_ge_4_count']} / {decision['metrics']['verified_proxy']}",
             f"- 缺口：{'；'.join(result['gaps']) or '无'}", "",
             "| 排名 | 代码 | 名称 | 快照价 | 研究分 | 选股理由 | 风险 |",
             "|---:|---|---|---:|---:|---|---|"]
    for rank, item in enumerate(result["picks"], 1):
        reasons = "；".join(item.get("reasons") or [])
        lines.append(f"| {rank} | {item['code']} | {item['name']} | {item['price']} | {item['score']} | {reasons} | {item.get('risk', '')} |")
    if not result["picks"]:
        lines.append("| — | 不出票 | — | — | — | 数据/门槛未满足 | — |")
    lines.extend(["", DISCLAIMER])
    return "\n".join(lines) + "\n"


def run(mode, day, now=None, save=True, replay=False, wait=0):
    now = now or datetime.now(TZ)
    if now.tzinfo is None:
        now = now.replace(tzinfo=TZ)
    if mode not in ("morning", "tail"):
        raise ValueError("mode 仅允许 morning/tail")
    if not re.fullmatch(r"\d{8}", day):
        raise ValueError("日期需为 YYYYMMDD")
    folder = HOME / ("replay" if replay else "runs")
    report_folder = HOME / ("replay" if replay else "reports")
    archive_path = folder / f"{day}_{mode}.json"
    report_path = report_folder / f"{day}_{mode}.md"
    if save and (archive_path.exists() or report_path.exists()):
        raise FileExistsError(f"同日独立运行或报告已存在，禁止覆盖：{archive_path} / {report_path}")
    rule = current_rule(day)
    from review import adaptive_decision
    decision = adaptive_decision(mode, day)
    result = {"mode": mode, "date": day, "run_at": now.isoformat(timespec="seconds"),
              "replay": replay, "rule_version": rule["version"], "adaptive_decision": decision,
              "status": "no_pick", "picks": [], "gaps": [], "sources": {},
              "disclaimer": DISCLAIMER}
    if not replay and now.strftime("%Y%m%d") != day:
        result["gaps"] = ["仅执行当前工作日，不把历史或未来快照冒充盘中结果"]
    elif now.weekday() >= 5:
        result["gaps"] = ["周末休市，不输出研究候选"]
    else:
        if wait and save and not replay:
            _wait_for_source(mode, day, wait)
            now = datetime.now(TZ)
            result["run_at"] = now.isoformat(timespec="seconds")
        clock = now.strftime("%H:%M")
        if mode == "morning" and not ("09:27" <= clock <= "09:40"):
            result["gaps"] = ["早盘仅在北京时间 09:27—09:40 执行"]
        elif mode == "tail" and not ("14:30" <= clock <= "14:57"):
            result["gaps"] = ["尾盘仅在北京时间 14:30—14:57 执行"]
        else:
            picks, gaps, sources = (morning if mode == "morning" else tail)(day, now, decision)
            if not picks and not gaps:
                gaps = ["合格候选为零；独立门槛不放宽，也不硬凑三只"]
            result.update({"picks": picks, "gaps": gaps, "sources": sources,
                           "status": "candidates" if picks else "no_pick"})
    if save:
        folder.mkdir(parents=True, exist_ok=True)
        with archive_path.open("x", encoding="utf-8") as target:
            target.write(json.dumps(result, ensure_ascii=False, indent=2) + "\n")
        report_folder.mkdir(parents=True, exist_ok=True)
        if not report_path.exists():
            report_path.write_text(render_report(mode, day, result, replay), encoding="utf-8")
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("mode", choices=("morning", "tail"))
    parser.add_argument("--date", default=datetime.now(TZ).strftime("%Y%m%d"))
    parser.add_argument("--wait", type=int, default=0, help="等待上游落盘的最大秒数")
    parser.add_argument("--replay", action="store_true", help="只写 replay/，不计入正式台账")
    parser.add_argument("--now", help="回放时点 ISO 8601；仅配合 --replay")
    args = parser.parse_args()
    now = datetime.fromisoformat(args.now) if args.now else None
    output = run(args.mode, args.date, now=now, replay=args.replay, wait=args.wait)
    print(json.dumps({key: output[key] for key in ("date", "mode", "status", "picks", "gaps", "sources")},
                     ensure_ascii=False))
