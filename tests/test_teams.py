"""Teams (ADR-0010): one list, in dbt, that Python reads; a team owns every metric and model.

Reads dbt/target/manifest.json, which conftest.py rewrites before the tests start.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "packages"))

from metrics_api.app import create_app
from metrics_api.teams import Team, load_teams

# 8 + 4 + 0 + 3 = 15 metrics. Product owns none on purpose (ADR-0010).
METRIC_OWNERS = {
    "card_payments": "finance",
    "chargeback_fees": "finance",
    "chargeback_rate": "finance",
    "chargebacks_opened": "finance",
    "credits": "finance",
    "lost_chargebacks": "finance",
    "net_revenue": "finance",
    "refunds": "finance",
    "experiment_conversion_rate": "growth",
    "experiment_conversions": "growth",
    "experiment_excluded_visitors": "growth",
    "experiment_visitors": "growth",
    "annual_recurring_revenue": "sales",
    "discounts": "sales",
    "gross_billed_revenue": "sales",
    "product_clicks": "product",
    "product_page_views": "product",
    "purchases_revenue": "sales",
}

MODEL_OWNERS = {
    "core_metrics_daily_revenue": "finance",
    "core_metrics_experiment_visitors": "growth",
    "core_metrics_metricflow_time_spine": None,  # a calendar, no team's data
    "core_metrics_product_changes": "product",
    "core_metrics_product_events": "product",
    "core_metrics_revenue_events": "finance",
    "core_metrics_subscription_days": "sales",
    "presentation_daily_revenue": "finance",
}


@pytest.fixture(scope="module")
def manifest() -> dict:
    return json.loads((ROOT / "dbt" / "target" / "manifest.json").read_text())


def test_load_teams_reads_the_dbt_groups(tmp_path):
    path = tmp_path / "_teams.yml"
    path.write_text(
        "version: 2\ngroups:\n"
        "  - name: finance\n    owner: {name: Finance}\n"
        "  - name: marketing\n    owner: {name: Marketing}\n"
    )
    assert load_teams(path) == ["finance", "marketing"]


@pytest.mark.parametrize("text", ["", "version: 2\n", "version: 2\ngroups: []\n"])
def test_a_file_without_teams_is_an_error(tmp_path, text):
    path = tmp_path / "_teams.yml"
    path.write_text(text)
    with pytest.raises(ValueError, match="declares no teams"):
        load_teams(path)


def test_python_has_the_teams_dbt_has(manifest):
    """dbt's own reading of the file, so a group declared in another file is caught too."""
    assert sorted(Team) == sorted(g["name"] for g in manifest["groups"].values())


def test_every_metric_is_owned_by_a_team(manifest):
    owners = {m["name"]: m["config"]["meta"].get("owner") for m in manifest["metrics"].values()}
    assert owners == METRIC_OWNERS
    assert set(owners.values()) <= set(Team)


def test_every_metrics_and_report_model_is_owned_by_a_team(manifest):
    owners = {
        n["name"]: n["config"]["group"]
        for n in manifest["nodes"].values()
        if n["resource_type"] == "model" and n["schema"] in ("core_metrics", "presentation")
    }
    assert owners == MODEL_OWNERS


def test_the_api_schema_lists_the_teams():
    schemas = create_app().openapi()["components"]["schemas"]
    owner = schemas["MetricSummary"]["properties"]["owner"]
    assert owner["anyOf"][0] == {"type": "string", "enum": list(Team)}
