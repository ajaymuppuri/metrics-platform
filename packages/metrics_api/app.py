"""Metrics API: MetricFlow definitions, lineage and governed queries over HTTP.

    make api                      serve on http://localhost:8000 (docs at /docs)

Every endpoint is a thin wrapper over `MetricsService` (service.py), which the MCP
server uses too. Errors are JSON: {"error": {"code": ..., "message": ..., ...}}.
See docs/DESIGN.md §8.
"""

from __future__ import annotations

import datetime as dt
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from metrics_api.service import MetricQuery, MetricsError, MetricsService


class QueryRequest(BaseModel):
    """A metric query. Names are MetricFlow names; see GET /dimensions for what's valid."""

    metrics: list[str] = Field(min_length=1, examples=[["spike_revenue"]])
    group_by: list[str] = Field(default_factory=list, examples=[["metric_time__day"]])
    where: list[str] = Field(
        default_factory=list,
        description="MetricFlow filters, e.g. {{ Dimension('spike_revenue_row__plan_tier') }} = 'pro'",
    )
    order_by: list[str] = Field(
        default_factory=list,
        description="Names from metrics or group_by; prefix - to sort descending",
    )
    start: dt.date | None = Field(default=None, description="First day of metric_time (inclusive)")
    end: dt.date | None = Field(default=None, description="Last day of metric_time (inclusive)")
    limit: int | None = Field(
        default=None, ge=1, description="Rows to return (capped by the server)"
    )

    def to_query(self) -> MetricQuery:
        return MetricQuery(
            metrics=tuple(self.metrics),
            group_by=tuple(self.group_by),
            where=tuple(self.where),
            order_by=tuple(self.order_by),
            start=self.start,
            end=self.end,
            limit=self.limit,
        )


def create_app(service: MetricsService | None = None) -> FastAPI:
    svc = service or MetricsService()
    app = FastAPI(
        title="Metrics API",
        description="MetricFlow metric definitions, lineage and governed SQL on the local lake.",
        version="0.1.0",
    )

    @app.exception_handler(MetricsError)
    async def metrics_error(_: Request, exc: MetricsError) -> JSONResponse:
        return JSONResponse(status_code=exc.status, content={"error": exc.to_dict()})

    @app.get("/health")
    def health() -> dict[str, Any]:
        return svc.health()

    @app.get("/metrics")
    def metrics(search: str | None = None) -> list[dict[str, Any]]:
        return svc.list_metrics(search)

    @app.get("/metrics/{name}")
    def metric(name: str) -> dict[str, Any]:
        return svc.describe_metric(name)

    @app.get("/dimensions")
    def dimensions() -> list[dict[str, Any]]:
        return svc.list_dimensions()

    @app.post("/query/compile")
    def compile_query(body: QueryRequest) -> dict[str, Any]:
        return {"sql": svc.compile(body.to_query())}

    @app.post("/query/run")
    def run_query(body: QueryRequest) -> dict[str, Any]:
        result = svc.run(body.to_query())
        return {
            "sql": result.sql,
            "columns": result.columns,
            "rows": result.rows,
            "row_count": result.row_count,
            "truncated": result.truncated,
            "row_limit": result.row_limit,
        }

    return app


app = create_app()
