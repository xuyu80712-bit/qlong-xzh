"""当日选股定时调度（automation 通道不可用时的本地兜底）。

时间表（北京时间）：
  09:24 竞价末段采样（保存真实集合竞价匹配量）
  09:27 最终竞价选股 + 移交摘要
  09:30 涨停股首板/2板热度三选（昨日涨停档案 + 4~15 元 + 热度排序 + 妙想终审）
  09:35 / 10:35 / 11:35 /   13:35 / 14:35 盘中跟踪采样
  14:20 30 日滚动活股池盘中刷新（近 30 交易日涨停/炸板 + 当日炸板新增 + 当日核对清单）
  14:30 尾盘选股（严格限定核对清单标记【保留参与尾盘选股】的标的，4~15 元，龙一/龙二加权）
  15:12 热点主线收盘快照（接入 热点主线.html 同源四路数据 + 100 分主线评分）
  15:30 收盘涨停股建档（全市场涨停 + 次日合格池个股档案 + 当月复盘台账刷新）
  15:35 收盘评估（先采样再出结论快报）
  15:40 30 日滚动活股池收盘终版（当日涨停/炸板归档 + 资金覆盖核对清单与板块龙头汇总）
  15:40 DEC-001 选股智能体指令发布（→ AGENT-REVIEW/decrees/，四路读取后 15:41 提交）
  15:41 四体选股实验（生成 15:30 统一快照 → A/B/C/D 独立提交 → 台账落盘）
  15:42 提交检查（查四路是否提交，写各通道联系文件夹：缺交提醒/已交确认）
  15:42 四体复盘（用今日收盘价结算上一交易日提交，出成绩/点评/异常/一句话日报）
  15:43 四体周报/月报（周五收盘出周报；每月最后一个交易日收盘出月报归因）

轮询每 15 秒一次，错过 3 分钟内仍补跑；状态落盘避免重复执行。
状态机：执行前记 running（锁文件写入持有进程 PID），成功后改记完成时间；
进程中途被重启时，新进程回收「持有者已退出」的 running 任务，窗口内重跑。
交易日：启动时按交易所交易日历判断，休市日直接退出；日历不可用时以 09:24 报价的行情日期二次校验。
行情通道用量：通达信配额与其他应用共用，当天打满后整天不可用；本调度器只在 09:24（其他应用
09:25 之后的高峰之前）采样一次，09:27 竞价选股复用该采样，不再调用行情通道。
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
    ("09:30", "limitup_pick", "limitup_pick"),
    ("09:35", "track_0935", "track"),
    ("10:35", "track_1035", "track"),
    ("11:35", "track_1135", "track"),
    ("13:35", "track_1335", "track"),
    ("14:20", "active_pool", "active_pool"),
    ("14:30", "endday", "endday"),
    ("14:35", "track_1435", "track"),
    ("15:12", "hot_mainline", "hot_mainline"),
    ("15:30", "limitup_archive", "limitup_archive"),
    ("15:35", "evaluate", "evaluate"),
    ("15:40", "active_pool_close", "active_pool"),
    ("15:40", "decree", "decree"),
    ("15:41", "experiment", "experiment"),
    ("15:42", "check_submissions", "check_submissions"),
    ("15:42", "review", "review"),
    ("15:43", "period_report", "period_report"),
]

# 调度按北京时间执行，显式用 Asia/Shanghai 时区，避免主机处于其他时区时 cron 语义漂移
_TZ = ZoneInfo("Asia/Shanghai")

# 09:24 采样的有效报价下限：达到才允许 09:27 复用、以及据此判定休市
_PRE_MIN_VALID = 5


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


def _load_pre_quotes() -> Optional[dict]:
    """读取当日 09:24 采样；有效报价不足时返回 None（由 09:27 任务改为实时取数）。"""
    path = ap.PICK_DIR / f"{_now().strftime('%Y-%m-%d')}_pre0925.json"
    if not path.exists():
        return None
    try:
        pre = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None
    valid = sum(1 for k, q in (pre.get("quotes") or {}).items()
                if not k.startswith("_") and isinstance(q, dict) and q.get("price") is not None)
    return pre if valid >= _PRE_MIN_VALID else None


def market_closed_today(pre: dict) -> bool:
    """休市二次校验：有效报价足够且行情日期全部不是当日 → 当日休市。

    仅在交易日历不可用时使用；交易日开盘后报价日期即为当日（已由实盘采样验证）。
    """
    today = _now().strftime("%Y%m%d")
    valid = [str(q.get("as_of")) for k, q in (pre.get("quotes") or {}).items()
             if not k.startswith("_") and isinstance(q, dict) and q.get("price") is not None]
    return len(valid) >= _PRE_MIN_VALID and all(as_of != today for as_of in valid)


def refresh_first_board_pool() -> str:
    """首板池基准日不是上一交易日时，优先用上一交易日全市场涨停建档重建，缺失才降级关注池快照。"""
    from src.data.trading_calendar import prev_trading_day
    from src.strategy import first_board

    base = prev_trading_day()
    pool = first_board.load_pool() or {}
    if not base:
        return f"交易日历不可用，首板池沿用基准日 {pool.get('base_date') or '无'}"
    # 交易日历为 YYYYMMDD，归档/快照文件名与首板池基准日为 YYYY-MM-DD
    base = f"{base[:4]}-{base[4:6]}-{base[6:]}"
    if pool.get("base_date") == base:
        return f"首板池基准日 {base}，无需更新"
    archive = first_board.ARCHIVE_DIR / f"{base}.json"
    if not archive.exists():
        snapshot = ap.ROOT / "var" / "watchlist_snapshots" / f"{base}.json"
        if not snapshot.exists():
            return f"缺少 {base} 的全市场涨停建档与收盘跟踪快照，首板池仍为基准日 {pool.get('base_date') or '无'}（早盘选股将沿用旧池）"
    try:
        new = first_board.refresh_pool(base)
    except Exception as exc:  # 更新失败保留旧池，不阻断当日任务
        return f"首板池更新失败：{type(exc).__name__}: {str(exc)[:120]}；仍为基准日 {pool.get('base_date') or '无'}"
    src = "全市场涨停建档" if archive.exists() else "关注池快照降级"
    return (f"首板池[{src}]已更新为基准日 {base}：首板 {new.get('first_board_count')} 只，"
            f"剔除连板 {new.get('excluded_count')} 只")


def do_pre() -> str:
    # 同时覆盖关注池与首板池，保证 09:27 竞价选股（昨日首板口径）能直接复用本次采样
    cands = ap._candidates()
    cands.update(ap._candidates("first_board"))
    quotes = ap.fetch_quotes(list(cands))
    now = _now()
    path = ap.PICK_DIR / f"{now.strftime('%Y-%m-%d')}_pre0925.json"
    ap._save(path, {"sampled_at": now.isoformat(timespec="seconds"), "market_phase": ap.market_phase(now),
                    "provider": quotes.get("_source_note") or ap.PROVIDER, "quotes": quotes})
    return f"竞价末段采样 {len([k for k in quotes if not k.startswith('_')])}/{len(cands)} 只 → {path.name}"


def _pct(v):
    return "—" if v is None else f"{v:+.2f}%"


def _money(v):
    if v is None:
        return "—"
    return f"{v/1e8:.2f}亿" if abs(v) >= 1e8 else f"{v/1e4:.0f}万"


def do_auction() -> str:
    # 复用 09:24 采样：09:27 不再调用行情通道（该时点为其他应用的取数高峰）
    pre = _load_pre_quotes()
    r = ap.run_auction(top=5, quotes_override=(pre["quotes"] if pre else None))
    f = r.get("data_fallback") or {}
    if pre and f.get("used"):
        f["sampled_at"] = pre.get("sampled_at")
    price_label = "竞价虚拟匹配价" if f.get("used") else "开盘价"
    L = [f"# 9:27 移交｜集合竞价双方案选股 · {r['date']}", "",
         f"> 生成 {r['generated_at']}｜行情时点 {r['as_of']} {r['quote_time'] or ''}｜状态 {r['market_phase']}",
         f"> 来源 {r['provider']}；候选池 {r['candidate_source']}；覆盖 {r['quoted_count']}/{r['candidate_count']} 只", ""]
    if f.get("used") and str(f.get("reason", "")).startswith("复用"):
        L += [f"> 行情口径：09:24 竞价末段采样（{f['coverage']}，采样于 {f['sampled_at']}），09:27 未重复调用行情通道。{f['caveat']}", ""]
    elif f.get("used"):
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
    r = pick_endday_stocks(top_n=5, price_min=4.0, price_max=15.0,
                           use_active_pool=True)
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


def do_limitup_archive() -> str:
    from src.strategy.limitup_heat_pick import build_archive

    r = build_archive()
    if r.get("status") != "ok":
        return f"收盘涨停建档跳过：{r.get('status')} {r.get('note') or ''}"
    msg = (f"收盘涨停建档：涨停 {r['limit_up_count']} 只（首板 {r['first_board_count']} / "
           f"2板 {r['two_board_count']}），次日合格 {r['next_day_eligible_count']} 只，"
           f"个股档案 {r['profile_ok']}/{r['profile_total']} → {Path(r['archive_path']).name}")
    if r.get("monthly_path"):
        msg += (f"；月度台账刷新 {r['monthly_session_days']} 日 → "
                f"{Path(r['monthly_path']).name} / {Path(r['monthly_report']).name}")
    elif r.get("monthly_error"):
        msg += f"；月度台账刷新失败：{r['monthly_error']}"
    return msg


def do_active_pool() -> str:
    from src.strategy.active_stock_pool import update_pool

    r = update_pool()
    if r.get("status") != "ok":
        return f"活股池更新跳过：{r.get('status')}"
    return (f"30 日滚动活股池更新：活跃 {r['active_count']} 只"
            f"（【涨停标的】{r['success_limit_up_count']} / 【炸板试盘标的】{r['broken_try_count']}），"
            f"30 交易日移出 {r['removed_count']} 只 → {Path(r['report_path']).name}；"
            f"核对清单保留 {r.get('retained_count', 0)} 只、板块龙头 {r.get('leader_count', 0)} 只 → "
            f"{Path(r.get('checklist_path', 'output/活股池资金覆盖核对清单.md')).name}")


def do_limitup_pick() -> str:
    from src.strategy.limitup_heat_pick import pick_top3

    r = pick_top3()
    if r.get("status") != "ok":
        return f"涨停股热度三选跳过：{r.get('status')} {r.get('note') or ''}"
    return (f"涨停股热度三选：昨日档案 {r['archive_date']}，合格 {r['eligible_count']} 只，"
            f"终审放行 {r['picked']}（拦截 {r['gate_blocked']}）{r.get('note') or ''}")


def do_hot_mainline() -> str:
    from src.data.hot_mainline import build_snapshot

    r = build_snapshot()
    if r.get("status") != "ok":
        return f"热点主线快照跳过：{r.get('status')} {r.get('note') or ''}"
    return (f"热点主线收盘快照：{r['n_days']} 个交易日涨停池，"
            f"主线板块 {r['mainline_count']} 个，题材 {len(r['themes'])} 个，"
            f"来源 {r['source']['limitup']} → {Path(r['snapshot_path']).name}")


def do_decree() -> str:
    """15:40 发布当日 DEC-001 选股智能体指令到统一文件夹，供四路读取。"""
    from src.experiment.decree import publish

    today = _now().strftime("%Y-%m-%d")
    r = publish(today)
    if r.get("status") != "ok":
        return f"DEC-001 指令发布跳过：{r.get('reason')}"
    return (f"DEC-001 指令已发布 → {Path(r['path']).name} "
            f"（sha256 {r['sha256'][:8]}，接收方 {len(r['receivers'])} 路）")


def do_experiment() -> str:
    from src.experiment.runner import run_daily

    r = run_daily()
    subs = r["submissions"]
    picks = {s.agent: len(s.picks) for s in subs}
    return (f"四体选股实验：快照 {r['quote_count']} 只 → A/B/C/D 提交 "
            f"{picks} → 台账已落盘（复盘见 15:42）")


def do_check_submissions() -> str:
    """15:42 检查四路当日是否提交，写各通道联系文件夹（缺交提醒/已交确认）。"""
    from src.experiment.contacts import check_and_notify

    today = _now().strftime("%Y-%m-%d")
    r = check_and_notify(today, slot="morning")
    missing = r.get("missing") or []
    if missing:
        return f"提交检查：{len(missing)} 路缺交 {missing} → 已写入各自联系文件夹"
    return f"提交检查：四路均已提交 → 已写入各自联系文件夹"


def do_review() -> str:
    from src.experiment.runner import review_previous_day

    r = review_previous_day()
    if r.get("status") != "ok":
        return f"四体复盘跳过：{r.get('reason') or r.get('status')}"
    leader = r["scores"][0]["agent"] if r["scores"] else "—"
    return (f"四体复盘 {r['reviewed']}：领先 {leader}，异常 {len(r['anomalies'])} 项"
            f" → {Path(r['report_path']).name}")


def do_period_report() -> str:
    from src.experiment.runner import generate_period_report

    today = _now().strftime("%Y-%m-%d")
    compact = today.replace("-", "")
    msgs: list[str] = []
    if _now().weekday() == 4:  # 周五
        w = generate_period_report("weekly", today)
        msgs.append(f"周报 → {Path(w['report_path']).name}" if w.get("status") == "ok"
                    else f"周报跳过：{w.get('reason') or w.get('status')}")
    if _is_month_end(compact):
        m = generate_period_report("monthly", today)
        msgs.append(f"月报 → {Path(m['report_path']).name}" if m.get("status") == "ok"
                    else f"月报跳过：{m.get('reason') or m.get('status')}")
    if not msgs:
        return f"非周报/月报日，跳过"
    return f"四体周期报告：{'；'.join(msgs)}"


def _is_month_end(compact: str) -> bool:
    """今日是否为该月最后一个交易日（下一交易日跨月）。"""
    from src.data.trading_calendar import calendar_days

    year = int(compact[:4])
    days = calendar_days(year, allow_fetch=False)
    future = sorted(d for d, flag in days.items() if flag and d > compact)
    if not future:
        # 年末：下一交易日可能在下一年
        days = {**days, **calendar_days(year + 1, allow_fetch=False)}
        future = sorted(d for d, flag in days.items() if flag and d > compact)
    if not future:
        return False
    return future[0][:6] != compact[:6]


def run_job(kind: str) -> str:
    if kind == "hot_mainline":
        return do_hot_mainline()
    if kind == "decree":
        return do_decree()
    if kind == "check_submissions":
        return do_check_submissions()
    if kind == "experiment":
        return do_experiment()
    if kind == "review":
        return do_review()
    if kind == "period_report":
        return do_period_report()
    if kind == "pre":
        return do_pre()
    if kind == "auction":
        return do_auction()
    if kind == "limitup_pick":
        return do_limitup_pick()
    if kind == "limitup_archive":
        return do_limitup_archive()
    if kind == "active_pool":
        return do_active_pool()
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
    from src.data.trading_calendar import is_trading_day

    log("调度器启动，时间表 " + ", ".join(f"{t}:{k}" for t, k, _ in SCHEDULE))
    today = _now().strftime("%Y-%m-%d")
    trading = is_trading_day()
    if trading is False:
        log(f"{today} 为交易所休市日，当日任务跳过，退出")
        return
    if trading is None:
        log("交易日历不可用：按交易日运行，并以 09:24 报价的行情日期校验是否休市")
    log(refresh_first_board_pool())

    state = load_state()
    state = {k: v for k, v in state.items() if k.startswith(today)}
    state = recover_interrupted(state)
    save_state(state)
    while True:
        now = _now()
        cur = now.hour * 60 + now.minute
        closed = False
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
                succeeded = False
                try:
                    log(f"执行 {key} → {run_job(kind)}")
                    state[sk] = now.isoformat(timespec="seconds")
                    succeeded = True
                except Exception:
                    log(f"任务 {key} 失败：\n{traceback.format_exc()}")
                    state.pop(sk, None)
                    lock.unlink(missing_ok=True)
                save_state(state)
                if kind == "pre" and succeeded and trading is None:
                    pre = _load_pre_quotes()
                    if pre and market_closed_today(pre):
                        log(f"行情日期非 {today}，判定当日休市，跳过当日剩余任务，退出")
                        for _, later_key, _ in SCHEDULE:
                            state.setdefault(f"{today}_{later_key}", "休市跳过")
                        save_state(state)
                        closed = True
                        break
        if closed or cur > 15 * 60 + 46:
            log("当日时间表执行完毕，退出")
            break
        time.sleep(15)


if __name__ == "__main__":
    main()
