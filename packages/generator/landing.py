"""Synthetic source system: write batches of SaaS data into the landing folder.

    python packages/generator/landing.py generate        the synthetic SaaS history (saas.py), from lake_start_date to today
    python packages/generator/landing.py fixture         the hand-written revenue fixture (tests/fixtures/revenue/)
    python packages/generator/landing.py sample          the hand-written experiment (tests/fixtures/experiments/)
    python packages/generator/landing.py drop            next day + a few late rows for earlier days
    python packages/generator/landing.py drop --days 3   three new days, one batch each
    python packages/generator/landing.py undrop          delete the last batch
    python packages/generator/landing.py status          what's in the landing folder

Run through make: `make lake` (`EXPERIMENTS=sample` runs `sample`), `make generate`, `make drop`, `make undrop`, `make landing`.

`generate [--accounts N] [--days N] [--as-of D] [--start D] [--seed N] [--story S] [--if-empty]` writes every SaaS table
(organizations, countries, plans, fx_rates, accounts, subscriptions, invoice_lines,
purchases, payments, refunds, credits, chargebacks, product_events, product_changes) as batch 1 into a landing
folder without the generator's tables (with --if-empty, `make lake`: skips instead of refusing
when they are there). The history starts on `lake_start_date` (dbt/dbt_project.yml) and ends
at --as-of (today) unless --days or --start say otherwise: whole tables under <table>/full/, the others under
<table>/event_date=<day>/ (ADR-0008). `drop` appends the next day as a new
batch, plus the late refunds and credits that arrive that day (they land in earlier days'
folders) and the chargeback rows whose status date is that day (they land in the folder of
the original payment's date, `payment_date`), plus about 1% of earlier rows re-sent;
`undrop` deletes the last batch.

`fixture` copies the hand-written revenue fixture (three days, two batches; see its README) into
an empty landing folder. The tests load it and check hand-worked numbers.

`sample` delivers the hand-written experiment (see its README) into the app's exposures and
conversions folders, as the next batch of a day that already has files. It refuses when those
folders hold anything but the generator's header-only files or this sample, and does nothing
when the sample is there.

The generator owns only its own tables (GENERATOR_TABLES). Other writers share the landing
folder: the exp-assignments app writes `exposures` and `conversions` (APP_TABLES, ADR-0009).
Batch numbering, `undrop`, `status` and the "is landing empty" checks look only at the
generator's tables, so they never count, renumber or delete the app's files. `generate` and
`fixture` write a header-only batch-0001 of each app table into every generated day that has no
file of that table yet (so `raw.exposures` and `raw.conversions` exist on a fresh history);
`drop` doesn't, no command ever overwrites a file, and none adds to a day the app has written.

Landing contract (what Dagster's landing sensor and raw loader rely on):
- data/landing/<table>/event_date=YYYY-MM-DD/batch-NNNN.csv
- One file per batch per day. A batch is one delivery from the source system;
  late rows for earlier days land in those days' folders under the new batch.
- Every row's event_date matches its folder.
- Every daily table has a file for every delivered day: header-only if it has no rows that
  day. A day without a file never builds (no raw partition, so no base or core_metrics).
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
FIXTURE = ROOT / "tests" / "fixtures" / "revenue"
SAMPLE = ROOT / "tests" / "fixtures" / "experiments"

# How plan names and amounts may be written by the "source system".
TIER_SPELLINGS = {
    "starter": ["starter", "Starter", " starter", "STARTER"],
    "pro": ["pro", "Pro", "pro ", "PRO"],
    "enterprise": ["enterprise", "Enterprise", "ENTERPRISE"],
}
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
    "product_events": ["event_id", "event_time", "account_id", "event_type", "page", "element"],
    "product_changes": ["change_id", "change_date", "page", "org_id", "description"],
}
GENERATOR_TABLES = list(COLUMNS_BY_TABLE)  # the tables the generator owns in landing/
WHOLE_TABLES = ["organizations", "countries", "plans"]  # the latest batch is the table
# Tables another writer (the exp-assignments app) lands, with the app's exact headers. The
# generator only fills generated days that have no file with a header-only batch (ADR-0009).
APP_TABLES = {
    "exposures": ["event_id", "event_time", "experiment", "variant", "visitor_id"],
    "conversions": ["event_id", "event_time", "visitor_id", "event_name"],
}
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
    "product_events": "event_date",
    "product_changes": "change_date",
}
DECIMAL_COLUMNS = ["list_price", "amount", "discount_amount", "fee"]  # some written with a comma
RESEND_SHARE = 0.01
YEAR = timedelta(days=365)  # how long the business runs before the default history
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
    """The generator's landing files (never another writer's, such as the app's exposures)."""
    root = landing_root()
    return sorted(p for t in GENERATOR_TABLES for p in (root / t).glob("*/batch-*.csv"))


def generator_landed() -> bool:
    """Whether the landing folder holds anything of the generator's (other writers' files don't count)."""
    root = landing_root()
    return (root / CONFIG_FILE).exists() or any(
        (root / t).exists() and any((root / t).iterdir()) for t in GENERATOR_TABLES
    )


def refuse_unless_empty() -> None:
    if generator_landed():
        sys.exit(f"{landing_root()} isn't empty. To start over: make lake-reset")


def write_app_placeholders(days: list[date]) -> list[Path]:
    """A header-only batch-0001 of each app table for every day that has no file of it yet.

    Without them `raw.exposures` and `raw.conversions` never exist on a fresh history, and
    their base days would stay missing. A day the app already wrote is left alone."""
    written = []
    for table, columns in APP_TABLES.items():
        for day in days:
            folder = landing_root() / table / f"event_date={day}"
            if any(folder.glob("batch-*.csv")):
                continue
            folder.mkdir(parents=True, exist_ok=True)
            path = folder / "batch-0001.csv"
            write_csv(path, columns, [])
            written.append(path)
    return written


def write_table_file(table: str, folder: str, batch: int, rows: list[dict], seed: int) -> Path:
    path = landing_root() / table / folder / f"batch-{batch:04d}.csv"
    if path.exists():
        sys.exit(f"{path} already exists; refusing to overwrite a delivered batch")
    path.parent.mkdir(parents=True, exist_ok=True)
    rng = random.Random(f"{seed}:messy:{table}:{folder}")
    write_csv(path, COLUMNS_BY_TABLE[table], [csv_row(table, r, rng) for r in rows])
    return path


def write_event_rows(
    table: str, batch: int, rows: list[dict], cfg: "saas.Config", days: list[date] = ()
) -> list[Path]:
    """One file per day with rows, and a header-only file for each of `days` without rows.

    Accounts and subscriptions from before the history's first day are in that day's folder, with
    their own dates: Dagster has no partition before it.

    A day with no file would leave raw/base for that day missing in Dagster, and the automation
    never builds the core_metrics day above it; a header-only batch loads as an empty day."""
    column = DATE_COLUMN[table]
    by_day: dict[date, list[dict]] = {day: [] for day in days}
    for row in rows:
        by_day.setdefault(max(row[column], cfg.start), []).append(row)
    return [
        write_table_file(table, f"event_date={day}", batch, day_rows, cfg.seed)
        for day, day_rows in sorted(by_day.items())
    ]


def story_names(text: str) -> str:
    """`all`, or some of saas.STORIES with commas, in a fixed order (so two spellings match)."""
    names = {name.strip() for name in text.split(",")}
    if names in ({"all"}, set(saas.STORIES)):
        return "all"
    if unknown := names - set(saas.STORIES):
        raise argparse.ArgumentTypeError(
            f"{', '.join(sorted(unknown))} isn't a story: use all, or names from saas.py"
        )
    return ",".join(sorted(names))


def cmd_generate(cfg: "saas.Config") -> None:
    root = landing_root()
    refuse_unless_empty()
    tables = saas.simulate(cfg)
    root.mkdir(parents=True, exist_ok=True)
    for table in WHOLE_TABLES:
        write_table_file(table, "full", 1, tables[table], cfg.seed)
    window = [cfg.start + timedelta(days=i) for i in range((cfg.as_of - cfg.start).days + 1)]
    for table in DATE_COLUMN:
        write_event_rows(table, 1, tables[table], cfg, window)
    write_app_placeholders(window)
    config = {
        "seed": cfg.seed,
        "accounts": cfg.accounts,
        "days": cfg.days,
        "as_of": str(cfg.as_of),
        "start": str(cfg.start),
        "story": cfg.story,
        "opened": str(cfg.opened),
    }
    (root / f".{CONFIG_FILE}.tmp").write_text(json.dumps(config))
    os.replace(root / f".{CONFIG_FILE}.tmp", root / CONFIG_FILE)
    print(f"Generated {cfg.accounts} accounts over {cfg.start} .. {cfg.as_of} into {root}")
    for table in COLUMNS_BY_TABLE:
        print(f"  {table:<14} {len(tables[table]):>6} rows")


def cmd_fixture() -> None:
    root = landing_root()
    refuse_unless_empty()
    files = sorted(FIXTURE.glob("*/*/batch-*.csv"))
    for path in files:
        target = root / path.relative_to(FIXTURE)
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_name(f".{target.name}.tmp")  # atomic, like every landing write
        shutil.copyfile(path, tmp)
        os.replace(tmp, target)
    days = sorted(
        {date.fromisoformat(p.parent.name.split("=")[1]) for p in files if "=" in p.parent.name}
    )
    placeholders = write_app_placeholders(days)
    print(
        f"Copied the revenue fixture ({len(files)} files) to {root}, "
        f"plus {len(placeholders)} header-only app files"
    )


def cmd_sample() -> None:
    """The experiment fixture into the app's folders, unless the app has written there."""
    root = landing_root()
    sample: dict[tuple[str, str], list[bytes]] = {}  # (table, day folder) -> its files
    for path in sorted(SAMPLE.glob("*/event_date=*/batch-*.csv")):
        key = (path.parent.parent.name, path.parent.name)
        sample.setdefault(key, []).append(path.read_bytes())
    # Look at every file before writing any.
    for table, columns in APP_TABLES.items():
        placeholder = (",".join(columns) + "\r\n").encode()  # what write_app_placeholders writes
        for path in sorted((root / table).glob("*/batch-*.csv")):
            content = path.read_bytes()
            if path.name == "batch-0001.csv" and content == placeholder:
                continue
            if content not in sample.get((table, path.parent.name), []):
                sys.exit(
                    f"Not adding the sample experiment: {path} isn't the generator's or the "
                    "sample's, and those folders are the exp-assignments app's (ADR-0009). "
                    "To start over, which deletes its events too: make lake-reset"
                )
    written = 0
    for (table, day), contents in sample.items():
        folder = root / table / day
        there = sorted(folder.glob("batch-*.csv"))
        landed = [p.read_bytes() for p in there]
        batch = max(map(batch_number, there), default=0)
        for content in contents:
            header_only = content.count(b"\n") == 1
            if content in landed or (header_only and there):
                continue
            batch += 1
            folder.mkdir(parents=True, exist_ok=True)
            path = folder / f"batch-{batch:04d}.csv"
            tmp = path.with_name(f".{path.name}.tmp")  # atomic, like every landing write
            tmp.write_bytes(content)
            os.replace(tmp, path)
            written += 1
    print(f"Sample experiment: {written} files added under {root}")


def last_landed_day() -> date:
    return max(
        date.fromisoformat(p.parent.name.split("=")[1])
        for p in saas_files()
        if p.parent.parent.name == "fx_rates"
    )


def cmd_drop_saas() -> None:
    config_path = landing_root() / CONFIG_FILE
    if not config_path.exists():
        sys.exit(
            f"{config_path} is missing: drop needs a landing made by `make lake`, not the fixture"
        )
    saved = json.loads(config_path.read_text())
    cfg = saas.Config(
        saved["seed"],
        saved["accounts"],
        saved["days"],
        date.fromisoformat(saved["as_of"]),
        date.fromisoformat(saved["start"]),
        saved.get("story"),
        date.fromisoformat(saved.get("opened", saved["start"])),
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
        changed += write_event_rows(table, batch, rows, cfg, [day])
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
    sub.add_parser("fixture", help="copy the revenue fixture into an empty landing folder")
    sub.add_parser("sample", help="add the sample experiment to the app's folders")
    gen = sub.add_parser("generate", help="write the synthetic SaaS history into an empty landing")
    gen.add_argument(
        "--accounts",
        type=int,
        default=1000,
        help="accounts created; exact when --days matches the window (--start .. --as-of)",
    )
    gen.add_argument(
        "--days", type=int, help="days of history ending at --as-of (default: from the lake start)"
    )
    gen.add_argument("--as-of", type=date.fromisoformat, default=date.today())
    gen.add_argument(
        "--start", type=date.fromisoformat, help="history start (default: --days back)"
    )
    gen.add_argument("--seed", type=int, default=42)
    gen.add_argument(
        "--story", type=story_names, help='planted stories, with commas, or "all" (see saas.py)'
    )
    gen.add_argument(
        "--if-empty",
        action="store_true",
        help="skip (instead of refusing) when the generator's tables are already landed (make lake)",
    )
    drop = sub.add_parser("drop", help="drop the next batch")
    drop.add_argument("--days", type=int, default=1, help="number of new days, one batch each")
    sub.add_parser("undrop", help="delete the last batch")
    sub.add_parser("status", help="list landing files by day")
    args = parser.parse_args()

    if args.command == "fixture":
        cmd_fixture()
    elif args.command == "sample":
        cmd_sample()
    elif args.command == "generate" and args.if_empty and generator_landed():
        path = landing_root() / CONFIG_FILE
        saved = json.loads(path.read_text()) if path.exists() else {}
        # A generated history has a file per day of every daily table, so its first day shows
        # whether it was made before a table existed, also after a drop has added that table.
        first = f"event_date={saved.get('start')}"
        missing = [t for t in DATE_COLUMN if saved and not (landing_root() / t / first).exists()]
        if missing:
            sys.exit(
                f"{landing_root()} has a history without {' and '.join(missing)}. "
                "To start over: make lake-reset"
            )
        # A default history (made without --days or --start) has to start where dbt's tables do.
        # One without "opened" is from before ADR-0016.
        default = saved and saved.get("opened", "") < saved["start"]
        if default and saved["start"] != str(lake_start_date()):
            sys.exit(
                f"{landing_root()} has a history from {saved['start']}, but the lake starts on "
                f"{lake_start_date()}. To start over: make lake-reset"
            )
        if args.story and saved.get("story") != args.story:
            sys.exit(
                f"{landing_root()} already has a history made with "
                f"{'STORY=' + saved['story'] if saved.get('story') else 'no STORY'}, "
                f"not with STORY={args.story}. "
                "To start over: make lake-reset"
            )
        print(f"{landing_root()} already has the generator's history; not generating")
    elif args.command == "generate":
        start, opened = args.start, None
        if start is None and args.days is None:
            start = lake_start_date()  # base tables keep every generated day
            opened = start - YEAR
        days = args.days if args.days is not None else (args.as_of - start).days + 1
        if days < 1:
            sys.exit(f"--as-of {args.as_of} is before the history start {start}")
        cfg = saas.Config(args.seed, args.accounts, days, args.as_of, start, args.story, opened)
        cmd_generate(cfg)
    elif not saas_present():
        message = "The landing folder is empty. Start with: make lake"
        if args.command == "status":
            print(message)  # informational: not an error
        else:
            sys.exit(message)
    elif args.command == "drop":
        for _ in range(args.days):
            cmd_drop_saas()
    elif args.command == "undrop":
        cmd_undrop_saas()
    else:
        cmd_status_saas()


if __name__ == "__main__":
    main()
