"""The SaaS generator (packages/generator/saas.py and the generate / drop commands).

Generated data can't have hand-worked totals, so these check invariants on a small
config (20 accounts, 14 days, fixed as_of) and the default one.
"""

import csv
import json
import os
import shutil
import subprocess
import sys
from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal
from functools import cache
from itertools import pairwise
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
GENERATOR = ROOT / "packages" / "generator" / "landing.py"
sys.path.insert(0, str(GENERATOR.parent))
import saas

AS_OF = date(2026, 3, 31)
SMALL = saas.Config(seed=42, accounts=20, days=14, as_of=AS_OF)
# What `make lake` generates on 27 December 2026 (ADR-0016), without a story.
RUNNING = saas.Config(
    accounts=1000,
    days=180,
    as_of=date(2026, 12, 27),
    start=date(2026, 7, 1),
    opened=date(2025, 7, 1),
)
SMALL_ARGS = ["--accounts", "20", "--days", "14", "--as-of"]
SMALL_ARGS_100 = ["--accounts", "100", "--days", "60", "--as-of"]


@cache
def default_tables() -> dict[str, list[dict]]:
    """The default config (seed 42, 500 accounts, 180 days), simulated once per process.
    Tests only read it."""
    return saas.simulate(saas.Config(as_of=AS_OF))


def generator(data_dir: Path, *args: str) -> str:
    env = {**os.environ, "METRICS_DATA_DIR": str(data_dir)}
    return subprocess.run(
        [sys.executable, str(GENERATOR), *args], env=env, capture_output=True, text=True, check=True
    ).stdout


def landing(data_dir: Path) -> dict[str, str]:
    root = data_dir / "landing"
    return {str(p.relative_to(root)): p.read_text() for p in sorted(root.glob("*/*/*.csv"))}


def day_files(data_dir: Path, day: date) -> dict[str, str]:
    """The files for one day, without the batch number in the name."""
    return {
        f"{p.parent.parent.name}/{p.parent.name}": p.read_text()
        for p in sorted((data_dir / "landing").glob(f"*/event_date={day}/batch-*.csv"))
    }


def test_same_seed_gives_identical_files_and_another_seed_differs(tmp_path):
    for name, seed in [("a", "42"), ("b", "42"), ("c", "7")]:
        generator(tmp_path / name, "generate", *SMALL_ARGS, str(AS_OF), "--seed", seed)
    assert landing(tmp_path / "a") == landing(tmp_path / "b")
    assert landing(tmp_path / "a") != landing(tmp_path / "c")


def test_generate_writes_every_table_as_batch_1_and_refuses_a_second_time(tmp_path):
    generator(tmp_path, "generate", *SMALL_ARGS, str(AS_OF))
    files = landing(tmp_path)
    for table in ["organizations", "countries", "plans"]:
        assert f"{table}/full/batch-0001.csv" in files
    assert f"fx_rates/event_date={AS_OF}/batch-0001.csv" in files
    assert f"fx_rates/event_date={AS_OF - timedelta(days=13)}/batch-0001.csv" in files
    assert not any("batch-0002" in name for name in files)
    again = subprocess.run(
        [sys.executable, str(GENERATOR), "generate"],
        env={**os.environ, "METRICS_DATA_DIR": str(tmp_path)},
        capture_output=True,
        text=True,
        check=False,
    )
    assert again.returncode != 0 and "make lake-reset" in again.stderr


def test_reference_data_is_fixed():
    tables = saas.simulate(SMALL)
    assert [o["org_id"] for o in tables["organizations"]] == [
        "acme_group",
        "org_a",
        "org_b",
        "org_c",
    ]
    assert len(tables["countries"]) == 12
    assert {c["region"] for c in tables["countries"]} == {
        "DACH",
        "Western Europe",
        "Southern Europe",
        "North America",
        "APAC",
    }
    plans = {p["plan_id"]: p for p in tables["plans"]}
    assert len(plans) == 18  # 3 tiers x 2 intervals x 3 currencies
    assert plans["pro_monthly_eur"]["list_price"] == Decimal(49)
    assert plans["pro_annual_usd"]["list_price"] == Decimal(590)  # 10 x 59
    assert plans["enterprise_monthly_inr"]["list_price"] == Decimal(39999)
    assert plans["enterprise_annual_inr"]["list_price"] == Decimal(399990)


def test_referential_integrity_and_plan_currency():
    tables = saas.simulate(SMALL)
    orgs = {o["org_id"]: o for o in tables["organizations"]}
    countries = {c["country_code"] for c in tables["countries"]}
    plans = {p["plan_id"]: p for p in tables["plans"]}
    accounts = {a["account_id"]: a for a in tables["accounts"]}
    assert len(accounts) == 20
    for a in accounts.values():
        assert a["org_id"] in orgs and a["org_id"] != "acme_group"
        assert a["country_code"] in countries
        assert a["payment_method"] in {"card", "sepa", "bank_transfer"}
        if a["payment_method"] == "sepa":
            assert orgs[a["org_id"]]["currency"] == "EUR"
    subs = tables["subscriptions"]
    for s in subs:
        account = accounts[s["account_id"]]
        assert plans[s["plan_id"]]["currency"] == orgs[account["org_id"]]["currency"]
        assert s["started_date"] >= account["created_date"]
    firsts = {
        s["account_id"]
        for s in subs
        if s["started_date"] == accounts[s["account_id"]]["created_date"]
    }
    assert firsts == set(accounts)  # every account starts a subscription on its created date


def test_fx_rates_cover_every_day_once_per_currency():
    tables = saas.simulate(SMALL)
    rates = tables["fx_rates"]
    days = [AS_OF - timedelta(days=n) for n in range(13, -1, -1)]
    assert sorted((r["rate_date"], r["currency"]) for r in rates) == sorted(
        (d, c) for d in days for c in ["EUR", "USD", "INR"]
    )
    assert {r["eur_per_unit"] for r in rates if r["currency"] == "EUR"} == {Decimal(1)}
    for currency, base in [("USD", 0.92), ("INR", 0.011)]:
        series = [float(r["eur_per_unit"]) for r in rates if r["currency"] == currency]
        assert all(abs(b / a - 1) <= 0.0051 for a, b in pairwise(series))
        assert all(abs(x / base - 1) < 0.25 for x in series)


def test_default_config_cross_border_share_and_size():
    tables = default_tables()
    accounts = tables["accounts"]
    assert len(accounts) == 500
    assert len(tables["fx_rates"]) == 180 * 3
    assert (
        sum(a["created_date"] == AS_OF - timedelta(days=179) for a in accounts) > 50
    )  # day 1 has customers
    regions = {c["country_code"]: c["region"] for c in tables["countries"]}
    home = {"DACH": "org_a", "Western Europe": "org_a", "Southern Europe": "org_a"}
    home |= {"North America": "org_b", "APAC": "org_c"}
    cross = sum(home[regions[a["country_code"]]] != a["org_id"] for a in accounts) / 500
    # 10% by design; with 500 accounts one standard deviation is 1.3 points, so 5% to 15% is safe.
    assert 0.05 <= cross <= 0.15
    assert {s["plan_id"] for s in tables["subscriptions"]} <= {
        p["plan_id"] for p in tables["plans"]
    }


@pytest.mark.parametrize("accounts", [1, 2, 3, 7, 60])
def test_accounts_produces_exactly_that_many_and_day_one_has_customers(accounts):
    """N accounts for every N >= 1, and the first day always gets at least one.

    Day 1 takes what the seeded draws for the other days leave of N, and the draws are
    capped at N - 1 in total. By hand: N=1 -> every other day gets 0, day 1 gets 1;
    N=2 -> at most 1 on the other days, so day 1 gets at least 1; and so on up to N=60.
    The draws themselves are seeded, so only the totals are asserted.
    """
    cfg = saas.Config(seed=42, accounts=accounts, days=46, as_of=date(2026, 12, 16))
    created = [a["created_date"] for a in saas.simulate(cfg)["accounts"]]
    assert len(created) == accounts
    assert created.count(cfg.start) >= 1
    assert all(cfg.start <= d <= cfg.as_of for d in created)


def test_a_one_day_history_puts_every_account_on_day_one():
    cfg = saas.Config(seed=42, accounts=5, days=1, as_of=AS_OF)
    assert {a["created_date"] for a in saas.simulate(cfg)["accounts"]} == {cfg.start}


def test_new_accounts_on_a_day_do_not_depend_on_as_of():
    """drop extends the window, so a day's draws must not change when as_of moves.

    as_of doesn't enter the draws at all (days, start and seed fix them), so this guards against
    it being added; k=13 is the last window day (capped) and k=14 the first uncapped one.
    """
    later = saas.Config(42, 20, 14, AS_OF + timedelta(days=1), start=SMALL.start)
    for k in range(1, 15):
        day = SMALL.start + timedelta(days=k)
        assert saas._new_accounts_on(SMALL, day) == saas._new_accounts_on(later, day)
    day = AS_OF + timedelta(days=1)
    extended = saas.simulate(SMALL, through=day)["fx_rates"]
    assert [r for r in extended if r["rate_date"] == day] == [
        r for r in saas.simulate(later)["fx_rates"] if r["rate_date"] == day
    ]


def test_drop_writes_the_next_day_as_a_full_generation_would(tmp_path):
    day = AS_OF + timedelta(days=1)
    generator(tmp_path / "drop", "generate", *SMALL_ARGS, str(AS_OF))
    out = generator(tmp_path / "drop", "drop")
    changed = out.split("Days changed: ")[1].splitlines()[0].split(", ")
    folders = {
        p.parent.name.split("=")[1] for p in (tmp_path / "drop/landing").glob("*/*/batch-0002.csv")
    }
    assert changed == sorted(folders) and str(day) in changed
    generator(tmp_path / "full", "generate", *SMALL_ARGS, str(day), "--start", str(SMALL.start))
    dropped, generated = day_files(tmp_path / "drop", day), day_files(tmp_path / "full", day)
    assert "fx_rates/event_date=" + str(day) in dropped
    # generate also writes header-only exposures and conversions files for the app's tables on
    # every day; drop doesn't (ADR-0009). Everything else is the same.
    app = {f"{t}/event_date={day}" for t in ("exposures", "conversions")}
    assert app <= set(generated) and not app & set(dropped)
    assert dropped == {k: v for k, v in generated.items() if k not in app}
    assert (tmp_path / "drop/landing/fx_rates" / f"event_date={day}" / "batch-0002.csv").exists()


def check_next_day(cfg: saas.Config) -> None:
    day = cfg.as_of + timedelta(days=1)
    landed = saas.simulate(cfg)
    dropped = saas.simulate(cfg, through=day)
    full = saas.simulate(replace(cfg, as_of=day))
    assert dropped == full
    for table, rows in landed.items():  # drop leaves what is already landed unchanged
        assert dropped[table][: len(rows)] == rows
    assert dropped["fx_rates"][-3:] == [r for r in full["fx_rates"] if r["rate_date"] == day]


def test_next_day_equals_a_full_generation_with_the_same_start():
    for seed in range(42, 52):
        check_next_day(saas.Config(seed, 20, 14, AS_OF))


@pytest.mark.parametrize("accounts", [1, 2, 3])
@pytest.mark.parametrize("seed", [44, 46, 47])
def test_next_day_when_the_account_cap_binds(accounts, seed):
    cfg = saas.Config(seed, accounts, 14, AS_OF)
    drawn = [saas._drawn_accounts_on(cfg, cfg.start + timedelta(days=k)) for k in range(1, 14)]
    assert drawn != saas._window_accounts(cfg)  # the cap changes at least one day's draw
    check_next_day(cfg)


def test_next_day_with_the_default_number_of_accounts():
    # The default 500 accounts over 60 of the default 180 days: the property doesn't depend on
    # the history length, and this is about 3 times cheaper than the whole default size.
    check_next_day(saas.Config(accounts=500, days=60, as_of=AS_OF))


def test_next_day_of_a_business_that_opened_before_the_history():
    check_next_day(replace(RUNNING, accounts=200, days=60, as_of=date(2026, 8, 29)))


def test_a_running_business_has_no_launch_day():
    tables = december(None)
    start = RUNNING.start
    created = [a["created_date"] for a in tables["accounts"]]
    assert len(created) == 1000
    assert min(created) == RUNNING.opened
    assert 600 < sum(d < start for d in created) < 700
    rate = {(r["rate_date"], r["currency"]): r["eur_per_unit"] for r in tables["fx_rates"]}
    billed: dict[date, Decimal] = {}
    for line in tables["invoice_lines"]:
        day = line["invoice_date"]
        eur = (line["amount"] - line["discount_amount"]) * rate[day, line["currency"]]
        billed[day] = billed.get(day, Decimal(0)) + eur
    for month in range(7, 12):
        of_month = [v for d, v in billed.items() if d.month == month]
        assert max(of_month) < sum(of_month) / 5, month


def test_no_money_or_product_use_from_before_the_history():
    tables = december(None)
    for table, column in [
        ("invoice_lines", "invoice_date"),
        ("purchases", "purchase_date"),
        ("payments", "payment_date"),
        ("refunds", "refund_date"),
        ("credits", "credit_date"),
        ("chargebacks", "payment_date"),
        ("product_events", "event_date"),
    ]:
        assert min(r[column] for r in tables[table]) >= RUNNING.start, table
    payments = {p["payment_id"] for p in tables["payments"]}
    assert {c["payment_id"] for c in tables["chargebacks"]} <= payments


def test_earlier_accounts_and_subscriptions_are_in_the_first_days_files(tmp_path):
    generator(tmp_path, "generate", "--accounts", "60", "--as-of", "2026-07-03")
    for table, column in (("accounts", "created_date"), ("subscriptions", "started_date")):
        folders = sorted((tmp_path / "landing" / table).iterdir())
        assert [f.name for f in folders] == [f"event_date=2026-07-0{n}" for n in (1, 2, 3)]
        with (folders[0] / "batch-0001.csv").open() as file:
            dates = [row[column] for row in csv.DictReader(file)]
        assert min(dates) == "2025-07-01" and len(dates) > 30, table  # with their own dates


def test_a_drop_on_a_running_business_equals_a_full_generation(tmp_path):
    args = ["--accounts", "60", "--as-of"]
    generator(tmp_path / "drop", "generate", *args, "2026-07-10")
    generator(tmp_path / "drop", "drop")
    # A full generation of a day later spreads the accounts over one day more, so it is
    # simulated with the drop's own settings.
    cfg = replace(RUNNING, accounts=60, days=10, as_of=date(2026, 7, 10))
    day = date(2026, 7, 11)
    want = saas.simulate(cfg, through=day)
    for table, key in (("product_events", "event_id"), ("subscriptions", "subscription_id")):
        column = "event_date" if table == "product_events" else "changed_date"
        path = tmp_path / "drop/landing" / table / f"event_date={day}" / "batch-0002.csv"
        with path.open() as file:
            landed = [row[key] for row in csv.DictReader(file)]
        assert landed == [r[key] for r in want[table] if r[column] == day], table


def test_make_lake_refuses_a_default_history_from_another_start(tmp_path):
    """Whatever this call asks for: it is about how the history there was made."""
    small = ["--accounts", "20", "--days", "3", "--as-of", "2026-11-03"]
    generator(tmp_path, "generate", *small)
    assert "not generating" in generator(tmp_path, "generate", "--if-empty")  # asked for by --days
    config = tmp_path / "landing" / "saas_config.json"
    saved = json.loads(config.read_text())
    del saved["opened"]  # as before ADR-0016
    config.write_text(json.dumps(saved))
    again = [sys.executable, str(GENERATOR), "generate", "--if-empty", "--days", "3"]
    env = {**os.environ, "METRICS_DATA_DIR": str(tmp_path)}
    refused = subprocess.run(again, env=env, capture_output=True, text=True, check=False)
    assert refused.returncode != 0
    assert "from 2026-11-01, but the lake starts on 2026-07-01" in refused.stderr
    assert "make lake-reset" in refused.stderr


def test_money_is_consistent():
    tables = default_tables()
    accounts = {a["account_id"]: a for a in tables["accounts"]}
    orgs = {o["org_id"]: o["currency"] for o in tables["organizations"]}
    plan_of = {s["subscription_id"]: s["plan_id"] for s in tables["subscriptions"]}
    sub_account = {s["subscription_id"]: s["account_id"] for s in tables["subscriptions"]}
    sub_of = {s["subscription_id"]: s for s in tables["subscriptions"]}  # latest row wins
    plans = {p["plan_id"]: p for p in tables["plans"]}
    lines = tables["invoice_lines"]
    assert len(lines) > 500
    for line in lines:
        account = accounts[line["account_id"]]
        assert orgs[account["org_id"]] == line["currency"]
        assert line["invoice_date"] >= account["created_date"]
        assert 0 <= line["discount_amount"] < line["amount"]
        assert sub_account[line["subscription_id"]] == line["account_id"]
        sub = sub_of[line["subscription_id"]]
        assert line["invoice_date"] >= sub["started_date"]
        if sub["cancelled_date"]:
            assert line["invoice_date"] <= sub["cancelled_date"]
        plan = plans[plan_of[line["subscription_id"]]]
        assert plan["currency"] == line["currency"] and plan["list_price"] == line["amount"]
    discounted = sum(line["discount_amount"] > 0 for line in lines) / len(lines)
    assert 0.08 <= discounted <= 0.22  # 15% by design
    pct = [line["discount_amount"] / line["amount"] for line in lines if line["discount_amount"]]
    assert all(Decimal("0.0999") <= p <= Decimal("0.3001") for p in pct)
    # One invoice per subscription per billing anniversary: no duplicates.
    assert len({(l["subscription_id"], l["invoice_date"]) for l in lines}) == len(lines)


def test_payments_match_invoices_and_purchases_one_to_one():
    tables = default_tables()
    accounts = {a["account_id"]: a for a in tables["accounts"]}
    due = {}
    for line in tables["invoice_lines"]:
        due[line["invoice_id"]] = ("invoice", line)
    assert len(due) == len(tables["invoice_lines"])  # one line per invoice
    for p in tables["purchases"]:
        assert p["amount"] > 0 and p["product"] in saas.PRODUCTS
        due[p["purchase_id"]] = ("purchase", p)
    payments = tables["payments"]
    assert sorted(p["source_id"] for p in payments) == sorted(due)
    for pay in payments:
        kind, source = due[pay["source_id"]]
        assert pay["source_type"] == kind and pay["account_id"] == source["account_id"]
        assert pay["currency"] == source["currency"]
        assert pay["amount"] == source["amount"] - source.get("discount_amount", 0)
        assert pay["payment_date"] == source.get("invoice_date", source.get("purchase_date"))
        assert pay["method"] == accounts[pay["account_id"]]["payment_method"]
    # purchases per account-month, over every account's age (cancelled ones included)
    account_months = sum((AS_OF - a["created_date"]).days + 1 for a in tables["accounts"]) / 30
    per_month = len(tables["purchases"]) / account_months
    assert 0.2 <= per_month <= 0.6  # 0.2 to 0.6 by tier, mostly starter and pro


def test_refunds_and_credits_are_bounded_and_some_arrive_late():
    tables = default_tables()
    paid = {p["source_id"]: p for p in tables["payments"]}
    refunds, credits = tables["refunds"], tables["credits"]
    assert len(refunds) > 20 and len(credits) > 5
    for r in refunds:
        pay = paid[r["source_id"]]
        assert 0 < r["amount"] <= pay["amount"] and r["currency"] == pay["currency"]
        assert r["source_type"] == pay["source_type"]
        assert pay["payment_date"] <= r["refund_date"] <= pay["payment_date"] + timedelta(14)
    assert len({r["source_id"] for r in refunds}) == len(refunds)
    for table, date_column, max_late in [
        (refunds, "refund_date", 14),
        (credits, "credit_date", 7),
    ]:
        late = [(r["arrival_date"] - r[date_column]).days for r in table]
        assert min(late) == 0 and 0 < max(late) <= max_late
        assert 0.3 <= sum(d > 0 for d in late) / len(late) <= 0.7
        assert all(r["arrival_date"] <= AS_OF for r in table)
    assert all(0 < c["amount"] for c in credits)
    refunded = len(refunds) / (len(tables["invoice_lines"]) + len(tables["purchases"]))
    assert 0.02 <= refunded <= 0.06  # 3% of invoice lines, 5% of purchases


@pytest.mark.parametrize(
    ("seed", "table", "day", "row_id"),
    [
        # 100 accounts, 60 days, as_of 2026-03-31: each row is dated before 2026-04-01 (the drop
        # day) but arrives on it. Found by trying seeds; a change to the generator may move them.
        (7, "refunds", "2026-03-22", "ref_inv_20260226_001_2_20260316"),
        (29, "credits", "2026-03-31", "cr_20260304_001_20260331"),
    ],
)
def test_drop_writes_late_rows_into_earlier_folders_and_lists_those_days(
    tmp_path, seed, table, day, row_id
):
    generator(tmp_path, "generate", *SMALL_ARGS_100, str(AS_OF), "--seed", str(seed))
    out = generator(tmp_path, "drop")
    changed = out.split("Days changed: ")[1].splitlines()[0].split(", ")
    assert changed[-1] == "2026-04-01"
    folder = tmp_path / "landing" / table / f"event_date={day}"
    assert day in changed
    assert row_id in (folder / "batch-0002.csv").read_text()
    first = folder / "batch-0001.csv"  # may not exist: no row that day arrived on time
    assert not first.exists() or row_id not in first.read_text()
    check_next_day(saas.Config(seed, 100, 60, AS_OF))


def test_undrop_deletes_the_last_batch_of_every_table(tmp_path):
    generator(tmp_path, "generate", *SMALL_ARGS, str(AS_OF))
    before = landing(tmp_path)
    generator(tmp_path, "drop")
    assert any("batch-0002" in name for name in landing(tmp_path))
    generator(tmp_path, "undrop")
    assert landing(tmp_path) == before
    assert "last batch 0001" in generator(tmp_path, "status")
    assert "accounts" in generator(tmp_path, "status")


def test_feed_is_messy_but_clean_after_normalising(tmp_path):
    generator(tmp_path, "generate", "--days", "180", "--as-of", str(AS_OF))
    plans = (tmp_path / "landing/plans/full/batch-0001.csv").read_text()
    fx = "".join(p.read_text() for p in (tmp_path / "landing/fx_rates").glob("*/*.csv"))
    currencies = {line.split(",")[1] for line in fx.splitlines()[1:] if line[0].isdigit()}
    assert len(currencies) > 3  # EUR / eur / " EUR" ...
    assert {c.strip().upper() for c in currencies} == {"EUR", "USD", "INR"}
    assert plans.count("\n") == 19


def test_chargebacks_follow_card_payments_and_their_lifecycle():
    tables = default_tables()
    paid = {p["payment_id"]: p for p in tables["payments"]}
    by_id: dict[str, list[dict]] = {}
    for row in tables["chargebacks"]:
        by_id.setdefault(row["chargeback_id"], []).append(row)
    assert len(by_id) >= 10
    for rows in by_id.values():
        opened = [r for r in rows if r["status"] == "opened"]
        resolved = [r for r in rows if r["status"] != "opened"]
        assert len(opened) == 1 and len(resolved) <= 1  # at most one resolution
        pay = paid[opened[0]["payment_id"]]
        assert pay["method"] == "card"  # only card payments are disputed
        for r in rows:
            assert (r["payment_id"], r["account_id"]) == (pay["payment_id"], pay["account_id"])
            assert r["amount"] == pay["amount"] and r["currency"] == pay["currency"]
            assert r["arrival_date"] == r["status_date"] <= AS_OF
            assert r["payment_date"] == pay["payment_date"]  # filed under the payment's date
        assert opened[0]["fee"] == Decimal(saas.CHARGEBACK_FEE[pay["currency"]])
        assert pay["payment_date"] + timedelta(7) <= opened[0]["status_date"]
        assert opened[0]["status_date"] <= pay["payment_date"] + timedelta(56)
        if resolved:
            gap = resolved[0]["status_date"] - opened[0]["status_date"]
            assert resolved[0]["status"] in {"won", "lost"} and resolved[0]["fee"] == 0
            assert timedelta(14) <= gap <= timedelta(42)
    assert saas.CHARGEBACK_FEE == {"EUR": 15, "USD": 15, "INR": 1200}


def test_chargeback_shares_over_many_card_payments():
    # 20,000 synthetic card payments (deterministic ids), so about 200 are disputed.
    # Disputed share 1%, tested 0.8-1.2% (about 3 sd = 0.2 points); lost share of
    # resolutions 60%, tested 49-71% (about 3 sd = 11 points at n = 200).
    payments = [
        {
            "payment_id": f"pay_{i:06d}",
            "account_id": "acc_1",
            "method": "card",
            "currency": "EUR",
            "amount": Decimal("100.00"),
            "payment_date": date(2025, 1, 1),
        }
        for i in range(20_000)
    ]
    rows = saas._chargebacks(42, payments)
    disputed = len({r["chargeback_id"] for r in rows})
    lost = sum(r["status"] == "lost" for r in rows)
    resolved = sum(r["status"] != "opened" for r in rows)
    assert resolved == disputed
    assert 0.008 <= disputed / len(payments) <= 0.012
    assert 0.49 <= lost / resolved <= 0.71


def test_some_disputes_are_still_open_at_the_end_of_the_window():
    tables = default_tables()
    rows = tables["chargebacks"]
    done = {r["chargeback_id"] for r in rows if r["status"] != "opened"}
    assert any(r["status"] == "opened" and r["chargeback_id"] not in done for r in rows)
    assert done


def test_drop_files_the_resolution_of_an_old_dispute_under_the_payment_date(tmp_path):
    # 100 accounts, 100 days, seed 97, as_of 2026-03-31: the payment dated 2026-02-04 is lost on
    # 2026-04-01 (the drop day). Found by trying seeds; a change to the generator may move it.
    generator(
        tmp_path,
        "generate",
        "--accounts",
        "100",
        "--days",
        "100",
        "--as-of",
        str(AS_OF),
        "--seed",
        "97",
    )
    opened = tmp_path / "landing/chargebacks/event_date=2026-02-04/batch-0001.csv"
    first = "".join(
        p.read_text() for p in (tmp_path / "landing/chargebacks").glob("*/batch-0001.csv")
    )
    assert "cb_inv_20260104_001_1_20260204" in opened.read_text()  # filed under the payment date
    assert "cb_inv_20260104_001_1_20260204,pay_inv_20260104_001_1_20260204" in first  # opened
    out = generator(tmp_path, "drop")
    assert "chargebacks/event_date=2026-02-04/batch-0002.csv" in out
    # The drop day has a header-only batch (one line), no row for the old dispute.
    day_file = tmp_path / "landing/chargebacks/event_date=2026-04-01/batch-0002.csv"
    assert len(day_file.read_text().splitlines()) == 1
    assert "2026-02-04" in out.split("Days changed:")[1]
    text = (tmp_path / "landing/chargebacks/event_date=2026-02-04/batch-0002.csv").read_text()
    row = next(line for line in text.splitlines() if "cb_inv_20260104_001_1_20260204" in line)
    cells = row.split(
        ","
    )  # chargeback_id, payment_id, account_id, payment_date, status_date, status
    assert cells[3] == "2026-02-04" and cells[4] == "2026-04-01"
    assert cells[5].strip().lower() == "lost"
    check_next_day(saas.Config(97, 100, 100, AS_OF))


# Product use and the planted story (ADR-0014)

NOV_1, DEC_7 = date(2026, 11, 1), date(2026, 12, 7)


@cache
def december(story: str | None) -> dict[str, list[dict]]:
    """The history of `make lake`, ending on Sunday 27 December 2026."""
    return saas.simulate(replace(RUNNING, story=story))


def per_week(tables: dict, org_id: str, table: str, kind: str = "") -> list[int]:
    """Purchases, or add-ons events of one type, per week from Monday 9 November (7 weeks)."""
    orgs = {a["account_id"]: a["org_id"] for a in tables["accounts"]}
    column = "purchase_date" if table == "purchases" else "event_date"
    weeks = [0] * 7
    for row in tables[table]:
        week = (row[column] - date(2026, 11, 9)).days // 7
        if week < 0 or orgs[row["account_id"]] != org_id:
            continue
        if table == "purchases" or (row["event_type"], row["page"]) == (kind, "add_ons"):
            weeks[week] += 1
    return weeks


def test_the_story_stands_out_in_euros_too():
    """Acme Europe bills in EUR, so its amounts need no rate."""
    tables = december("add_ons")
    orgs = {a["account_id"]: a["org_id"] for a in tables["accounts"]}
    weeks = [Decimal(0)] * 7
    for row in tables["purchases"]:
        week = (row["purchase_date"] - date(2026, 11, 9)).days // 7
        if week >= 0 and orgs[row["account_id"]] == "org_a":
            weeks[week] += row["amount"]
    assert max(weeks[4:]) < min(weeks[:4]), weeks


def test_make_lake_refuses_a_history_from_before_the_product_tables(tmp_path):
    generator(tmp_path, "generate", *SMALL_ARGS, str(AS_OF))
    for table in ("product_events", "product_changes"):
        shutil.rmtree(tmp_path / "landing" / table)
    generator(tmp_path, "drop")  # adds both folders again, for its own day
    refused = subprocess.run(
        [sys.executable, str(GENERATOR), "generate", "--if-empty"],
        env={**os.environ, "METRICS_DATA_DIR": str(tmp_path)},
        capture_output=True,
        text=True,
        check=False,
    )
    assert refused.returncode != 0
    assert "without product_events and product_changes" in refused.stderr


def test_every_purchase_follows_a_view_and_a_click_of_its_day():
    tables = december("add_ons")
    times = {
        kind: {
            (e["account_id"], e["event_date"]): e["event_time"]
            for e in tables["product_events"]
            if (e["event_type"], e["page"]) == (kind, "add_ons")
        }
        for kind in ("page_view", "click")
    }
    assert times["click"].keys() < times["page_view"].keys()
    assert all(times["page_view"][k] < at for k, at in times["click"].items())
    bought = {(p["account_id"], p["purchase_date"]) for p in tables["purchases"]}
    assert bought < times["click"].keys()  # and a few click without buying
    ids = [e["event_id"] for e in tables["product_events"]]
    assert len(ids) == len(set(ids))
    assert all(e["event_time"].startswith(str(e["event_date"])) for e in tables["product_events"])


def test_the_story_stands_out_in_purchases_and_clicks_but_not_in_views():
    """Weeks 1-4 are before the change (9 November to 6 December), 5-7 after it."""
    tables = december("add_ons")
    for table, kind in [("purchases", ""), ("product_events", "click")]:
        weeks = per_week(tables, "org_a", table, kind)
        assert max(weeks[4:]) < min(weeks[:4]), (table, weeks)
    views = per_week(tables, "org_a", "product_events", "page_view")
    assert min(views[4:]) >= max(views[:4]), views


def test_the_story_removes_seven_in_ten_of_each_week():
    off, on = (per_week(december(s), "org_a", "purchases") for s in (None, "add_ons"))
    assert on[:4] == off[:4]
    assert on[4:] == [n - n * 7 // 10 for n in off[4:]]


def test_the_story_changes_nothing_else():
    """Only org_a's purchases and clicks from 7 December, and what follows a purchase."""
    off, on = december(None), december("add_ons")
    orgs = {a["account_id"]: a["org_id"] for a in on["accounts"]}
    follows = {"payments": "source_id", "refunds": "source_id", "chargebacks": "payment_id"}
    for table in off:
        if table == "product_changes":
            continue
        kept = [r for r in off[table] if r in on[table]] if table == "purchases" else on[table]
        assert on[table] == kept, table
        gone = [r for r in off[table] if r not in on[table]]
        for row in gone:
            assert orgs[row["account_id"]] == "org_a", table
            if table in follows:
                assert "pur_" in row[follows[table]], table
            else:
                assert row.get("purchase_date", row.get("event_date")) >= DEC_7, table
                assert row.get("event_type", "click") == "click"
        assert len(on[table]) == len(off[table]) - len(gone), table
    assert off["product_changes"] == []
    assert [(c["change_date"], c["page"], c["org_id"]) for c in on["product_changes"]] == [
        (DEC_7, "add_ons", "org_a"),
        (date(2026, 12, 8), "dashboard", None),
    ]


def test_drops_with_the_story_equal_a_full_generation(tmp_path):
    """From 6 December, two drops bring the release and the first days after it."""
    base = ["--accounts", "300", "--start", str(NOV_1), "--story", "add_ons"]
    generator(tmp_path / "drops", "generate", *base, "--days", "36", "--as-of", "2026-12-06")
    generator(tmp_path / "drops", "drop", "--days", "2")
    cfg = saas.Config(accounts=300, days=36, as_of=date(2026, 12, 6), start=NOV_1, story="add_ons")
    full = saas.simulate(cfg, through=date(2026, 12, 8))
    for table, key, column in [
        ("product_events", "event_id", "event_date"),
        ("product_changes", "change_id", "change_date"),
        ("purchases", "purchase_id", "purchase_date"),
    ]:
        landed = {
            line.split(",")[0]
            for day in (DEC_7, date(2026, 12, 8))
            for path in (tmp_path / "drops/landing" / table / f"event_date={day}").glob("*.csv")
            for line in path.read_text().splitlines()[1:]
        }
        assert landed == {r[key] for r in full[table] if r[column] >= DEC_7}, table
        assert landed, table


def test_make_lake_refuses_the_story_on_a_history_without_it(tmp_path):
    generator(tmp_path, "generate", *SMALL_ARGS, str(AS_OF))
    again = [sys.executable, str(GENERATOR), "generate", "--if-empty"]
    env = {**os.environ, "METRICS_DATA_DIR": str(tmp_path)}
    kept = subprocess.run(again, env=env, capture_output=True, text=True, check=True)
    assert "not generating" in kept.stdout
    refused = subprocess.run(
        [*again, "--story", "add_ons"], env=env, capture_output=True, text=True, check=False
    )
    assert refused.returncode != 0 and "make lake-reset" in refused.stderr


# The other stories. Each one's size: a history with all of them, against one with all but it.

ENDS = [date(2026, 12, 27), date(2027, 1, 28), date(2027, 3, 17)]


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
    held_back = [r for r in purchases["purchases"] if r not in told["purchases"]]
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


def test_the_next_day_with_every_story():
    cfg = replace(RUNNING, accounts=200, story="all")
    for as_of in (date(2026, 9, 29), date(2026, 10, 4), date(2026, 10, 15)):
        check_next_day(replace(cfg, as_of=as_of, days=(as_of - RUNNING.start).days + 1))
