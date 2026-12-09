"""The web server (app/server.py): sessions, the review gate, the streamed audit, and the
approval flow over HTTP. Model calls are replaced by fakes, except in the one `llm` test."""

import dataclasses
import json

import altair as alt
import pandas as pd
import pytest
from fastapi.testclient import TestClient

from app import actions, server
from app.audit import AuditResult
from app.detect import detect
from app.ingest import MappingError
from app.pdf_ingest import StatementInfo
from app.sql_agent import QuestionResult
from conftest import SAMPLES, truth_frame


@pytest.fixture
def client():
    return TestClient(server.app)


def events(response) -> list[dict]:
    """The server-sent events of a streamed /api/audit response."""
    return [json.loads(line[len("data: "):]) for line in response.text.splitlines() if line.startswith("data: ")]


def fake_audit(plan, usage, progress):
    """What run_audit returns, built from the sample's true transactions (no model calls)."""
    progress("Reading (fake)...")
    tx = truth_frame("statement_a").rename(columns={"raw": "raw_description"})
    tx = tx.assign(merchant_confidence=0.99, account="Lakeside ****2301", internal_transfer=False)
    usage.llm_calls += 1
    return AuditResult(tx, None, [], detect(tx), "Fake summary.", True)


def review(client, sample="a-csv") -> dict:
    response = client.post("/api/review", data={"sample": sample})
    assert response.status_code == 200, response.text
    return response.json()


def audited_client(client, monkeypatch) -> dict:
    monkeypatch.setattr(server, "run_audit", fake_audit)
    review(client)
    done = events(client.post("/api/audit", json={"hidden": []}))[-1]
    assert done["type"] == "done", done
    return done["results"]


# ---------------- the page and the session ----------------
def test_page_and_its_files_are_served(client):
    assert "<title>Bill Auditor · find the money leaks</title>" in client.get("/").text
    for path in ("/static/app.js", "/static/style.css", "/static/fonts/caveat.woff2",
                 "/static/fonts/courier-prime-400.woff2", "/static/fonts/courier-prime-700.woff2"):
        assert client.get(path).status_code == 200


def test_the_page_uses_no_outside_font_service(client):
    """The privacy promise: visitors' browsers never contact a font service."""
    page = client.get("/").text + client.get("/static/style.css").text
    assert "fonts.googleapis" not in page and "fonts.gstatic" not in page and "@import" not in page


def test_each_sample_has_a_title_and_a_note_for_its_sheet(client):
    samples = client.get("/api/state").json()["samples"]
    assert [s["id"] for s in samples] == list(server.SAMPLES)
    for s in samples:
        assert s["title"] and s["note"] and s["kind"] in ("pdf", "csv")


def test_each_browser_gets_a_private_session_cookie(client):
    response = client.get("/api/state")
    cookie = response.headers["set-cookie"]
    assert server.COOKIE in cookie and "HttpOnly" in cookie and "samesite=strict" in cookie.lower()
    state = response.json()
    assert state["plan"] is None and state["results"] is None and len(state["samples"]) == len(server.SAMPLES)


def test_sessions_do_not_see_each_other(client):
    review(client, "a")
    other = TestClient(server.app)
    assert other.get("/api/state").json()["plan"] is None
    assert client.get("/api/state").json()["plan"] is not None


# ---------------- 1. review before anything is sent ----------------
def test_review_shows_the_masked_text_and_the_cost_without_calling_the_model(client, monkeypatch):
    monkeypatch.setattr(server, "run_audit", lambda *a: pytest.fail("the model must not run before approval"))
    plan = review(client, "a")
    assert plan["kind"] == "pdf" and len(plan["files"]) == 6 and plan["llm_calls"] > 0
    assert "ALEX SAMPLE" in plan["hidden"] and plan["cost"].startswith("$")
    for f in plan["files"]:
        assert "[hidden]" in f["text"] and "alex sample" not in f["text"].lower()


def test_updating_the_hidden_words_updates_the_preview(client):
    plan = review(client, "a")
    assert "NETFLIX.COM" in plan["files"][0]["text"]
    plan = client.post("/api/review/hidden", json={"hidden": plan["hidden"] + ["  NETFLIX.COM ", ""]}).json()
    assert plan["hidden"][-1] == "NETFLIX.COM" and "NETFLIX.COM" not in plan["files"][0]["text"]


def test_approving_other_hidden_words_than_shown_only_updates_the_preview(client, monkeypatch):
    monkeypatch.setattr(server, "run_audit", lambda *a: pytest.fail("must not run what the user didn't see"))
    plan = review(client, "a")
    response = client.post("/api/audit", json={"hidden": plan["hidden"] + ["Netflix"]})
    assert response.status_code == 409
    assert response.json()["plan"]["hidden"][-1] == "Netflix"
    assert client.get("/api/state").json()["results"] is None


def test_nothing_to_approve_without_a_review(client):
    response = client.post("/api/audit", json={"hidden": []})
    assert response.status_code == 409 and "review" in response.json()["error"]


def test_cancelling_the_review_is_logged(client):
    review(client)
    meta = client.post("/api/review/cancel").json()
    assert meta["decisions"][-1]["merchant"] == "(upload)" and meta["decisions"][-1]["decision"] == "cancelled"
    assert client.get("/api/state").json()["plan"] is None


def test_the_log_counts_the_hidden_words_but_never_shows_them(client, monkeypatch):
    monkeypatch.setattr(server, "run_audit", fake_audit)
    plan = review(client, "a")
    assert len(plan["hidden"]) == 3
    events(client.post("/api/audit", json={"hidden": plan["hidden"]}))
    action = client.get("/api/meta").json()["decisions"][-1]["action"]
    assert action.endswith("; 3 words hidden")
    assert not any(word.lower() in action.lower() for word in plan["hidden"])
    review(client, "a-csv")
    assert client.post("/api/review/cancel").json()["decisions"][-1]["action"].endswith("; nothing hidden")


def test_bad_uploads_get_a_plain_error(client, monkeypatch):
    unknown = client.post("/api/review", data={"sample": "zzz"})
    assert unknown.status_code == 400 and unknown.json()["error"] == "Unknown sample."
    mixed = client.post("/api/review", files=[
        ("files", ("a.csv", (SAMPLES / "statement_a.csv").read_bytes(), "text/csv")),
        ("files", ("a.pdf", (SAMPLES / "pdf/statement_a_2026-06.pdf").read_bytes(), "application/pdf"))])
    assert mixed.status_code == 400 and mixed.json()["error"].startswith("I couldn't read this statement")
    monkeypatch.setattr(server, "MAX_FILE_BYTES", 1000)
    big = client.post("/api/review", files=[("files", ("a.csv", (SAMPLES / "statement_a.csv").read_bytes(), "text/csv"))])
    assert big.status_code == 413 and "larger than" in big.json()["error"]


# ---------------- 2. the audit, streamed ----------------
def test_the_audit_streams_progress_then_the_results(client, monkeypatch):
    monkeypatch.setattr(server, "run_audit", fake_audit)
    review(client)
    stream = events(client.post("/api/audit", json={"hidden": []}))
    assert [e["type"] for e in stream] == ["progress", "done"]
    results = stream[-1]["results"]
    assert results["transactions"] == len(truth_frame("statement_a"))
    assert {leak["kind"] for leak in results["leaks"]} >= {"duplicate", "price_increase", "trial_converted"}
    monthly = [s["monthly_cost"] for s in results["subscriptions"]]
    assert monthly == sorted(monthly, reverse=True) and results["totals"]["monthly"] == pytest.approx(sum(monthly))
    assert stream[-1]["decisions"][-1]["decision"] == "approved"
    state = client.get("/api/state").json()
    assert state["plan"] is None and state["results"] == results and not state["busy"]
    assert "Upload + audit" in state["tokens"]


def test_a_statement_left_out_is_listed_at_the_top_of_the_results(client, monkeypatch):
    def audit_with_one_left_out(plan, usage, progress):
        result = fake_audit(plan, usage, progress)
        result.statements = [
            StatementInfo("jan.pdf", "Demo Card ****1234", "credit_card", "2026-01-01", "2026-01-31", 10.0, 20.0,
                          4, True, False),
            StatementInfo("feb.pdf", "Demo Card ****1234", "credit_card", "2026-02-01", "2026-02-28", 20.0, 5.0,
                          3, False, True, skipped="its numbers could not be verified, even after a retry. ...")]
        return result
    monkeypatch.setattr(server, "run_audit", audit_with_one_left_out)
    review(client)
    results = events(client.post("/api/audit", json={"hidden": []}))[-1]["results"]
    assert results["left_out"] == [{"file": "feb.pdf", "why": "its numbers could not be verified, even after a retry. ..."}]
    assert [s["note"] for s in results["statements"]] == ["", results["left_out"][0]["why"]]


def test_a_failed_audit_keeps_the_reviewed_upload(client, monkeypatch):
    def broken(plan, usage, progress):
        raise MappingError("the balances do not add up")
    monkeypatch.setattr(server, "run_audit", broken)
    review(client)
    stream = events(client.post("/api/audit", json={"hidden": []}))
    assert stream[-1] == {"type": "error", "message": "I couldn't read this statement: the balances do not add up"}
    state = client.get("/api/state").json()
    assert state["plan"] is not None and state["results"] is None and not state["busy"]


def test_transactions_need_an_audit_first(client):
    response = client.get("/api/transactions")
    assert response.status_code == 409 and response.json()["error"] == "Run an audit first."


def test_transactions_table(client, monkeypatch):
    audited_client(client, monkeypatch)
    table = client.get("/api/transactions").json()
    assert table["total"] == len(table["rows"]) == len(truth_frame("statement_a"))
    assert "merchant_confidence" not in table["columns"] and "amount" in table["columns"]


def test_each_subscription_has_its_yearly_cost_and_what_was_paid_so_far(client, monkeypatch):
    results = audited_client(client, monkeypatch)
    for s in results["subscriptions"]:
        assert s["yearly"] == pytest.approx(s["monthly_cost"] * 12)
        assert s["first_date"] <= s["last_date"] and s["total_paid"] > 0
    by_id = {s["id"]: s for s in results["subscriptions"]}
    linked = [leak for leak in results["leaks"] if leak["subscription"] is not None]
    assert linked and all(by_id[leak["subscription"]]["merchant"] == leak["merchant"] for leak in linked)
    increase = next(leak for leak in results["leaks"] if leak["kind"] == "price_increase")
    assert increase["old_amount"] < increase["amount"]


# ---------------- keep it or cut it (the user's own call: no agent action) ----------------
def test_keep_or_cut_choices_are_kept_for_the_session(client, monkeypatch):
    audited_client(client, monkeypatch)
    assert client.get("/api/state").json()["choices"] == {}
    client.post("/api/choice", json={"subscription": 0, "choice": "cut"})
    client.post("/api/choice", json={"subscription": 1, "choice": "keep"})
    assert client.post("/api/choice", json={"subscription": 2, "choice": "unsure"}).json()["choices"] == {
        "0": "cut", "1": "keep", "2": "unsure"}
    assert client.post("/api/choice", json={"subscription": 1, "choice": None}).json()["choices"] == {
        "0": "cut", "2": "unsure"}
    assert client.get("/api/state").json()["choices"] == {"0": "cut", "2": "unsure"}
    assert client.get("/api/meta").json()["decisions"][-1]["merchant"] == "(upload)"  # not logged as an action


def test_a_choice_needs_a_known_subscription_and_a_known_choice(client, monkeypatch):
    assert client.post("/api/choice", json={"subscription": 0, "choice": "cut"}).status_code == 409
    results = audited_client(client, monkeypatch)
    unknown = client.post("/api/choice", json={"subscription": len(results["subscriptions"]), "choice": "cut"})
    assert unknown.status_code == 400 and unknown.json()["error"] == "Unknown subscription."
    odd = client.post("/api/choice", json={"subscription": 0, "choice": "delete"})
    assert odd.status_code == 400 and "keep, cut, unsure" in odd.json()["error"]


def test_a_new_audit_starts_with_no_choices(client, monkeypatch):
    audited_client(client, monkeypatch)
    client.post("/api/choice", json={"subscription": 0, "choice": "cut"})
    audited_client(client, monkeypatch)
    assert client.get("/api/state").json()["choices"] == {}


# ---------------- 3. questions ----------------
def test_a_question_returns_the_answer_sql_table_and_chart(client, monkeypatch):
    audited_client(client, monkeypatch)
    result = pd.DataFrame({"month": ["2026-10", "2026-11"], "spent": [12.5, float("nan")]})

    def fake_ask(question, db, usage):
        assert len(db.query("SELECT * FROM transactions")) == len(truth_frame("statement_a"))
        chart = alt.Chart(result).mark_bar().encode(x="month", y="spent")
        return QuestionResult(question, "About $12.50.", "SELECT 1", result, chart, 1, [])
    monkeypatch.setattr(server, "ask", fake_ask)
    answer = client.post("/api/ask", json={"question": "  How much on coffee? "}).json()["answer"]
    assert answer["question"] == "How much on coffee?" and answer["sql"] == "SELECT 1"
    assert answer["table"] == {"columns": ["month", "spent"], "total": 2, "rows": [["2026-10", 12.5], ["2026-11", None]]}
    assert answer["chart"]["width"] == "container" and answer["chart"]["mark"]["type"] == "bar"
    assert client.get("/api/state").json()["answers"][0] == answer
    assert client.post("/api/ask", json={"question": "  "}).status_code == 400


# ---------------- 4. cancellation, with approval ----------------
@pytest.fixture
def fake_cancel(monkeypatch):
    """The cancellation agent without the model: it still pauses, and logs like the real one."""
    def propose(subscription, usage, transactions):
        guide, billed_as = actions.guide_for(subscription, transactions)
        return actions.PendingAction(subscription, guide, billed_as, "draft_cancellation",
                                     json.dumps({"merchant": subscription.merchant}), None, None, (0, 0, 0))

    def decide(pending, log, decision):
        log.append(actions.Decision("12:00:00", pending.subscription.merchant, pending.tool_name, decision))

    def approve(pending, usage, log):
        decide(pending, log, "approved")
        return actions.CancellationPlan(pending.subscription, pending.guide, pending.billed_as, "Cancel it online.")

    def email(plan, usage, log):
        log.append(actions.Decision("12:00:01", plan.merchant, "draft a cancellation email (optional)", "requested"))
        return dataclasses.replace(plan, subject="Cancel my membership", email="Dear IronWorks, ...")

    monkeypatch.setattr(actions, "propose_cancellation", propose)
    monkeypatch.setattr(actions, "approve", approve)
    monkeypatch.setattr(actions, "reject", lambda pending, log: decide(pending, log, "rejected"))
    monkeypatch.setattr(actions, "draft_email", email)


def subscription_id(results, merchant):
    return next(s["id"] for s in results["subscriptions"] if s["merchant"] == merchant)


def test_nothing_is_prepared_until_approved_and_the_email_is_optional(client, monkeypatch, fake_cancel):
    results = audited_client(client, monkeypatch)
    pending = client.post("/api/cancel/propose", json={"subscription": subscription_id(results, "IronWorks Fitness")}).json()
    assert pending["pending"]["merchant"] == "IronWorks Fitness"  # the id picks the right row
    state = client.get("/api/state").json()
    assert state["pending"] and state["cancellation"] is None

    done = client.post("/api/cancel/approve").json()
    plan = done["cancellation"]
    assert plan["merchant"] == "IronWorks Fitness" and plan["email_can_help"] and plan["email"] is None
    assert client.post("/api/cancel/approve").status_code == 409  # nothing is waiting any more

    plan = client.post("/api/cancel/email").json()["cancellation"]
    assert plan["subject"] == "Cancel my membership" and plan["email"]
    assert [d["decision"] for d in client.get("/api/meta").json()["decisions"]] == ["approved", "approved", "requested"]


def test_a_rejected_cancellation_prepares_nothing(client, monkeypatch, fake_cancel):
    results = audited_client(client, monkeypatch)
    client.post("/api/cancel/propose", json={"subscription": subscription_id(results, "Netflix")})
    assert client.post("/api/cancel/reject").json()["rejected"] == "Netflix"
    state = client.get("/api/state").json()
    assert state["pending"] is None and state["cancellation"] is None and state["rejected"] == "Netflix"
    assert state["decisions"][-1]["decision"] == "rejected"
    assert client.post("/api/cancel/email").status_code == 409


def test_no_email_for_subscriptions_billed_by_a_platform(client, monkeypatch, fake_cancel):
    results = audited_client(client, monkeypatch)
    client.post("/api/cancel/propose", json={"subscription": subscription_id(results, "Apple")})
    plan = client.post("/api/cancel/approve").json()["cancellation"]
    assert plan["platform"] == "Apple" and not plan["email_can_help"]
    response = client.post("/api/cancel/email")
    assert response.status_code == 400 and response.json()["error"].startswith("No email needed")


def test_unknown_subscription(client, monkeypatch, fake_cancel):
    audited_client(client, monkeypatch)
    assert client.post("/api/cancel/propose", json={"subscription": 99}).status_code == 400


# ---------------- end to end, with the model ----------------
@pytest.mark.llm
def test_sample_csv_end_to_end(client):
    plan = review(client, "a-csv")
    stream = events(client.post("/api/audit", json={"hidden": plan["hidden"]}))
    assert stream[0]["type"] == "progress" and stream[-1]["type"] == "done", stream[-1]
    results = stream[-1]["results"]
    assert results["transactions"] == len(truth_frame("statement_a"))
    assert {leak["kind"] for leak in results["leaks"]} == {"duplicate", "price_increase", "trial_converted"}
    names = " | ".join(s["merchant"].lower() for s in results["subscriptions"])  # the model picks the exact name
    assert all(brand in names for brand in ("netflix", "spotify", "ironworks", "headspace")), names
