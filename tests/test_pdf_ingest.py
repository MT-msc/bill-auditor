import json
import re
from types import SimpleNamespace

import pandas as pd
import pytest
from conftest import SAMPLES, load_csv, load_truth
from fpdf import FPDF

from app.ingest import MappingError, mask_numbers
from app.llm import TokenUsage
from app import pdf_ingest
from app.pdf_ingest import (ExtractedStatement, PdfTransaction, StatementInfo, check_statement, combine,
                            ingest_pdf_texts, ingest_pdfs, is_reconciled, mark_internal_transfers, pdf_text,
                            printed_amounts, printed_as_negative, printed_plain, tidy)
from app.prepare import prepare

PDFS = SAMPLES / "pdf"
MANIFEST = json.loads((PDFS / "manifest.json").read_text())


def pdf_bytes(file: str) -> bytes:
    return (PDFS / file).read_bytes()


LAST4 = {"statement_a": "2301", "statement_b": "1122", "statement_c": "5566"}  # the masked account numbers


def truth_rows(file: str) -> list[dict]:
    m = MANIFEST[file]
    by_id = {r["id"]: r for r in load_truth(m["statement"])["transactions"]}
    return [by_id[i] for i in m["ids"]]


def true_reading(file: str) -> ExtractedStatement:
    """What a perfect reader returns for one sample PDF."""
    m = MANIFEST[file]
    rows = truth_rows(file)
    return ExtractedStatement(
        institution=m["institution"], account_last4=m["account_last4"] or LAST4[m["statement"]],
        account_type=m["account_type"], period_start=m["period_start"], period_end=m["period_end"],
        opening_balance=m["opening_balance"], closing_balance=m["closing_balance"],
        transactions=[PdfTransaction(date=r["date"], description=mask_numbers(r["raw"]), amount=r["amount"])
                      for r in rows])


def with_rows(st: ExtractedStatement, rows: list[PdfTransaction]) -> ExtractedStatement:
    return st.model_copy(update={"transactions": rows})


def make_pdf(lines: list[str], **encryption) -> bytes:
    pdf = FPDF()
    pdf.add_page()
    pdf.set_font("Helvetica", size=10)
    for line in lines:
        pdf.cell(0, 6, line)
        pdf.ln(6)
    if encryption:
        pdf.set_encryption(**encryption)
    return bytes(pdf.output())


A_JUNE = "statement_a_2026-06.pdf"


# ---------- reading the PDF text (no LLM) ----------
def test_every_sample_row_is_in_exactly_one_pdf():
    for name, n_files in (("statement_a", 6), ("statement_b", 6), ("statement_c", 6), ("statement_d", 18)):
        files = [f for f, m in MANIFEST.items() if m["statement"] == name]
        assert len(files) == n_files
        ids = [i for f in files for i in MANIFEST[f]["ids"]]
        assert sorted(ids) == sorted(r["id"] for r in load_truth(name)["transactions"])
    assert all(len(m["ids"]) == m["n_transactions"] for m in MANIFEST.values())


@pytest.mark.parametrize("file", sorted(MANIFEST))
def test_text_is_extracted_with_account_numbers_masked(file):
    text = pdf_text(file, pdf_bytes(file))
    assert text.count("--- page ") == MANIFEST[file]["pages"]  # every page is read
    assert not re.search(r"\d{8,}", text)                     # no account / card number reaches the LLM
    if MANIFEST[file]["prints_full_number"]:
        assert re.search(r"\*{4}\d{4}", text)                 # ... it is masked, not dropped


@pytest.mark.parametrize("file", sorted(MANIFEST))
def test_a_perfect_reading_passes_every_check(file):
    assert check_statement(true_reading(file), pdf_text(file, pdf_bytes(file))) == []


def test_scanned_pdf_is_refused():
    pdf = FPDF()
    pdf.add_page()
    pdf.rect(20, 20, 100, 50)  # a page with no text layer, like a scan
    with pytest.raises(MappingError, match="no readable text"):
        pdf_text("scan.pdf", bytes(pdf.output()))


def test_password_protected_pdf_is_refused():
    data = make_pdf(["Statement"] * 5, owner_password="owner", user_password="secret")
    with pytest.raises(MappingError, match="password-protected"):
        pdf_text("locked.pdf", data)


def test_a_file_that_is_not_a_pdf_is_refused():
    with pytest.raises(MappingError, match="not a readable PDF"):
        pdf_text("statement.pdf", b"Date,Description,Amount\n")


# ---------- the checks in code (no LLM) ----------
def text_and_reading():
    return pdf_text(A_JUNE, pdf_bytes(A_JUNE)), true_reading(A_JUNE)


def test_a_row_with_the_wrong_sign_is_named():
    text, st = text_and_reading()
    rows = list(st.transactions)
    rows[4] = rows[4].model_copy(update={"amount": -rows[4].amount})
    problems = check_statement(with_rows(st, rows), text)
    assert len(problems) == 1
    assert "wrong sign" in problems[0] and rows[4].description in problems[0]


def test_a_missing_row_is_caught_by_the_balances():
    text, st = text_and_reading()
    dropped = st.transactions[7]
    problems = check_statement(with_rows(st, st.transactions[:7] + st.transactions[8:]), text)
    assert len(problems) == 1
    assert f"{abs(dropped.amount):,.2f} may be missing" in problems[0]


def test_a_row_listed_twice_is_caught():
    text, st = text_and_reading()
    problems = check_statement(with_rows(st, st.transactions + [st.transactions[3]]), text)
    assert len(problems) == 1 and "listed twice" in problems[0]


def test_all_signs_reversed_is_caught():
    text, st = text_and_reading()
    rows = [t.model_copy(update={"amount": -t.amount}) for t in st.transactions]
    problems = check_statement(with_rows(st, rows), text)
    assert len(problems) == 1 and "Every sign looks reversed" in problems[0]
    assert "may be missing" not in problems[0]


def test_a_wrong_year_is_caught():
    text, st = text_and_reading()
    rows = [t.model_copy(update={"date": "2025" + t.date[4:]}) if i < 3 else t
            for i, t in enumerate(st.transactions)]
    problems = check_statement(with_rows(st, rows), text)
    assert len(problems) == 1 and problems[0].startswith("3 dates") and "wrong year" in problems[0]


def test_made_up_rows_are_caught_even_if_the_total_still_adds_up():
    text, st = text_and_reading()
    a, b = st.transactions[0], st.transactions[1]
    fake = [a.model_copy(update={"amount": a.amount + 1.11}),
            b.model_copy(update={"description": "ZZ MADE UP MERCHANT", "amount": b.amount - 1.11})]
    problems = check_statement(with_rows(st, fake + st.transactions[2:]), text)  # still reconciles
    assert any("amounts are not printed" in p and a.description in p for p in problems)
    assert any("descriptions are not printed" in p and "ZZ MADE UP" in p for p in problems)


def test_amounts_attached_to_the_wrong_rows_are_caught():
    text, st = text_and_reading()
    rows = list(st.transactions)
    unique = [k for k, r in enumerate(rows) if sum(o.description == r.description for o in rows) == 1]
    i, j = unique[0], unique[len(unique) // 2]  # two merchants seen once, far apart on the page
    assert abs(rows[i].amount - rows[j].amount) > 1
    rows[i], rows[j] = (rows[i].model_copy(update={"amount": rows[j].amount}),
                        rows[j].model_copy(update={"amount": rows[i].amount}))  # total unchanged
    problems = check_statement(with_rows(st, rows), text)
    assert len(problems) == 1 and problems[0].startswith("2 amounts are not on the same line")


def test_a_made_up_balance_is_caught():
    text, st = text_and_reading()
    problems = check_statement(st.model_copy(update={"closing_balance": 1234.56}), text)
    assert any("closing balance 1,234.56 is not printed" in p for p in problems)


CARD_TEXT = """Demo Card Services
Statement period 11/05/2026 - 12/04/2026
Previous balance 500.00
New balance 650.00
11/10 STREAMFLIX 15.99
11/12 GROCER 0042 234.01
11/20 PAYMENT THANK YOU -100.00"""
CARD = ExtractedStatement(
    institution="Demo Card Services", account_last4=None, account_type="credit_card", period_start="2026-11-05", period_end="2026-12-04",
    opening_balance=500.00, closing_balance=650.00,
    transactions=[PdfTransaction(date="2026-11-10", description="STREAMFLIX", amount=-15.99),
                  PdfTransaction(date="2026-11-12", description="GROCER 0042", amount=-234.01),
                  PdfTransaction(date="2026-11-20", description="PAYMENT THANK YOU", amount=100.00)])


def test_credit_card_balances_go_up_with_spending():
    assert check_statement(CARD, CARD_TEXT) == []


def test_amounts_under_a_dollar_without_a_leading_zero_are_recognised():
    assert printed_amounts("RIDE  -.40   TIP $.99   FEE 0.25   1,234.56") == {0.40, 0.99, 0.25, 1234.56}
    assert printed_amounts("12.40   1,000.40   v2.40") == {12.40, 1000.40, 2.40}  # no stray 0.40
    text = CARD_TEXT.replace("New balance 650.00", "New balance 649.60") + "\n11/22 RIDE SHARE ADJUSTMENT -.40"
    credit = PdfTransaction(date="2026-11-22", description="RIDE SHARE ADJUSTMENT", amount=0.40)
    assert check_statement(CARD.model_copy(update={"closing_balance": 649.60,
                                                   "transactions": CARD.transactions + [credit]}), text) == []


def test_credit_card_read_as_bank_account_gets_a_hint():
    problems = check_statement(CARD.model_copy(update={"account_type": "bank_account"}), CARD_TEXT)
    assert len(problems) == 1 and "add up if this is a credit_card statement" in problems[0]


CREDIT_BALANCE_TEXT = """Demo Card Services
Statement period 01/21/2026 - 02/20/2026
Previous Balance                -$12.50
Payment, Credits               -$300.00
Purchases                      +$312.50
New Balance                       $0.00
01/25  PAYMENT THANK YOU        -300.00
01/30  GROCER 0042               312.50"""
CREDIT_BALANCE = ExtractedStatement(
    institution="Demo Card Services", account_last4=None, account_type="credit_card",
    period_start="2026-01-21", period_end="2026-02-20", opening_balance=-12.50, closing_balance=0.00,
    transactions=[PdfTransaction(date="2026-01-25", description="PAYMENT THANK YOU", amount=300.00),
                  PdfTransaction(date="2026-01-30", description="GROCER 0042", amount=-312.50)])


def test_a_card_that_starts_with_a_credit_balance_reconciles():
    assert check_statement(CREDIT_BALANCE, CREDIT_BALANCE_TEXT) == []  # the bank owed you 12.50


def test_a_dropped_minus_sign_on_a_balance_is_put_back_in_code():
    # Found on a real statement: rows right, "-$12.50" read as 12.50. With a closing balance
    # of 0 this looks exactly like "every sign reversed", which sent the retry the wrong way.
    dropped = CREDIT_BALANCE.model_copy(update={"opening_balance": 12.50})
    assert check_statement(dropped, CREDIT_BALANCE_TEXT)          # the check alone rejects it
    fixed = tidy(dropped, CREDIT_BALANCE_TEXT)
    assert fixed.opening_balance == -12.50 and check_statement(fixed, CREDIT_BALANCE_TEXT) == []
    assert tidy(CREDIT_BALANCE, CREDIT_BALANCE_TEXT) == CREDIT_BALANCE  # a right reading is left alone


def test_a_balance_equal_to_a_payment_keeps_its_sign():
    text = "Previous Balance $300.00\nNew Balance $0.00\n01/25 PAYMENT THANK YOU -300.00"
    st = CREDIT_BALANCE.model_copy(update={"opening_balance": 300.00})
    assert tidy(st, text).opening_balance == 300.00  # -300.00 is the payment, not a balance line


def test_a_rewards_points_balance_is_not_used_for_arithmetic():
    text = CREDIT_BALANCE_TEXT + "\nPrevious points balance 1,200"
    problems = check_statement(CREDIT_BALANCE.model_copy(update={"opening_balance": 1200.0}), text)
    assert len(problems) == 1 and "never a rewards points balance" in problems[0]  # no misleading sums


def test_a_refund_read_as_a_purchase_is_named():
    text = CREDIT_BALANCE_TEXT + ("\n02/01  AUTOPAY THANK YOU          -50.00"
                                  "\n02/02  STREAMING CO REFUND        -9.99\n02/03  BOOKSHOP                 9.99")
    st = CREDIT_BALANCE.model_copy(update={"transactions": CREDIT_BALANCE.transactions + [
        PdfTransaction(date="2026-02-01", description="AUTOPAY THANK YOU", amount=50.00),
        PdfTransaction(date="2026-02-02", description="STREAMING CO REFUND", amount=-9.99),  # should be +
        PdfTransaction(date="2026-02-03", description="BOOKSHOP", amount=-9.99)]})
    problems = check_statement(st, text)
    assert "printed with a minus sign (or CR) is money in" in problems[0] and "STREAMING CO REFUND" in problems[0]


def test_a_skipped_payments_section_is_pointed_at_its_printed_total():
    st = CREDIT_BALANCE.model_copy(update={"transactions": CREDIT_BALANCE.transactions[1:]})
    problems = check_statement(st, CREDIT_BALANCE_TEXT.replace("Previous Balance                -$12.50",
                                                               "Previous Balance                -$12.50\nPayments total   -300.00"))
    assert "may be missing: it is printed on the line '01/25 PAYMENT THANK YOU -300.00'" in problems[0]


def minus_credit_card_text(rows_printed: list[tuple[str, str, str]], previous: str = "$0.00", new: str = "$0.00") -> str:
    lines = ["Demo Card Services", f"Previous Balance   {previous}", f"New Balance   {new}"]
    return "\n".join(lines + [f"{d}   {desc}        {amt}" for d, desc, amt in rows_printed])


CARD_ROWS = ([("02/03", "PAYMENT THANK YOU", "-149.91"), ("02/04", "STREAMING CO REFUND", "-9.99")]
              + [(f"02/{10 + i}", f"SHOP NUMBER {i}", "15.99") for i in range(10)])


def card_reading(signs: dict[str, int]) -> ExtractedStatement:
    """A reading of CARD_ROWS; signs gives the sign the 'model' used for payment/refund/purchases."""
    rows = [PdfTransaction(date="2026-02-03", description="PAYMENT THANK YOU", amount=149.91 * signs["payment"]),
            PdfTransaction(date="2026-02-04", description="STREAMING CO REFUND", amount=9.99 * signs["refund"])]
    rows += [PdfTransaction(date=f"2026-02-{10 + i}", description=f"SHOP NUMBER {i}", amount=15.99 * signs["shop"])
             for i in range(10)]
    return CREDIT_BALANCE.model_copy(update={"opening_balance": 0.0, "closing_balance": 0.0, "transactions": rows})


@pytest.mark.parametrize("signs", [
    {"payment": -1, "refund": -1, "shop": 1},   # printed signs copied as they are
    {"payment": -1, "refund": -1, "shop": -1},  # payments read as money out
    {"payment": 1, "refund": -1, "shop": -1},   # a refund read as a purchase
])
def test_card_signs_are_fixed_in_code_when_the_balances_prove_it(signs):
    # All three found on the user's real card statements (paid in full: balances 0 and 0).
    text = minus_credit_card_text(CARD_ROWS)
    fixed = tidy(card_reading(signs), text)
    assert [t.amount for t in fixed.transactions[:3]] == [149.91, 9.99, -15.99]
    assert check_statement(fixed, text) == []


def test_card_signs_are_left_alone_when_nothing_proves_a_fix():
    text = minus_credit_card_text(CARD_ROWS, new="$5.00")  # the balances don't fit any reading: the checks decide
    st = card_reading({"payment": 1, "refund": -1, "shop": -1}).model_copy(update={"closing_balance": 5.0})
    assert tidy(st, text) == st and check_statement(st, text)


def test_a_card_paid_in_full_with_every_sign_reversed_is_caught():
    rows = [PdfTransaction(date="2026-02-01", description=f"SHOP {i}", amount=10.0) for i in range(12)]
    rows.append(PdfTransaction(date="2026-02-10", description="PAYMENT THANK YOU", amount=-120.0))
    text = "Demo Card Services\nPrevious Balance $0.00\nNew Balance $0.00\n" + "\n".join(
        f"02/01  SHOP {i}  10.00" for i in range(12)) + "\n02/10  PAYMENT THANK YOU  -120.00"
    st = CREDIT_BALANCE.model_copy(update={"opening_balance": 0.0, "transactions": rows})
    assert is_reconciled(st)  # it adds up...
    assert any("signs are probably reversed" in p for p in check_statement(st, text))  # ...but is caught


def test_small_copying_slips_snap_to_the_printed_text_but_made_up_rows_do_not():
    text = "02/02  CITYBUS PAYGO DEMOTOWN ZZ        2.20\n02/03  BOOKSHOP          9.99"
    st = CREDIT_BALANCE.model_copy(update={"transactions": [
        PdfTransaction(date="2026-02-02", description="CITYYBUS PAYGO DEMOTOWN ZZ", amount=-2.20),
        PdfTransaction(date="2026-02-03", description="ZZ MADE UP", amount=-9.99)]})
    fixed = tidy(st, text).transactions
    assert fixed[0].description == "CITYBUS PAYGO DEMOTOWN ZZ" and fixed[1].description == "ZZ MADE UP"


def test_letters_written_in_another_alphabet_snap_to_the_printed_text():
    text = CREDIT_BALANCE_TEXT + "\n02/02  METROTRANSIT PAYGO DEMOTOWN ZZ        2.20"
    st = CREDIT_BALANCE.model_copy(update={"transactions": [
        PdfTransaction(date="2026-01-30", description="GR\u041eC\u0415R 0042", amount=-312.50),  # Cyrillic O, E (look)
        PdfTransaction(date="2026-02-02", description="METROT\u0440\u0430\u043d\u0441IT PAYGO DEMOTOWN ZZ",
                       amount=-2.20)]})  # 'rans' in Cyrillic (sound)
    assert [t.description for t in tidy(st, text).transactions] == ["GROCER 0042", "METROTRANSIT PAYGO DEMOTOWN ZZ"]


def test_a_description_still_not_printed_is_reported_with_the_printed_text():
    st = CREDIT_BALANCE.model_copy(update={"transactions": [
        CREDIT_BALANCE.transactions[0],
        PdfTransaction(date="2026-01-30", description="GROCERY STORE 0042", amount=-312.50)]})
    problems = check_statement(st, CREDIT_BALANCE_TEXT)
    assert len(problems) == 1 and "(printed: 'GROCER 0042')" in problems[0] and "alphabet" in problems[0]


def test_printed_as_negative():
    assert printed_as_negative(12.5, "Previous Balance -$12.50")
    assert printed_as_negative(0.4, "RIDE -.40") and printed_as_negative(1234.5, "1,234.50 CR")
    assert printed_as_negative(7.0, "Fee ($7.00)")
    assert not printed_as_negative(12.5, "New Balance $12.50   -$112.50")


def test_no_balances_falls_back_to_the_sign_rule():
    st = CARD.model_copy(update={"opening_balance": None, "closing_balance": None})
    assert check_statement(st, CARD_TEXT) == []  # too few rows to judge the signs
    text, june = text_and_reading()
    flipped = [t.model_copy(update={"amount": -t.amount}) for t in june.transactions]
    unbalanced = june.model_copy(update={"opening_balance": None, "closing_balance": None,
                                         "transactions": flipped})
    assert any("probably reversed" in p for p in check_statement(unbalanced, text))


# ---------- combining statements (no LLM) ----------
def info(st: ExtractedStatement, file: str) -> StatementInfo:
    return StatementInfo(file, "", st.account_type, st.period_start, st.period_end, st.opening_balance,
                         st.closing_balance, len(st.transactions), True, False)


def test_combine_sorts_by_date_and_uses_a_repeated_statement_once():
    july, june = true_reading("statement_a_2026-07.pdf"), true_reading(A_JUNE)
    read = [(july, info(july, "july.pdf")), (june, info(june, "june.pdf")), (june, info(june, "copy.pdf"))]
    df, notes = combine(read)
    assert len(df) == len(june.transactions) + len(july.transactions)
    assert df.date.is_monotonic_increasing and df.id.tolist() == list(range(1, len(df) + 1))
    assert read[2][1].skipped == "same statement as copy.pdf" or read[1][1].skipped == "same statement as copy.pdf"
    assert len(notes) == 1 and "used only once" in notes[0]


def test_mixed_upload_is_refused_before_any_llm_call():
    with pytest.raises(MappingError, match="not several CSVs or a mix"):
        prepare([("a.csv", load_csv("statement_a")), (A_JUNE, pdf_bytes(A_JUNE))])


def test_unreadable_pdf_fails_before_any_llm_call():
    usage = TokenUsage()
    with pytest.raises(MappingError, match="no readable text"):
        ingest_pdfs([(A_JUNE, pdf_bytes(A_JUNE)), ("blank.pdf", make_pdf([]))], usage)
    assert usage.llm_calls == 0


# ---------- end to end with the LLM ----------
@pytest.mark.llm
@pytest.mark.parametrize("file", ["statement_a_2026-07.pdf",            # no year printed, $0.00 trial
                                  "statement_b_2026-06.pdf",            # Withdrawals / Deposits columns
                                  "statement_c_2026-07.pdf",            # DD/MM/YYYY, brought-forward row
                                  "statement_d_checking_2026-09.pdf",   # sign only from section headings
                                  "statement_d_northwind_2026-08.pdf",  # card: fees, interest, TOTAL lines
                                  "statement_d_summit_2026-07.pdf"])    # card: trans + post date, CR
def test_llm_reads_a_sample_pdf_exactly(file):
    df, infos, notes = ingest_pdfs([(file, pdf_bytes(file))], TokenUsage())
    expected = true_reading(file)
    m = MANIFEST[file]
    assert infos[0].reconciled and infos[0].account_type == m["account_type"]
    assert infos[0].account.endswith(m["account_last4"] or LAST4[m["statement"]])
    assert (infos[0].opening_balance, infos[0].closing_balance) == (m["opening_balance"], m["closing_balance"])
    got = sorted(zip(df.date, df.raw_description, df.amount.round(2)))
    want = sorted((t.date, " ".join(t.description.split()), round(t.amount, 2)) for t in expected.transactions)
    assert got == want


# ---------- several accounts (no LLM) ----------
def d_files(account: str | None = None) -> list[str]:
    return sorted(f for f, m in MANIFEST.items()
                  if m["statement"] == "statement_d" and account in (None, m["account_last4"]))


def test_institution_and_account_digits_must_be_printed():
    file = "statement_d_northwind_2026-08.pdf"
    text, st = pdf_text(file, pdf_bytes(file)), true_reading(file)
    assert check_statement(st.model_copy(update={"institution": "Northwind Card"}), text) != []
    assert any("digits 9999" in p for p in check_statement(st.model_copy(update={"account_last4": "9999"}), text))
    assert any("exactly 4 digits" in p for p in check_statement(st.model_copy(update={"account_last4": "44"}), text))


def test_statements_from_three_accounts_are_labelled_and_card_payments_matched():
    read = [(true_reading(f), info(true_reading(f), f)) for f in d_files()]
    df, notes = combine(read)
    assert sorted(df.account.unique()) == ["Maple Demo Bank ****3318", "Northwind Demo Card ****4417",
                                           "Summit Test Bank ****8820"]
    assert all(i.account.endswith(MANIFEST[i.file]["account_last4"]) for _, i in read)
    truth = load_truth("statement_d")["transactions"]
    key = lambda d, raw, amount: (d, " ".join(mask_numbers(raw).split()), round(amount, 2))
    expected = {key(t["date"], t["raw"], t["amount"]) for t in truth if t["internal_transfer"]}
    assert {key(r.date, r.raw_description, r.amount) for r in df.itertuples() if r.internal_transfer} == expected
    assert len(expected) == 22 and any("Matched 11 payments" in n for n in notes)


def test_an_issuer_spelled_differently_in_one_month_is_still_one_account():
    files = d_files("4417")
    read = [(true_reading(f), info(true_reading(f), f)) for f in files]
    read[0][0].institution = "NORTHWIND DEMO CARD"
    df, _ = combine(read)
    assert df.account.unique().tolist() == ["Northwind Demo Card ****4417"]


def transfers(rows) -> list[bool]:
    df = pd.DataFrame(rows, columns=["date", "amount", "account"])
    return mark_internal_transfers(df).tolist()


def test_transfer_matching_needs_two_accounts_close_dates_and_the_same_amount():
    assert transfers([("2026-06-01", -500.0, "chk"), ("2026-06-03", 500.0, "card")]) == [True, True]
    assert transfers([("2026-06-01", -500.0, "chk"), ("2026-06-03", 500.0, "chk")]) == [False, False]
    assert transfers([("2026-06-01", -500.0, "chk"), ("2026-06-09", 500.0, "card")]) == [False, False]
    assert transfers([("2026-06-01", -500.0, "chk"), ("2026-06-02", 499.0, "card")]) == [False, False]
    # each payment pairs once, with the closest date
    assert transfers([("2026-06-01", -80.0, "chk"), ("2026-06-05", 80.0, "card"),
                      ("2026-06-02", 80.0, "card")]) == [True, False, True]


def test_a_card_never_pays_another_card():
    # Found on real data (3 cards, no checking): a $300 purchase on one card matched a $300
    # payment to another. Money must leave a bank account to be a transfer.
    df = pd.DataFrame([("2026-06-01", -300.0, "card A"), ("2026-06-03", 300.0, "card B"),
                       ("2026-06-10", -90.0, "chk"), ("2026-06-11", 90.0, "card B")],
                      columns=["date", "amount", "account"])
    assert mark_internal_transfers(df, bank_accounts={"chk"}).tolist() == [False, False, True, True]


# ---------- one statement that can't be proven doesn't stop the others ----------
def fake_reader(monkeypatch, readings: dict[str, list[ExtractedStatement]]) -> list[str]:
    """The reader without the model: each statement text gets its readings in turn (the last
    one again if asked more often). Returns the steps run, to count the retries."""
    steps = []

    def run(agent, prompt, usage, step, **kwargs):
        steps.append(step)
        text = next(t for t in readings if prompt.startswith(f"Statement text:\n{t}"))
        tries = readings[text]
        return SimpleNamespace(final_output=tries.pop(0) if len(tries) > 1 else tries[0])
    monkeypatch.setattr(pdf_ingest, "run", run)
    return steps


UNPROVEN = CREDIT_BALANCE.model_copy(update={"transactions": CREDIT_BALANCE.transactions[1:]})  # payment missed
ODD_WORDING = CREDIT_BALANCE.model_copy(update={"transactions": [
    CREDIT_BALANCE.transactions[0], PdfTransaction(date="2026-01-30", description="GROCERY STORE 0042", amount=-312.50)]})


def test_a_statement_whose_numbers_cant_be_proven_is_left_out_and_the_others_are_used(monkeypatch):
    steps = fake_reader(monkeypatch, {CARD_TEXT: [CARD], CREDIT_BALANCE_TEXT: [UNPROVEN]})
    df, infos, notes = ingest_pdf_texts([("nov.pdf", CARD_TEXT), ("feb.pdf", CREDIT_BALANCE_TEXT)], TokenUsage())
    assert len(df) == len(CARD.transactions) and len(steps) == 3  # one retry, for feb.pdf only
    feb = next(i for i in infos if i.file == "feb.pdf")
    assert feb.skipped.startswith("its numbers could not be verified") and not feb.reconciled
    assert any(n.startswith("Left out feb.pdf") for n in notes)


def test_when_no_statement_can_be_proven_the_reason_is_shown(monkeypatch):
    fake_reader(monkeypatch, {CREDIT_BALANCE_TEXT: [UNPROVEN]})
    with pytest.raises(MappingError, match="feb.pdf: its numbers could not be verified"):
        ingest_pdf_texts([("feb.pdf", CREDIT_BALANCE_TEXT)], TokenUsage())


def test_a_statement_with_only_imperfect_wording_is_used_with_a_note(monkeypatch):
    fake_reader(monkeypatch, {CREDIT_BALANCE_TEXT: [ODD_WORDING]})
    df, infos, notes = ingest_pdf_texts([("feb.pdf", CREDIT_BALANCE_TEXT)], TokenUsage())
    assert len(df) == 2 and infos[0].reconciled and not infos[0].skipped
    assert "GROCER 0042" in infos[0].warning and any("not exactly as printed" in n for n in notes)


@pytest.mark.parametrize("first, retry", [(UNPROVEN, CREDIT_BALANCE), (ODD_WORDING, UNPROVEN)])
def test_the_better_of_the_two_readings_is_kept(monkeypatch, first, retry):
    fake_reader(monkeypatch, {CREDIT_BALANCE_TEXT: [first, retry]})
    df, infos, _ = ingest_pdf_texts([("feb.pdf", CREDIT_BALANCE_TEXT)], TokenUsage())
    assert len(df) == 2 and infos[0].reconciled and infos[0].retried


def test_a_wrong_year_on_a_statement_that_spans_new_year_is_fixed():
    text = ("Demo Card Services\nStatement period 12/15/2025 - 01/14/2026\n"
            "12/20 STREAMFLIX 15.99\n01/05 GROCER 0042 20.00")
    st = ExtractedStatement(
        institution="Demo Card Services", account_last4=None, account_type="credit_card",
        period_start="2025-12-15", period_end="2025-01-14", opening_balance=None, closing_balance=None,
        transactions=[PdfTransaction(date="2026-12-20", description="STREAMFLIX", amount=-15.99),
                      PdfTransaction(date="2026-01-05", description="GROCER 0042", amount=-20.00)])
    fixed = tidy(st, text)
    assert fixed.period_end == "2026-01-14" and [t.date for t in fixed.transactions] == ["2025-12-20", "2026-01-05"]
    assert check_statement(fixed, text) == []


def test_a_minus_sign_after_the_amount_counts_as_negative():
    assert printed_as_negative(25.0, "PAYMENT THANK YOU      25.00-") and not printed_plain(25.0, "PAYMENT  25.00-")
    assert printed_plain(25.0, "GROCER 0042   25.00") and not printed_as_negative(25.0, "RATE 25.00-26.00")

