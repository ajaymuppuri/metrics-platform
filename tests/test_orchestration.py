"""Dagster: dbt seeds and models as assets, with layer lineage and daily partitions.

Checks that the asset graph mirrors the lake (layer/table keys, groups, lineage,
partitions, the one-writer pool, dbt tests as checks), and that materializing one
day builds only that day while a range builds every day in one run.
"""

import importlib.util
import json
import os
from decimal import Decimal
from pathlib import Path

import duckdb
import pytest
from dagster import AssetKey, DagsterInstance, materialize
from lakes import EXPECTED_DAILY_NR, write_landing_and_load_raw

ROOT = Path(__file__).resolve().parent.parent
RAW = AssetKey(["raw", "invoice_lines"])
EXPECTED_RAW_TABLES = {  # raw_loader.RAW_TABLES, written out so a change to it is a deliberate edit
    "organizations": "full",
    "countries": "full",
    "plans": "full",
    "fx_rates": "daily",
    "accounts": "daily",
    "subscriptions": "daily",
    "invoice_lines": "daily",
    "purchases": "daily",
    "payments": "daily",
    "refunds": "daily",
    "credits": "daily",
    "chargebacks": "daily",
    "product_events": "daily",
    "product_changes": "daily",
    "exposures": "daily",  # landed by the exp-assignments app (ADR-0009)
    "conversions": "daily",
}
DAILY_TABLES = [
    *(
        AssetKey(["base", t])
        for t in [
            "fx_rates",
            "invoice_lines",
            "purchases",
            "payments",
            "refunds",
            "credits",
            "chargebacks",
        ]
    ),
    AssetKey(["base", "product_events"]),
    AssetKey(["core_metrics", "product_events"]),
    AssetKey(["core_metrics", "revenue_events"]),
    AssetKey(["core_metrics", "daily_revenue"]),
    AssetKey(["presentation", "daily_revenue"]),
]


def load_definitions(clickhouse: bool):
    """definitions.py, loaded with or without the ClickHouse assets (CLICKHOUSE_ENABLED)."""
    with pytest.MonkeyPatch.context() as mp:
        if clickhouse:
            mp.setenv("CLICKHOUSE_ENABLED", "1")
        else:
            mp.delenv("CLICKHOUSE_ENABLED", raising=False)
        spec = importlib.util.spec_from_file_location(
            "definitions", ROOT / "packages" / "orchestration" / "definitions.py"
        )
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def defs_module():
    return load_definitions(clickhouse=False)


@pytest.fixture(scope="module")
def clickhouse_defs():
    return load_definitions(clickhouse=True)


def key(path: str) -> AssetKey:
    return AssetKey(path.split("/"))


# The revenue tables in base: whole (latest state per id) and daily (microbatch).
BASE_WHOLE_TABLES = ["organizations", "countries", "plans", "accounts", "subscriptions"]
BASE_DAILY_TABLES = [
    "fx_rates", "invoice_lines", "purchases", "payments", "refunds", "credits", "chargebacks",
]  # fmt: skip
REVENUE_EVENT_INPUTS = BASE_WHOLE_TABLES + BASE_DAILY_TABLES


def test_assets_mirror_the_lake_layers(defs_module):
    graph = defs_module.defs.get_repository_def().asset_graph
    expected = {
        # asset: (group, partitioned, upstream)
        **{f"raw/{t}": ("raw", k == "daily", set()) for t, k in EXPECTED_RAW_TABLES.items()},
        **{f"base/{t}": ("base", False, {f"raw/{t}"}) for t in BASE_WHOLE_TABLES},
        **{f"base/{t}": ("base", True, {f"raw/{t}"}) for t in BASE_DAILY_TABLES},
        # the exp-assignments app's events (ADR-0009): daily, read by experiment_visitors
        "base/exposures": ("base", True, {"raw/exposures"}),
        "base/conversions": ("base", True, {"raw/conversions"}),
        "base/product_changes": ("base", False, {"raw/product_changes"}),
        "base/product_events": ("base", True, {"raw/product_events"}),
        "core_metrics/product_changes": (
            "core_metrics",
            False,
            {"base/product_changes", "base/organizations"},
        ),
        "core_metrics/product_events": (
            "core_metrics",
            True,
            {"base/product_events", *(f"base/{t}" for t in BASE_WHOLE_TABLES)},
        ),
        # a whole table: a subscription's latest state gives all its days (ADR-0015)
        "core_metrics/subscription_days": (
            "core_metrics",
            False,
            {"base/fx_rates", *(f"base/{t}" for t in BASE_WHOLE_TABLES)},
        ),
        "core_metrics/metricflow_time_spine": ("core_metrics", False, set()),
        "core_metrics/revenue_events": (
            "core_metrics",
            True,
            {f"base/{t}" for t in REVENUE_EVENT_INPUTS},
        ),
        "core_metrics/daily_revenue": ("core_metrics", True, {"core_metrics/revenue_events"}),
        # a whole table: first exposure and the 7-day window cross days (ADR-0009)
        "core_metrics/experiment_visitors": (
            "core_metrics",
            False,
            {"base/exposures", "base/conversions"},
        ),
        "presentation/daily_revenue": ("presentation", True, {"core_metrics/daily_revenue"}),
    }
    assert {"/".join(k.path) for k in graph.get_all_asset_keys()} == set(expected)
    for path, (group, partitioned, upstream) in expected.items():
        node = graph.get(key(path))
        assert node.group_name == group, path
        assert (node.partitions_def is not None) == partitioned, path
        assert {"/".join(p.path) for p in node.parent_keys} == upstream, path
        assert node.pools == {"lake_writer"}, path


def test_experiment_visitors_is_a_whole_table_refreshed_when_any_upstream_day_changes(
    defs_module,
):
    """ADR-0009: unpartitioned, so a changed day of base.exposures or base.conversions rebuilds
    it whole (REFRESH_WHOLE_TABLE, no missing-day check), not one day."""
    node = defs_module.defs.get_repository_def().asset_graph.get(
        key("core_metrics/experiment_visitors")
    )
    assert node.partitions_def is None
    assert node.automation_condition is defs_module.REFRESH_WHOLE_TABLE
    assert node.automation_condition.get_label() == "any_dep_updated"


def test_one_raw_asset_per_registry_entry(defs_module):
    """Daily tables are partitioned with single-run backfills, whole tables are not."""
    assert defs_module.raw_loader.RAW_TABLES == EXPECTED_RAW_TABLES
    graph = defs_module.defs.get_repository_def().asset_graph
    for table, kind in EXPECTED_RAW_TABLES.items():
        node = graph.get(AssetKey(["raw", table]))
        assert node.group_name == "raw"
        assert node.pools == {"lake_writer"}
        if kind == "daily":
            assert node.partitions_def == defs_module.daily_partitions, table
            assert node.backfill_policy.max_partitions_per_run is None, table  # single run
        else:
            assert node.partitions_def is None, table


def test_partitions_start_at_lake_start_date(defs_module):
    assert defs_module.daily_partitions.get_first_partition_key() == "2026-11-01"


def test_dbt_tests_are_asset_checks(defs_module):
    checks = defs_module.defs.get_repository_def().asset_graph.asset_check_keys
    per_asset = {}
    for check in checks:
        per_asset.setdefault("/".join(check.asset_key.path), set()).add(check.name)
    assert (
        {asset: len(names) for asset, names in per_asset.items()}
        == {
            # Counted from dbt/models/base/_base_revenue.yml, test by test:
            "base/organizations": 7,  # org_id 2, name, parent, country, currency 2
            "base/countries": 5,  # country_code 2, name, region 2
            "base/plans": 9,  # plan_id 2, tier 2, interval 2, currency 2, list_price
            "base/accounts": 10,  # id 2, org 2, country 2, company, method 2, created
            "base/subscriptions": 8,  # id 2, account 2, plan 2, started, changed
            "base/fx_rates": 5,  # event_date, currency 2, rate, (event_date, currency) unique
            "base/invoice_lines": 12,  # id 2, invoice, subscription 2, account 2, date, currency 2, 2 amounts
            "base/purchases": 8,  # id 2, account 2, date, currency 2, amount
            "base/payments": 15,  # id 2, account 2, date, type 2, source 3, method 2, currency 2, amount
            "base/refunds": 13,  # as payments without method
            "base/credits": 9,  # id 2, account 2, date, currency 2, amount, reason
            "base/chargebacks": 14,  # id, payment 2, account 2, 2 dates, status 2, currency 2, 2 amounts, (id, status)
            # Counted from dbt/models/base/_base_experiments.yml:
            "base/exposures": 8,  # event_id 2, event_time, event_date, experiment, variant, visitor, time on its day
            "base/conversions": 8,  # event_id 2, event_time, event_date, visitor, event_name 2, time on its day
            # Counted from dbt/models/core_metrics/_revenue.yml:
            "core_metrics/revenue_events": 23,  # event_id 2; event_date; event_type 2; 9 not_null
            # (account, parent, org, org name, country, region, payment method, amount, flag);
            # tier, interval, currency 2 each; eur_per_unit, amount_eur; net_revenue_matches_raw
            # event_date + 9 dimensions + 7 EUR measures not_null; net_revenue_matches_raw
            "core_metrics/daily_revenue": 18,
            # Counted from dbt/models/core_metrics/_experiment_visitors.yml: unique (experiment,
            # visitor); variant NULL iff excluded; converted_time set iff converted; not_null
            # experiment, visitor_id, excluded, first_exposure_time and _date, converted
            "core_metrics/experiment_visitors": 9,
            # Counted from dbt/models/base/_base_product.yml:
            "base/product_changes": 6,  # change_id 2, description, date, page 2
            "base/product_events": 11,  # event_id 2, account, date, time, type 2, page 2,
            # time on its day, element iff click
            # Counted from dbt/models/core_metrics/_product.yml: one not_null per column, id unique
            "core_metrics/product_changes": 7,
            "core_metrics/product_events": 13,
            # _subscriptions.yml: one not_null per column (13), unique (day, subscription)
            "core_metrics/subscription_days": 14,
            "presentation/daily_revenue": 5,  # unique (day, org); not_null event_date, org_id, org_name, NR
        }
    )


EXPERIMENT_VISITORS = AssetKey(["core_metrics", "experiment_visitors"])
SUBSCRIPTION_DAYS = AssetKey(["core_metrics", "subscription_days"])
CLICKHOUSE_COPY = AssetKey(["clickhouse", "core_metrics", "daily_revenue"])
COPIES = {
    AssetKey(["clickhouse", "core_metrics", "product_events"]),
    AssetKey(["clickhouse", "core_metrics", "revenue_events"]),
    CLICKHOUSE_COPY,
}


def test_clickhouse_assets_load_only_when_enabled(defs_module):
    graph = defs_module.defs.get_repository_def().asset_graph
    assert not [k for k in graph.get_all_asset_keys() if k.path[0] == "clickhouse"]


def test_each_daily_core_metrics_table_gets_a_clickhouse_copy(clickhouse_defs):
    graph = clickhouse_defs.defs.get_repository_def().asset_graph
    copies = {k for k in graph.get_all_asset_keys() if k.path[0] == "clickhouse"}
    # not the time spine or experiment_visitors: they aren't daily tables
    assert copies == COPIES

    node = graph.get(CLICKHOUSE_COPY)
    assert node.group_name == "clickhouse"
    assert {"/".join(p.path) for p in node.parent_keys} == {"core_metrics/daily_revenue"}
    assert node.partitions_def == clickhouse_defs.daily_partitions
    assert node.automation_condition.get_label() == "eager_any_day"
    assert node.pools == {"clickhouse_writer"}  # reads the lake, so not lake_writer

    checks = {c.name for c in graph.asset_check_keys if c.asset_key == CLICKHOUSE_COPY}
    assert checks == {"matches_lake"}


def test_every_copied_table_has_clickhouse_ddl(clickhouse_defs):
    import clickhouse_sink  # importable: definitions.py put its folder on sys.path

    manifest = json.loads(Path(clickhouse_defs.dbt_project.manifest_path).read_text())
    tables = clickhouse_sink.tables_from_manifest(manifest)
    assert tables == [
        "daily_revenue",
        "product_events",
        "revenue_events",
    ]  # not experiment_visitors: not daily
    for table in tables:
        assert clickhouse_sink.ddl_path(table).exists(), table


def presentation_totals(data_dir: Path) -> dict[str, Decimal]:
    with duckdb.connect() as con:
        con.sql(f"ATTACH 'ducklake:sqlite:{data_dir}/catalog.sqlite' AS lake (READ_ONLY)")
        rows = con.sql(
            "SELECT event_date::varchar, sum(net_revenue_eur) FROM lake.presentation.daily_revenue "
            "GROUP BY 1"
        ).fetchall()
    return dict(rows)


def test_materialize_one_day_then_a_range(defs_module, tmp_path, monkeypatch):
    monkeypatch.setenv("METRICS_DATA_DIR", str(tmp_path))
    d = defs_module
    assets = [*d.raw_assets, d.dbt_daily_tables, d.dbt_whole_tables]
    with DagsterInstance.ephemeral() as instance:
        write_landing_and_load_raw(tmp_path)  # landing files for the revenue fixture
        # The whole tables that read only whole tables or raw: experiment_visitors reads the
        # daily base.exposures and base.conversions, which this test never builds, and
        # subscription_days the daily base.fx_rates, which isn't built yet.
        whole = materialize(
            [d.dbt_whole_tables],
            selection=[
                k
                for k in d.dbt_whole_tables.keys
                if k not in (EXPERIMENT_VISITORS, SUBSCRIPTION_DAYS)
            ],
            resources=d.defs.resources,
            instance=instance,
        )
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
        assert presentation_totals(tmp_path) == {"2026-11-03": EXPECTED_DAILY_NR["2026-11-03"]}
        # The lake has the results too, and says which day was checked (ADR-0013).
        with duckdb.connect() as con:
            con.sql(f"ATTACH 'ducklake:sqlite:{tmp_path}/catalog.sqlite' AS lake (READ_ONLY)")
            assert con.sql(
                "SELECT table_name, status, from_day::varchar, before_day::varchar "
                "FROM lake.checks.test_results WHERE from_day IS NOT NULL ORDER BY 1"
            ).fetchall() == [
                (f"core_metrics.{table}", "pass", "2026-11-03", "2026-11-04")
                for table in ("daily_revenue", "revenue_events")
            ]

        a_range = materialize(
            assets,
            selection=[RAW, *DAILY_TABLES],
            resources=d.defs.resources,
            instance=instance,
            tags={
                "dagster/asset_partition_range_start": "2026-11-01",
                "dagster/asset_partition_range_end": "2026-11-03",
            },
        )
        assert a_range.success
        # Single-run backfill: the whole range is one dbt invocation (plus one raw load step).
        steps = [e.step_key for e in a_range.all_events if e.event_type_value == "STEP_START"]
        assert steps.count("dbt_daily_tables") == 1
        assert presentation_totals(tmp_path) == EXPECTED_DAILY_NR

    assert os.environ["METRICS_DATA_DIR"] == str(tmp_path)
