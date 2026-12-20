"""core_metrics.experiment_visitors and the experiment metrics on the experiment fixture
(tests/fixtures/experiments/, see its README), landed with the revenue fixture and built up to
2026-11-09 (ADR-0009).

Builds its own lake (the rerun test writes to it). Every expected value is worked out by hand
from the fixture's files (times UTC):

| Visitor | First exposure | Variant | Trial in [first, first + 168 h) |
|---|---|---|---|
| v1  | 11-01 10:00 (again 11-02 09:00) | control | 11-02 10:00:00 |
| v2  | 11-01 12:00 | control | none |
| v3  | 11-01 09:00 | try_it_free | 11-03 09:00:00 (11-01 08:00 is before the exposure) |
| v4  | 11-02 10:00 | try_it_free | none |
| v5  | 11-02 11:00 | NULL, excluded (control 11:00, try_it_free 12:00) | none |
| v6  | 11-03 08:00 | control | 11-09 23:59:59 (window ends 11-10 08:00) |
| v7  | 11-02 13:00 (landed twice) | control | 11-02 13:30:00 |
| v8  | 11-04 09:00 | try_it_free | 11-04 10:00:00 (landed twice, counted once) |
| v9  | 11-03 14:00 | try_it_free | 11-03 14:00:00 (same second: counts) |
| v10 | 11-01 15:00 | control | none: 11-08 15:00 is exactly 168 h later, outside `<` |

ghost has a trial but no exposure, so no row: 10 rows.
"""

import csv
import os
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path

import pytest
from test_dbt_ducklake import (
    EXPERIMENT_WINDOW,
    ROOT,
    connect,
    run,
    write_experiment_landing_and_load_raw,
)

EXPERIMENT = "pricing_button_text"
VARIANT = "experiment_visitor__variant"
METRICS = [
    "experiment_visitors",
    "experiment_conversions",
    "experiment_conversion_rate",
    "experiment_excluded_visitors",
]


def t(day: int, hour: int, minute: int = 0, second: int = 0) -> datetime:
    return datetime(2026, 11, day, hour, minute, second)


# visitor: (variant, excluded, first_exposure_time, first_exposure_date, converted, converted_time)
EXPECTED_ROWS = {
    "v1": ("control", False, t(1, 10), date(2026, 11, 1), True, t(2, 10)),
    "v2": ("control", False, t(1, 12), date(2026, 11, 1), False, None),
    "v3": ("try_it_free", False, t(1, 9), date(2026, 11, 1), True, t(3, 9)),
    "v4": ("try_it_free", False, t(2, 10), date(2026, 11, 2), False, None),
    "v5": (None, True, t(2, 11), date(2026, 11, 2), False, None),
    "v6": ("control", False, t(3, 8), date(2026, 11, 3), True, t(9, 23, 59, 59)),
    "v7": ("control", False, t(2, 13), date(2026, 11, 2), True, t(2, 13, 30)),
    "v8": ("try_it_free", False, t(4, 9), date(2026, 11, 4), True, t(4, 10)),
    "v9": ("try_it_free", False, t(3, 14), date(2026, 11, 3), True, t(3, 14)),
    "v10": ("control", False, t(1, 15), date(2026, 11, 1), False, None),
}

TABLE_SQL = (
    "SELECT experiment, visitor_id, variant, excluded, first_exposure_time, first_exposure_date,"
    " converted, converted_time FROM lake.core_metrics.experiment_visitors ORDER BY visitor_id"
)


@pytest.fixture(scope="module")
def lake(tmp_path_factory) -> Path:
    data_dir = tmp_path_factory.mktemp("experiment_visitors")
    write_experiment_landing_and_load_raw(data_dir)
    run("dbt", "build", "--full-refresh", *EXPERIMENT_WINDOW, data_dir=data_dir)
    return data_dir


def rows(lake: Path, sql: str) -> list[tuple]:
    with connect(lake) as con:
        return con.sql(sql).fetchall()


def mf_rows(lake: Path, tmp_path: Path, *args: str) -> list[dict]:
    out = tmp_path / "mf.csv"
    run("mf", "query", *args, "--csv", str(out), data_dir=lake)
    with out.open() as f:
        return list(csv.DictReader(f))


def number(value: str) -> Decimal | None:
    return None if value == "" else Decimal(value)


def test_one_row_per_exposed_visitor_with_variant_exclusion_and_conversion(lake: Path):
    got = rows(lake, TABLE_SQL)
    assert len(got) == 10  # v1..v10; ghost was never exposed
    assert {r[0] for r in got} == {EXPERIMENT}
    assert {r[1]: r[2:] for r in got} == EXPECTED_ROWS


def test_the_table_has_the_expected_columns(lake: Path):
    # plain table: no event_date column and no daily partition folders
    columns = [
        r[0]
        for r in rows(
            lake,
            "SELECT column_name FROM duckdb_columns() WHERE database_name = 'lake' "
            "AND schema_name = 'core_metrics' AND table_name = 'experiment_visitors' "
            "ORDER BY column_index",
        )
    ]
    assert columns == [
        "experiment",
        "visitor_id",
        "variant",
        "excluded",
        "first_exposure_time",
        "first_exposure_date",
        "converted",
        "converted_time",
    ]


def test_metricflow_by_variant(lake: Path, tmp_path: Path):
    """control: v1, v2, v6, v7, v10 = 5 visitors, 3 conversions (v1, v6, v7), 3 / 5 = 0.6.
    try_it_free: v3, v4, v8, v9 = 4 visitors, 3 conversions (v3, v8, v9), 3 / 4 = 0.75.
    The NULL-variant row is v5 alone: 0 visitors, 0 conversions (the measures leave it out),
    1 excluded; its rate is 0 / 0, so empty."""
    got = {
        r[VARIANT]: tuple(number(r[m]) for m in METRICS)
        for r in mf_rows(lake, tmp_path, "--metrics", ",".join(METRICS), "--group-by", VARIANT)
    }
    assert got == {
        "control": (5, 3, Decimal("0.6"), 0),
        "try_it_free": (4, 3, Decimal("0.75"), 0),
        "": (0, 0, None, 1),
    }


def test_metricflow_totals(lake: Path, tmp_path: Path):
    """9 visitors (5 + 4), 6 conversions (3 + 3), 6 / 9, 1 excluded (v5)."""
    [row] = mf_rows(lake, tmp_path, "--metrics", ",".join(METRICS))
    assert (
        number(row["experiment_visitors"]),
        number(row["experiment_conversions"]),
        round(number(row["experiment_conversion_rate"]), 6),
        number(row["experiment_excluded_visitors"]),
    ) == (9, 6, Decimal("0.666667"), 1)


def test_metricflow_by_first_exposure_day(lake: Path, tmp_path: Path):
    """11-01: v1, v2, v3, v10 (4); 11-02: v4, v7 (2) plus the excluded v5; 11-03: v6, v9 (2);
    11-04: v8 (1). Conversions: 11-01 v1, v3 (2); 11-02 v7 (1); 11-03 v6, v9 (2); 11-04 v8 (1)."""
    got = {
        r["metric_time__day"][:10]: (
            number(r["experiment_visitors"]),
            number(r["experiment_conversions"]),
            number(r["experiment_excluded_visitors"]),
        )
        for r in mf_rows(
            lake,
            tmp_path,
            "--metrics",
            "experiment_visitors,experiment_conversions,experiment_excluded_visitors",
            "--group-by",
            "metric_time__day",
        )
    }
    assert got == {
        "2026-11-01": (4, 2, 0),
        "2026-11-02": (2, 1, 1),
        "2026-11-03": (2, 2, 0),
        "2026-11-04": (1, 1, 0),
    }


def test_metricflow_by_experiment(lake: Path, tmp_path: Path):
    [row] = mf_rows(
        lake,
        tmp_path,
        "--metrics",
        "experiment_visitors",
        "--group-by",
        "experiment_visitor__experiment",
    )
    assert row["experiment_visitor__experiment"] == EXPERIMENT
    assert number(row["experiment_visitors"]) == 9


def test_rerun_after_a_changed_day_gives_the_same_table(lake: Path):
    """11-02 gets a new batch re-sending its exposures and trials (same event ids), as the app
    may do. Reload that raw day, rebuild that day of base, and rebuild the whole table: base
    deduplicates on event_id, so experiment_visitors is the same 10 rows as before."""
    before = rows(lake, TABLE_SQL)
    landing = lake / "landing"
    for table, source, batch in [
        ("exposures", "batch-0001.csv", "batch-0003.csv"),
        ("conversions", "batch-0001.csv", "batch-0002.csv"),
    ]:
        folder = landing / table / "event_date=2026-11-02"
        tmp = folder / f".{batch}.tmp"  # atomic, like every landing write
        tmp.write_bytes((folder / source).read_bytes())
        os.replace(tmp, folder / batch)
        run(
            "python",
            str(ROOT / "packages/orchestration/raw_loader.py"),
            "load",
            table,
            "2026-11-02",
            data_dir=lake,
        )
    # raw now holds 11-02's exposures three times for v7 (batch 1, 2, 3) and twice for the others
    assert rows(
        lake, "SELECT count(*) FROM lake.raw.exposures WHERE event_date = '2026-11-02'"
    ) == [(11,)]  # 5 (batch-0001) + 1 (batch-0002) + 5 (batch-0003)
    run(
        "dbt",
        "build",
        "--select",
        "base_exposures",
        "base_conversions",
        "core_metrics_experiment_visitors",
        "--event-time-start",
        "2026-11-02",
        "--event-time-end",
        "2026-11-03",
        data_dir=lake,
    )
    after = rows(lake, TABLE_SQL)
    assert after == before
    assert {r[1]: r[2:] for r in after} == EXPECTED_ROWS
