"""Dagster: dbt seeds and models as assets, with layer lineage and daily partitions.

Checks that the asset graph mirrors the lake (layer/table keys, groups, lineage,
partitions, the one-writer pool, dbt tests as checks), and that materializing one
day builds only that day while a range builds every day in one run.
"""

import importlib.util
import os
from pathlib import Path

import duckdb
import pytest
from dagster import AssetKey, DagsterInstance, materialize
from test_dbt_ducklake import EXPECTED_DAILY_TOTALS, write_landing_and_load_raw

ROOT = Path(__file__).resolve().parent.parent
RAW = AssetKey(["raw", "spike_events"])
DAILY_TABLES = [
    AssetKey(["base", "spike_events"]),
    AssetKey(["core_metrics", "spike_daily_revenue"]),
    AssetKey(["presentation", "spike_daily_revenue"]),
]


@pytest.fixture(scope="module")
def defs_module():
    spec = importlib.util.spec_from_file_location(
        "definitions", ROOT / "packages" / "orchestration" / "definitions.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def key(path: str) -> AssetKey:
    return AssetKey(path.split("/"))


def test_assets_mirror_the_lake_layers(defs_module):
    graph = defs_module.defs.get_repository_def().asset_graph
    expected = {
        # asset: (group, partitioned, upstream)
        "raw/spike_events": ("raw", True, set()),
        "base/spike_events": ("base", True, {"raw/spike_events"}),
        "core_metrics/metricflow_time_spine": ("core_metrics", False, set()),
        "core_metrics/spike_daily_revenue": ("core_metrics", True, {"base/spike_events"}),
        "presentation/spike_daily_revenue": (
            "presentation",
            True,
            {"core_metrics/spike_daily_revenue"},
        ),
    }
    assert {"/".join(k.path) for k in graph.get_all_asset_keys()} == set(expected)
    for path, (group, partitioned, upstream) in expected.items():
        node = graph.get(key(path))
        assert node.group_name == group, path
        assert (node.partitions_def is not None) == partitioned, path
        assert {"/".join(p.path) for p in node.parent_keys} == upstream, path
        assert node.pools == {"lake_writer"}, path


def test_partitions_start_at_lake_start_date(defs_module):
    assert defs_module.daily_partitions.get_first_partition_key() == "2026-11-01"


def test_dbt_tests_are_asset_checks(defs_module):
    checks = defs_module.defs.get_repository_def().asset_graph.asset_check_keys
    per_asset = {}
    for check in checks:
        per_asset.setdefault("/".join(check.asset_key.path), set()).add(check.name)
    assert {asset: len(names) for asset, names in per_asset.items()} == {
        "base/spike_events": 4,  # unique + not_null event_id, not_null event_date, accepted_values
        "core_metrics/spike_daily_revenue": 2,  # not_null event_date, accepted_values
        "presentation/spike_daily_revenue": 2,  # unique + not_null event_date
    }


def presentation_totals(data_dir: Path) -> dict[str, str]:
    with duckdb.connect() as con:
        con.sql(f"ATTACH 'ducklake:sqlite:{data_dir}/catalog.sqlite' AS lake (READ_ONLY)")
        rows = con.sql(
            "SELECT event_date::varchar, total_eur FROM lake.presentation.spike_daily_revenue"
        ).fetchall()
    return dict(rows)


def test_materialize_one_day_then_a_range(defs_module, tmp_path, monkeypatch):
    monkeypatch.setenv("METRICS_DATA_DIR", str(tmp_path))
    d = defs_module
    assets = [d.raw_spike_events, d.dbt_daily_tables, d.dbt_whole_tables]
    with DagsterInstance.ephemeral() as instance:
        write_landing_and_load_raw(tmp_path)  # landing files for the starting history
        whole = materialize([d.dbt_whole_tables], resources=d.defs.resources, instance=instance)
        assert whole.success

        one_day = materialize(
            assets,
            selection=[RAW, *DAILY_TABLES],
            resources=d.defs.resources,
            instance=instance,
            partition_key="2026-11-03",
        )
        assert one_day.success
        checks = [
            e.event_specific_data
            for e in one_day.all_events
            if e.event_type_value == "ASSET_CHECK_EVALUATION"
        ]
        assert checks and all(c.passed for c in checks)
        assert presentation_totals(tmp_path) == {"2026-11-03": EXPECTED_DAILY_TOTALS["2026-11-03"]}

        a_range = materialize(
            assets,
            selection=[RAW, *DAILY_TABLES],
            resources=d.defs.resources,
            instance=instance,
            tags={
                "dagster/asset_partition_range_start": "2026-11-01",
                "dagster/asset_partition_range_end": "2026-11-05",
            },
        )
        assert a_range.success
        # Single-run backfill: the whole range is one dbt invocation (plus one raw load step).
        steps = [e.step_key for e in a_range.all_events if e.event_type_value == "STEP_START"]
        assert steps.count("dbt_daily_tables") == 1
        assert presentation_totals(tmp_path) == EXPECTED_DAILY_TOTALS

    assert os.environ["METRICS_DATA_DIR"] == str(tmp_path)
