"""Metrics API: contract tests for every endpoint on the spike lake.

The lake is the starting history (examples/landing) built through every layer, the
same as test_dbt_ducklake.py. Expected numbers are the hand-worked values from there.
"""

from __future__ import annotations

import sys
from decimal import Decimal
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from test_dbt_ducklake import (
    EXPECTED_BY_DAY_AND_TIER,
    EXPECTED_DAILY_TOTALS,
    run,
    write_landing_and_load_raw,
)

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "packages"))

from metrics_api.app import create_app
from metrics_api.service import MetricsService, Settings

DBT_TARGET = ROOT / "dbt" / "target"
TIER = "spike_revenue_row__plan_tier"


@pytest.fixture(scope="module")
def lake(tmp_path_factory) -> Path:
    data_dir = tmp_path_factory.mktemp("data")
    write_landing_and_load_raw(data_dir)
    run("dbt", "build", "--full-refresh", data_dir=data_dir)
    return data_dir


@pytest.fixture(scope="module")
def client(lake: Path) -> TestClient:
    service = MetricsService(Settings(data_dir=lake, dbt_target=DBT_TARGET, max_rows=100))
    return TestClient(create_app(service))


def daily(rows: list[list]) -> dict[str, Decimal]:
    """[[day, value], ...] -> {day: Decimal}; values go through str to compare exactly."""
    return {day[:10]: Decimal(str(value)).quantize(Decimal("0.01")) for day, value in rows}


# -- definitions -------------------------------------------------------------


def test_health_is_small_and_ok_when_everything_is_built(client: TestClient):
    body = client.get("/health").json()
    assert set(body) == {
        "status",
        "metrics",
        "definitions_updated_at",
        "snapshot_id",
        "problems",
        "limits",
    }
    assert (body["status"], body["metrics"], body["problems"]) == ("ok", 1, [])
    assert isinstance(body["snapshot_id"], int)
    assert body["definitions_updated_at"]
    assert body["limits"]["max_rows"] == 100
    assert "/" not in str(body["problems"]), "no local file paths in health"


def test_metrics_lists_one_flat_object_per_metric(client: TestClient):
    [metric] = client.get("/metrics").json()
    assert metric == {
        "name": "spike_revenue",
        "label": "Spike revenue",
        "description": "Sum of spike revenue in EUR.",
        "type": "simple",
        "owner": "ajay",
        "certified": False,
        "synonyms": ["SR", "spike rev"],
        "currency": "EUR",
        "revenue_timing": "event_date",
        "meta": {},  # synonyms and the other governance fields aren't repeated here
    }


@pytest.mark.parametrize("search", ["SR", "sr", "spike rev", "revenue", "Spike revenue"])
def test_metrics_search_matches_names_labels_and_synonyms(client: TestClient, search: str):
    assert [m["name"] for m in client.get("/metrics", params={"search": search}).json()] == [
        "spike_revenue"
    ]


def test_metrics_search_with_no_match_is_empty(client: TestClient):
    assert client.get("/metrics", params={"search": "churn"}).json() == []


def test_metric_detail_is_the_list_object_plus_definition_dimensions_lineage(client: TestClient):
    [listed] = client.get("/metrics").json()
    body = client.get("/metrics/spike_revenue").json()
    assert {k: body[k] for k in listed} == listed
    assert set(body) - set(listed) == {
        "definition",
        "dimensions",
        "semantic_models",
        "lineage",
        "sql",
    }
    assert body["definition"]["measures"] == [
        {
            "semantic_model": "core_metrics_spike_daily_revenue",
            "name": "revenue_eur",
            "agg": "sum",
            "expr": "revenue_eur",
        }
    ]
    assert {d["name"] for d in body["dimensions"]} == {"metric_time__day", TIER}
    assert [(t["table"], t["reads"]) for t in body["lineage"]] == [
        ("core_metrics.spike_daily_revenue", ["base.spike_events"]),
        ("base.spike_events", ["raw.spike_events"]),
        ("raw.spike_events", []),
    ]


def test_metric_detail_has_the_sql_that_gives_it_by_day(client: TestClient):
    sql = client.get("/metrics/spike_revenue").json()["sql"]
    same_request = client.post(
        "/query/compile",
        json={
            "metrics": ["spike_revenue"],
            "group_by": ["metric_time__day"],
            "order_by": ["metric_time__day"],
        },
    ).json()["sql"]
    assert sql == same_request, "the field is exactly what /query/compile returns"
    assert "SUM(revenue_eur)" in sql
    assert '"lake"."core_metrics"."spike_daily_revenue"' in sql
    assert "ORDER BY metric_time__day" in sql


def test_running_the_daily_query_executes_exactly_the_sql_on_the_metric(client: TestClient):
    """The SQL on the metric is what runs: /query/run returns it, with the golden totals."""
    sql = client.get("/metrics/spike_revenue").json()["sql"]
    ran = client.post(
        "/query/run",
        json={
            "metrics": ["spike_revenue"],
            "group_by": ["metric_time__day"],
            "order_by": ["metric_time__day"],
        },
    ).json()
    assert ran["sql"] == sql
    assert daily(ran["rows"]) == EXPECTED_DAILY_TOTALS


def test_unknown_metric_is_a_structured_404_with_suggestions(client: TestClient):
    response = client.get("/metrics/spike")
    assert response.status_code == 404
    error = response.json()["error"]
    assert error["code"] == "unknown_metric"
    assert error["suggestions"] == ["spike_revenue"]


def test_dimensions_list_the_metrics_they_apply_to(client: TestClient):
    dims = {d["name"]: d for d in client.get("/dimensions").json()}
    assert dims[TIER]["type"] == "categorical"
    assert dims[TIER]["metrics"] == ["spike_revenue"]
    assert dims["metric_time__day"]["granularity"] == "day"


def test_the_copy_of_metric_time_is_not_listed_but_still_works(client: TestClient):
    event_date = "spike_revenue_row__event_date"
    assert event_date not in {d["name"] for d in client.get("/dimensions").json()}
    # Hidden from the lists, not removed: queries can still group by it.
    response = client.post(
        "/query/compile", json={"metrics": ["spike_revenue"], "group_by": [event_date]}
    )
    assert response.status_code == 200


# -- queries -----------------------------------------------------------------


def test_compile_returns_metricflow_sql_on_the_lake(client: TestClient):
    response = client.post(
        "/query/compile", json={"metrics": ["spike_revenue"], "group_by": ["metric_time__day"]}
    )
    assert response.status_code == 200
    sql = response.json()["sql"]
    assert '"lake"."core_metrics"."spike_daily_revenue"' in sql
    assert "SUM(revenue_eur)" in sql


def test_run_daily_totals_match_the_golden_values(client: TestClient):
    body = client.post(
        "/query/run",
        json={
            "metrics": ["spike_revenue"],
            "group_by": ["metric_time__day"],
            "order_by": ["metric_time__day"],
        },
    ).json()
    assert body["columns"] == ["metric_time__day", "spike_revenue"]
    assert daily(body["rows"]) == EXPECTED_DAILY_TOTALS
    assert body["truncated"] is False


def test_run_with_filter_and_inclusive_date_range(client: TestClient):
    body = client.post(
        "/query/run",
        json={
            "metrics": ["spike_revenue"],
            "group_by": ["metric_time__day"],
            "where": [f"{{{{ Dimension('{TIER}') }}}} = 'pro'"],
            "start": "2026-11-02",
            "end": "2026-11-04",
            "order_by": ["metric_time__day"],
        },
    ).json()
    # pro on 2026-11-02, -03, -04: -49, 49, 49 (start and end are both included).
    assert daily(body["rows"]) == {
        day: EXPECTED_BY_DAY_AND_TIER[(day, "pro")]
        for day in ["2026-11-02", "2026-11-03", "2026-11-04"]
    }


def test_run_cuts_rows_at_the_limit_and_says_so(client: TestClient):
    body = client.post(
        "/query/run",
        json={"metrics": ["spike_revenue"], "group_by": ["metric_time__day"], "limit": 2},
    ).json()
    assert body["row_count"] == 2
    assert body["truncated"] is True  # 5 days exist


def test_server_row_cap_wins_over_a_larger_limit(lake: Path):
    service = MetricsService(Settings(data_dir=lake, dbt_target=DBT_TARGET, max_rows=3))
    body = (
        TestClient(create_app(service))
        .post(
            "/query/run",
            json={"metrics": ["spike_revenue"], "group_by": ["metric_time__day"], "limit": 50},
        )
        .json()
    )
    assert (body["row_count"], body["row_limit"], body["truncated"]) == (3, 3, True)


def test_unknown_group_by_is_a_structured_400(client: TestClient):
    response = client.post(
        "/query/compile", json={"metrics": ["spike_revenue"], "group_by": ["plan_tier"]}
    )
    assert response.status_code == 400
    error = response.json()["error"]
    assert error["code"] == "invalid_query"
    assert TIER in error["message"]  # MetricFlow suggests the right name


def test_a_filter_cannot_add_a_second_statement(client: TestClient):
    response = client.post(
        "/query/run",
        json={"metrics": ["spike_revenue"], "where": ["1=1; COPY (SELECT 1) TO '/tmp/x.csv'"]},
    )
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "not_a_select"


def test_a_filter_cannot_read_files_outside_the_lake(client: TestClient):
    response = client.post(
        "/query/run",
        json={
            "metrics": ["spike_revenue"],
            "where": ["1=1 OR EXISTS (SELECT * FROM read_csv('/etc/passwd'))"],
        },
    )
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "execution_error"


def test_missing_dbt_artifacts_is_a_structured_503(lake: Path, tmp_path: Path):
    service = MetricsService(Settings(data_dir=lake, dbt_target=tmp_path))
    response = TestClient(create_app(service)).get("/metrics")
    assert response.status_code == 503
    assert response.json()["error"]["code"] == "dbt_artifacts_missing"


# -- Swagger / OpenAPI ---------------------------------------------------------
# These only read the API's own description, so they need no lake or dbt artifacts.


@pytest.fixture(scope="module")
def docs_client(tmp_path_factory) -> TestClient:
    empty = tmp_path_factory.mktemp("empty")
    return TestClient(create_app(MetricsService(Settings(data_dir=empty, dbt_target=empty))))


def test_swagger_redoc_and_openapi_are_served(docs_client: TestClient):
    assert docs_client.get("/docs").status_code == 200
    assert docs_client.get("/redoc").status_code == 200
    assert docs_client.get("/openapi.json").json()["info"]["title"] == "Metrics API"


def test_every_endpoint_is_tagged_and_summarised(docs_client: TestClient):
    paths = docs_client.get("/openapi.json").json()["paths"]
    assert set(paths) == {
        "/health",
        "/metrics",
        "/metrics/{name}",
        "/dimensions",
        "/query/compile",
        "/query/run",
    }
    for path, operations in paths.items():
        for method, operation in operations.items():
            assert operation["tags"], f"{method} {path} has no tag"
            assert operation["summary"], f"{method} {path} has no summary"


@pytest.mark.parametrize("path", ["/query/compile", "/query/run"])
def test_query_endpoints_offer_ready_made_examples(docs_client: TestClient, path: str):
    body = docs_client.get("/openapi.json").json()["paths"][path]["post"]["requestBody"]
    assert list(body["content"]["application/json"]["examples"]) == [
        "total",
        "daily",
        "by_tier",
        "filtered",
    ]


@pytest.mark.parametrize(
    ("method", "path", "codes"),
    [
        ("get", "/metrics", {"200", "503"}),
        ("get", "/metrics/{name}", {"200", "404", "503"}),
        ("get", "/dimensions", {"200", "503"}),
        ("post", "/query/compile", {"200", "400", "404", "503"}),
        ("post", "/query/run", {"200", "400", "404", "503", "504"}),
    ],
)
def test_documented_error_codes_use_the_error_shape(
    docs_client: TestClient, method: str, path: str, codes: set[str]
):
    responses = docs_client.get("/openapi.json").json()["paths"][path][method]["responses"]
    assert codes <= set(responses)
    for code in codes - {"200"}:
        schema = responses[code]["content"]["application/json"]["schema"]
        assert schema == {"$ref": "#/components/schemas/ErrorResponse"}


def test_success_responses_have_typed_schemas(docs_client: TestClient):
    spec = docs_client.get("/openapi.json").json()
    schemas = spec["components"]["schemas"]
    assert {"HealthResponse", "MetricSummary", "MetricDetail", "RunResponse"} <= set(schemas)
    run_ok = spec["paths"]["/query/run"]["post"]["responses"]["200"]["content"]
    assert run_ok["application/json"]["schema"] == {"$ref": "#/components/schemas/RunResponse"}


def test_health_before_anything_is_built_is_degraded_not_an_error(docs_client: TestClient):
    response = docs_client.get("/health")
    assert response.status_code == 200
    body = response.json()
    assert (body["status"], body["metrics"], body["snapshot_id"]) == ("degraded", None, None)
    assert body["definitions_updated_at"] is None
    assert body["problems"] == [
        "dbt definitions missing: run `make dbt ARGS=parse` (or `make lake`)",
        "lake missing: run `make lake`",
    ]
