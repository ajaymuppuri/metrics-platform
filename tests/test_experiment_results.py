"""Experiment results in the Metrics API and the MCP server (ADR-0009 §10-12), on the
experiment fixture (tests/fixtures/experiments/, see its README) built up to 2026-11-09.

Builds its own lake once for the file (read-only afterwards). Visitors per variant, from
tests/test_experiments.py (first exposure date, converted):

| Variant | Visitors |
|---|---|
| control | v1 11-01 yes, v2 11-01 no, v10 11-01 no, v7 11-02 yes, v6 11-03 yes |
| try_it_free | v3 11-01 yes, v4 11-02 no, v9 11-03 yes, v8 11-04 yes |
| excluded | v5 11-02 |

The statistics tests at the end need no lake. Every expected value is worked out by hand in
the comments; floats are compared rounded to 6 places.
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

import anyio
import pytest
from fastapi.testclient import TestClient
from mcp import Client
from test_dbt_ducklake import (
    EXPERIMENT_WINDOW,
    dbt_target,
    run,
    write_experiment_landing_and_load_raw,
)

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "packages" / "mcp_server"))
sys.path.insert(0, str(ROOT / "packages"))

from metrics_api.app import create_app
from metrics_api.service import MetricsService, Settings, experiment_statistics
from server import create_server

EXPERIMENT = "pricing_button_text"
URL = f"/experiments/{EXPERIMENT}/results"


@pytest.fixture(scope="module")
def lake(tmp_path_factory) -> Path:
    data_dir = tmp_path_factory.mktemp("experiment_results")
    write_experiment_landing_and_load_raw(data_dir)
    run("dbt", "build", "--full-refresh", *EXPERIMENT_WINDOW, data_dir=data_dir)
    return data_dir


@pytest.fixture(scope="module")
def service(lake: Path) -> MetricsService:
    return MetricsService(Settings(data_dir=lake, dbt_target=dbt_target(lake)))


@pytest.fixture(scope="module")
def client(service: MetricsService) -> TestClient:
    return TestClient(create_app(service))


@pytest.fixture
def queries(service: MetricsService, monkeypatch) -> list:
    """Every MetricFlow query the service runs during the test, in order."""
    seen: list = []
    original = service.run

    def spy(query):
        seen.append(query)
        return original(query)

    monkeypatch.setattr(service, "run", spy)
    return seen


def rounded(value: Any) -> Any:
    """Floats to 6 places, through dicts and lists."""
    if isinstance(value, float):
        return round(value, 6)
    if isinstance(value, dict):
        return {k: rounded(v) for k, v in value.items()}
    if isinstance(value, list):
        return [rounded(v) for v in value]
    return value


# -- GET /experiments -------------------------------------------------------------


def test_experiments_lists_variants_and_visitors(client: TestClient, queries: list):
    # control 5 + try_it_free 4 = 9 visitors; v5 excluded
    assert client.get("/experiments").json() == [
        {
            "experiment": EXPERIMENT,
            "variants": [
                {"variant": "control", "visitors": 5},
                {"variant": "try_it_free", "visitors": 4},
            ],
            "visitors": 9,
            "excluded_visitors": 1,
        }
    ]
    assert len(queries) == 1


# -- GET /experiments/{key}/results -------------------------------------------------


# Whole range: control x=3 of n=5, r_c = 0.6; try_it_free x=3 of n=4, r_t = 0.75.
#   absolute lift 0.75 - 0.6 = 0.15; relative 0.15 / 0.6 = 0.25
#   pooled p = (3 + 3) / (5 + 4) = 6/9 = 0.666667
#   SE = sqrt(6/9 x 3/9 x (1/5 + 1/4)) = sqrt(2/9 x 0.45) = sqrt(0.1) = 0.316228
#   z = 0.15 / 0.316228 = 0.474342; p = erfc(0.474342 / 1.414214) = erfc(0.335410) = 0.635256
#   SE_u = sqrt(0.6 x 0.4 / 5 + 0.75 x 0.25 / 4) = sqrt(0.048 + 0.046875) = sqrt(0.094875)
#        = 0.308018; 1.959964 x 0.308018 = 0.603704
#   interval 0.15 -/+ 0.603704 = [-0.453704, 0.753704]
WHOLE_RANGE = {
    "experiment": EXPERIMENT,
    "start": None,
    "end": None,
    "baseline": "control",
    "confidence_level": 0.95,
    "excluded_visitors": 1,
    "variants": [
        {"variant": "control", "visitors": 5, "conversions": 3, "conversion_rate": 0.6},
        {"variant": "try_it_free", "visitors": 4, "conversions": 3, "conversion_rate": 0.75},
    ],
    "comparisons": [
        {
            "variant": "try_it_free",
            "baseline": "control",
            "absolute_lift": 0.15,
            "relative_lift": 0.25,
            "pooled_rate": 0.666667,
            "standard_error": 0.316228,
            "z": 0.474342,
            "p_value": 0.635256,
            "unpooled_standard_error": 0.308018,
            "interval_lower": -0.453704,
            "interval_upper": 0.753704,
            "reason": None,
        }
    ],
    "reason": None,
}


def test_results_for_the_whole_range(client: TestClient, queries: list):
    response = client.get(URL)
    assert response.status_code == 200
    assert rounded(response.json()) == WHOLE_RANGE
    assert len(queries) == 1  # the key is in the result: no second query


def test_rates_and_lifts_are_unrounded_fractions(client: TestClient):
    body = client.get(URL).json()
    [comparison] = body["comparisons"]
    # 6/9 has no short decimal: the JSON carries the full float, not 0.6667 or 66.67
    assert comparison["pooled_rate"] == pytest.approx(2 / 3, abs=1e-15)
    assert comparison["standard_error"] == pytest.approx(0.1**0.5, abs=1e-15)


# start=11-02, end=11-03: control v7 (11-02, yes), v6 (11-03, yes) = 2/2, r_c = 1.0;
# try_it_free v4 (11-02, no), v9 (11-03, yes) = 1/2, r_t = 0.5; excluded v5 (11-02).
#   absolute lift 0.5 - 1.0 = -0.5; relative -0.5 / 1.0 = -0.5
#   pooled p = 3/4 = 0.75; SE = sqrt(0.75 x 0.25 x (1/2 + 1/2)) = sqrt(0.1875) = 0.433013
#   z = -0.5 / 0.433013 = -1.154701; p = erfc(1.154701 / 1.414214) = erfc(0.816497) = 0.248213
#   SE_u = sqrt(1.0 x 0 / 2 + 0.5 x 0.5 / 2) = sqrt(0.125) = 0.353553;
#   1.959964 x 0.353553 = 0.692952; interval -0.5 -/+ 0.692952 = [-1.192952, 0.192952]
def test_results_for_a_date_range(client: TestClient, queries: list):
    response = client.get(URL, params={"start": "2026-11-02", "end": "2026-11-03"})
    assert response.status_code == 200
    assert rounded(response.json()) == {
        "experiment": EXPERIMENT,
        "start": "2026-11-02",
        "end": "2026-11-03",
        "baseline": "control",
        "confidence_level": 0.95,
        "excluded_visitors": 1,
        "variants": [
            {"variant": "control", "visitors": 2, "conversions": 2, "conversion_rate": 1.0},
            {"variant": "try_it_free", "visitors": 2, "conversions": 1, "conversion_rate": 0.5},
        ],
        "comparisons": [
            {
                "variant": "try_it_free",
                "baseline": "control",
                "absolute_lift": -0.5,
                "relative_lift": -0.5,
                "pooled_rate": 0.75,
                "standard_error": 0.433013,
                "z": -1.154701,
                "p_value": 0.248213,
                "unpooled_standard_error": 0.353553,
                "interval_lower": -1.192952,
                "interval_upper": 0.192952,
                "reason": None,
            }
        ],
        "reason": None,
    }
    [query] = queries  # one query, with the dates, and the key found in it
    assert (query.start.isoformat(), query.end.isoformat()) == ("2026-11-02", "2026-11-03")
    assert query.where == ()


def test_a_single_day_is_inclusive_on_both_ends(client: TestClient):
    # 11-04: try_it_free v8 (yes) only, so no control in range: no comparisons
    body = client.get(URL, params={"start": "2026-11-04", "end": "2026-11-04"}).json()
    assert body["variants"] == [
        {"variant": "try_it_free", "visitors": 1, "conversions": 1, "conversion_rate": 1.0}
    ]
    assert (body["comparisons"], body["reason"], body["excluded_visitors"]) == ([], "no_control", 0)


def test_known_key_with_nobody_in_range_is_no_visitors(client: TestClient, queries: list):
    # 11-05..11-09: header-only exposures, nobody first exposed
    response = client.get(URL, params={"start": "2026-11-05", "end": "2026-11-09"})
    assert response.status_code == 200
    assert response.json() == {
        "experiment": EXPERIMENT,
        "start": "2026-11-05",
        "end": "2026-11-09",
        "baseline": "control",
        "confidence_level": 0.95,
        "excluded_visitors": 0,
        "variants": [],
        "comparisons": [],
        "reason": "no_visitors",
    }
    # the range has no row for the key, so a second query without dates finds it is known
    assert [(q.start, q.end) for q in queries][1] == (None, None)
    assert len(queries) == 2


def test_unknown_key_is_404(client: TestClient):
    response = client.get("/experiments/checkout_color/results")
    assert response.status_code == 404
    assert response.json() == {
        "error": {
            "code": "unknown_experiment",
            "message": "No experiment named 'checkout_color'.",
            "available": [EXPERIMENT],
        }
    }


def test_a_key_with_sql_in_it_is_404_and_never_reaches_a_query(client: TestClient, queries: list):
    key = "x' or '1'='1"
    response = client.get(f"/experiments/{key}/results")
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "unknown_experiment"
    [query] = queries  # no dates: the one query already answers "is it known"
    assert query.where == ()
    assert all(key not in str(value) for value in vars(query).values())


def test_start_after_end_is_422(client: TestClient, queries: list):
    response = client.get(URL, params={"start": "2026-11-03", "end": "2026-11-02"})
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "invalid_date_range"
    assert queries == []


def test_a_malformed_date_is_422(client: TestClient):
    assert client.get(URL, params={"start": "11/02"}).status_code == 422


# -- MCP -------------------------------------------------------------------------------


def call_tool(service: MetricsService, tool: str, **arguments: Any):
    async def go():
        async with Client(create_server(service)) as client:
            return await client.call_tool(tool, arguments)

    return anyio.run(go)


def test_mcp_tool_returns_the_same_json_as_the_api(service: MetricsService, client: TestClient):
    result = call_tool(service, "get_experiment_results", experiment=EXPERIMENT)
    assert not result.is_error
    assert result.structured_content == client.get(URL).json()
    assert rounded(result.structured_content) == WHOLE_RANGE

    dates = {"start": "2026-11-02", "end": "2026-11-03"}
    result = call_tool(service, "get_experiment_results", experiment=EXPERIMENT, **dates)
    assert result.structured_content == client.get(URL, params=dates).json()


def test_mcp_tool_unknown_experiment_is_a_structured_error(service: MetricsService):
    result = call_tool(service, "get_experiment_results", experiment="checkout_color")
    assert result.is_error
    assert '"code": "unknown_experiment"' in result.content[0].text


# -- statistics (no lake) ---------------------------------------------------------------


def test_zero_variance_when_no_one_converts():
    # 0/5 vs 0/4: pooled p = 0, SE = 0, so no z, p-value or interval. The control rate is 0
    # too (relative lift null), but zero_variance is the reason given.
    [c], reason = experiment_statistics({"control": (5, 0), "try_it_free": (4, 0)})
    assert reason is None
    assert c == {
        "variant": "try_it_free",
        "baseline": "control",
        "absolute_lift": 0.0,
        "relative_lift": None,
        "pooled_rate": 0.0,
        "standard_error": 0.0,
        "z": None,
        "p_value": None,
        "unpooled_standard_error": 0.0,
        "interval_lower": None,
        "interval_upper": None,
        "reason": "zero_variance",
    }


def test_zero_variance_when_everyone_converts():
    # 5/5 vs 4/4: pooled p = 1, SE = 0; the control rate is 1, so relative lift 0 / 1 = 0
    [c], _ = experiment_statistics({"control": (5, 5), "try_it_free": (4, 4)})
    assert (c["reason"], c["z"], c["relative_lift"]) == ("zero_variance", None, 0.0)


def test_control_rate_zero_nulls_only_the_relative_lift():
    # 0/5 vs 1/4: r_c = 0, r_t = 0.25, lift 0.25
    #   pooled p = 1/9; SE = sqrt(1/9 x 8/9 x 0.45) = sqrt(0.044444) = 0.210819
    #   z = 0.25 / 0.210819 = 1.185854; p = erfc(1.185854 / 1.414214) = erfc(0.838525) = 0.235680
    #   SE_u = sqrt(0 + 0.25 x 0.75 / 4) = sqrt(0.046875) = 0.2165064; x 1.959964 = 0.424345
    #   interval 0.25 -/+ 0.424345 = [-0.174345, 0.674345]
    [c], reason = experiment_statistics({"control": (5, 0), "try_it_free": (4, 1)})
    assert reason is None
    assert rounded(c) == {
        "variant": "try_it_free",
        "baseline": "control",
        "absolute_lift": 0.25,
        "relative_lift": None,
        "pooled_rate": 0.111111,
        "standard_error": 0.210819,
        "z": 1.185854,
        "p_value": 0.23568,
        "unpooled_standard_error": 0.216506,
        "interval_lower": -0.174345,
        "interval_upper": 0.674345,
        "reason": "control_rate_zero",
    }


def test_no_control_variant():
    assert experiment_statistics({"a": (5, 1), "b": (4, 2)}) == ([], "no_control")


def test_control_only():
    assert experiment_statistics({"control": (5, 1)}) == ([], "control_only")


def test_each_non_control_variant_is_compared_with_control():
    comparisons, _ = experiment_statistics({"control": (5, 1), "b": (4, 2), "a": (3, 0)})
    assert [(c["variant"], c["baseline"]) for c in comparisons] == [
        ("a", "control"),
        ("b", "control"),
    ]
