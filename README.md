# 💸 Subscription & Bill Auditor

An agent that reads your bank and card statements (the PDFs you download from your bank, or a
CSV) and finds the **money leaks**: subscriptions, price increases, duplicate charges, and free
trials that quietly turned into paid plans. You can then ask questions about your spending in
plain English (it writes and runs a read-only SQL query, then charts the result), and find out
where to cancel a subscription (Apple, Google Play, PayPal, Microsoft, Amazon, or the company
itself).

You approve two things before the agent acts: **what is sent to the model** (you see the exact
text, with the name and address blacked out, and the estimated cost) and **each cancellation**
(the agent pauses before it uses its tool). Nothing is ever emailed or sent anywhere.

**Live app:** https://bill-auditor-git-638434810531.europe-west1.run.app

No account or real bank data is needed: the app comes with fake statements from made-up banks.

## Three tasks to try

The first page load can take ~15 s while Cloud Run starts. Reading 6 PDFs takes ~10–15 s;
every other step takes under ~10 s.

### 1. Find the money leaks in a statement
1. Open the app. Under **1 Grab some statements**, the **Lakeside Demo Bank** sheet
   (6 monthly PDFs) is already picked.
2. Click **See what gets sent →**. Nothing has been sent yet: step **2 Before anything gets
   sent** shows *6 PDF files, about 313 transactions, 8 AI calls* and the rough cost (*$0.06*),
   the statements' (fake) name and address as black bars under **Blacked out**, and one
   **What the AI will read** box per PDF.
3. Press and hold the **Hold to approve** stamp for about a second (keyboard: Tab to it and
   hold Space).

**You should see:** the **Auditing** printout, then the **The leaks** tab: *6* recurring
charges costing *$97.94* a month, and four **Money leaks**, each amount circled in red:
- **price increase · Netflix**: $15.49 -> $17.99 from 2026-09-05
- **price increase · Spotify**: $11.99 -> $12.99 from 2026-10-12
- **trial → paid · Headspace**: $0.00 trial, then $12.99 monthly
- **duplicate charge · IronWorks Fitness**: $39.99 charged on 2026-08-01 and again on 2026-08-02

Below them, **Keep it or cut it?** has one card per subscription: these four plus two Apple
charges ($2.99 and $10.99).

### 2. Ask a question about your spending
1. After task 1, open the **Ask me** tab.
2. Click the sticky note **How much did I spend on food delivery each month?**

**You should see:** a one-sentence answer with six monthly totals (2026-06 to 2026-11, from
$181.93 in June to $435.27 in November), a pencil-style **bar chart** of those totals, and
**The query I ran** (click to open) with the read-only `SELECT` that produced them.

### 3. Find where to cancel a subscription, with your approval
1. After task 1, click **Cut** on the **Netflix** card, then **Cancel it →** on the
   **If you cut these** receipt.
2. In **Your cut list**, click **Where do I cancel this?** next to Netflix.
3. The **Okay to look this up?** slip shows the tool the agent wants to run
   (`draft_cancellation` for Netflix) and how Netflix is billed (`NETFLIX.COM`). Press and hold
   **Hold to approve**.

**You should see:** an *Approved* stamp, *Where to cancel Netflix: The company itself*, and the
steps. Nothing is sent; an email is drafted only if you click **Draft a cancellation email
(optional)**. Then try an **Apple** charge (pick it under **Or pick any subscription**): the
answer is **Apple**, because it is billed as `APPLE.COM/BILL`, with a link to Apple's help page
and no email option. **No thanks** on the slip gives a red *Rejected* stamp and prepares
nothing. Every decision is listed in the **Paper trail** at the bottom of the tab.

## Concepts and where they live

| Concept | File |
|---|---|
| Text2SQL | [`app/sql_agent.py`](app/sql_agent.py) (read-only database in [`app/db.py`](app/db.py)) |
| Named entity matching | [`app/merchants.py`](app/merchants.py) |
| Generating charts | [`app/charts.py`](app/charts.py) |
| Human-in-the-loop approval | [`app/prepare.py`](app/prepare.py) (approve what is sent and the cost), [`app/actions.py`](app/actions.py) + [`app/where_to_cancel.py`](app/where_to_cancel.py) (approve each cancellation) |
| Offline eval suite (gold dataset + deterministic checks) | [`evals/run_eval.py`](evals/run_eval.py) |

More detail (how it works, privacy, evaluation, running locally, deploying):
[`docs/DETAILS.md`](docs/DETAILS.md).
