"""`python -m soccer_quant.research` -- reproduce every number in reports/RESULTS.md.

Downloads the season CSVs (cached), runs the walk-forward study, and writes
the report. Takes about 4 minutes after the one-time download.
"""

from __future__ import annotations

import argparse
import pickle
import sys
from pathlib import Path

from soccer_quant.research import report, study, team_news


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m soccer_quant.research", description=__doc__)
    parser.add_argument("--data-dir", type=Path, default=Path("data/football_data"))
    parser.add_argument("--out", type=Path, default=Path("reports"))
    parser.add_argument("--no-download", action="store_true", help="use cached CSVs only")
    parser.add_argument(
        "--cache",
        type=Path,
        default=None,
        help="pickle the StudyResult here and reuse it if present",
    )
    parser.add_argument(
        "--team-news-dir",
        type=Path,
        default=Path("data/api_football"),
        help="API-Football injury cache (python -m soccer_quant.research.team_news)",
    )
    args = parser.parse_args(argv)

    if args.cache is not None and args.cache.exists():
        print(f"Loading cached study from {args.cache}")
        result = pickle.loads(args.cache.read_bytes())
    else:
        print("Running walk-forward study:")
        result = study.run(
            args.data_dir, download=not args.no_download, team_news_dir=args.team_news_dir
        )
        if args.cache is not None:
            args.cache.parent.mkdir(parents=True, exist_ok=True)
            args.cache.write_bytes(pickle.dumps(result))

    if args.team_news_dir.exists():
        # Cheap (seconds), so recomputed even for a cached study.
        result.team_news = team_news.evaluate(args.team_news_dir, result.table)

    summary = report.write(result, args.out)
    ens = summary["betting_model"]
    best = {r["model"]: r for r in summary["scores_all"]}
    print(f"\nTest matches: {summary['n_test_matches']:,} ({summary['test_seasons']})")
    for name in ("Log-pool ensemble", "Pinnacle opening", "Pinnacle closing"):
        print(f"  {name:<18} log loss {best[name]['log_loss']:.4f}")
    print(
        f"  Betting: {ens['n_bets']:,} bets, ROI {ens['roi']:+.2%}, "
        f"mean CLV {ens['mean_clv']:+.2%}, beat close {ens['clv_beat_rate']:.1%}"
    )
    print(f"\nWrote {args.out / 'RESULTS.md'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
