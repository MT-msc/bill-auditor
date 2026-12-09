import re

import pytest
from conftest import STATEMENTS, load_csv, load_truth

from app.ingest import ColumnMapping, MappingError, apply_mapping, ingest, mask_numbers, read_csv
from app.llm import TokenUsage

CORRECT = {
    "statement_a": ColumnMapping(date_column="Date", date_format="%m/%d/%Y", description_column="Description",
                                 amount_column="Amount", amount_sign="negative_is_spending"),
    "statement_b": ColumnMapping(date_column="Posting Date", date_format="%Y-%m-%d", description_column="Payee",
                                 debit_column="Debit", credit_column="Credit"),
    "statement_c": ColumnMapping(date_column="transaction_date", date_format="%d/%m/%Y",
                                 description_column="merchant_raw", amount_column="amount",
                                 amount_sign="positive_is_spending", balance_column="balance"),
}


def assert_matches_truth(df, name):
    truth = load_truth(name)["transactions"]
    assert len(df) == len(truth)
    assert df.date.tolist() == [t["date"] for t in truth]
    assert df.amount.tolist() == pytest.approx([t["amount"] for t in truth])


# ---------- masking ----------
def test_mask_card_and_account_numbers():
    assert mask_numbers("ATM WITHDRAWAL CARD 4000123456789010") == "ATM WITHDRAWAL CARD ****9010"
    assert mask_numbers("PAYMENT CARD 4000 1234 5678 9010") == "PAYMENT CARD ****9010"
    assert mask_numbers("ONLINE TRANSFER TO SAV ACCT 004512339876") == "ONLINE TRANSFER TO SAV ACCT ****9876"


def test_mask_a_payment_coupon_scan_line():
    # Found on real card statements: the coupon's machine-readable line is 20-41 digits and
    # embeds the full card number. It used to pass through (only 8-19 digits were masked).
    scan = "0000000040001234567890100000000000000001"
    assert mask_numbers(f"Payment coupon\n{scan}\n12345678901234567890 X") == "Payment coupon\n****0001\n****7890 X"


def test_mask_leaves_dates_amounts_and_names_alone():
    for text in ["2026-06-12", "20260612", "2,875.40", "NETFLIX.COM", "SQ *IRONWORKS FIT", "Spotify P2F3A9C1D"]:
        assert mask_numbers(text) == text


@pytest.mark.parametrize("name", STATEMENTS)
def test_no_long_numbers_reach_the_llm(name):
    raw = read_csv(load_csv(name))
    for cell in raw.to_numpy().ravel():
        if re.search(r"[A-Za-z]", cell):
            assert not re.search(r"\d{8,}", cell), cell


# ---------- validation of a mapping (no LLM) ----------
@pytest.mark.parametrize("name", STATEMENTS)
def test_correct_mapping_reproduces_truth(name):
    df = apply_mapping(read_csv(load_csv(name)), CORRECT[name])
    assert_matches_truth(df, name)


def test_reversed_sign_is_caught_by_balance_column():
    wrong = CORRECT["statement_c"].model_copy(update={"amount_sign": "negative_is_spending"})
    with pytest.raises(MappingError, match="reversed"):
        apply_mapping(read_csv(load_csv("statement_c")), wrong)


def test_reversed_sign_is_caught_without_balance_column():
    wrong = CORRECT["statement_a"].model_copy(update={"amount_sign": "positive_is_spending"})
    with pytest.raises(MappingError, match="reversed"):
        apply_mapping(read_csv(load_csv("statement_a")), wrong)


def test_wrong_date_format_is_caught():
    wrong = CORRECT["statement_c"].model_copy(update={"date_format": "%m/%d/%Y"})
    with pytest.raises(MappingError, match="did not parse"):
        apply_mapping(read_csv(load_csv("statement_c")), wrong)


def test_unknown_column_is_caught():
    wrong = CORRECT["statement_a"].model_copy(update={"amount_column": "Amt"})
    with pytest.raises(MappingError, match="not in the header"):
        apply_mapping(read_csv(load_csv("statement_a")), wrong)


# ---------- end to end with the LLM ----------
@pytest.mark.llm
@pytest.mark.parametrize("name", STATEMENTS)
def test_llm_mapping_reproduces_truth(name):
    df, mapping, notes = ingest(load_csv(name), TokenUsage())
    assert_matches_truth(df, name)
