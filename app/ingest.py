"""Normalize any bank CSV to one schema: id, date, raw_description, amount (negative = money out).

1. Mask account/card numbers.
2. Ask the LLM (structured output) to map this bank's columns to the schema,
   showing it only the header and the first 5 rows.
3. Validate the mapping in code. If validation fails, retry once with the error.
"""

import io
import re
from typing import Literal

import pandas as pd
from pydantic import BaseModel, Field

from app.llm import TokenUsage, make_agent, run

MAX_ROWS = 5000


class ColumnMapping(BaseModel):
    date_column: str
    date_format: str = Field(description="Python strptime format of the dates, e.g. %m/%d/%Y or %d/%m/%Y")
    description_column: str = Field(description="Column with the merchant / payee text")
    amount_column: str | None = Field(None, description="Single signed amount column, if the bank uses one")
    amount_sign: Literal["negative_is_spending", "positive_is_spending"] = Field(
        "negative_is_spending", description="Sign convention of amount_column (ignored for debit/credit)")
    debit_column: str | None = Field(None, description="Money-out column, if amounts are split in two")
    credit_column: str | None = Field(None, description="Money-in column, if amounts are split in two")
    balance_column: str | None = Field(None, description="Running balance column, if any")


class MappingError(ValueError):
    pass


# ---------- privacy: mask account / card numbers ----------
# Any run of 8+ digits, however long: a payment coupon's scan line (20-40+ digits) embeds
# the full card number.
LONG_NUMBER = re.compile(r"(?<!\d)\d{8,}(?!\d)")                    # 4000123456789010
GROUPED_CARD = re.compile(r"(?<!\d)(?:\d{4}[ -]){3}\d{1,4}(?!\d)")  # 4000 1234 5678 9010


def hide_phrases(text: str, phrases) -> str:
    """Replace each phrase the user chose to hide (e.g. their name and address) with [hidden].
    Case and spacing are ignored, so 'Alex  Sample' also matches 'ALEX SAMPLE'."""
    if not isinstance(text, str):
        return text
    for phrase in sorted({p.strip() for p in phrases if len(p.strip()) >= 3}, key=len, reverse=True):
        pattern = r"\s+".join(re.escape(word) for word in phrase.split())
        text = re.sub(pattern, "[hidden]", text, flags=re.I)
    return text


def mask_numbers(text: str) -> str:
    """Replace anything that looks like an account/card number with ****1234.
    Only text containing letters is masked, so dates like 20260612 survive."""
    if not isinstance(text, str) or not re.search(r"[A-Za-z]", text):
        return text
    keep_last4 = lambda m: "****" + re.sub(r"\D", "", m.group())[-4:]
    return LONG_NUMBER.sub(keep_last4, GROUPED_CARD.sub(keep_last4, text))


# ---------- LLM: propose a column mapping ----------
MAPPER = make_agent(
    "Column mapper",
    instructions=(
        "You map a bank statement CSV to a standard schema: date, description, amount "
        "(negative = money out). You see the header and the first rows. Pick column names "
        "exactly as they appear in the header. Give the date format as a Python strptime "
        "pattern. Use amount_column for one signed amount column and say which sign means "
        "spending; use debit_column/credit_column when money out and money in are split. "
        "Note any running balance column. If you get a validation error, fix the mapping."
    ),
    output_type=ColumnMapping,
)


def propose_mapping(sample_csv: str, usage: TokenUsage, error: str | None = None,
                    previous: ColumnMapping | None = None) -> ColumnMapping:
    prompt = f"CSV header and first rows:\n{sample_csv}"
    if error:
        prompt += (f"\n\nYour previous mapping was:\n{previous.model_dump_json()}\n"
                   f"It failed validation: {error}\nReturn a corrected mapping.")
    return run(MAPPER, prompt, usage, step="ingest: map columns").final_output


# ---------- code: apply + validate the mapping ----------
def parse_money(s: pd.Series) -> pd.Series:
    """'$1,234.56' -> 1234.56, '(5.00)' -> -5.0, '' -> 0.0, junk -> NaN."""
    s = s.astype(str).str.strip().str.replace(r"[$,\s]", "", regex=True)
    s = s.str.replace(r"^\((.*)\)$", r"-\1", regex=True)
    return pd.to_numeric(s.replace("", "0"), errors="coerce")


def apply_mapping(raw: pd.DataFrame, m: ColumnMapping) -> pd.DataFrame:
    """Turn the bank's columns into the standard schema, or raise MappingError explaining why not."""
    cols = list(raw.columns)
    used = [m.date_column, m.description_column, m.amount_column, m.debit_column,
            m.credit_column, m.balance_column]
    missing = [c for c in used if c and c not in cols]
    if missing:
        raise MappingError(f"Columns {missing} are not in the header {cols}.")
    if bool(m.amount_column) == bool(m.debit_column or m.credit_column):
        raise MappingError("Use either amount_column, or debit_column/credit_column, not both or neither.")

    dates = pd.to_datetime(raw[m.date_column], format=m.date_format, errors="coerce")
    if dates.isna().any():
        bad = raw[m.date_column][dates.isna()].iloc[0]
        raise MappingError(f"{dates.isna().sum()} dates did not parse with format "
                           f"{m.date_format!r}, e.g. {bad!r}.")

    if m.amount_column:
        amount = parse_money(raw[m.amount_column])
        if m.amount_sign == "positive_is_spending":
            amount = -amount
    else:
        debit = parse_money(raw[m.debit_column]).abs() if m.debit_column else 0
        credit = parse_money(raw[m.credit_column]).abs() if m.credit_column else 0
        amount = credit - debit
    if amount.isna().any():
        raise MappingError(f"{amount.isna().sum()} amounts are not numbers.")
    amount = amount.round(2) + 0.0  # + 0.0 turns -0.0 into 0.0

    check_sign(amount, parse_money(raw[m.balance_column]) if m.balance_column else None)

    return pd.DataFrame({
        "id": range(1, len(raw) + 1),
        "date": dates.dt.strftime("%Y-%m-%d"),
        "raw_description": raw[m.description_column].astype(str).str.strip(),
        "amount": amount,
    })


def check_sign(amount: pd.Series, balance: pd.Series | None) -> None:
    """Money out must be negative. With a balance column we can verify it exactly."""
    if balance is not None and len(amount) > 2:
        # Rows may be oldest-first or newest-first; one of the two must reconcile.
        oldest_first = (balance.diff().iloc[1:] - amount.iloc[1:]).abs() < 0.01
        newest_first = (balance.diff(-1).iloc[:-1] - amount.iloc[:-1]).abs() < 0.01
        if max(oldest_first.mean(), newest_first.mean()) >= 0.9:
            return
        flipped = max(((balance.diff().iloc[1:] + amount.iloc[1:]).abs() < 0.01).mean(),
                      ((balance.diff(-1).iloc[:-1] + amount.iloc[:-1]).abs() < 0.01).mean())
        if flipped >= 0.9:
            raise MappingError("Sign looks reversed: the balance goes DOWN when the amount is "
                               "positive, so positive amounts are spending.")
        raise MappingError("Amounts do not reconcile with the balance column.")
    money_out, money_in = (amount < 0).sum(), (amount > 0).sum()
    if money_in > money_out:
        raise MappingError(f"{money_in} rows are money in but only {money_out} are money out; "
                           "most statement rows are spending, so the sign is probably reversed.")


def read_csv(data: bytes, hide=()) -> pd.DataFrame:
    raw = pd.read_csv(io.BytesIO(data), dtype=str, keep_default_na=False, skipinitialspace=True)
    raw.columns = [c.strip() for c in raw.columns]
    if raw.empty:
        raise MappingError("The CSV has no rows.")
    if len(raw) > MAX_ROWS:
        raise MappingError(f"Please upload at most {MAX_ROWS} rows.")
    return raw.map(lambda cell: hide_phrases(mask_numbers(cell), hide))  # privacy: before any LLM call


def ingest(data: bytes, usage: TokenUsage, hide=()) -> tuple[pd.DataFrame, ColumnMapping, list[str]]:
    """CSV bytes -> (normalized transactions, mapping used, notes for the UI)."""
    raw = read_csv(data, hide)
    sample = raw.head(5).to_csv(index=False)
    notes = []
    mapping = propose_mapping(sample, usage)
    try:
        return apply_mapping(raw, mapping), mapping, notes
    except MappingError as e:
        notes.append(f"First mapping failed validation ({e}); asked the model to fix it.")
        mapping = propose_mapping(sample, usage, error=str(e), previous=mapping)
        return apply_mapping(raw, mapping), mapping, notes  # a second failure goes to the UI
