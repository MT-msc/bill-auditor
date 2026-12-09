"""The audit pipeline: ingest -> merchants -> detect -> explain.

The LLM only *explains* the findings. A code check rejects its summary if it
contains any number that is not in the findings, and falls back to a template.
"""

import re
from dataclasses import dataclass, field
from pathlib import Path

import pandas as pd
from pydantic import BaseModel

from app.detect import Finding, detect
from app.ingest import ColumnMapping, ingest
from app.llm import TokenUsage, make_agent, run
from app.merchants import match_merchants
from app.pdf_ingest import StatementInfo, ingest_pdf_texts
from app.prepare import UploadPlan, prepare


@dataclass
class AuditResult:
    transactions: pd.DataFrame
    mapping: ColumnMapping | None          # CSV upload: how its columns were read
    notes: list[str]
    findings: list[Finding]
    summary: str
    summary_from_llm: bool
    statements: list[StatementInfo] = field(default_factory=list)  # PDF upload: how each was read


class Summary(BaseModel):
    summary: str


EXPLAINER = make_agent(
    "Findings explainer",
    instructions=(
        "You explain a bank-statement audit to its owner in 3-5 short, friendly sentences. "
        "Lead with the biggest money leaks (the same subscription paid on two accounts, duplicate "
        "charges, price increases, trials that turned into paid plans), then the total spent on "
        "subscriptions. When a finding names an account or card, you may say which one. Use ONLY numbers that "
        "appear in the JSON, written exactly as given (e.g. $17.99). Do not compute new numbers "
        "and do not mention dates."
    ),
    output_type=Summary,
)


def usd(x: float) -> str:
    return f"${x:,.2f}"


def facts(findings: list[Finding]) -> dict:
    """The only numbers the explainer may use, already formatted as dollars."""
    subs = [f for f in findings if f.kind == "subscription"]
    monthly = sum(f.monthly_cost for f in subs)
    on = lambda f: {"account": f.account} if f.account else {}
    return {
        "subscriptions": [{"merchant": f.merchant, "price": usd(f.amount), "period": f.period,
                           "monthly_cost": usd(f.monthly_cost), **on(f)} for f in subs],
        "paid_on_two_accounts": [{"merchant": f.merchant, "price": usd(f.amount), "period": f.period,
                                  "accounts": f.account} for f in findings if f.kind == "paid_twice"],
        "price_increases": [{"merchant": f.merchant, "old_price": usd(f.old_amount), "new_price": usd(f.amount)}
                            for f in findings if f.kind == "price_increase"],
        "duplicate_charges": [{"merchant": f.merchant, "amount": usd(f.amount)}
                              for f in findings if f.kind == "duplicate"],
        "trials_converted": [{"merchant": f.merchant, "trial_price": usd(f.old_amount), "now_paying": usd(f.amount)}
                             for f in findings if f.kind == "trial_converted"],
        "totals": {"subscription_count": len(subs), "monthly_cost": usd(monthly),
                   "yearly_cost": usd(monthly * 12)},
    }


NUMBER = re.compile(r"\d[\d,]*(?:\.\d+)?")


def numbers_in(obj) -> set[float]:
    return {round(float(n.replace(",", "")), 2) for n in NUMBER.findall(str(obj))}


def summary_is_grounded(text: str, payload: dict) -> bool:
    """Every number in the summary must come from the findings (small counts are fine)."""
    allowed = numbers_in(payload)
    return all(n in allowed or (n.is_integer() and n <= 12) for n in numbers_in(text))


def template_summary(payload: dict) -> str:
    t = payload["totals"]
    parts = [f"Found {t['subscription_count']} recurring charges costing {t['monthly_cost']} "
             f"a month ({t['yearly_cost']} a year)."]
    for p in payload["price_increases"]:
        parts.append(f"{p['merchant']} went up from {p['old_price']} to {p['new_price']}.")
    for p in payload["paid_on_two_accounts"]:
        parts.append(f"{p['merchant']} is charged {p['price']} {p['period']} on two accounts ({p['accounts']}).")
    for d in payload["duplicate_charges"]:
        parts.append(f"{d['merchant']} charged {d['amount']} twice.")
    for tr in payload["trials_converted"]:
        parts.append(f"Your {tr['merchant']} trial became a {tr['now_paying']} plan.")
    return " ".join(parts)


def explain(findings: list[Finding], usage: TokenUsage) -> tuple[str, bool]:
    payload = facts(findings)
    text = run(EXPLAINER, str(payload), usage, step="audit: explain").final_output.summary
    if summary_is_grounded(text, payload):
        return text, True
    print('{"event": "summary_rejected"}', flush=True)  # never log user data
    return template_summary(payload), False


def read_files(plan: UploadPlan, usage: TokenUsage, progress
               ) -> tuple[pd.DataFrame, ColumnMapping | None, list[StatementInfo], list[str]]:
    """The approved upload (one CSV, or one or more PDF statements) -> the transactions table."""
    if plan.kind == "pdf":
        n = len(plan.files)
        progress(f"Reading {n} PDF statement{'s' * (n > 1)} (the text you approved): the LLM copies "
                 "the transactions and code checks them against the opening and closing balances...")
        transactions, statements, notes = ingest_pdf_texts([(f.file, f.text) for f in plan.files], usage)
        for s in statements:
            check = "balances reconcile ✓" if s.reconciled else "no balances to check against"
            progress(f"{s.file} ({s.account}): " + (f"LEFT OUT, {s.skipped}" if s.skipped else
                     f"{s.transactions} transactions, {s.period_start} to {s.period_end}, {check}"))
        return transactions, None, statements, notes
    progress("Reading the CSV and mapping its columns (LLM + validation)...")
    f = plan.files[0]
    transactions, mapping, notes = ingest(f.data, usage, hide=plan.hidden)
    return transactions.assign(account=Path(f.file).stem, internal_transfer=False), mapping, [], notes


def run_audit(upload: UploadPlan | list[tuple[str, bytes]], usage: TokenUsage,
              progress=lambda message: None) -> AuditResult:
    """Run the audit on an upload the user approved (app/prepare.py). Given plain files
    (tests, evals), it prepares them first with the default hidden name and address."""
    plan = upload if isinstance(upload, UploadPlan) else prepare(upload)
    transactions, mapping, statements, notes = read_files(plan, usage, progress)
    progress(f"Grouping {transactions.raw_description.nunique()} merchant descriptions (LLM)...")
    transactions = match_merchants(transactions, usage)
    progress("Looking for subscriptions, price increases, duplicates and trials (no LLM)...")
    findings = detect(transactions)
    progress("Writing a summary (LLM, numbers checked in code)...")
    summary, from_llm = explain(findings, usage)
    return AuditResult(transactions, mapping, notes, findings, summary, from_llm, statements)
