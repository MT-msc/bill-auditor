"""Turn the three fake sample statements into monthly PDF statements, like the ones a bank
lets you download. Fake data only: every bank, person and account number is made up.

Run from the repo root:  python scripts/make_sample_pdfs.py   (after make_sample_data.py)

Each bank gets its own layout, so the PDF reader is tested on different styles:
  A  Lakeside Demo Bank          dates without a year (06/03), one signed Amount column + Balance
  B  Pinecone Test Credit Union  "Jun 03" dates, Withdrawals / Deposits columns + Balance
  C  Harbor Sample Savings       DD/MM/YYYY dates, Paid out / Paid in columns + Balance, and a
                                 "BALANCE BROUGHT FORWARD" row that is not a transaction

Statements run over 2 pages, repeat the table header on page 2, and print a full (fake)
account number that the reader must mask.

Statement D is one person with three accounts, 6 monthly statements each:
  checking   Maple Demo Bank       deposits and withdrawals in separate SECTIONS, all amounts
                                   printed positive (the sign comes from the section heading)
  northwind  Northwind Demo Card   credit card: card summary with distractor numbers (minimum
                                   payment, credit limit), PAYMENTS / PURCHASE / FEES / INTEREST
                                   sections with "TOTAL ..." lines, periods 16th-15th, 2-digit years
  summit     Summit Test Bank      credit card: transaction AND posting date, credits marked "CR",
                                   rows belong to the statement by posting date

Writes data/samples/pdf/statement_<x>_<YYYY-MM>.pdf (6 per bank, Jun-Nov 2026),
statement_d_<account>_<YYYY-MM>.pdf (closing month), and data/samples/pdf/manifest.json: the
true account, period, balances and truth row ids of every file, used by the tests and evals.
"""

import calendar
import json
from datetime import date, timedelta
from pathlib import Path

from fpdf import FPDF

SAMPLES = Path(__file__).resolve().parent.parent / "data" / "samples"
OUT_DIR = SAMPLES / "pdf"

HOLDER = ["ALEX SAMPLE", "100 EXAMPLE STREET APT 4", "SPRINGFIELD, ST 00000"]  # fictional


def money(x: float) -> str:
    return f"{x:,.2f}"


def long_date(d: date) -> str:
    return f"{calendar.month_name[d.month]} {d.day}, {d.year}"


BANKS = {
    "statement_a": {
        "bank": "Lakeside Demo Bank",
        "tagline": "Everyday Checking",
        "account": "Account number: 004517782301",
        "opening": 3842.17,
        "period": lambda s, e: f"Statement period: {long_date(s)} through {long_date(e)}",
        "summary": lambda s, e, o, c, ins, outs: [
            (f"Beginning balance on {long_date(s)}", f"${money(o)}"),
            ("Deposits and other additions", f"${money(ins)}"),
            ("Withdrawals and other subtractions", f"-${money(outs)}"),
            (f"Ending balance on {long_date(e)}", f"${money(c)}"),
        ],
        "columns": [("Date", 22, "L"), ("Description", 106, "L"), ("Amount", 30, "R"), ("Balance", 28, "R")],
        "row": lambda d, desc, amt, bal: [d.strftime("%m/%d"), desc,
                                          ("-" if amt < 0 else "") + money(abs(amt)), money(bal)],
        "opening_row": None,
    },
    "statement_b": {
        "bank": "Pinecone Test Credit Union",
        "tagline": "Share Draft Account",
        "account": "Member account 5566 7788 9900 1122",
        "opening": 5210.44,
        "period": lambda s, e: f"Statement period {s:%m/%d/%Y} - {e:%m/%d/%Y}",
        "summary": lambda s, e, o, c, ins, outs: [
            ("Previous balance", money(o)),
            ("Total withdrawals", money(outs)),
            ("Total deposits", money(ins)),
            ("New balance", money(c)),
        ],
        "columns": [("Date", 18, "L"), ("Description", 87, "L"), ("Withdrawals", 27, "R"),
                    ("Deposits", 27, "R"), ("Balance", 27, "R")],
        "row": lambda d, desc, amt, bal: [d.strftime("%b %d"), desc, money(-amt) if amt < 0 else "",
                                          money(amt) if amt > 0 else "", money(bal)],
        "opening_row": None,
    },
    "statement_c": {
        "bank": "Harbor Sample Savings",
        "tagline": "Current Account",
        "account": "Sort code 00-11-22   Account 33445566",
        "opening": None,  # taken from the CSV's running balance
        "period": lambda s, e: f"Statement for {s:%d/%m/%Y} to {e:%d/%m/%Y}",
        "summary": lambda s, e, o, c, ins, outs: [
            (f"Balance brought forward at {s:%d/%m/%Y}", money(o)),
            ("Total paid out", money(outs)),
            ("Total paid in", money(ins)),
            (f"Balance carried forward at {e:%d/%m/%Y}", money(c)),
        ],
        "columns": [("Date", 24, "L"), ("Details", 84, "L"), ("Paid out", 26, "R"),
                    ("Paid in", 26, "R"), ("Balance", 26, "R")],
        "row": lambda d, desc, amt, bal: [d.strftime("%d/%m/%Y"), desc, money(-amt) if amt < 0 else "",
                                          money(amt) if amt > 0 else "", money(bal)],
        "opening_row": lambda s, o: [s.strftime("%d/%m/%Y"), "BALANCE BROUGHT FORWARD", "", "", money(o)],
    },
}


class Statement(FPDF):
    def __init__(self, bank: dict, period_text: str):
        super().__init__(format="letter")
        self.bank, self.period_text = bank, period_text
        self.set_auto_page_break(auto=False)
        self.set_margins(15, 15, 15)

    def footer(self):
        self.set_y(-14)
        self.set_font("Helvetica", size=7)
        self.cell(0, 4, f"{self.bank['bank']} (fictional, for testing only)    Page {self.page_no()} of {{nb}}",
                  align="C")

    def table_header(self):
        self.set_font("Helvetica", "B", 9)
        self.set_fill_color(230, 230, 230)
        for title, width, align in self.bank["columns"]:
            self.cell(width, 6, title, align=align, fill=True)
        self.ln(6)
        self.set_font("Helvetica", size=9)

    def continued_header(self):
        self.set_font("Helvetica", "B", 10)
        self.cell(0, 6, f"{self.bank['bank']}  -  {self.period_text}  (continued)")
        self.ln(10)
        self.table_header()


def statement_pdf(bank: dict, start: date, end: date, opening: float, rows: list[dict]) -> tuple[bytes, float, int]:
    period_text = bank["period"](start, end)
    pdf = Statement(bank, period_text)
    pdf.add_page()

    pdf.set_font("Helvetica", "B", 16)
    pdf.cell(0, 8, bank["bank"])
    pdf.ln(8)
    pdf.set_font("Helvetica", size=10)
    pdf.cell(0, 5, bank["tagline"])
    pdf.ln(9)
    for line in HOLDER:
        pdf.cell(0, 5, line)
        pdf.ln(5)
    pdf.ln(4)
    pdf.cell(0, 5, bank["account"])
    pdf.ln(5)
    pdf.cell(0, 5, period_text)
    pdf.ln(9)

    money_in = sum(r["amount"] for r in rows if r["amount"] > 0)
    money_out = -sum(r["amount"] for r in rows if r["amount"] < 0)
    closing = round(opening + sum(r["amount"] for r in rows), 2)
    pdf.set_font("Helvetica", "B", 10)
    pdf.cell(0, 6, "Account summary")
    pdf.ln(7)
    pdf.set_font("Helvetica", size=10)
    for label, value in bank["summary"](start, end, opening, closing, money_in, money_out):
        pdf.cell(110, 5, label)
        pdf.cell(40, 5, value, align="R")
        pdf.ln(5)
    pdf.ln(6)

    pdf.set_font("Helvetica", "B", 10)
    pdf.cell(0, 6, "Transactions")
    pdf.ln(7)
    pdf.table_header()

    table = []
    if bank["opening_row"]:
        table.append(bank["opening_row"](start, opening))
    balance = opening
    for r in rows:
        balance = round(balance + r["amount"], 2)
        table.append(bank["row"](date.fromisoformat(r["date"]), r["raw"], r["amount"], balance))
    assert abs(balance - closing) < 0.005

    for cells in table:
        if pdf.get_y() > pdf.h - 24:
            pdf.add_page()
            pdf.continued_header()
        for (_, width, align), text in zip(bank["columns"], cells):
            pdf.cell(width, 5, text, align=align)
        pdf.ln(5)

    pdf.ln(6)
    pdf.set_font("Helvetica", size=8)
    pdf.multi_cell(0, 4, "Questions about this statement? Call 1-800-555-0100. Please examine this "
                         "statement promptly and report any errors within 60 days.")
    return bytes(pdf.output()), closing, pdf.page


# ---------- statement D: checking + two credit cards ----------
def d_header(pdf: "Statement", lines: list[str]):
    pdf.add_page()
    pdf.set_font("Helvetica", "B", 16)
    pdf.cell(0, 8, pdf.bank["bank"])
    pdf.ln(8)
    pdf.set_font("Helvetica", size=10)
    pdf.cell(0, 5, pdf.bank["tagline"])
    pdf.ln(9)
    for line in HOLDER + [""] + lines:
        pdf.cell(0, 5, line)
        pdf.ln(5)
    pdf.ln(3)


def d_summary(pdf: "Statement", title: str, items: list[tuple[str, str]]):
    pdf.set_font("Helvetica", "B", 10)
    pdf.cell(0, 6, title)
    pdf.ln(7)
    pdf.set_font("Helvetica", size=10)
    for label, value in items:
        pdf.cell(110, 5, label)
        pdf.cell(40, 5, value, align="R")
        pdf.ln(5)
    pdf.ln(5)


def d_row(pdf: "Statement", cells: list[str], bold=False):
    if pdf.get_y() > pdf.h - 24:
        pdf.add_page()
        pdf.continued_header()
    pdf.set_font("Helvetica", "B" if bold else "", 9)
    for (_, width, align), text in zip(pdf.bank["columns"], cells):
        pdf.cell(width, 5, text, align=align)
    pdf.ln(5)
    pdf.set_font("Helvetica", size=9)


def d_section(pdf: "Statement", title: str):
    if pdf.get_y() > pdf.h - 34:
        pdf.add_page()
        pdf.continued_header()
    pdf.ln(2)
    pdf.set_font("Helvetica", "B", 9)
    pdf.cell(0, 5, title)
    pdf.ln(5)
    pdf.set_font("Helvetica", size=9)


def d_finish(pdf: "Statement") -> bytes:
    pdf.ln(6)
    pdf.set_font("Helvetica", size=8)
    pdf.multi_cell(0, 4, f"{pdf.bank['bank']} is fictional. This statement was generated for testing only.")
    return bytes(pdf.output())


def checking_pdf(a: dict, start: date, end: date, opening: float, rows: list[dict]):
    bank = {"bank": a["institution"], "tagline": a["product"],
            "columns": [("DATE", 22, "L"), ("DESCRIPTION", 124, "L"), ("AMOUNT", 40, "R")]}
    period = f"{long_date(start)} through {long_date(end)}"
    pdf = Statement(bank, period)
    d_header(pdf, ["Account Number: 000004418733318", period])
    ins = [r for r in rows if r["amount"] > 0]
    outs = [r for r in rows if r["amount"] < 0]
    total_in, total_out = sum(r["amount"] for r in ins), -sum(r["amount"] for r in outs)
    closing = round(opening + total_in - total_out, 2)
    d_summary(pdf, "CHECKING SUMMARY", [("Beginning Balance", f"${money(opening)}"),
                                        ("Deposits and Additions", money(total_in)),
                                        ("Electronic Withdrawals", f"-{money(total_out)}"),
                                        ("Ending Balance", f"${money(closing)}")])
    for title, part, total in (("DEPOSITS AND ADDITIONS", ins, total_in),
                               ("ELECTRONIC WITHDRAWALS", outs, total_out)):
        d_section(pdf, title)
        pdf.table_header()
        for r in part:
            d_row(pdf, [date.fromisoformat(r["date"]).strftime("%m/%d"), r["raw"], f"${money(abs(r['amount']))}"])
        d_row(pdf, ["", f"Total {title.title()}", f"${money(total)}"], bold=True)
    return d_finish(pdf), closing, pdf.page


def northwind_pdf(a: dict, start: date, end: date, opening: float, rows: list[dict]):
    bank = {"bank": a["institution"], "tagline": a["product"],
            "columns": [("Date of Transaction", 34, "L"), ("Merchant Name or Transaction Description", 112, "L"),
                        ("$ Amount", 40, "R")]}
    period = f"Opening/Closing Date {start:%m/%d/%y} - {end:%m/%d/%y}"
    pdf = Statement(bank, period)
    d_header(pdf, ["Account Number: XXXX XXXX XXXX 4417", period])
    fees = [r for r in rows if r["raw"] == "LATE FEE"]
    interest = [r for r in rows if r["raw"].startswith("INTEREST CHARGE")]
    credits = [r for r in rows if r["amount"] > 0]
    purchases = [r for r in rows if r["amount"] < 0 and r not in fees and r not in interest]
    owed = lambda part: -sum(r["amount"] for r in part)  # what each part adds to the balance owed
    closing = round(opening + owed(rows), 2)
    minimum = max(35.00, round(closing * 0.02, 2)) if closing > 0 else 0.0
    d_summary(pdf, "ACCOUNT SUMMARY", [
        ("Previous Balance", f"${money(opening)}"),
        ("Payment, Credits", f"-${money(-owed(credits))}"),
        ("Purchases", f"+${money(owed(purchases))}"),
        ("Fees Charged", f"+${money(owed(fees))}"),
        ("Interest Charged", f"+${money(owed(interest))}"),
        ("New Balance", f"${money(closing)}"),
        ("Minimum Payment Due", f"${money(minimum)}"),
        ("Payment Due Date", f"{end + timedelta(days=25):%m/%d/%y}"),
        ("Credit Limit", "$8,000.00"),
        ("Available Credit", f"${money(8000 - closing)}"),
    ])
    pdf.set_font("Helvetica", "B", 10)
    pdf.cell(0, 6, "ACCOUNT ACTIVITY")
    pdf.ln(7)
    pdf.table_header()
    sections = [("PAYMENTS AND OTHER CREDITS", credits, None), ("PURCHASE", purchases, None),
                ("FEES CHARGED", fees, "TOTAL FEES FOR THIS PERIOD"),
                ("INTEREST CHARGED", interest, "TOTAL INTEREST FOR THIS PERIOD")]
    for title, part, total_label in sections:
        if not part and total_label is None:
            continue
        d_section(pdf, title)
        for r in part:
            amount = ("-" if r["amount"] > 0 else "") + money(abs(r["amount"]))
            d_row(pdf, [date.fromisoformat(r["date"]).strftime("%m/%d"), r["raw"], amount])
        if total_label:
            d_row(pdf, ["", total_label, f"${money(owed(part))}"], bold=True)
    return d_finish(pdf), closing, pdf.page


def summit_pdf(a: dict, start: date, end: date, opening: float, rows: list[dict]):
    bank = {"bank": a["institution"], "tagline": a["product"],
            "columns": [("Trans Date", 24, "L"), ("Post Date", 24, "L"), ("Description", 98, "L"),
                        ("Amount", 40, "R")]}
    period = f"Billing Period: {start:%m/%d/%Y} to {end:%m/%d/%Y}"
    pdf = Statement(bank, period)
    d_header(pdf, ["Account ending in 8820", period])
    credits = -sum(r["amount"] for r in rows if r["amount"] > 0)
    debits = -sum(r["amount"] for r in rows if r["amount"] < 0)
    closing = round(opening + credits + debits, 2)
    d_summary(pdf, "Statement Summary", [("Previous Balance", money(opening)),
                                         ("Payments & Credits", f"{money(-credits)} CR"),
                                         ("Purchases & Debits", money(debits)),
                                         ("New Balance", money(closing)),
                                         ("Minimum Payment Due", money(max(25.00, round(closing * 0.01, 2)))),
                                         ("Payment Due Date", f"{end + timedelta(days=25):%m/%d/%Y}")])
    pdf.set_font("Helvetica", "B", 10)
    pdf.cell(0, 6, "Transactions")
    pdf.ln(7)
    pdf.table_header()
    for r in sorted(rows, key=lambda r: (r["posted"], r["date"])):
        amount = money(abs(r["amount"])) + (" CR" if r["amount"] > 0 else "")
        d_row(pdf, [date.fromisoformat(r["date"]).strftime("%m/%d"),
                    date.fromisoformat(r["posted"]).strftime("%m/%d"), r["raw"], amount])
    return d_finish(pdf), closing, pdf.page


D_RENDER = {"3318": ("checking", checking_pdf), "4417": ("northwind", northwind_pdf),
            "8820": ("summit", summit_pdf)}


def statement_d_pdfs() -> dict:
    truth = json.loads((SAMPLES / "statement_d.truth.json").read_text())
    manifest = {}
    for last4, a in truth["accounts"].items():
        label, render = D_RENDER[last4]
        balance = a["opening_balance"]
        for s, e in a["periods"]:
            start, end = date.fromisoformat(s), date.fromisoformat(e)
            rows = [r for r in truth["transactions"] if r["account"] == last4 and s <= r["posted"] <= e]
            data, closing, pages = render(a, start, end, balance, rows)
            file = f"statement_d_{label}_{e[:7]}.pdf"
            (OUT_DIR / file).write_bytes(data)
            manifest[file] = {"statement": "statement_d", "account_last4": last4, "institution": a["institution"],
                              "account_type": a["type"], "period_start": s, "period_end": e,
                              "opening_balance": balance, "closing_balance": closing,
                              "n_transactions": len(rows), "ids": [r["id"] for r in rows], "pages": pages,
                              "prints_full_number": last4 == "3318"}
            print(f"{file}: {len(rows)} rows, {money(balance)} -> {money(closing)}")
            balance = closing
    return manifest


def opening_balance(name: str, truth_rows: list[dict]) -> float:
    if BANKS[name]["opening"] is not None:
        return BANKS[name]["opening"]
    # Statement C's CSV is oldest first and carries a running balance after each row.
    first_csv_line = (SAMPLES / f"{name}.csv").read_text().splitlines()[1]
    balance_after_first = float(first_csv_line.rsplit(",", 1)[1])
    return round(balance_after_first - truth_rows[0]["amount"], 2)


def main():
    OUT_DIR.mkdir(exist_ok=True)
    manifest = {}
    for name, bank in BANKS.items():
        truth = json.loads((SAMPLES / f"{name}.truth.json").read_text())["transactions"]
        rows = sorted(truth, key=lambda r: r["date"])  # oldest first (stable within a day)
        balance = opening_balance(name, truth if name == "statement_c" else rows)
        for month in sorted({r["date"][:7] for r in rows}):
            year, mon = map(int, month.split("-"))
            start, end = date(year, mon, 1), date(year, mon, calendar.monthrange(year, mon)[1])
            month_rows = [r for r in rows if r["date"].startswith(month)]
            data, closing, pages = statement_pdf(bank, start, end, balance, month_rows)
            file = f"{name}_{month}.pdf"
            (OUT_DIR / file).write_bytes(data)
            manifest[file] = {"statement": name, "account_last4": None, "institution": bank["bank"],
                              "account_type": "bank_account",
                              "period_start": start.isoformat(), "period_end": end.isoformat(),
                              "opening_balance": balance, "closing_balance": closing,
                              "n_transactions": len(month_rows), "ids": [r["id"] for r in month_rows],
                              "pages": pages, "prints_full_number": True}
            print(f"{file}: {len(month_rows)} rows, {money(balance)} -> {money(closing)}")
            balance = closing
    manifest.update(statement_d_pdfs())
    (OUT_DIR / "manifest.json").write_text(json.dumps(manifest, indent=1))
    print(f"Wrote {len(manifest)} PDFs + manifest.json to {OUT_DIR.relative_to(SAMPLES.parent.parent)}")


if __name__ == "__main__":
    main()
