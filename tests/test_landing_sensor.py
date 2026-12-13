"""The landing sensor: which days of raw/spike_events it reloads, and when.

Evaluated directly (no daemon, no waiting): each tick compares the landing files per
day with the previous tick's cursor and requests a raw load for every changed day.
"""

import importlib.util
import os
import subprocess
import sys
from pathlib import Path

import pytest
from dagster import AssetKey, DagsterInstance, build_sensor_context

ROOT = Path(__file__).resolve().parent.parent
GENERATOR = ROOT / "packages" / "generator" / "landing.py"
RAW = AssetKey(["raw", "spike_events"])
STARTING_DAYS = ["2026-11-01", "2026-11-02", "2026-11-03", "2026-11-04", "2026-11-05"]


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
    """One sensor evaluation: (days requested, run keys, new cursor)."""
    result = module.landing_sensor(build_sensor_context(instance=instance, cursor=cursor))
    for request in result.run_requests:
        assert request.asset_selection == [RAW]
    days = sorted(r.partition_key for r in result.run_requests)
    keys = {r.partition_key: r.run_key for r in result.run_requests}
    return days, keys, result.cursor


def test_first_tick_loads_every_landed_day_then_nothing(sensor_env):
    module, instance, data = sensor_env
    generator(data, "init")
    days, _, cursor = tick(module, instance, None)
    assert days == STARTING_DAYS

    days, _, cursor = tick(module, instance, cursor)
    assert days == []  # nothing changed since the last tick


def test_a_drop_reloads_exactly_the_days_it_touched(sensor_env):
    module, instance, data = sensor_env
    generator(data, "init")
    _, _, cursor = tick(module, instance, None)

    generator(data, "drop")  # new day 2026-11-06 + late rows for 2026-11-02 and 2026-11-04
    touched = sorted(
        p.parent.name.split("=")[1] for p in data.glob("landing/spike_events/*/batch-0004.csv")
    )
    days, _, _ = tick(module, instance, cursor)
    assert days == touched
    assert "2026-11-06" in days


def test_undrop_reloads_the_same_days_with_new_run_keys(sensor_env):
    """After undrop a day returns to an earlier state; the run key must still be new."""
    module, instance, data = sensor_env
    generator(data, "init")
    _, first_keys, cursor = tick(module, instance, None)

    generator(data, "drop")
    dropped_days, _, cursor = tick(module, instance, cursor)

    generator(data, "undrop")
    days, keys, _ = tick(module, instance, cursor)
    assert days == dropped_days  # 2026-11-06 included: it's emptied
    for day in days:
        assert keys[day] != first_keys.get(day), (
            "same run key as an earlier run: Dagster would skip it"
        )


def test_files_being_written_are_ignored(sensor_env):
    module, instance, data = sensor_env
    generator(data, "init")
    _, _, cursor = tick(module, instance, None)

    tmp = data / "landing" / "spike_events" / "event_date=2026-11-06" / ".batch-0004.csv.tmp"
    tmp.parent.mkdir(parents=True)
    tmp.write_text("event_id,event_date,plan_tier,amount_eur,_batch\n")
    days, _, _ = tick(module, instance, cursor)
    assert days == []


def test_interval_comes_from_sensor_interval(monkeypatch, tmp_path):
    monkeypatch.setenv("METRICS_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("SENSOR_INTERVAL", "1")
    spec = importlib.util.spec_from_file_location(
        "definitions_fast", ROOT / "packages" / "orchestration" / "definitions.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert module.landing_sensor.minimum_interval_seconds == 1
