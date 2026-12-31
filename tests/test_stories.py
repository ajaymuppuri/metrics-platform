"""The stories that `make lake STORY=all` plants in the history, besides add_ons
(tests/test_generator.py). The size of each: a history with all of them, against one with all
but it.
"""

import csv
import os
import subprocess
import sys
from dataclasses import replace
from datetime import date, timedelta
from functools import cache

import pytest
from test_generator import AS_OF, GENERATOR, RUNNING, SMALL_ARGS, check_next_day, generator, saas

ENDS = [date(2026, 12, 27), date(2027, 3, 17)]


@cache
def with_stories(as_of: date, left_out: str = "") -> dict[str, list[dict]]:
    stories = ",".join(s for s in saas.STORIES if s != left_out)
    days = (as_of - RUNNING.start).days + 1
    return saas.simulate(replace(RUNNING, as_of=as_of, days=days, story=stories))


def count(tables: dict, first: date, last: date, org_id: str, kind: str, page="add_ons") -> int:
    """Purchases, page views or clicks of a unit ("" is every unit) from `first` to `last`."""
    orgs = {a["account_id"]: a["org_id"] for a in tables["accounts"]}
    table, column = "product_events", "event_date"
    if kind == "purchase":
        table, column = "purchases", "purchase_date"
    return sum(
        first <= r[column] <= last
        and org_id in ("", orgs[r["account_id"]])
        and (kind == "purchase" or (r["event_type"], r["page"]) == (kind, page))
        for r in tables[table]
    )


def test_all_means_every_story_and_the_order_of_names_does_not_matter(tmp_path):
    cfg = replace(RUNNING, accounts=60, as_of=date(2026, 10, 20), days=112)
    every = saas.simulate(replace(cfg, story="all"))
    assert every == saas.simulate(replace(cfg, story=",".join(saas.STORIES)))
    args = [*SMALL_ARGS, str(AS_OF), "--story"]
    generator(tmp_path, "generate", *args, "releases,add_ons")
    assert "not generating" in generator(
        tmp_path, "generate", "--if-empty", *args, "add_ons, releases"
    )
    unknown = subprocess.run(
        [sys.executable, str(GENERATOR), "generate", "--story", "nope"],
        env={**os.environ, "METRICS_DATA_DIR": str(tmp_path)},
        capture_output=True,
        text=True,
        check=False,
    )
    names = ", ".join(reversed(saas.STORIES))  # the same as all
    generator(tmp_path / "all", "generate", *args, names)
    assert "not generating" in generator(tmp_path / "all", "generate", "--if-empty", *args, "all")
    assert unknown.returncode != 0 and "nope isn't a story" in unknown.stderr


@pytest.mark.parametrize("as_of", ENDS)
def test_the_layout_takes_effect_slowly_and_ends_when_it_is_changed_back(as_of):
    told, without = with_stories(as_of), with_stories(as_of, "layout")
    start, back, week = date(2026, 8, 3), date(2026, 10, 5), timedelta(days=7)
    for kind in ("click", "purchase"):
        lost = []
        for n in range(9):
            days = (start + n * week, start + (n + 1) * week - timedelta(days=1))
            before = count(without, *days, "org_b", kind)
            lost.append(1 - count(told, *days, "org_b", kind) / before)
        assert sum(lost[:2]) / 2 < 0.2 < sum(lost[2:4]) / 2 < sum(lost[5:]) / 4 < 0.7, (kind, lost)
        assert sum(lost[5:]) / 4 > 0.5, (kind, lost)
        # before it, after it, and at the other units nothing is different
        for first, last, org_id in [
            (RUNNING.start, start - timedelta(days=1), ""),
            (back, as_of, ""),
            (RUNNING.start, as_of, "org_a"),
            (RUNNING.start, as_of, "org_c"),
        ]:
            assert count(told, first, last, org_id, kind) == count(
                without, first, last, org_id, kind
            )
    assert count(told, start, back, "org_b", "page_view") == count(
        without, start, back, "org_b", "page_view"
    )
    # Never three days in a row without a purchase: that would look like a gap.
    for n in range((back - start).days - 2):
        first = start + timedelta(days=n)
        assert count(told, first, first + timedelta(days=2), "org_b", "purchase"), first


@pytest.mark.parametrize("as_of", ENDS)
def test_two_gaps_hold_back_rows_and_nothing_else(as_of):
    told = with_stories(as_of)
    purchases, tracking = with_stories(as_of, "purchases_gap"), with_stories(as_of, "tracking_gap")
    orgs = {a["account_id"]: a["org_id"] for a in told["accounts"]}

    first, last = date(2026, 9, 28), date(2026, 9, 30)
    there = {r["purchase_id"] for r in told["purchases"]}
    held_back = [r for r in purchases["purchases"] if r["purchase_id"] not in there]
    assert {orgs[r["account_id"]] for r in held_back} == {"org_a"}
    assert {r["purchase_date"] for r in held_back} == {first, first + timedelta(days=1), last}
    assert count(told, first, last, "org_a", "purchase") == 0
    assert count(told, first, last, "org_a", "click") >= len(held_back) >= 9
    assert len(told["purchases"]) + len(held_back) == len(purchases["purchases"])

    first, last = date(2026, 10, 13), date(2026, 10, 15)
    held_back = [r for r in tracking["product_events"] if first <= r["event_date"] <= last]
    assert len({r["event_date"] for r in held_back}) == 3
    assert told["product_events"] == [
        r for r in tracking["product_events"] if not first <= r["event_date"] <= last
    ]
    assert count(told, first, last, "", "purchase") >= 9

    for table in set(told) - {"purchases", "product_changes"}:
        assert told[table] == purchases[table], table
    for table in set(told) - {"product_events", "product_changes"}:
        assert told[table] == tracking[table], table


@pytest.mark.parametrize("as_of", ENDS)
def test_reloads_multiply_dashboard_views_from_september_and_change_nothing_else(as_of):
    told, without = with_stories(as_of), with_stories(as_of, "reloads")
    first = date(2026, 9, 1)
    before = count(without, first, as_of, "", "page_view", "dashboard")
    assert 2.8 < count(told, first, as_of, "", "page_view", "dashboard") / before < 3.2
    more = {r["event_id"] for r in told["product_events"]}
    assert len(more) == len(told["product_events"])  # a reload has an id of its own
    extra = more - {r["event_id"] for r in without["product_events"]}
    reloads = [r for r in told["product_events"] if r["event_id"] in extra]
    assert {(r["event_type"], r["page"]) for r in reloads} == {("page_view", "dashboard")}
    assert min(r["event_date"] for r in reloads) == first
    assert all(r["event_time"].startswith(str(r["event_date"])) for r in reloads)
    assert len(without["product_events"]) + len(reloads) == len(told["product_events"])


def test_the_other_releases_change_nothing():
    told, without = with_stories(ENDS[0]), with_stories(ENDS[0], "releases")
    assert len(told["product_changes"]) == len(without["product_changes"]) + 4
    for table in set(told) - {"product_changes"}:
        assert told[table] == without[table], table


def test_a_drop_into_a_gap_brings_nothing_and_later_drops_do(tmp_path):
    args = ["--accounts", "300", "--story", "all", "--as-of", "2026-10-14"]
    generator(tmp_path, "generate", *args)
    generator(tmp_path, "drop", "--days", "2")
    rows = {
        day: sum(
            len(path.read_text().splitlines()) - 1
            for path in (tmp_path / "landing/product_events" / f"event_date={day}").glob("*.csv")
        )
        for day in ("2026-10-14", "2026-10-15", "2026-10-16")
    }
    assert rows["2026-10-14"] == rows["2026-10-15"] == 0 < rows["2026-10-16"], rows


def test_drops_bring_no_purchases_of_one_unit_until_its_gap_is_over(tmp_path):
    args = ["--accounts", "300", "--story", "all", "--as-of", "2026-09-28"]
    generator(tmp_path, "generate", *args)
    generator(tmp_path, "drop", "--days", "4")

    def rows(table: str, day: str) -> list[dict]:
        found = []
        for path in (tmp_path / "landing" / table).glob(f"event_date={day}/*.csv"):
            with path.open() as file:
                found += csv.DictReader(file)
        return found

    orgs = {r["account_id"]: r["org_id"] for r in rows("accounts", "*")}
    bought = {
        day: {orgs[r["account_id"]] for r in rows("purchases", day)}
        for day in ("2026-09-28", "2026-09-29", "2026-09-30", "2026-10-0[12]")
    }
    assert [day for day, units in bought.items() if "org_a" in units] == ["2026-10-0[12]"], bought
    assert set().union(*list(bought.values())[:3]) >= {"org_b"}, bought


def test_the_next_day_with_every_story():
    cfg = replace(RUNNING, accounts=200, story="all")
    for as_of in (date(2026, 9, 29), date(2026, 10, 4), date(2026, 10, 15)):
        check_next_day(replace(cfg, as_of=as_of, days=(as_of - RUNNING.start).days + 1))
