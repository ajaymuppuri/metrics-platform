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
STARTING_DAYS = ["2026-11-01", "2026-11-02", "2026-11-03", "2026-11-04", "2026-11-05"]
RANGE_START, RANGE_END = "dagster/asset_partition_range_start", "dagster/asset_partition_range_end"
WHOLE_TABLES = {"organizations", "countries", "plans"}
EVERY_TABLE = {
    "organizations", "countries", "plans", "fx_rates", "accounts", "subscriptions",
    "invoice_lines", "purchases", "payments", "refunds", "credits", "chargebacks",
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


def load_raw(data_dir: Path) -> None:
    env = {**os.environ, "METRICS_DATA_DIR": str(data_dir)}
    loader = ROOT / "packages" / "orchestration" / "raw_loader.py"
    subprocess.run(
        [sys.executable, str(loader), "load-all"], env=env, check=True, capture_output=True
    )


def touch_batch(data: Path, table: str, day: str, batch: int, header: str) -> Path:
    path = data / "landing" / table / f"event_date={day}" / f"batch-{batch:04d}.csv"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(header + "\n")
    return path


def test_first_tick_loads_every_landed_day_as_one_run_then_nothing(sensor_env):
    module, instance, data = sensor_env
    generator(data, "init")
    ranges, _, cursor = tick(module, instance, None)
    assert ranges == {"spike_events": [(STARTING_DAYS[0], STARTING_DAYS[-1])]}  # one run, not five

    ranges, _, cursor = tick(module, instance, cursor)
    assert ranges == {}  # nothing changed since the last tick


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
    generator(data, "generate", "--accounts", "20", "--days", "14", "--as-of", "2026-11-14")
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
    generator(data, "init")
    _, first_keys, cursor = tick(module, instance, None)

    generator(data, "drop")
    dropped, dropped_keys, cursor = tick(module, instance, cursor)

    generator(data, "undrop")
    undone, undone_keys, _ = tick(module, instance, cursor)
    assert undone == dropped  # 2026-11-06 included: it's emptied
    assert undone_keys["spike_events"] != first_keys["spike_events"]
    assert undone_keys["spike_events"] != dropped_keys["spike_events"]


def test_files_being_written_are_ignored(sensor_env):
    module, instance, data = sensor_env
    generator(data, "init")
    _, _, cursor = tick(module, instance, None)

    tmp = data / "landing" / "spike_events" / "event_date=2026-11-06" / ".batch-0004.csv.tmp"
    tmp.parent.mkdir(parents=True)
    tmp.write_text("event_id,event_date,plan_tier,amount_eur,_batch\n")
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
    load_raw(data)  # what `make run` does before Dagster starts
    ranges, _, cursor = tick(module, instance, None)
    assert ranges == {}
    assert json.loads(cursor)  # the cursor still records the landing files for later ticks

    touch_batch(data, "refunds", "2026-11-02", 3, "refund_id,account_id,refund_date")
    ranges, _, _ = tick(module, instance, cursor)
    assert ranges == {"refunds": [("2026-11-02", "2026-11-02")]}


def test_first_tick_requests_days_and_batches_raw_is_missing(sensor_env):
    module, instance, data = sensor_env
    generator(data, "fixture")
    load_raw(data)
    # A day raw never saw, a late batch for a loaded day, and a new batch of a whole table.
    header = "refund_id,account_id,refund_date"
    touch_batch(data, "refunds", "2026-11-03", 1, header)
    touch_batch(data, "refunds", "2026-11-04", 1, header)
    touch_batch(data, "credits", "2026-11-03", 3, header)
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
    load_raw(data)
    # The fixture's refunds land on 2026-11-02 only; deleting them leaves raw holding that day.
    for path in (data / "landing" / "refunds" / "event_date=2026-11-02").glob("batch-*.csv"):
        path.unlink()
    ranges, _, _ = tick(module, instance, None)
    assert ranges == {"refunds": [("2026-11-02", "2026-11-02")]}
