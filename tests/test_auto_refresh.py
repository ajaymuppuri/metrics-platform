"""Automatic refresh: a changed day of raw is rebuilt, layer by layer, for that day only.

Evaluated directly (no daemon, no dbt runs): materializations are reported to an
ephemeral Dagster instance and the automation conditions are evaluated after each
step, the way the automation sensor would.
"""

import importlib.util
from pathlib import Path

import pytest
from dagster import AssetKey, AssetMaterialization, DagsterInstance, evaluate_automation_conditions

ROOT = Path(__file__).resolve().parent.parent
RAW = AssetKey(["raw", "spike_events"])
BASE = AssetKey(["base", "spike_events"])
CORE = AssetKey(["core_metrics", "spike_daily_revenue"])
PRESENTATION = AssetKey(["presentation", "spike_daily_revenue"])
SPINE = AssetKey(["core_metrics", "metricflow_time_spine"])
DAYS = ["2026-11-01", "2026-11-02", "2026-11-03", "2026-11-04", "2026-11-05"]


@pytest.fixture
def lake_state(tmp_path, monkeypatch):
    """Definitions plus an instance where every layer is built for the starting days."""
    monkeypatch.setenv("METRICS_DATA_DIR", str(tmp_path))
    spec = importlib.util.spec_from_file_location(
        "definitions", ROOT / "packages" / "orchestration" / "definitions.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    with DagsterInstance.ephemeral() as instance:
        for key in [RAW, BASE, CORE, PRESENTATION]:
            for day in DAYS:
                materialized(instance, key, day)
        materialized(instance, SPINE)
        result = evaluate_automation_conditions(module.defs, instance)
        assert result.total_requested == 0, "a fully built lake should need nothing"
        yield module.defs, instance, result.cursor


def materialized(instance, key, day=None):
    instance.report_runless_asset_event(AssetMaterialization(asset_key=key, partition=day))


def requested(result) -> dict[str, set[str]]:
    keys = [RAW, BASE, CORE, PRESENTATION, SPINE]
    return {
        "/".join(k.path): set(result.get_requested_partitions(k) or [])
        for k in keys
        if result.get_num_requested(k)
    }


CHAIN = [
    "base/spike_events",
    "core_metrics/spike_daily_revenue",
    "presentation/spike_daily_revenue",
]


def test_a_changed_raw_day_rebuilds_that_day_in_every_layer_in_one_go(lake_state):
    """Eager counts "upstream will be rebuilt in this same run" as changed, so one
    evaluation requests the whole chain for the day, and Dagster runs it as one run."""
    defs, instance, cursor = lake_state

    materialized(instance, RAW, "2026-11-03")  # e.g. the landing sensor reloaded this day
    result = evaluate_automation_conditions(defs, instance, cursor=cursor)
    assert requested(result) == {table: {"2026-11-03"} for table in CHAIN}

    for key in [BASE, CORE, PRESENTATION]:
        materialized(instance, key, "2026-11-03")  # the run finished
    result = evaluate_automation_conditions(defs, instance, cursor=result.cursor)
    assert result.total_requested == 0  # done: nothing else to rebuild


def test_several_days_from_one_drop_are_rebuilt_together(lake_state):
    """A drop touches a new day and earlier (late) days: all of them, and only them."""
    defs, instance, cursor = lake_state
    days = {"2026-11-02", "2026-11-04", "2026-11-06"}
    for day in days:
        materialized(instance, RAW, day)
    result = evaluate_automation_conditions(defs, instance, cursor=cursor)
    assert requested(result) == {table: days for table in CHAIN}


def test_old_days_are_refreshed_not_just_today(lake_state):
    """Dagster's plain eager() only acts on the latest partition; ours must not."""
    defs, instance, cursor = lake_state
    materialized(instance, RAW, "2026-11-01")  # the very first partition, weeks before today
    result = evaluate_automation_conditions(defs, instance, cursor=cursor)
    assert requested(result) == {table: {"2026-11-01"} for table in CHAIN}


def test_a_change_in_the_middle_only_rebuilds_downstream(lake_state):
    """Re-materializing core_metrics for a day rebuilds presentation, not base."""
    defs, instance, cursor = lake_state
    materialized(instance, CORE, "2026-11-04")
    result = evaluate_automation_conditions(defs, instance, cursor=cursor)
    assert requested(result) == {"presentation/spike_daily_revenue": {"2026-11-04"}}


def test_raw_and_the_time_spine_have_no_automation(lake_state):
    defs, _, _ = lake_state
    graph = defs.get_repository_def().asset_graph
    assert graph.get(RAW).automation_condition is None  # loaded by the landing sensor
    assert graph.get(SPINE).automation_condition is None  # rebuilt by hand
    for key in [BASE, CORE, PRESENTATION]:
        assert graph.get(key).automation_condition.get_label() == "eager_any_day"


def test_automation_sensor_is_on_by_default(lake_state):
    defs, _, _ = lake_state
    sensors = {s.name: s for s in defs.get_repository_def().sensor_defs}
    assert sensors["automation"].default_status.value == "RUNNING"
    assert (
        sensors["automation"].minimum_interval_seconds
        == sensors["landing_sensor"].minimum_interval_seconds
    )
