"""The eval scorers must be able to fail: check them on wrong answers."""
import sys
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "evals"))
from run_eval import (SQL_GOLD, answer_matches, grouping_accuracy, score_findings, truth_frame,  # noqa: E402
                      truth_ids_for)

from app.detect import Finding, detect  # noqa: E402
from conftest import load_truth  # noqa: E402


def test_answer_matches_needs_every_expected_value():
    table = pd.DataFrame({"month": ["2026-06", "2026-07"], "spent": [-181.93, 229.85]})
    assert answer_matches([181.93, 229.85], table)
    assert not answer_matches([181.93, 229.85, 305.76], table)   # a month missing
    assert answer_matches([181.94], table)        # +-1 cent allowed: SQL ROUND() vs float math
    assert not answer_matches([190.00], table)    # a wrong number fails
    assert not answer_matches([100.0], None)
    assert answer_matches(["Groceries"], pd.DataFrame({"category": ["groceries"], "spent": [1.0]}))


def test_score_findings_counts_misses_and_false_alarms():
    truth = load_truth("statement_a")
    found = [f for f in detect(truth_frame("statement_a")) if f.kind != "duplicate"]
    found.append(Finding("duplicate", "Coffee", 5.0, "fake", [1, 2]))
    s = score_findings(found, truth)
    assert s["duplicate"] == {"tp": 0, "fp": 1, "fn": 1}
    assert s["subscription"] == {"tp": 6, "fp": 0, "fn": 0}


def test_grouping_accuracy_ignores_names_but_not_groups():
    truth = {"a": "Netflix", "b": "Netflix", "c": "Spotify"}
    assert grouping_accuracy({"a": "NFLX", "b": "NFLX", "c": "Spot"}, truth) == 1.0
    assert grouping_accuracy({"a": "Netflix", "b": "Netflix", "c": "Netflix"}, truth) == 0.0


def test_gold_answers_are_computed_from_the_truth_data():
    df = truth_frame("statement_a")
    answers = {q: fn(df) for q, fn in SQL_GOLD}
    assert round(answers["How much did I pay Netflix in total?"][0], 2) == 100.44  # 3 x 15.49 + 3 x 17.99
    assert len(answers["How much did I spend on food delivery each month?"]) == 6


def test_pdf_rows_are_matched_to_truth_ids_only_when_date_text_and_amount_agree():
    truth = [{"id": 7, "date": "2026-06-03", "raw": "NETFLIX.COM", "amount": -15.49},
             {"id": 9, "date": "2026-06-03", "raw": "NETFLIX.COM", "amount": -15.49},   # exact repeat
             {"id": 4, "date": "2026-06-05", "raw": "CARD 4000123456789010", "amount": -5.0}]
    tx = pd.DataFrame({"id": [1, 2, 3, 4],
                       "date": ["2026-06-03", "2026-06-03", "2026-06-05", "2026-06-06"],
                       "raw_description": ["NETFLIX.COM", "NETFLIX.COM", "CARD ****9010", "NETFLIX.COM"],
                       "amount": [-15.49, -15.49, -5.0, -15.49]})
    assert truth_ids_for(tx, truth) == {1: 7, 2: 9, 3: 4, 4: -4}  # wrong date -> no match


def test_statements_without_paid_twice_in_their_truth_still_score():
    s = score_findings(detect(truth_frame("statement_a")), load_truth("statement_a"))
    assert s["paid_twice"] == {"tp": 0, "fp": 0, "fn": 0}
