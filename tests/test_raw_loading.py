"""Raw loading of every landing table, on the hand-written revenue fixture.

The fixture (tests/fixtures/revenue/, see its README) has three days and two batches.
Row counts are counted by hand from its files: raw keeps every landed row, so a re-sent row
counts twice. These tests need the DuckLake extension.
"""

import importlib.util
import os
import subprocess
import sys
from datetime import date
from pathlib import Path

import duckdb
import pytest
from dagster import DagsterInstance, materialize

ROOT = Path(__file__).resolve().parent.parent
GENERATOR = ROOT / "packages" / "generator" / "landing.py"
LOADER = ROOT / "packages" / "orchestration" / "raw_loader.py"
D1, D2, D3 = date(2026, 11, 1), date(2026, 11, 2), date(2026, 11, 3)

# Rows per event_date, all batches. The fixture README has the same numbers.
DAILY_ROWS = {
    "fx_rates": {"2026-11-01": 3, "2026-11-02": 3, "2026-11-03": 3},  # EUR, USD, INR
    "accounts": {"2026-11-01": 6},
    "subscriptions": {"2026-11-01": 6},
    "invoice_lines": {"2026-11-01": 7},  # 6 lines + a4's line re-sent in batch 2
    "purchases": {"2026-11-02": 2},
    "payments": {"2026-11-01": 6, "2026-11-02": 2},
    "refunds": {"2026-11-02": 1},
    "credits": {"2026-11-03": 1},
    # a3 opened + a3 lost + a1 opened + a1 won, all filed under the payment date
    "chargebacks": {"2026-11-01": 4},
    # a4's page view sent twice
    "product_events": {"2026-11-01": 1, "2026-11-02": 6},
    "product_changes": {"2026-11-02": 2},
    # Not in the fixture: `landing.py fixture` adds a header-only file on each of the 3 fixture
    # days, so 0 rows every day (no day appears in a GROUP BY of an empty table).
    "exposures": {},
    "conversions": {},
}
FULL_ROWS = {"organizations": 4, "countries": 4, "plans": 4}


def generator(data_dir: Path, *args: str) -> None:
    env = {**os.environ, "METRICS_DATA_DIR": str(data_dir)}
    subprocess.run(
        [sys.executable, str(GENERATOR), *args], env=env, check=True, capture_output=True
    )


@pytest.fixture
def loader(tmp_path, monkeypatch):
    monkeypatch.setenv("METRICS_DATA_DIR", str(tmp_path))
    sys.path.insert(0, str(LOADER.parent))
    import raw_loader

    return raw_loader


def query(data_dir: Path, sql: str) -> list[tuple]:
    with duckdb.connect() as con:
        con.sql(f"ATTACH 'ducklake:sqlite:{data_dir}/catalog.sqlite' AS lake (READ_ONLY)")
        return con.sql(sql).fetchall()


def rows_per_day(data_dir: Path, table: str) -> dict[str, int]:
    rows = query(
        data_dir,
        f"SELECT event_date::varchar, count(*) FROM lake.raw.{table} GROUP BY 1 ORDER BY 1",
    )
    return dict(rows)


def count(data_dir: Path, table: str) -> int:
    return query(data_dir, f"SELECT count(*) FROM lake.raw.{table}")[0][0]


def test_every_table_loads_with_its_hand_counted_rows_per_day(tmp_path, loader):
    generator(tmp_path, "fixture")
    results = loader.load_all()
    assert set(results) == set(DAILY_ROWS) | set(FULL_ROWS)

    for table, expected in DAILY_ROWS.items():
        assert rows_per_day(tmp_path, table) == expected, table
    for table, expected in FULL_ROWS.items():
        assert count(tmp_path, table) == expected, table


def test_raw_keeps_values_as_they_arrived_and_adds_the_batch_and_file(tmp_path, loader):
    generator(tmp_path, "fixture")
    loader.load_all()
    # The re-sent line is kept: same line id twice, once per batch.
    assert query(
        tmp_path,
        "SELECT invoice_line_id, _batch, _file, event_date::varchar FROM lake.raw.invoice_lines "
        "WHERE invoice_line_id = 'il_a4' ORDER BY _batch",
    ) == [
        ("il_a4", 1, "batch-0001.csv", "2026-11-01"),
        ("il_a4", 2, "batch-0002.csv", "2026-11-01"),
    ]
    # Messy text stays messy; the comma amount is still text.
    assert query(
        tmp_path,
        "SELECT currency, amount FROM lake.raw.invoice_lines WHERE invoice_line_id = 'il_a1'",
    ) == [("EUR", "49,00")]
    assert query(
        tmp_path, "SELECT plan_tier FROM lake.raw.plans WHERE plan_id = 'pro_monthly_eur'"
    ) == [(" Pro",)]
    # A date column stays text too, next to the loader's event_date; empty values stay empty.
    assert query(
        tmp_path, "SELECT typeof(created_date), typeof(event_date) FROM lake.raw.accounts LIMIT 1"
    ) == [("VARCHAR", "DATE")]
    assert query(tmp_path, "SELECT DISTINCT cancelled_date FROM lake.raw.subscriptions") == [("",)]
    # Whole tables have no event_date.
    columns = [r[0] for r in query(tmp_path, "SELECT column_name FROM (DESCRIBE lake.raw.plans)")]
    assert columns == [
        "plan_id", "plan_tier", "billing_interval", "currency", "list_price", "_batch", "_file",
    ]  # fmt: skip


def test_load_all_is_repeatable(tmp_path, loader):
    generator(tmp_path, "fixture")
    loader.load_all()
    loader.load_all()
    assert rows_per_day(tmp_path, "payments") == DAILY_ROWS["payments"]
    assert count(tmp_path, "plans") == FULL_ROWS["plans"]


def test_load_full_replaces_the_whole_table_from_the_latest_batch(tmp_path, loader):
    generator(tmp_path, "fixture")
    loader.load_all()
    folder = tmp_path / "landing" / "countries" / "full"
    (folder / "batch-0002.csv").write_text(
        "country_code,name,region\nDE,Germany,DACH\nAT,Austria,DACH\n"
    )
    result = loader.load_full("countries")
    assert result == {"rows": 2, "files": ["batch-0002.csv"]}
    assert query(tmp_path, "SELECT country_code, _batch FROM lake.raw.countries ORDER BY 1") == [
        ("AT", 2),
        ("DE", 2),
    ]


def test_a_second_batch_reloads_only_its_days(tmp_path, loader):
    generator(tmp_path, "fixture")
    second = {p: p.read_text() for p in (tmp_path / "landing").glob("*/*/batch-0002.csv")}
    for path in second:
        path.unlink()
    results = loader.load_all()
    # Delivered through 11-02: no 11-03 rate, no credit, no refund, one dispute row, no re-send.
    assert "credits" not in results and "refunds" not in results  # nothing landed yet
    assert rows_per_day(tmp_path, "fx_rates") == {"2026-11-01": 3, "2026-11-02": 3}
    assert rows_per_day(tmp_path, "invoice_lines") == {"2026-11-01": 6}
    assert rows_per_day(tmp_path, "chargebacks") == {"2026-11-01": 1}

    # Batch 2 arrives; reload only the (table, day) folders it wrote.
    for path, text in second.items():
        path.write_text(text)
    touched = sorted(
        (p.parent.parent.name, date.fromisoformat(p.parent.name.split("=")[1])) for p in second
    )
    assert touched == [
        ("chargebacks", D1),
        ("credits", D3),
        ("fx_rates", D3),
        ("invoice_lines", D1),
        ("product_events", D2),
        ("refunds", D2),
    ]
    for table, day in touched:
        loader.load_day(table, day)
    for table, expected in DAILY_ROWS.items():
        assert rows_per_day(tmp_path, table) == expected, table

    # A day whose files are all deleted is emptied (make undrop).
    for path in second:
        path.unlink()
    loader.load_day("refunds", D2)
    assert count(tmp_path, "refunds") == 0
    loader.load_day("chargebacks", D1)
    assert rows_per_day(tmp_path, "chargebacks") == {"2026-11-01": 1}


def test_the_raw_assets_load_a_range_and_a_whole_table(tmp_path, monkeypatch):
    monkeypatch.setenv("METRICS_DATA_DIR", str(tmp_path))
    spec = importlib.util.spec_from_file_location(
        "definitions", ROOT / "packages" / "orchestration" / "definitions.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assets = {a.key.path[1]: a for a in module.raw_assets}
    generator(tmp_path, "fixture")
    with DagsterInstance.ephemeral() as instance:
        daily = materialize(
            [assets["fx_rates"]],
            resources=module.defs.resources,
            instance=instance,
            tags={
                "dagster/asset_partition_range_start": "2026-11-01",
                "dagster/asset_partition_range_end": "2026-11-03",
            },
        )
        assert daily.success
        steps = [e.step_key for e in daily.all_events if e.event_type_value == "STEP_START"]
        assert steps == ["raw__fx_rates"]  # three days, one step
        whole = materialize([assets["plans"]], resources=module.defs.resources, instance=instance)
        assert whole.success
    assert rows_per_day(tmp_path, "fx_rates") == DAILY_ROWS["fx_rates"]
    assert count(tmp_path, "plans") == FULL_ROWS["plans"]
