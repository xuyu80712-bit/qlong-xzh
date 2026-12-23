"""命令行入口：一键拉板块成分股 → 评分 → 回测 → 报告

用法：
    python -m src.cli 白酒
    python -m src.cli 白酒 --max 10 --email you@qq.com
    python -m src.cli 880766 --sample-out 60 120
"""
import argparse

from src.services.pipeline import run_analysis


def main() -> None:
    parser = argparse.ArgumentParser(description="通达信板块分析：评分 + 回测 + 报告")
    parser.add_argument("board", help="板块名称或代码，如 '白酒' 或 '880766'")
    parser.add_argument("--max", type=int, default=None, help="最多分析多少只成分股")
    parser.add_argument("--rolling-window", type=int, default=60, help="回测样本内窗口（交易日）")
    parser.add_argument("--sample-out", type=int, nargs="+", default=[60], help="样本外长度（可多个）")
    parser.add_argument("--email", default=None, help="把报告发到这个邮箱")
    args = parser.parse_args()

    report = run_analysis(
        args.board,
        max_constituents=args.max,
        rolling_window=args.rolling_window,
        sample_out_sizes=args.sample_out,
        email_to=args.email,
    )
    print(report.to_markdown())


if __name__ == "__main__":
    main()
