"""Synthetic source system: write batches of spike events into the landing folder.

    python packages/generator/landing.py init            starting history from examples/landing/
    python packages/generator/landing.py generate        the synthetic SaaS history (saas.py), from lake_start_date to today
    python packages/generator/landing.py fixture         the hand-written revenue fixture (tests/fixtures/revenue/)
    python packages/generator/landing.py drop            next day + a few late rows for earlier days
    python packages/generator/landing.py drop --date D   one batch for day D only (spike_events)
    python packages/generator/landing.py drop --days 3   three new days, one batch each
    python packages/generator/landing.py drop --late 0   no late rows (spike_events)
    python packages/generator/landing.py undrop          delete the last batch
    python packages/generator/landing.py status          what's in the landing folder

Run through make: `make lake`, `make generate`, `make drop`, `make undrop`, `make landing`.

`generate [--accounts N] [--days N] [--as-of D] [--start D] [--seed N]` writes every SaaS table
(organizations, countries, plans, fx_rates, accounts, subscriptions, invoice_lines,
purchases, payments, refunds, credits, chargebacks) as batch 1 into an
empty landing folder. The history starts on `lake_start_date` (dbt/dbt_project.yml) and ends
at --as-of (today) unless --days or --start say otherwise: whole tables under <table>/full/, the others under
<table>/event_date=<day>/ (ADR-0008). Once those tables exist, `drop`, `undrop` and
`status` work on them instead of on spike_events: `drop` appends the next day as a new
batch, plus the late refunds and credits that arrive that day (they land in earlier days'
folders) and the chargeback rows whose status date is that day (they land in the folder of
the original payment's date, `payment_date`), plus about 1% of earlier rows re-sent;
`undrop` deletes the last batch.

`fixture` copies the hand-written revenue fixture (three days, two batches; see its README) into
an empty landing folder. The tests load it and check hand-worked numbers.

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
import json
import os
import random
import re
import shutil
import sys
from datetime import date, timedelta
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent))
import saas

ROOT = Path(__file__).resolve().parents[2]
TABLE = "spike_events"
COLUMNS = ["event_id", "event_date", "plan_tier", "amount_eur", "_batch"]
EXAMPLE = ROOT / "examples" / "landing" / f"{TABLE}.csv"
FIXTURE = ROOT / "tests" / "fixtures" / "revenue"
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
    "With `make run`, Dagster reloads those days into raw within seconds.\n"
    "Then materialize the daily tables for those days in Dagster (http://localhost:3000)."
)


def lake_start_date() -> date:
    """The first day of the lake, from the one place it is defined (dbt/dbt_project.yml)."""
    project = yaml.safe_load((ROOT / "dbt" / "dbt_project.yml").read_text())
    return date.fromisoformat(str(project["vars"]["lake_start_date"]))


def landing_root() -> Path:
    return Path(os.environ.get("METRICS_DATA_DIR", ROOT / "data")) / "landing"


def landing_dir() -> Path:
    return landing_root() / TABLE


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


def write_csv(path: Path, columns: list[str], rows: list[dict[str, str]]) -> None:
    # Write under a temporary name, then rename: the landing sensor only reads
    # batch-*.csv, so it never sees a half-written file.
    tmp = path.with_name(f".{path.name}.tmp")
    with tmp.open("w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=columns)
        writer.writeheader()
        writer.writerows(rows)
    os.replace(tmp, path)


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
        write_csv(path, COLUMNS, day_rows)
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


# ---------------------------------------------------------------------------
# The SaaS tables (saas.py): generate, and drop / undrop / status once they exist
# ---------------------------------------------------------------------------

COLUMNS_BY_TABLE = {
    "organizations": ["org_id", "name", "parent_org_id", "entity_country", "currency"],
    "countries": ["country_code", "name", "region"],
    "plans": ["plan_id", "plan_tier", "billing_interval", "currency", "list_price"],
    "fx_rates": ["rate_date", "currency", "eur_per_unit"],
    "accounts": [
        "account_id",
        "org_id",
        "country_code",
        "company_name",
        "payment_method",
        "created_date",
    ],
    "subscriptions": [
        "subscription_id",
        "account_id",
        "plan_id",
        "started_date",
        "cancelled_date",
        "changed_date",
    ],
    "invoice_lines": [
        "invoice_line_id",
        "invoice_id",
        "subscription_id",
        "account_id",
        "invoice_date",
        "currency",
        "amount",
        "discount_amount",
    ],
    "purchases": ["purchase_id", "account_id", "purchase_date", "product", "currency", "amount"],
    "payments": [
        "payment_id",
        "account_id",
        "payment_date",
        "source_type",
        "source_id",
        "method",
        "currency",
        "amount",
    ],
    "refunds": [
        "refund_id",
        "account_id",
        "refund_date",
        "source_type",
        "source_id",
        "currency",
        "amount",
    ],
    "credits": ["credit_id", "account_id", "credit_date", "currency", "amount", "reason"],
    "chargebacks": [
        "chargeback_id",
        "payment_id",
        "account_id",
        "payment_date",
        "status_date",
        "status",
        "currency",
        "amount",
        "fee",
    ],
}
WHOLE_TABLES = ["organizations", "countries", "plans"]  # the latest batch is the table
DATE_COLUMN = {
    "fx_rates": "rate_date",
    "accounts": "created_date",
    "subscriptions": "changed_date",
    "invoice_lines": "invoice_date",
    "purchases": "purchase_date",
    "payments": "payment_date",
    "refunds": "refund_date",
    "credits": "credit_date",
    "chargebacks": "payment_date",
}
DECIMAL_COLUMNS = ["list_price", "amount", "discount_amount", "fee"]  # some written with a comma
RESEND_SHARE = 0.01
CONFIG_FILE = "saas_config.json"  # next to the tables: drop needs the seed and window


def spell_code(rng: random.Random, value: str) -> str:
    return rng.choice([value, value.lower(), f" {value}", f"{value} ", value.capitalize()])


def csv_row(table: str, row: dict, rng: random.Random) -> dict[str, str]:
    """One row as text, deliberately messy like a real feed. Amounts get a comma decimal now and then."""
    out = {}
    for column in COLUMNS_BY_TABLE[table]:
        value = row[column]
        if value is None:
            out[column] = ""
        elif column == "currency" or column == "status":
            out[column] = spell_code(rng, value)
        elif column == "plan_tier":
            out[column] = rng.choice(TIER_SPELLINGS[value])
        elif column in DECIMAL_COLUMNS:
            out[column] = str(value).replace(".", ",") if rng.random() < 0.2 else str(value)
        else:
            out[column] = value.isoformat() if isinstance(value, date) else str(value)
    return out


def saas_present() -> bool:
    return (landing_root() / "accounts").exists()


def saas_files() -> list[Path]:
    return sorted(landing_root().glob("*/*/batch-*.csv"))


def write_table_file(table: str, folder: str, batch: int, rows: list[dict], seed: int) -> Path:
    path = landing_root() / table / folder / f"batch-{batch:04d}.csv"
    if path.exists():
        sys.exit(f"{path} already exists; refusing to overwrite a delivered batch")
    path.parent.mkdir(parents=True, exist_ok=True)
    rng = random.Random(f"{seed}:messy:{table}:{folder}")
    write_csv(path, COLUMNS_BY_TABLE[table], [csv_row(table, r, rng) for r in rows])
    return path


def write_event_rows(table: str, batch: int, rows: list[dict], seed: int) -> list[Path]:
    column = DATE_COLUMN[table]
    by_day: dict[date, list[dict]] = {}
    for row in rows:
        by_day.setdefault(row[column], []).append(row)
    return [
        write_table_file(table, f"event_date={day}", batch, day_rows, seed)
        for day, day_rows in sorted(by_day.items())
    ]


def cmd_generate(cfg: "saas.Config") -> None:
    root = landing_root()
    if root.exists() and any(root.iterdir()):
        sys.exit(f"{root} isn't empty. To start over: make lake-reset")
    tables = saas.simulate(cfg)
    root.mkdir(parents=True, exist_ok=True)
    for table in WHOLE_TABLES:
        write_table_file(table, "full", 1, tables[table], cfg.seed)
    for table in DATE_COLUMN:
        write_event_rows(table, 1, tables[table], cfg.seed)
    config = {
        "seed": cfg.seed,
        "accounts": cfg.accounts,
        "days": cfg.days,
        "as_of": str(cfg.as_of),
        "start": str(cfg.start),
    }
    (root / f".{CONFIG_FILE}.tmp").write_text(json.dumps(config))
    os.replace(root / f".{CONFIG_FILE}.tmp", root / CONFIG_FILE)
    print(f"Generated {cfg.accounts} accounts over {cfg.start} .. {cfg.as_of} into {root}")
    for table in COLUMNS_BY_TABLE:
        print(f"  {table:<14} {len(tables[table]):>6} rows")


def cmd_fixture() -> None:
    root = landing_root()
    if root.exists() and any(root.iterdir()):
        sys.exit(f"{root} isn't empty. To start over: make lake-reset")
    files = sorted(FIXTURE.glob("*/*/batch-*.csv"))
    for path in files:
        target = root / path.relative_to(FIXTURE)
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_name(f".{target.name}.tmp")  # atomic, like every landing write
        shutil.copyfile(path, tmp)
        os.replace(tmp, target)
    print(f"Copied the revenue fixture ({len(files)} files) to {root}")


def last_landed_day() -> date:
    return max(
        date.fromisoformat(p.parent.name.split("=")[1])
        for p in saas_files()
        if p.parent.parent.name == "fx_rates"
    )


def cmd_drop_saas() -> None:
    saved = json.loads((landing_root() / CONFIG_FILE).read_text())
    cfg = saas.Config(
        saved["seed"],
        saved["accounts"],
        saved["days"],
        date.fromisoformat(saved["as_of"]),
        date.fromisoformat(saved["start"]),
    )
    day = last_landed_day() + timedelta(days=1)
    if day > date.today():
        sys.exit(f"{day} is in the future; Dagster only has partitions up to {date.today()}.")
    batch = max(batch_number(p) for p in saas_files()) + 1
    tables = saas.simulate(cfg, through=day)
    rng = random.Random(f"{cfg.seed}:resend:{batch}")
    changed = []
    for table, column in DATE_COLUMN.items():
        # Everything that arrives today: today's rows, and late rows for earlier days.
        rows = [r for r in tables[table] if r.get("arrival_date", r[column]) == day]
        # Now and then the source re-sends a row it already delivered.
        rows += [
            r
            for r in tables[table]
            if r.get("arrival_date", r[column]) < day and rng.random() < RESEND_SHARE
        ]
        changed += write_event_rows(table, batch, rows, cfg.seed)
    print(f"Dropped batch {batch:04d} ({len(changed)} files) for {day}")
    for path in changed:
        print(f"  + {path.relative_to(landing_root())}")
    folders = sorted({p.parent.name.split("=")[1] for p in changed})
    print(f"\nDays changed: {', '.join(folders)}")
    print(REFRESH_HINT)


def cmd_undrop_saas() -> None:
    files = saas_files()
    batch = max(batch_number(p) for p in files)
    if batch == 1:
        sys.exit("Only the first batch is left; to start over: make lake-reset")
    last = [p for p in files if batch_number(p) == batch]
    for path in last:
        path.unlink()
        if not any(path.parent.iterdir()):
            path.parent.rmdir()
    days = sorted({p.parent.name.split("=")[1] for p in last})
    print(f"Removed batch {batch:04d} ({len(last)} files). Days changed: {', '.join(days)}")
    print(REFRESH_HINT)


def cmd_status_saas() -> None:
    files = saas_files()
    print(f"{landing_root()}")
    for table in COLUMNS_BY_TABLE:
        paths = [p for p in files if p.parent.parent.name == table]
        print(
            f"  {table:<14} {len(paths):>4} files   {len(read_rows(paths)):>6} rows"
            f"   last batch {max(map(batch_number, paths), default=0):04d}"
        )
    print(f"\n{len(files)} files, last batch {max(batch_number(p) for p in files):04d}")


def main() -> None:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("init", help="write the starting history from examples/landing/")
    sub.add_parser("fixture", help="copy the revenue fixture into an empty landing folder")
    gen = sub.add_parser("generate", help="write the synthetic SaaS history into an empty landing")
    gen.add_argument("--accounts", type=int, default=500)
    gen.add_argument(
        "--days", type=int, help="days of history ending at --as-of (default: from the lake start)"
    )
    gen.add_argument("--as-of", type=date.fromisoformat, default=date.today())
    gen.add_argument(
        "--start", type=date.fromisoformat, help="history start (default: --days back)"
    )
    gen.add_argument("--seed", type=int, default=42)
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
    elif args.command == "fixture":
        cmd_fixture()
    elif args.command == "generate":
        start = args.start
        if start is None and args.days is None:
            start = lake_start_date()  # base tables keep every generated day
        days = args.days if args.days is not None else (args.as_of - start).days + 1
        if days < 1:
            sys.exit(f"--as-of {args.as_of} is before the history start {start}")
        cmd_generate(saas.Config(args.seed, args.accounts, days, args.as_of, start))
    elif args.command == "drop" and saas_present():
        if args.date:
            sys.exit("--date isn't supported for the SaaS tables: drop writes the next day.")
        for _ in range(args.days):
            cmd_drop_saas()
    elif args.command == "drop":
        cmd_drop(args.date, args.days, args.late)
    elif args.command == "undrop":
        cmd_undrop_saas() if saas_present() else cmd_undrop()
    elif saas_present():
        cmd_status_saas()
    else:
        cmd_status()


if __name__ == "__main__":
    main()
