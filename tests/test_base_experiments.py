"""base.exposures and base.conversions on the experiment fixture (tests/fixtures/experiments/,
see its README), landed together with the revenue fixture and built up to 2026-11-09.

Builds its own lake (the rerun test writes to it). Expected values are counted by hand from the
fixture's files: raw keeps every landed row, base keeps one per event_id.
"""

from datetime import date, datetime
from pathlib import Path

import pytest
from test_dbt_ducklake import (
    EXPERIMENT_WINDOW,
    ROOT,
    connect,
    run,
    write_experiment_landing_and_load_raw,
)

# raw: v1 2, v5 2, v7 2 (same event_id in batch-0001 and batch-0002 of 11-02), v2, v3, v4, v6,
# v8, v9, v10 1 each: 6 + 7 = 13. base: 13 - v7's re-send = 12.
RAW_EXPOSURES, BASE_EXPOSURES = 13, 12
# raw: v1 1, v3 2, v6 1, v7 1, v8 2 (same event_id, twice in 11-04's batch-0001), v9 1, v10 1,
# ghost 1: 10. base: 10 - v8's duplicate = 9.
RAW_CONVERSIONS, BASE_CONVERSIONS = 10, 9


@pytest.fixture(scope="module")
def lake(tmp_path_factory) -> Path:
    data_dir = tmp_path_factory.mktemp("experiments")
    write_experiment_landing_and_load_raw(data_dir)
    run("dbt", "build", "--full-refresh", *EXPERIMENT_WINDOW, data_dir=data_dir)
    return data_dir


def rows(lake: Path, sql: str) -> list[tuple]:
    with connect(lake) as con:
        return con.sql(sql).fetchall()


def counts(lake: Path) -> dict[str, int]:
    return {
        t: rows(lake, f"SELECT count(*) FROM lake.{t}")[0][0]
        for t in ["raw.exposures", "base.exposures", "raw.conversions", "base.conversions"]
    }


def test_the_app_files_replace_the_header_only_ones_on_the_revenue_days(lake: Path):
    """`landing.py fixture` adds no header-only app file where the experiment fixture has one:
    exposures 9 days + 11-02's batch-0002 = 10 files, conversions 9, all from the fixture."""
    landing = lake / "landing"
    for table, expected in [("exposures", 10), ("conversions", 9)]:
        landed = sorted(p.relative_to(landing / table) for p in (landing / table).rglob("*.csv"))
        fixture = ROOT / "tests" / "fixtures" / "experiments" / table
        assert len(landed) == expected, table
        assert landed == sorted(p.relative_to(fixture) for p in fixture.rglob("*.csv")), table
    # the revenue fixture is there too
    assert rows(lake, "SELECT count(*) FROM lake.base.invoice_lines") == [(6,)]


def test_raw_keeps_every_landed_row_and_base_one_per_event(lake: Path):
    assert counts(lake) == {
        "raw.exposures": RAW_EXPOSURES,
        "base.exposures": BASE_EXPOSURES,
        "raw.conversions": RAW_CONVERSIONS,
        "base.conversions": BASE_CONVERSIONS,
    }
    assert rows(
        lake, "SELECT event_id, count(*) FROM lake.raw.exposures GROUP BY 1 HAVING count(*) > 1"
    ) == [("exp_v7_1", 2)]
    assert rows(
        lake, "SELECT event_id, count(*) FROM lake.raw.conversions GROUP BY 1 HAVING count(*) > 1"
    ) == [("conv_v8_1", 2)]
    # rows per day after dedupe: exposures 4 / 5 / 2 / 1 on 11-01..11-04 (12); conversions
    # 1 / 2 / 2 / 2 on 11-01..11-04, then 11-08 (v10) and 11-09 (v6) 1 each (9); other days empty
    assert rows(
        lake, "SELECT event_date, count(*) FROM lake.base.exposures GROUP BY 1 ORDER BY 1"
    ) == [(date(2026, 11, d), n) for d, n in [(1, 4), (2, 5), (3, 2), (4, 1)]]
    assert rows(
        lake, "SELECT event_date, count(*) FROM lake.base.conversions GROUP BY 1 ORDER BY 1"
    ) == [(date(2026, 11, d), n) for d, n in [(1, 1), (2, 2), (3, 2), (4, 2), (8, 1), (9, 1)]]


def test_event_time_is_a_plain_utc_timestamp(lake: Path):
    assert rows(
        lake,
        "SELECT event_time, event_date, experiment, variant FROM lake.base.exposures "
        "WHERE visitor_id = 'v3'",
    ) == [(datetime(2026, 11, 1, 9, 0, 0), date(2026, 11, 1), "pricing_button_text", "try_it_free")]
    types = dict(
        rows(
            lake,
            "SELECT table_name, data_type FROM duckdb_columns() WHERE database_name = 'lake' "
            "AND schema_name = 'base' AND column_name = 'event_time'",
        )
    )
    assert types == {"exposures": "TIMESTAMP", "conversions": "TIMESTAMP"}
    # the last second of 11-09 stays on 11-09
    assert rows(
        lake, "SELECT event_time, event_date FROM lake.base.conversions WHERE visitor_id = 'v6'"
    ) == [(datetime(2026, 11, 9, 23, 59, 59), date(2026, 11, 9))]


def test_rebuilding_one_day_gives_the_same_rows(lake: Path):
    """11-02 holds v7's re-sent exposure: reload its raw day, rebuild only that day of base."""
    before = counts(lake)
    for table in ["exposures", "conversions"]:
        run(
            "python",
            str(ROOT / "packages/orchestration/raw_loader.py"),
            "load",
            table,
            "2026-11-02",
            data_dir=lake,
        )
    run(
        "dbt",
        "build",
        "--select",
        "base_exposures",
        "base_conversions",
        "--event-time-start",
        "2026-11-02",
        "--event-time-end",
        "2026-11-03",
        data_dir=lake,
    )
    assert (
        counts(lake)
        == before
        == {
            "raw.exposures": 13,
            "base.exposures": 12,
            "raw.conversions": 10,
            "base.conversions": 9,
        }
    )


def test_an_event_in_the_wrong_days_folder_fails_the_build(tmp_path: Path):
    """Independent of the fixture: an exposure at 11-03 00:00:01 filed under 11-02 is caught by
    the `event_time::date = event_date` test (the app files by the UTC day of event_time)."""
    folder = tmp_path / "landing" / "exposures" / "event_date=2026-11-02"
    folder.mkdir(parents=True)
    (folder / "batch-0001.csv").write_text(
        "event_id,event_time,experiment,variant,visitor_id\n"
        "e1,2026-11-03T00:00:01Z,pricing_button_text,control,v1\n"
    )
    run("python", str(ROOT / "packages/orchestration/raw_loader.py"), "load-all", "exposures",
        data_dir=tmp_path)  # fmt: skip
    built = run(
        "dbt",
        "build",
        "--select",
        "base_exposures",
        "--event-time-start",
        "2026-11-02",
        "--event-time-end",
        "2026-11-03",
        data_dir=tmp_path,
        check=False,
    )
    assert built.returncode != 0
    assert "FAIL 1 accepted_values_base_exposures_event_time_date_event_date" in built.stdout
