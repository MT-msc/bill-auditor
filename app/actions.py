"""Human-in-the-loop: drafting a cancellation needs the user's explicit approval.

The agent's only tool, draft_cancellation, is marked needs_approval=True (the Agents
SDK's built-in approval mechanism), so the SDK pauses the run *before* the tool runs.
The UI shows the proposed action with Approve / Reject:
  Approve -> state.approve(), the run resumes, the tool runs, the agent writes the plan.
  Reject  -> state.reject() and the run is never resumed: nothing is drafted.
Every decision is logged in the session. Nothing is ever sent.

Where to cancel comes from app/where_to_cancel.py (how the charge is billed, e.g. Apple
or PayPal), with steps and an official link written in code. The model only explains it
in a sentence or two. An email to the business is optional: draft_email() writes one only
when the user asks, and only when you cancel with the business itself (an email to an
app's maker can't cancel an Apple subscription). The user copies it and sends it themself.
"""

from dataclasses import dataclass, replace
from datetime import datetime

import pandas as pd
from agents import RunContextWrapper, RunState, ToolApprovalItem, function_tool
from pydantic import BaseModel, Field

from app.detect import Finding
from app.llm import TokenUsage, make_agent, run, usage_so_far
from app.where_to_cancel import DIRECT, CancelGuide, where_to_cancel


@dataclass
class CancelContext:
    subscription: Finding   # facts from the detector, never from the LLM
    guide: CancelGuide      # where to cancel, from how the charge is billed
    billed_as: str          # the bank description the guide was read from


@function_tool(needs_approval=True)
def draft_cancellation(ctx: RunContextWrapper[CancelContext], merchant: str) -> str:
    """Prepare a cancellation for one subscription. Runs only after the user approves."""
    c = ctx.context
    s, g = c.subscription, c.guide
    charged_to = f"; charged to={s.account}" if s.account else ""
    return (f"Approved by the user. Subscription facts: merchant={s.merchant}; price=${s.amount:.2f} "
            f"{s.period}; last charge={s.last_date}; charges seen={len(s.transaction_ids)}{charged_to}; "
            f"billed as={c.billed_as!r}. Where to cancel: {g.platform}. Why: {g.why} Now write the summary.")


class CancellationSummary(BaseModel):
    summary: str = Field(description="1-2 sentences: where to cancel this subscription and why, from the facts")


class CancellationEmail(BaseModel):
    subject: str
    email: str = Field(description="Short, polite cancellation email with [placeholders] for personal details")


@dataclass
class CancellationPlan:
    """What the user gets after approving: steps and link from code, words from the model."""
    subscription: Finding
    guide: CancelGuide
    billed_as: str
    summary: str
    subject: str | None = None  # only if the user asks for an email (draft_email)
    email: str | None = None

    @property
    def merchant(self) -> str:
        return self.subscription.merchant

    @property
    def email_can_help(self) -> bool:
        """You cancel with the business itself, so an email to it is one way to do it."""
        return self.guide.contact_business


CANCEL_AGENT = make_agent(
    "Cancellation helper",
    instructions=(
        "The user wants to cancel a subscription. First call draft_cancellation with the "
        "merchant name; it only runs if the user approves. When it returns the facts, write a "
        "1-2 sentence summary of where to cancel and why (e.g. 'This is billed by Apple, so "
        "cancel it in your Apple subscriptions, not with the app's company'), mentioning the "
        "card or account if given. The step-by-step instructions and the official link are "
        "shown to the user separately: do not repeat them. Use only the facts from the tool. "
        "Do not invent URLs, phone numbers, account numbers or policies."
    ),
    output_type=CancellationSummary,
    tools=[draft_cancellation],
    tool_choice="required",
)

EMAIL_AGENT = make_agent(
    "Cancellation email writer",
    instructions=(
        "Write a short, polite email from a customer asking a business to cancel their "
        "subscription and stop all future charges, and to confirm the cancellation in writing. "
        "Use the facts given (merchant, price, last charge). Use placeholders like [Your name], "
        "[Account email] and [Last 4 digits of card] for personal details. Do not invent URLs, "
        "phone numbers, account numbers or policies. It is a draft: never say it was sent."
    ),
    output_type=CancellationEmail,
)


@dataclass
class PendingAction:
    """A paused run waiting for the user's decision."""
    subscription: Finding
    guide: CancelGuide
    billed_as: str
    tool_name: str
    arguments: str
    state: RunState
    item: ToolApprovalItem
    counted: tuple[int, int, int]  # usage already recorded for this run


@dataclass
class Decision:
    time: str
    merchant: str
    action: str
    decision: str  # approved | rejected | cancelled | requested


def guide_for(subscription: Finding, transactions: pd.DataFrame | None) -> tuple[CancelGuide, str]:
    """Where to cancel, from the descriptions of the subscription's charges (latest last)."""
    if transactions is None:
        return DIRECT, ""
    rows = transactions[transactions.id.isin(subscription.transaction_ids)].sort_values(["date", "id"])
    return where_to_cancel(rows.raw_description.tolist())


def propose_cancellation(subscription: Finding, usage: TokenUsage,
                         transactions: pd.DataFrame | None = None) -> PendingAction:
    """Ask the agent to cancel; it stops at the approval gate before doing anything."""
    guide, billed_as = guide_for(subscription, transactions)
    result = run(CANCEL_AGENT, f"Please help me cancel my {subscription.merchant} subscription.",
                 usage, step="cancel: propose", context=CancelContext(subscription, guide, billed_as))
    if not result.interruptions:
        raise RuntimeError("The agent did not ask for approval, so nothing was drafted.")
    item = result.interruptions[0]
    return PendingAction(subscription, guide, billed_as, item.tool_name, item.arguments, result.to_state(),
                         item, usage_so_far(result))


def approve(pending: PendingAction, usage: TokenUsage, log: list[Decision]) -> CancellationPlan:
    pending.state.approve(pending.item)
    log.append(_decision(pending, "approved"))
    result = run(CANCEL_AGENT, pending.state, usage, step="cancel: draft after approval",
                 already_counted=pending.counted)
    return CancellationPlan(pending.subscription, pending.guide, pending.billed_as, result.final_output.summary)


def draft_email(plan: CancellationPlan, usage: TokenUsage, log: list[Decision]) -> CancellationPlan:
    """Optional, only when the user asks: an email asking the business to cancel. Refused for
    platform billing (Apple, Google Play, ...), where only the platform can cancel."""
    if not plan.email_can_help:
        raise ValueError(f"No email needed: {plan.merchant} is cancelled with {plan.guide.platform}.")
    s = plan.subscription
    facts = (f"Merchant: {s.merchant}. Price: ${s.amount:.2f} {s.period}. Last charge: {s.last_date}. "
             f"It appears on my statement as {plan.billed_as or s.merchant!r}.")
    result = run(EMAIL_AGENT, facts, usage, step="cancel: optional email")
    log.append(Decision(datetime.now().strftime("%H:%M:%S"), s.merchant, "draft a cancellation email (optional)",
                        "requested"))
    return replace(plan, subject=result.final_output.subject, email=result.final_output.email)


def reject(pending: PendingAction, log: list[Decision]) -> None:
    pending.state.reject(pending.item)  # the run is not resumed, so the tool never runs
    log.append(_decision(pending, "rejected"))


def _decision(pending: PendingAction, decision: str) -> Decision:
    return Decision(datetime.now().strftime("%H:%M:%S"), pending.subscription.merchant,
                    f"{pending.tool_name}({pending.arguments})", decision)
