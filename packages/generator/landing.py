"""Synthetic source system: write batches of spike events into the landing folder.

    python packages/generator/landing.py init            starting history from examples/landing/
    python packages/generator/landing.py drop            next day + a few late rows for earlier days
    python packages/generator/landing.py drop --date D   one batch for day D only
    python packages/generator/landing.py drop --days 3   three new days, one batch each
    python packages/generator/landing.py drop --late 0   no late rows
    python packages/generator/landing.py undrop          delete the last batch
    python packages/generator/landing.py status          what's in the landing folder

Run through make: `make lake`, `make drop`, `make undrop`, `make landing`.

Landing contract (what Dagster's landing sensor and raw loader rely on):
- data/landing/<table>/event_date=YYYY-MM-DD/batch-NNNN.csv
- One file per batch per day. A batch is one delivery from the source system;
  late rows for earlier days land in those days' folders under the new batch.
- Every row's event_date matches its folder.
- Files are raw text, deliberately messy (mixed-case plan names, amounts written
  differently, now and then an event re-sent in a later batch), like a real feed.
  base cleans this up.

Batches are seeded from the batch number, so the same sequence of drops always
writes the same files.
"""

import argparse
import csv
import os
import random
import re
import sys
from datetime import date, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
TABLE = "spike_events"
COLUMNS = ["event_id", "event_date", "plan_tier", "amount_eur", "_batch"]
EXAMPLE = ROOT / "examples" / "landing" / f"{TABLE}.csv"
SEED = 42

# How plan names and amounts may be written by the "source system".
TIER_SPELLINGS = {
    "starter": ["starter", "Starter", " starter", "STARTER"],
    "pro": ["pro", "Pro", "pro ", "PRO"],
    "enterprise": ["enterprise", "Enterprise", "ENTERPRISE"],
}
PRICES = {"starter": 10, "pro": 49, "enterprise": 499}
BATCH_FILE = re.compile(r"batch-(\d+)\.csv$")
REFRESH_HINT = (
    "With `make run`, Dagster reloads those days into raw/spike_events within seconds.\n"
    "Then materialize the daily tables for those days "
    f"(http://localhost:{os.environ.get('DAGSTER_PORT', '3000')}), or run make lake."
)


def landing_dir() -> Path:
    data = Path(os.environ.get("METRICS_DATA_DIR", ROOT / "data"))
    return data / "landing" / TABLE


def day_dir(day: date) -> Path:
    return landing_dir() / f"event_date={day.isoformat()}"


def batch_files() -> list[Path]:
    return sorted(landing_dir().glob("event_date=*/batch-*.csv"))


def batch_number(path: Path) -> int:
    return int(BATCH_FILE.search(path.name).group(1))


def read_rows(paths: list[Path]) -> list[dict[str, str]]:
    rows = []
    for path in paths:
        with path.open(newline="") as f:
            rows.extend(csv.DictReader(f))
    return rows


def write_batch(batch: int, rows: list[dict[str, str]]) -> list[tuple[date, int, Path]]:
    """Write one batch: one file per day it touches. Returns (day, rows, path) per file."""
    by_day: dict[date, list[dict[str, str]]] = {}
    for row in rows:
        by_day.setdefault(date.fromisoformat(row["event_date"]), []).append(row)
    written = []
    for day, day_rows in sorted(by_day.items()):
        path = day_dir(day) / f"batch-{batch:04d}.csv"
        if path.exists():
            sys.exit(f"{path} already exists; refusing to overwrite a delivered batch")
        path.parent.mkdir(parents=True, exist_ok=True)
        # Write under a temporary name, then rename: the landing sensor only reads
        # batch-*.csv, so it never sees a half-written file.
        tmp = path.with_name(f".{path.name}.tmp")
        with tmp.open("w", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=COLUMNS)
            writer.writeheader()
            writer.writerows(day_rows)
        os.replace(tmp, path)
        written.append((day, len(day_rows), path))
    return written


def report(batch: int, written: list[tuple[date, int, Path]], new_days: set[date]) -> None:
    total = sum(n for _, n, _ in written)
    print(
        f"Dropped batch {batch:04d} ({len(written)} file{'s' * (len(written) != 1)}, {total} rows)"
    )
    for day, n, path in written:
        kind = "new day" if day in new_days else "late"
        print(f"  + {path.relative_to(landing_dir().parent.parent)}   {n:>3} rows   {kind}")
    changed = ", ".join(f"{d} ({'new' if d in new_days else 'late'})" for d, _, _ in written)
    print(f"\nDays changed: {changed}")
    print(REFRESH_HINT)


def cmd_init() -> None:
    if batch_files():
        print(f"Landing folder already has {len(batch_files())} batch files; nothing to do.")
        return
    with EXAMPLE.open(newline="") as f:
        rows = list(csv.DictReader(f))
    for batch in sorted({int(r["_batch"]) for r in rows}):
        written = write_batch(batch, [r for r in rows if int(r["_batch"]) == batch])
        print(f"Wrote batch {batch:04d}: " + ", ".join(f"{d} ({n} rows)" for d, n, _ in written))
    print(f"Starting history written to {landing_dir()}")


def fake_event(
    rng: random.Random, event_id: int, day: date, batch: int, refund: bool = False
) -> dict[str, str]:
    tier = rng.choice(list(PRICES))
    amount = -PRICES[tier] if refund else PRICES[tier]
    written_amount = rng.choice([f"{amount}", f"{amount}.0", f"{amount}.00"])
    return {
        "event_id": str(event_id),
        "event_date": day.isoformat(),
        "plan_tier": rng.choice(TIER_SPELLINGS[tier]),
        "amount_eur": written_amount,
        "_batch": str(batch),
    }


def cmd_drop(on_date: date | None, days: int, late: int) -> None:
    existing = batch_files()
    if not existing:
        sys.exit("The landing folder is empty. Start with: make lake")
    rows_so_far = read_rows(existing)
    next_id = max(int(r["event_id"]) for r in rows_so_far) + 1
    landed_days = sorted({date.fromisoformat(r["event_date"]) for r in rows_so_far})
    today = date.today()

    for _ in range(days):
        batch = max(batch_number(p) for p in batch_files()) + 1
        rng = random.Random(f"{SEED}-{batch}")
        day = on_date or max(landed_days) + timedelta(days=1)
        if day > today:
            sys.exit(f"{day} is in the future; Dagster only has partitions up to today ({today}).")

        rows = [fake_event(rng, next_id + i, day, batch) for i in range(rng.randint(3, 8))]
        next_id += len(rows)
        if not on_date and late:
            earlier = [d for d in landed_days if d < day]
            for _ in range(late):
                late_day = rng.choice(earlier[-7:])  # late rows arrive within a week
                rows.append(fake_event(rng, next_id, late_day, batch, refund=rng.random() < 0.7))
                next_id += 1
            # Now and then the source re-sends an event it already delivered.
            if rng.random() < 0.5:
                resent = dict(rng.choice(rows_so_far))
                resent["_batch"] = str(batch)
                rows.append(resent)

        written = write_batch(batch, rows)
        report(batch, written, {day} if day not in landed_days else set())
        rows_so_far.extend(rows)
        landed_days = sorted(set(landed_days) | {day})
        if on_date:
            break


def cmd_undrop() -> None:
    files = batch_files()
    if not files:
        sys.exit("The landing folder is empty; nothing to undo.")
    batch = max(batch_number(p) for p in files)
    last = [p for p in files if batch_number(p) == batch]
    for path in last:
        path.unlink()
        if not any(path.parent.iterdir()):
            path.parent.rmdir()
    days = ", ".join(p.parent.name.split("=")[1] for p in last)
    print(
        f"Removed batch {batch:04d} ({len(last)} file{'s' * (len(last) != 1)}). Days changed: {days}"
    )
    print(REFRESH_HINT)


def cmd_status() -> None:
    files = batch_files()
    if not files:
        print(f"No landing files yet in {landing_dir()}. Start with: make lake")
        return
    by_day: dict[str, list[Path]] = {}
    for path in files:
        by_day.setdefault(path.parent.name.split("=")[1], []).append(path)
    print(f"{landing_dir()}")
    for day, paths in sorted(by_day.items()):
        rows = len(read_rows(paths))
        names = ", ".join(sorted(p.stem for p in paths))
        print(f"  {day}   {rows:>3} rows   {names}")
    print(f"\n{len(files)} files, last batch {max(batch_number(p) for p in files):04d}")


def main() -> None:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("init", help="write the starting history from examples/landing/")
    drop = sub.add_parser("drop", help="drop the next batch")
    drop.add_argument(
        "--date", type=date.fromisoformat, help="one batch for this day only (YYYY-MM-DD)"
    )
    drop.add_argument("--days", type=int, default=1, help="number of new days, one batch each")
    drop.add_argument("--late", type=int, default=2, help="late rows for earlier days per batch")
    sub.add_parser("undrop", help="delete the last batch")
    sub.add_parser("status", help="list landing files by day")
    args = parser.parse_args()

    if args.command == "init":
        cmd_init()
    elif args.command == "drop":
        cmd_drop(args.date, args.days, args.late)
    elif args.command == "undrop":
        cmd_undrop()
    else:
        cmd_status()


if __name__ == "__main__":
    main()
