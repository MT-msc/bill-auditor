# 💸 Subscription & Bill Auditor

An agent that audits your bank statements (the PDFs you download from your bank, or a CSV)
for **money leaks**: recurring subscriptions,
price increases, duplicate charges, and free trials that quietly turned into paid plans.
You can then ask questions about your spending in plain English (it writes and runs SQL,
then charts the result), and find out where to cancel a subscription (with Apple, Google
Play, PayPal, Microsoft, Amazon, or the company itself).

You approve two things before the agent acts: **what is sent to the model** (you see the exact
text, with your name and address hidden, and the estimated cost) and **each cancellation**
before anything is drafted.

**Live app:** https://REPLACE.run.app

No account and no real bank data are needed: the app ships with fake statements from three
made-up banks, each as 6 monthly PDF statements (each bank with its own PDF layout) and as
one CSV (each with a different column layout).

**Using your own statements:** download the PDF statements from your banks' and card
issuers' websites (3 or more months, so recurring charges show up more than once) and upload
them all at once, for every card and bank account: you don't need to remember which card
pays for what. Each statement is labelled with its account (e.g. `Demo Card ****4417`),
and paying a card from your checking account is recognised and not counted as spending twice.
Scanned or password-protected PDFs are refused with a message. Keep real statements in
`private/`, which git and Docker ignore.

## Four tasks to try

Reading 6 PDFs takes ~10–15 seconds; every other task takes under ~10 seconds (the first page
load can take ~15 s while Cloud Run starts).

### 1. Find the money leaks in a statement
1. Open the app. Under **1 Grab some statements**, the **Lakeside Demo Bank** sheet
   (*6 monthly PDFs*, Statement A) is already circled on the pile. Click another sheet to
   pick it, or drag it into the tray.
2. Click **See what gets sent →**. Nothing has been sent yet. Step **2 Before anything gets
   sent** lists *6 PDF files, about 313 transactions, 8 AI calls* and the *rough cost ($0.06)*,
   a **Blacked out** list already holding the (fake) name and address on the statements (each
   shown as a black bar, so it is safe on a shared screen; click **show** to check one), and
   one **What the AI will read** box per PDF, where those lines are blacked out (the model gets
   `[hidden]`). To hide more, type a word in **+ black out another word**, or select text in a
   statement and click **🖍 Black it out**.
3. **Press and hold** the **Hold to approve** stamp for about a second (keyboard: Tab to it
   and hold Space). The **Auditing** printout prints each step as the PDFs are read and checked
   against their balances; **How I read your statements** (bottom of **The leaks** tab) shows
   every statement's period, opening and closing balance, and **✓ adds up**.

**You should see** (tab **The leaks**): a sticky note with the short version, *6* recurring
charges costing *$97.94* a month, and a **Money leaks** list, each amount circled in red pen
with a note in the margin:
- **price increase · Netflix**: $15.49 -> $17.99 from 2026-09-05
- **price increase · Spotify**: $11.99 -> $12.99 from 2026-10-12
- **trial → paid · Headspace**: $0.00 trial, then $12.99 monthly
- **duplicate charge · IronWorks Fitness**: $39.99 charged on 2026-08-01 and again on 2026-08-02

Under **Keep it or cut it?** there is one card per subscription: Netflix, Spotify, IronWorks
Fitness, Headspace and two separate Apple charges ($2.99 and $10.99, marked *name unclear?*
because `APPLE.COM/BILL` doesn't say which Apple product it is). Click **Cut** on a card and
the **If you cut these** receipt adds up what you would save a year (also counted in lattes,
burritos, movie tickets or pizzas). Statements B and C work the same way with different
layouts, and the CSV versions give the same results.

### 2. Ask a question about your spending
1. After task 1, open the **Ask me** tab.
2. Click the sticky note **How much did I spend on food delivery each month?**
   (or type it and click **Ask**).

**You should see:** a one-sentence answer with six monthly totals (2026-06 to 2026-11,
from $181.93 in June to $435.27 in November), a pencil-sketched **bar chart** of those totals,
and **The query I ran** (click to open) with the exact read-only `SELECT` that produced them.

### 3. Find where to cancel a subscription, with approval
1. After task 1, click **Cut** on the **Netflix** card, then **Cancel it →** on the savings
   receipt (or open the **Cancel something** tab).
2. In **Your cut list**, click **Where do I cancel this?** next to Netflix (any subscription
   can also be picked under **Or pick any subscription**).
3. An **Okay to look this up?** slip shows the action the agent wants to take
   (`draft_cancellation` with `{"merchant":"Netflix"}`) and where it will tell you to cancel:
   billed as `NETFLIX.COM` → **The company itself**. Press and hold **Hold to approve**.

**You should see:** an *Approved* stamp, *Where to cancel Netflix: The company itself* and the
steps. An email is optional: click **Draft a cancellation email (optional)** to get one
(subject + body with `[Your name]`-style placeholders) to copy and send yourself. Nothing is
sent anywhere. Now pick one of the **Apple** charges: it is billed as `APPLE.COM/BILL`, so the
answer is **Apple**, with the steps for iPhone, Mac and the web and a link to Apple's official
help page (with the date it was checked). There is no email button (*"No email needed: you
cancel it with Apple yourself"*), because the app's company can't cancel an Apple subscription.
Try again with **No thanks**: a red *Rejected* stamp and *"Nothing was prepared for …"*. Every
decision, including the upload approval and any email you asked for, appears in the **Paper
trail** at the bottom of the tab. (Keep / Cut / Not sure are only your own notes: they never
make the agent do anything.)

### 4. Several cards and accounts at once
1. Pick the **One person, 3 accounts** sheet (*checking + 2 cards · 18 PDFs*, Statement D),
   click **See what gets sent →** (18 files, rough cost $0.05), then hold **Hold to approve**
   (~10–15 s).

**You should see**, under the title: *"3 accounts, read together · 11 payments between your
own accounts … not counted as spending"*, and in **Money leaks**:
- **paid on 2 accounts · Dropbox**: $11.99 monthly on both Northwind Demo Card ****4417
  and Summit Test Bank ****8820
- duplicate charge · Brightline Electronics, price increases for Paramount+ and PeakFit Gym,
  Duolingo trial → paid

Each subscription card names its account. Hulu appears once, on Summit ****8820, although it
moved there from the Northwind card in September. In **Ask me**, try *"How much did I spend on
each of my cards and accounts?"*.

## Course concepts and where they live

| Concept | File |
|---|---|
| Text2SQL | [`app/sql_agent.py`](app/sql_agent.py) (read-only database in [`app/db.py`](app/db.py)) |
| Named entity matching | [`app/merchants.py`](app/merchants.py) |
| Generating charts | [`app/charts.py`](app/charts.py) |
| Human-in-the-loop approval | [`app/prepare.py`](app/prepare.py) (approve what is sent and the cost), [`app/actions.py`](app/actions.py) + [`app/where_to_cancel.py`](app/where_to_cancel.py) (approve each cancellation) |
| Offline eval suite (gold dataset + deterministic checks) | [`evals/run_eval.py`](evals/run_eval.py) |

## How it works

```
files ─► prepare.py: text read here (no LLM), name + address hidden, cost estimated
         ✋ you approve the exact text and the cost
PDFs ─► pdf_ingest.py ─┐
        LLM copies rows; code checks them against the PDF text and its balances
CSV ──► ingest.py ─────┴──► merchants.py ──► detect.py ──► audit.py (summary)
        LLM maps       cleanup + LLM     rules only,     LLM explains findings;
        columns,       groups variants   no LLM;         code rejects any number
        code checks    into merchants    evidence ids    not in the findings
            │
            └─► in-memory SQLite (one per session) ◄── sql_agent.py (read-only) ──► charts.py
                                                         actions.py: draft_cancellation
                                                         pauses for Approve / Reject;
                                                         where_to_cancel.py picks the platform
```

- **`app/prepare.py`**: before any LLM call, the files are read on the server and the app shows
  exactly what the model will get: for a PDF the whole statement text, for a CSV the header and
  first 5 rows. The name and address block on page 1 (a `CITY, ST 12345` line and the lines above
  it, left column) is found automatically and replaced with `[hidden]`; you can edit the list.
  It also estimates the model calls, tokens, cost and time from token counts measured on the
  sample statements (within ~5% on cost in the eval). The audit then sends exactly the approved
  text: the PDFs are not read again.

- **`app/pdf_ingest.py`**: text is extracted from each PDF on the server (pdfplumber, columns
  kept lined up) and account numbers are masked. The LLM copies out the period, the opening and
  closing balance and every transaction (structured output; statements read in parallel). Code
  then checks every date is inside the period, every amount and description is printed in the
  PDF on the same line, and opening balance + transactions = closing balance (on a card, most
  rows must also be spending: a card paid in full adds up even with every sign reversed). Before
  checking, code fixes what the print proves: a description with a small copying slip is snapped
  to the printed text, a balance's printed minus sign is kept, and on a card the signs are set
  from the printed minus/CR when the balances prove it, and a year guessed wrong on a statement
  that spans New Year is corrected. One retry with the errors (naming the rows to look at, and
  quoting the printed text) if a check still fails. After that, the numbers must be proven: a
  statement whose numbers still don't check out is left out, and the audit goes on with the
  others and says at the top which one was left out and why (an error only if none can be
  read). Wording that isn't exactly as printed doesn't make the numbers wrong, so that
  statement is used, with a note. Statements are combined, oldest first; one uploaded twice is used once.
  Each statement is labelled with its account (issuer + last 4 digits). Money that leaves one
  uploaded bank account and arrives in another account within 5 days (paying a card from
  checking) is marked `internal_transfer`, so it is not counted as spending.
- **`app/ingest.py`**: the LLM sees only the header and first 5 rows (account numbers masked)
  and returns a column mapping (structured output). Code checks that dates parse, amounts are
  numbers and the sign is right (with a balance column it must reconcile exactly). One retry
  with the error message if a check fails.
- **`app/merchants.py`**: deterministic cleanup (`SQ *`, `TST*`, `PAYPAL *`, store numbers,
  phone numbers, order codes), then the LLM groups what's left into canonical merchants with a
  category and a confidence. Low confidence is flagged in the UI.
- **`app/detect.py`**: deterministic rules (no LLM). With several accounts it ignores internal
  transfers, keeps a subscription that moved between cards as one subscription, and flags the
  same subscription charged on two accounts at the same time (**paid on 2 accounts**). A
  routine purchase (the same fare or coffee on many days) is never called a duplicate. Each
  finding says which account it is on and lists the transaction ids
  that prove it.
- **`app/sql_agent.py`**: one tool, `run_sql`. Every query passes a sqlglot guard (one SELECT
  on `transactions`, LIMIT added) and runs on a read-only connection. Errors go back to the
  model for up to 2 retries.
- **`app/actions.py`**: the `draft_cancellation` tool uses the OpenAI Agents SDK's built-in
  `needs_approval=True`, so the run pauses before the tool runs until you approve it.
  **`app/where_to_cancel.py`** decides where you cancel from how the latest charge is billed
  (`APPLE.COM/BILL` → Apple, `GOOGLE *` → Google Play, `PAYPAL *` → PayPal, `MSFT *` →
  Microsoft, `AMZN DIGITAL` / `PRIME VIDEO` → Amazon, `SQ *` / `TST*` card readers or anything
  else → the business itself). This is rules in code, not the LLM; the steps and official
  links were checked on 2026-12-08. The LLM writes the short explanation. An email to the
  business is optional: it is drafted only when you click the button, which appears only
  when you cancel with the business itself.

- **`app/server.py` + `app/web/`**: the web app, FastAPI plus one hand-written HTML/CSS/JavaScript
  page (no build step). Each browser gets an HttpOnly session cookie; its upload, audit, SQLite
  database and decision log live in this server's memory only and are dropped after 2 idle
  hours. Both approvals are enforced on the server, not only in the page: `/api/audit` runs
  only with the hidden-word list the user last saw (anything else returns the updated preview
  instead), and a cancellation is prepared only after `/api/cancel/approve`. The audit streams
  its progress to the page (server-sent events). Charts are Altair charts built on the server
  from the query result and drawn in the page from their Vega-Lite spec.

Built with the OpenAI Agents SDK, `gpt-5.4-mini`, FastAPI, pdfplumber, SQLite, sqlglot, Altair
and Vega-Lite.

## Privacy

- Your data is kept **in memory for your browser session only**: an in-memory SQLite database
  per session. Nothing is written to disk or kept between sessions.
- **Nothing is sent to the model until you approve it** on the review screen, which shows
  the exact text. Card and account numbers (8+ digits) are always masked (`****1234`), and
  the name and address on the statement are hidden (`[hidden]`); you can hide more words.
- For a CSV the model sees only the header and first 5 rows; for a PDF it sees the approved
  statement text. After that it sees only the merchant descriptions, the findings, and the
  query results it asked for. Calls are made with `store=False`, and agent tracing is
  turned off.
- The name and address are found by a rule (the address block anywhere on page 1, at the top
  or on the payment coupon: city/ZIP line, street line with a house number, name), so check
  the preview. If none is found, the review screen says so and asks you to add them by hand.
- Logs contain token counts only, never transaction data. Nothing is ever emailed or sent.

## Evaluation

```bash
python evals/run_eval.py --k 3      # ~1 min, about $0.35; writes evals/results.json (--no-pdf: ~20 s, a few cents)
```

The gold data is in `data/samples/*.truth.json` (true merchant and category for every row,
plus the planted issues with their transaction ids), `data/samples/pdf/manifest.json` (true
period and balances of the 18 sample PDFs) and 16 Text2SQL questions whose answers are
computed with pandas. Latest results (`gpt-5.4-mini`):

| Check | Result |
|---|---|
| CSV normalization (3 layouts) | 3/3 exact |
| PDF reading (36 monthly PDFs, 6 layouts incl. 2 credit cards) | 36/36 exact rows, periods, balances and accounts; all reconcile; 0 retries |
| Card payments between own accounts (statement D) | 22/22 rows matched, 0 false matches |
| Detection from the PDFs (incl. paid on 2 accounts) | 1.00 / 1.00 |
| Merchant grouping accuracy | 0.92–1.00 per statement |
| Detection precision / recall (subscriptions, price increases, duplicates, trials) | 1.00 / 1.00 |
| Text2SQL, 16 questions × 3 runs (+ 3 questions on statement D's accounts, 1 run) | pass@1 = 1.00, pass^3 = 1.00 (D: 3/3) |
| Approval flow pauses before acting; right platform; no email until asked, and offered only when cancelling with the business | 2/2 |
| Cost estimate shown before approval vs actual (7 audits) | within −0.5% to +6.1%; model calls 7/7 exact |
| Name and address hidden in every PDF sent | 36/36 |

Average tokens per task: audit from a CSV ~3.5k in / 0.75k out; audit from 6 PDFs ~16k in /
9.3k out; audit from 18 PDFs of 3 accounts (~12 rows each) ~24.5k in / 7.6k out; question ~2.1k in / 0.1k out;
approval ~0.6k in / 0.1k out (+ ~0.2k in / 0.1k out for the optional email).

## Run it locally

```bash
python3.12 -m venv .venv && source .venv/bin/activate
pip install -r requirements-dev.txt
cp -n .env.example .env            # -n: never overwrites an existing .env; then put your OpenAI key in it (never commit it)
uvicorn app.server:app --reload   # http://localhost:8000
pytest                             # 296 tests; the 14 LLM tests are skipped without a key
python scripts/make_sample_data.py # regenerate the sample statements + truth files
python scripts/make_sample_pdfs.py # then turn them into the monthly sample PDFs
```

Or with Docker, exactly as on Cloud Run:

```bash
docker build -t bill-auditor .
docker run --rm -p 8080:8080 --env-file .env bill-auditor   # http://localhost:8080
```

## Deploy to Cloud Run (continuous deployment from GitHub)

The OpenAI key lives in **Secret Manager** and is never committed or baked into the image.

1. **Enable APIs and store the key** (Cloud Shell or a terminal with `gcloud`):
   ```bash
   gcloud services enable run.googleapis.com cloudbuild.googleapis.com \
       artifactregistry.googleapis.com secretmanager.googleapis.com
   printf '%s' 'sk-...your key...' | gcloud secrets create openai-api-key --data-file=-
   PROJECT_NUMBER=$(gcloud projects describe $(gcloud config get-value project) --format='value(projectNumber)')
   gcloud secrets add-iam-policy-binding openai-api-key \
       --member="serviceAccount:${PROJECT_NUMBER}-compute@developer.gserviceaccount.com" \
       --role="roles/secretmanager.secretAccessor"
   ```
2. In the Cloud Console go to **Cloud Run → Deploy container → Service**, choose
   **Continuously deploy from a repository**, click **Set up with Cloud Build**, connect
   GitHub and pick this repository, branch `^main$`, build type **Dockerfile**
   (`/Dockerfile`).
3. Service settings:
   - **Authentication:** Allow unauthenticated invocations (graders have no account).
   - **Container port:** 8080. **Memory:** 1 GiB. **Request timeout:** 300 s (the default;
     the longest request, an audit of 18 PDFs, streams its progress for ~15 s).
   - **Session affinity:** on (each browser session's data lives in one instance's memory).
   - **Variables & Secrets:** add the secret `openai-api-key` (version `latest`) exposed as
     environment variable `OPENAI_API_KEY`. Optional: `OPENAI_MODEL=gpt-5.4-mini`.
4. Click **Create**. Every push to `main` now rebuilds and redeploys automatically.
   Put the service URL in this README and in `submission.json`.

## Repository layout

```
app/            the agent (one file per concept, see table above) + the web app: server.py
                (FastAPI) and web/ (index.html, style.css, app.js);
                prepare.py = the review step, where_to_cancel.py = billing platforms
data/samples/   3 fake statements (CSV) + ground-truth files, statement D (3 accounts, truth only);
                pdf/ has them as 36 monthly PDFs + manifest.json
scripts/        make_sample_data.py and make_sample_pdfs.py, the generators for the sample data
evals/          run_eval.py (offline eval suite) + results.json
tests/          pytest unit tests (deterministic + LLM tests marked `llm`)
docs/           NOTES_FOR_DESIGN.md (measurements used for the design doc)
DESIGN.md       design doc
```
