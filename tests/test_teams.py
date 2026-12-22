"""Teams (ADR-0010): one list in Python and dbt, and a team that owns every metric and model.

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
from metrics_api.teams import Team

TEAMS = ["finance", "growth", "product", "sales"]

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
    "discounts": "sales",
    "gross_billed_revenue": "sales",
    "purchases_revenue": "sales",
}

MODEL_OWNERS = {
    "core_metrics_daily_revenue": "finance",
    "core_metrics_experiment_visitors": "growth",
    "core_metrics_metricflow_time_spine": None,  # a calendar, no team's data
    "core_metrics_revenue_events": "finance",
    "presentation_daily_revenue": "finance",
}


@pytest.fixture(scope="module")
def manifest() -> dict:
    return json.loads((ROOT / "dbt" / "target" / "manifest.json").read_text())


def test_python_and_dbt_have_the_same_teams(manifest):
    assert sorted(Team) == TEAMS
    assert sorted(g["name"] for g in manifest["groups"].values()) == TEAMS


def test_every_metric_is_owned_by_a_team(manifest):
    owners = {m["name"]: m["config"]["meta"].get("owner") for m in manifest["metrics"].values()}
    assert owners == METRIC_OWNERS


def test_every_metrics_and_report_model_is_owned_by_a_team(manifest):
    owners = {
        n["name"]: n["config"]["group"]
        for n in manifest["nodes"].values()
        if n["resource_type"] == "model" and n["schema"] in ("core_metrics", "presentation")
    }
    assert owners == MODEL_OWNERS


def test_the_api_schema_lists_the_teams():
    assert create_app().openapi()["components"]["schemas"]["Team"]["enum"] == TEAMS
