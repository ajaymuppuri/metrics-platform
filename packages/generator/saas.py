"""The synthetic SaaS business: reference data, FX rates, accounts and subscriptions.

No file writing here: `simulate(config)` returns typed rows per table (dates,
`Decimal` amounts, `None` for empty). `landing.py` turns them into landing files.
The data model is ADR-0008.

Determinism per day: the randomness for day D comes from
`random.Random(f"{seed}:{table}:{D}")` (subscription changes add the subscription id),
so the draws for day D don't depend on how many days were generated before it. FX rates
walk from a fixed epoch, so a rate depends on its date alone, and the number of new
accounts on a day depends on (seed, accounts, days, day) only, not on `as_of`.
Known limit: the first day of the window gets the "launch" customers, so the active
subscriptions after it, and with them the changes on a later day, depend on where the
window starts. `drop` therefore extends the original window (`simulate(cfg, through=D)`),
so its day equals a full generation with the same history start (`Config.start`), not one
that starts later. `days` only sizes the account volume; `start` and `as_of` set the window.
"""

import random
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal

from faker import Faker

FX_EPOCH = date(2020, 1, 1)  # every FX walk starts here, whatever the history window
FX_BASE = {"EUR": 1.0, "USD": 0.92, "INR": 0.011}  # EUR per one unit
FX_MAX_STEP = 0.005  # daily change stays within +-0.5%
LAUNCH_SHARE = 0.2  # share of accounts created on the first day, so day 1 has customers
CROSS_BORDER = 0.10
MONTHLY_CHANGE = 0.02  # upgrade or downgrade, per subscription and month
MONTHLY_CANCEL = 0.015

ORGANIZATIONS = [
    # org_id, name, parent_org_id, entity_country, currency
    ("acme_group", "Acme Group", None, None, "EUR"),
    ("org_a", "Acme Europe GmbH", "acme_group", "DE", "EUR"),
    ("org_b", "Acme Americas Inc.", "acme_group", "US", "USD"),
    ("org_c", "Acme India Pvt. Ltd.", "acme_group", "IN", "INR"),
]
UNITS = {"org_a": "EUR", "org_b": "USD", "org_c": "INR"}
REGION_UNIT = {
    "DACH": "org_a",
    "Western Europe": "org_a",
    "Southern Europe": "org_a",
    "North America": "org_b",
    "APAC": "org_c",
}
COUNTRIES = [
    # country_code, name, region, weight among new accounts
    ("DE", "Germany", "DACH", 20),
    ("AT", "Austria", "DACH", 4),
    ("CH", "Switzerland", "DACH", 5),
    ("FR", "France", "Western Europe", 10),
    ("NL", "Netherlands", "Western Europe", 6),
    ("GB", "United Kingdom", "Western Europe", 9),
    ("ES", "Spain", "Southern Europe", 5),
    ("IT", "Italy", "Southern Europe", 5),
    ("US", "United States", "North America", 20),
    ("CA", "Canada", "North America", 6),
    ("IN", "India", "APAC", 7),
    ("SG", "Singapore", "APAC", 3),
]
TIERS = ["starter", "pro", "enterprise"]
INTERVALS = ["monthly", "annual"]
MONTHLY_PRICE = {
    "EUR": {"starter": 10, "pro": 49, "enterprise": 499},
    "USD": {"starter": 12, "pro": 59, "enterprise": 599},
    "INR": {"starter": 799, "pro": 3999, "enterprise": 39999},
}


@dataclass(frozen=True)
class Config:
    seed: int = 42
    accounts: int = 500
    days: int = 180
    as_of: date = field(default_factory=date.today)
    start: date | None = None  # history start; default: `days` days ending at as_of

    def __post_init__(self):
        if self.start is None:
            object.__setattr__(self, "start", self.as_of - timedelta(days=self.days - 1))


def plan_id(tier: str, interval: str, currency: str) -> str:
    return f"{tier}_{interval}_{currency.lower()}"


def plans() -> list[dict]:
    rows = []
    for currency, prices in MONTHLY_PRICE.items():
        for tier in TIERS:
            for interval in INTERVALS:
                price = prices[tier] * (10 if interval == "annual" else 1)
                rows.append(
                    {
                        "plan_id": plan_id(tier, interval, currency),
                        "plan_tier": tier,
                        "billing_interval": interval,
                        "currency": currency,
                        "list_price": Decimal(price).quantize(Decimal("0.01")),
                    }
                )
    return rows


def fx_rates(seed: int, start: date, through: date) -> list[dict]:
    """One row per day and currency: a seeded walk from FX_EPOCH, pulled gently to its base."""
    rows = []
    for currency, base in FX_BASE.items():
        rate, day = base, FX_EPOCH
        while day <= through:
            if currency != "EUR":
                rng = random.Random(f"{seed}:fx_rates:{day}:{currency}")
                step = rng.uniform(-0.004, 0.004) + 0.02 * (base - rate) / base
                rate *= 1 + max(-FX_MAX_STEP, min(FX_MAX_STEP, step))
            if day >= start:
                rows.append(
                    {
                        "rate_date": day,
                        "currency": currency,
                        "eur_per_unit": Decimal(f"{rate:.6f}"),
                    }
                )
            day += timedelta(days=1)
    return sorted(rows, key=lambda r: (r["rate_date"], r["currency"]))


def _new_accounts_on(cfg: Config, day: date) -> int:
    """Accounts created on an ordinary day: the same for any history window."""
    launch = round(cfg.accounts * LAUNCH_SHARE)
    rate = (cfg.accounts - launch) / max(cfg.days - 1, 1)
    rng = random.Random(f"{cfg.seed}:account_count:{day}")
    return int(rate) + (rng.random() < rate - int(rate))


def _pick(rng: random.Random, weights: dict[str, float]) -> str:
    return rng.choices(list(weights), list(weights.values()))[0]


def _new_account(rng: random.Random, fake: Faker, day: date, n: int) -> tuple[dict, str, str]:
    country = rng.choices([c[0] for c in COUNTRIES], [c[3] for c in COUNTRIES])[0]
    region = next(c[2] for c in COUNTRIES if c[0] == country)
    org = REGION_UNIT[region]
    if rng.random() < CROSS_BORDER:
        org = rng.choice([o for o in UNITS if o != org])
    tier = _pick(rng, {"starter": 0.5, "pro": 0.35, "enterprise": 0.15})
    interval = "annual" if rng.random() < 0.3 else "monthly"
    if tier == "enterprise":
        method = _pick(rng, {"bank_transfer": 0.7, "card": 0.2, "sepa": 0.1})
    else:
        method = _pick(rng, {"card": 0.8, "sepa": 0.15, "bank_transfer": 0.05})
    if method == "sepa" and UNITS[org] != "EUR":
        method = "card"
    account = {
        "account_id": f"acc_{day:%Y%m%d}_{n:03d}",
        "org_id": org,
        "country_code": country,
        "company_name": fake.company(),
        "payment_method": method,
        "created_date": day,
    }
    return account, tier, interval


def _subscription(sub_id: str, account_id: str, plan: str, day: date) -> dict:
    return {
        "subscription_id": sub_id,
        "account_id": account_id,
        "plan_id": plan,
        "started_date": day,
        "cancelled_date": None,
        "changed_date": day,
    }


def simulate(config: Config, through: date | None = None) -> dict[str, list[dict]]:
    """Every table's rows for the history `as_of - days + 1 .. as_of`.

    `through` extends the same window past `as_of` (that is how `drop` adds a day).
    """
    cfg = config
    through = through or cfg.as_of
    fake = Faker()
    accounts: list[dict] = []
    subscriptions: list[dict] = []
    active: dict[str, dict] = {}  # subscription_id -> its current row
    changes: dict[str, int] = {}

    launch = cfg.accounts - sum(
        _new_accounts_on(cfg, cfg.start + timedelta(days=k)) for k in range(1, cfg.days)
    )
    day = cfg.start
    while day <= through:
        # Changes to subscriptions that existed before today.
        for sub_id in sorted(active):
            sub = active[sub_id]
            rng = random.Random(f"{cfg.seed}:subscriptions:{day}:{sub_id}")
            r = rng.random()
            tier, interval, currency = sub["_tier"], sub["_interval"], sub["_currency"]
            if r < MONTHLY_CHANGE / 30:
                old = {k: v for k, v in sub.items() if not k.startswith("_")}
                subscriptions.append({**old, "cancelled_date": day, "changed_date": day})
                tier = rng.choice([t for t in TIERS if t != tier])
                n = changes[sub["account_id"]] = changes[sub["account_id"]] + 1
                new_id = f"sub_{sub['account_id'][4:]}_{n}"
                new = _subscription(
                    new_id, sub["account_id"], plan_id(tier, interval, currency), day
                )
                subscriptions.append(new)
                del active[sub_id]
                active[new_id] = {
                    **new,
                    "_tier": tier,
                    "_interval": interval,
                    "_currency": currency,
                }
            elif r < (MONTHLY_CHANGE + MONTHLY_CANCEL) / 30:
                old = {k: v for k, v in sub.items() if not k.startswith("_")}
                subscriptions.append({**old, "cancelled_date": day, "changed_date": day})
                del active[sub_id]

        # New accounts, each with its first subscription.
        count = launch if day == cfg.start else _new_accounts_on(cfg, day)
        rng = random.Random(f"{cfg.seed}:accounts:{day}")
        fake.seed_instance(rng.getrandbits(32))
        for n in range(1, count + 1):
            account, tier, interval = _new_account(rng, fake, day, n)
            accounts.append(account)
            currency = UNITS[account["org_id"]]
            changes[account["account_id"]] = 1
            sub = _subscription(
                f"sub_{account['account_id'][4:]}_1",
                account["account_id"],
                plan_id(tier, interval, currency),
                day,
            )
            subscriptions.append(sub)
            active[sub["subscription_id"]] = {
                **sub,
                "_tier": tier,
                "_interval": interval,
                "_currency": currency,
            }
        day += timedelta(days=1)

    return {
        "organizations": [
            dict(zip(["org_id", "name", "parent_org_id", "entity_country", "currency"], row))
            for row in ORGANIZATIONS
        ],
        "countries": [dict(zip(["country_code", "name", "region"], row[:3])) for row in COUNTRIES],
        "plans": plans(),
        "fx_rates": fx_rates(cfg.seed, cfg.start, through),
        "accounts": accounts,
        "subscriptions": subscriptions,
    }
