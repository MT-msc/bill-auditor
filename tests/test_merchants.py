import pytest
from conftest import STATEMENTS, load_truth, truth_frame

from app.llm import TokenUsage
from app.merchants import CATEGORIES, clean, match_merchants


def test_cleanup_strips_prefixes_ids_and_phone_numbers():
    assert clean("SQ *IRONWORKS FIT") == "ironworks fit"
    assert clean("PAYPAL *SPOTIFY") == "spotify"
    assert clean("TST* LUNA TAQUERIA") == clean("LUNA TAQUERIA") == "luna taqueria"
    assert clean("GREENLEAF MARKET #0112") == clean("GreenLeaf Market 0457") == "greenleaf market"
    assert clean("SPOTIFY USA 877-778-1161") == "spotify usa"
    assert clean("ONLINE TRANSFER TO SAV ACCT ****9876") == "online transfer to sav acct"


@pytest.mark.parametrize("name", STATEMENTS)
def test_cleanup_reduces_the_work_for_the_llm(name):
    raws = set(load_truth(name)["merchant_map"])
    assert len({clean(r) for r in raws}) < len(raws)


@pytest.mark.parametrize("name", STATEMENTS)
def test_truth_categories_are_known(name):
    assert set(load_truth(name)["categories"].values()) <= set(CATEGORIES)


def grouping_accuracy(pred: dict, truth: dict) -> float:
    """A raw string counts as correct if it is grouped with exactly the right siblings
    (the names the model picks don't matter, only the grouping)."""
    def groups(mapping):
        by_name = {}
        for raw, name in mapping.items():
            by_name.setdefault(name, set()).add(raw)
        return {raw: frozenset(by_name[name]) for raw, name in mapping.items()}
    p, t = groups(pred), groups(truth)
    return sum(p[r] == t[r] for r in t) / len(t)


@pytest.mark.llm
def test_llm_groups_merchants_of_statement_a():
    df = truth_frame("statement_a")[["id", "date", "raw", "amount"]].rename(columns={"raw": "raw_description"})
    out = match_merchants(df, TokenUsage())
    pred = dict(zip(out.raw_description, out.merchant))
    accuracy = grouping_accuracy(pred, load_truth("statement_a")["merchant_map"])
    assert accuracy >= 0.85, accuracy
