"""Command-line entry points for collection, evaluation and live scoring."""

import argparse
import csv
import logging
import sys
from datetime import UTC, date, datetime
from pathlib import Path
from tempfile import TemporaryDirectory

import httpx
import pyarrow.parquet as pq

from revision_radar import sources, tracker
from revision_radar.benchmark import save_benchmark
from revision_radar.forecast import forecast, metrics
from revision_radar.profile import revision_profile
from revision_radar.store import Store, write_table

LOG = logging.getLogger(__name__)
PUBLIC_SOURCES = {"ons", "dallas"}
COLLECTORS = ("alfred", "ons", "ecb", "dallas", "philly", "oecd")


def collect(args, store):
    with httpx.Client(
        timeout=httpx.Timeout(90, connect=15),
        follow_redirects=True,
        headers={"User-Agent": "RevisionRadar/0.1 (public research benchmark)"},
    ) as client:
        for source in args.sources:
            if source == "oecd":
                sources.oecd_snapshot(store, client, datetime.now(UTC).date())
            elif source == "alfred":
                sources.alfred(store, client, args.series, args.recent)
            elif source in {"dallas", "philly"}:
                getattr(sources, source)(store, client, args.series)
            elif source == "ons":
                sources.ons(store, client, history=args.ons_history, release_index=args.ons_release_index)
            else:
                getattr(sources, source)(store, client)
            LOG.info("Collected %s", source)


def evaluate(input_path, output_path, start, calibration_start=date(1993, 1, 1)):
    rows = pq.read_table(input_path).to_pylist()
    result = list(
        metrics(
            item
            for item in forecast(rows, min(start, calibration_start))
            if item["row"]["first_release_date"] >= start
        )
    )
    if not result:
        raise ValueError("No matured backtest rows in the requested window")
    write_report(output_path, result)
    return result


def write_report(output_path, result):
    output_path.parent.mkdir(parents=True, exist_ok=True)
    with output_path.open("w", encoding="utf-8", newline="") as file:
        writer = csv.DictWriter(file, fieldnames=list(result[0]))
        writer.writeheader()
        writer.writerows(result)


def publish(input_path, card, repository):
    import pyarrow.compute as pc
    from huggingface_hub import HfApi

    table = pq.read_table(input_path)
    table = table.filter(pc.field("source").isin(sorted(PUBLIC_SOURCES)))
    if not len(table):
        raise ValueError("No rows from the sources approved for this dataset export")
    api = HfApi()
    with TemporaryDirectory() as tmp:
        root = Path(tmp)
        write_table(root / "benchmark.parquet", table)
        (root / "README.md").write_text(card.read_text(encoding="utf-8"), encoding="utf-8")
        api.create_repo(repository, repo_type="dataset", private=False, exist_ok=True)
        api.upload_folder(
            repo_id=repository,
            repo_type="dataset",
            folder_path=root,
            commit_message="Publish Revision Radar vintage benchmark and datasheet",
        )
    print(f"Published {len(table)} rows to https://huggingface.co/datasets/{repository}")


def parser():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--data", type=Path, default=Path("data"))
    cli.add_argument("--events", type=Path, default=Path("benchmark_events.csv"))
    commands = cli.add_subparsers(dest="command", required=True)
    collection = commands.add_parser("collect")
    collection.add_argument("sources", nargs="+", choices=COLLECTORS)
    collection.add_argument("--series", nargs="+")
    collection.add_argument("--recent", action="store_true", help="Use FRED update polling")
    collection.add_argument(
        "--ons-history", action="store_true", help="Verify the ONS quarterly bulletin archive"
    )
    collection.add_argument(
        "--ons-release-index", nargs="+", type=Path, help="Use saved ONS release-index pages for the backfill"
    )
    import_oecd = commands.add_parser("import-oecd")
    import_oecd.add_argument("file", type=Path)
    import_oecd.add_argument("indicator")
    import_oecd.add_argument("--frequency", choices=("M", "Q"), required=True)
    import_oecd.add_argument("--value-kind", choices=("levels", "growth_pp"), required=True)
    import_oecd.add_argument("--seasonally-adjusted", action="store_true")
    benchmark = commands.add_parser("build")
    benchmark.add_argument("--as-of", type=date.fromisoformat, default=datetime.now(UTC).date())
    backtest = commands.add_parser("backtest")
    backtest.add_argument("--start", type=date.fromisoformat, default=date(1990, 1, 1))
    backtest.add_argument("--output", type=Path, default=Path("analysis/results.csv"))
    profile = commands.add_parser("profile", help="Summarize revision bias and sign flips by maturity")
    profile.add_argument("--output", type=Path, default=Path("analysis/revision-profile.csv"))
    live = commands.add_parser("track")
    live.add_argument("--ledger", type=Path, default=Path("tracker"))
    live.add_argument("--readme", type=Path)
    health = commands.add_parser("verify-ledger")
    health.add_argument("--ledger", type=Path, default=Path("tracker"))
    hf = commands.add_parser("publish")
    hf.add_argument("repository")
    hf.add_argument("--card", type=Path, default=Path("analysis/datasheet.md"))
    return cli


def main():
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    args = parser().parse_args()
    store = Store(args.data)
    artifact = args.data / "benchmark.parquet"
    events = args.events if args.events.exists() else None
    if args.command == "collect":
        collect(args, store)
    elif args.command == "import-oecd":
        sources.import_oecd(
            store, args.file, args.indicator, args.frequency, args.value_kind, args.seasonally_adjusted
        )
    elif args.command == "build":
        count = save_benchmark(artifact, store, args.as_of, events)
        print(f"Wrote {count} releases to {artifact}")
    elif args.command == "backtest":
        print(f"Wrote {len(evaluate(artifact, args.output, args.start))} result rows to {args.output}")
    elif args.command == "profile":
        result = list(revision_profile(pq.read_table(artifact).to_pylist()))
        if not result:
            raise ValueError("No benchmark releases to profile")
        write_report(args.output, result)
        print(f"Wrote {len(result)} horizon profiles to {args.output}")
    elif args.command == "track":
        now = datetime.now(UTC)
        save_benchmark(artifact, store, now.date(), events)
        issued, scored = tracker.update(args.ledger, pq.read_table(artifact).to_pylist(), now)
        print(f"Recorded {issued} forecasts and scored {scored}")
        if args.readme:
            original = args.readme.read_text(encoding="utf-8")
            start, end = "<!-- live:start -->", "<!-- live:end -->"
            before, rest = original.split(start, 1)
            _, after = rest.split(end, 1)
            args.readme.write_text(
                f"{before}{start}\n{tracker.leaderboard(args.ledger)}\n{end}{after}", encoding="utf-8"
            )
    elif args.command == "verify-ledger":
        print(tracker.leaderboard(args.ledger))
    elif args.command == "publish":
        publish(artifact, args.card, args.repository)


if __name__ == "__main__":
    try:
        main()
    except (ValueError, RuntimeError, OSError) as error:
        LOG.error("%s", error)
        sys.exit(1)
