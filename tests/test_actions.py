import pytest
from agents import FunctionTool

import pandas as pd

from app.actions import (CANCEL_AGENT, EMAIL_AGENT, CancellationPlan, approve, draft_email,
                         propose_cancellation, reject)
from app.detect import Finding
from app.llm import TokenUsage
from app.where_to_cancel import (AMAZON, APPLE, CARD_READER, DIRECT, GOOGLE, MICROSOFT, PAYPAL,
                                 where_to_cancel)

NETFLIX = Finding("subscription", "Netflix", 17.99, "6 monthly charges", [1, 2, 3, 4, 5, 6],
                  period="monthly", monthly_cost=17.99, last_date="2026-11-05")


def test_the_only_tool_requires_approval():
    tools = [t for t in CANCEL_AGENT.tools if isinstance(t, FunctionTool)]
    assert [t.name for t in tools] == ["draft_cancellation"]
    assert tools[0].needs_approval is True
    assert EMAIL_AGENT.tools == []  # the optional email writer can only write text


@pytest.mark.parametrize("guide", [APPLE, GOOGLE, PAYPAL, MICROSOFT, AMAZON])
def test_no_email_is_offered_when_a_platform_bills_you(guide):
    plan = CancellationPlan(NETFLIX, guide, "BILLED VIA PLATFORM", "summary")
    assert not plan.email_can_help and plan.email is None
    usage, log = TokenUsage(), []
    with pytest.raises(ValueError, match="No email needed"):
        draft_email(plan, usage, log)
    assert usage.llm_calls == 0 and log == []


@pytest.mark.llm
def test_nothing_is_drafted_until_approved_and_rejection_is_logged():
    usage, log = TokenUsage(), []
    pending = propose_cancellation(NETFLIX, usage)
    assert pending.tool_name == "draft_cancellation" and "Netflix" in pending.arguments
    reject(pending, log)
    assert [d.decision for d in log] == ["rejected"]

    pending = propose_cancellation(NETFLIX, usage)
    draft = approve(pending, usage, log)
    assert [d.decision for d in log] == ["rejected", "approved"]
    assert draft.guide is DIRECT and draft.email_can_help
    assert draft.email is None and draft.subject is None  # an email only if the user asks for one
    assert usage.llm_calls == 3  # two proposals + one resumed call (no double counting)

    with_email = draft_email(draft, usage, log)
    assert "Netflix" in with_email.subject + with_email.email and "[" in with_email.email  # placeholders
    assert with_email.summary == draft.summary and [d.decision for d in log][-1] == "requested"
    assert usage.llm_calls == 4


@pytest.mark.llm
def test_apple_billed_subscription_gets_apple_steps_and_no_email():
    icloud = Finding("subscription", "Apple", 2.99, "3 monthly charges", [1, 2, 3], period="monthly",
                     monthly_cost=2.99, last_date="2026-08-18", account="Demo Card ****4417")
    rows = pd.DataFrame({"id": [1, 2, 3], "date": ["2026-06-18", "2026-07-18", "2026-08-18"],
                         "raw_description": ["APPLE.COM/BILL ITUNES.COM"] * 3})
    usage = TokenUsage()
    pending = propose_cancellation(icloud, usage, rows)
    assert pending.guide is APPLE and pending.billed_as == "APPLE.COM/BILL ITUNES.COM"
    plan = approve(pending, usage, [])
    assert plan.email is None and not plan.email_can_help   # an email to the app's company won't cancel it
    assert "Apple" in plan.summary and plan.guide.url.startswith("https://support.apple.com/")


# ---------- where to cancel (no LLM) ----------
@pytest.mark.parametrize("descriptions, guide", [
    (["APPLE.COM/BILL 866-712-7753 CA"], APPLE),
    (["GOOGLE *YouTubePremium"], GOOGLE),
    (["GOOGLE*GOOGLE STORAGE G.CO"], GOOGLE),
    (["PAYPAL *SPOTIFY"], PAYPAL),
    (["MSFT *XBOX"], MICROSOFT),
    (["Xbox Game Pass msbill.info"], MICROSOFT),
    (["SQ *IRONWORKS FIT"], CARD_READER),
    (["TST* ZenDen Yoga 0042"], CARD_READER),
    (["NETFLIX.COM"], DIRECT),
    (["PAYPAL *SPOTIFY", "SPOTIFY USA 877-778-1161"], DIRECT),  # the latest charge decides
    ([], DIRECT),
])
def test_where_to_cancel_follows_how_the_charge_is_billed(descriptions, guide):
    assert where_to_cancel(descriptions)[0] is guide


def test_amazon_prime_but_not_amazon_shopping():
    assert where_to_cancel(["AMZN PRIME MEMBERSHIP AMZN.COM/BILL"])[0].platform == "Amazon"
    assert where_to_cancel(["Amazon Prime*04FQ78CH"])[0].platform == "Amazon"
    assert where_to_cancel(["AMZN Mktp US*BJBQ4BTZ"])[0] is DIRECT


def test_platform_guides_have_official_links_and_no_email():
    for g in (APPLE, GOOGLE, PAYPAL, MICROSOFT, AMAZON):
        assert g.url.startswith("https://") and "official page" in g.checked and not g.contact_business
    assert CARD_READER.contact_business and DIRECT.contact_business
