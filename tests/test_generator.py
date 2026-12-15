"""The SaaS generator (packages/generator/saas.py and the generate / drop commands).

Generated data can't have hand-worked totals, so these check invariants on a small
config (20 accounts, 14 days, fixed as_of) and the default one.
"""

import os
import subprocess
import sys
from datetime import date, timedelta
from decimal import Decimal
from itertools import pairwise
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
GENERATOR = ROOT / "packages" / "generator" / "landing.py"
sys.path.insert(0, str(GENERATOR.parent))
import saas

AS_OF = date(2026, 3, 31)
SMALL = saas.Config(seed=42, accounts=20, days=14, as_of=AS_OF)
SMALL_ARGS = ["--accounts", "20", "--days", "14", "--as-of"]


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
    tables = saas.simulate(saas.Config(as_of=AS_OF))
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


def test_new_accounts_on_a_day_do_not_depend_on_as_of():
    """drop extends the window, so a day's draws must not change when as_of moves."""
    later = saas.Config(42, 20, 14, AS_OF + timedelta(days=1))
    for k in range(1, 13):  # days after the launch day of both windows
        day = SMALL.start + timedelta(days=k + 1)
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
    assert dropped == generated
    assert (tmp_path / "drop/landing/fx_rates" / f"event_date={day}" / "batch-0002.csv").exists()


def check_next_day(cfg: saas.Config) -> None:
    day = cfg.as_of + timedelta(days=1)
    landed = saas.simulate(cfg)
    dropped = saas.simulate(cfg, through=day)
    full = saas.simulate(saas.Config(cfg.seed, cfg.accounts, cfg.days, day, cfg.start))
    assert dropped == full
    for table, rows in landed.items():  # drop leaves what is already landed unchanged
        assert dropped[table][: len(rows)] == rows
    assert dropped["fx_rates"][-3:] == [r for r in full["fx_rates"] if r["rate_date"] == day]


def test_next_day_equals_a_full_generation_with_the_same_start():
    for seed in range(42, 52):
        check_next_day(saas.Config(seed, 20, 14, AS_OF))


def test_next_day_at_the_default_size():
    check_next_day(saas.Config(as_of=AS_OF))


def test_money_is_consistent():
    tables = saas.simulate(saas.Config(as_of=AS_OF))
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
    tables = saas.simulate(saas.Config(as_of=AS_OF))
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
    tables = saas.simulate(saas.Config(as_of=AS_OF))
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


def test_drop_writes_late_rows_into_earlier_folders_and_lists_those_days(tmp_path):
    # Seed 7 at this as-of: these rows are dated before 2026-04-01 but arrive on it.
    late = [
        ("refunds", "2026-03-22", "ref_inv_20260226_001_2_20260316"),
        ("refunds", "2026-03-23", "ref_inv_20251112_001_1_20260312"),
        ("credits", "2026-03-25", "cr_20251214_001_20260325"),
    ]
    generator(tmp_path, "generate", "--as-of", str(AS_OF), "--seed", "7")
    out = generator(tmp_path, "drop")
    changed = out.split("Days changed: ")[1].splitlines()[0].split(", ")
    assert changed[-1] == "2026-04-01"
    for table, day, row_id in late:
        folder = tmp_path / "landing" / table / f"event_date={day}"
        assert day in changed
        assert row_id in (folder / "batch-0002.csv").read_text()
        first = folder / "batch-0001.csv"  # may not exist: no row that day arrived on time
        assert not first.exists() or row_id not in first.read_text()
    check_next_day(saas.Config(7, as_of=AS_OF))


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
    generator(tmp_path, "generate", "--as-of", str(AS_OF))
    plans = (tmp_path / "landing/plans/full/batch-0001.csv").read_text()
    fx = "".join(p.read_text() for p in (tmp_path / "landing/fx_rates").glob("*/*.csv"))
    currencies = {line.split(",")[1] for line in fx.splitlines()[1:] if line[0].isdigit()}
    assert len(currencies) > 3  # EUR / eur / " EUR" ...
    assert {c.strip().upper() for c in currencies} == {"EUR", "USD", "INR"}
    assert plans.count("\n") == 19


def test_chargebacks_follow_card_payments_and_their_lifecycle():
    tables = saas.simulate(saas.Config(as_of=AS_OF))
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
        assert opened[0]["fee"] == Decimal(saas.CHARGEBACK_FEE[pay["currency"]])
        assert pay["payment_date"] + timedelta(7) <= opened[0]["status_date"]
        assert opened[0]["status_date"] <= pay["payment_date"] + timedelta(56)
        if resolved:
            gap = resolved[0]["status_date"] - opened[0]["status_date"]
            assert resolved[0]["status"] in {"won", "lost"} and resolved[0]["fee"] == 0
            assert timedelta(14) <= gap <= timedelta(42)
    assert saas.CHARGEBACK_FEE == {"EUR": 15, "USD": 15, "INR": 1200}


def test_chargeback_shares_and_open_disputes_over_several_seeds():
    # Pooled over 20 seeds at the default size: about 176 disputes resolved.
    # Tolerances are about 3 standard deviations: lost share 60% +- 11 points (n=176);
    # opened share of card payments old enough to have opened (> 56 days): 1%, tested 0.8-1.2%.
    opened = resolved = lost = open_now = old_card = 0
    for seed in range(42, 62):
        tables = saas.simulate(saas.Config(seed, as_of=AS_OF))
        rows = tables["chargebacks"]
        done = {r["chargeback_id"] for r in rows if r["status"] != "opened"}
        cutoff = AS_OF - timedelta(days=56)
        old = {p["payment_id"] for p in tables["payments"] if p["payment_date"] <= cutoff}
        opened += sum(r["status"] == "opened" and r["payment_id"] in old for r in rows)
        lost += sum(r["status"] == "lost" for r in rows)
        resolved += len(done)
        open_now += sum(r["status"] == "opened" and r["chargeback_id"] not in done for r in rows)
        old_card += sum(
            p["method"] == "card" and p["payment_id"] in old for p in tables["payments"]
        )
    assert open_now > 0 and resolved > 0
    assert 0.49 <= lost / resolved <= 0.71
    assert 0.008 <= opened / old_card <= 0.012


def test_drop_delivers_the_resolution_of_an_old_dispute_in_the_drop_days_folder(tmp_path):
    # Seed 50 at this as-of: the payment dated 2026-01-26 is lost on 2026-04-01.
    generator(tmp_path, "generate", "--as-of", str(AS_OF), "--seed", "50")
    first = "".join(
        p.read_text() for p in (tmp_path / "landing/chargebacks").glob("*/batch-0001.csv")
    )
    assert "cb_inv_20251103_001_2_20260126,pay_inv_20251103_001_2_20260126" in first  # opened
    out = generator(tmp_path, "drop")
    assert "chargebacks/event_date=2026-04-01/batch-0002.csv" in out
    text = (tmp_path / "landing/chargebacks/event_date=2026-04-01/batch-0002.csv").read_text()
    row = next(line for line in text.splitlines() if "cb_inv_20251103_001_2_20260126" in line)
    assert row.split(",")[4].strip().lower() == "lost"
    check_next_day(saas.Config(50, as_of=AS_OF))
    for seed in range(42, 52):  # the drop equals a full generation, chargebacks included
        check_next_day(saas.Config(seed, as_of=AS_OF))
