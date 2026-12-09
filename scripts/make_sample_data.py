"""Generate 3 clearly fake bank statements with planted "money leaks" + ground truth.

Run from the repo root:  python scripts/make_sample_data.py

Writes data/samples/statement_{a,b,c}.csv and statement_{a,b,c}.truth.json.
Every bank, employer, person and account number here is made up.

Statement D is one person with three accounts (checking + 2 credit cards). It has no CSV:
scripts/make_sample_pdfs.py turns its truth file into 18 monthly PDF statements. On top of
the usual issues it plants a subscription that moves from one card to the other (one
subscription, not two), the same subscription paid on both cards ("paid_twice"), card
payments from checking that must be matched as internal transfers, a refund, and a late
fee + interest on a card.

Each statement covers 6 months (Jun-Nov 2026) and plants:
  - 6 subscriptions with messy merchant-name variants
  - 2 price increases, 1 duplicate charge, 1 free trial that converted to paid
and decoys that must NOT be flagged: weekly coffee with varying amounts, a monthly
utility bill with variable amounts, irregular groceries, and salary deposits.
"""

import calendar
import csv
import json
import random
import string
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path

START, END = date(2026, 6, 1), date(2026, 11, 30)
OUT_DIR = Path(__file__).resolve().parent.parent / "data" / "samples"

# Must match app/merchants.py CATEGORIES (a unit test checks this).
CATEGORIES = [
    "Income", "Subscriptions", "Food Delivery", "Groceries", "Coffee", "Restaurants",
    "Utilities", "Transport", "Shopping", "Health & Fitness", "Transfers & Cash", "Other",
]


@dataclass
class Txn:
    day: date
    raw: str          # what the bank prints
    amount: float     # signed: negative = money out
    merchant: str     # true canonical merchant
    category: str
    id: int = 0       # 1-based row number in the CSV, set when the file is written
    account: str = ""  # statement D only: last 4 digits of the account


class Statement:
    def __init__(self, name: str, bank: str, fmt: str, seed: int):
        self.name, self.bank, self.fmt = name, bank, fmt
        self.rng = random.Random(seed)
        self.txns: list[Txn] = []
        self.subscriptions, self.price_increases, self.duplicates, self.trials = [], [], [], []
        self.decoys: list[dict] = []
        self.paid_twice, self.internal_transfers = [], []  # statement D only
        self.account, self.start, self.end = "", START, END  # where add() / fill() put rows

    # ---------- basic building blocks ----------
    def add(self, day, raw, amount, merchant, category) -> Txn:
        assert category in CATEGORIES, category
        t = Txn(day, raw, round(amount, 2) or 0.0, merchant, category, account=self.account)
        self.txns.append(t)
        return t

    def picker(self, variants):
        """Return a function i -> variant that uses every variant at least once."""
        order = variants[:]
        self.rng.shuffle(order)
        return lambda i: order[i] if i < len(order) else self.rng.choice(variants)

    # ---------- planted issues ----------
    def subscription(self, merchant, category, variants, dates, amounts, period):
        pick = self.picker(variants) if isinstance(variants, list) else variants
        txns = [self.add(d, pick(i), -a, merchant, category)
                for i, (d, a) in enumerate(zip(dates, amounts))]
        self.subscriptions.append({"merchant": merchant, "period": period,
                                   "amount": amounts[-1], "txns": txns})
        if amounts[0] != amounts[-1]:
            self.price_increases.append({"merchant": merchant, "old_amount": amounts[0],
                                         "new_amount": amounts[-1], "txns": txns})
        return txns

    def duplicate(self, original: Txn, days_later=1):
        dup = self.add(original.day + timedelta(days=days_later), original.raw,
                       original.amount, original.merchant, original.category)
        self.duplicates.append({"merchant": original.merchant, "amount": -original.amount,
                                "txns": [original, dup]})

    def trial(self, merchant, category, trial_raw, trial_day, trial_amount,
              paid_variants, paid_amount, trial_days=7):
        trial_txn = self.add(trial_day, trial_raw, -trial_amount, merchant, category)
        first_paid = trial_day + timedelta(days=trial_days)
        dates = monthly(first_paid.day, start=first_paid)
        paid = self.subscription(merchant, category, paid_variants, dates,
                                 [paid_amount] * len(dates), "monthly")
        self.trials.append({"merchant": merchant, "trial_amount": trial_amount,
                            "paid_amount": paid_amount, "txns": [trial_txn] + paid})

    # ---------- background spending (and decoys) ----------
    def fill(self, merchant, category, raw_fn, per_week, low, high, days=None):
        """Random purchases. Amounts are re-drawn if they would accidentally look
        like a subscription (3+ near-identical amounts) or a duplicate."""
        if days is None:
            days = [d for d in daterange(self.start, self.end) if self.rng.random() < per_week / 7]
        for d in days:
            for _ in range(100):
                amt = round(self.rng.uniform(low, high), 2)
                same = [t for t in self.txns if t.merchant == merchant]
                near = [t for t in same if abs(-t.amount - amt) <= 0.02 * amt]
                dup = [t for t in same if -t.amount == amt and abs((t.day - d).days) <= 3]
                if len(near) < 2 and not dup:
                    break
            self.add(d, raw_fn(self.rng), -amt, merchant, category)

    def decoy(self, merchant, why):
        self.decoys.append({"merchant": merchant, "why": why})


# ---------- date helpers ----------
def daterange(a, b):
    while a <= b:
        yield a
        a += timedelta(days=1)


def monthly(day_of_month, start=START, end=END):
    out, y, m = [], start.year, start.month
    while True:
        d = date(y, m, min(day_of_month, calendar.monthrange(y, m)[1]))
        if d > end:
            return out
        if d >= start:
            out.append(d)
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)


def every(first, step_days, end=END):
    out = []
    while first <= end:
        out.append(first)
        first += timedelta(days=step_days)
    return out


def steps(n, old, new, change_at):
    """n charges: `old` for the first change_at, then `new` (a price increase)."""
    return [old] * change_at + [new] * (n - change_at)


def code(rng, k=8):
    return "".join(rng.choice(string.ascii_uppercase + string.digits) for _ in range(k))


def one_of(*options):
    return lambda rng: rng.choice(options)


# ---------- shared background spending ----------
def common_spending(st: Statement, groceries, delivery_spots, restaurants):
    for merchant, variants in groceries:
        st.fill(merchant, "Groceries", one_of(*variants), 1.2, 18, 165)
    st.decoy(groceries[0][0], "irregular groceries")
    st.decoy(groceries[1][0], "irregular groceries")

    st.fill("DoorDash", "Food Delivery", lambda r: f"DOORDASH*{r.choice(delivery_spots)}", 0.9, 16, 58)
    st.fill("Uber Eats", "Food Delivery", one_of("UBER *EATS HELP.UBER.COM", "UBER EATS", "UBER *EATS PENDING"), 0.6, 16, 52)
    st.fill("Grubhub", "Food Delivery", lambda r: f"GRUBHUB*{r.choice(delivery_spots)}", 0.4, 18, 55)

    for merchant, variants in restaurants:
        st.fill(merchant, "Restaurants", one_of(*variants), 0.4, 22, 95)

    st.fill("Uber", "Transport", one_of("UBER *TRIP HELP.UBER.COM", "UBER *TRIP"), 0.9, 9, 38)
    st.fill("Lyft", "Transport", lambda r: f"LYFT *RIDE {r.choice(['MON', 'TUE', 'FRI', 'SAT'])} {r.randint(1, 11)}PM", 0.4, 8, 31)
    st.fill("Shell", "Transport", lambda r: f"SHELL OIL {r.randint(10000000, 99999999)}", 0.5, 35, 68)
    st.fill("Target", "Shopping", lambda r: f"TARGET {r.randint(10000000, 99999999)}", 0.3, 15, 110)
    st.fill("CVS Pharmacy", "Health & Fitness", lambda r: f"CVS/PHARMACY #{r.randint(1000, 9999):05d}", 0.25, 6, 45)


# ---------- the three statements ----------
def statement_a() -> Statement:
    st = Statement("statement_a", "Lakeside Demo Bank (fictional)", "A", seed=101)
    for d in every(date(2026, 6, 5), 14):
        st.add(d, "ACME DEMO CO PAYROLL DIR DEP", 2450.00, "Acme Demo Co", "Income")
    st.decoy("Acme Demo Co", "salary deposits (money in)")

    netflix = ["NFLX*NETFLIX.COM 866-579-7172 CA", "NETFLIX.COM", "Netflix.com Los Gatos CA"]
    st.subscription("Netflix", "Subscriptions", netflix, monthly(5), steps(6, 15.49, 17.99, 3), "monthly")
    spotify = ["SPOTIFY USA 877-778-1161", "Spotify P2F3A9C1D", "PAYPAL *SPOTIFY"]
    st.subscription("Spotify", "Subscriptions", spotify, monthly(12), steps(6, 11.99, 12.99, 4), "monthly")
    gym = ["IRONWORKS FITNESS #0421", "SQ *IRONWORKS FIT", "IronWorks Fitness Club"]
    gym_txns = st.subscription("IronWorks Fitness", "Health & Fitness", gym, monthly(1), [39.99] * 6, "monthly")
    st.duplicate(gym_txns[2])  # billed twice in August
    # Ambiguous: two different Apple products behind the same descriptors.
    apple = ["APPLE.COM/BILL 866-712-7753 CA", "APPLE.COM/BILL ITUNES.COM"]
    st.subscription("Apple", "Subscriptions", apple, monthly(18), [2.99] * 6, "monthly")    # iCloud
    st.subscription("Apple", "Subscriptions", apple, monthly(22), [10.99] * 6, "monthly")   # Apple Music
    st.trial("Headspace", "Health & Fitness", "HEADSPACE.COM FREE TRIAL", date(2026, 7, 3), 0.00,
             ["HEADSPACE*SUBSCRIPTION", "Headspace Inc 800-123-4567 CA"], 12.99)

    st.fill("Blue Heron Coffee", "Coffee", one_of("BLUE HERON COFFEE", "SQ *BLUE HERON COFFEE"), 0, 4.25, 9.80,
            days=every(date(2026, 6, 6), 7))
    st.decoy("Blue Heron Coffee", "weekly coffee, amounts vary")
    st.fill("City Power & Light", "Utilities", one_of("CITY POWER & LIGHT AUTOPAY", "CITY POWER+LIGHT BILL PAY"), 0, 55, 135,
            days=monthly(20))
    st.decoy("City Power & Light", "monthly utility bill, amounts vary")
    st.fill("Transfer to Savings", "Transfers & Cash", one_of("ONLINE TRANSFER TO SAV ACCT 004512339876"), 0, 200, 600,
            days=monthly(25))

    common_spending(
        st,
        groceries=[("GreenLeaf Market", ["GREENLEAF MARKET #0112", "GreenLeaf Market 0457", "GREENLEAF MKT #0112"]),
                   ("Corner Basket Grocery", ["CORNER BASKET GROCERY", "CORNER BASKET #12"])],
        delivery_spots=["BURGERJOINT", "PHOHOUSE", "SUSHIZEN", "TACOLOCO"],
        restaurants=[("Luna Taqueria", ["TST* LUNA TAQUERIA", "LUNA TAQUERIA"]),
                     ("Noodle Bar", ["SQ *NOODLE BAR", "NOODLE BAR 22"]),
                     ("The Corner Bistro", ["THE CORNER BISTRO"])],
    )
    st.fill("Amazon", "Shopping", lambda r: r.choice([f"AMZN Mktp US*{code(r)}", f"Amazon.com*{code(r, 6)}"]), 0.8, 8, 140)
    return st


def statement_b() -> Statement:
    st = Statement("statement_b", "Pinecone Test Credit Union (fictional)", "B", seed=202)
    for d in every(date(2026, 6, 12), 14):
        st.add(d, "BRIGHTPATH LLC PAYROLL PPD", 2875.40, "BrightPath LLC", "Income")
    st.decoy("BrightPath LLC", "salary deposits (money in)")

    disney = ["DISNEYPLUS 888-905-7888", "Disney Plus Burbank CA", "PAYPAL *DISNEYPLUS"]
    st.subscription("Disney+", "Subscriptions", disney, monthly(9), steps(6, 13.99, 15.99, 4), "monthly")
    # Same brand, product named in the text: these should stay separate merchants.
    youtube = ["GOOGLE *YouTubePremium", "GOOGLE*YOUTUBE PREM G.CO/HELPPAY#"]
    st.subscription("YouTube Premium", "Subscriptions", youtube, monthly(15), [13.99] * 6, "monthly")
    gone = ["GOOGLE *Google One", "GOOGLE*GOOGLE STORAGE G.CO"]
    st.subscription("Google One", "Subscriptions", gone, monthly(27), steps(6, 2.99, 3.49, 3), "monthly")
    paper = ["CITY TRIBUNE HOME DELIVERY", "CITYTRIBUNE*WEEKLY", "City Tribune Subscr"]
    st.subscription("City Tribune", "Subscriptions", paper, every(date(2026, 6, 7), 7), [7.50] * 26, "weekly")
    climb = ["PEAK CLIMBING GYM", "SQ *PEAK CLIMBING", "Peak Climbing Gym LLC"]
    st.subscription("Peak Climbing Gym", "Health & Fitness", climb, monthly(3), [89.00] * 6, "monthly")
    st.trial("Audible", "Subscriptions", "AUDIBLE*TRIAL OFFER", date(2026, 6, 20), 1.00,
             lambda i: "AUDIBLE US" if i % 3 == 2 else f"Audible*{code(st.rng, 6)}", 14.95)

    gadget = st.add(date(2026, 9, 14), "BEST GADGETS ONLINE", -249.99, "Best Gadgets Online", "Shopping")
    st.duplicate(gadget)  # charged twice for one order

    st.fill("Morning Ritual Cafe", "Coffee", one_of("MORNING RITUAL CAFE", "SQ *MORNING RITUAL"), 0, 3.95, 9.40,
            days=every(date(2026, 6, 2), 7))
    st.decoy("Morning Ritual Cafe", "weekly coffee, amounts vary")
    st.fill("Metro Water & Gas", "Utilities", one_of("METRO WATER & GAS", "METRO WATER&GAS ONLINE PMT"), 0, 48, 128,
            days=monthly(14))
    st.decoy("Metro Water & Gas", "monthly utility bill, amounts vary")
    st.fill("Transfer to Savings", "Transfers & Cash", one_of("TRANSFER TO SAVINGS 5566778899001"), 0, 150, 500,
            days=monthly(28))

    common_spending(
        st,
        groceries=[("FreshField Foods", ["FRESHFIELD FOODS #318", "FreshField Foods 0318", "FRESHFIELD #44"]),
                   ("Corner Basket Grocery", ["CORNER BASKET GROCERY", "CORNER BASKET #7"])],
        delivery_spots=["CURRYCORNER", "PIZZAPALACE", "GREENBOWL", "WOKNROLL"],
        restaurants=[("Olive & Thyme", ["OLIVE & THYME", "TST* OLIVE AND THYME"]),
                     ("Smoke Shack BBQ", ["SMOKE SHACK BBQ", "SQ *SMOKE SHACK"]),
                     ("Ramen Ya", ["RAMEN YA"])],
    )
    st.fill("Amazon", "Shopping", lambda r: r.choice([f"AMZN Mktp US*{code(r)}", f"Amazon.com*{code(r, 6)}"]), 0.7, 8, 140)
    return st


def statement_c() -> Statement:
    st = Statement("statement_c", "Harbor Sample Savings (fictional)", "C", seed=303)
    for d in every(date(2026, 6, 1), 14):
        st.add(d, "NORTHSTAR LOGISTICS PAYROLL", 3120.55, "Northstar Logistics", "Income")
    st.decoy("Northstar Logistics", "salary deposits (money in)")

    # Prime is a subscription; "AMZN Mktp" below is ordinary shopping -> separate merchants.
    st.subscription("Amazon Prime", "Subscriptions",
                    lambda i: "AMZN PRIME MEMBERSHIP AMZN.COM/BILL" if i % 2 else f"Amazon Prime*{code(st.rng, 8)}",
                    monthly(11), steps(6, 14.99, 16.99, 3), "monthly")
    nyt = ["NYTIMES*DIGITAL SUB", "NYT DIGITAL 800-698-4637", "THE NEW YORK TIMES"]
    st.subscription("New York Times", "Subscriptions", nyt, monthly(2), steps(6, 4.00, 6.25, 3), "monthly")  # promo ended
    xbox = ["MICROSOFT*XBOX GAME PASS", "MSFT *XBOX", "Xbox Game Pass msbill.info"]
    xbox_txns = st.subscription("Xbox Game Pass", "Subscriptions", xbox, monthly(19), [16.99] * 6, "monthly")
    st.duplicate(xbox_txns[4])  # billed twice in October
    m365 = ["MSFT *MICROSOFT 365", "MICROSOFT*365 PERSONAL"]
    st.subscription("Microsoft 365", "Subscriptions", m365, monthly(24), [9.99] * 6, "monthly")
    yoga = ["ZENDEN YOGA STUDIO", "SQ *ZENDEN YOGA", "TST* ZenDen Yoga 0042"]
    st.subscription("ZenDen Yoga", "Health & Fitness", yoga, monthly(7), [55.00] * 6, "monthly")
    st.trial("Calm", "Health & Fitness", "CALM.COM TRIAL", date(2026, 7, 15), 0.99,
             ["CALM.COM", "CALM APP SUBSCRIPTION", "Calm.com San Francisco CA"], 14.99)

    st.fill("Daily Grind Coffee", "Coffee", one_of("DAILY GRIND COFFEE", "TST* DAILY GRIND"), 0, 4.10, 9.90,
            days=every(date(2026, 6, 5), 7))
    st.decoy("Daily Grind Coffee", "weekly coffee, amounts vary")
    st.fill("Harbor Electric Co", "Utilities", one_of("HARBOR ELECTRIC CO", "HARBOR ELEC AUTOPAY"), 0, 52, 140,
            days=monthly(26))
    st.decoy("Harbor Electric Co", "monthly utility bill, amounts vary")
    st.fill("ATM Withdrawal", "Transfers & Cash", one_of("ATM WITHDRAWAL CARD 4000123456789010"), 0.25, 40, 200)

    common_spending(
        st,
        groceries=[("Marketside Pantry", ["MARKETSIDE PANTRY #77", "MARKETSIDE PANTRY 0077"]),
                   ("Valley Fresh Grocers", ["VALLEY FRESH GROCERS", "VALLEY FRESH #3"])],
        delivery_spots=["FALAFELHUT", "DUMPLINGCO", "BURRITOBARN", "SALADSTOP"],
        restaurants=[("Harbor Fish House", ["HARBOR FISH HOUSE", "TST* HARBOR FISH"]),
                     ("Bella Trattoria", ["BELLA TRATTORIA", "SQ *BELLA TRATTORIA"]),
                     ("Seoul Kitchen", ["SEOUL KITCHEN"])],
    )
    st.fill("Amazon", "Shopping", lambda r: r.choice([f"AMZN Mktp US*{code(r)}", f"Amazon.com*{code(r, 6)}"]), 0.7, 8, 140)
    return st


# ---------- statement D: one person, three accounts ----------
CHK, NW, SM = "3318", "4417", "8820"   # last 4 digits identify the accounts
ACCOUNTS_D = {
    CHK: {"institution": "Maple Demo Bank", "product": "Everyday Checking", "type": "bank_account",
          "start": date(2026, 6, 1), "end": date(2026, 11, 30), "period_day": 1, "opening_balance": 3105.62},
    NW: {"institution": "Northwind Demo Card", "product": "Visa Signature", "type": "credit_card",
         "start": date(2026, 5, 16), "end": date(2026, 11, 15), "period_day": 16, "opening_balance": 412.50},
    SM: {"institution": "Summit Test Bank", "product": "Mastercard", "type": "credit_card",
         "start": date(2026, 6, 1), "end": date(2026, 11, 30), "period_day": 1, "opening_balance": 286.40},
}


def periods(start: date, end: date, period_day: int) -> list[tuple[date, date]]:
    """Statement periods from period_day to the day before period_day next month."""
    out, s = [], start
    while s <= end:
        y, m = (s.year + 1, 1) if s.month == 12 else (s.year, s.month + 1)
        nxt = date(y, m, period_day)
        out.append((s, nxt - timedelta(days=1)))
        s = nxt
    return out


def posted(t: Txn) -> date:
    """Summit's statements list a posting date too: the next business day."""
    if t.account != SM:
        return t.day
    nxt = t.day + timedelta(days=1)
    return nxt + timedelta(days=(7 - nxt.weekday()) % 7 if nxt.weekday() >= 5 else 0)


def statement_d() -> Statement:
    st = Statement("statement_d", "Maple Demo Bank checking + Northwind Demo Card + Summit Test Bank "
                                  "Mastercard (fictional)", "D", seed=404)

    def on(acct):
        st.account, st.start, st.end = acct, ACCOUNTS_D[acct]["start"], ACCOUNTS_D[acct]["end"]

    def between(day_of_month, acct, first=None, last=None):
        a = ACCOUNTS_D[acct]
        return monthly(day_of_month, start=first or a["start"], end=last or a["end"])

    # ----- checking -----
    on(CHK)
    for d in every(date(2026, 6, 5), 14):
        st.add(d, "HARBORVIEW HEALTH PAYROLL", 2640.00, "Harborview Health", "Income")
    st.decoy("Harborview Health", "salary deposits (money in)")
    peakfit = ["PEAKFIT GYM ACH DEBIT", "PEAKFIT GYM MEMBERSHIP"]
    st.subscription("PeakFit Gym", "Health & Fitness", peakfit, between(3, CHK), steps(6, 45.00, 49.00, 4), "monthly")
    st.fill("Bayside Power", "Utilities", one_of("BAYSIDE POWER AUTOPAY", "BAYSIDE POWER BILL PAY"), 0, 60, 140,
            days=between(21, CHK))
    st.decoy("Bayside Power", "monthly utility bill, amounts vary")
    st.fill("Transfer to Savings", "Transfers & Cash", one_of("ONLINE TRANSFER TO SAV 000077020011"), 0, 150, 450,
            days=between(28, CHK))
    st.decoy("Transfer to Savings", "monthly transfer to a savings account that was not uploaded, amounts vary")
    st.fill("ATM Withdrawal", "Transfers & Cash", one_of("ATM WITHDRAWAL 0042 MAIN ST"), 0.15, 40, 200)

    # ----- Northwind card -----
    on(NW)
    paramount = ["PARAMOUNT+ 888-274-5343", "CBS INTERACTIVE PARAMOUNT+"]
    st.subscription("Paramount+", "Subscriptions", paramount, between(22, NW), steps(6, 7.99, 8.99, 3), "monthly")
    gadget = st.add(date(2026, 9, 2), "BRIGHTLINE ELECTRONICS", -129.00, "Brightline Electronics", "Shopping")
    st.duplicate(gadget)  # charged twice for one order
    st.add(date(2026, 8, 11), "LATE FEE", -29.00, "Late Fee", "Other")
    st.add(date(2026, 8, 15), "INTEREST CHARGE ON PURCHASES", -12.47, "Interest Charge", "Other")
    st.add(date(2026, 9, 20), "AMAZON.COM REFUND", 45.67, "Amazon", "Shopping")  # money in on a card
    st.fill("Hilltop Grocers", "Groceries", one_of("HILLTOP GROCERS #21", "HILLTOP GROCERS"), 1.0, 20, 150)
    st.decoy("Hilltop Grocers", "irregular groceries")
    st.fill("Amazon", "Shopping", lambda r: r.choice([f"AMZN Mktp US*{code(r)}", f"Amazon.com*{code(r, 6)}"]), 0.6, 8, 140)
    st.fill("Copper Kettle", "Restaurants", one_of("TST* COPPER KETTLE", "COPPER KETTLE"), 0.4, 22, 95)
    st.fill("Shell", "Transport", lambda r: f"SHELL OIL {r.randint(10000000, 99999999)}", 0.4, 35, 68)

    # ----- Summit card -----
    on(SM)
    st.trial("Duolingo", "Subscriptions", "DUOLINGO TRIAL", date(2026, 7, 2), 1.00,
             ["DUOLINGO PLUS", "DUOLINGO*SUBSCRIPTION"], 12.99)
    st.fill("Riverside Roasters", "Coffee", one_of("RIVERSIDE ROASTERS", "SQ *RIVERSIDE ROAST"), 0, 4.10, 9.60,
            days=every(date(2026, 6, 3), 7))
    st.decoy("Riverside Roasters", "weekly coffee, amounts vary")
    st.fill("DoorDash", "Food Delivery", lambda r: f"DOORDASH*{r.choice(['NOODLEBOX', 'PITAPIT', 'SUSHIGO'])}", 0.7, 16, 58)
    st.fill("Uber", "Transport", one_of("UBER *TRIP HELP.UBER.COM", "UBER *TRIP"), 0.7, 9, 38)
    st.fill("Target", "Shopping", lambda r: f"TARGET {r.randint(10000000, 99999999)}", 0.3, 15, 110)

    # ----- across cards -----
    # Hulu moved from Northwind to Summit in September: ONE subscription, never "paid twice".
    hulu = ["HULU 877-8244858 CA", "HULU *MONTHLY"]
    on(NW)
    moved = [st.add(d, hulu[i % 2], -17.99, "Hulu", "Subscriptions")
             for i, d in enumerate(between(14, NW, first=date(2026, 6, 1), last=date(2026, 8, 31)))]
    on(SM)
    moved += [st.add(d, hulu[i % 2], -17.99, "Hulu", "Subscriptions")
              for i, d in enumerate(between(14, SM, first=date(2026, 9, 1)))]
    st.subscriptions.append({"merchant": "Hulu", "period": "monthly", "amount": 17.99, "txns": moved})
    # Dropbox charged on BOTH cards every month: a money leak.
    dropbox = ["DROPBOX*PLUS", "DROPBOX PLUS 1-855-237-6726"]
    on(NW)
    first = st.subscription("Dropbox", "Subscriptions", dropbox, between(5, NW, first=date(2026, 6, 1)),
                            [11.99] * 6, "monthly")
    on(SM)
    second = st.subscription("Dropbox", "Subscriptions", dropbox, between(19, SM), [11.99] * 6, "monthly")
    st.paid_twice.append({"merchant": "Dropbox", "amount": 11.99, "txns": first + second})

    # Card payments from checking, computed last: each pays the previous statement's new balance.
    def covered(acct, d):
        return ACCOUNTS_D[acct]["start"] <= d <= ACCOUNTS_D[acct]["end"]

    def pay(card, amount, chk_day, chk_raw, card_raw, merchant):
        out = inn = None
        if covered(CHK, chk_day):
            st.account = CHK
            out = st.add(chk_day, chk_raw, -amount, merchant, "Transfers & Cash")
        if covered(card, chk_day + timedelta(days=1)):
            st.account = card
            inn = st.add(chk_day + timedelta(days=1), card_raw, amount, "Card Payment", "Transfers & Cash")
        if out and inn:
            st.internal_transfers.append({"amount": amount, "txns": [out, inn]})

    for card, chk_raw, card_raw, merchant, delay in (
            (NW, "NORTHWIND CARD ONLINE PMT", "PAYMENT - THANK YOU", "Northwind Card Payment", 14),
            (SM, "SUMMIT BANK MC AUTOPAY", "AUTOPAY PAYMENT RECEIVED", "Summit Card Payment", 7)):
        a = ACCOUNTS_D[card]
        balance = a["opening_balance"]
        pay(card, balance, a["start"] + timedelta(days=11), chk_raw, card_raw, merchant)  # last month's bill
        for s, e in periods(a["start"], a["end"], a["period_day"]):
            in_period = [t for t in st.txns if t.account == card and s <= posted(t) <= e]
            balance = round(balance - sum(t.amount for t in in_period), 2)  # money out raises what you owe
            pay(card, balance, e + timedelta(days=delay), chk_raw, card_raw, merchant)
    st.decoy("Northwind Card Payment", "card payments from checking: internal transfers, not spending")
    st.decoy("Summit Card Payment", "card payments from checking: internal transfers, not spending")
    return st


def write_truth_only(st: Statement):
    """Statement D: no CSV, only the truth file (rows ordered by date, then account)."""
    rows = sorted(st.txns, key=lambda t: (t.day, t.account, t.raw, t.amount))
    for i, t in enumerate(rows, start=1):
        t.id = i
    internal = {t.id for p in st.internal_transfers for t in p["txns"]}
    ids = lambda txns: [t.id for t in txns]
    planted = lambda items: [{**{k: v for k, v in x.items() if k != "txns"}, "ids": ids(x["txns"])} for x in items]
    truth = {
        "statement": st.name,
        "bank": st.bank,
        "format": st.fmt,
        "n_rows": len(rows),
        "accounts": {k: {**v, "start": v["start"].isoformat(), "end": v["end"].isoformat(),
                         "periods": [[s.isoformat(), e.isoformat()]
                                     for s, e in periods(v["start"], v["end"], v["period_day"])]}
                     for k, v in ACCOUNTS_D.items()},
        "transactions": [{"id": t.id, "date": t.day.isoformat(), "posted": posted(t).isoformat(),
                          "amount": t.amount, "raw": t.raw, "merchant": t.merchant, "category": t.category,
                          "account": t.account, "internal_transfer": t.id in internal} for t in rows],
        "merchant_map": {t.raw: t.merchant for t in rows},
        "categories": {t.merchant: t.category for t in rows},
        "subscriptions": planted(st.subscriptions),
        "price_increases": planted(st.price_increases),
        "duplicates": planted(st.duplicates),
        "trials": planted(st.trials),
        "paid_twice": planted(st.paid_twice),
        "internal_transfers": planted(st.internal_transfers),
        "decoys": st.decoys,
    }
    path = OUT_DIR / f"{st.name}.truth.json"
    path.write_text(json.dumps(truth, indent=1))
    return path, truth


def sanity_check_d(truth):
    """Only the planted card payments may look like money moved between two of the accounts,
    and no two rows may print the same date, text and amount."""
    tx = truth["transactions"]
    planted = {frozenset(p["ids"]) for p in truth["internal_transfers"]}
    for o in (t for t in tx if t["amount"] < 0):
        for i in (t for t in tx if t["amount"] > 0 and t["account"] != o["account"]):
            close = abs((date.fromisoformat(i["date"]) - date.fromisoformat(o["date"])).days) <= 5
            if close and abs(i["amount"] + o["amount"]) < 0.005:
                assert frozenset([o["id"], i["id"]]) in planted, (o, i)
    keys = [(t["date"], t["raw"], t["amount"]) for t in tx]
    assert len(keys) == len(set(keys))
    assert len(truth["paid_twice"]) == 1 and len(truth["internal_transfers"]) >= 8


# ---------- writing the files ----------
def money(x):
    return f"{x + 0.0:.2f}"  # + 0.0 turns -0.0 into 0.0


def write(st: Statement):
    newest_first = st.fmt == "A"
    rows = sorted(st.txns, key=lambda t: (t.day, t.raw, t.amount), reverse=newest_first)
    for i, t in enumerate(rows, start=1):
        t.id = i

    path = OUT_DIR / f"{st.name}.csv"
    with path.open("w", newline="") as f:
        w = csv.writer(f)
        if st.fmt == "A":    # Date, Description, Amount (negative = spending)
            w.writerow(["Date", "Description", "Amount"])
            for t in rows:
                w.writerow([t.day.strftime("%m/%d/%Y"), t.raw, money(t.amount)])
        elif st.fmt == "B":  # Posting Date, Payee, Debit, Credit
            w.writerow(["Posting Date", "Payee", "Debit", "Credit"])
            for t in rows:
                debit = f"{-t.amount:,.2f}" if t.amount <= 0 else ""
                credit = f"{t.amount:,.2f}" if t.amount > 0 else ""
                w.writerow([t.day.isoformat(), t.raw, debit, credit])
        else:                # transaction_date, merchant_raw, amount (positive = spending), balance
            w.writerow(["transaction_date", "merchant_raw", "amount", "balance"])
            balance = 6000.00
            for t in rows:
                balance = round(balance + t.amount, 2)
                w.writerow([t.day.strftime("%d/%m/%Y"), t.raw, money(-t.amount), money(balance)])

    ids = lambda txns: [t.id for t in txns]
    truth = {
        "statement": st.name,
        "bank": st.bank,
        "format": st.fmt,
        "n_rows": len(rows),
        "transactions": [{"id": t.id, "date": t.day.isoformat(), "amount": t.amount, "raw": t.raw,
                          "merchant": t.merchant, "category": t.category} for t in rows],
        "merchant_map": {t.raw: t.merchant for t in rows},
        "categories": {t.merchant: t.category for t in rows},
        "subscriptions": [{**{k: v for k, v in s.items() if k != "txns"}, "ids": ids(s["txns"])} for s in st.subscriptions],
        "price_increases": [{**{k: v for k, v in p.items() if k != "txns"}, "ids": ids(p["txns"])} for p in st.price_increases],
        "duplicates": [{**{k: v for k, v in d.items() if k != "txns"}, "ids": ids(d["txns"])} for d in st.duplicates],
        "trials": [{**{k: v for k, v in t.items() if k != "txns"}, "ids": ids(t["txns"])} for t in st.trials],
        "decoys": st.decoys,
    }
    (OUT_DIR / f"{st.name}.truth.json").write_text(json.dumps(truth, indent=1))
    return path, truth


def sanity_check(truth):
    """The same raw string must always mean the same merchant, and planted counts must be right."""
    seen = {}
    for t in truth["transactions"]:
        assert seen.setdefault(t["raw"], t["merchant"]) == t["merchant"], t["raw"]
    assert len(truth["subscriptions"]) == 6
    assert len(truth["price_increases"]) == 2
    assert len(truth["duplicates"]) == 1
    assert len(truth["trials"]) == 1


if __name__ == "__main__":
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    for build in (statement_a, statement_b, statement_c):
        path, truth = write(build())
        sanity_check(truth)
        print(f"{path.name}: {truth['n_rows']} rows, {len(set(truth['merchant_map']))} distinct descriptions, "
              f"{len(truth['categories'])} merchants")
    path, truth = write_truth_only(statement_d())
    sanity_check(truth)
    sanity_check_d(truth)
    print(f"{path.name}: {truth['n_rows']} rows in {len(truth['accounts'])} accounts, "
          f"{len(truth['internal_transfers'])} card payments to match")
