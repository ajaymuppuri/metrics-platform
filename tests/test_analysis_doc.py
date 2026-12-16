"""docs/clickhouse-analysis.md: the structure of the doc, checked without a ClickHouse server.
The queries themselves run against ClickHouse in test_clickhouse_sink.py."""

from test_clickhouse_sink import analysis_queries


def test_the_doc_has_six_queries():
    assert len(analysis_queries()) == 6
