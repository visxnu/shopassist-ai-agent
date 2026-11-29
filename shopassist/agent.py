"""The agent loop: the heart of the project.

    user message
        │
        ▼
    ┌─► LLM(system prompt + history + tool schemas)
    │       │
    │       ├── wants tools? ──► run each via call_tool() ──► add results to history ──┐
    │       │                                                                          │
    │       └── plain text? ──► that's the answer. Stop.                               │
    └──────────────────────────────────────────────────────────────────────────────────┘
                (at most MAX_STEPS rounds, then hand over to a human)

`run()` is a generator of events, so the API can stream progress to the UI
("Looking up order 1001...") and every step is recorded in a trace for debugging
and, later, the admin dashboard and evaluation.
"""
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from typing import Iterator

from .llm import LLMClient, LLMError, Message
from .models import Customer
from .prompts import PROMPT_VERSION, build_system_prompt
from .tools import TOOLS, ToolContext, call_tool

MAX_STEPS = 6            # LLM calls per user message; stops infinite tool loops
MAX_HISTORY = 40         # messages sent to the LLM; older turns are dropped

FALLBACK = ("Sorry, I couldn't resolve this on my own. I've passed your conversation to a support "
            "specialist{ticket}, and they'll get back to you soon.")
LLM_DOWN = "Sorry, I'm having trouble right now. Please try again in a minute."
EMPTY_REPLY = "Sorry, I didn't catch that. Could you rephrase your question?"


@dataclass
class Conversation:
    customer_id: int
    id: str = field(default_factory=lambda: uuid.uuid4().hex)
    messages: list[Message] = field(default_factory=list)
    trace: list[dict] = field(default_factory=list)       # every event, for debugging / dashboard
    input_tokens: int = 0
    output_tokens: int = 0
    created_at: datetime = field(default_factory=datetime.now)
    updated_at: datetime = field(default_factory=datetime.now)


class ConversationStore:
    """In-memory store. Fine for one server process; Phase 5 moves this to Redis/PostgreSQL."""

    def __init__(self, ttl_minutes: int = 60):
        self._items: dict[str, Conversation] = {}
        self.ttl = ttl_minutes * 60

    def create(self, customer_id: int) -> Conversation:
        self._evict()
        conv = Conversation(customer_id=customer_id)
        self._items[conv.id] = conv
        return conv

    def get(self, conv_id: str) -> Conversation | None:
        self._evict()
        return self._items.get(conv_id)

    def _evict(self) -> None:
        now = datetime.now()
        for cid in [c.id for c in self._items.values() if (now - c.updated_at).total_seconds() > self.ttl]:
            del self._items[cid]


def history_window(messages: list[Message], limit: int = MAX_HISTORY) -> list[Message]:
    """Last `limit` messages, cut at a user message, so we never send a tool
    result without the tool call that produced it (the API would reject that)."""
    if len(messages) <= limit:
        return messages
    start = len(messages) - limit
    while start < len(messages) and messages[start].role != "user":
        start += 1
    return messages[start:]


class Agent:
    def __init__(self, llm: LLMClient, max_steps: int = MAX_STEPS):
        self.llm = llm
        self.max_steps = max_steps

    def run(self, conv: Conversation, user_text: str, ctx: ToolContext) -> Iterator[dict]:
        t0 = time.perf_counter()
        turn_start = len(conv.messages)
        customer = ctx.session.get(Customer, ctx.customer_id)
        system = build_system_prompt(customer.name.split()[0] if customer else "the customer", ctx.now)
        conv.messages.append(Message(role="user", content=user_text))
        conv.updated_at = datetime.now()
        steps = 0

        def emit(event: dict) -> dict:
            event = {**event, "at": datetime.now().isoformat(timespec="milliseconds")}
            conv.trace.append(event)
            return event

        yield emit({"type": "user", "text": user_text})

        for steps in range(1, self.max_steps + 1):
            try:
                reply = self.llm.generate(system, history_window(conv.messages), TOOLS)
            except LLMError as exc:
                # roll back this turn so history never ends half-way through a tool exchange
                del conv.messages[turn_start:]
                yield emit({"type": "error", "message": LLM_DOWN, "detail": str(exc)})
                yield emit(self._done(t0, steps, conv))
                return

            conv.input_tokens += reply.input_tokens
            conv.output_tokens += reply.output_tokens
            conv.messages.append(Message(role="assistant", content=reply.text,
                                         tool_calls=reply.tool_calls, raw=reply.raw))

            if not reply.tool_calls:
                if not reply.text:   # empty reply (e.g. blocked by the provider's safety filter)
                    conv.messages[-1].raw = None
                    conv.messages[-1].content = EMPTY_REPLY
                yield emit({"type": "message", "text": conv.messages[-1].content})
                yield emit(self._done(t0, steps, conv))
                return

            for call in reply.tool_calls:
                yield emit({"type": "tool_call", "id": call.id, "name": call.name, "args": call.args})
                result = call_tool(ctx, call.name, call.args)
                conv.messages.append(Message(role="tool", tool_call_id=call.id, name=call.name, result=result))
                yield emit({"type": "tool_result", "id": call.id, "name": call.name,
                            "ok": "error" not in result, "result": result})

        # Too many steps: the model is going in circles. Hand over to a human instead of guessing.
        ticket = call_tool(ctx, "escalate_to_human", {
            "reason": f"Agent could not resolve within {self.max_steps} steps. Last message: {user_text[:300]}",
            "priority": "normal"})
        text = FALLBACK.format(ticket=f" (ticket #{ticket['ticket_id']})" if "ticket_id" in ticket else "")
        conv.messages.append(Message(role="assistant", content=text))
        yield emit({"type": "message", "text": text, "fallback": True})
        yield emit(self._done(t0, steps, conv))

    @staticmethod
    def _done(t0: float, steps: int, conv: Conversation) -> dict:
        return {"type": "done", "llm_calls": steps, "latency_ms": int((time.perf_counter() - t0) * 1000),
                "prompt_version": PROMPT_VERSION,
                "tokens": {"input": conv.input_tokens, "output": conv.output_tokens}}
