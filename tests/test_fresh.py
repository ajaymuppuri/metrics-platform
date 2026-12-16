"""make run FRESH=1: the wipe step (scripts/fresh.py) and the generator's default start."""

import importlib.util
import json
import os
import subprocess
import sys
from datetime import date, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("fresh", ROOT / "scripts" / "fresh.py")
fresh = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fresh)

GENERATOR = ROOT / "packages" / "generator" / "landing.py"


def touch(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("x")


def test_wipe_deletes_exactly_the_derived_data(tmp_path):
    data = tmp_path / "data"
    derived = [
        "landing/accounts/event_date=2026-11-01/batch-0001.csv",
        "lake/main/base/accounts/file.parquet",
        "catalog.sqlite",
        "catalog.sqlite-wal",
        "dagster_home/history/runs.db",
        "dagster_home/schedules/schedules.db",
        "dagster_home/.nux/nux.yaml",
        "dagster_home/storage/run/abc.db",
    ]
    kept = [
        "dagster_home/dagster.yaml",
        "clickhouse/.initialised",
        "clickhouse/data/part",
        "logs/dagster.log",
        "catalog.txt",  # not catalog.sqlite*
    ]
    for name in derived + kept:
        touch(data / name)
    venv = tmp_path / ".venv" / "bin" / "python"  # outside data/: never touched
    touch(venv)

    fresh.wipe(data)

    assert [n for n in derived if (data / n).exists()] == []
    assert [n for n in kept if not (data / n).exists()] == []
    assert (data / "dagster_home").is_dir() and venv.exists()


def test_wipe_on_an_empty_or_missing_data_folder(tmp_path):
    assert fresh.wipe(tmp_path / "nothing") == []
    (tmp_path / "data").mkdir()
    assert fresh.wipe(tmp_path / "data") == []


def test_last_full_month():
    # Mid-month: the month before. On the last day of a month: that month.
    assert fresh.last_full_month(date(2026, 12, 16)) == (date(2026, 11, 1), date(2026, 11, 30))
    assert fresh.last_full_month(date(2026, 11, 30)) == (date(2026, 11, 1), date(2026, 11, 30))
    assert fresh.last_full_month(date(2027, 1, 1)) == (date(2026, 12, 1), date(2026, 12, 31))


def test_generate_starts_on_lake_start_date_unless_days_is_given(tmp_path):
    def generate(name: str, *args: str) -> dict:
        subprocess.run(
            [sys.executable, str(GENERATOR), "generate", "--accounts", "20", *args],
            env={"METRICS_DATA_DIR": str(tmp_path / name), "PATH": ""},
            check=True,
            capture_output=True,
        )
        return json.loads((tmp_path / name / "landing" / "saas_config.json").read_text())

    # lake_start_date in dbt/dbt_project.yml is 2026-11-01: 2026-11-01 .. 2026-11-10 is 10 days.
    default = generate("default", "--as-of", "2026-11-10")
    assert (default["start"], default["days"]) == ("2026-11-01", 10)
    # An explicit --days wins: 3 days ending 2026-11-10 start on 2026-11-08.
    short = generate("short", "--as-of", "2026-11-10", "--days", "3")
    assert (short["start"], short["days"]) == ("2026-11-08", 3)


def test_summary_without_generated_data_exits_with_a_message(tmp_path):
    for data in (tmp_path / "missing", tmp_path / "empty"):
        (tmp_path / "empty" / "landing").mkdir(parents=True, exist_ok=True)
        done = subprocess.run(
            [sys.executable, str(ROOT / "scripts" / "fresh.py"), "summary"],
            env={"METRICS_DATA_DIR": str(data), "PATH": ""},
            capture_output=True,
            text=True,
            check=False,
        )
        assert done.returncode == 1 and "No generated data" in done.stderr
        assert "Traceback" not in done.stderr


# --- record-build: a lake built outside Dagster must not block the automation -------------

DAY = "2026-11-02"  # the fixture's refunds land on this day


def requested(defs, result) -> dict[str, list[str]]:
    return {
        "/".join(key.path): sorted(result.get_requested_partitions(key))
        for key in defs.resolve_asset_graph().get_all_asset_keys()
        if result.get_num_requested(key)
    }


def automation_after_a_late_refund(tmp_path, monkeypatch, record: bool) -> dict[str, list[str]]:
    """Requests once raw/refunds of DAY is reloaded, on an instance that
    starts empty (as after the wipe), with or without the build recorded first."""
    from dagster import (
        AssetKey,
        AssetMaterialization,
        DagsterInstance,
        evaluate_automation_conditions,
    )

    monkeypatch.setenv("METRICS_DATA_DIR", str(tmp_path))
    env = {**os.environ, "METRICS_DATA_DIR": str(tmp_path)}
    subprocess.run([sys.executable, str(GENERATOR), "fixture"], env=env, check=True)
    defs = fresh.load_definitions(clickhouse=False)

    def materialize(instance, *path):
        instance.report_runless_asset_event(
            AssetMaterialization(asset_key=AssetKey(list(path)), partition=DAY)
        )

    with DagsterInstance.ephemeral() as instance:
        if record:
            assert fresh.record_build(defs, instance) > 0
        cursor = evaluate_automation_conditions(defs, instance).cursor
        materialize(instance, "raw", "refunds")
        result = evaluate_automation_conditions(defs, instance, cursor=cursor)
        return requested(defs, result)


def test_after_recording_the_build_a_late_day_reaches_core_metrics(tmp_path, monkeypatch):
    got = automation_after_a_late_refund(tmp_path, monkeypatch, record=True)
    # The whole chain below raw/refunds, for that day only (one run, layer by layer).
    assert got == {
        "base/refunds": [DAY],
        "core_metrics/revenue_events": [DAY],
        "core_metrics/daily_revenue": [DAY],
        "presentation/daily_revenue": [DAY],
    }


def test_without_recording_the_build_core_metrics_stays_blocked(tmp_path, monkeypatch):
    # The bug record-build fixes: base tables the build made are "missing" to Dagster.
    got = automation_after_a_late_refund(tmp_path, monkeypatch, record=False)
    assert "core_metrics/revenue_events" not in got and "core_metrics/daily_revenue" not in got


def test_record_build_splits_the_clickhouse_copies_from_the_rest(tmp_path, monkeypatch):
    from dagster import DagsterInstance

    monkeypatch.setenv("METRICS_DATA_DIR", str(tmp_path))
    subprocess.run(
        [sys.executable, str(GENERATOR), "fixture"],
        env={**os.environ, "METRICS_DATA_DIR": str(tmp_path)},
        check=True,
    )
    defs = fresh.load_definitions(clickhouse=True)
    with DagsterInstance.ephemeral() as instance:
        fresh.record_build(defs, instance, clickhouse=False)
        assert not [k for k in instance.get_asset_keys() if k.path[0] == "clickhouse"]
        # The fixture lands 2026-11-01 .. 2026-11-03: three days for each daily copy.
        daily = [
            k for k in defs.resolve_asset_graph().get_all_asset_keys() if k.path[0] == "clickhouse"
        ]
        assert fresh.record_build(defs, instance, clickhouse=True) == 3 * len(daily) > 0


# --- a dropped day where a sparse table has no rows still reaches core_metrics -------------


def test_a_dropped_day_without_refunds_credits_or_chargebacks_still_reaches_core_metrics(
    tmp_path, monkeypatch
):
    from dagster import (
        AssetKey,
        AssetMaterialization,
        DagsterInstance,
        build_sensor_context,
        evaluate_automation_conditions,
    )

    monkeypatch.setenv("METRICS_DATA_DIR", str(tmp_path))
    env = {**os.environ, "METRICS_DATA_DIR": str(tmp_path)}

    def landing(*args: str) -> None:
        subprocess.run([sys.executable, str(GENERATOR), *args], env=env, check=True)

    # 20 accounts, 14 days to 2026-11-14 (seed 42); the drop adds 2026-11-15.
    landing("generate", "--accounts", "20", "--days", "14", "--as-of", "2026-11-14")
    defs = fresh.load_definitions(clickhouse=False)
    sensor = defs.get_sensor_def("landing_sensor")
    new_day = "2026-11-15"

    def report(instance, key, day):
        instance.report_runless_asset_event(AssetMaterialization(asset_key=key, partition=day))

    with DagsterInstance.ephemeral() as instance:
        assert fresh.record_build(defs, instance) > 0  # what make run does after the build
        cursor = sensor(build_sensor_context(instance=instance)).cursor
        auto = evaluate_automation_conditions(defs, instance)
        assert auto.total_requested == 0, "a fully built lake needs nothing"

        landing("drop")
        # Hand-checked: on this data the new day has no chargebacks and no credits (the drop
        # still writes a header-only batch for them: one line, the header).
        for table in ("chargebacks", "credits"):
            day_file = tmp_path / "landing" / table / f"event_date={new_day}" / "batch-0002.csv"
            assert len(day_file.read_text().splitlines()) == 1, table

        # The landing sensor's requests, run: raw/<table> of the new day is loaded (empty or not).
        result = sensor(build_sensor_context(instance=instance, cursor=cursor))
        for request in result.run_requests:
            table = request.asset_selection[0].path[1]
            first = date.fromisoformat(request.tags["dagster/asset_partition_range_start"])
            last = date.fromisoformat(request.tags["dagster/asset_partition_range_end"])
            for n in range((last - first).days + 1):
                report(instance, AssetKey(["raw", table]), str(first + timedelta(days=n)))

        # The automation then rebuilds, layer by layer, until nothing is left to do.
        requested = set()
        for _ in range(10):
            auto = evaluate_automation_conditions(defs, instance, cursor=auto.cursor)
            if not auto.total_requested:
                break
            for key in defs.resolve_asset_graph().get_all_asset_keys():
                for day in auto.get_requested_partitions(key):
                    requested.add(("/".join(key.path), day))
                    report(instance, key, day)

    for asset in ("core_metrics/revenue_events", "core_metrics/daily_revenue"):
        assert (asset, new_day) in requested
    assert ("presentation/daily_revenue", new_day) in requested
