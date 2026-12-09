"""Deterministic money-leak detection. No LLM here: every number comes from the data,
and every finding lists the transaction ids that prove it.

Rules (per canonical merchant, money-out rows only):
  duplicate        same amount charged twice within 3 days, unless that amount is a routine
                   purchase at this merchant (on 4+ days, usually < 20 days apart: a bus
                   fare twice a day is not a double charge; a monthly fee twice in a week is)
  subscription     3+ charges at a regular weekly / monthly / yearly interval with
                   similar amounts (within ~10%, or one clean price step)
  price_increase   a subscription whose price steps up and stays up
  trial_converted  a first charge of $1.00 or less, then a paid subscription within ~a month
  paid_twice       the same subscription (same price) charged on two different accounts at
                   the same time, e.g. on two credit cards

With several accounts (e.g. a checking account and two cards):
  - money moved between the user's own accounts (internal_transfer) is ignored, so paying a
    card from checking is never a "subscription";
  - a subscription that moved from one card to another is still ONE subscription;
  - every finding says which account it is on.
"""

from itertools import combinations

from dataclasses import dataclass, field

import pandas as pd

PERIODS = {"weekly": (5, 9), "monthly": (26, 35), "yearly": (350, 380)}  # allowed gap in days
PER_MONTH = {"weekly": 52 / 12, "monthly": 1.0, "yearly": 1 / 12}
AMOUNT_TOLERANCE = 0.10   # recurring amounts stay within 10% of their median
SAME_PRICE = 0.02         # two charges are "the same price" within 2%
DUPLICATE_DAYS = 3
ROUTINE_MIN_DAYS = 4      # the same amount on 4+ days ...
ROUTINE_MAX_GAP = 20      # ... usually less than 20 days apart: a routine purchase, not a double charge
TRIAL_MAX = 1.00          # a trial charge is at most $1.00 ...
TRIAL_GAP_DAYS = 35       # ... and the first paid charge follows within 35 days


@dataclass
class Finding:
    kind: str                       # subscription | price_increase | duplicate | trial_converted
    merchant: str
    amount: float                   # current price in dollars (positive)
    detail: str
    transaction_ids: list[int] = field(default_factory=list)
    period: str | None = None
    monthly_cost: float | None = None
    old_amount: float | None = None
    last_date: str | None = None
    account: str | None = None      # set only when the data has several accounts


def detect(df: pd.DataFrame) -> list[Finding]:
    """df needs columns id, date, merchant, amount (negative = money out). Optional:
    account (one account if missing) and internal_transfer (none if missing)."""
    df = df.assign(account=df["account"] if "account" in df else "",
                   internal_transfer=df["internal_transfer"].astype(bool) if "internal_transfer" in df else False)
    several = df.account.nunique() > 1
    out = df[(df.amount <= 0) & ~df.internal_transfer].assign(
        cost=lambda d: -d.amount + 0.0, date=lambda d: pd.to_datetime(d.date))
    findings: list[Finding] = []
    for merchant, charges in out.sort_values(["date", "id"]).groupby("merchant", sort=False):
        accounts = dict(tuple(charges.groupby("account", sort=False)))
        twice = paid_twice(merchant, accounts) if len(accounts) > 1 else []
        if twice:  # look at each account on its own, or the two series hide each other
            for part in accounts.values():
                findings += merchant_findings(merchant, part, several)
            findings += twice
        else:      # one account, or a subscription that moved from one account to another
            findings += merchant_findings(merchant, charges, several)
    return findings


def merchant_findings(merchant: str, charges: pd.DataFrame, several: bool) -> list[Finding]:
    """Duplicates, subscriptions, price increases and converted trials for one merchant."""
    where = (lambda rows: rows.account.iloc[-1]) if several else (lambda rows: None)
    findings: list[Finding] = []
    charges, dup_pairs = remove_duplicates(charges)
    for first, second in dup_pairs:
        findings.append(Finding(
            "duplicate", merchant, round(first.cost, 2),
            f"${first.cost:.2f} charged on {day(first.date)} and again on {day(second.date)}",
            [int(first.id), int(second.id)], account=second.account if several else None))

    trial, charges = split_trial(charges)
    for s in find_series(charges):
        period = period_of(s)
        price = round(s.cost.iloc[-1], 2)
        ids = [int(i) for i in s.id]
        detail = f"{len(s)} {period} charges, {day(s.date.iloc[0])} to {day(s.date.iloc[-1])}"
        if several and s.account.nunique() > 1:
            moved = s[s.account != s.account.iloc[0]].iloc[0]
            detail += f"; moved from {s.account.iloc[0]} to {s.account.iloc[-1]} on {day(moved.date)}"
        findings.append(Finding("subscription", merchant, price, detail, ids, period,
                                round(price * PER_MONTH[period], 2), last_date=day(s.date.iloc[-1]),
                                account=where(s)))

        step = price_step(s.cost.tolist())
        if step:
            old, new, k = step
            findings.append(Finding(
                "price_increase", merchant, new,
                f"${old:.2f} -> ${new:.2f} from {day(s.date.iloc[k])} (+${new - old:.2f}/charge)",
                ids, period, old_amount=old, account=where(s)))

        if trial is not None and 0 < (s.date.iloc[0] - trial.date).days <= TRIAL_GAP_DAYS:
            findings.append(Finding(
                "trial_converted", merchant, price,
                f"${trial.cost:.2f} trial on {day(trial.date)}, then ${price:.2f} {period} "
                f"from {day(s.date.iloc[0])}",
                [int(trial.id)] + ids, period, old_amount=round(trial.cost, 2), account=where(s)))
            trial = None
    return findings


def paid_twice(merchant: str, accounts: dict[str, pd.DataFrame]) -> list[Finding]:
    """The same subscription (same price) running on two accounts at the same time.
    Series that follow each other (one ends before the other starts) are a subscription
    that moved, not a double payment."""
    series = []
    for account, charges in accounts.items():
        kept, _ = remove_duplicates(charges)
        _, kept = split_trial(kept)
        series += [(account, s) for s in find_series(kept)]
    findings = []
    for (a1, s1), (a2, s2) in combinations(series, 2):
        overlap = max(s1.date.iloc[0], s2.date.iloc[0]) <= min(s1.date.iloc[-1], s2.date.iloc[-1])
        if a1 != a2 and overlap and same_price([s1.cost.iloc[-1], s2.cost.iloc[-1]]):
            price, period = round(s1.cost.iloc[-1], 2), period_of(s1)
            findings.append(Finding(
                "paid_twice", merchant, price,
                f"${price:.2f} {period} on both {a1} and {a2} "
                f"({len(s1)} and {len(s2)} charges, {day(min(s1.date.iloc[0], s2.date.iloc[0]))} "
                f"to {day(max(s1.date.iloc[-1], s2.date.iloc[-1]))})",
                [int(i) for i in pd.concat([s1.id, s2.id])], period,
                round(price * PER_MONTH[period], 2), account=f"{a1} and {a2}"))
    return findings


def day(ts) -> str:
    return ts.strftime("%Y-%m-%d")


def routine_amounts(charges: pd.DataFrame) -> set[float]:
    """Amounts this merchant charges as a routine purchase: on ROUTINE_MIN_DAYS+ different days,
    usually less than ROUTINE_MAX_GAP days apart (a bus fare, a daily coffee)."""
    routine = set()
    for amount, rows in charges.groupby(charges.cost.round(2)):
        days = rows.date.dt.normalize().drop_duplicates().sort_values()
        if len(days) >= ROUTINE_MIN_DAYS and days.diff().dt.days.median() < ROUTINE_MAX_GAP:
            routine.add(amount)
    return routine


def remove_duplicates(charges: pd.DataFrame):
    """Drop the second of any same-amount pair within DUPLICATE_DAYS; return (kept, pairs).
    Routine purchases (see routine_amounts) are never paired."""
    kept, pairs = [], []
    routine = routine_amounts(charges)
    for row in charges.itertuples():
        twin = None if round(row.cost, 2) in routine else next(
            (k for k in kept if abs(k.cost - row.cost) < 0.005 and (row.date - k.date).days <= DUPLICATE_DAYS), None)
        if twin is not None:
            pairs.append((twin, row))
        else:
            kept.append(row)
    return charges[charges.id.isin([k.id for k in kept])], pairs


def split_trial(charges: pd.DataFrame):
    """If the merchant's first charge is a tiny trial, set it aside."""
    if len(charges) >= 4:
        first, rest = charges.iloc[0], charges.iloc[1:]
        if first.cost <= TRIAL_MAX and first.cost <= 0.2 * rest.cost.median():
            return first, rest
    return None, charges


def find_series(charges: pd.DataFrame) -> list[pd.DataFrame]:
    """The merchant's recurring series. Usually all its charges form one series; if the
    amounts are mixed (e.g. two Apple products under one name), split by price point."""
    if is_recurring(charges):
        return [charges]
    groups = price_groups(charges)
    chains: list[list[pd.DataFrame]] = []
    for g in sorted(groups, key=lambda g: g.date.iloc[0]):
        # A group that starts after another one ends is the same plan at a new price.
        chain = next((c for c in chains if c[-1].date.iloc[-1] < g.date.iloc[0]), None)
        if chain is not None:
            chain.append(g)
        else:
            chains.append([g])
    series = [pd.concat(c) for c in chains]
    return [s for s in series if is_recurring(s)]


def price_groups(charges: pd.DataFrame) -> list[pd.DataFrame]:
    """Group charges with (nearly) the same price; keep groups with 2+ charges."""
    groups, current = [], []
    for row in charges.sort_values("cost").itertuples():
        if current and row.cost > current[0].cost * (1 + SAME_PRICE):
            groups.append(current)
            current = []
        current.append(row)
    groups.append(current)
    ids = [[r.id for r in g] for g in groups if len(g) >= 2]
    return [charges[charges.id.isin(i)].sort_values("date") for i in ids]


def period_of(s: pd.DataFrame) -> str | None:
    median_gap = s.date.diff().dt.days.dropna().median()
    return next((p for p, (lo, hi) in PERIODS.items() if lo <= median_gap <= hi), None)


def is_recurring(s: pd.DataFrame) -> bool:
    if len(s) < 3:
        return False
    period = period_of(s)
    if period is None:
        return False
    lo, hi = PERIODS[period]
    if not s.date.diff().dt.days.dropna().between(lo, hi).all():
        return False
    median = s.cost.median()
    similar = ((s.cost - median).abs() <= AMOUNT_TOLERANCE * median).all()
    return bool(similar or price_step(s.cost.tolist()))


def same_price(xs) -> bool:
    return max(xs) <= min(xs) * (1 + SAME_PRICE)


def price_step(costs: list[float]):
    """(old, new, index) if the price steps up once and stays up (2+ charges after), else None."""
    for k in range(1, len(costs) - 1):
        before, after = costs[:k], costs[k:]
        if same_price(before) and same_price(after) and min(after) > max(before) * (1 + SAME_PRICE):
            return round(before[-1], 2), round(after[0], 2), k
    return None


def findings_table(findings: list[Finding]) -> pd.DataFrame:
    return pd.DataFrame([f.__dict__ for f in findings])
