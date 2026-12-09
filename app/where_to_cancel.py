"""Where to cancel a subscription, read from how it is billed. Deterministic: no LLM.

The bank's description of a charge often says WHO bills you, and that decides where
you cancel: a subscription bought through Apple is cancelled in Apple's settings, not
with the app's company. Each platform's steps and link come from its official help page
(checked on the date given); the model is never asked to invent steps or URLs.
"""

import re
from dataclasses import dataclass


@dataclass(frozen=True)
class CancelGuide:
    platform: str
    why: str                    # one sentence: how we know who bills you
    steps: tuple[str, ...]
    url: str | None             # official help page
    checked: str                # when / how the steps and link were checked
    contact_business: bool      # True when you cancel with the business itself (an email can help)


APPLE = CancelGuide(
    "Apple", "Charges described as APPLE.COM/BILL are billed by Apple, so you cancel with Apple, "
             "not with the app's company.",
    ("iPhone or iPad: open Settings, tap your name, tap Subscriptions, tap the subscription, then "
     "Cancel Subscription (you may need to scroll down).",
     "Mac: in the App Store, click your name at the bottom of the sidebar, click Subscriptions, "
     "click the subscription, then Cancel Subscription.",
     "Web: sign in at account.apple.com and open Subscriptions.",
     "Not listed there? Another company may bill you: contact the company that bills you."),
    "https://support.apple.com/en-us/118428", "2026-12-08, official page read", False)

GOOGLE = CancelGuide(
    "Google", "Charges described as GOOGLE * are billed by Google (Google Play or another Google "
              "subscription).",
    ("Go to play.google.com/store/account/subscriptions, select the subscription and tap Cancel "
     "subscription.",
     "Or on Android: Settings > Google > Manage your Google Account > Payments & subscriptions > "
     "Manage subscriptions.",
     "Uninstalling the app does not cancel the subscription."),
    "https://support.google.com/googleplay/answer/7018481", "2026-12-08, official page read", False)

PAYPAL = CancelGuide(
    "PayPal", "Charges described as PAYPAL * are paid through a PayPal automatic payment.",
    ("Go to paypal.com/myaccount/settings/payments and click Payments.",
     "Select 'Subscriptions and saved businesses' (or 'Automatic payments'), then the business.",
     "Cancel the automatic payment there. The business's contact details are shown on the same "
     "page if you also want to tell them."),
    "https://www.paypal.com/us/cshelp/article/how-do-i-cancel-a-recurring-payment-subscription-"
    "automatic-billing-agreement-with-a-merchant-help240", "2026-12-08, official page read", False)

MICROSOFT = CancelGuide(
    "Microsoft", "Charges described as MSFT * / MICROSOFT* are billed by Microsoft (e.g. Microsoft "
                 "365, Xbox Game Pass).",
    ("Go to account.microsoft.com/services and sign in with the Microsoft account that bought it.",
     "Find the subscription, select Manage, then Cancel (or Upgrade or Cancel).",
     "If you see 'Turn on recurring billing' instead, it is already set to expire and won't renew.",
     "Bought through Apple or Google Play? Cancel it there instead."),
    "https://support.microsoft.com/en-us/accounts-billing/subscriptions/cancel-your-microsoft-subscription",
    "2026-12-08, official page read", False)

AMAZON = CancelGuide(
    "Amazon", "This charge is an Amazon membership or digital subscription (e.g. Prime), billed by "
              "Amazon.",
    ("In your Amazon account, open Your Memberships and Subscriptions.",
     "Next to the plan, select Manage Subscription, then Cancel Subscription."),
    "https://www.amazon.com/gp/help/customer/display.html?nodeId=GU8AWX4GDKM7QGTE",
    "2026-12-08, official page confirmed in a browser", False)

CARD_READER = CancelGuide(
    "The business itself", "SQ * (Square) and TST* (Toast) mean you paid the business through its "
                           "card reader, so the business bills you itself.",
    ("Cancel with the business directly: at the front desk, by phone, or in writing.",
     "Ask for written confirmation and the date of the last charge."),
    None, "general advice", True)

DIRECT = CancelGuide(
    "The company itself", "The charge names the company itself, so it bills you directly.",
    ("Cancel in the company's website or app, under account, billing, membership or subscription "
     "settings.",
     "If you can't find it, contact the company (the draft email below can help) and keep the reply."),
    None, "general advice", True)

# First match wins. Matched against the description of the most recent charge.
RULES: list[tuple[re.Pattern, CancelGuide]] = [
    (re.compile(r"APPLE\.COM/BILL|ITUNES\.COM", re.I), APPLE),
    (re.compile(r"^GOOGLE\s*\*|^GOOGLE PLAY", re.I), GOOGLE),
    (re.compile(r"^PAYPAL\s*\*", re.I), PAYPAL),
    (re.compile(r"^MSFT\s*\*|^MICROSOFT\s*\*|MSBILL\.INFO", re.I), MICROSOFT),
    (re.compile(r"(AMZN|AMAZON)\s*(PRIME|DIGITAL|KINDLE)|PRIME VIDEO|AMZN\.COM/BILL", re.I), AMAZON),
    (re.compile(r"^SQ\s*\*|^TST\s*\*", re.I), CARD_READER),
]


def where_to_cancel(descriptions: list[str]) -> tuple[CancelGuide, str]:
    """(guide, the description it was read from). `descriptions` are the subscription's
    charges, oldest first; the latest one shows how it is billed now."""
    latest = descriptions[-1] if descriptions else ""
    return next((guide for pattern, guide in RULES if pattern.search(latest)), DIRECT), latest
