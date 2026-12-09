"""Offline eval suite (gold dataset + deterministic checks).

Run from the repo root:   python evals/run_eval.py          (k=1, ~1-2 minutes, a few cents)
                          python evals/run_eval.py --k 3    (each SQL question 3 times: pass^3)
                          python evals/run_eval.py --no-pdf (skip the 18 PDF statements)

Gold data:
  - data/samples/*.truth.json: true merchant + category for every row, and the planted
    issues (subscriptions, price increases, duplicates, trials) with their transaction ids.
  - SQL_GOLD below: questions whose expected answers are computed directly with pandas.
  - data/samples/pdf/: the same three statements as 6 monthly PDFs each, plus statement D
    (one person: checking + 2 credit cards, 18 PDFs), and manifest.json with the true
    account, period, balances and row ids of every PDF (scripts/make_sample_pdfs.py).
Prints a summary and saves everything to evals/results.json.
"""

import argparse
import dataclasses
import json
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app import actions  # noqa: E402
from app.audit import run_audit  # noqa: E402
from app.db import SessionDB  # noqa: E402
from app.detect import detect  # noqa: E402
from app.ingest import mask_numbers  # noqa: E402
from app.llm import MODEL, TokenUsage  # noqa: E402
from app.prepare import prepare, price  # noqa: E402
from app.sql_agent import ask  # noqa: E402

SAMPLES = ROOT / "data" / "samples"
PDFS = SAMPLES / "pdf"
STATEMENTS = ["statement_a", "statement_b", "statement_c"]          # CSV + PDF
PDF_STATEMENTS = STATEMENTS + ["statement_d"]                       # D: three accounts, PDFs only
KINDS = {"subscriptions": "subscription", "price_increases": "price_increase",
         "duplicates": "duplicate", "trials": "trial_converted", "paid_twice": "paid_twice"}


def load_truth(name):
    return json.loads((SAMPLES / f"{name}.truth.json").read_text())


def truth_frame(name):
    truth = load_truth(name)
    df = pd.DataFrame(truth["transactions"]).rename(columns={"raw": "raw_description"})
    if "accounts" in truth:  # label accounts the way the PDF reader does
        df["account"] = df.account.map(lambda k: f"{truth['accounts'][k]['institution']} ****{k}")
    return df


# ---------------- scoring helpers ----------------
def jaccard(a, b):
    a, b = set(a), set(b)
    return len(a & b) / len(a | b)


def score_findings(findings, truth) -> dict:
    """One-to-one match of predicted findings to planted issues: same kind and
    Jaccard(transaction ids) >= 0.5. Returns tp/fp/fn per kind."""
    scores = {}
    for key, kind in KINDS.items():
        preds = [f for f in findings if f.kind == kind]
        tp = 0
        for item in truth.get(key, []):
            match = next((p for p in preds if jaccard(p.transaction_ids, item["ids"]) >= 0.5), None)
            if match is not None:
                preds.remove(match)
                tp += 1
        scores[kind] = {"tp": tp, "fp": len(preds), "fn": len(truth.get(key, [])) - tp}
    return scores


def grouping_accuracy(pred: dict, truth: dict) -> float:
    """A raw string is correct if it is grouped with exactly the right siblings
    (independent of the names the model chose)."""
    def groups(mapping):
        by_name = {}
        for raw, name in mapping.items():
            by_name.setdefault(name, set()).add(raw)
        return {raw: frozenset(by_name[name]) for raw, name in mapping.items()}
    p, t = groups(pred), groups(truth)
    return sum(p[r] == t[r] for r in t) / len(t)


def grouping_errors(pred: dict, truth: dict) -> list[str]:
    """Human-readable list of merges (different merchants given one name) and splits."""
    errors = []
    for name in sorted(set(pred.values())):
        merged = sorted({truth[r] for r in pred if pred[r] == name})
        if len(merged) > 1:
            errors.append(f"merged {merged} as {name!r}")
    for name in sorted(set(truth.values())):
        split = sorted({pred[r] for r in truth if truth[r] == name})
        if len(split) > 1:
            errors.append(f"split {name!r} into {split}")
    return errors


def prf(s):
    p = s["tp"] / (s["tp"] + s["fp"]) if s["tp"] + s["fp"] else 1.0
    r = s["tp"] / (s["tp"] + s["fn"]) if s["tp"] + s["fn"] else 1.0
    return p, r


def estimate_vs_actual(plan, usage: TokenUsage, seconds: float) -> dict:
    """The cost the user approved (app/prepare.py) next to what the audit really used."""
    actual = price(usage.input_tokens, usage.output_tokens)
    return {
        "estimate": {"llm_calls": plan.llm_calls, "input": plan.input_tokens, "output": plan.output_tokens,
                     "cost": round(plan.cost, 4), "seconds": plan.seconds},
        "actual": {"llm_calls": usage.llm_calls, "input": usage.input_tokens, "output": usage.output_tokens,
                   "cost": round(actual, 4), "seconds": round(seconds, 1)},
        "cost_error": round(plan.cost / actual - 1, 3),
    }


# ---------------- 1. full audit per statement ----------------
def eval_audit(name) -> dict:
    truth = load_truth(name)
    plan = prepare([(f"{name}.csv", (SAMPLES / f"{name}.csv").read_bytes())])  # what the user approves
    usage, t0 = TokenUsage(), time.time()
    result = run_audit(plan, usage)
    seconds = time.time() - t0
    tx = result.transactions
    gold = pd.DataFrame(truth["transactions"])
    ingest_ok = (tx.date.tolist() == gold.date.tolist()
                 and tx.amount.round(2).tolist() == gold.amount.round(2).tolist())
    # Account numbers are masked during ingest, so compare against masked raw strings.
    raw_truth = dict(zip(tx.raw_description, gold.merchant))
    raw_pred = dict(zip(tx.raw_description, tx.merchant))
    return {
        "statement": name,
        "ingest_correct": ingest_ok,
        "ingest_retries": len(result.notes),
        "merchant_grouping_accuracy": round(grouping_accuracy(raw_pred, raw_truth), 3),
        "merchant_grouping_errors": grouping_errors(raw_pred, raw_truth),
        "merchant_exact_name_accuracy": round(
            sum(raw_pred[r].lower() == raw_truth[r].lower() for r in raw_truth) / len(raw_truth), 3),
        "category_accuracy": round(float((tx.category.values == gold.category.values).mean()), 3),
        "detection": score_findings(result.findings, truth),
        "summary_grounded": result.summary_from_llm,
        "seconds": round(seconds, 1),
        "tokens": {"llm_calls": usage.llm_calls, "input": usage.input_tokens, "output": usage.output_tokens},
        "cost_estimate": estimate_vs_actual(plan, usage, seconds),
    }


def row_key(day: str, raw: str, amount: float) -> tuple:
    """A transaction as printed: PDF rows get their own ids, so rows are matched on this."""
    return day, " ".join(mask_numbers(raw).split()), round(float(amount), 2)


def truth_ids_for(tx: pd.DataFrame, truth_rows: list[dict]) -> dict[int, int]:
    """Map each extracted row's id to the truth row with the same date, text and amount
    (in order, for exact repeats). A row with no match maps to a negative id, so it can
    never count as evidence for a planted issue."""
    queue = {}
    for r in truth_rows:
        queue.setdefault(row_key(r["date"], r["raw"], r["amount"]), []).append(r["id"])
    return {r.id: (queue.get(row_key(r.date, r.raw_description, r.amount)) or [-r.id]).pop(0)
            for r in tx.itertuples()}


def eval_pdf_audit(name) -> dict:
    """The full audit from the 6 monthly PDF statements of one sample bank."""
    truth, manifest = load_truth(name), json.loads((PDFS / "manifest.json").read_text())
    files = [(p.name, p.read_bytes()) for p in sorted(PDFS.glob(f"{name}_*.pdf"))]
    plan = prepare(files)  # what the user approves: name and address hidden
    usage, t0 = TokenUsage(), time.time()
    result = run_audit(plan, usage)
    seconds = time.time() - t0
    tx = result.transactions

    rows_exact = (sorted(row_key(r.date, r.raw_description, r.amount) for r in tx.itertuples())
                  == sorted(row_key(r["date"], r["raw"], r["amount"]) for r in truth["transactions"]))
    statements_exact = all(
        (s.account_type, s.period_start, s.period_end, s.opening_balance, s.closing_balance, s.transactions)
        == tuple(manifest[s.file][k] for k in ("account_type", "period_start", "period_end", "opening_balance",
                                              "closing_balance", "n_transactions"))
        for s in result.statements)
    # Accounts: one label per real account, carrying its last 4 digits.
    true_accounts = {s.file: manifest[s.file]["account_last4"] or "" for s in result.statements}
    accounts_exact = (len({s.account for s in result.statements}) == len(set(true_accounts.values()))
                      and all(s.account.endswith(true_accounts[s.file]) for s in result.statements))
    # Internal transfers (card payments between uploaded accounts): exact set of rows.
    want = {row_key(r["date"], r["raw"], r["amount"]) for r in truth["transactions"] if r.get("internal_transfer")}
    got = {row_key(r.date, r.raw_description, r.amount) for r in tx.itertuples() if r.internal_transfer}
    ids = truth_ids_for(tx, truth["transactions"])
    findings = [dataclasses.replace(f, transaction_ids=[ids[i] for i in f.transaction_ids])
                for f in result.findings]
    raw_truth = {" ".join(mask_numbers(r["raw"]).split()): r["merchant"] for r in truth["transactions"]}
    raw_pred = {raw: m for raw, m in zip(tx.raw_description, tx.merchant) if raw in raw_truth}
    return {
        "statement": name,
        "pdfs": len(files),
        "rows_exact": rows_exact,
        "periods_and_balances_exact": statements_exact,
        "accounts_exact": accounts_exact,
        "internal_transfers": {"expected": len(want), "found": len(got), "correct": len(want & got)},
        "all_reconciled": all(s.reconciled for s in result.statements),
        "retries": sum(s.retried for s in result.statements),
        "merchant_grouping_accuracy": round(grouping_accuracy(raw_pred, {r: raw_truth[r] for r in raw_pred}), 3),
        "merchant_grouping_errors": grouping_errors(raw_pred, {r: raw_truth[r] for r in raw_pred}),
        "detection": score_findings(findings, truth),
        "seconds": round(seconds, 1),
        "tokens": {"llm_calls": usage.llm_calls, "input": usage.input_tokens, "output": usage.output_tokens},
        "name_and_address_hidden": bool(plan.hidden) and not any(
            h.lower() in f.text.lower() for h in plan.hidden for f in plan.files),
        "cost_estimate": estimate_vs_actual(plan, usage, seconds),
    }


def eval_detector_with_gold_merchants(name) -> dict:
    """The detector alone (no LLM): run on the true merchants."""
    return score_findings(detect(truth_frame(name)), load_truth(name))


# ---------------- 2. Text2SQL gold set (statement A, true merchants/categories) ----------------
def out(d, mask=True) -> pd.DataFrame:
    """Money-out rows that match a filter."""
    return d[(d.amount < 0) & mask]


def total(rows) -> list[float]:
    return [-rows.amount.sum()]


def by_month(rows) -> list[float]:
    return (-rows.groupby(rows.date.str[:7]).amount.sum()).tolist()


def spend(rows) -> pd.DataFrame:
    """Spending only: money out that is not a payment between the user's own accounts."""
    return rows[(rows.amount < 0) & ~rows.internal_transfer.astype(bool)]


# Statement D (checking + 2 cards): questions that need the account and internal_transfer columns.
SQL_GOLD_D = [
    ("What was my total spending in October 2026?", lambda d: total(spend(d[d.date.str.startswith("2026-10")]))),
    ("How much did I spend on each of my cards and accounts?",
     lambda d: (-spend(d).groupby("account").amount.sum()).tolist()),
    ("Which of my cards is Dropbox charged to?",
     lambda d: sorted(d[d.merchant == "Dropbox"].account.unique())),
]

SQL_GOLD = [
    ("How much did I spend on food delivery each month?", lambda d: by_month(out(d, d.category == "Food Delivery"))),
    ("What was my total money out over the whole statement?", lambda d: total(out(d))),
    ("How much income did I receive in total?", lambda d: [d[d.amount > 0].amount.sum()]),
    ("How much did I pay Netflix in total?", lambda d: total(out(d, d.merchant == "Netflix"))),
    ("How many times did I buy coffee?", lambda d: [len(d[d.category == "Coffee"])]),
    ("What is my average grocery purchase?", lambda d: [-d[d.category == "Groceries"].amount.mean()]),
    ("Which category did I spend the most on?",
     lambda d: [(-out(d).groupby("category").amount.sum()).idxmax()]),
    ("How much did I spend on restaurants in August 2026?",
     lambda d: total(out(d, (d.category == "Restaurants") & d.date.str.startswith("2026-08")))),
    ("What was my single largest expense, in dollars?", lambda d: [-out(d).amount.min()]),
    ("How much did I spend at Amazon?", lambda d: total(out(d, d.merchant == "Amazon"))),
    ("How much did I spend on transport each month?", lambda d: by_month(out(d, d.category == "Transport"))),
    ("How much did I spend on subscriptions in total?", lambda d: total(out(d, d.category == "Subscriptions"))),
    ("How many transactions were there in October 2026?", lambda d: [len(d[d.date.str.startswith("2026-10")])]),
    ("What is my total spending per category?", lambda d: (-out(d).groupby("category").amount.sum()).tolist()),
    ("How much did I spend on Uber rides, not Uber Eats?", lambda d: total(out(d, d.merchant == "Uber"))),
    ("How much did I spend on DoorDash last month?",
     lambda d: total(out(d, (d.merchant == "DoorDash") & d.date.str.startswith("2026-11")))),
]


def answer_matches(expected: list, table: pd.DataFrame | None) -> bool:
    """Every expected value must appear in the agent's result table
    (numbers compared as absolute values to the cent; text compared case-insensitively)."""
    if table is None or table.empty:
        return False
    numbers = {round(abs(float(v)), 2) for v in table.select_dtypes("number").to_numpy().ravel()}
    texts = {str(v).lower() for v in table.to_numpy().ravel()}
    for e in expected:
        if isinstance(e, str):
            if e.lower() not in texts:
                return False
        elif not any(abs(round(abs(float(e)), 2) - n) <= 0.011 for n in numbers):
            return False
    return True


def eval_sql(k: int) -> list[dict]:
    frames = {name: truth_frame(name) for name in ("statement_a", "statement_d")}
    dbs = {name: SessionDB(df) for name, df in frames.items()}

    def one(question, expected_fn, name):
        df, db = frames[name], dbs[name]
        expected = expected_fn(df)
        runs = []
        for _ in range(k):
            usage = TokenUsage()
            try:
                r = ask(question, db, usage)
                ok, sql, attempts = answer_matches(expected, r.table), r.sql, r.attempts
            except Exception as e:  # count crashes as failures
                ok, sql, attempts = False, f"ERROR {type(e).__name__}: {e}", 0
            runs.append({"pass": ok, "sql": sql, "attempts": attempts,
                         "tokens": {"input": usage.input_tokens, "output": usage.output_tokens}})
        return {"question": question, "statement": name,
                "expected": [e if isinstance(e, str) else round(float(e), 2) for e in expected], "runs": runs}

    jobs = [(q, fn, "statement_a") for q, fn in SQL_GOLD] + [(q, fn, "statement_d") for q, fn in SQL_GOLD_D]
    with ThreadPoolExecutor(8) as ex:
        return list(ex.map(lambda job: one(*job), jobs))


# ---------------- 3. approval flow ----------------
def eval_approval() -> dict:
    """One subscription billed by the company itself (an email is offered) and one billed by
    Apple (cancel in Apple's settings: no email offered). No email is written until asked."""
    df = truth_frame("statement_a")
    subs = [f for f in detect(df) if f.kind == "subscription"]
    picks = [(next(f for f in subs if f.merchant == "Netflix"), "The company itself", True),
             (next(f for f in subs if f.merchant == "Apple"), "Apple", False)]
    runs = []
    for sub, platform, wants_email in picks:
        usage, log = TokenUsage(), []
        pending = actions.propose_cancellation(sub, usage, df)
        paused_before_tool = pending.tool_name == "draft_cancellation"
        draft = actions.approve(pending, usage, log)
        no_email_until_asked = draft.email is None
        if draft.email_can_help:  # the user clicks "Draft a cancellation email (optional)"
            draft = actions.draft_email(draft, usage, log)
        text = f"{draft.summary} {draft.subject or ''} {draft.email or ''}".lower()
        runs.append({"merchant": sub.merchant, "paused_for_approval": paused_before_tool,
                     "platform_correct": draft.guide.platform == platform,
                     "no_email_until_asked": no_email_until_asked,
                     "email_offered_only_when_useful": draft.email_can_help == wants_email,
                     "draft_mentions_merchant": sub.merchant.lower() in text,
                     "tokens": {"llm_calls": usage.llm_calls, "input": usage.input_tokens,
                                "output": usage.output_tokens}})
    return {"runs": runs}


# ---------------- report ----------------
def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--k", type=int, default=1, help="runs per SQL question (for pass^k)")
    parser.add_argument("--no-pdf", action="store_true", help="skip the PDF statements")
    args = parser.parse_args()
    started = time.time()

    with ThreadPoolExecutor(3) as ex:
        audits = list(ex.map(eval_audit, STATEMENTS))
    pdf_audits = []
    if not args.no_pdf:
        with ThreadPoolExecutor(3) as ex:
            pdf_audits = list(ex.map(eval_pdf_audit, PDF_STATEMENTS))
    gold_detector = {n: eval_detector_with_gold_merchants(n) for n in PDF_STATEMENTS}
    sql = eval_sql(args.k)
    approval = eval_approval()

    print(f"\nModel: {MODEL}   ({time.time() - started:.0f}s)\n")
    print("AUDIT (end to end)        ingest  retries  grouping  exact-name  category  seconds  tokens in/out")
    for a in audits:
        print(f"  {a['statement']:22} {str(a['ingest_correct']):6}  {a['ingest_retries']:7}  "
              f"{a['merchant_grouping_accuracy']:8.3f}  {a['merchant_exact_name_accuracy']:10.3f}  "
              f"{a['category_accuracy']:8.3f}  {a['seconds']:7}  {a['tokens']['input']}/{a['tokens']['output']}")
        for err in a["merchant_grouping_errors"]:
            print(f"      grouping error: {err}")

    print("\nDETECTION                 end-to-end from CSVs (A-C)      detector only (true merchants, A-D)")
    print("  kind                    precision  recall  (tp/fp/fn)    precision  recall")
    detection = {}
    for kind in KINDS.values():
        e2e = {m: sum(a["detection"][kind][m] for a in audits) for m in ("tp", "fp", "fn")}
        gold = {m: sum(g[kind][m] for g in gold_detector.values()) for m in ("tp", "fp", "fn")}
        (p1, r1), (p2, r2) = prf(e2e), prf(gold)
        detection[kind] = {"end_to_end": {**e2e, "precision": p1, "recall": r1},
                           "detector_only": {**gold, "precision": p2, "recall": r2}}
        print(f"  {kind:22} {p1:9.2f}  {r1:6.2f}  ({e2e['tp']}/{e2e['fp']}/{e2e['fn']})"
              f"{'':9}{p2:9.2f}  {r2:6.2f}")

    pdf_detection = {}
    if pdf_audits:
        print("\nPDF STATEMENTS          pdfs  rows   periods+balances  accounts  transfers  reconciled  retries  "
              "grouping  seconds  tokens in/out")
        for a in pdf_audits:
            t = a["internal_transfers"]
            print(f"  {a['statement']:20} {a['pdfs']:4}  {str(a['rows_exact']):5}  "
                  f"{str(a['periods_and_balances_exact']):16}  {str(a['accounts_exact']):8}  "
                  f"{t['correct']:>2}/{t['expected']:<2} ({t['found']:>2})  {str(a['all_reconciled']):10}  "
                  f"{a['retries']:7}  {a['merchant_grouping_accuracy']:8.3f}  {a['seconds']:7}  "
                  f"{a['tokens']['input']}/{a['tokens']['output']}")
            for err in a["merchant_grouping_errors"]:
                print(f"      grouping error: {err}")
        print("  detection from PDFs     precision  recall  (tp/fp/fn)")
        for kind in KINDS.values():
            e2e = {m: sum(a["detection"][kind][m] for a in pdf_audits) for m in ("tp", "fp", "fn")}
            p, r = prf(e2e)
            pdf_detection[kind] = {**e2e, "precision": p, "recall": r}
            print(f"  {kind:22} {p:9.2f}  {r:6.2f}  ({e2e['tp']}/{e2e['fp']}/{e2e['fn']})")

    print("\nCOST ESTIMATE (shown before approval) vs ACTUAL")
    print("  statement              calls est/act   tokens in est/act   tokens out est/act   cost est/act"
          "        error   seconds est/act*")
    for a in audits + pdf_audits:
        e, r = a["cost_estimate"]["estimate"], a["cost_estimate"]["actual"]
        label = a["statement"] + (" (PDF)" if "pdfs" in a else " (CSV)")
        print(f"  {label:22} {e['llm_calls']:>5}/{r['llm_calls']:<5}  {e['input']:>8}/{r['input']:<8}  "
              f"{e['output']:>8}/{r['output']:<8}    ${e['cost']:.4f}/${r['cost']:.4f}  "
              f"{a['cost_estimate']['cost_error']:+6.1%}   {e['seconds']:>4}/{r['seconds']}")
    print("  * the eval runs 3 audits at once, so actual seconds are slower than in the app")
    if pdf_audits:
        print(f"  name and address hidden in every PDF sent: {all(a['name_and_address_hidden'] for a in pdf_audits)}")

    pass1 = sum(r["pass"] for q in sql for r in q["runs"]) / sum(len(q["runs"]) for q in sql)
    passk = sum(all(r["pass"] for r in q["runs"]) for q in sql) / len(sql)
    print(f"\nTEXT2SQL  {len(sql)} gold questions x {args.k} run(s):  pass@1 = {pass1:.2f}"
          + (f"   pass^{args.k} = {passk:.2f}" if args.k > 1 else ""))
    for q in sql:
        marks = "".join("✓" if r["pass"] else "✗" for r in q["runs"])
        print(f"  {marks:5} {q['question']}" + ("   [D: 3 accounts]" if q["statement"] == "statement_d" else ""))
        for r in q["runs"]:
            if not r["pass"]:
                print(f"        got SQL: {r['sql']}")

    print("\nAPPROVAL FLOW")
    for r in approval["runs"]:
        print(f"  {r['merchant']:20} paused for approval: {r['paused_for_approval']}   "
              f"platform: {r['platform_correct']}   no email until asked: {r['no_email_until_asked']}   "
              f"email offered only when useful: {r['email_offered_only_when_useful']}   "
              f"draft ok: {r['draft_mentions_merchant']}   tokens {r['tokens']['input']}/{r['tokens']['output']}")

    sql_tokens = [r["tokens"] for q in sql for r in q["runs"]]
    results = {
        "run_at": datetime.now().isoformat(timespec="seconds"),
        "model": MODEL,
        "audits": audits,
        "detection": detection,
        "pdf_audits": pdf_audits,
        "pdf_detection": pdf_detection,
        "text2sql": {"k": args.k, "pass@1": round(pass1, 3), f"pass^{args.k}": round(passk, 3), "questions": sql},
        "approval": approval,
        "tokens_per_task_avg": {
            "upload_and_audit": {k: round(sum(a["tokens"][k] for a in audits) / len(audits))
                                 for k in ("input", "output")},
            **({"upload_and_audit_6_pdfs": {k: round(sum(a["tokens"][k] for a in pdf_audits[:3]) / 3)
                                            for k in ("input", "output")},
                "upload_and_audit_18_pdfs_3_accounts": {k: pdf_audits[3]["tokens"][k] for k in ("input", "output")}}
               if pdf_audits else {}),
            "one_question": {k: round(sum(t[k] for t in sql_tokens) / len(sql_tokens)) for k in ("input", "output")},
            "one_approval": {k: round(sum(r["tokens"][k] for r in approval["runs"]) / len(approval["runs"]))
                             for k in ("input", "output")},
        },
    }
    out = ROOT / "evals" / "results.json"
    out.write_text(json.dumps(results, indent=1))
    print(f"\nAverage tokens per task: {results['tokens_per_task_avg']}")
    print(f"Saved {out.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
