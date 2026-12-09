import pandas as pd
import pytest
from conftest import STATEMENTS, load_truth, truth_frame

from app.detect import detect, price_step

KINDS = {"subscriptions": "subscription", "price_increases": "price_increase",
         "duplicates": "duplicate", "trials": "trial_converted", "paid_twice": "paid_twice"}
ALL = STATEMENTS + ["statement_d"]  # D: one person, checking + 2 credit cards


def jaccard(a, b):
    a, b = set(a), set(b)
    return len(a & b) / len(a | b)


@pytest.mark.parametrize("name", ALL)
def test_finds_every_planted_issue_and_nothing_else(name):
    truth = load_truth(name)
    findings = detect(truth_frame(name))
    expected = [(KINDS[k], item["ids"]) for k in KINDS for item in truth.get(k, [])]
    for kind, ids in expected:
        assert any(f.kind == kind and jaccard(f.transaction_ids, ids) >= 0.5 for f in findings), (kind, ids)
    assert len(findings) == len(expected)  # no false positives


@pytest.mark.parametrize("name", ALL)
def test_decoys_are_not_flagged(name):
    flagged = {f.merchant for f in detect(truth_frame(name))}
    for decoy in load_truth(name)["decoys"]:
        assert decoy["merchant"] not in flagged, decoy


def test_price_step():
    assert price_step([15.49, 15.49, 15.49, 17.99, 17.99]) == (15.49, 17.99, 3)
    assert price_step([15.49, 15.49, 17.99]) is None           # needs 2+ charges at the new price
    assert price_step([5.10, 7.25, 5.10, 7.25]) is None        # flip-flopping is not a step
    assert price_step([9.99] * 6) is None


def test_two_products_under_one_name_are_split():
    # statement A bills iCloud (2.99) and Apple Music (10.99) as "Apple"
    apple = [f for f in detect(truth_frame("statement_a")) if f.merchant == "Apple"]
    assert sorted(f.amount for f in apple if f.kind == "subscription") == [2.99, 10.99]


def test_subscription_survives_being_merged_with_shopping():
    # if the LLM merges Amazon Prime into ordinary Amazon purchases, Prime is still found
    df = truth_frame("statement_c")
    df.loc[df.merchant == "Amazon Prime", "merchant"] = "Amazon"
    kinds = {f.kind for f in detect(df) if f.merchant == "Amazon"}
    assert kinds == {"subscription", "price_increase"}


def test_varying_weekly_amounts_are_not_a_subscription():
    df = pd.DataFrame({"id": range(1, 9), "merchant": "Cafe",
                       "date": pd.date_range("2026-06-06", periods=8, freq="7D").strftime("%Y-%m-%d"),
                       "amount": [-4.5, -7.2, -5.1, -9.8, -6.3, -4.9, -8.4, -5.7]})
    assert detect(df) == []


# ---------- several accounts ----------
def charges(rows):
    """rows: (date, merchant, amount, account[, internal_transfer])"""
    return pd.DataFrame([{"id": i, "date": r[0], "merchant": r[1], "amount": r[2], "account": r[3],
                          "internal_transfer": r[4] if len(r) > 4 else False} for i, r in enumerate(rows, 1)])


def monthly_rows(merchant, amount, account, day, months):
    return [(f"2026-{m:02d}-{day:02d}", merchant, amount, account) for m in months]


def test_same_subscription_on_two_cards_is_paid_twice():
    df = charges(monthly_rows("Spotify", -11.99, "Card A", 5, range(6, 12))
                 + monthly_rows("Spotify", -11.99, "Card B", 12, range(6, 12)))
    found = detect(df)
    assert sorted((f.kind, f.account) for f in found) == [
        ("paid_twice", "Card A and Card B"), ("subscription", "Card A"), ("subscription", "Card B")]
    twice = next(f for f in found if f.kind == "paid_twice")
    assert len(twice.transaction_ids) == 12 and twice.monthly_cost == 11.99


def test_a_subscription_that_moved_cards_is_one_subscription():
    df = charges(monthly_rows("Netflix", -15.49, "Card A", 5, range(6, 9))
                 + monthly_rows("Netflix", -15.49, "Card B", 5, range(9, 12)))
    [sub] = detect(df)
    assert sub.kind == "subscription" and len(sub.transaction_ids) == 6
    assert sub.account == "Card B" and "moved from Card A to Card B on 2026-09-05" in sub.detail


def test_different_prices_on_two_cards_are_two_products_not_paid_twice():
    df = charges(monthly_rows("Apple", -2.99, "Card A", 5, range(6, 12))
                 + monthly_rows("Apple", -10.99, "Card B", 18, range(6, 12)))
    assert sorted(f.kind for f in detect(df)) == ["subscription", "subscription"]


def test_card_payments_between_own_accounts_are_never_a_subscription():
    rows = monthly_rows("Card Payment", -250.00, "Checking", 20, range(6, 12))   # a fixed autopay
    assert [f.kind for f in detect(charges(rows))] == ["subscription"]          # looks like one...
    assert detect(charges([r + (True,) for r in rows])) == []                   # ...unless matched


def test_one_account_leaves_findings_without_an_account():
    assert all(f.account is None for f in detect(truth_frame("statement_a")))


def test_routine_purchases_are_not_duplicates_but_double_charges_still_are():
    # Found on real data: 59 "duplicates", nearly all bus/subway fares (out and back the same day).
    rows = []
    for k in range(40):  # a $2.20 fare on most weekdays, often twice a day
        d = (pd.Timestamp("2026-03-02") + pd.Timedelta(days=k + k // 5 * 2)).strftime("%Y-%m-%d")
        rows += [(d, "BUS FARE", -2.20)] * (1 + k % 2)
    rows += [("2026-03-05", "GYM", -39.99), ("2026-04-05", "GYM", -39.99), ("2026-04-06", "GYM", -39.99),
             ("2026-05-05", "GYM", -39.99), ("2026-06-05", "GYM", -39.99),            # monthly fee, charged twice once
             ("2026-03-20", "TV STORE", -499.00), ("2026-03-21", "TV STORE", -499.00)]  # one purchase, charged twice
    df = pd.DataFrame(rows, columns=["date", "raw_description", "amount"]).assign(
        id=lambda d: range(1, len(d) + 1), merchant=lambda d: d.raw_description, category="other",
        merchant_confidence=1.0)
    dups = sorted(f.merchant for f in detect(df) if f.kind == "duplicate")
    assert dups == ["GYM", "TV STORE"]
