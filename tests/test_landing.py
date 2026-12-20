"""Landing folder (make lake / drop / undrop) and the raw loader.

The generator writes deterministic, messy batches; the loader replaces a day of a raw table
with the rows in all of that day's files.
"""

import os
import subprocess
import sys
from datetime import date
from pathlib import Path

import duckdb
import pytest

ROOT = Path(__file__).resolve().parent.parent
GENERATOR = ROOT / "packages" / "generator" / "landing.py"
LOADER = ROOT / "packages" / "orchestration" / "raw_loader.py"
GENERATE = ("generate", "--accounts", "20", "--days", "14", "--as-of", "2026-11-14")
INVOICE_HEADER = (
    "invoice_line_id,invoice_id,subscription_id,account_id,invoice_date,currency,amount,"
    "discount_amount"
)

# The exp-assignments app's headers (ADR-0009), written out by hand.
EXPOSURES_HEADER = "event_id,event_time,experiment,variant,visitor_id"
CONVERSIONS_HEADER = "event_id,event_time,visitor_id,event_name"
APP_ROW = "e1,2026-11-14T10:00:00Z,pricing_button_text,control,v1"


def app_file(data_dir: Path, day: str, batch: int, rows: list[str] = (APP_ROW,)) -> Path:
    """An exposures file as the exp-assignments app writes it."""
    path = data_dir / "landing" / "exposures" / f"event_date={day}" / f"batch-{batch:04d}.csv"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join([EXPOSURES_HEADER, *rows]) + "\n")
    return path


def generator(data_dir: Path, *args: str) -> str:
    env = {**os.environ, "METRICS_DATA_DIR": str(data_dir)}
    return subprocess.run(
        [sys.executable, str(GENERATOR), *args], env=env, capture_output=True, text=True, check=True
    ).stdout


def files(data_dir: Path) -> dict[str, str]:
    """Every landed file: path under landing/ -> content."""
    root = data_dir / "landing"
    return {str(p.relative_to(root)): p.read_text() for p in sorted(root.glob("*/*/*.csv"))}


@pytest.fixture
def loader(tmp_path, monkeypatch):
    monkeypatch.setenv("METRICS_DATA_DIR", str(tmp_path))
    sys.path.insert(0, str(LOADER.parent))
    import raw_loader

    return raw_loader


def raw_rows(data_dir: Path, table: str, day_column: str = "event_date") -> dict[str, int]:
    with duckdb.connect() as con:
        con.sql(f"ATTACH 'ducklake:sqlite:{data_dir}/catalog.sqlite' AS lake (READ_ONLY)")
        rows = con.sql(
            f"SELECT {day_column}::varchar, count(*) FROM lake.raw.{table} GROUP BY 1"
        ).fetchall()
    return dict(rows)


def test_drop_is_deterministic_and_undrop_removes_the_batch(tmp_path):
    a, b = tmp_path / "a", tmp_path / "b"
    for d in (a, b):
        generator(d, *GENERATE)
        generator(d, "drop")
    assert files(a) == files(b)  # same seed, same batch number -> same files

    new = {k for k in files(a) if "batch-0002" in k}
    assert "invoice_lines/event_date=2026-11-15/batch-0002.csv" in new  # the next day
    assert any("event_date=2026-11-15" not in k and "full" not in k for k in new)  # plus late rows

    out = generator(a, "undrop")
    assert "Removed batch 0002" in out
    assert not any("batch-0002" in k for k in files(a))
    assert not (a / "landing" / "invoice_lines" / "event_date=2026-11-15").exists()
    assert "Dropped batch 0002" in generator(a, "drop")  # the next drop is batch 2 again


def test_loading_a_day_replaces_it_from_its_files(tmp_path, loader):
    generator(tmp_path, "fixture")
    for day in loader.landed_days("invoice_lines"):
        loader.load_day("invoice_lines", day)
    # raw keeps what arrived: 11-01 has 6 lines in batch 1 and a4's corrected line re-sent in batch 2
    assert raw_rows(tmp_path, "invoice_lines") == {"2026-11-01": 7}

    # A later delivery: a new batch of two lines for 11-01 replaces the day with all three files.
    extra = tmp_path / "landing/invoice_lines/event_date=2026-11-01/batch-0003.csv"
    extra.write_text(
        f"{INVOICE_HEADER}\n"
        "il_x1,inv_x1,sub_a1,a1,2026-11-01,EUR,10.00,0.00\n"
        "il_x2,inv_x2,sub_a1,a1,2026-11-01,EUR,20.00,0.00\n"
    )
    loader.load_day("invoice_lines", date(2026, 11, 1))
    assert raw_rows(tmp_path, "invoice_lines") == {"2026-11-01": 9}  # 7 + 2, not 2

    extra.unlink()  # an undo
    loader.load_day("invoice_lines", date(2026, 11, 1))
    assert raw_rows(tmp_path, "invoice_lines") == {"2026-11-01": 7}  # back to the first deliveries


def test_a_day_with_no_files_left_is_emptied(tmp_path, loader):
    generator(tmp_path, "fixture")
    loader.load_day("refunds", date(2026, 11, 2))
    assert raw_rows(tmp_path, "refunds") == {"2026-11-02": 1}  # a2's late refund

    for path in (tmp_path / "landing/refunds/event_date=2026-11-02").glob("batch-*.csv"):
        path.unlink()
    loader.load_day("refunds", date(2026, 11, 2))
    assert raw_rows(tmp_path, "refunds") == {}


def test_rows_in_the_wrong_day_folder_are_rejected(tmp_path, loader):
    # Only a file that carries its own event_date column is checked against its folder (the
    # revenue tables' files carry invoice_date, payment_date, ...: those are not checked).
    path = tmp_path / "batch-0001.csv"
    path.write_text("event_id,event_date,amount\n1,2026-11-02,49\n")
    with pytest.raises(ValueError, match="doesn't match its folder"):
        loader.read_files([path], date(2026, 11, 1))
    assert loader.read_files([path], date(2026, 11, 2))[1][0]["event_id"] == "1"


def test_fixture_copies_the_revenue_files_into_an_empty_landing_folder(tmp_path):
    out = generator(tmp_path, "fixture")
    assert "17 files" in out and "plus 6 header-only app files" in out
    landed = sorted(
        str(p.relative_to(tmp_path / "landing")) for p in (tmp_path / "landing").glob("*/*/*")
    )
    # 17 fixture files + a header-only exposures and conversions file on each of its 3 days:
    # 17 + 2 x 3 = 23
    assert len(landed) == 23
    for day in ("2026-11-01", "2026-11-02", "2026-11-03"):
        assert (tmp_path / f"landing/exposures/event_date={day}/batch-0001.csv").read_text() == (
            f"{EXPOSURES_HEADER}\n"
        )
        assert (
            tmp_path / f"landing/conversions/event_date={day}/batch-0001.csv"
        ).read_text() == f"{CONVERSIONS_HEADER}\n"
    assert (
        "chargebacks/event_date=2026-11-01/batch-0002.csv" in landed
    )  # filed under the payment date
    assert "organizations/full/batch-0001.csv" in landed
    assert not any(name.startswith(".") or name.endswith(".tmp") for name in landed)
    again = subprocess.run(
        [sys.executable, str(GENERATOR), "fixture"],
        env={**os.environ, "METRICS_DATA_DIR": str(tmp_path)},
        capture_output=True,
        text=True,
        check=False,
    )
    assert again.returncode != 0 and "make lake-reset" in again.stderr


# --- the generator owns only its own tables; the app's exposures and conversions are not its own ---


def test_generate_writes_header_only_app_files_on_every_day(tmp_path):
    generator(tmp_path, *GENERATE)
    for table, header in (("exposures", EXPOSURES_HEADER), ("conversions", CONVERSIONS_HEADER)):
        landed = files(tmp_path)
        mine = {k: v for k, v in landed.items() if k.startswith(f"{table}/")}
        # --days 14 ending 2026-11-14: 2026-11-01 .. 2026-11-14, one batch-0001 each
        assert sorted(mine) == [
            f"{table}/event_date=2026-11-{d:02d}/batch-0001.csv" for d in range(1, 15)
        ]
        assert set(mine.values()) == {f"{header}\n"}, table
    # drop doesn't write them: the new day 2026-11-15 has none
    generator(tmp_path, "drop")
    assert not (tmp_path / "landing/exposures/event_date=2026-11-15").exists()
    assert not (tmp_path / "landing/conversions/event_date=2026-11-15").exists()


def test_undrop_deletes_the_last_generator_batch_and_keeps_the_app_file(tmp_path):
    generator(tmp_path, *GENERATE)
    generator(tmp_path, "drop")  # batch 0002, for 2026-11-15
    app = app_file(tmp_path, "2026-11-15", 7)  # the app's batch 7 on the last day
    content = app.read_text()

    status = generator(tmp_path, "status")
    assert "last batch 0002" in status and "exposures" not in status  # the app's 7 isn't counted

    out = generator(tmp_path, "undrop")
    assert "Removed batch 0002" in out  # the generator's highest batch, not the app's 0007
    assert app.read_text() == content
    assert not (tmp_path / "landing/invoice_lines/event_date=2026-11-15").exists()
    assert "Dropped batch 0002" in generator(tmp_path, "drop")  # numbering ignores the app's 7
    assert app.read_text() == content


def test_generate_runs_beside_app_files_and_never_writes_over_them(tmp_path):
    # The app already landed exposures on 2026-11-10 (its batch 1) and 2026-11-14 (its batch 7).
    first = app_file(tmp_path, "2026-11-10", 1)
    seventh = app_file(tmp_path, "2026-11-14", 7, [APP_ROW, APP_ROW.replace("e1", "e2")])
    before = {first: first.read_text(), seventh: seventh.read_text()}

    out = generator(tmp_path, *GENERATE)  # doesn't refuse: app files aren't the generator's
    assert "Generated 20 accounts" in out
    assert {p: p.read_text() for p in before} == before  # not overwritten
    for day, name in (("2026-11-10", "batch-0001.csv"), ("2026-11-14", "batch-0007.csv")):
        folder = tmp_path / "landing" / "exposures" / f"event_date={day}"
        assert sorted(p.name for p in folder.iterdir()) == [name]  # nothing added
    # The other 12 days get a header-only exposures file; conversions get all 14.
    assert len(list((tmp_path / "landing/exposures").glob("*/batch-0001.csv"))) == 1 + 12
    assert len(list((tmp_path / "landing/conversions").glob("*/batch-0001.csv"))) == 14

    # A second generate refuses: the generator's own history is there now.
    again = subprocess.run(
        [sys.executable, str(GENERATOR), *GENERATE],
        env={**os.environ, "METRICS_DATA_DIR": str(tmp_path)},
        capture_output=True,
        text=True,
        check=False,
    )
    assert again.returncode != 0 and "make lake-reset" in again.stderr
    # ... unless asked to skip, as make lake does
    assert "not generating" in generator(tmp_path, *GENERATE, "--if-empty")


def test_make_lake_generates_when_landing_has_only_app_files(tmp_path):
    """`make lake` with only the app's files in landing still generates the history.

    `make lake-build` is generate IF_EMPTY=1, the raw loader, then a full dbt build. The dbt
    step is checked from make's dry run (`-n`) rather than run: a full refresh builds every day
    from lake_start_date to today, which takes minutes and grows each day. The generate and
    raw-load steps run for real, as make runs them.
    """
    data = tmp_path / "data"
    # its row is on its own folder's day: base checks event_time::date = event_date
    app = app_file(data, "2026-12-01", 3, [APP_ROW.replace("2026-11-14", "2026-12-01")])
    content = app.read_text()
    settings = [f"DATA={data}", "ACCOUNTS=3", "DAYS=2", "AS_OF=2026-12-02"]

    def make(*args: str) -> subprocess.CompletedProcess:
        done = subprocess.run(
            ["make", "--no-print-directory", *args, *settings, "DAGSTER_PORT=1", "API_PORT=1"],
            cwd=ROOT,
            capture_output=True,
            text=True,
            check=False,
        )
        assert done.returncode == 0, done.stdout[-3000:] + done.stderr[-3000:]
        return done

    # lake-build: generate with --if-empty, then load every day into raw, then build with dbt
    steps = make("-n", "lake-build").stdout.splitlines()
    generate = next(i for i, s in enumerate(steps) if f"{GENERATOR.name} generate" in s)
    assert steps[generate].split()[-8:] == (
        ["generate", "--accounts", "3", "--days", "2", "--as-of", "2026-12-02", "--if-empty"]
    )
    load = next(i for i, s in enumerate(steps) if f"{LOADER.name} load-all" in s)
    build = next(i for i, s in enumerate(steps) if "dbt build --full-refresh" in s)
    assert generate < load < build
    assert not (data / "landing" / "accounts").exists()  # a dry run writes nothing

    done = make("generate", "IF_EMPTY=1")  # what lake-build runs
    assert "Generated 3 accounts over 2026-12-01 .. 2026-12-02" in done.stdout
    assert (data / "landing/accounts/event_date=2026-12-02/batch-0001.csv").exists()
    assert app.read_text() == content  # the app's day keeps its one file
    assert sorted(p.name for p in app.parent.iterdir()) == ["batch-0003.csv"]
    subprocess.run(
        [sys.executable, str(LOADER), "load-all"],
        env={**os.environ, "METRICS_DATA_DIR": str(data)},
        check=True,
        capture_output=True,
    )
    # raw holds the app's row (2026-12-01) and nothing on the header-only day (2026-12-02).
    assert raw_rows(data, "exposures") == {"2026-12-01": 1}
    assert raw_rows(data, "conversions") == {}
