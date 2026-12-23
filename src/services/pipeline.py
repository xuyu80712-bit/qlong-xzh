"""端到端分析流水线：拉板块成分股 → 评分 → 回测 → 生成报告（可选发邮件）

用法：
    python -m src.cli 白酒 --max 10 --email you@qq.com
或作为库：
    from src.services.pipeline import run_analysis
    report = run_analysis("白酒", max_constituents=10)
    print(report.to_markdown())
"""
import logging
from dataclasses import dataclass, field
from datetime import datetime
from typing import Callable, Dict, List, Optional

import pandas as pd

from src.data.pool import (
    PoolBacktestResult,
    PoolScoringResult,
    TDXPoolDataSource,
    backtest_pool,
    default_ma_signal,
    score_pool,
)
from src.data.tdx_client import TDXClient
from src.plugins.email_notifier import EmailNotifier

logger = logging.getLogger(__name__)


@dataclass
class AnalysisReport:
    board: str
    as_of: datetime
    constituents: List[Dict[str, str]]
    scoring: PoolScoringResult
    backtests: List[PoolBacktestResult]

    def _name(self, code: str) -> str:
        for c in self.constituents:
            if c["code"] == code:
                return c["name"]
        return code

    def _rows(self) -> List[dict]:
        """把评分与回测结果按代码合并成一行"""
        scored = {r.universe_id: r for r in self.scoring.results}
        backtest = {r.code: r for r in self.backtests}
        rows = []
        for c in self.constituents:
            code = c["code"]
            s = scored.get(code)
            b = backtest.get(code)
            rets = [x.total_return for x in b.results] if (b and b.ok and b.results) else []
            sharpes = [x.sharpe_ratio for x in b.results] if (b and b.ok and b.results) else []
            rows.append({
                "code": code,
                "name": c["name"],
                "score": s.score if s else None,
                "market_cap": (s.factor_scores.get("market_cap") if s else None),
                "avg_return": sum(rets) / len(rets) if rets else None,
                "avg_sharpe": sum(sharpes) / len(sharpes) if sharpes else None,
                "seg_returns": rets,
                "error": b.error if b else None,
            })
        # 有分的按分降序，没分的排后
        return sorted(rows, key=lambda r: (r["score"] is None, -(r["score"] or 0.0)))

    def to_markdown(self) -> str:
        lines = [
            f"# 板块分析报告：{self.board}",
            "",
            f"- 日期：{self.as_of.date()}",
            f"- 成分股：{len(self.constituents)} 只",
            "",
            "## 综合结果",
            "",
            "| 代码 | 名称 | 综合分 | 市值(亿) | 平均收益 | 平均夏普 | 分段收益 |",
            "|---|---|---|---|---|---|---|",
        ]
        for r in self._rows():
            cap = f"{r['market_cap'] / 1e8:.0f}" if r["market_cap"] else "-"
            score = f"{r['score']:.3f}" if r["score"] is not None else "不可用"
            avg = f"{r['avg_return']:+.2%}" if r["avg_return"] is not None else "-"
            sharpe = f"{r['avg_sharpe']:.2f}" if r["avg_sharpe"] is not None else "-"
            seg = " / ".join(f"{x:+.1%}" for x in r["seg_returns"]) if r["seg_returns"] else (r["error"] or "-")
            lines.append(f"| {r['code']} | {r['name']} | {score} | {cap} | {avg} | {sharpe} | {seg} |")
        lines.append("")
        unavailable = [r["code"] for r in self._rows() if r["score"] is None]
        if unavailable:
            lines.append(f"无法评分 {len(unavailable)} 只：{'、'.join(unavailable)}")
            lines.append("")
        return "\n".join(lines)


def run_analysis(
    board: str,
    max_constituents: Optional[int] = None,
    signal_fn: Callable[[pd.DataFrame], pd.Series] = default_ma_signal,
    rolling_window: int = 60,
    sample_out_sizes: List[int] = (60,),
    initial_capital: float = 100_000.0,
    transaction_cost: float = 0.001,
    want_num: int = 250,
    adjust: str = "1",
    client: Optional[TDXClient] = None,
    email_to: Optional[str] = None,
) -> AnalysisReport:
    """一步完成：拉板块 → 评分 → 回测 → 报告。email_to 非空时发送邮件（失败只警告）"""
    ds = TDXPoolDataSource(client)
    constituents = ds.get_board_constituents(board, max_constituents=max_constituents)
    codes = [c["code"] for c in constituents]
    setcode = {c["code"]: c["setcode"] for c in constituents}

    scoring = score_pool(codes, setcode=setcode, want_num=60, adjust=adjust, client=ds.client)
    backtests = backtest_pool(
        codes, setcode=setcode, signal_fn=signal_fn, rolling_window=rolling_window,
        sample_out_sizes=sample_out_sizes, initial_capital=initial_capital,
        transaction_cost=transaction_cost, want_num=want_num, adjust=adjust, client=ds.client)

    report = AnalysisReport(board=board, as_of=scoring.as_of, constituents=constituents,
                            scoring=scoring, backtests=backtests)

    if email_to:
        try:
            EmailNotifier(to=email_to).send(f"【QLONG】板块分析报告：{board}", report.to_markdown())
            logger.info("报告已发送到 %s", email_to)
        except Exception as e:
            logger.warning("发送邮件失败: %s", e)
    return report
