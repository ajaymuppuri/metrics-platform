"""make run FRESH=1: the wipe step (scripts/fresh.py) and the generator's default start."""

import importlib.util
import json
import subprocess
import sys
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("fresh", ROOT / "scripts" / "fresh.py")
fresh = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fresh)

GENERATOR = ROOT / "packages" / "generator" / "landing.py"


def touch(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("x")


def test_wipe_deletes_exactly_the_derived_data(tmp_path):
    data = tmp_path / "data"
    derived = [
        "landing/accounts/event_date=2026-11-01/batch-0001.csv",
        "lake/main/base/accounts/file.parquet",
        "catalog.sqlite",
        "catalog.sqlite-wal",
        "dagster_home/history/runs.db",
        "dagster_home/schedules/schedules.db",
        "dagster_home/.nux/nux.yaml",
        "dagster_home/storage/run/abc.db",
    ]
    kept = [
        "dagster_home/dagster.yaml",
        "clickhouse/.initialised",
        "clickhouse/data/part",
        "logs/dagster.log",
        "catalog.txt",  # not catalog.sqlite*
    ]
    for name in derived + kept:
        touch(data / name)
    venv = tmp_path / ".venv" / "bin" / "python"  # outside data/: never touched
    touch(venv)

    fresh.wipe(data)

    assert [n for n in derived if (data / n).exists()] == []
    assert [n for n in kept if not (data / n).exists()] == []
    assert (data / "dagster_home").is_dir() and venv.exists()


def test_wipe_on_an_empty_or_missing_data_folder(tmp_path):
    assert fresh.wipe(tmp_path / "nothing") == []
    (tmp_path / "data").mkdir()
    assert fresh.wipe(tmp_path / "data") == []


def test_last_full_month():
    # Mid-month: the month before. On the last day of a month: that month.
    assert fresh.last_full_month(date(2026, 12, 16)) == (date(2026, 11, 1), date(2026, 11, 30))
    assert fresh.last_full_month(date(2026, 11, 30)) == (date(2026, 11, 1), date(2026, 11, 30))
    assert fresh.last_full_month(date(2027, 1, 1)) == (date(2026, 12, 1), date(2026, 12, 31))


def test_generate_starts_on_lake_start_date_unless_days_is_given(tmp_path):
    def generate(name: str, *args: str) -> dict:
        subprocess.run(
            [sys.executable, str(GENERATOR), "generate", "--accounts", "20", *args],
            env={"METRICS_DATA_DIR": str(tmp_path / name), "PATH": ""},
            check=True,
            capture_output=True,
        )
        return json.loads((tmp_path / name / "landing" / "saas_config.json").read_text())

    # lake_start_date in dbt/dbt_project.yml is 2026-11-01: 2026-11-01 .. 2026-11-10 is 10 days.
    default = generate("default", "--as-of", "2026-11-10")
    assert (default["start"], default["days"]) == ("2026-11-01", 10)
    # An explicit --days wins: 3 days ending 2026-11-10 start on 2026-11-08.
    short = generate("short", "--as-of", "2026-11-10", "--days", "3")
    assert (short["start"], short["days"]) == ("2026-11-08", 3)
