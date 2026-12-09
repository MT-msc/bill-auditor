import sqlite3

import pandas as pd
import pytest
from conftest import truth_frame

from app.charts import ChartSpec, render_chart
from app.db import SessionDB
from app.llm import TokenUsage
from app.sql_agent import SQLGuardError, ask, guard_sql


@pytest.fixture(scope="module")
def db():
    return SessionDB(truth_frame("statement_a").rename(columns={"raw": "raw_description"}))


# ---------- read-only guard ----------
@pytest.mark.parametrize("sql", [
    "SELECT * FROM transactions",
    "SELECT merchant FROM transactions UNION SELECT category FROM transactions",
    "WITH m AS (SELECT merchant, amount FROM transactions) SELECT merchant, SUM(amount) FROM m GROUP BY 1",
])
def test_guard_allows_selects_and_adds_limit(sql):
    assert guard_sql(sql).endswith("LIMIT 200")


def test_guard_keeps_an_existing_limit():
    assert guard_sql("SELECT * FROM transactions LIMIT 5").endswith("LIMIT 5")


@pytest.mark.parametrize("sql", [
    "DELETE FROM transactions",
    "DROP TABLE transactions",
    "UPDATE transactions SET amount = 0",
    "INSERT INTO transactions (id, date, amount) VALUES (999, '2026-01-01', 1)",
    "SELECT 1; DROP TABLE transactions",
    "PRAGMA table_info(transactions)",
    "ATTACH DATABASE 'x.db' AS x",
    "SELECT * FROM sqlite_master",
    "this is not sql",
])
def test_guard_rejects_anything_else(sql):
    with pytest.raises(SQLGuardError):
        guard_sql(sql)


def test_connection_is_read_only_even_without_the_guard(db):
    with pytest.raises(sqlite3.OperationalError, match="readonly"):
        db.reader.execute("DELETE FROM transactions")
    assert db.query("SELECT COUNT(*) AS n FROM transactions").n[0] == 301


def test_sessions_do_not_share_data(db):
    other = SessionDB(pd.DataFrame({"id": [1], "date": ["2026-01-01"], "raw_description": ["X"],
                                    "merchant": ["X"], "amount": [-1.0], "category": ["Other"]}))
    assert other.query("SELECT COUNT(*) AS n FROM transactions").n[0] == 1
    assert db.query("SELECT COUNT(*) AS n FROM transactions").n[0] == 301


# ---------- charts ----------
MONTHLY = pd.DataFrame({"month": ["2026-06", "2026-07", "2026-08"], "spent": [-10.0, -20.0, -5.5]})


@pytest.mark.parametrize("kind", ["bar", "line", "pie"])
def test_chart_uses_the_real_data(kind):
    chart = render_chart(MONTHLY, ChartSpec(type=kind, x="month", y="spent", title="t"))
    assert chart is not None
    assert chart.data["y"].tolist() == [10.0, 20.0, 5.5]  # spending shown as positive


def test_chart_with_wrong_columns_or_one_row_is_skipped():
    assert render_chart(MONTHLY, ChartSpec(type="bar", x="month", y="nope", title="t")) is None
    assert render_chart(MONTHLY.head(1), ChartSpec(type="bar", x="month", y="spent", title="t")) is None
    assert render_chart(MONTHLY, None) is None


# ---------- end to end with the LLM ----------
@pytest.mark.llm
def test_grader_question_food_delivery_by_month(db):
    df = truth_frame("statement_a")
    fd = df[(df.category == "Food Delivery") & (df.amount < 0)]
    expected = sorted((-fd.groupby(fd.date.str[:7]).amount.sum()).round(2).tolist())
    r = ask("How much did I spend on food delivery each month?", db, TokenUsage())
    numeric = r.table.select_dtypes("number").abs().round(2)
    assert sorted(numeric.iloc[:, -1].tolist()) == pytest.approx(expected)
    assert r.chart is not None and r.sql.upper().startswith("SELECT")


def test_data_with_one_account_gets_default_account_columns(db):
    assert db.query("SELECT DISTINCT account, internal_transfer FROM transactions").values.tolist() == [["", 0]]
