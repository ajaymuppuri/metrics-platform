"""Automatic refresh: a changed day of raw is rebuilt, layer by layer, for that day only.

Evaluated directly (no daemon, no dbt runs): materializations are reported to an
ephemeral Dagster instance and the automation conditions are evaluated after each
step, the way the automation sensor would.
"""

import importlib.util
from pathlib import Path

import pytest
from dagster import (
    AssetKey,
    AssetMaterialization,
    AssetSelection,
    DagsterInstance,
    DagsterRunStatus,
    DailyPartitionsDefinition,
    Definitions,
    asset,
    define_asset_job,
    evaluate_automation_conditions,
)

ROOT = Path(__file__).resolve().parent.parent
RAW = AssetKey(["raw", "invoice_lines"])
BASE = AssetKey(["base", "invoice_lines"])
EVENTS = AssetKey(["core_metrics", "revenue_events"])
CORE = AssetKey(["core_metrics", "daily_revenue"])
PRESENTATION = AssetKey(["presentation", "daily_revenue"])
SPINE = AssetKey(["core_metrics", "metricflow_time_spine"])
DAYS = ["2026-11-01", "2026-11-02", "2026-11-03", "2026-11-04", "2026-11-05"]
SUBSCRIPTION_DAYS = AssetKey(["core_metrics", "subscription_days"])


CLICKHOUSE_EVENTS = AssetKey(["clickhouse", "core_metrics", "revenue_events"])
CLICKHOUSE = AssetKey(["clickhouse", "core_metrics", "daily_revenue"])


def load_definitions(monkeypatch, clickhouse: bool):
    if clickhouse:
        monkeypatch.setenv("CLICKHOUSE_ENABLED", "1")
    else:
        monkeypatch.delenv("CLICKHOUSE_ENABLED", raising=False)
    spec = importlib.util.spec_from_file_location(
        "definitions", ROOT / "packages" / "orchestration" / "definitions.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def lake_state(tmp_path, monkeypatch):
    """Definitions plus an instance where every table is built for the starting days."""
    monkeypatch.setenv("METRICS_DATA_DIR", str(tmp_path))
    module = load_definitions(monkeypatch, clickhouse=False)
    with DagsterInstance.ephemeral() as instance:
        build_everything(module.defs, instance)
        result = evaluate_automation_conditions(module.defs, instance)
        assert result.total_requested == 0, "a fully built lake should need nothing"
        yield module.defs, instance, result.cursor


def build_everything(defs, instance):
    """Every asset of the graph materialized: every day of the daily ones, once the whole ones."""
    graph = defs.get_repository_def().asset_graph
    for key in graph.get_all_asset_keys():
        if graph.get(key).partitions_def is None:
            materialized(instance, key)
        else:
            for day in DAYS:
                materialized(instance, key, day)


def materialized(instance, key, day=None):
    instance.report_runless_asset_event(AssetMaterialization(asset_key=key, partition=day))


def requested(result) -> dict[str, set[str]]:
    keys = [RAW, BASE, EVENTS, CORE, PRESENTATION, SPINE, CLICKHOUSE_EVENTS, CLICKHOUSE]
    return {
        "/".join(k.path): set(result.get_requested_partitions(k) or [])
        for k in keys
        if result.get_num_requested(k)
    }


# What a changed day of raw.invoice_lines rebuilds. The other base tables are not asked for it.
CHAIN = [
    "base/invoice_lines",
    "core_metrics/revenue_events",
    "core_metrics/daily_revenue",
    "presentation/daily_revenue",
]


def test_a_changed_raw_day_rebuilds_that_day_in_every_layer_in_one_go(lake_state):
    """Eager counts "upstream will be rebuilt in this same run" as changed, so one
    evaluation requests the whole chain for the day, and Dagster runs it as one run."""
    defs, instance, cursor = lake_state

    materialized(instance, RAW, "2026-11-03")  # e.g. the landing sensor reloaded this day
    result = evaluate_automation_conditions(defs, instance, cursor=cursor)
    assert requested(result) == {table: {"2026-11-03"} for table in CHAIN}
    assert result.total_requested == len(CHAIN)  # one day of each, no other base table

    for key in [BASE, EVENTS, CORE, PRESENTATION]:
        materialized(instance, key, "2026-11-03")  # the run finished
    result = evaluate_automation_conditions(defs, instance, cursor=result.cursor)
    assert result.total_requested == 0  # done: nothing else to rebuild


def test_several_days_from_one_drop_are_rebuilt_together(lake_state):
    """A drop touches a new day and earlier (late) days: all of them, and only them."""
    defs, instance, cursor = lake_state
    days = {"2026-11-02", "2026-11-04", "2026-11-06"}
    # The new day 11-06 has no rows in any table yet: a drop writes every daily raw table.
    for table in [
        "fx_rates",
        "invoice_lines",
        "purchases",
        "payments",
        "refunds",
        "credits",
        "chargebacks",
        "product_events",
    ]:
        for day in days:
            materialized(instance, AssetKey(["raw", table]), day)
    result = evaluate_automation_conditions(defs, instance, cursor=cursor)
    assert requested(result) == {table: days for table in CHAIN}


def test_old_days_are_refreshed_not_just_today(lake_state):
    """Dagster's plain eager() only acts on the latest partition; ours must not."""
    defs, instance, cursor = lake_state
    materialized(instance, RAW, "2026-11-01")  # the very first partition, weeks before today
    result = evaluate_automation_conditions(defs, instance, cursor=cursor)
    assert requested(result) == {table: {"2026-11-01"} for table in CHAIN}


def test_a_change_in_the_middle_only_rebuilds_downstream(lake_state):
    """Re-materializing core_metrics for a day rebuilds what reads it, not what it reads."""
    defs, instance, cursor = lake_state
    materialized(instance, CORE, "2026-11-04")
    result = evaluate_automation_conditions(defs, instance, cursor=cursor)
    assert requested(result) == {"presentation/daily_revenue": {"2026-11-04"}}

    materialized(instance, EVENTS, "2026-11-02")  # the table the rollup reads
    result = evaluate_automation_conditions(defs, instance, cursor=result.cursor)
    assert requested(result) == {
        "core_metrics/daily_revenue": {"2026-11-02"},
        "presentation/daily_revenue": {"2026-11-02"},
    }


def test_raw_has_no_automation_and_dbt_tables_have_one_by_kind(lake_state):
    defs, _, _ = lake_state
    graph = defs.get_repository_def().asset_graph
    assert graph.get(RAW).automation_condition is None  # loaded by the landing sensor
    for key in [BASE, EVENTS, CORE, PRESENTATION]:
        assert graph.get(key).automation_condition.get_label() == "eager_any_day"
    for table in ["organizations", "countries", "plans", "accounts", "subscriptions"]:
        condition = graph.get(AssetKey(["base", table])).automation_condition
        assert condition.get_label() == "any_dep_updated", table  # whole tables
    for table in [
        "fx_rates",
        "invoice_lines",
        "purchases",
        "payments",
        "refunds",
        "credits",
        "chargebacks",
        "product_events",
    ]:
        condition = graph.get(AssetKey(["base", table])).automation_condition
        assert condition.get_label() == "eager_any_day", table
    assert graph.get(AssetKey(["base", "chargebacks"])).automation_condition.get_label() == (
        "eager_any_day"
    )


def test_a_new_account_rebuilds_base_accounts_and_no_day_of_any_daily_table(lake_state):
    """A drop of day D with a new account: raw.accounts for D is reloaded. The whole table
    base.accounts is refreshed, and subscription_days, a whole table that reads it; the daily tables are not asked for any day because of it."""
    defs, instance, _ = lake_state
    raw_accounts = AssetKey(["raw", "accounts"])
    base_accounts = AssetKey(["base", "accounts"])
    for day in DAYS:
        materialized(instance, raw_accounts, day)
    materialized(instance, base_accounts)
    result = evaluate_automation_conditions(defs, instance)  # a fully built lake
    assert result.total_requested == 0

    materialized(instance, raw_accounts, "2026-11-04")
    result = evaluate_automation_conditions(defs, instance, cursor=result.cursor)
    assert result.total_requested == 2
    assert result.get_num_requested(base_accounts) == 1  # one table, not one per day
    assert result.get_num_requested(SUBSCRIPTION_DAYS) == 1

    materialized(instance, base_accounts)  # the rebuild finished
    materialized(instance, SUBSCRIPTION_DAYS)
    result = evaluate_automation_conditions(defs, instance, cursor=result.cursor)
    assert result.total_requested == 0  # and nothing else follows


def test_a_whole_table_is_rebuilt_when_its_raw_source_changes(lake_state):
    defs, instance, cursor = lake_state
    raw_plans, base_plans = AssetKey(["raw", "plans"]), AssetKey(["base", "plans"])
    materialized(instance, raw_plans)  # the landing sensor reloaded the whole table
    result = evaluate_automation_conditions(defs, instance, cursor=cursor)
    assert result.total_requested == 2
    assert result.get_num_requested(base_plans) == 1
    assert result.get_num_requested(SUBSCRIPTION_DAYS) == 1  # reads base.plans


def test_a_new_day_of_rates_rebuilds_the_subscription_days(lake_state):
    """base.fx_rates has every day of the lake, so its new day adds that day's rows."""
    defs, instance, cursor = lake_state
    materialized(instance, AssetKey(["base", "fx_rates"]), "2026-11-04")
    result = evaluate_automation_conditions(defs, instance, cursor=cursor)
    assert result.get_num_requested(SUBSCRIPTION_DAYS) == 1


# -- Daily tables downstream of a whole table (a synthetic graph) --------------------
# The rule behind core_metrics.revenue_events (daily, reads whole tables too), tested on
# a small graph of the same shape: raw days -> whole table -> daily table (also reading raw days).


@pytest.fixture
def shaped_graph(monkeypatch):
    module = load_definitions(monkeypatch, clickhouse=False)
    days = DailyPartitionsDefinition(start_date="2026-11-01", end_date="2026-11-06")

    @asset(key="raw_days", partitions_def=days)
    def raw_days(): ...

    @asset(key="whole", deps=["raw_days"], automation_condition=module.REFRESH_WHOLE_TABLE)
    def whole(): ...

    @asset(
        key="daily",
        deps=["raw_days", "whole"],
        partitions_def=days,
        automation_condition=module.refresh_changed_days(AssetSelection.assets("whole")),
    )
    def daily(): ...

    defs = Definitions(assets=[raw_days, whole, daily])
    with DagsterInstance.ephemeral() as instance:
        for day in DAYS:
            materialized(instance, AssetKey("raw_days"), day)
            materialized(instance, AssetKey("daily"), day)
        materialized(instance, AssetKey("whole"))
        result = evaluate_automation_conditions(defs, instance)
        assert result.total_requested == 0
        yield defs, instance, result.cursor


def test_a_changed_whole_table_does_not_rebuild_every_day(shaped_graph):
    defs, instance, cursor = shaped_graph
    materialized(instance, AssetKey("whole"))
    result = evaluate_automation_conditions(defs, instance, cursor=cursor)
    assert result.total_requested == 0


def test_a_day_waits_for_a_whole_table_that_changes_with_it(shaped_graph):
    """Day D has new accounts and new rows: the whole table is rebuilt first, then day D."""
    defs, instance, cursor = shaped_graph
    whole, daily = AssetKey("whole"), AssetKey("daily")
    materialized(instance, AssetKey("raw_days"), "2026-11-03")

    result = evaluate_automation_conditions(defs, instance, cursor=cursor)
    assert result.get_num_requested(whole) == 1
    assert result.get_num_requested(daily) == 0  # waits: the whole table is being rebuilt

    materialized(instance, whole)  # the whole table finished
    result = evaluate_automation_conditions(defs, instance, cursor=result.cursor)
    assert set(result.get_requested_partitions(daily)) == {"2026-11-03"}
    assert result.get_num_requested(whole) == 0


def test_a_day_waits_while_the_whole_tables_own_raw_source_is_loading(monkeypatch):
    """The landing sensor starts raw days and the raw whole table as separate runs. If day D's
    raw is loaded and the whole table's raw is still running (or queued for the lake_writer
    pool), day D must not run yet: it would read the whole table before it is rebuilt.

    Dagster counts any run that isn't finished as in progress (queued ones too: their planned
    events exist from creation), but a queued run can't be built without a code location, so
    the test uses a started one."""
    module = load_definitions(monkeypatch, clickhouse=False)
    days = DailyPartitionsDefinition(start_date="2026-11-01", end_date="2026-11-06")

    @asset(key="raw_days", partitions_def=days)
    def raw_days(): ...

    @asset(key="raw_whole")
    def raw_whole(): ...

    @asset(key="whole", deps=["raw_whole"], automation_condition=module.REFRESH_WHOLE_TABLE)
    def whole(): ...

    @asset(
        key="daily",
        deps=["raw_days", "whole"],
        partitions_def=days,
        automation_condition=module.refresh_changed_days(AssetSelection.assets("whole")),
    )
    def daily(): ...

    load_whole = define_asset_job("load_whole", selection="raw_whole")
    defs = Definitions(assets=[raw_days, raw_whole, whole, daily], jobs=[load_whole])
    whole_key, daily_key, raw_whole_key = (
        AssetKey("whole"),
        AssetKey("daily"),
        AssetKey("raw_whole"),
    )
    with DagsterInstance.ephemeral() as instance:
        for day in DAYS:
            materialized(instance, AssetKey("raw_days"), day)
            materialized(instance, daily_key, day)
        materialized(instance, raw_whole_key)
        materialized(instance, whole_key)
        result = evaluate_automation_conditions(defs, instance)
        assert result.total_requested == 0

        # raw/whole is loading; meanwhile day D's raw finished
        run = instance.create_run_for_job(
            defs.resolve_job_def("load_whole"),
            asset_selection=frozenset({raw_whole_key}),
            status=DagsterRunStatus.STARTED,
        )
        materialized(instance, AssetKey("raw_days"), "2026-11-03")
        result = evaluate_automation_conditions(defs, instance, cursor=result.cursor)
        assert result.get_num_requested(daily_key) == 0  # waits for the whole table's raw

        # the load finished: the whole table is rebuilt first, then the day
        materialized(instance, raw_whole_key)
        instance.report_run_canceled(run)
        result = evaluate_automation_conditions(defs, instance, cursor=result.cursor)
        assert result.get_num_requested(whole_key) == 1
        assert result.get_num_requested(daily_key) == 0

        materialized(instance, whole_key)
        result = evaluate_automation_conditions(defs, instance, cursor=result.cursor)
        assert set(result.get_requested_partitions(daily_key)) == {"2026-11-03"}


def test_a_day_waits_until_every_raw_table_that_changed_on_it_is_loaded(monkeypatch):
    """A late refund and a late credit for one day load in two runs. core_metrics must not be
    built from the first one while the second is loading: raw would be ahead of it, and
    net_revenue_matches_raw would fail (ADR-0012)."""
    module = load_definitions(monkeypatch, clickhouse=False)
    days = DailyPartitionsDefinition(start_date="2026-11-01", end_date="2026-11-06")
    refresh = module.refresh_changed_days(AssetSelection.assets())

    def daily(name, *deps, condition=refresh):
        @asset(key=name, deps=deps, partitions_def=days, automation_condition=condition)
        def table(): ...

        return table

    tables = [
        daily("raw_refunds", condition=None),
        daily("raw_credits", condition=None),
        daily("refunds", "raw_refunds"),
        daily("credits", "raw_credits"),
        daily("events", "refunds", "credits"),
    ]
    load = define_asset_job("load_credits", selection="raw_credits", partitions_def=days)
    defs = Definitions(assets=tables, jobs=[load])
    keys = [table.key for table in tables]

    def asked(result) -> set[str]:
        return {key.to_user_string() for key in keys if result.get_num_requested(key)}

    with DagsterInstance.ephemeral() as instance:
        for key in keys:
            for day in DAYS:
                materialized(instance, key, day)
        result = evaluate_automation_conditions(defs, instance)
        assert result.total_requested == 0

        # the refund is loaded, the credit is loading
        run = instance.create_run_for_job(
            defs.resolve_job_def("load_credits"),
            asset_selection=frozenset({AssetKey("raw_credits")}),
            status=DagsterRunStatus.STARTED,
            tags={"dagster/partition": "2026-11-03"},
        )
        materialized(instance, AssetKey("raw_refunds"), "2026-11-03")
        result = evaluate_automation_conditions(defs, instance, cursor=result.cursor)
        assert asked(result) == {"refunds"}
        materialized(instance, AssetKey("refunds"), "2026-11-03")

        # the credit is loaded too: the day is built once, from both
        materialized(instance, AssetKey("raw_credits"), "2026-11-03")
        instance.report_run_canceled(run)
        result = evaluate_automation_conditions(defs, instance, cursor=result.cursor)
        assert asked(result) == {"credits", "events"}


def test_automation_sensor_is_on_by_default(lake_state):
    defs, _, _ = lake_state
    sensors = {s.name: s for s in defs.get_repository_def().sensor_defs}
    assert sensors["automation"].default_status.value == "RUNNING"
    assert (
        sensors["automation"].minimum_interval_seconds
        == sensors["landing_sensor"].minimum_interval_seconds
    )


# -- ClickHouse copy (CLICKHOUSE_ENABLED=1) ---------------------------------------


@pytest.fixture
def clickhouse_state(tmp_path, monkeypatch):
    """With the ClickHouse assets: every layer built, ClickHouse not yet copied."""
    monkeypatch.setenv("METRICS_DATA_DIR", str(tmp_path))
    module = load_definitions(monkeypatch, clickhouse=True)
    with DagsterInstance.ephemeral() as instance:
        build_everything(module.defs, instance)
        yield module.defs, instance


def test_days_built_before_the_clickhouse_asset_existed_are_not_copied_by_themselves(
    clickhouse_state,
):
    """Adding the asset to a lake that's already built doesn't copy the old days:
    nothing upstream changed. The first load is `make ch-load` (or a backfill in the UI)."""
    defs, instance = clickhouse_state
    result = evaluate_automation_conditions(defs, instance)
    assert requested(result) == {}


def test_a_changed_raw_day_reaches_clickhouse_in_the_same_go(clickhouse_state):
    defs, instance = clickhouse_state
    for day in DAYS:  # e.g. after make ch-load
        materialized(instance, CLICKHOUSE_EVENTS, day)
        materialized(instance, CLICKHOUSE, day)
    result = evaluate_automation_conditions(defs, instance)
    assert result.total_requested == 0

    materialized(instance, RAW, "2026-11-03")  # the landing sensor reloaded this day
    result = evaluate_automation_conditions(defs, instance, cursor=result.cursor)
    assert requested(result) == {
        table: {"2026-11-03"}
        for table in [
            *CHAIN,
            "clickhouse/core_metrics/revenue_events",
            "clickhouse/core_metrics/daily_revenue",
        ]
    }


def test_only_a_new_core_metrics_day_is_copied(clickhouse_state):
    defs, instance = clickhouse_state
    for day in DAYS:
        materialized(instance, CLICKHOUSE_EVENTS, day)
        materialized(instance, CLICKHOUSE, day)
    result = evaluate_automation_conditions(defs, instance)

    materialized(instance, CORE, "2026-11-04")
    result = evaluate_automation_conditions(defs, instance, cursor=result.cursor)
    assert requested(result) == {
        "presentation/daily_revenue": {"2026-11-04"},
        "clickhouse/core_metrics/daily_revenue": {"2026-11-04"},  # not revenue_events: unchanged
    }
