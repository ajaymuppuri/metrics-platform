"""The synthetic SaaS business: reference data, FX rates, accounts, subscriptions and money.

No file writing here: `simulate(config)` returns typed rows per table (dates,
`Decimal` amounts, `None` for empty). `landing.py` turns them into landing files.
The data model is ADR-0008.

Determinism per day: the randomness for day D comes from
`random.Random(f"{seed}:{table}:{D}")` (subscription changes add the subscription id),
so the draws for day D don't depend on how many days were generated before it. FX rates
walk from a fixed epoch, so a rate depends on its date alone, and the number of new
accounts on a day depends on (seed, accounts, days, start, day) only, not on `as_of`.
Exactly `accounts` accounts are created (for every `accounts >= 1`): the seeded draws for the
days after the first are capped so they leave at least one for day 1, which takes the rest
(`LAUNCH_SHARE` is only the target for the draws' rate, about 20% of the accounts on day 1 at
the default size). Days past the window (a `drop`) are drawn uncapped, on top of `accounts`.
Known limit: the first day of the window gets the "launch" customers, so the active
subscriptions after it, and with them the changes on a later day, depend on where the
window starts. `drop` therefore extends the original window (`simulate(cfg, through=D)`),
so its day equals a full generation with the same history start (`Config.start`), not one
that starts later. `days` only sizes the account volume; `start` and `as_of` set the window.
Exactly `accounts` accounts assumes `days` is the window length (`as_of - start + 1`): with a
longer window than `days`, the days past `days` are drawn uncapped, on top of `accounts`.

`Config.opened` starts the business before the history (ADR-0016): its accounts are spread over
all its days, so on `start` many exist, their invoices and yearly renewals fall on many different
days, and no launch day stands out. Money and product use are generated from `start` on. So a
refund or chargeback always has its payment in the history, and none of an earlier payment appears.

Money (invoice lines, purchases, payments, refunds, credits, chargebacks): every row also carries
`arrival_date`, the day the source delivers it (not a landing column). It is decided by
seeded draws keyed on the row's own id, never on `as_of`, so a row arrives on the same day
in any window. `simulate(cfg, through=D)` returns the rows with `arrival_date <= D`; the
rows arriving exactly on D are what a drop of D writes. Invoices, purchases and payments
arrive on their event date; some refunds (up to 14 days) and credits (up to 7) arrive later.

Chargebacks come from card payments, decided by draws keyed on the payment id: about 1% are
disputed, opened 7-56 days after the payment, then won or lost 14-42 days after opening.
Each status change is a row that arrives on its `status_date` but carries the original
payment's date as `payment_date` (its event date, so it lands in that day's folder): a drop can
deliver the resolution of an old dispute into an earlier day. Disputes resolved after the
window stay open.

Product use (product_events, ADR-0014): page views and clicks of the active accounts, drawn per
day and account. Whoever buys has viewed the add-ons page and clicked "buy" that day; a few click
and don't buy.

`Config.story` names what is planted in the history: some of these, or "all". Only this file and
its tests say what a story does. The lake and its docs hold only what was released, or how
something is counted. The true size of a story is the difference between a history with all of
them and one with all but it.
- "add_ons": the add-ons page of org_a (Acme Europe) is changed on 7 December. From then on 7 in
  10 of its purchases are gone, counted through each week from Monday, so every week loses the
  same share, and 7 in 10 of its clicks without a purchase. The views stay as they were, and so
  does everything at the other units. The dashboard is changed for everyone on 8 December, which
  does nothing.
- "layout": the same at org_b (Acme Americas) from 3 August, but slowly: 1 in 10 in the first
  week, 2 in 10 in the second, up to 6 in 10. On 5 October the page is changed back, and all is
  as before. With 7 in 10, its few purchases would leave three days empty, like a gap. With
  6 that doesn't happen for ends until 27 March 2027; from April on it does, on 23 to 25 September.
- "tracking_gap": the page views and clicks of 13 to 15 October never arrive. Purchases do.
- "purchases_gap": org_a's purchases of 28 to 30 September never arrive. Their clicks, payments
  and refunds do.
- "reloads": from 1 September a page view is also counted for each automatic reload of the
  dashboard, 0 to 4 per account and day that has a dashboard view.
- "releases": four releases that do nothing, two of them on the first day of a gap.
How clear "add_ons" is depends on the end of the history, which also sets how many accounts there
are at each point: in the three weeks from 7 December, purchases, clicks and the purchases' amount
in EUR lie below each of the four weeks before for every end tried until 6 April 2027 in the
default history.
Purchases are drawn first and then left out, so every other draw is the same with and without a
story.
"""

import random
from collections import Counter
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from decimal import Decimal

from faker import Faker

FX_EPOCH = date(2020, 1, 1)  # every FX walk starts here, whatever the history window
FX_BASE = {"EUR": 1.0, "USD": 0.92, "INR": 0.011}  # EUR per one unit
FX_MAX_STEP = 0.005  # daily change stays within +-0.5%
LAUNCH_SHARE = 0.2  # share of accounts drawn for day 1; day 1 gets the remainder, at least 1
OPENING_SHARE = 0.03  # the same for a business that opened before the history (Config.opened)
CROSS_BORDER = 0.10
MONTHLY_CHANGE = 0.02  # upgrade or downgrade, per subscription and month
MONTHLY_CANCEL = 0.015
DISCOUNT_SHARE = 0.15  # of invoice lines; 10-30% off the list price
PURCHASES_PER_MONTH = {"starter": 0.2, "pro": 0.4, "enterprise": 0.6}  # per active account
REFUND_SHARE = {"invoice": 0.03, "purchase": 0.05}
MAX_REFUND_DELAY = 14  # days from the source to the refund
MONTHLY_CREDIT = 0.02  # share of active accounts getting a goodwill credit per month
LATE_SHARE = 0.5  # of refunds and credits that arrive after their event date
MAX_LATE = {"refunds": 14, "credits": 7}  # days after the event date
PRODUCTS = {  # one-off add-ons and usage packs: price per currency
    "extra_seats": {"EUR": 25, "USD": 29, "INR": 1999},
    "api_usage_pack": {"EUR": 40, "USD": 45, "INR": 3499},
    "premium_support": {"EUR": 99, "USD": 109, "INR": 7999},
    "data_export": {"EUR": 15, "USD": 18, "INR": 1299},
}
CHARGEBACK_SHARE = 0.01  # of card payments
CHARGEBACK_OPEN_DAYS = (7, 56)  # from the payment to the dispute opening
CHARGEBACK_RESOLVE_DAYS = (14, 42)  # from opening to won / lost
CHARGEBACK_LOST_SHARE = 0.6
CHARGEBACK_FEE = {"EUR": 15, "USD": 15, "INR": 1200}  # per dispute, on the opened row
DASHBOARD_VIEW = 0.3  # share of active accounts that view the dashboard on a day
ADD_ONS_VIEW = 0.15  # and the add-ons page, besides those that buy
CLICK_WITHOUT_PURCHASE = 0.1  # of those views
ADD_ONS_DAY = date(2026, 12, 7)  # the days below that start a fall are Mondays
LAYOUT_DAY, LAYOUT_BACK = date(2026, 8, 3), date(2026, 10, 5)
RELOADS_DAY = date(2026, 9, 1)
PURCHASES_GAP = (date(2026, 9, 28), date(2026, 9, 30))  # first and last day, unit org_a
TRACKING_GAP = (date(2026, 10, 13), date(2026, 10, 15))
PRODUCT_CHANGES = [
    # story, change_id, change_date, page, org_id (None: every unit), description
    ("releases", "chg_dashboard_2", date(2026, 7, 20), "dashboard", None, "New font"),
    ("layout", "chg_add_ons_2", LAYOUT_DAY, "add_ons", "org_b", "Products in a table, not cards"),
    ("releases", "chg_dashboard_3", date(2026, 8, 5), "dashboard", "org_b", "Date picker on top"),
    (
        "reloads",
        "chg_dashboard_4",
        RELOADS_DAY,
        "dashboard",
        None,
        "Page views now also count automatic reloads of the dashboard",
    ),
    ("releases", "chg_add_ons_3", date(2026, 9, 28), "add_ons", "org_a", "Prices with VAT shown"),
    ("layout", "chg_add_ons_4", LAYOUT_BACK, "add_ons", "org_b", "Products in cards again"),
    ("releases", "chg_dashboard_5", date(2026, 10, 13), "dashboard", None, "New chart colours"),
    (
        "add_ons",
        "chg_add_ons_1",
        ADD_ONS_DAY,
        "add_ons",
        "org_a",
        "Buy button moved below the price table",
    ),
    ("add_ons", "chg_dashboard_1", date(2026, 12, 8), "dashboard", None, "Dark mode"),
]
STORIES = ["add_ons", "layout", "purchases_gap", "releases", "reloads", "tracking_gap"]
CREDIT_REASONS = ["goodwill", "service_outage", "billing_error"]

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
    story: str | None = None  # some of STORIES, with commas, or "all"
    opened: date | None = None  # the business's first day, before `start`; default: `start`

    def __post_init__(self):
        if self.start is None:
            object.__setattr__(self, "start", self.as_of - timedelta(days=self.days - 1))
        if self.opened is None:
            object.__setattr__(self, "opened", self.start)

    def has(self, story: str) -> bool:
        return self.story == "all" or story in (self.story or "").split(",")

    @property
    def business_days(self) -> int:
        """How many days the accounts are spread over: `days`, and those before the history."""
        return self.days + (self.start - self.opened).days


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


PLAN_PRICE = {p["plan_id"]: p["list_price"] for p in plans()}


def money(value: float) -> Decimal:
    return Decimal(f"{value:.2f}")


def _due(start: date, interval: str, day: date) -> bool:
    """Billing anniversary: the start day each month (or year), the month's last day if shorter."""
    if interval == "annual" and day.month != start.month:
        return False
    next_month = (day.replace(day=28) + timedelta(days=4)).replace(day=1)
    return day.day == min(start.day, (next_month - timedelta(days=1)).day)


def _arrival(rng: random.Random, table: str, event: date) -> date:
    late = rng.random() < LATE_SHARE
    return event + timedelta(days=rng.randint(1, MAX_LATE[table]) if late else 0)


def _tenths_lost(cfg: Config, day: date, org_id: str) -> int:
    """How many in 10 purchases and clicks of a unit the stories take away on a day."""
    if cfg.has("add_ons") and org_id == "org_a" and day >= ADD_ONS_DAY:
        return 7
    if cfg.has("layout") and org_id == "org_b" and LAYOUT_DAY <= day < LAYOUT_BACK:
        return min((day - LAYOUT_DAY).days // 7 + 1, 6)
    return 0


def _lost(cfg: Config, day: date, org_id: str, seen: Counter, kind: str) -> bool:
    """Whether a story takes this purchase or click away, counted through each week from Monday.

    Counting only looks back, so a later day never changes an earlier one."""
    tenths = _tenths_lost(cfg, day, org_id)
    if not tenths:
        return False
    key = (kind, org_id, day - timedelta(days=day.weekday()))
    seen[key] += 1
    return seen[key] * tenths // 10 > (seen[key] - 1) * tenths // 10


def _delivered(cfg: Config, table: str, rows: list[dict], accounts: dict) -> list[dict]:
    """The rows without those that never reach the lake because of a story."""
    if table == "purchases" and cfg.has("purchases_gap"):
        first, last = PURCHASES_GAP
        return [
            r
            for r in rows
            if not first <= r["purchase_date"] <= last
            or accounts[r["account_id"]]["org_id"] != "org_a"
        ]
    if table == "product_events" and cfg.has("tracking_gap"):
        first, last = TRACKING_GAP
        return [r for r in rows if not first <= r["event_date"] <= last]
    return rows


def _product_events_on(
    cfg: Config, day: date, active: dict, accounts: dict, drawn: dict, seen: Counter
) -> list[dict]:
    """Page views and clicks on `day`. `drawn` has the accounts whose purchase was drawn, and
    whether it was made."""
    rows = []

    def add(account_id: str, page: str, second: int, element: str = "", nth: str = "") -> None:
        moment = datetime.combine(day, time()) + timedelta(seconds=second)
        rows.append(
            {
                "event_id": f"pe_{account_id[4:]}_{day:%Y%m%d}_{page}_{element or 'view'}{nth}",
                "event_time": f"{moment:%Y-%m-%dT%H:%M:%SZ}",
                "event_date": day,
                "account_id": account_id,
                "event_type": "click" if element else "page_view",
                "page": page,
                "element": element,
            }
        )

    for account_id in sorted(sub["account_id"] for sub in active.values()):
        rng = random.Random(f"{cfg.seed}:product_events:{day}:{account_id}")
        dashboard, add_ons, click = rng.random(), rng.random(), rng.random()
        second, pause = rng.randrange(6 * 3600, 22 * 3600), rng.randint(5, 300)
        if dashboard < DASHBOARD_VIEW:
            opened = second - rng.randint(5, 300)
            add(account_id, "dashboard", opened)
            if cfg.has("reloads") and day >= RELOADS_DAY:
                reloads = random.Random(f"{cfg.seed}:reloads:{day}:{account_id}").randint(0, 4)
                for n in range(1, reloads + 1):  # every quarter of an hour while it is open
                    add(account_id, "dashboard", opened + n * 900, nth=f"_{n}")
        if account_id in drawn:
            clicked = drawn[account_id]
        elif add_ons < ADD_ONS_VIEW:
            org_id = accounts[account_id]["org_id"]
            clicked = click < CLICK_WITHOUT_PURCHASE and not _lost(cfg, day, org_id, seen, "click")
        else:
            continue
        add(account_id, "add_ons", second)
        if clicked:
            add(account_id, "add_ons", second + pause, "buy")
    return rows


def _money_on(
    cfg: Config, day: date, active: dict, accounts: dict, out: dict, seen: Counter
) -> dict[str, bool]:
    """Invoices, purchases, payments, refunds and credits that happen on `day`.

    Returns the accounts whose purchase was drawn, and whether it was made (see `_lost`)."""
    drawn = {}
    sources = []  # (type, id, account_id, currency, paid, row date)
    for sub_id in sorted(active):
        sub = active[sub_id]
        acc = accounts[sub["account_id"]]
        currency = sub["_currency"]
        if _due(sub["started_date"], sub["_interval"], day):
            rng = random.Random(f"{cfg.seed}:invoice_lines:{day}:{sub_id}")
            price = PLAN_PRICE[sub["plan_id"]]
            discount = Decimal(0)
            if rng.random() < DISCOUNT_SHARE:
                discount = money(float(price) * rng.uniform(0.10, 0.30))
            inv = f"inv_{sub_id[4:]}_{day:%Y%m%d}"
            out["invoice_lines"].append(
                {
                    "invoice_line_id": f"il_{inv[4:]}_1",
                    "invoice_id": inv,
                    "subscription_id": sub_id,
                    "account_id": acc["account_id"],
                    "invoice_date": day,
                    "currency": currency,
                    "amount": price,
                    "discount_amount": discount,
                    "arrival_date": day,
                }
            )
            sources.append(("invoice", inv, acc, currency, price - discount))
        rng = random.Random(f"{cfg.seed}:purchases:{day}:{acc['account_id']}")
        if rng.random() < PURCHASES_PER_MONTH[sub["_tier"]] / 30:
            made = not _lost(cfg, day, acc["org_id"], seen, "purchase")
            drawn[acc["account_id"]] = made
            if made:
                product = rng.choice(list(PRODUCTS))
                pid = f"pur_{acc['account_id'][4:]}_{day:%Y%m%d}"
                amount = money(PRODUCTS[product][currency])
                out["purchases"].append(
                    {
                        "purchase_id": pid,
                        "account_id": acc["account_id"],
                        "purchase_date": day,
                        "product": product,
                        "currency": currency,
                        "amount": amount,
                        "arrival_date": day,
                    }
                )
                sources.append(("purchase", pid, acc, currency, amount))
        rng = random.Random(f"{cfg.seed}:credits:{day}:{acc['account_id']}")
        if rng.random() < MONTHLY_CREDIT / 30:
            scale = MONTHLY_PRICE[currency]["starter"] / 10
            out["credits"].append(
                {
                    "credit_id": f"cr_{acc['account_id'][4:]}_{day:%Y%m%d}",
                    "account_id": acc["account_id"],
                    "credit_date": day,
                    "currency": currency,
                    "amount": money(rng.uniform(5, 50) * scale),
                    "reason": rng.choice(CREDIT_REASONS),
                    "arrival_date": _arrival(rng, "credits", day),
                }
            )
    for kind, source_id, acc, currency, paid in sources:
        out["payments"].append(
            {
                "payment_id": f"pay_{source_id}",
                "account_id": acc["account_id"],
                "payment_date": day,
                "source_type": kind,
                "source_id": source_id,
                "method": acc["payment_method"],
                "currency": currency,
                "amount": paid,
                "arrival_date": day,
            }
        )
        # Decided by the source's own id, so it holds in any window.
        rng = random.Random(f"{cfg.seed}:refunds:{source_id}")
        if rng.random() < REFUND_SHARE[kind]:
            refund_date = day + timedelta(days=rng.randint(0, MAX_REFUND_DELAY))
            full = rng.random() < 0.5
            share = 1.0 if full else rng.uniform(0.2, 0.8)
            out["refunds"].append(
                {
                    "refund_id": f"ref_{source_id}",
                    "account_id": acc["account_id"],
                    "refund_date": refund_date,
                    "source_type": kind,
                    "source_id": source_id,
                    "currency": currency,
                    "amount": paid if full else min(paid, money(float(paid) * share)),
                    "arrival_date": _arrival(rng, "refunds", refund_date),
                }
            )
    return drawn


def _chargebacks(seed: int, payments: list[dict]) -> list[dict]:
    """The status rows of every disputed card payment (all dates; the caller cuts at `through`)."""
    rows = []
    for pay in payments:
        rng = random.Random(f"{seed}:chargebacks:{pay['payment_id']}")
        if pay["method"] != "card" or rng.random() >= CHARGEBACK_SHARE:
            continue
        cb_id = f"cb_{pay['payment_id'][4:]}"
        opened = pay["payment_date"] + timedelta(days=rng.randint(*CHARGEBACK_OPEN_DAYS))
        resolved = opened + timedelta(days=rng.randint(*CHARGEBACK_RESOLVE_DAYS))
        status = "lost" if rng.random() < CHARGEBACK_LOST_SHARE else "won"
        for day, state, fee in [
            (opened, "opened", CHARGEBACK_FEE[pay["currency"]]),
            (resolved, status, 0),
        ]:
            rows.append(
                {
                    "chargeback_id": cb_id,
                    "payment_id": pay["payment_id"],
                    "account_id": pay["account_id"],
                    "payment_date": pay["payment_date"],
                    "status_date": day,
                    "status": state,
                    "currency": pay["currency"],
                    "amount": pay["amount"],
                    "fee": money(fee),
                    "arrival_date": day,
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


def _drawn_accounts_on(cfg: Config, day: date) -> int:
    """The seeded draw of new accounts for an ordinary day, before the total is capped."""
    launch = round(cfg.accounts * (OPENING_SHARE if cfg.opened < cfg.start else LAUNCH_SHARE))
    rate = (cfg.accounts - launch) / max(cfg.business_days - 1, 1)
    rng = random.Random(f"{cfg.seed}:account_count:{day}")
    return int(rate) + (rng.random() < rate - int(rate))


def _window_accounts(cfg: Config) -> list[int]:
    """New accounts on each day after the business's first, `business_days - 1` values.

    The draws are capped so that together they leave at least one account for day 1:
    a cap only binds on small lakes, because the draws add up to about 80% of `accounts`
    (97% for a business that opened before the history), not to all of them.
    """
    counts, left = [], cfg.accounts - 1
    for k in range(1, cfg.business_days):
        count = min(_drawn_accounts_on(cfg, cfg.opened + timedelta(days=k)), left)
        counts.append(count)
        left -= count
    return counts


def _new_accounts_on(cfg: Config, day: date) -> int:
    """Accounts created on an ordinary day: the same for any `as_of`, and `through` days past
    the window are drawn without the cap (they come on top of `accounts`)."""
    k = (day - cfg.opened).days
    inside = 1 <= k < cfg.business_days
    return _window_accounts(cfg)[k - 1] if inside else _drawn_accounts_on(cfg, day)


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
    """Every table's rows for the history `start .. as_of`.

    `through` extends the same window past `as_of` (that is how `drop` adds a day). From before
    `start` there are only accounts and subscriptions (see `Config.opened`).
    """
    cfg = config
    through = through or cfg.as_of
    fake = Faker()
    accounts: list[dict] = []
    subscriptions: list[dict] = []
    active: dict[str, dict] = {}  # subscription_id -> its current row
    changes: dict[str, int] = {}
    by_id: dict[str, dict] = {}  # account_id -> account
    money_rows: dict[str, list[dict]] = {
        t: [] for t in ["invoice_lines", "purchases", "payments", "refunds", "credits"]
    }

    product_events: list[dict] = []
    seen: Counter = Counter()  # what the story has counted so far, per kind and week

    window = _window_accounts(cfg)
    launch = cfg.accounts - sum(window)  # day 1 takes the rest: at least 1, so N accounts in all
    day = cfg.opened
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
        k = (day - cfg.opened).days
        if k == 0:
            count = launch
        else:
            count = window[k - 1] if k < cfg.business_days else _drawn_accounts_on(cfg, day)
        rng = random.Random(f"{cfg.seed}:accounts:{day}")
        fake.seed_instance(rng.getrandbits(32))
        for n in range(1, count + 1):
            account, tier, interval = _new_account(rng, fake, day, n)
            accounts.append(account)
            by_id[account["account_id"]] = account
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
        if day >= cfg.start:
            drawn = _money_on(cfg, day, active, by_id, money_rows, seen)
            product_events += _product_events_on(cfg, day, active, by_id, drawn, seen)
        day += timedelta(days=1)

    money_rows["chargebacks"] = _chargebacks(cfg.seed, money_rows["payments"])
    for table, rows in money_rows.items():  # delivered by arrival; stable for any `through`
        id_column = table[:-1] + "_id"
        rows[:] = sorted(
            (r for r in _delivered(cfg, table, rows, by_id) if r["arrival_date"] <= through),
            key=lambda r: (r["arrival_date"], r[id_column]),
        )

    return {
        **money_rows,
        "organizations": [
            dict(zip(["org_id", "name", "parent_org_id", "entity_country", "currency"], row))
            for row in ORGANIZATIONS
        ],
        "countries": [dict(zip(["country_code", "name", "region"], row[:3])) for row in COUNTRIES],
        "plans": plans(),
        "fx_rates": fx_rates(cfg.seed, cfg.start, through),
        "accounts": accounts,
        "subscriptions": subscriptions,
        "product_events": _delivered(cfg, "product_events", product_events, by_id),
        "product_changes": [
            dict(zip(["change_id", "change_date", "page", "org_id", "description"], row))
            for story, *row in PRODUCT_CHANGES
            if cfg.has(story) and cfg.start <= row[1] <= through
        ],
    }
