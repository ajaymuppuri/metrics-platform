"""MCP server: the tools Claude calls, through the MCP SDK client.

Most tests connect to the server in-process; one launches it over stdio the way Claude
does, which also proves nothing but the protocol is written to stdout.
"""

from __future__ import annotations

import json
import os
import sys
from decimal import Decimal
from pathlib import Path
from typing import Any

import anyio
import pytest
from lakes import EXPECTED_DAILY_NR, dbt_target
from mcp import Client, StdioServerParameters

ROOT = Path(__file__).resolve().parent.parent
SERVER = ROOT / "packages" / "mcp_server" / "server.py"
sys.path.insert(0, str(SERVER.parent))
sys.path.insert(0, str(ROOT / "packages"))

from metrics_api.service import MetricsService, Settings
from server import create_server

TOOLS = {
    "list_metrics",
    "describe_metric",
    "compile_metric_query",
    "run_metric_query",
    "get_experiment_results",
}


@pytest.fixture(scope="module")
def lake(starting_history: Path) -> Path:
    """The shared revenue lake (conftest.py). Read-only: no test here writes to it."""
    return starting_history


@pytest.fixture(scope="module")
def server(lake: Path):
    return create_server(MetricsService(Settings(data_dir=lake, dbt_target=dbt_target(lake))))


def call(server, tool: str, **arguments: Any):
    async def go():
        async with Client(server) as client:
            return await client.call_tool(tool, arguments)

    return anyio.run(go)


def error_of(result) -> dict[str, Any]:
    assert result.is_error
    text = result.content[0].text
    return json.loads(text[text.index("{") :])["error"]


def test_server_offers_the_five_read_only_tools(server):
    async def go():
        async with Client(server) as client:
            return (await client.list_tools()).tools

    tools = anyio.run(go)
    assert {t.name for t in tools} == TOOLS
    assert all(t.annotations.read_only_hint for t in tools)


def test_list_metrics_resolves_a_synonym(server):
    result = call(server, "list_metrics", search="NR revenue")  # a synonym, not a name
    assert not result.is_error
    assert result.structured_content["metrics"][0]["name"] == "net_revenue"


def test_list_metrics_says_when_no_metric_matches(server):
    content = call(server, "list_metrics", search="churn").structured_content
    assert content["metrics"] == []
    assert content["message"].startswith("No matching metric")
    assert content["available"] == [
        "annual_recurring_revenue",
        "card_payments",
        "chargeback_fees",
        "chargeback_rate",
        "chargebacks_opened",
        "credits",
        "discounts",
        "experiment_conversion_rate",
        "experiment_conversions",
        "experiment_excluded_visitors",
        "experiment_visitors",
        "gross_billed_revenue",
        "lost_chargebacks",
        "net_revenue",
        "product_clicks",
        "product_page_views",
        "purchases_revenue",
        "refunds",
    ]


def test_describe_metric_includes_lineage(server):
    content = call(server, "describe_metric", name="net_revenue").structured_content
    lineage = {t["table"]: t["reads"] for t in content["lineage"]}
    assert lineage["core_metrics.daily_revenue"] == ["core_metrics.revenue_events"]
    assert "base.invoice_lines" in lineage["core_metrics.revenue_events"]
    assert lineage["base.invoice_lines"] == ["raw.invoice_lines"]
    assert lineage["raw.invoice_lines"] == []


def test_describe_metric_names_the_owning_team(server):
    content = call(server, "describe_metric", name="gross_billed_revenue").structured_content
    assert content["owner"] == "sales"


def test_describe_metric_includes_the_sql_by_day(server):
    sql = call(server, "describe_metric", name="net_revenue").structured_content["sql"]
    assert "SUM(gross_billed_eur)" in sql
    assert '"lake"."core_metrics"."daily_revenue"' in sql


def test_unknown_metric_is_a_structured_tool_error(server):
    error = error_of(call(server, "describe_metric", name="churn_rate"))
    assert error["code"] == "unknown_metric"
    assert error["available"] == [
        "annual_recurring_revenue",
        "card_payments",
        "chargeback_fees",
        "chargeback_rate",
        "chargebacks_opened",
        "credits",
        "discounts",
        "experiment_conversion_rate",
        "experiment_conversions",
        "experiment_excluded_visitors",
        "experiment_visitors",
        "gross_billed_revenue",
        "lost_chargebacks",
        "net_revenue",
        "product_clicks",
        "product_page_views",
        "purchases_revenue",
        "refunds",
    ]


def test_compile_returns_sql_without_running(server):
    content = call(
        server, "compile_metric_query", metrics=["net_revenue"], group_by=["metric_time__day"]
    ).structured_content
    assert '"lake"."core_metrics"."daily_revenue"' in content["sql"]


def test_run_returns_the_golden_daily_totals_and_the_sql(server):
    content = call(
        server,
        "run_metric_query",
        metrics=["net_revenue"],
        group_by=["metric_time__day"],
        order_by=["metric_time__day"],
    ).structured_content
    assert {
        day[:10]: Decimal(str(value)).quantize(Decimal("0.01")) for day, value in content["rows"]
    } == EXPECTED_DAILY_NR
    assert content["sql"].lstrip().startswith(("--", "SELECT"))


def test_bad_date_is_a_structured_tool_error(server):
    error = error_of(call(server, "run_metric_query", metrics=["net_revenue"], start="11/02"))
    assert error["code"] == "invalid_date"


def test_server_runs_over_stdio_like_claude_starts_it(lake: Path):
    params = StdioServerParameters(
        command=sys.executable,
        args=[str(SERVER)],
        env={
            **os.environ,
            "METRICS_DATA_DIR": str(lake),
            "METRICS_DBT_TARGET": str(dbt_target(lake)),
        },
    )

    async def go():
        async with Client(params) as client:
            return await client.call_tool(
                "run_metric_query",
                {"metrics": ["net_revenue"], "start": "2026-11-01", "end": "2026-11-01"},
            )

    result = anyio.run(go)
    assert not result.is_error
    assert result.structured_content["rows"] == [
        [4641.09]
    ]  # NR on 2026-11-01, see EXPECTED_DAILY_NR in lakes.py


def test_list_metrics_resolves_nr_to_net_revenue(server):
    result = call(server, "list_metrics", search="NR")
    assert not result.is_error
    assert result.structured_content["metrics"][0]["name"] == "net_revenue"


def test_run_net_revenue_for_org_a_in_germany(server):
    content = call(
        server,
        "run_metric_query",
        metrics=["net_revenue"],
        where=[
            "{{ Dimension('revenue__org_id') }} = 'org_a'",
            "{{ Dimension('revenue__country_code') }} = 'DE'",
        ],
        start="2026-11-01",
        end="2026-11-03",
    ).structured_content
    assert content["rows"] == [[4550.20]]  # 5,039.00 + 20.00 - 508.80
    assert "daily_revenue" in content["sql"]
