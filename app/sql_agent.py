"""Text2SQL agent: plain-English question -> read-only SQL -> result table, answer, chart.

The agent has one tool, run_sql. Each query is checked by a read-only guard (sqlglot)
and runs on a read-only connection. Errors go back to the model, which may fix the
query and retry up to 2 times. The SQL shown to the user is the query that actually
ran (taken from the run context), not what the model claims it ran.
"""

from dataclasses import dataclass, field

import altair as alt
import pandas as pd
import sqlglot
from agents import RunContextWrapper, function_tool
from pydantic import BaseModel, Field
from sqlglot import exp

from app.charts import ChartSpec, render_chart
from app.db import SCHEMA, SessionDB
from app.llm import TokenUsage, make_agent, run

MAX_ATTEMPTS = 3        # first try + 2 retries
ROW_LIMIT = 200         # added to queries without a LIMIT
ROWS_SHOWN_TO_MODEL = 30
FORBIDDEN = (exp.Insert, exp.Update, exp.Delete, exp.Drop, exp.Create, exp.Alter,
             exp.Command, exp.Pragma, exp.Attach)


class SQLGuardError(ValueError):
    pass


def guard_sql(sql: str) -> str:
    """Allow exactly one SELECT on the transactions table; add a LIMIT if missing."""
    try:
        statements = [s for s in sqlglot.parse(sql, read="sqlite") if s is not None]
    except sqlglot.errors.ParseError as e:
        raise SQLGuardError(f"Could not parse the SQL: {e}") from e
    if len(statements) != 1:
        raise SQLGuardError("Send exactly one SQL statement.")
    tree = statements[0]
    if not isinstance(tree, exp.Query) or any(isinstance(n, FORBIDDEN) for n in tree.walk()):
        raise SQLGuardError("Only read-only SELECT queries are allowed.")
    ctes = {c.alias for c in tree.find_all(exp.CTE)}
    tables = {t.name for t in tree.find_all(exp.Table)} - ctes
    if not tables <= {"transactions"}:
        raise SQLGuardError(f"Only the transactions table can be queried, not {sorted(tables)}.")
    if not tree.args.get("limit"):
        tree = tree.limit(ROW_LIMIT)
    return tree.sql(dialect="sqlite")


@dataclass
class SQLContext:
    db: SessionDB
    attempts: int = 0
    sql: str | None = None                 # the last query that ran successfully
    result: pd.DataFrame | None = None
    errors: list[str] = field(default_factory=list)


@function_tool
def run_sql(ctx: RunContextWrapper[SQLContext], sql: str) -> str:
    """Run one read-only SQLite SELECT query on the transactions table and return the rows as CSV."""
    c = ctx.context
    if c.attempts >= MAX_ATTEMPTS:
        return "No attempts left. Tell the user you could not answer the question."
    c.attempts += 1
    try:
        safe = guard_sql(sql)
        df = c.db.query(safe)
    except Exception as e:  # guard rejection or SQLite error: let the model fix it
        c.errors.append(f"{sql}\n-> {e}")
        return (f"ERROR: {e}\nFix the query and call run_sql again "
                f"({MAX_ATTEMPTS - c.attempts} attempts left).")
    c.sql, c.result = safe, df
    shown = df.head(ROWS_SHOWN_TO_MODEL).to_csv(index=False)
    more = f"\n(showing {ROWS_SHOWN_TO_MODEL} of {len(df)} rows)" if len(df) > ROWS_SHOWN_TO_MODEL else ""
    return f"{len(df)} rows:\n{shown}{more}"


class SQLAnswer(BaseModel):
    answer: str = Field(description="1-3 sentence plain-English answer, using numbers from the query result")
    chart: ChartSpec | None = Field(description="Chart of the result, or null for a single number")


EXAMPLES = """\
Q: How much did I spend on groceries last month?
SQL: SELECT -SUM(amount) AS spent FROM transactions WHERE category = 'Groceries' AND amount < 0
     AND strftime('%Y-%m', date) = (SELECT strftime('%Y-%m', MAX(date)) FROM transactions)
Q: What are my top 5 merchants by spending?
SQL: SELECT merchant, -SUM(amount) AS spent FROM transactions WHERE amount < 0 AND internal_transfer = 0
     GROUP BY merchant ORDER BY spent DESC LIMIT 5
Q: How much did I spend on each card?
SQL: SELECT account, -SUM(amount) AS spent FROM transactions WHERE amount < 0 AND internal_transfer = 0
     GROUP BY account ORDER BY spent DESC
Q: How has my coffee spending changed month to month?
SQL: SELECT strftime('%Y-%m', date) AS month, -SUM(amount) AS spent FROM transactions
     WHERE category = 'Coffee' AND amount < 0 GROUP BY month ORDER BY month
Q: How much have I paid Spotify in total?
SQL: SELECT -SUM(amount) AS spent, COUNT(*) AS charges FROM transactions
     WHERE merchant = 'Spotify' AND amount < 0"""


def instructions(ctx: RunContextWrapper[SQLContext], agent) -> str:
    """Dynamic instructions: built per question from this user's own data."""
    db = ctx.context.db
    first, last = db.date_range()
    accounts = [a for a in db.accounts() if a]
    accounts_line = (f"Accounts / cards (use these exact names): {', '.join(accounts)}\n"
                     if len(accounts) > 1 else "")
    return f"""You answer questions about the user's bank statement by writing SQLite queries.
Always call run_sql to get the numbers; never make numbers up.

Table:
{SCHEMA}

The data covers {first} to {last}. "Last month" means the latest month in the data.
Spending rows have amount < 0; report spending as a positive number (use -SUM(amount)).
Use these exact merchant names (match the user's wording to the closest one):
{", ".join(db.merchants())}
Categories: {", ".join(db.categories())}
{accounts_line}internal_transfer = 1 marks money moved between the user's own uploaded accounts (e.g. paying
a credit card from checking). Leave these rows out of spending and income totals
(AND internal_transfer = 0) unless the user asks about transfers or card payments.

Examples:
{EXAMPLES}

After the query works, answer in 1-3 sentences with numbers from the result, rounded to cents.
Chart: for results with several rows, return a chart spec using the result's column names.
Use a bar chart by default, including totals per month or per category. Use a line chart
only when the user asks about a trend, and a pie chart only when they ask for shares or
percentages of a total. Use null for a single-number answer."""


SQL_AGENT = make_agent("Spending analyst", instructions, output_type=SQLAnswer,
                       tools=[run_sql], tool_choice="required")


@dataclass
class QuestionResult:
    question: str
    answer: str
    sql: str | None
    table: pd.DataFrame | None
    chart: alt.Chart | None
    attempts: int
    errors: list[str]


def ask(question: str, db: SessionDB, usage: TokenUsage) -> QuestionResult:
    ctx = SQLContext(db)
    out: SQLAnswer = run(SQL_AGENT, question, usage, step="question: text2sql",
                         context=ctx, max_turns=MAX_ATTEMPTS + 2).final_output
    if ctx.result is None:
        answer = "Sorry, I couldn't answer that from your statement. Try rephrasing the question."
        return QuestionResult(question, answer, None, None, None, ctx.attempts, ctx.errors)
    return QuestionResult(question, out.answer, ctx.sql, ctx.result,
                          render_chart(ctx.result, out.chart), ctx.attempts, ctx.errors)
