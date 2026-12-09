"""The review step before anything is sent to the model (app/prepare.py): the name and
address are found and hidden, the preview is exactly what the audit sends, and the cost
estimate is sensible. No LLM calls here."""

import json
import re

import pytest
from conftest import SAMPLES, load_csv
from fpdf import FPDF

import app.pdf_ingest as pdf_ingest
from app.audit import read_files
from app.ingest import MappingError, hide_phrases
from app.llm import TokenUsage
from app.pdf_ingest import MAX_FILES, pdf_text
from app.prepare import LARGE_FILES, fmt_cost, prepare, redo, suggest_hidden

PDFS = SAMPLES / "pdf"
MANIFEST = json.loads((PDFS / "manifest.json").read_text())
HOLDER = ["ALEX SAMPLE", "100 EXAMPLE STREET APT 4", "SPRINGFIELD, ST 00000"]  # fictional, on every sample


def pdf_bytes(file: str) -> bytes:
    return (PDFS / file).read_bytes()


def make_pdf(lines: list[str]) -> bytes:
    pdf = FPDF()
    pdf.add_page()
    pdf.set_font("Courier", size=9)
    for line in lines:
        pdf.cell(0, 5, line)
        pdf.ln(5)
    return bytes(pdf.output())


# ---------- the name and address ----------
@pytest.mark.parametrize("file", sorted(MANIFEST))
def test_name_and_address_are_found_and_never_sent(file):
    plan = prepare([(file, pdf_bytes(file))])
    assert plan.hidden == HOLDER
    text = plan.files[0].text
    for phrase in HOLDER:
        assert phrase.lower() not in text.lower()
    assert "[hidden]" in text
    assert not re.search(r"\d{8,}", text)  # account numbers stay masked too


def test_the_banks_own_address_is_not_hidden():
    text = "\n".join([
        "--- page 1 ---",
        "JORDAN EXAMPLE                         RIVER DEMO BANK N.A.",
        "42 TEST AVENUE                         PO BOX 1000",
        "LAKEVIEW, ZZ 99999-1234                CUSTOMER SERVICE, ZZ 11111",
        "",
        "Statement period 06/01/2026 - 06/30/2026",
        "06/03   COFFEE PLACE              4.50     1,200.00",
    ])
    assert suggest_hidden(text) == ["JORDAN EXAMPLE", "42 TEST AVENUE", "LAKEVIEW, ZZ 99999-1234"]


def test_address_on_the_payment_coupon_at_the_bottom_of_page_1():
    # Found on real card statements: the holder's address is only on the coupon, ~65 lines down,
    # next to the bank's remittance address and a sentence with the bank's PO box.
    filler = [f"Some notice text line {i} about your account terms" for i in range(55)]
    text = "\n".join(["--- page 1 ---", *filler,
                      "Send inquiries to: Customer Service, P.O. Box 1234, Lakeview, ZZ 99999-0001 Visit us",
                      "Make your check payable to:",
                      "JORDAN Q EXAMPLE",
                      "4521 W TESTING AVE APT 12B",
                      "LAKEVIEW ZZ 99999-1234",
                      "CARDMEMBER SERVICE",
                      "PO BOX 9999",
                      "RIVERTON ZZ 11111-2222",
                      "--- page 2 ---", "JORDAN Q EXAMPLE", "01/15 COFFEE 4.50"])
    assert suggest_hidden(text) == ["JORDAN Q EXAMPLE", "4521 W TESTING AVE APT 12B", "LAKEVIEW ZZ 99999-1234"]


def test_a_unit_on_its_own_line_is_part_of_the_address():
    text = "--- page 1 ---\nSAM EXAMPLE\n77 DEMO ROAD\nUNIT 5\nTESTVILLE, ZZ 12345\nStatement"
    assert suggest_hidden(text) == ["SAM EXAMPLE", "77 DEMO ROAD", "UNIT 5", "TESTVILLE, ZZ 12345"]


def test_transactions_are_not_mistaken_for_an_address():
    text = "--- page 1 ---\n06/03   STORE NY 10001   45.00\nNo address here"
    assert suggest_hidden(text) == []


def test_hide_phrases_ignores_case_and_spacing():
    text = "Alex  Sample\n100 Example Street APT 4\nNETFLIX.COM 15.49"
    hidden = hide_phrases(text, ["ALEX SAMPLE", "100 EXAMPLE STREET APT 4", "  ", "ab"])
    assert hidden == "[hidden]\n[hidden]\nNETFLIX.COM 15.49"


def test_longer_phrases_are_hidden_first():
    assert hide_phrases("ALEX SAMPLE JR", ["ALEX", "ALEX SAMPLE JR"]) == "[hidden]"


# ---------- the user edits what is hidden ----------
def test_user_can_hide_more_words_and_unhide_suggestions():
    file = "statement_a_2026-06.pdf"
    plan = prepare([(file, pdf_bytes(file))])
    assert "NETFLIX" in plan.files[0].text.upper()
    edited = redo(plan, HOLDER[:2] + ["NETFLIX"])
    assert edited.hidden == HOLDER[:2] + ["NETFLIX"]
    assert "NETFLIX" not in edited.files[0].text.upper()
    assert "SPRINGFIELD" in edited.files[0].text  # the user chose to show the city line
    assert edited.input_tokens <= plan.input_tokens + 50


def test_nothing_hidden_when_the_user_empties_the_list():
    file = "statement_a_2026-06.pdf"
    plan = prepare([(file, pdf_bytes(file))], hide=[])
    assert plan.hidden == []
    assert plan.files[0].text == pdf_text(file, pdf_bytes(file))


def test_a_pdf_without_an_address_block_hides_nothing():
    lines = ["River Demo Bank checking statement", "Statement period 06/01/2026 - 06/30/2026",
             "06/03   COFFEE PLACE DOWNTOWN        4.50", "06/09   GROCERY MARKET WEEKLY       82.10"]
    plan = prepare([("plain.pdf", make_pdf(lines))])
    assert plan.hidden == []
    assert any("couldn't find your name and address" in w for w in plan.warnings)  # the user is told


# ---------- what is approved is what is sent ----------
def test_the_reader_gets_exactly_the_approved_text(monkeypatch):
    files = ["statement_a_2026-06.pdf", "statement_d_summit_2026-07.pdf"]
    plan = redo(prepare([(f, pdf_bytes(f)) for f in files]), HOLDER + ["NETFLIX"])
    sent = []

    def fake_run(agent, prompt, usage, step, **kwargs):
        sent.append(prompt)
        raise MappingError("stop after recording what would be sent")

    monkeypatch.setattr(pdf_ingest, "run", fake_run)
    with pytest.raises(MappingError, match="stop after recording"):
        read_files(plan, TokenUsage(), progress=lambda m: None)
    approved = {f.text for f in plan.files}
    assert sent and all(p.removeprefix("Statement text:\n") in approved for p in sent)
    assert not any("NETFLIX" in p.upper() or "ALEX SAMPLE" in p for p in sent)


def test_the_csv_mapper_gets_the_hidden_words_removed(monkeypatch):
    import app.ingest as ingest
    plan = prepare([("statement_a.csv", load_csv("statement_a"))], hide=["NETFLIX"])
    assert plan.kind == "csv" and "NETFLIX" not in plan.files[0].text.upper()
    sent = []

    def fake_run(agent, prompt, usage, step, **kwargs):
        sent.append(prompt)
        raise MappingError("stop")

    monkeypatch.setattr(ingest, "run", fake_run)
    with pytest.raises(MappingError):
        read_files(plan, TokenUsage(), progress=lambda m: None)
    assert sent and "NETFLIX" not in sent[0].upper()


# ---------- the plan and the cost estimate ----------
def test_plan_for_several_pdfs():
    files = sorted(f for f in MANIFEST if f.startswith("statement_d_"))
    plan = prepare([(f, pdf_bytes(f)) for f in files])
    assert plan.kind == "pdf" and len(plan.files) == 18
    assert plan.llm_calls == 18 + 2
    true_rows = sum(MANIFEST[f]["n_transactions"] for f in files)
    assert true_rows <= sum(f.rows for f in plan.files) <= true_rows * 1.15
    assert plan.input_tokens > plan.output_tokens > 0
    assert 0.01 < plan.cost < 0.25 and not plan.warnings  # the address was found: no warning
    assert plan.seconds % 5 == 0 and 5 <= plan.seconds <= 20


def test_plan_for_a_csv():
    plan = prepare([("statement_b.csv", load_csv("statement_b"))])
    assert plan.kind == "csv" and plan.hidden == [] and plan.llm_calls == 3
    assert len(plan.files[0].text.strip().splitlines()) == 6  # header + 5 rows
    assert plan.cost < 0.01 and fmt_cost(plan.cost) == "under $0.01"


def test_large_upload_is_flagged():
    file = "statement_a_2026-06.pdf"
    plan = prepare([(f"{i}_{file}", pdf_bytes(file)) for i in range(LARGE_FILES + 1)])
    assert plan.warnings and "Large upload" in plan.warnings[0]


@pytest.mark.parametrize("files, message", [
    ([], "No file"),
    ([("a.csv", b"x")] * 2, "not several CSVs or a mix"),
    ([("a.csv", b"date,amount\n"), ("statement_a_2026-06.pdf", b"%PDF-")], "not several CSVs or a mix"),
    ([("x.pdf", b"%PDF-")] * (MAX_FILES + 1), "at most"),
])
def test_bad_uploads_are_refused_before_any_llm_call(files, message):
    with pytest.raises(MappingError, match=message):
        prepare(files)


def test_fmt_cost():
    assert fmt_cost(0.054) == "$0.05"
    assert fmt_cost(None).startswith("unknown")
