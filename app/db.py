"""Per-session, in-memory SQLite. Nothing touches disk; the data disappears with the session.

The app writes the table once through a private connection. The SQL agent only ever
gets a second connection opened read-only (mode=ro), so even a query that slipped past
the SQL guard could not change anything.
"""

import sqlite3
import uuid

import pandas as pd

SCHEMA = """CREATE TABLE transactions (
    id INTEGER PRIMARY KEY,
    date TEXT NOT NULL,        -- YYYY-MM-DD
    raw_description TEXT,      -- as printed by the bank (account numbers masked)
    merchant TEXT,             -- canonical merchant, e.g. 'Netflix'
    amount REAL NOT NULL,      -- negative = money out, positive = money in
    category TEXT,
    account TEXT,              -- which uploaded account or card, e.g. 'Demo Bank ****1234'
    internal_transfer INTEGER  -- 1 = money moved between the user's own uploaded accounts
)"""
COLUMNS = ["id", "date", "raw_description", "merchant", "amount", "category", "account", "internal_transfer"]
DEFAULTS = {"account": "", "internal_transfer": 0}  # for data that has only one account


class SessionDB:
    def __init__(self, transactions: pd.DataFrame):
        # The memdb VFS gives a named in-memory database that two connections can share.
        name = f"/bills_{uuid.uuid4().hex}"
        self._writer = sqlite3.connect(f"file:{name}?vfs=memdb", uri=True, check_same_thread=False)
        self._writer.execute(SCHEMA)
        transactions = transactions.assign(**{c: v for c, v in DEFAULTS.items() if c not in transactions})
        transactions = transactions.assign(internal_transfer=transactions.internal_transfer.astype(int))
        rows = transactions[COLUMNS].astype(object).itertuples(index=False, name=None)
        self._writer.executemany(f"INSERT INTO transactions VALUES ({','.join('?' * len(COLUMNS))})", rows)
        self._writer.commit()
        self.reader = sqlite3.connect(f"file:{name}?vfs=memdb&mode=ro", uri=True, check_same_thread=False)

    def query(self, sql: str) -> pd.DataFrame:
        return pd.read_sql_query(sql, self.reader)

    def merchants(self) -> list[str]:
        return [r[0] for r in self.reader.execute("SELECT DISTINCT merchant FROM transactions ORDER BY 1")]

    def categories(self) -> list[str]:
        return [r[0] for r in self.reader.execute("SELECT DISTINCT category FROM transactions ORDER BY 1")]

    def accounts(self) -> list[str]:
        return [r[0] for r in self.reader.execute("SELECT DISTINCT account FROM transactions ORDER BY 1")]

    def date_range(self) -> tuple[str, str]:
        return self.reader.execute("SELECT MIN(date), MAX(date) FROM transactions").fetchone()
