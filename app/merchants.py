"""Named entity matching: messy bank descriptions -> canonical merchants + categories.

Step 1 (code): deterministic cleanup collapses obvious variants
        ("SQ *IRONWORKS FIT #0421" -> "ironworks fit").
Step 2 (LLM, structured output): group the remaining keys into canonical merchants,
        with a category and a confidence. Ambiguous ones get low confidence.
"""

import re
from typing import Literal

import pandas as pd
from pydantic import BaseModel, Field

from app.llm import TokenUsage, make_agent, run

CATEGORIES = [
    "Income", "Subscriptions", "Food Delivery", "Groceries", "Coffee", "Restaurants",
    "Utilities", "Transport", "Shopping", "Health & Fitness", "Transfers & Cash", "Other",
]
LOW_CONFIDENCE = 0.7
BATCH_SIZE = 60

# ---------- step 1: deterministic cleanup ----------
PREFIXES = ("sq *", "sq*", "tst *", "tst*", "paypal *", "paypal*", "pp*", "pos ",
            "debit card purchase ", "checkcard ", "recurring payment ")
NOISE_WORDS = {"com", "www", "inc", "llc", "co", "bill", "pending", "help"}


def clean(raw: str) -> str:
    s = raw.lower().strip()
    stripped = True
    while stripped:  # prefixes can stack: "PAYPAL *SQ *..."
        stripped = False
        for p in PREFIXES:
            if s.startswith(p):
                s, stripped = s[len(p):].strip(), True
    s = re.sub(r"\*{4}\d{4}", " ", s)                   # masked account numbers
    s = re.sub(r"\d{3}[-. ]\d{3}[-. ]\d{4}", " ", s)    # phone numbers
    s = re.sub(r"#\s*\d+", " ", s)                      # store ids
    s = re.sub(r"\b(?=[a-z]*\d)(?=\d*[a-z])[a-z\d]+\b", " ", s)  # order codes like bjbq4btz
    s = re.sub(r"[^a-z&+ ]", " ", s)                    # digits and punctuation
    words = [w for w in s.split() if w not in NOISE_WORDS]
    return " ".join(words) or raw.lower().strip()


# ---------- step 2: LLM groups keys into canonical merchants ----------
class MerchantGroup(BaseModel):
    canonical: str = Field(description="Canonical merchant name, e.g. 'Netflix'")
    category: Literal[tuple(CATEGORIES)]
    confidence: float = Field(ge=0, le=1)
    ids: list[int] = Field(description="Ids of every item that is this merchant")


class MerchantBatch(BaseModel):
    groups: list[MerchantGroup]


MATCHER = make_agent(
    "Merchant matcher",
    instructions=(
        "You group messy bank-statement merchant strings into canonical merchants. Each item "
        "has an id, a cleaned key, an example raw description, how often it appears, and its "
        "typical amounts. Return groups: one per canonical merchant, listing the ids of all "
        "its items. Every id must appear in exactly one group.\n"
        "Rules:\n"
        "- Variants of the same merchant (store numbers, payment-processor prefixes, city "
        "names, order codes, abbreviations) get the same canonical name, normally the "
        "well-known brand name (e.g. 'nflx netflix' -> 'Netflix').\n"
        "- Different products from one company stay separate when the text names the product "
        "(e.g. 'adobe photoshop' vs 'adobe acrobat'). But items from the same brand billed at "
        "the same typical amounts are almost always one product described two ways: one group.\n"
        "- If the text does not say which product it is (e.g. 'apple com bill' could be iCloud, "
        "Apple Music or the App Store), use the company name and confidence <= 0.6. Do not "
        "guess a product, and do not merge items whose amounts clearly differ unless the text "
        "shows they are the same merchant.\n"
        "- A membership/subscription and ordinary purchases from the same company are "
        "different merchants (e.g. 'Walmart+' membership vs 'Walmart' store purchases).\n"
        "- For food-delivery apps use the app's name, not the restaurant's.\n"
        "- Payroll / salary deposits: use the employer's name, category Income.\n"
        "- confidence: 0.9+ when sure, about 0.5 when guessing.\n"
        "Reuse a name from 'Canonical names so far' when it is the same merchant."
    ),
    output_type=MerchantBatch,
)


def key_summaries(df: pd.DataFrame) -> pd.DataFrame:
    """One row per cleaned key with what the LLM needs to judge it."""
    df = df.assign(key=df.raw_description.map(clean))
    return (df.groupby("key")
              .agg(example=("raw_description", "first"), count=("id", "size"),
                   min_amount=("amount", "min"), median_amount=("amount", "median"),
                   max_amount=("amount", "max"))
              .reset_index())


def match_merchants(df: pd.DataFrame, usage: TokenUsage) -> pd.DataFrame:
    """Return df with merchant, category, merchant_confidence columns added."""
    keys = key_summaries(df)
    results: dict[str, MerchantGroup] = {}
    names_so_far: set[str] = set()
    for start in range(0, len(keys), BATCH_SIZE):
        batch = keys.iloc[start:start + BATCH_SIZE]
        lines = [f"{i} | {r.key} | e.g. {r.example!r} | x{r['count']} | amounts "
                 f"{r.min_amount:.2f}..{r.max_amount:.2f} (median {r.median_amount:.2f})"
                 for i, (_, r) in enumerate(batch.iterrows())]
        prompt = ("Categories: " + ", ".join(CATEGORIES)
                  + "\nCanonical names so far: " + (", ".join(sorted(names_so_far)) or "none")
                  + "\nItems (id | key | example | count | amounts, negative = money out):\n"
                  + "\n".join(lines))
        out: MerchantBatch = run(MATCHER, prompt, usage, step="merchants: match batch").final_output
        by_id = {i: g for g in out.groups for i in g.ids}
        for i, (_, r) in enumerate(batch.iterrows()):
            # an id the model forgot becomes its own merchant, flagged for review
            g = by_id.get(i) or MerchantGroup(canonical=r.key.title(), category="Other", confidence=0.0, ids=[i])
            results[r.key] = g
            names_so_far.add(g.canonical)

    key = df.raw_description.map(clean)
    return df.assign(
        merchant=key.map(lambda k: results[k].canonical),
        category=key.map(lambda k: results[k].category),
        merchant_confidence=key.map(lambda k: results[k].confidence),
    )


def merchant_table(df: pd.DataFrame) -> pd.DataFrame:
    """For the UI: each canonical merchant, its raw variants, and whether it's low confidence."""
    t = (df.groupby("merchant")
           .agg(category=("category", "first"), transactions=("id", "size"),
                confidence=("merchant_confidence", "min"),
                variants=("raw_description", lambda s: sorted(set(s))))
           .reset_index().sort_values("transactions", ascending=False))
    t["needs_review"] = t.confidence < LOW_CONFIDENCE
    return t
