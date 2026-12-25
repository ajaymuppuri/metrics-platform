"""`make lake EXPERIMENTS=sample` (`landing.py sample`): the hand-worked experiment fixture
(tests/fixtures/experiments/) delivered into the app's exposures and conversions folders.

The expected rows and counts are the ones the fixture's README and tests/test_experiments.py
work out by hand.
"""

import os
import subprocess
import sys
from pathlib import Path

from lakes import ROOT, connect, dbt_target

GENERATOR = ROOT / "packages" / "generator" / "landing.py"

# The fixture's files, listed by hand: one batch per day 11-01..11-09 for both tables, and a
# second exposures batch on 11-02 (v7's re-send). 10 + 9 = 19.
SAMPLE_FILES = sorted(
    [f"exposures/event_date=2026-11-0{d}/batch-0001.csv" for d in range(1, 10)]
    + ["exposures/event_date=2026-11-02/batch-0002.csv"]
    + [f"conversions/event_date=2026-11-0{d}/batch-0001.csv" for d in range(1, 10)]
)
# A history of 3 days, 11-01..11-03, so the sample's 11-04..11-09 are past its end.
SHORT = ("--accounts", "20", "--days", "3", "--as-of", "2026-11-03")
# Into that history: each sample file with rows on 11-01..11-03 comes after the generator's
# header-only batch-0001, so as batch 2 (11-02's two exposures files as 2 and 3). exposures
# 11-01, 11-02 x2, 11-03; conversions 11-01, 11-02, 11-03: 7 files.
DELIVERED_INTO_HISTORY = [
    "conversions/event_date=2026-11-01/batch-0002.csv",
    "conversions/event_date=2026-11-02/batch-0002.csv",
    "conversions/event_date=2026-11-03/batch-0002.csv",
    "exposures/event_date=2026-11-01/batch-0002.csv",
    "exposures/event_date=2026-11-02/batch-0002.csv",
    "exposures/event_date=2026-11-02/batch-0003.csv",
    "exposures/event_date=2026-11-03/batch-0002.csv",
]
EXPOSURES_HEADER = "event_id,event_time,experiment,variant,visitor_id"
APP_ROW = "e1,2026-11-02T10:00:00Z,pricing_button_text,control,x1"


def landing(data_dir: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess:
    env = {**os.environ, "METRICS_DATA_DIR": str(data_dir)}
    done = subprocess.run(
        [sys.executable, str(GENERATOR), *args],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert not check or done.returncode == 0, done.stderr
    return done


def files(data_dir: Path) -> dict[str, bytes]:
    """Every file in the landing folder, hidden ones too."""
    root = data_dir / "landing"
    return {str(p.relative_to(root)): p.read_bytes() for p in root.rglob("*") if p.is_file()}


def app_files(data_dir: Path) -> dict[str, bytes]:
    return {
        k: v for k, v in files(data_dir).items() if k.startswith(("exposures/", "conversions/"))
    }


def app_file(data_dir: Path, name: str, *rows: str) -> None:
    """An exposures file as the app might write it (LF line ends)."""
    path = data_dir / "landing" / "exposures" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(("\n".join([EXPOSURES_HEADER, *rows]) + "\n").encode())


def test_an_empty_landing_folder_gets_the_fixtures_files_and_generate_fills_the_rest(tmp_path):
    landing(tmp_path, "sample")
    fixture = ROOT / "tests" / "fixtures" / "experiments"
    assert sorted(files(tmp_path)) == SAMPLE_FILES
    assert files(tmp_path) == {name: (fixture / name).read_bytes() for name in SAMPLE_FILES}

    # 11 days of history: generate adds a header-only file only on 11-10 and 11-11
    landing(tmp_path, "generate", "--accounts", "20", "--days", "11", "--as-of", "2026-11-11")
    assert sorted(app_files(tmp_path)) == sorted(
        SAMPLE_FILES
        + [
            f"{t}/event_date=2026-11-{d}/batch-0001.csv"
            for t in ["exposures", "conversions"]
            for d in (10, 11)
        ]
    )
    before = files(tmp_path)
    landing(tmp_path, "sample")
    assert files(tmp_path) == before


def test_a_generated_history_gets_the_next_batch_and_no_file_changes(tmp_path):
    landing(tmp_path, "generate", *SHORT)
    before = files(tmp_path)
    landing(tmp_path, "sample")
    after = files(tmp_path)
    assert {k: after[k] for k in before} == before  # nothing edited or removed
    added = sorted(set(after) - set(before))
    # the 7 deliveries, and 11-04..11-09, which the history doesn't have: 6 days x 2 tables
    past_the_history = [f for f in SAMPLE_FILES if int(f.split("/")[1][-2:]) > 3]
    assert len(past_the_history) == 12
    assert added == sorted(DELIVERED_INTO_HISTORY + past_the_history)

    landing(tmp_path, "sample")  # again: nothing new
    assert files(tmp_path) == after


def test_drop_and_undrop_leave_the_sample_alone(tmp_path):
    landing(tmp_path, "generate", *SHORT)
    landing(tmp_path, "sample")
    sample = app_files(tmp_path)
    assert "Dropped batch 0002" in landing(tmp_path, "drop").stdout  # not after the sample's 3
    assert "Removed batch 0002" in landing(tmp_path, "undrop").stdout
    assert app_files(tmp_path) == sample


def refused(data_dir: Path, first_file: str) -> None:
    before = files(data_dir)
    done = landing(data_dir, "sample", check=False)
    assert done.returncode != 0
    assert str(data_dir / "landing" / first_file) in done.stderr
    assert "make lake-reset" in done.stderr
    assert files(data_dir) == before  # nothing written


def test_refuses_app_events(tmp_path):
    landing(tmp_path, "generate", *SHORT)
    app_file(tmp_path, "event_date=2026-11-02/batch-0002.csv", APP_ROW)
    app_file(tmp_path, "event_date=2026-11-03/batch-0002.csv", APP_ROW)
    refused(tmp_path, "exposures/event_date=2026-11-02/batch-0002.csv")


def test_refuses_a_header_only_batch_the_generator_did_not_write(tmp_path):
    """The app's empty batch for a day it ran: not batch-0001 with the generator's bytes."""
    app_file(tmp_path, "event_date=2026-11-20/batch-0001.csv")
    refused(tmp_path, "exposures/event_date=2026-11-20/batch-0001.csv")


def test_refuses_app_events_added_after_the_sample(tmp_path):
    landing(tmp_path, "sample")
    app_file(tmp_path, "event_date=2026-11-02/batch-0003.csv", APP_ROW)
    refused(tmp_path, "exposures/event_date=2026-11-02/batch-0003.csv")


def make_lake(data_dir: Path, *args: str) -> subprocess.CompletedProcess:
    """The build `make lake` runs, on a data folder of its own.

    SERVICES=false skips the "is Dagster running" check, which looks at this checkout, not at
    data_dir. dbt's artifacts go inside data_dir, and it builds only the days the fixtures use.
    """
    env = {
        **os.environ,
        "DBT_TARGET_PATH": str(dbt_target(data_dir)),
        "DBT_LOG_PATH": str(data_dir / "dbt_logs"),
        "DBT_EVENT_TIME_START": "2026-11-01",
        "DBT_EVENT_TIME_END": "2026-11-10",
    }
    for name in ["MAKEFLAGS", "MFLAGS", "MAKELEVEL", "EXPERIMENTS"]:  # from `make test`
        env.pop(name, None)
    command = ["make", "--no-print-directory", "lake-build", f"DATA={data_dir}", "SERVICES=false"]
    return subprocess.run(
        [*command, *args], cwd=ROOT, env=env, capture_output=True, text=True, check=False
    )


def test_make_refuses_an_unknown_value_before_writing_anything(tmp_path):
    done = make_lake(tmp_path / "data", "EXPERIMENTS=yes", "ACCOUNTS=20")
    assert done.returncode != 0
    assert "EXPERIMENTS=yes isn't known" in done.stdout + done.stderr
    assert not (tmp_path / "data").exists()


def test_make_refuses_app_events_before_generating(tmp_path):
    app_file(tmp_path, "event_date=2026-11-02/batch-0001.csv", APP_ROW)
    before = files(tmp_path)
    done = make_lake(tmp_path, "EXPERIMENTS=sample", "ACCOUNTS=20")
    assert done.returncode != 0 and "make lake-reset" in done.stderr
    assert files(tmp_path) == before  # not even the generator's history


def results(data_dir: Path) -> tuple[list, list]:
    with connect(data_dir) as con:
        per_variant = con.sql(
            "SELECT variant, count(*), count(*) FILTER (WHERE converted), "
            "count(*) FILTER (WHERE excluded) FROM lake.core_metrics.experiment_visitors "
            "GROUP BY 1 ORDER BY 1 NULLS LAST"
        ).fetchall()
        rows = con.sql(
            "SELECT visitor_id, variant, converted FROM lake.core_metrics.experiment_visitors "
            "ORDER BY 1"
        ).fetchall()
    return per_variant, rows


def test_make_lake_without_and_then_with_the_sample(tmp_path):
    """A short history (11-01..11-03): built without the flag, then with it, then again."""
    history = ("ACCOUNTS=20", "DAYS=3", "AS_OF=2026-11-03")
    done = make_lake(tmp_path, *history)
    assert done.returncode == 0, done.stdout[-3000:] + done.stderr[-3000:]
    assert results(tmp_path) == ([], [])

    # control: v1, v2, v6, v7, v10, converted v1, v6, v7. try_it_free: v3, v4, v8, v9,
    # converted v3, v8, v9. v5 saw both: NULL variant, excluded.
    expected = (
        [("control", 5, 3, 0), ("try_it_free", 4, 3, 0), (None, 1, 0, 1)],
        [
            ("v1", "control", True),
            ("v10", "control", False),
            ("v2", "control", False),
            ("v3", "try_it_free", True),
            ("v4", "try_it_free", False),
            ("v5", None, False),
            ("v6", "control", True),
            ("v7", "control", True),
            ("v8", "try_it_free", True),
            ("v9", "try_it_free", True),
        ],
    )
    landed = []
    for _ in range(2):
        done = make_lake(tmp_path, "EXPERIMENTS=sample", *history)
        assert done.returncode == 0, done.stdout[-3000:] + done.stderr[-3000:]
        assert results(tmp_path) == expected
        landed.append(files(tmp_path))
    assert landed[0] == landed[1]
