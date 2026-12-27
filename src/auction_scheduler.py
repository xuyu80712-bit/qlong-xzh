"""当日选股定时调度（automation 通道不可用时的本地兜底）。

时间表（北京时间）：
  09:24 竞价末段采样（保存真实集合竞价匹配量）
  09:27 最终竞价选股 + 移交摘要
  09:35 / 10:35 / 11:35 / 13:35 / 14:35 盘中跟踪采样
  14:30 尾盘选股（4~15 元，排除科创/创业/ST/银行/证券/保险）
  15:35 收盘评估（先采样再出结论快报）

轮询每 15 秒一次，错过 3 分钟内仍补跑；状态落盘避免重复执行。
状态机：执行前记 running（锁文件写入持有进程 PID），成功后改记完成时间；
进程中途被重启时，新进程回收「持有者已退出」的 running 任务，窗口内重跑。
启动：python src/auction_scheduler.py   （后台常驻）
"""
from __future__ import annotations

import ctypes
import json
import os
import sys
import time
import traceback
from datetime import datetime
from pathlib import Path
from typing import Optional
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from src.strategy import auction_picks as ap  # noqa: E402

STATE = ap.PICK_DIR / "scheduler_state.json"
LOG = ap.PICK_DIR / "scheduler.log"

# (HH:MM, key, handler)
SCHEDULE = [
    ("09:24", "pre0925", "pre"),
    ("09:27", "auction", "auction"),
    ("09:35", "track_0935", "track"),
    ("10:35", "track_1035", "track"),
    ("11:35", "track_1135", "track"),
    ("13:35", "track_1335", "track"),
    ("14:30", "endday", "endday"),
    ("14:35", "track_1435", "track"),
    ("15:35", "evaluate", "evaluate"),
]

# 调度按北京时间执行，显式用 Asia/Shanghai 时区，避免主机处于其他时区时 cron 语义漂移
_TZ = ZoneInfo("Asia/Shanghai")


def _now() -> datetime:
    return datetime.now(_TZ)


def log(msg: str) -> None:
    line = f"[{_now().isoformat(timespec='seconds')}] {msg}"
    print(line, flush=True)
    with LOG.open("a", encoding="utf-8") as fh:
        fh.write(line + "\n")


def load_state() -> dict:
    if STATE.exists():
        try:
            return json.loads(STATE.read_text(encoding="utf-8"))
        except Exception:
            return {}
    return {}


def save_state(s: dict) -> None:
    STATE.parent.mkdir(parents=True, exist_ok=True)
    STATE.write_text(json.dumps(s, ensure_ascii=False, indent=2), encoding="utf-8")


RUNNING = "running"


def _acquire(lock: Path) -> Optional[str]:
    """抢占任务锁并写入本进程 PID；锁已被占用时返回持有者 PID（读不到返回 "unknown"）。"""
    try:
        fd = os.open(str(lock), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError:
        try:
            return lock.read_text(encoding="utf-8").strip() or "unknown"
        except OSError:
            return "unknown"
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(str(os.getpid()))
    return None


def _pid_alive(pid: str) -> bool:
    """持有者进程是否仍在运行；无法判定时按存活处理（宁可少跑一次，不可重复执行）。"""
    if not pid.isdigit():
        return True
    if os.name != "nt":
        try:
            os.kill(int(pid), 0)
        except ProcessLookupError:
            return False
        except OSError:
            return True
        return True
    import ctypes.wintypes as wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    handle = kernel32.OpenProcess(0x1000, False, int(pid))  # PROCESS_QUERY_LIMITED_INFORMATION
    if not handle:
        return ctypes.get_last_error() == 5  # ERROR_ACCESS_DENIED：进程存在但无权查询
    try:
        code = wintypes.DWORD()
        return not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)) or code.value == 259  # STILL_ACTIVE
    finally:
        kernel32.CloseHandle(handle)


def recover_interrupted(state: dict) -> dict:
    """启动时回收上次进程中断遗留的任务：running 且持有者已退出的，释放锁以便窗口内重跑。

    持有者仍存活说明另一调度器正在执行该任务，保留原状，避免重复执行。
    """
    for key, val in list(state.items()):
        if val != RUNNING:
            continue
        lock = ap.PICK_DIR / f"{key}.lock"
        holder = lock.read_text(encoding="utf-8").strip() if lock.exists() else ""
        if holder and _pid_alive(holder):
            continue
        state.pop(key, None)
        lock.unlink(missing_ok=True)
        log(f"回收中断任务 {key}（原持有者 pid={holder or '未知'} 已退出），在时间窗口内将重跑")
    return state


def do_pre() -> str:
    cands = ap._candidates()
    quotes = ap.fetch_quotes(list(cands))
    now = _now()
    path = ap.PICK_DIR / f"{now.strftime('%Y-%m-%d')}_pre0925.json"
    ap._save(path, {"sampled_at": now.isoformat(timespec="seconds"), "market_phase": ap.market_phase(now),
                    "provider": ap.PROVIDER, "quotes": quotes})
    return f"竞价末段采样 {len([k for k in quotes if not k.startswith('_')])}/{len(cands)} 只 → {path.name}"


def _pct(v):
    return "—" if v is None else f"{v:+.2f}%"


def _money(v):
    if v is None:
        return "—"
    return f"{v/1e8:.2f}亿" if abs(v) >= 1e8 else f"{v/1e4:.0f}万"


def do_auction() -> str:
    r = ap.run_auction(top=5)
    f = r.get("data_fallback") or {}
    price_label = "竞价虚拟匹配价" if f.get("used") else "开盘价"
    L = [f"# 9:27 移交｜集合竞价双方案选股 · {r['date']}", "",
         f"> 生成 {r['generated_at']}｜行情时点 {r['as_of']} {r['quote_time'] or ''}｜状态 {r['market_phase']}",
         f"> 来源 {r['provider']}；候选池 {r['candidate_source']}；覆盖 {r['quoted_count']}/{r['candidate_count']} 只", ""]
    if f.get("used"):
        L += [f"> ⚠ **数据回退**：{f['reason']}；改用 {f['source']}（{f['coverage']}，采样于 {f['sampled_at']}）。{f['caveat']}", ""]
    for k in ("A", "B"):
        p = r["plans"][k]
        L += [f"## 方案 {k}：{p['name']}（合格 {p['eligible_count']} / 排除 {p['excluded_count']}）", "",
              f"打分逻辑：{p['logic']}｜权重 {p['weights']}", "",
              f"| 代码 | 名称 | 板块 | {price_label} | 竞价涨幅 | 量比 | 竞价额 | 得分 | 入选依据 |",
              "|---|---|---|---|---|---|---|---|---|"]
        for x in p["picks"]:
            L.append(f"| {x['code']} | {x['name']} | {x['board']} | "
                     f"{x['auction_price'] if x['auction_price'] is not None else '—'} | {_pct(x['gap_pct'])} | "
                     f"{(f'{x['volume_ratio']:.2f}' if x.get('volume_ratio') is not None else '—')} | "
                     f"{_money(x['auction_amount_yuan'])} | {x['score']:.2f} | {'；'.join(x['reasons']) or '—'} |")
        L.append("")
    a = {x['code'] for x in r['plans']['A']['picks']}
    b = {x['code'] for x in r['plans']['B']['picks']}
    L += [f"两方案重合：{'、'.join(sorted(a & b)) or '无'}", "",
          "## 板块竞价共振", "", "| 板块 | 平均竞价涨幅 |", "|---|---|"]
    for name, v in sorted(r["board_avg_gap_pct"].items(), key=lambda kv: -kv[1]):
        L.append(f"| {name} | {_pct(v)} |")
    L += ["", "## 后续", "",
          "- 全天 9:35 / 10:35 / 11:35 / 13:35 / 14:35 采样，15:35 收盘评估；以开盘价为等权买入基准。",
          "- 评估口径：等权收益、胜率、相对 27 只关注池等权基准超额、盘中最大回撤，据此判定哪套方案更合适。",
          "- 详细全候选池打分见 `output/竞价选股_YYYYMMDD_移交.md` 与 `var/auction_picks/<date>.json`。", ""]
    for n in r["notes"]:
        L.append(f"- 口径：{n}")
    L += ["", "> **免责声明**：以上内容基于公开数据和量化分析，仅供参考，不构成投资建议。市场有风险，投资需谨慎。任何投资决策应结合个人风险承受能力、资金状况和投资目标独立判断，必要时咨询持牌专业机构。过往表现不预示未来收益。", ""]
    out = ap.OUTPUT_DIR / f"竞价选股_{r['date'].replace('-', '')}_0927移交摘要.md"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text("\n".join(L), encoding="utf-8")
    return (f"竞价选股完成 phase={r['market_phase']} quote_time={r['quote_time']} "
            f"A={[(x['code'], x['score']) for x in r['plans']['A']['picks']]} "
            f"B={[(x['code'], x['score']) for x in r['plans']['B']['picks']]} 摘要={out.name}")


def do_endday() -> str:
    from src.strategy.endday_picker import pick_endday_stocks
    r = pick_endday_stocks(top_n=5, price_min=4.0, price_max=15.0)
    d = _now().strftime("%Y-%m-%d")
    # 顺带为当日尾盘候选建立个股档案
    from src.data.stock_profile import build_profiles_batch
    codes = [x["code"] for x in r["results"]]
    built = build_profiles_batch(codes) if codes else {"total": 0, "ok": 0}
    L = [f"# 尾盘选股 · {d}（14:30）", "",
         f"> 生成 {_now().isoformat(timespec='seconds')}｜来源 {r['provider']}｜价格区间 {r['price_range']}｜{r['exclude_description']}",
         f"> 硬门槛命中 {r['hard_match_total']} 只，均线多头 {r['ma_match_total']} 只，最终候选 {r['candidate_total']} 只", ""]
    if r.get("degraded"):
        L += [f"> ⚠ 数据降级：{r['degrade_reason']}；{r['coverage_note'] or ''}", ""]
    L += ["| 代码 | 名称 | 现价 | 涨幅 | 量比 | 换手 | 流通市值 | 板块 | 均线多头 | 命中 |",
          "|---|---|---|---|---|---|---|---|---|---|"]
    for x in r["results"]:
        L.append(f"| {x['code']} | {x['name']} | {x['price'] if x['price'] is not None else '—'} | "
                 f"{_pct(x['change'])} | "
                 f"{(f'{x['volume_ratio']:.2f}' if x.get('volume_ratio') is not None else '—')} | "
                 f"{(f'{x['turnover']:.2f}%' if x.get('turnover') is not None else '—')} | "
                 f"{_money(x['float_mv'])} | {x.get('sector') or '—'} | "
                 f"{'✓' if x['ma_bull'] else '—'} | {x['matched_summary']} |")
    L += ["", "## 建档", "",
          f"- 已为 {built['ok']}/{built['total']} 只尾盘候选建立个股档案（失败 {built['failed']} 只）", ""]
    L += ["", "## 口径与提醒", ""]
    for n in r["notes"]:
        L.append(f"- {n}")
    L += ["", "> **免责声明**：以上内容基于公开数据和量化分析，仅供参考，不构成投资建议。市场有风险，投资需谨慎。任何投资决策应结合个人风险承受能力、资金状况和投资目标独立判断，必要时咨询持牌专业机构。过往表现不预示未来收益。", ""]
    out = ap.OUTPUT_DIR / f"尾盘选股_{d.replace('-', '')}.md"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text("\n".join(L), encoding="utf-8")
    return (f"尾盘选股硬门槛 {r['hard_match_total']} 只，候选 {r['candidate_total']} 只，"
            f"Top5 {[x['code'] for x in r['results'][:5]]}，建档 {built['ok']}/{built['total']} → 报告 {out.name}")


def run_job(kind: str) -> str:
    if kind == "pre":
        return do_pre()
    if kind == "auction":
        return do_auction()
    if kind == "endday":
        return do_endday()
    if kind == "track":
        s = ap.run_track()
        return f"采样 {s['sample_count']} 次，A {s['conclusion']['A']['avg_ret_pct']}% / B {s['conclusion']['B']['avg_ret_pct']}% / 基准 {s['conclusion']['universe_avg_ret_pct']}%"
    if kind == "evaluate":
        e = ap.run_evaluate()
        return f"收盘评估：{e['conclusion']['verdict']}；{e['conclusion']['reason']}；报告 {Path(e['report']).name}"
    raise ValueError(kind)


def main() -> None:
    log("调度器启动，时间表 " + ", ".join(f"{t}:{k}" for t, k, _ in SCHEDULE))
    state = load_state()
    today = _now().strftime("%Y-%m-%d")
    state = {k: v for k, v in state.items() if k.startswith(today)}
    state = recover_interrupted(state)
    save_state(state)
    while True:
        now = _now()
        cur = now.hour * 60 + now.minute
        for hhmm, key, kind in SCHEDULE:
            h, m = map(int, hhmm.split(":"))
            target = h * 60 + m
            sk = f"{now.strftime('%Y-%m-%d')}_{key}"
            if sk in state:
                continue
            if 0 <= cur - target <= 3:  # 到点或 3 分钟内补跑
                # 文件锁：允许守护进程与后台调度器并存，但同一任务只执行一次
                lock = ap.PICK_DIR / f"{sk}.lock"
                holder = _acquire(lock)
                if holder is not None:
                    state[sk] = f"已由另一调度器执行（pid={holder}）"
                    save_state(state)
                    continue
                state[sk] = RUNNING
                save_state(state)
                try:
                    log(f"执行 {key} → {run_job(kind)}")
                    state[sk] = now.isoformat(timespec="seconds")
                except Exception:
                    log(f"任务 {key} 失败：\n{traceback.format_exc()}")
                    state.pop(sk, None)
                    lock.unlink(missing_ok=True)
                save_state(state)
        if cur > 15 * 60 + 40:
            log("当日时间表执行完毕，退出")
            break
        time.sleep(15)


if __name__ == "__main__":
    main()
