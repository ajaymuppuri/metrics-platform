"""The landing sensor: which raw tables and days it reloads, and when.

Evaluated directly (no daemon, no waiting): each tick compares the landing files per
table and day with the previous tick's cursor and requests one raw run per table and
range of consecutive changed days (one run for a changed whole table).
"""

import importlib.util
import json
import os
import subprocess
import sys
from datetime import date, timedelta
from pathlib import Path

import pytest
from dagster import DagsterInstance, build_sensor_context

ROOT = Path(__file__).resolve().parent.parent
GENERATOR = ROOT / "packages" / "generator" / "landing.py"
FIXTURE = ROOT / "tests" / "fixtures" / "revenue"
GENERATE = ["generate", "--accounts", "20", "--days", "14", "--as-of", "2026-11-14"]
RANGE_START, RANGE_END = "dagster/asset_partition_range_start", "dagster/asset_partition_range_end"
WHOLE_TABLES = {"organizations", "countries", "plans"}
EVERY_TABLE = {
    "organizations", "countries", "plans", "fx_rates", "accounts", "subscriptions",
    "invoice_lines", "purchases", "payments", "refunds", "credits", "chargebacks",
    "product_events", "product_changes", "exposures", "conversions",
}  # fmt: skip


@pytest.fixture
def sensor_env(tmp_path, monkeypatch):
    monkeypatch.setenv("METRICS_DATA_DIR", str(tmp_path))
    spec = importlib.util.spec_from_file_location(
        "definitions", ROOT / "packages" / "orchestration" / "definitions.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    with DagsterInstance.ephemeral() as instance:
        yield module, instance, tmp_path


def generator(data_dir: Path, *args: str) -> None:
    env = {**os.environ, "METRICS_DATA_DIR": str(data_dir)}
    subprocess.run(
        [sys.executable, str(GENERATOR), *args], env=env, check=True, capture_output=True
    )


def tick(module, instance, cursor: str | None):
    """One sensor evaluation: ({table: [(first, last) or None]}, {table: [run keys]}, new cursor).

    A daily table's run is its range of days; a whole table's run is None."""
    result = module.landing_sensor(build_sensor_context(instance=instance, cursor=cursor))
    ranges: dict[str, list] = {}
    keys: dict[str, list[str]] = {}
    for request in result.run_requests:
        assert len(request.asset_selection) == 1 and request.partition_key is None
        table = request.asset_selection[0].path[1]
        assert request.asset_selection[0].path[0] == "raw"
        span = (
            (request.tags.get(RANGE_START), request.tags.get(RANGE_END))
            if (request.tags.get(RANGE_START))
            else None
        )
        ranges.setdefault(table, []).append(span)
        keys.setdefault(table, []).append(request.run_key)
    return {t: sorted(r, key=str) for t, r in ranges.items()}, keys, result.cursor


FIXTURE_DAYS = ("2026-11-01", "2026-11-02", "2026-11-03")


def load_raw(data_dir: Path, instance) -> None:
    """Load every landed file into raw, then record in Dagster that raw/exposures and
    raw/conversions hold the fixture's days, as `make run`'s record-build does: `landing.py
    fixture` writes a header-only file of both on each of the 3 days, and a header-only day
    counts as loaded only once Dagster has it materialized."""
    env = {**os.environ, "METRICS_DATA_DIR": str(data_dir)}
    loader = ROOT / "packages" / "orchestration" / "raw_loader.py"
    subprocess.run(
        [sys.executable, str(loader), "load-all"], env=env, check=True, capture_output=True
    )
    for table in ("exposures", "conversions"):
        materialize_raw(instance, table, *FIXTURE_DAYS)


def touch_batch(data: Path, table: str, day: str, batch: int, header: str, row: str = "") -> Path:
    path = data / "landing" / table / f"event_date={day}" / f"batch-{batch:04d}.csv"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(header + "\n" + (row + "\n" if row else ""))
    return path


def test_first_tick_of_the_fixture_is_one_run_per_table(sensor_env):
    module, instance, data = sensor_env
    generator(data, "fixture")
    ranges, keys, cursor = tick(module, instance, None)
    assert set(ranges) == EVERY_TABLE
    assert all(len(runs) == 1 for runs in ranges.values())
    for table in WHOLE_TABLES:
        assert ranges[table] == [None]  # the whole-table asset has no partitions
    # Days with files: fx_rates 11-01..03, one-day tables on their day.
    assert ranges["fx_rates"] == [("2026-11-01", "2026-11-03")]
    assert ranges["invoice_lines"] == [("2026-11-01", "2026-11-01")]
    assert ranges["refunds"] == [("2026-11-02", "2026-11-02")]
    assert ranges["credits"] == [("2026-11-03", "2026-11-03")]
    assert len({k for runs in keys.values() for k in runs}) == len(EVERY_TABLE)  # all distinct

    ranges, _, _ = tick(module, instance, cursor)
    assert ranges == {}


def test_a_drop_reloads_exactly_the_days_of_the_tables_it_touched(sensor_env):
    module, instance, data = sensor_env
    generator(data, *GENERATE)
    ranges, _, cursor = tick(module, instance, None)
    # 20 accounts over 14 days may have no refund, credit or chargeback: only tables with files.
    assert {"organizations", "fx_rates", "accounts", "invoice_lines", "payments"} <= set(ranges)

    generator(data, "drop")  # next day 2026-11-15 + late rows for earlier days
    touched: dict[str, set[str]] = {}
    for path in data.glob("landing/*/event_date=*/batch-0002.csv"):
        touched.setdefault(path.parent.parent.name, set()).add(path.parent.name.split("=")[1])
    ranges, _, _ = tick(module, instance, cursor)
    assert set(ranges) == set(touched)
    assert "2026-11-15" in touched["fx_rates"]
    for table, spans in ranges.items():
        covered = set()
        for first, last in spans:
            day = first
            while day <= last:
                covered.add(day)
                day = (date.fromisoformat(day) + timedelta(days=1)).isoformat()
        assert covered == touched[table], table  # no day outside what the drop wrote


def test_consecutive_days_are_one_run_and_scattered_days_are_one_run_each(sensor_env):
    module, instance, data = sensor_env
    generator(data, "fixture")
    _, _, cursor = tick(module, instance, None)

    header = "refund_id,account_id,refund_date,source_type,source_id,currency,amount"
    for day in ["2026-11-03", "2026-11-04", "2026-11-05", "2026-11-09"]:
        touch_batch(data, "refunds", day, 3, header)
    ranges, _, _ = tick(module, instance, cursor)
    assert ranges == {"refunds": [("2026-11-03", "2026-11-05"), ("2026-11-09", "2026-11-09")]}


def test_a_new_batch_in_a_whole_table_folder_requests_the_whole_table(sensor_env):
    module, instance, data = sensor_env
    generator(data, "fixture")
    _, _, cursor = tick(module, instance, None)

    full = data / "landing" / "countries" / "full"
    (full / "batch-0002.csv").write_text((full / "batch-0001.csv").read_text())
    ranges, _, _ = tick(module, instance, cursor)
    assert ranges == {"countries": [None]}


def test_days_before_the_lake_start_are_ignored(sensor_env):
    module, instance, data = sensor_env
    generator(data, "fixture")
    _, _, cursor = tick(module, instance, None)
    touch_batch(data, "refunds", "2026-10-31", 3, "refund_id,account_id,refund_date")
    ranges, _, cursor = tick(module, instance, cursor)
    assert ranges == {}
    ranges, _, _ = tick(module, instance, cursor)
    assert ranges == {}  # remembered: not warned about on every tick


def test_undrop_reloads_the_same_days_with_new_run_keys(sensor_env):
    """After undrop a day returns to an earlier state; the run key must still be new."""
    module, instance, data = sensor_env
    generator(data, *GENERATE)
    _, first_keys, cursor = tick(module, instance, None)

    generator(data, "drop")
    dropped, dropped_keys, cursor = tick(module, instance, cursor)

    generator(data, "undrop")
    undone, undone_keys, _ = tick(module, instance, cursor)
    assert undone == dropped  # 2026-11-15 included: it's emptied
    assert "invoice_lines" in dropped  # a new day always has invoice lines
    for table in dropped:
        assert undone_keys[table] != dropped_keys[table], table
        if table in first_keys:  # a table the first tick loaded too: not the same key as then
            assert undone_keys[table] != first_keys[table], table
    assert "invoice_lines" in first_keys


def test_files_being_written_are_ignored(sensor_env):
    module, instance, data = sensor_env
    generator(data, "fixture")
    _, _, cursor = tick(module, instance, None)

    tmp = data / "landing" / "invoice_lines" / "event_date=2026-11-06" / ".batch-0003.csv.tmp"
    tmp.parent.mkdir(parents=True)
    tmp.write_text("invoice_line_id,invoice_id,subscription_id,account_id,invoice_date\n")
    ranges, _, _ = tick(module, instance, cursor)
    assert ranges == {}


def test_interval_comes_from_sensor_interval(monkeypatch, tmp_path):
    monkeypatch.setenv("METRICS_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("SENSOR_INTERVAL", "1")
    spec = importlib.util.spec_from_file_location(
        "definitions_fast", ROOT / "packages" / "orchestration" / "definitions.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert module.landing_sensor.minimum_interval_seconds == 1


def test_first_tick_on_a_fresh_instance_with_raw_loaded_requests_nothing(sensor_env):
    module, instance, data = sensor_env
    generator(data, "fixture")
    load_raw(data, instance)  # what `make run` does before Dagster starts
    ranges, _, cursor = tick(module, instance, None)
    assert ranges == {}
    assert json.loads(cursor)  # the cursor still records the landing files for later ticks

    touch_batch(data, "refunds", "2026-11-02", 3, "refund_id,account_id,refund_date")
    ranges, _, _ = tick(module, instance, cursor)
    assert ranges == {"refunds": [("2026-11-02", "2026-11-02")]}


def test_first_tick_requests_days_and_batches_raw_is_missing(sensor_env):
    module, instance, data = sensor_env
    generator(data, "fixture")
    load_raw(data, instance)
    # A day raw never saw, a late batch for a loaded day, and a new batch of a whole table.
    # Each has a row: a header-only file has no `_file` in raw, so the first tick can't tell it
    # from a loaded empty day (see the test below).
    header = "refund_id,account_id,refund_date"
    touch_batch(data, "refunds", "2026-11-03", 1, header, "r9,a1,2026-11-03")
    touch_batch(data, "refunds", "2026-11-04", 1, header, "r9,a1,2026-11-04")
    touch_batch(data, "credits", "2026-11-03", 3, header, "c9,a1,2026-11-03")
    full = data / "landing" / "plans" / "full"
    (full / "batch-0002.csv").write_text((full / "batch-0001.csv").read_text())
    ranges, _, _ = tick(module, instance, None)
    assert ranges == {
        "refunds": [("2026-11-03", "2026-11-04")],
        "credits": [("2026-11-03", "2026-11-03")],
        "plans": [None],
    }


def test_first_tick_without_a_lake_requests_everything(sensor_env):
    module, instance, data = sensor_env
    generator(data, "fixture")
    assert not (data / "catalog.sqlite").exists()
    ranges, _, _ = tick(module, instance, None)
    assert set(ranges) == EVERY_TABLE


def test_first_tick_requests_a_day_raw_holds_whose_landing_files_are_gone(sensor_env):
    module, instance, data = sensor_env
    generator(data, "fixture")
    load_raw(data, instance)
    # The fixture's refunds land on 2026-11-02 only; deleting them leaves raw holding that day.
    for path in (data / "landing" / "refunds" / "event_date=2026-11-02").glob("batch-*.csv"):
        path.unlink()
    ranges, _, _ = tick(module, instance, None)
    assert ranges == {"refunds": [("2026-11-02", "2026-11-02")]}


def materialize_raw(instance, table: str, *days: str) -> None:
    from dagster import AssetKey, AssetMaterialization

    for day in days:
        instance.report_runless_asset_event(
            AssetMaterialization(asset_key=AssetKey(["raw", table]), partition=day)
        )


def test_first_tick_skips_header_only_days_dagster_has_materialized(sensor_env):
    module, instance, data = sensor_env
    generator(data, "fixture")
    landing = data / "landing"
    refunds_header = next((landing / "refunds").glob("*/batch-*.csv")).read_text().splitlines()[0]
    credits_header = next((landing / "credits").glob("*/batch-*.csv")).read_text().splitlines()[0]
    # Empty days the generator writes (a day with no refunds): between, before and after loaded days.
    for day in ["2026-11-03", "2026-11-04"]:
        touch_batch(data, "refunds", day, 1, refunds_header)
    touch_batch(data, "credits", "2026-11-02", 2, credits_header)  # a header-only second batch
    ranges, _, _ = tick(module, instance, None)
    assert ranges["refunds"] == [("2026-11-02", "2026-11-04")]  # no lake: everything is requested
    load_raw(data, instance)
    # Raw holds the empty days, but this instance never materialized them: requested.
    ranges, _, _ = tick(module, instance, None)
    assert ranges == {
        "refunds": [("2026-11-03", "2026-11-04")],
        "credits": [("2026-11-02", "2026-11-02")],
    }
    materialize_raw(instance, "refunds", "2026-11-03", "2026-11-04")
    materialize_raw(instance, "credits", "2026-11-02")
    ranges, _, cursor = tick(module, instance, None)
    assert ranges == {}  # materialized empty days: nothing to reload
    # Later ticks still see a new header-only batch (the cursor holds the fingerprints).
    touch_batch(data, "refunds", "2026-11-05", 1, refunds_header)
    ranges, _, _ = tick(module, instance, cursor)
    assert ranges == {"refunds": [("2026-11-05", "2026-11-05")]}


def test_first_tick_requests_a_header_only_day_that_landed_after_the_build(sensor_env):
    module, instance, data = sensor_env
    generator(data, "fixture")
    load_raw(data, instance)
    for table in ("refunds", "credits"):
        materialize_raw(instance, table, "2026-11-01", "2026-11-02", "2026-11-03")
    header = "refund_id,account_id,refund_date"
    touch_batch(data, "refunds", "2026-11-04", 1, header)  # dropped before the first tick
    ranges, _, _ = tick(module, instance, None)
    assert ranges == {"refunds": [("2026-11-04", "2026-11-04")]}
