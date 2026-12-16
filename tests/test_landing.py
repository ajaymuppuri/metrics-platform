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
    assert "17 files" in out
    landed = sorted(
        str(p.relative_to(tmp_path / "landing")) for p in (tmp_path / "landing").glob("*/*/*")
    )
    assert len(landed) == 17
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
