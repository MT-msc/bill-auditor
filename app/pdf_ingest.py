"""Read bank / credit card statement PDFs into the same schema as the CSV path:
id, date, raw_description, amount (negative = money out).

1. Pull the text out of each PDF locally (pdfplumber, layout mode keeps the columns lined
   up). No LLM. Scanned or password-protected PDFs are refused with a plain message.
2. Mask account/card numbers (same function as the CSV path) before the LLM sees anything.
3. Ask the LLM (structured output) to copy out the statement period, the opening and
   closing balance, and every transaction. One call per statement, statements in parallel.
4. Check its answer in code:
   - every date falls inside the statement period (catches a wrong year),
   - every amount and description is really printed in the PDF, on the same line
     (catches made-up rows and amounts attached to the wrong row),
   - opening balance + all transactions = closing balance (catches missing, doubled
     or wrong-sign rows). The statement itself is the answer key.
   If a check fails, retry once with the errors. The numbers must be proven: a statement
   whose numbers still fail is left out (the others are still used, and the UI says so).
   The wording may be imperfect: a statement that only fails a wording check is used, with
   a note.
5. Combine the statements. Each one is labelled with its account (issuer + last 4 digits),
   so statements from several cards and bank accounts can be uploaded together. Money that
   leaves one uploaded account and arrives in another (paying a card from checking) is
   marked internal_transfer, so it is not counted as spending twice.
"""

import io
import re
import unicodedata
from difflib import SequenceMatcher
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Literal

import pandas as pd
import pdfplumber
from pydantic import BaseModel, Field

from app.ingest import MAX_ROWS, MappingError, mask_numbers
from app.llm import TokenUsage, make_agent, run

MAX_FILES = 48          # e.g. 4 cards x 12 months
MAX_PAGES = 40          # per PDF
MAX_TEXT_CHARS = 150_000
DAYS_BEFORE_PERIOD = 14  # card statements may list purchases made a little before the period
DAYS_AFTER_PERIOD = 7
TRANSFER_DAYS = 5        # a card payment can take a few days to arrive


# ---------- what the LLM returns ----------
class PdfTransaction(BaseModel):
    date: str = Field(description="YYYY-MM-DD, the transaction date (not the posting date). If the row "
                                  "prints no year, take it from the statement period.")
    description: str = Field(description="The transaction text exactly as printed, not cleaned up or shortened")
    amount: float = Field(description="Negative = money out (purchases, bills, fees, withdrawals, transfers out); "
                                      "positive = money in (deposits, salary, refunds, transfers in, "
                                      "payments made to a credit card)")


class ExtractedStatement(BaseModel):
    institution: str = Field(description="The bank or card issuer, exactly as printed, e.g. 'Demo Bank'")
    account_last4: str | None = Field(description="Last 4 digits of the account or card number as printed "
                                                   "(e.g. from ****1234 or 'ending in 1234'). Null if none.")
    account_type: Literal["bank_account", "credit_card"]
    period_start: str = Field(description="First day of the statement period, YYYY-MM-DD")
    period_end: str = Field(description="Last day of the statement period, YYYY-MM-DD")
    opening_balance: float | None = Field(
        description="Balance at the start of the period as printed (credit card: previous balance owed, "
                    "positive when you owe money). Null if not printed.")
    closing_balance: float | None = Field(
        description="Balance at the end of the period as printed (credit card: new balance owed). "
                    "Null if not printed.")
    transactions: list[PdfTransaction]


@dataclass
class StatementInfo:
    """How one PDF was read: shown in the UI and checked by the evals."""
    file: str
    account: str            # e.g. "Demo Bank ****1234"; the same for every month of one account
    account_type: str
    period_start: str
    period_end: str
    opening_balance: float | None
    closing_balance: float | None
    transactions: int
    reconciled: bool        # opening + transactions == closing, checked in code
    retried: bool
    skipped: str = ""       # why the statement was left out: uploaded twice, or numbers not proven
    warning: str = ""       # used, but some wording is not exactly as printed


READER = make_agent(
    "Statement reader",
    instructions=(
        "You copy the transactions out of one bank or credit card statement. You get the text of "
        "the PDF; spacing keeps the columns roughly lined up. Account and card numbers are masked "
        "as ****1234 on purpose.\n"
        "Return the bank or card issuer, the last 4 digits of the account or card number, the "
        "account type, the statement period, the opening and closing balance as printed, and "
        "every transaction exactly once, in printed order, across all pages and sections. Do NOT "
        "return summary lines, 'TOTAL ...' lines, 'balance brought forward' / 'balance carried "
        "forward' rows, repeated page headers, or running balances as transactions. Fees and "
        "interest charged ARE transactions, and so are payments to a credit card ('Payment Thank "
        "You', AutoPay): never skip the payments and credits section.\n"
        "Balances: the opening and closing MONEY balance (e.g. 'Previous Balance' / 'New Balance', "
        "'Beginning' / 'Ending balance'), never a rewards points balance or the credit limit. Keep "
        "a printed minus sign or CR: on a credit card, a balance printed as -$25.00 or 25.00 CR is "
        "a credit balance (the bank owes you), so return -25.00.\n"
        "For each transaction: the transaction date as YYYY-MM-DD (if a row also has a posting "
        "date, use the transaction date; when no year is printed, use the statement period, and "
        "take care when it spans New Year); the description exactly as printed, letter for letter "
        "(never translate or respell a word, and never switch alphabet); and the amount "
        "as a signed number: NEGATIVE for money out, POSITIVE for money in. Use the column "
        "headings (Withdrawals/Deposits, Paid out/Paid in, Debit/Credit), section headings "
        "(e.g. 'Deposits and Additions' vs 'Withdrawals'), a minus sign (before or after the number, "
        "e.g. -12.34 or 12.34-), parentheses or CR, and the running "
        "balance to decide. If a row also shows a foreign-currency amount or an exchange rate, use the "
        "amount in the account's own currency. On a credit card, purchases, fees and interest are money out "
        "(negative); payments to the card, credits (CR) and refunds are money in (positive). Many "
        "card statements print purchases as plain numbers and payments, refunds and other credits "
        "with a minus sign: there a printed minus means money IN (positive) for EVERY row, "
        "including a refund from a merchant (e.g. 'STORE NAME -29.49' is +29.49).\n"
        "If you are told your previous answer failed a check, read the statement again and "
        "return the whole statement, corrected."
    ),
    output_type=ExtractedStatement,
)


# ---------- 1 + 2. PDF -> masked text (no LLM) ----------
def pdf_text(name: str, data: bytes) -> str:
    """The text of every page, columns kept lined up, account numbers masked."""
    try:
        pdf = pdfplumber.open(io.BytesIO(data))
    except Exception as e:  # pdfminer raises many different types
        if "password" in f"{type(e).__name__} {e}".lower():
            raise MappingError(f"{name} is password-protected. Open it, save a copy without a "
                               "password, and upload that copy.") from e
        raise MappingError(f"{name} is not a readable PDF.") from e
    with pdf:
        if len(pdf.pages) > MAX_PAGES:
            raise MappingError(f"{name} has {len(pdf.pages)} pages; the limit is {MAX_PAGES} per statement.")
        pages = []
        for page in pdf.pages:
            lines = [line.rstrip() for line in (page.extract_text(layout=True) or "").splitlines()]
            pages.append([line for line in lines if line.strip()])

    every_line = [line for page in pages for line in page]
    if sum(c.isalpha() for line in every_line for c in line) < 50:
        raise MappingError(f"{name} has no readable text (it looks like a scan or a photo). Download "
                           "the statement as a PDF from your bank's website instead.")
    indent = min(len(line) - len(line.lstrip()) for line in every_line)
    text = "\n\n".join(f"--- page {i} ---\n" + "\n".join(line[indent:] for line in page)
                       for i, page in enumerate(pages, 1) if page)
    if len(text) > MAX_TEXT_CHARS:
        raise MappingError(f"{name} is too long to read ({len(text):,} characters of text).")
    return mask_numbers(text)  # privacy: before anything reaches the LLM


# ---------- 4. checks in code ----------
# 1,234.56 or 0.40, and also .40 / -.40 / $.40: some banks print amounts under $1 with no leading 0.
MONEY = re.compile(r"(?<![\d,.])(?:\d[\d,]*)?\.\d{2}(?!\d)")


# A transaction line starts with a date: 06/03, 6-3-26, 2026-06-03 or Jun 03.
ROW_START = re.compile(r"^\s*(?:\d{1,4}[/-]\d{1,2}(?:[/-]\d{2,4})?|(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)"
                       r"[a-z]*\.?\s+\d{1,2})\b", re.I)


def printed_amounts(text: str) -> set[float]:
    return {round(float(m.replace(",", "")), 2) for m in MONEY.findall(text)}


def squash(s: str) -> str:
    """Compare text without whitespace: layout mode may add or drop spaces."""
    return re.sub(r"\s+", "", s)


# The model sometimes writes a few letters of a word in another alphabet ('TRANSIT' copied as
# 'TрансIT'). Cyrillic and Greek letters spelled in Latin, by sound and by look, so such a slip
# can still be matched to the printed text.
BY_SOUND = str.maketrans({
    "а": "a", "б": "b", "в": "v", "г": "g", "д": "d", "е": "e", "ж": "zh", "з": "z", "и": "i",
    "к": "k", "л": "l", "м": "m", "н": "n", "о": "o", "п": "p", "р": "r", "с": "s", "т": "t",
    "у": "u", "ф": "f", "х": "h", "ц": "ts", "ч": "ch", "ш": "sh", "щ": "sch", "ъ": "", "ы": "y",
    "ь": "", "э": "e", "ю": "yu", "я": "ya", "і": "i",
    "α": "a", "β": "b", "γ": "g", "δ": "d", "ε": "e", "ζ": "z", "η": "i", "θ": "th", "ι": "i",
    "κ": "k", "λ": "l", "μ": "m", "ν": "n", "ξ": "x", "ο": "o", "π": "p", "ρ": "r", "σ": "s",
    "ς": "s", "τ": "t", "υ": "y", "φ": "f", "χ": "ch", "ψ": "ps", "ω": "o"})
BY_LOOK = str.maketrans({
    "а": "a", "в": "b", "е": "e", "к": "k", "м": "m", "н": "h", "о": "o", "р": "p", "с": "c",
    "т": "t", "у": "y", "х": "x", "і": "i", "ј": "j", "ѕ": "s", "ԁ": "d",
    "α": "a", "β": "b", "ε": "e", "η": "n", "ι": "i", "κ": "k", "ν": "v", "ο": "o", "ρ": "p",
    "τ": "t", "υ": "u", "χ": "x"})


def latin_forms(s: str) -> set[str]:
    """s without spaces, case or accents, with any Cyrillic or Greek letters spelled in Latin
    (one form by sound, one by look; the same form twice for plain Latin text)."""
    s = unicodedata.normalize("NFKD", squash(s).lower())
    s = "".join(c for c in s if not unicodedata.combining(c))
    return {s.translate(BY_SOUND), s.translate(BY_LOOK)}


def closest_printed(t: PdfTransaction, lines: list[str]) -> tuple[str | None, float]:
    """The printed text most like this row's description (0-1 similarity), taken from a line
    that has the row's amount on it."""
    forms, amount = latin_forms(t.description), round(abs(t.amount), 2)
    best, score = None, 0.0
    for line in lines:
        if amount in printed_amounts(line):
            for part in re.split(r"\s{2,}", line.strip()):
                ratio = max(SequenceMatcher(None, f, g).ratio() for f in forms for g in latin_forms(part))
                if ratio > score:
                    best, score = part, ratio
    return best, score


def parse_day(s: str) -> date | None:
    try:
        return date.fromisoformat(s)
    except (TypeError, ValueError):
        return None


def row_label(i: int, t: PdfTransaction) -> str:
    return f"row {i} ({t.date}, {t.description!r}, {t.amount:+.2f})"


def balance_change(account_type: str, opening: float, closing: float) -> float:
    """What the transactions must add up to. On a credit card the balance is what you owe,
    so money out (negative amounts) makes it go UP."""
    return closing - opening if account_type == "bank_account" else opening - closing


def printed_as_negative(value: float, text: str) -> bool:
    """Is this amount printed with a minus sign (before or after it), in parentheses or with CR
    (e.g. -$8.88, 8.88-, (8.88), 8.88 CR)?"""
    forms = {f"{abs(value):,.2f}", f"{abs(value):.2f}"}
    forms |= {f[1:] for f in forms if f.startswith("0.")}  # .40
    return any(re.search(rf"(?:-\s*\$?\s*|\(\s*\$?){re.escape(f)}(?!\d)"
                         rf"|(?<![\d,.]){re.escape(f)}(?:\s*CR\b|-(?![\d-]))", text)
               for f in forms)


def printed_plain(value: float, text: str) -> bool:
    """Is this amount printed somewhere WITHOUT a minus sign, parentheses or CR?"""
    forms = {f"{abs(value):,.2f}", f"{abs(value):.2f}"}
    forms |= {f[1:] for f in forms if f.startswith("0.")}
    for f in forms:
        for m in re.finditer(rf"(?<![\d,.]){re.escape(f)}(?!\d)", text):
            before, after = text[max(0, m.start() - 4):m.start()], text[m.end():m.end() + 4]
            if not re.search(r"[-(]\s*\$?\s*$", before) and not re.match(r"\s*CR\b|-(?![\d-])", after):
                return True
    return False


def fix_balance_signs(st: ExtractedStatement, text: str) -> ExtractedStatement:
    """Put back a minus sign the model dropped (or remove one it added). On the statement's
    balance lines (not points), -$8.88 / ($8.88) / 8.88 CR is negative: on a card, a credit
    balance. Only when the balance lines show that amount with one sign."""
    lines = "\n".join(line for line in text.splitlines()
                      if re.search(r"balance", line, re.I) and not re.search(r"\bpoints?\b", line, re.I))
    update = {}
    for field in ("opening_balance", "closing_balance"):
        value = getattr(st, field)
        if not value:
            continue
        negative, plain = printed_as_negative(value, lines), printed_plain(value, lines)
        if (value > 0 and negative and not plain) or (value < 0 and plain and not negative):
            update[field] = -value
    return st.model_copy(update=update) if update else st


def snap_descriptions(st: ExtractedStatement, text: str, min_similarity: float = 0.9) -> ExtractedStatement:
    """Fix small copying slips (e.g. a doubled letter in a merchant code, or letters written in
    another alphabet): a description that is not printed exactly becomes the printed text from
    a line with the same amount, if that text is at least 90% similar (compared without case,
    accents or alphabet). Anything less similar is left for the checks to reject."""
    page, lines = squash(text), text.splitlines()
    rows, changed = [], False
    for t in st.transactions:
        if not squash(t.description) or squash(t.description) in page:
            rows.append(t)
            continue
        best, score = closest_printed(t, lines)
        if best is not None and score >= min_similarity:
            rows.append(t.model_copy(update={"description": best}))
            changed = True
        else:
            rows.append(t)
    return st.model_copy(update={"transactions": rows}) if changed else st


def is_reconciled(st: ExtractedStatement) -> bool:
    if st.opening_balance is None or st.closing_balance is None:
        return False
    expected = balance_change(st.account_type, st.opening_balance, st.closing_balance)
    return abs(sum(t.amount for t in st.transactions) - expected) < 0.01


def printed_signs(st: ExtractedStatement, text: str) -> list[bool | None]:
    """For each row: True if its amount is printed with a minus, in parentheses or with CR on
    its line, False if printed plain, None if the line isn't found or the lines disagree."""
    lines = text.splitlines()
    squashed = [squash(line) for line in lines]
    signs = []
    for t in st.transactions:
        desc, amount = squash(t.description), round(abs(t.amount), 2)
        found = {printed_as_negative(amount, lines[k]) for k in range(len(lines))
                 if desc and desc in squashed[k] and amount in printed_amounts(lines[k])}
        signs.append(found.pop() if len(found) == 1 else None)
    return signs


def with_amounts(st: ExtractedStatement, amounts: list[float]) -> ExtractedStatement:
    return st.model_copy(update={"transactions": [t.model_copy(update={"amount": a})
                                                  for t, a in zip(st.transactions, amounts)]})


def mostly_money_in(st: ExtractedStatement) -> bool:
    n = len(st.transactions)
    return n >= 10 and sum(t.amount > 0 for t in st.transactions) > n / 2


def fix_card_signs(st: ExtractedStatement, text: str) -> ExtractedStatement:
    """Card statements print signs their own way: often purchases plain and payments, refunds
    and other credits with a minus. The model sometimes copies those signs as they are, or
    gets only some rows right. If its reading doesn't add up (or says most rows are money in),
    try the two readings the print allows and keep one only if the balances prove it:
    every row printed with a minus/CR is money in and every plain row money out; or every
    sign flipped. Without balances, only the flip, when most rows are money in."""
    if st.account_type != "credit_card" or not st.transactions:
        return st
    has_balances = st.opening_balance is not None and st.closing_balance is not None
    if (is_reconciled(st) or not has_balances) and not mostly_money_in(st):
        return st
    flipped = with_amounts(st, [-t.amount for t in st.transactions])
    if not has_balances:
        return flipped if mostly_money_in(st) and not mostly_money_in(flipped) else st
    by_print = with_amounts(st, [abs(t.amount) if neg else -abs(t.amount) if neg is False else t.amount
                                 for t, neg in zip(st.transactions, printed_signs(st, text))])
    for candidate in (by_print, flipped):
        if is_reconciled(candidate) and not mostly_money_in(candidate):
            return candidate
    return st


def fix_years(st: ExtractedStatement) -> ExtractedStatement:
    """Statements that span New Year often print dates without a year, and the model may guess
    it wrong. A period end before its start, or a row date outside the period, is moved by one
    year when that puts it in order / inside the period."""
    def shifted(d: date, years: int) -> date | None:
        try:
            return d.replace(year=d.year + years)
        except ValueError:  # 29 February
            return None

    start, end = parse_day(st.period_start), parse_day(st.period_end)
    if not start or not end:
        return st
    update = {}
    if end < start and (later := shifted(end, 1)) and later >= start:
        end = later
        update["period_end"] = end.isoformat()
    lo, hi = start - timedelta(days=DAYS_BEFORE_PERIOD), end + timedelta(days=DAYS_AFTER_PERIOD)
    rows, moved_any = [], False
    for t in st.transactions:
        d = parse_day(t.date)
        if d and not lo <= d <= hi:
            moved = next((m for m in (shifted(d, -1), shifted(d, 1)) if m and lo <= m <= hi), None)
            if moved:
                t = t.model_copy(update={"date": moved.isoformat()})
                moved_any = True
        rows.append(t)
    if moved_any:
        update["transactions"] = rows
    return st.model_copy(update=update) if update else st


def tidy(st: ExtractedStatement, text: str) -> ExtractedStatement:
    """Deterministic fixes to the model's reading, before it is checked: years on statements
    that span New Year, descriptions snapped to the printed text, balance signs as printed,
    card signs proven by the balances."""
    st = fix_balance_signs(snap_descriptions(fix_years(st), text), text)
    return fix_card_signs(st, text)


def sign_mark_hint(st: ExtractedStatement, text: str) -> str | None:
    """On one statement a printed minus (or CR) means the same for every row. Name the rows
    read the other way than most rows printed like that (e.g. a refund read as a purchase)."""
    marked = [(i, t) for i, (t, neg) in enumerate(zip(st.transactions, printed_signs(st, text)), 1) if neg]
    money_in = [(i, t) for i, t in marked if t.amount > 0]
    money_out = [(i, t) for i, t in marked if t.amount < 0]
    if not money_in or not money_out or len(money_in) == len(money_out):
        return None
    most, odd = (money_in, money_out) if len(money_in) > len(money_out) else (money_out, money_in)
    meaning = "money in (positive), like the payments" if most is money_in else "money out (negative)"
    return (f"On this statement an amount printed with a minus sign (or CR) is {meaning}: {len(most)} rows "
            f"printed that way were read like that, but these were not: "
            + "; ".join(row_label(i, t) for i, t in odd[:5]))


def reconcile_hints(st: ExtractedStatement, total: float, expected: float, text: str = "") -> list[str]:
    diff = round(total - expected, 2)
    rows = list(enumerate(st.transactions, 1))
    hints = [f"The transactions add up to {total:+,.2f}, but the opening and closing balances "
             f"change by {expected:+,.2f} (off by {diff:+,.2f})."]
    marks = sign_mark_hint(st, text)
    if marks:
        hints.append(marks)
    all_reversed = abs(total + expected) < 0.01
    if all_reversed:  # a credit card read as a bank account looks the same
        other = "credit_card" if st.account_type == "bank_account" else "bank_account"
        hints.append(f"Every sign looks reversed (money out must be NEGATIVE), or the numbers "
                     f"add up if this is a {other} statement: check account_type.")
    flipped = [row_label(i, t) for i, t in rows if abs(diff - 2 * t.amount) < 0.01]
    if flipped:
        hints.append("This row may have the wrong sign: " + "; ".join(flipped[:3]))
    extra = [row_label(i, t) for i, t in rows if abs(diff - t.amount) < 0.01]
    if extra:
        hints.append("This row may be extra or listed twice: " + "; ".join(extra[:3]))
    if not (marks or all_reversed or flipped or extra):
        printed_on = [line.strip() for line in text.splitlines() if round(abs(diff), 2) in printed_amounts(line)]
        rows_printed = [line for line in printed_on if ROW_START.match(line)]
        if rows_printed:
            hints.append(f"A transaction of {abs(diff):,.2f} may be missing: it is printed on the line "
                         f"{' '.join(rows_printed[0].split())!r}.")
        elif printed_on:
            hints.append(f"{abs(diff):,.2f} is printed in the statement as a total (e.g. a summary line such "
                         "as 'Payment, Credits'): the rows behind it may be missing. Check every section, "
                         "including payments and credits.")
        else:
            hints.append(f"A transaction of {abs(diff):,.2f} may be missing, or an amount was misread.")
    return hints


def check_statement(st: ExtractedStatement, text: str) -> list[str]:
    """Everything wrong with the LLM's reading of this statement (empty list = all good)."""
    return check_wording(st, text) + check_numbers(st, text)


def check_wording(st: ExtractedStatement, text: str) -> list[str]:
    """Is every word printed: the issuer, the account digits, each description (on the line
    of its amount)? A reading with only these problems is still used, with a note."""
    problems = []
    if not st.institution.strip() or squash(st.institution).lower() not in squash(text).lower():
        problems.append(f"The institution {st.institution!r} is not printed in the statement.")
    if st.account_last4 is not None and not re.fullmatch(r"\d{4}", st.account_last4 or ""):
        problems.append(f"account_last4 must be exactly 4 digits, not {st.account_last4!r}.")
    elif st.account_last4 and not re.search(rf"{st.account_last4}(?!\d)", text):
        problems.append(f"The account digits {st.account_last4} are not printed in the statement.")
    amounts, page, raw_lines = printed_amounts(text), squash(text), text.splitlines()
    lines = [(squash(line), printed_amounts(line)) for line in raw_lines]
    made_up_text, shifted = [], []
    for i, t in enumerate(st.transactions, 1):
        amount, desc = round(abs(t.amount), 2), squash(t.description)
        amount_printed, desc_printed = amount in amounts, bool(desc) and desc in page
        if not desc_printed:  # quote the printed text, so a retry can copy it exactly
            best, score = closest_printed(t, raw_lines)
            made_up_text.append(row_label(i, t) + (f" (printed: {best!r})" if best and score >= 0.6 else ""))
        if amount_printed and desc_printed:
            # The amount must be printed on its description's line (or the next one, for a
            # description that wraps). Skipped when the description itself spans lines.
            hits = [k for k, (line, _) in enumerate(lines) if desc in line]
            if hits and not any(amount in lines[j][1] for k in hits for j in (k, k + 1) if j < len(lines)):
                shifted.append(row_label(i, t))
    if made_up_text:
        problems.append(f"{len(made_up_text)} descriptions are not printed exactly like that in the "
                        "statement (copy them letter for letter, in the alphabet they are printed in): "
                        + "; ".join(made_up_text[:5]))
    if shifted:
        problems.append(f"{len(shifted)} amounts are not on the same line as their description "
                        "(rows shifted?): " + "; ".join(shifted[:5]))
    return problems


def check_numbers(st: ExtractedStatement, text: str) -> list[str]:
    """Are the numbers proven by the statement: dates inside the period, every amount printed,
    opening balance + transactions = closing balance, and signs that make sense? A reading
    with any of these problems is not used."""
    start, end = parse_day(st.period_start), parse_day(st.period_end)
    if not start or not end or start > end:
        return [f"The statement period {st.period_start} to {st.period_end} is not two valid "
                "YYYY-MM-DD dates in order."]
    lo, hi = start - timedelta(days=DAYS_BEFORE_PERIOD), end + timedelta(days=DAYS_AFTER_PERIOD)
    problems, amounts = [], printed_amounts(text)
    bad_dates, made_up_amounts = [], []
    for i, t in enumerate(st.transactions, 1):
        d = parse_day(t.date)
        if not d or not lo <= d <= hi:
            bad_dates.append(row_label(i, t))
        if round(abs(t.amount), 2) not in amounts:
            made_up_amounts.append(row_label(i, t))
    if bad_dates:
        problems.append(f"{len(bad_dates)} dates are not valid or fall outside the statement period "
                        f"{st.period_start} to {st.period_end} (wrong year?): " + "; ".join(bad_dates[:5]))
    if made_up_amounts:
        problems.append(f"{len(made_up_amounts)} amounts are not printed in the statement: "
                        + "; ".join(made_up_amounts[:5]))

    unprinted = False
    for label, value in (("opening", st.opening_balance), ("closing", st.closing_balance)):
        if value is not None and round(abs(value), 2) not in amounts:
            unprinted = True
            problems.append(f"The {label} balance {value:,.2f} is not printed in the statement as an amount. "
                            "Use the money balance (e.g. 'Previous Balance' / 'New Balance', 'Beginning' / "
                            "'Ending balance'), never a rewards points balance or the credit limit.")

    total = round(sum(t.amount for t in st.transactions), 2)
    has_balances = st.opening_balance is not None and st.closing_balance is not None
    if has_balances and not unprinted:  # no arithmetic with a balance that isn't printed
        expected = round(balance_change(st.account_type, st.opening_balance, st.closing_balance), 2)
        if abs(total - expected) >= 0.01:
            problems.append(" ".join(reconcile_hints(st, total, expected, text)))
    # Most rows are spending. On a card paid in full (balances 0 and 0) a reading with every
    # sign reversed still adds up, so cards get this check even when the balances reconcile.
    n, money_in = len(st.transactions), sum(t.amount > 0 for t in st.transactions)
    if n >= 10 and money_in > n / 2 and (st.account_type == "credit_card" or not has_balances):
        problems.append(f"{money_in} of {n} rows are money in; most statement rows are spending, so the "
                        "signs are probably reversed (purchases are money out, NEGATIVE).")
    return problems


# ---------- 3. LLM: read one statement, with one retry ----------
def read_statement(name: str, text: str, usage: TokenUsage) -> tuple[ExtractedStatement, StatementInfo]:
    st = tidy(run(READER, f"Statement text:\n{text}", usage, step="ingest: read PDF").final_output, text)
    problems = check_statement(st, text)
    retried = bool(problems)
    if problems:
        fix = ("\n\nYour previous answer for this statement failed these checks:\n- "
               + "\n- ".join(problems) + "\nRead the statement again and return the whole statement, corrected.")
        second = tidy(run(READER, f"Statement text:\n{text}{fix}", usage,
                          step="ingest: read PDF (retry)").final_output, text)
        # keep the better reading: fewer problems with the numbers, then with the words
        st = min((second, st), key=lambda r: (len(check_numbers(r, text)), len(check_wording(r, text))))
    numbers, wording = check_numbers(st, text), check_wording(st, text)
    info = StatementInfo(file=name, account="", account_type=st.account_type, period_start=st.period_start,
                         period_end=st.period_end, opening_balance=st.opening_balance,
                         closing_balance=st.closing_balance, transactions=len(st.transactions),
                         reconciled=is_reconciled(st) and not numbers, retried=retried,
                         skipped=f"its numbers could not be verified, even after a retry. {numbers[0]}" if numbers else "",
                         warning=f"some wording is not exactly as printed. {wording[0]}" if wording else "")
    return st, info


# ---------- combine several statements ----------
def account_key(st: ExtractedStatement) -> tuple:
    """Which account a statement belongs to: the last 4 digits when printed (the issuer's name
    may be written slightly differently from month to month), else the issuer's name."""
    return (st.account_type, st.account_last4 or squash(st.institution).lower())


def account_labels(statements: list[ExtractedStatement]) -> dict[tuple, str]:
    """A readable label per account, e.g. 'Demo Bank ****1234', using its most common spelling."""
    names: dict[tuple, list[str]] = {}
    for st in statements:
        names.setdefault(account_key(st), []).append(" ".join(st.institution.split()))
    labels = {}
    for (kind, last4_or_name), spellings in names.items():
        name = max(set(spellings), key=spellings.count)
        last4 = last4_or_name if re.fullmatch(r"\d{4}", last4_or_name) else None
        labels[(kind, last4_or_name)] = f"{name} ****{last4}" if last4 else (
            f"{name} ({'card' if kind == 'credit_card' else 'account'})")
    return labels


def mark_internal_transfers(df: pd.DataFrame, bank_accounts: set[str] | None = None) -> pd.Series:
    """Money out of one uploaded BANK account (checking, savings) and the same amount into a
    DIFFERENT uploaded account within TRANSFER_DAYS: the user moving their own money (paying a
    card from checking, a transfer to savings). A credit card can't pay another card, so money
    leaving a card is never a transfer (found on real data: a purchase on one card matched a
    payment to another). Each row pairs at most once; the closest date wins. Both sides must
    be uploaded, so a single account never changes. bank_accounts=None: any account."""
    flags = pd.Series(False, index=df.index)
    if df.account.nunique() < 2:
        return flags
    dates = pd.to_datetime(df.date)
    money_in = df[df.amount > 0]
    used: set[int] = set()
    money_out = df[df.amount < 0]
    if bank_accounts is not None:
        money_out = money_out[money_out.account.isin(bank_accounts)]
    for i, row in money_out.iterrows():
        match = money_in[(money_in.account != row.account) & ((money_in.amount + row.amount).abs() < 0.005)
                         & ~money_in.index.isin(used)]
        gaps = (dates[match.index] - dates[i]).dt.days.abs()
        gaps = gaps[gaps <= TRANSFER_DAYS]
        if not gaps.empty:
            j = gaps.idxmin()
            used.add(j)
            flags[i] = flags[j] = True
    return flags


def combine(read: list[tuple[ExtractedStatement, StatementInfo]]) -> tuple[pd.DataFrame, list[str]]:
    """One table from many statements (any mix of accounts), oldest first.
    A statement uploaded twice is used once."""
    labels = account_labels([st for st, _ in read])
    banks = {labels[account_key(st)] for st, _ in read if st.account_type == "bank_account"}
    rows, notes, seen = [], [], {}
    for st, info in sorted(read, key=lambda r: (r[1].period_start, r[1].file)):
        info.account = labels[account_key(st)]
        if info.skipped:  # its numbers could not be verified
            notes.append(f"Left out {info.file}: {info.skipped}")
            continue
        key = (account_key(st), st.period_start, st.period_end, st.opening_balance, st.closing_balance,
               tuple((t.date, t.amount) for t in st.transactions))
        if key in seen:
            info.skipped = f"same statement as {seen[key]}"
            notes.append(f"{info.file} is the same statement as {seen[key]}, so it was used only once.")
            continue
        seen[key] = info.file
        if info.warning:
            notes.append(f"{info.file}: {info.warning}")
        rows += [(t.date, " ".join(t.description.split()), t.amount, info.account) for t in st.transactions]
    if not rows:
        reasons = [f"{info.file}: {info.skipped}" for _, info in read if info.skipped]
        raise MappingError(" ".join(reasons[:3]) or "No transactions were found in these statements.")
    if len(rows) > MAX_ROWS:
        raise MappingError(f"These statements have {len(rows)} transactions; the limit is {MAX_ROWS}.")
    df = pd.DataFrame(rows, columns=["date", "raw_description", "amount", "account"])
    df = df.sort_values("date", kind="stable").reset_index(drop=True)
    df["amount"] = df.amount.round(2) + 0.0  # + 0.0 turns -0.0 into 0.0
    df.insert(0, "id", range(1, len(df) + 1))
    df["internal_transfer"] = mark_internal_transfers(df, banks)
    pairs = int(df.internal_transfer.sum()) // 2
    if pairs:
        notes.append(f"Matched {pairs} payment{'s' * (pairs > 1)} between your own accounts (e.g. paying a "
                     "card from checking); they are not counted as spending.")
    return df, notes


def ingest_pdfs(files: list[tuple[str, bytes]], usage: TokenUsage
                ) -> tuple[pd.DataFrame, list[StatementInfo], list[str]]:
    """PDF statements -> (normalized transactions, how each statement was read, notes for the UI)."""
    if len(files) > MAX_FILES:
        raise MappingError(f"Please upload at most {MAX_FILES} statements at once.")
    texts = [(name, pdf_text(name, data)) for name, data in files]  # fails fast, before any LLM call
    return ingest_pdf_texts(texts, usage)


def ingest_pdf_texts(texts: list[tuple[str, str]], usage: TokenUsage
                     ) -> tuple[pd.DataFrame, list[StatementInfo], list[str]]:
    """Read statements from their text, exactly as the user approved it (app/prepare.py)."""

    usages = [TokenUsage() for _ in texts]  # one per thread, merged below
    with ThreadPoolExecutor(min(len(texts), 6)) as pool:
        read = list(pool.map(lambda job: read_statement(job[0][0], job[0][1], job[1]), zip(texts, usages)))
    for u in usages:
        usage.merge(u)

    df, notes = combine(read)
    infos = sorted((info for _, info in read), key=lambda i: (i.period_start, i.file))
    notes = [f"{i.file}: the first reading failed a check; asked the model to fix it."
             for i in infos if i.retried] + notes
    return df, infos, notes
