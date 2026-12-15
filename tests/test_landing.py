"""Landing folder (make lake / drop / undrop) and the raw loader.

The generator writes deterministic, messy batches; the loader replaces a day of
raw.spike_events with the rows in all of that day's files.
"""

import os
import subprocess
import sys
from datetime import date
from pathlib import Path

import duckdb
import pytest

ROOT = Path(__file__).resolve().parent.parent
GENERATOR = ROOT / "packages" / "generator" / "landing.py"
LOADER = ROOT / "packages" / "orchestration" / "raw_loader.py"


def generator(data_dir: Path, *args: str) -> str:
    env = {**os.environ, "METRICS_DATA_DIR": str(data_dir)}
    return subprocess.run(
        [sys.executable, str(GENERATOR), *args], env=env, capture_output=True, text=True, check=True
    ).stdout


def files(data_dir: Path) -> dict[str, str]:
    root = data_dir / "landing" / "spike_events"
    return {str(p.relative_to(root)): p.read_text() for p in sorted(root.glob("*/*.csv"))}


@pytest.fixture
def loader(tmp_path, monkeypatch):
    monkeypatch.setenv("METRICS_DATA_DIR", str(tmp_path))
    sys.path.insert(0, str(LOADER.parent))
    import raw_loader

    return raw_loader


def raw_rows(data_dir: Path) -> dict[str, int]:
    with duckdb.connect() as con:
        con.sql(f"ATTACH 'ducklake:sqlite:{data_dir}/catalog.sqlite' AS lake (READ_ONLY)")
        rows = con.sql(
            "SELECT event_date::varchar, count(*) FROM lake.raw.spike_events GROUP BY 1"
        ).fetchall()
    return dict(rows)


def test_init_writes_the_starting_history_as_batches(tmp_path):
    generator(tmp_path, "init")
    assert sorted(files(tmp_path)) == [
        "event_date=2026-11-01/batch-0001.csv",
        "event_date=2026-11-01/batch-0002.csv",  # event 3 re-sent in batch 2
        "event_date=2026-11-02/batch-0001.csv",
        "event_date=2026-11-03/batch-0002.csv",
        "event_date=2026-11-04/batch-0002.csv",
        "event_date=2026-11-05/batch-0003.csv",
    ]
    assert "already has" in generator(tmp_path, "init")  # running it again changes nothing


def test_drop_is_deterministic_and_undrop_removes_the_batch(tmp_path):
    a, b = tmp_path / "a", tmp_path / "b"
    for d in (a, b):
        generator(d, "init")
        generator(d, "drop")
    assert files(a) == files(b)  # same batch number -> same files

    new = {k for k in files(a) if "batch-0004" in k}
    assert "event_date=2026-11-06/batch-0004.csv" in new  # the next day
    assert any(k < "event_date=2026-11-06" for k in new)  # plus late rows for earlier days

    out = generator(a, "undrop")
    assert "Removed batch 0004" in out
    assert not any("batch-0004" in k for k in files(a))
    assert not (a / "landing" / "spike_events" / "event_date=2026-11-06").exists()


def test_loading_a_day_replaces_it_from_its_files(tmp_path, loader):
    generator(tmp_path, "init")
    for day in loader.landed_days("spike_events"):
        loader.load_day("spike_events", day)
    assert raw_rows(tmp_path) == {
        "2026-11-01": 4,
        "2026-11-02": 3,
        "2026-11-03": 4,
        "2026-11-04": 2,
        "2026-11-05": 3,
    }

    generator(tmp_path, "drop", "--date", "2026-11-02")
    added = (
        len(
            (tmp_path / "landing/spike_events/event_date=2026-11-02/batch-0004.csv")
            .read_text()
            .splitlines()
        )
        - 1
    )
    loader.load_day("spike_events", date(2026, 11, 2))
    assert raw_rows(tmp_path)["2026-11-02"] == 3 + added

    generator(tmp_path, "undrop")
    loader.load_day("spike_events", date(2026, 11, 2))
    assert raw_rows(tmp_path)["2026-11-02"] == 3  # back to the starting history


def test_a_day_with_no_files_left_is_emptied(tmp_path, loader):
    generator(tmp_path, "init")
    generator(tmp_path, "drop", "--late", "0")  # only a new day, 2026-11-06
    loader.load_day("spike_events", date(2026, 11, 6))
    assert raw_rows(tmp_path).get("2026-11-06", 0) > 0

    generator(tmp_path, "undrop")
    loader.load_day("spike_events", date(2026, 11, 6))
    assert "2026-11-06" not in raw_rows(tmp_path)


def test_rows_in_the_wrong_day_folder_are_rejected(tmp_path, loader):
    folder = tmp_path / "landing" / "spike_events" / "event_date=2026-11-01"
    folder.mkdir(parents=True)
    (folder / "batch-0001.csv").write_text(
        "event_id,event_date,plan_tier,amount_eur,_batch\n1,2026-11-02,pro,49,1\n"
    )
    with pytest.raises(ValueError, match="doesn't match its folder"):
        loader.load_day("spike_events", date(2026, 11, 1))


def test_fixture_copies_the_revenue_files_into_an_empty_landing_folder(tmp_path):
    out = generator(tmp_path, "fixture")
    assert "17 files" in out
    landed = sorted(
        str(p.relative_to(tmp_path / "landing")) for p in (tmp_path / "landing").glob("*/*/*")
    )
    assert len(landed) == 17
    assert (
        "chargebacks/event_date=2026-11-01/batch-0002.csv" in landed
    )  # filed under the payment date
    assert "organizations/full/batch-0001.csv" in landed
    assert not any(name.startswith(".") or name.endswith(".tmp") for name in landed)
    again = subprocess.run(
        [sys.executable, str(GENERATOR), "fixture"],
        env={**os.environ, "METRICS_DATA_DIR": str(tmp_path)},
        capture_output=True,
        text=True,
        check=False,
    )
    assert again.returncode != 0 and "make lake-reset" in again.stderr
