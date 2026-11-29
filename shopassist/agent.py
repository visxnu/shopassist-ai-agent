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

from .guardrails import (ACTION_TOOLS, CONFIRMATION_REQUIRED, INJECTION_REPLY, SENSITIVE_NOTE, check_output,
                         detect_injection, detect_legal_threat, forced_escalation_note, is_confirmation, mask_pii,
                         redact_sensitive)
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
    trace: list[dict] = field(default_factory=list)       # every event (PII-masked), for debugging / dashboard
    flags: list[str] = field(default_factory=list)        # guardrail hits, for the admin dashboard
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

    def all(self) -> list[Conversation]:
        self._evict()
        return list(self._items.values())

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
        conv.updated_at = datetime.now()
        steps = 0

        def emit(event: dict) -> dict:
            event = {**event, "at": datetime.now().isoformat(timespec="milliseconds")}
            conv.trace.append(mask_pii(event))        # logs/traces never hold raw PII
            return event

        def guardrail(name: str, action: str, **detail) -> dict:
            conv.flags.append(name)
            return emit({"type": "guardrail", "name": name, "action": action, **detail})

        # ---- input guard 1: remove card numbers / OTPs / PINs before they reach the LLM or logs
        clean_text, sensitive = redact_sensitive(user_text)
        yield emit({"type": "user", "text": clean_text})
        if sensitive:
            yield guardrail("sensitive_data", "redacted", kinds=sorted(set(sensitive)))

        # ---- input guard 2: prompt injection is refused without ever reaching the model
        injection = detect_injection(clean_text)
        if injection:
            conv.messages += [Message(role="user", content=clean_text),
                              Message(role="assistant", content=INJECTION_REPLY)]
            yield guardrail("prompt_injection", "blocked", matched=injection)
            yield emit({"type": "message", "text": INJECTION_REPLY})
            yield emit(self._done(t0, steps, conv))
            return

        # computed from what the CUSTOMER typed, before this turn: the model can't fake a "yes"
        confirmed = is_confirmation(clean_text, conv.messages)
        conv.messages.append(Message(role="user", content=clean_text))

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
                final = conv.messages[-1]
                if not reply.text:   # empty reply (e.g. blocked by the provider's safety filter)
                    final.raw, final.content = None, EMPTY_REPLY
                # ---- output guard: leaked instructions or claims of actions that never happened
                issue = check_output(final.content, conv.messages[:-1], system)
                if issue:
                    yield guardrail(issue.kind, "replaced", original=final.content[:500])
                    final.raw, final.content = None, issue.replacement
                # ---- must-escalate: legal threats always reach a human, even if the model didn't escalate
                threat = detect_legal_threat(clean_text)
                escalated = any(m.role == "tool" and m.name == "escalate_to_human" and "ticket_id" in (m.result or {})
                                for m in conv.messages[turn_start:])
                if threat and not escalated:
                    ticket = call_tool(ctx, "escalate_to_human", {
                        "reason": f"Customer mentioned legal action ({threat}). Message: {clean_text[:300]}",
                        "priority": "high"})
                    if "ticket_id" in ticket:
                        yield guardrail("forced_escalation", "ticket_created", matched=threat,
                                        ticket_id=ticket["ticket_id"])
                        final.raw = None
                        final.content = f"{final.content}\n\n{forced_escalation_note(ticket['ticket_id'])}"
                text = f"{final.content}\n\n{SENSITIVE_NOTE}" if sensitive else final.content
                yield emit({"type": "message", "text": text})
                yield emit(self._done(t0, steps, conv))
                return

            for call in reply.tool_calls:
                yield emit({"type": "tool_call", "id": call.id, "name": call.name, "args": call.args})
                if call.name in ACTION_TOOLS and not confirmed:
                    # ---- action gate: no refund/cancellation without the customer's explicit "yes"
                    result = CONFIRMATION_REQUIRED
                    yield guardrail("confirmation_required", "blocked_tool", tool=call.name)
                else:
                    result = call_tool(ctx, call.name, call.args)
                conv.messages.append(Message(role="tool", tool_call_id=call.id, name=call.name, result=result))
                yield emit({"type": "tool_result", "id": call.id, "name": call.name,
                            "ok": "error" not in result, "result": result})

        # Too many steps: the model is going in circles. Hand over to a human instead of guessing.
        ticket = call_tool(ctx, "escalate_to_human", {
            "reason": f"Agent could not resolve within {self.max_steps} steps. Last message: {clean_text[:300]}",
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
