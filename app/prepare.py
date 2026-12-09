"""Step 1 of every audit, before any LLM call: read the uploaded files here, show the user
exactly what the model would see, and estimate what the audit will cost. Nothing is sent
until the user approves (human-in-the-loop), optionally after hiding more words.

- PDFs: the full statement text the reader gets, with account numbers masked and the
  account holder's name and address hidden (found automatically from the address block;
  the user can edit the list). What the user approves is exactly what is sent: the audit
  reuses this text instead of reading the PDFs again.
- CSV: the header and first 5 rows the column mapper sees.
Later steps only send things taken from this text: merchant descriptions, the findings,
and the results of questions the user asks.

The estimate uses measured token counts for gpt-5.4-mini (docs/NOTES_FOR_DESIGN.md) and
approximate prices, so it is a guide, not a bill. The eval compares it with real usage.
"""

import re
from dataclasses import dataclass, field

from app.ingest import MAX_ROWS, MappingError, hide_phrases, read_csv
from app.llm import MODEL, PRICES
from app.pdf_ingest import MAX_FILES, MONEY, pdf_text

# Measured on the sample statements (see the eval's "estimate" column).
READ_FIXED_TOKENS = 730        # reader instructions + output schema (re-measured 2026-12-08)
READ_TOKENS_PER_CHAR = 0.35    # statement text (layout mode has many spaces)
OUT_TOKENS_PER_ROW = 27        # the reader writes every transaction back out
OUT_FIXED_TOKENS = 50
MAP_TOKENS = (700, 120)        # CSV column mapping (input, output)
AFTER_READING = (2_800, 650)   # merchant matching + summary, about the same for any upload
PARALLEL_READS = 6
LARGE_COST = 0.25              # dollars: above this, warn before running
LARGE_FILES = 24

DATE = re.compile(r"\b\d{1,2}/\d{1,2}(?:/\d{2,4})?\b|\b(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\.?\s+\d{1,2}\b")
ZIP_LINE = re.compile(r"\b[A-Z]{2},?\s+\d{5}(?:-\d{4})?\b")
STREET = re.compile(r"^\d+[A-Z]?\s+\S")  # a house number, then the street
UNIT = re.compile(r"^(?:APT|UNIT|STE|SUITE|FL|FLOOR|#)\b", re.I)
NAME = re.compile(r"^[A-Za-z][A-Za-z .,'&-]*$")
NOT_PERSONAL = re.compile(r"\b(?:BANK|CARD|CREDIT|UNION|SERVICES?|N\.A\.|P\.?\s?O\.?\s+BOX|STATEMENT|ACCOUNT|"
                          r"PAGE|CUSTOMER|PAYMENT|BALANCE|TOTAL|PERIOD)\b", re.I)


@dataclass
class PreparedFile:
    file: str
    kind: str              # pdf | csv
    data: bytes            # the upload, kept so the preview can be redone with other hidden words
    text: str              # exactly what the model will see for this file
    rows: int              # transactions (estimated for a PDF, counted for a CSV)
    input_tokens: int
    output_tokens: int


@dataclass
class UploadPlan:
    files: list[PreparedFile]
    hidden: list[str]      # phrases replaced by [hidden] before anything is sent
    llm_calls: int
    input_tokens: int
    output_tokens: int
    cost: float | None     # dollars, approximate; None if the model's price is unknown
    seconds: int
    warnings: list[str] = field(default_factory=list)

    @property
    def kind(self) -> str:
        return self.files[0].kind


# ---------- the account holder's name and address ----------
def left_column(line: str) -> str:
    """Layout mode puts columns side by side; the address block is the left one."""
    return re.split(r"\s{3,}", line.strip())[0].strip()


def looks_personal(part: str) -> bool:
    return bool(re.search(r"[A-Za-z]", part)) and not NOT_PERSONAL.search(part) and not MONEY.search(part)


def suggest_hidden(text: str) -> list[str]:
    """The account holder's address block, anywhere on page 1 (at the top, or on the payment
    coupon at the bottom): a 'CITY, ST 12345' line, the street line above it (it starts with a
    house number; a separate APT/UNIT line is allowed), and up to 2 name lines above that,
    printed in the same style (CAPS or not) as the street.
    The bank's own addresses (a PO box, 'Card Services', ...) have no such street line."""
    page = [left_column(line) for line in text.split("--- page 2 ---")[0].splitlines()]
    found = []
    for i, city in enumerate(page):
        if not (ZIP_LINE.search(city) and looks_personal(city)):
            continue
        k = i - 1
        block = [city]
        if k >= 0 and UNIT.match(page[k]) and looks_personal(page[k]):
            block.insert(0, page[k])
            k -= 1
        if k < 0 or not (STREET.match(page[k]) and looks_personal(page[k])):
            continue  # no street line: not a person's address
        block.insert(0, page[k])
        caps = page[k] == page[k].upper()  # an address block is printed in one style (usually CAPS)
        for name in reversed(page[max(0, k - 2):k]):
            if not (NAME.match(name) and looks_personal(name) and len(name.split()) <= 6
                    and (name == name.upper()) == caps):
                break
            block.insert(0, name)
        found += [b for b in block if b not in found]
    return found


# ---------- the cost estimate ----------
def estimated_rows(text: str) -> int:
    """Lines with a date and an amount: roughly the transactions (a few summary lines too)."""
    return sum(1 for line in text.splitlines() if DATE.search(line) and MONEY.search(line))


def price(input_tokens: int, output_tokens: int) -> float | None:
    if MODEL not in PRICES:
        return None
    per_in, per_out = PRICES[MODEL]
    return (input_tokens * per_in + output_tokens * per_out) / 1_000_000


def prepare_pdf(name: str, data: bytes, hide: list[str]) -> PreparedFile:
    text = hide_phrases(pdf_text(name, data), hide)
    rows = estimated_rows(text)
    return PreparedFile(name, "pdf", data, text, rows,
                        READ_FIXED_TOKENS + round(len(text) * READ_TOKENS_PER_CHAR),
                        OUT_FIXED_TOKENS + OUT_TOKENS_PER_ROW * rows)


def prepare_csv(name: str, data: bytes, hide: list[str]) -> PreparedFile:
    raw = read_csv(data, hide)
    sample = raw.head(5).to_csv(index=False)
    return PreparedFile(name, "csv", data, sample, min(len(raw), MAX_ROWS), *MAP_TOKENS)


def prepare(files: list[tuple[str, bytes]], hide: list[str] | None = None) -> UploadPlan:
    """Read the files (no LLM) and plan the audit. hide=None: hide the suggested name and
    address; otherwise hide exactly the given phrases (the user's edited list)."""
    if not files:
        raise MappingError("No file was uploaded.")
    if len(files) > MAX_FILES:
        raise MappingError(f"Please upload at most {MAX_FILES} statements at once.")
    pdfs = [b"%PDF-" in data[:1024] or name.lower().endswith(".pdf") for name, data in files]
    if not all(pdfs) and len(files) > 1:
        raise MappingError("Upload one CSV file, or one or more PDF statements (not several CSVs or a mix).")

    if all(pdfs):
        if hide is None:
            hide = []
            for name, data in files:  # the same person on every statement: collect once
                hide += [p for p in suggest_hidden(pdf_text(name, data)) if p not in hide]
        prepared = [prepare_pdf(name, data, hide) for name, data in files]
    else:
        hide = hide or []
        prepared = [prepare_csv(*files[0], hide)]

    calls = len(prepared) + 2  # one read / mapping per file, then merchants + summary
    tokens_in = sum(p.input_tokens for p in prepared) + AFTER_READING[0]
    tokens_out = sum(p.output_tokens for p in prepared) + AFTER_READING[1]
    cost = price(tokens_in, tokens_out)
    if prepared[0].kind == "pdf":  # reads run 6 at a time; each takes ~1 s + ~0.11 s per row it writes out
        batches = [sorted(p.rows for p in prepared)[::-1][i:i + PARALLEL_READS]
                   for i in range(0, len(prepared), PARALLEL_READS)]
        seconds = 3.5 + sum(1 + 0.11 * max(b) for b in batches)  # + merchants and summary
    else:
        seconds = 5
    warnings = []
    if prepared[0].kind == "pdf" and not hide:
        warnings.append("Nothing is hidden: I couldn't find your name and address on these statements. "
                        "Type them in the box below (one line each), click Update preview, and check the "
                        "preview before approving.")
    if (cost or 0) > LARGE_COST or len(prepared) > LARGE_FILES:
        warnings.append(f"Large upload: {len(prepared)} files, estimated cost {fmt_cost(cost)}. Check it is what "
                        "you meant before approving.")
    return UploadPlan(prepared, list(hide), calls, tokens_in, tokens_out, cost,
                      max(5, 5 * round(seconds / 5)), warnings)


def fmt_cost(cost: float | None) -> str:
    if cost is None:
        return "unknown (no price for this model)"
    return f"${cost:.2f}" if cost >= 0.01 else "under $0.01"


def redo(plan: UploadPlan, hide: list[str]) -> UploadPlan:
    """The same upload with the user's edited list of hidden phrases."""
    return prepare([(f.file, f.data) for f in plan.files], hide)
