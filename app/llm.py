"""Shared LLM setup: which model, privacy settings, and token accounting."""

import asyncio
import json
import os
import threading
from dataclasses import dataclass, field

from agents import Agent, ModelSettings, Runner, set_tracing_disabled
from agents.models import get_default_model_settings
from dotenv import load_dotenv

load_dotenv()  # local dev only: reads OPENAI_API_KEY from .env (Cloud Run uses real env vars)

MODEL = os.getenv("OPENAI_MODEL", "gpt-5.4-mini")
# Dollars per 1M (input, output) tokens, for the cost estimate shown before an audit.
# Approximate (third-party sources, not confirmed on OpenAI's pricing page).
PRICES = {"gpt-5.4-mini": (0.75, 4.50), "gpt-5.4-nano": (0.20, 1.25), "gpt-5.6-luna": (0.20, 1.20)}

# Privacy: don't upload agent traces (they would contain transactions), and ask
# OpenAI not to store responses for later retrieval.
set_tracing_disabled(True)
MODEL_SETTINGS = get_default_model_settings(MODEL).resolve(ModelSettings(store=False))


@dataclass
class TokenUsage:
    """Running total of LLM usage for one user task (audit, question, or approval)."""
    llm_calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    steps: list[str] = field(default_factory=list)

    def add(self, step: str, calls: int, input_tokens: int, output_tokens: int) -> None:
        self.llm_calls += calls
        self.input_tokens += input_tokens
        self.output_tokens += output_tokens
        self.steps.append(f"{step}: {input_tokens} in / {output_tokens} out")

    def merge(self, other: "TokenUsage") -> None:
        """Add the usage of a sub-task (e.g. one PDF read in its own thread)."""
        self.llm_calls += other.llm_calls
        self.input_tokens += other.input_tokens
        self.output_tokens += other.output_tokens
        self.steps += other.steps

    def summary(self) -> str:
        return (f"{self.llm_calls} LLM calls · {self.input_tokens:,} input + "
                f"{self.output_tokens:,} output tokens")


def make_agent(name: str, instructions: str, output_type=None, tools=(), **settings) -> Agent:
    return Agent(
        name=name,
        instructions=instructions,
        model=MODEL,
        model_settings=MODEL_SETTINGS.resolve(ModelSettings(**settings)),
        output_type=output_type,
        tools=list(tools),
    )


# One background event loop for every LLM call. The web server runs each call in a worker
# thread (asyncio.to_thread), but the shared OpenAI client must always be used from the same loop.
_LOOP = asyncio.new_event_loop()
threading.Thread(target=_LOOP.run_forever, daemon=True, name="llm-loop").start()


def run(agent: Agent, input, usage: TokenUsage, step: str, context=None, max_turns: int = 6,
        already_counted: tuple[int, int, int] = (0, 0, 0)):
    """Run an agent to completion (thread-safe) and add its token usage to `usage`.

    A run resumed from a RunState reports usage *including* the earlier part of the run;
    pass that earlier part as `already_counted` so it is not counted twice."""
    coro = Runner.run(agent, input, context=context, max_turns=max_turns)
    result = asyncio.run_coroutine_threadsafe(coro, _LOOP).result()
    u = result.context_wrapper.usage
    calls, tokens_in, tokens_out = (u.requests - already_counted[0], u.input_tokens - already_counted[1],
                                    u.output_tokens - already_counted[2])
    usage.add(step, calls, tokens_in, tokens_out)
    # One JSON line per run so token costs show up in Cloud Run logs (never user data).
    print(json.dumps({"event": "llm_usage", "step": step, "model": MODEL, "requests": calls,
                      "input_tokens": tokens_in, "output_tokens": tokens_out}), flush=True)
    return result


def usage_so_far(result) -> tuple[int, int, int]:
    u = result.context_wrapper.usage
    return u.requests, u.input_tokens, u.output_tokens
