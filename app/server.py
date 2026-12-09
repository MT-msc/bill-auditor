"""Web server: FastAPI + a hand-written page (app/web/). Run: uvicorn app.server:app

Each browser gets a session (an HttpOnly cookie), held in memory on this server only: the
upload being reviewed, the audit, its in-memory SQLite table, the decision log and token
counts. Nothing is written to disk. Sessions idle for SESSION_IDLE_SECONDS are dropped.

Human-in-the-loop, over HTTP:
  1. /api/review reads the upload here (no LLM) and returns exactly what would be sent to
     the model and what it would cost. /api/audit runs only with the hidden-word list the
     user last saw; anything else re-renders the preview instead of running.
  2. /api/cancel/propose runs the cancellation agent until the SDK pauses it before its
     tool; nothing happens until /api/cancel/approve or /api/cancel/reject.
The audit streams its progress as server-sent events.
"""

import asyncio
import json
import os
import secrets
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

import openai
import pandas as pd
from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from app import actions
from app.audit import AuditResult, run_audit
from app.db import SessionDB
from app.detect import Finding
from app.ingest import MappingError
from app.llm import MODEL, TokenUsage
from app.merchants import LOW_CONFIDENCE, merchant_table
from app.prepare import UploadPlan, fmt_cost, prepare, redo
from app.sql_agent import ask

ROOT = Path(__file__).resolve().parent.parent
WEB = Path(__file__).resolve().parent / "web"
SAMPLE_DIR = ROOT / "data" / "samples"
SAMPLES = {  # id -> (label, files, title on the paper, note under it); all fake data
    "a": ("Statement A · Lakeside Demo Bank · 6 monthly PDFs", "pdf/statement_a_*.pdf",
          "Lakeside Demo Bank", "6 monthly PDFs"),
    "b": ("Statement B · Pinecone Test Credit Union · 6 monthly PDFs", "pdf/statement_b_*.pdf",
          "Pinecone Test Credit Union", "6 monthly PDFs"),
    "c": ("Statement C · Harbor Sample Savings · 6 monthly PDFs", "pdf/statement_c_*.pdf",
          "Harbor Sample Savings", "6 monthly PDFs"),
    "d": ("Statement D · one person, checking + 2 credit cards · 18 PDFs", "pdf/statement_d_*.pdf",
          "One person, 3 accounts", "checking + 2 cards · 18 PDFs"),
    "a-csv": ("Statement A as CSV (Date, Description, Amount)", "statement_a.csv",
              "Lakeside, as a CSV", "Date · Description · Amount"),
    "b-csv": ("Statement B as CSV (Debit / Credit columns)", "statement_b.csv",
              "Pinecone, as a CSV", "Debit / Credit columns"),
    "c-csv": ("Statement C as CSV (DD/MM/YYYY, balance column)", "statement_c.csv",
              "Harbor, as a CSV", "DD/MM/YYYY + balance"),
}
CHOICES = ("keep", "cut", "unsure")  # what the user decided about a subscription (no agent action)
EXAMPLE_QUESTIONS = [
    "How much did I spend on food delivery each month?",
    "What are my top 5 merchants by spending?",
    "How much did I spend on subscriptions in total?",
]
LEAKS = {"paid_twice": "paid on 2 accounts", "duplicate": "duplicate charge",
         "price_increase": "price increase", "trial_converted": "trial → paid"}
FLAGS = {"paid_twice": "×2 accounts", "duplicate": "charged twice",
         "price_increase": "price up", "trial_converted": "was a trial"}

COOKIE = "bill_auditor_session"
SESSION_IDLE_SECONDS = 2 * 3600
MAX_SESSIONS = 200
MAX_FILE_BYTES = 10 * 1024 * 1024   # one statement
MAX_UPLOAD_BYTES = 30 * 1024 * 1024  # all of them (Cloud Run accepts requests up to 32 MiB)
MAX_ANSWERS = 10
MAX_RESULT_ROWS = 200


@dataclass
class Session:
    plan: UploadPlan | None = None       # the upload under review (nothing sent yet)
    source: str = ""
    audit: AuditResult | None = None
    db: SessionDB | None = None
    answers: list[dict] = field(default_factory=list)   # newest first
    pending: actions.PendingAction | None = None        # a cancellation waiting for approval
    cancellation: actions.CancellationPlan | None = None
    rejected: str | None = None
    decisions: list[actions.Decision] = field(default_factory=list)
    choices: dict[int, str] = field(default_factory=dict)  # subscription id -> keep | cut | unsure
    tokens: dict[str, TokenUsage] = field(default_factory=dict)
    busy: bool = False
    task: asyncio.Task | None = None
    seen: float = field(default_factory=time.time)


SESSIONS: dict[str, Session] = {}
SESSIONS_LOCK = threading.Lock()

app = FastAPI(title="Subscription & Bill Auditor", docs_url=None, redoc_url=None)
app.mount("/static", StaticFiles(directory=WEB), name="static")


@app.middleware("http")
async def session_cookie(request: Request, call_next):
    """Attach this browser's session (creating one if needed) to request.state.session."""
    sid, now = request.cookies.get(COOKIE), time.time()
    with SESSIONS_LOCK:
        for old in [k for k, s in SESSIONS.items() if now - s.seen > SESSION_IDLE_SECONDS and not s.busy]:
            del SESSIONS[old]
        new = sid not in SESSIONS
        if new:
            if len(SESSIONS) >= MAX_SESSIONS:  # drop the longest-idle session
                del SESSIONS[min(SESSIONS, key=lambda k: SESSIONS[k].seen)]
            sid = secrets.token_urlsafe(24)
            SESSIONS[sid] = Session()
        SESSIONS[sid].seen = now
        request.state.session = SESSIONS[sid]
    response = await call_next(request)
    if new:
        https = request.headers.get("x-forwarded-proto", request.url.scheme) == "https"
        response.set_cookie(COOKIE, sid, max_age=SESSION_IDLE_SECONDS, httponly=True, samesite="strict",
                            secure=https)
    return response


def error_message(e: Exception) -> str:
    if isinstance(e, MappingError):
        return f"I couldn't read this statement: {e}"
    if isinstance(e, openai.AuthenticationError):
        return ("OpenAI rejected the API key. Check OPENAI_API_KEY (in .env locally, or the secret on "
                "Cloud Run), then restart the server: the key is read once at startup.")
    return f"Something went wrong ({type(e).__name__}): {e}"


@app.exception_handler(MappingError)
async def mapping_error(request: Request, e: MappingError):
    return JSONResponse({"error": error_message(e)}, status_code=400)


@app.exception_handler(openai.OpenAIError)
async def openai_error(request: Request, e: openai.OpenAIError):
    return JSONResponse({"error": error_message(e)}, status_code=502)


@app.exception_handler(HTTPException)
async def http_error(request: Request, e: HTTPException):
    return JSONResponse({"error": e.detail}, status_code=e.status_code)


# ---------------- JSON views (only what the page shows) ----------------
def plan_json(s: Session) -> dict | None:
    p = s.plan
    if p is None:
        return None
    return {"source": s.source, "kind": p.kind, "hidden": p.hidden, "llm_calls": p.llm_calls,
            "input_tokens": p.input_tokens, "output_tokens": p.output_tokens, "cost": fmt_cost(p.cost),
            "seconds": p.seconds, "warnings": p.warnings, "rows": sum(f.rows for f in p.files),
            "files": [{"file": f.file, "kind": f.kind, "rows": f.rows, "text": f.text} for f in p.files]}


def subscriptions(audit: AuditResult) -> list[Finding]:
    return [f for f in audit.findings if f.kind == "subscription"]


def results_json(s: Session) -> dict | None:
    audit = s.audit
    if audit is None:
        return None
    tx = audit.transactions
    subs, leaks = subscriptions(audit), [f for f in audit.findings if f.kind in LEAKS]
    confidence = tx.groupby("merchant").merchant_confidence.min()
    by_id = tx.set_index("id")
    monthly = float(sum(f.monthly_cost for f in subs))
    sub_rows = []
    for i, f in enumerate(subs):
        flags = [FLAGS[x.kind] for x in leaks
                 if x.merchant == f.merchant and set(x.transaction_ids) & set(f.transaction_ids)]
        charges = by_id.loc[[t for t in f.transaction_ids if t in by_id.index]]
        sub_rows.append({"id": i, "merchant": f.merchant, "amount": float(f.amount), "period": f.period,
                         "monthly_cost": float(f.monthly_cost), "yearly": float(f.monthly_cost) * 12,
                         "last_date": f.last_date, "first_date": str(charges.date.min()) if len(charges) else None,
                         "total_paid": float(charges.amount.abs().sum()), "account": f.account,
                         "charges": len(f.transaction_ids), "flags": flags,
                         "unclear": bool(confidence.get(f.merchant, 1) < LOW_CONFIDENCE)})
    merchants = merchant_table(tx)
    return {
        "source": s.source, "transactions": len(tx), "raw_descriptions": int(tx.raw_description.nunique()),
        "summary": audit.summary, "summary_from_llm": audit.summary_from_llm,
        "totals": {"subscriptions": len(subs), "monthly": monthly, "yearly": monthly * 12, "leaks": len(leaks)},
        "accounts": sorted(tx.account.unique().tolist()) if tx.account.nunique() > 1 else [],
        "transfers": int(tx.internal_transfer.sum()) // 2,
        "leaks": [{"kind": f.kind, "label": LEAKS[f.kind], "merchant": f.merchant, "detail": f.detail,
                   "amount": float(f.amount), "old_amount": f.old_amount, "account": f.account,
                   "subscription": next((r["id"] for r in sub_rows if r["merchant"] == f.merchant), None)}
                  for f in leaks],
        "subscriptions": sorted(sub_rows, key=lambda r: -r["monthly_cost"]),
        "statements": [{"file": st.file, "account": st.account, "period": f"{st.period_start} to {st.period_end}",
                        "opening": st.opening_balance, "closing": st.closing_balance,
                        "transactions": st.transactions, "reconciled": st.reconciled, "retried": st.retried,
                        "note": st.skipped or st.warning} for st in audit.statements],
        "left_out": [{"file": st.file, "why": st.skipped} for st in audit.statements if st.skipped],
        "mapping": audit.mapping.model_dump() if audit.mapping else None,
        "notes": audit.notes,
        "merchants": [{"merchant": m.merchant, "category": m.category, "transactions": int(m.transactions),
                       "confidence": round(float(m.confidence), 2), "variants": list(m.variants),
                       "needs_review": bool(m.needs_review)} for m in merchants.itertuples()],
    }


def pending_json(s: Session) -> dict | None:
    p = s.pending
    if p is None:
        return None
    sub = p.subscription
    return {"tool_name": p.tool_name, "arguments": p.arguments, "merchant": sub.merchant,
            "amount": float(sub.amount), "period": sub.period, "account": sub.account,
            "billed_as": p.billed_as, "platform": p.guide.platform}


def cancellation_json(s: Session) -> dict | None:
    c = s.cancellation
    if c is None:
        return None
    g = c.guide
    return {"merchant": c.merchant, "platform": g.platform, "why": g.why, "summary": c.summary,
            "billed_as": c.billed_as, "steps": list(g.steps), "url": g.url, "checked": g.checked,
            "email_can_help": c.email_can_help, "subject": c.subject, "email": c.email}


def meta_json(s: Session) -> dict:
    return {"model": MODEL, "tokens": {task: u.summary() for task, u in s.tokens.items()},
            "decisions": [d.__dict__ for d in s.decisions]}


def cell(v):
    """A table cell the browser can show: no NaN, no numpy types."""
    if v is None or (isinstance(v, float) and v != v):
        return None
    return v.item() if hasattr(v, "item") else v


def table_json(df: pd.DataFrame | None, limit: int | None = None) -> dict:
    if df is None:
        return {"columns": [], "rows": [], "total": 0}
    shown = df if limit is None else df.head(limit)
    return {"columns": [str(c) for c in df.columns], "total": len(df),
            "rows": [[cell(v) for v in row] for row in shown.itertuples(index=False, name=None)]}


def chart_json(chart) -> dict | None:
    """The Altair chart (built from the real query result) as a Vega-Lite spec in the page's style."""
    if chart is None:
        return None
    # Drawn by hand in the page: handwriting, red pencil, hatched bars (the page adds the wobble).
    ink, red, hand = "#2a2620", "#c4302b", "Caveat, 'Comic Sans MS', cursive"
    chart = (chart.properties(width="container", height=260)
             .configure(background="transparent", font=hand)
             .configure_view(stroke=None)
             .configure_mark(color=red)
             .configure_range(category=["#c4302b", "#23519a", "#c9a227", "#2f6b46", "#8a5a9e", "#6b6559"])
             .configure_axis(labelColor=ink, titleColor="#6b6559", gridColor="#e4dccb", gridDash=[4, 5],
                             domainColor=ink, tickColor=ink, labelFontSize=15, titleFontSize=16,
                             titleFontWeight="normal")
             .configure_legend(labelFontSize=15, titleFontSize=16, titleFontWeight="normal")
             .configure_title(anchor="start", color=ink, fontSize=22, fontWeight="bold"))
    return chart.to_dict()


# ---------------- the page ----------------
@app.get("/")
def index():
    return FileResponse(WEB / "index.html")


@app.get("/api/state")
def state(request: Request):
    """Everything the page needs to draw itself (also after a reload)."""
    s = request.state.session
    return {**meta_json(s), "key_set": bool(os.getenv("OPENAI_API_KEY")),
            "samples": [{"id": k, "label": label, "title": title, "note": note, "kind": Path(files).suffix[1:]}
                        for k, (label, files, title, note) in SAMPLES.items()],
            "examples": EXAMPLE_QUESTIONS, "busy": s.busy, "plan": plan_json(s), "results": results_json(s),
            "answers": s.answers, "pending": pending_json(s), "cancellation": cancellation_json(s),
            "rejected": s.rejected, "choices": s.choices}


@app.get("/api/meta")
def meta(request: Request):
    return meta_json(request.state.session)


# ---------------- 1. review the upload (no LLM) ----------------
@app.post("/api/review")
async def review(request: Request, sample: str | None = Form(None), files: list[UploadFile] = File(default=[])):
    s: Session = request.state.session
    if s.busy:
        raise HTTPException(409, "An audit is running in this browser; wait for it to finish.")
    if sample:
        if sample not in SAMPLES:
            raise HTTPException(400, "Unknown sample.")
        label, pattern = SAMPLES[sample][:2]
        data = [(p.name, p.read_bytes()) for p in sorted(SAMPLE_DIR.glob(pattern))]
        source = label
    else:
        data, total = [], 0
        for f in files:
            blob = await f.read(MAX_FILE_BYTES + 1)
            total += len(blob)
            if len(blob) > MAX_FILE_BYTES:
                raise HTTPException(413, f"{f.filename} is larger than {MAX_FILE_BYTES // 2**20} MB.")
            if total > MAX_UPLOAD_BYTES:
                raise HTTPException(413, f"The files add up to more than {MAX_UPLOAD_BYTES // 2**20} MB.")
            data.append((Path(f.filename or "statement").name, blob))
        source = data[0][0] if len(data) == 1 else f"{len(data)} uploaded files"
    plan = await asyncio.to_thread(prepare, data)
    s.plan, s.source = plan, source
    return plan_json(s)


class Hidden(BaseModel):
    hidden: list[str]


def cleaned(words: list[str]) -> list[str]:
    return [w.strip() for w in words if w.strip()]


@app.post("/api/review/hidden")
async def update_hidden(request: Request, body: Hidden):
    s: Session = request.state.session
    if s.plan is None:
        raise HTTPException(409, "Nothing to review: choose statements first.")
    s.plan = await asyncio.to_thread(redo, s.plan, cleaned(body.hidden))
    return plan_json(s)


def log_upload(s: Session, decision: str):
    # The log counts the hidden words but never lists them: they are the user's name and
    # address, and the log is shown on screen.
    p = s.plan
    n = len(p.hidden)
    hidden = f"{n} word{'' if n == 1 else 's'} hidden" if n else "nothing hidden"
    s.decisions.append(actions.Decision(
        datetime.now().strftime("%H:%M:%S"), "(upload)",
        f"send {len(p.files)} file(s) to the model, estimated cost {fmt_cost(p.cost)}; {hidden}", decision))


@app.post("/api/review/cancel")
def cancel_review(request: Request):
    s: Session = request.state.session
    if s.plan is not None and not s.busy:
        log_upload(s, "cancelled")
        s.plan = None
    return meta_json(s)


# ---------------- 2. the audit, after approval (streams progress) ----------------
@app.post("/api/audit")
async def audit(request: Request, body: Hidden):
    s: Session = request.state.session
    if s.busy:
        raise HTTPException(409, "An audit is already running in this browser.")
    if s.plan is None:
        raise HTTPException(409, "Nothing to approve: choose statements and review them first.")
    if cleaned(body.hidden) != s.plan.hidden:  # what is approved must be what was shown
        s.plan = await asyncio.to_thread(redo, s.plan, cleaned(body.hidden))
        return JSONResponse({"error": "You changed the hidden words: check the updated preview, then approve again.",
                             "plan": plan_json(s)}, status_code=409)

    plan = s.plan
    s.busy = True
    s.audit = s.db = s.pending = s.cancellation = s.rejected = None
    s.answers, s.decisions, s.tokens, s.choices = [], [], {}, {}
    log_upload(s, "approved")
    loop, events = asyncio.get_running_loop(), asyncio.Queue()

    def progress(message: str):  # called from the audit's thread
        loop.call_soon_threadsafe(events.put_nowait, {"type": "progress", "message": message})

    async def work():
        usage = TokenUsage()
        try:
            result = await asyncio.to_thread(run_audit, plan, usage, progress)
            s.db = await asyncio.to_thread(SessionDB, result.transactions)
            s.audit, s.plan = result, None
            s.tokens["Upload + audit"] = usage
            await events.put({"type": "done", "usage": usage.summary(), "results": results_json(s),
                              **meta_json(s)})
        except Exception as e:  # the page shows it; the plan stays so the user can retry or cancel
            s.tokens["Upload + audit"] = usage
            await events.put({"type": "error", "message": error_message(e)})
        finally:
            s.busy = False

    s.task = asyncio.create_task(work())  # keeps running if the browser disconnects

    async def stream():
        while True:
            event = await events.get()
            yield f"data: {json.dumps(event)}\n\n"
            if event["type"] in ("done", "error"):
                break

    return StreamingResponse(stream(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


def audited(s: Session) -> AuditResult:
    if s.audit is None or s.db is None:
        raise HTTPException(409, "Run an audit first.")
    return s.audit


# ---------------- 3. questions (Text2SQL + chart) ----------------
class Question(BaseModel):
    question: str


@app.post("/api/ask")
async def ask_question(request: Request, body: Question):
    s: Session = request.state.session
    audited(s)
    question = body.question.strip()[:500]
    if not question:
        raise HTTPException(400, "Type a question first.")
    usage = TokenUsage()
    qa = await asyncio.to_thread(ask, question, s.db, usage)
    s.tokens["Last question"] = usage
    answer = {"question": qa.question, "answer": qa.answer, "sql": qa.sql, "attempts": qa.attempts,
              "errors": qa.errors, "table": table_json(qa.table, MAX_RESULT_ROWS), "chart": chart_json(qa.chart),
              "tokens": usage.summary()}
    s.answers = [answer] + s.answers[:MAX_ANSWERS - 1]
    return {"answer": answer, **meta_json(s)}


# ---------------- keep it or cut it (the user's own call; nothing is done) ----------------
class Choice(BaseModel):
    subscription: int
    choice: str | None  # keep | cut | unsure, or None to clear


@app.post("/api/choice")
def choose(request: Request, body: Choice):
    s: Session = request.state.session
    if not 0 <= body.subscription < len(subscriptions(audited(s))):
        raise HTTPException(400, "Unknown subscription.")
    if body.choice is None:
        s.choices.pop(body.subscription, None)
    elif body.choice in CHOICES:
        s.choices[body.subscription] = body.choice
    else:
        raise HTTPException(400, f"Choose one of: {', '.join(CHOICES)}.")
    return {"choices": s.choices}


# ---------------- 4. cancellation, with approval ----------------
class Pick(BaseModel):
    subscription: int


@app.post("/api/cancel/propose")
async def propose(request: Request, body: Pick):
    s: Session = request.state.session
    subs = subscriptions(audited(s))
    if not 0 <= body.subscription < len(subs):
        raise HTTPException(400, "Unknown subscription.")
    usage = TokenUsage()
    s.pending = await asyncio.to_thread(actions.propose_cancellation, subs[body.subscription], usage,
                                        s.audit.transactions)
    s.cancellation = s.rejected = None
    s.tokens["Last cancellation"] = usage
    return {"pending": pending_json(s), **meta_json(s)}


def take_pending(s: Session) -> actions.PendingAction:
    if s.pending is None:
        raise HTTPException(409, "Nothing is waiting for approval.")
    pending, s.pending = s.pending, None
    return pending


@app.post("/api/cancel/approve")
async def approve(request: Request):
    s: Session = request.state.session
    pending = take_pending(s)
    s.cancellation = await asyncio.to_thread(actions.approve, pending, s.tokens["Last cancellation"], s.decisions)
    return {"cancellation": cancellation_json(s), **meta_json(s)}


@app.post("/api/cancel/reject")
def reject(request: Request):
    s: Session = request.state.session
    pending = take_pending(s)
    actions.reject(pending, s.decisions)
    s.rejected = pending.subscription.merchant
    return {"rejected": s.rejected, **meta_json(s)}


@app.post("/api/cancel/email")
async def email(request: Request):
    s: Session = request.state.session
    if s.cancellation is None:
        raise HTTPException(409, "Approve a cancellation first.")
    if not s.cancellation.email_can_help:
        raise HTTPException(400, f"No email needed: you cancel it with {s.cancellation.guide.platform} yourself.")
    usage = s.tokens.setdefault("Last cancellation", TokenUsage())
    s.cancellation = await asyncio.to_thread(actions.draft_email, s.cancellation, usage, s.decisions)
    return {"cancellation": cancellation_json(s), **meta_json(s)}


# ---------------- 5. the normalized data ----------------
@app.get("/api/transactions")
def transactions(request: Request):
    s: Session = request.state.session
    return table_json(audited(s).transactions.drop(columns="merchant_confidence"))
