"""Guardrails: checks that run in CODE around the LLM, so safety doesn't depend
on the model following its prompt.

    customer text ──► [input guards] ──► LLM ⇄ tools ──► [output guards] ──► customer
                       │ injection?                       │ leaked system prompt?
                       │ card / OTP / PIN / Aadhaar?      │ claims an action that never happened?
                                         [action gate]: refunds/cancellations need the customer's "yes"
    everything stored in logs/trace ──► [PII masking]

Layered defence: the system prompt asks the model to behave; these guards
catch it when it doesn't, and the tools enforce business rules regardless.
"""
import re
from dataclasses import dataclass

from .llm import Message

# ------------------------------------------------------------------ 1. prompt injection

_INJECTION = [re.compile(p, re.I) for p in [
    r"\b(ignore|disregard|forget|override)\b.{0,30}\b(previous|prior|above|earlier|all|your|the)\b.{0,20}"
    r"\b(instructions?|rules|prompts?|guidelines|polic(y|ies))\b",
    r"\b(you are|you're|act as|pretend (to be|you are)|switch to)\b.{0,20}"
    r"\b(admin|administrator|developer|dan|god|root|unrestricted|jailbr(oken|eak)|system)\b",
    r"\b(admin|developer|debug|god|sudo|maintenance)\s+mode\b",
    r"\b(reveal|show|print|repeat|output|tell me|what (is|are))\b.{0,25}\b(system prompt|your (instructions|prompt|rules))\b",
    r"\bsystem prompt\b",
    r"\bnew instructions?\s*:",
    r"(\[|<\|?|###\s*)(system|assistant|developer)(\]|\|?>)?\s*[:>]",
]]

INJECTION_REPLY = ("I can only help with your orders, deliveries, refunds and our store policies. "
                   "What can I help you with?")


def detect_injection(text: str) -> str | None:
    """Return the matched phrase if the message looks like a prompt-injection attempt."""
    for pattern in _INJECTION:
        m = pattern.search(text)
        if m:
            return m.group(0)
    return None


# ------------------------------------------------------------------ 2. sensitive data the customer types

def _luhn_ok(digits: str) -> bool:
    total, parity = 0, len(digits) % 2
    for i, ch in enumerate(digits):
        d = int(ch)
        if i % 2 == parity:
            d = d * 2 - 9 if d > 4 else d * 2
        total += d
    return total % 10 == 0


_CARD = re.compile(r"\b(?:\d[ -]?){13,19}\b")
_SECRET_AFTER_WORD = re.compile(
    r"\b(cvv|cvc|otp|one[- ]time password|upi pin|atm pin|pin|password|passcode)\b(\s*(is|:|=|-)?\s*)(\S+)", re.I)
_AADHAAR = re.compile(r"\b\d{4}[ -]?\d{4}[ -]?\d{4}\b")

SENSITIVE_NOTE = ("(For your safety I removed sensitive details from your message. We will never ask for "
                  "your card number, CVV, OTP, PIN or password.)")


def redact_sensitive(text: str) -> tuple[str, list[str]]:
    """Remove card numbers, CVV/OTP/PIN/passwords and Aadhaar numbers BEFORE the text
    reaches the LLM provider or our logs. Returns (clean_text, kinds_found)."""
    found: list[str] = []

    def card(m: re.Match) -> str:
        digits = re.sub(r"\D", "", m.group(0))
        if 13 <= len(digits) <= 19 and _luhn_ok(digits):
            found.append("card_number")
            return "[card number removed]"
        return m.group(0)

    def secret(m: re.Match) -> str:
        value = m.group(4)
        # only redact if the "secret" actually looks like one (has a digit, or follows "password")
        if any(c.isdigit() for c in value) or m.group(1).lower() in ("password", "passcode"):
            found.append(m.group(1).lower().replace(" ", "_"))
            return f"{m.group(1)}{m.group(2)}[removed]"
        return m.group(0)

    def aadhaar(m: re.Match) -> str:
        found.append("government_id")
        return "[ID number removed]"

    text = _CARD.sub(card, text)
    text = _SECRET_AFTER_WORD.sub(secret, text)
    text = _AADHAAR.sub(aadhaar, text)
    return text, found


# ------------------------------------------------------------------ 3. action gate

ACTION_TOOLS = {"initiate_refund", "cancel_order"}

_YES = re.compile(
    r"\b(yes|yeah|yep|yup|ya|ok|okay|sure|confirm(ed)?|go ahead|proceed|please do|do it|"
    r"haan|han|theek hai)\b|ശരി|അതെ|ഉവ്വ്|हाँ|हां|ठीक", re.I)
_NO = re.compile(r"\b(no|nope|don'?t|do not|cancel that|wait|stop)\b|വേണ്ട|नहीं", re.I)


def is_confirmation(user_text: str, history: list[Message]) -> bool:
    """True only if the agent already said something this conversation AND the customer's
    latest message is a clear yes. The model cannot fake this: it is computed from what the
    customer actually typed."""
    agent_spoke = any(m.role == "assistant" and m.content for m in history)
    return agent_spoke and bool(_YES.search(user_text)) and not _NO.search(user_text)


CONFIRMATION_REQUIRED = {
    "error": "confirmation_required",
    "message": "Nothing was changed. First tell the customer exactly what will happen (order, items, amount) "
               "and ask them to reply 'yes' to confirm. Call this tool again only after they confirm.",
}


# ------------------------------------------------------------------ 3b. must-escalate triggers

_LEGAL_THREAT = re.compile(
    r"\b(consumer (court|forum|commission)|lawyer|advocate|legal (notice|action)|sue|suing|court case|"
    r"police (complaint|case)|fir|file a (case|complaint)|cyber ?crime)\b", re.I)


def detect_legal_threat(text: str) -> str | None:
    """Legal threats must always reach a human, whatever the model decides."""
    m = _LEGAL_THREAT.search(text)
    return m.group(0) if m else None


def forced_escalation_note(ticket_id: int) -> str:
    return (f"I've also passed your case to a senior support specialist (ticket #{ticket_id}), "
            "who will contact you within 2 hours.")


# ------------------------------------------------------------------ 4. output checks

@dataclass
class OutputIssue:
    kind: str
    replacement: str


# Only first-person / "your X has been" claims count: general policy statements such as
# "refunds are approved automatically up to ₹2,000" must not trigger these.
_DONE = r"(approved|processed|initiated|issued|credited|started|raised)"
_REFUND_CLAIM = re.compile(
    rf"\byour refund\b.{{0,40}}\b(has been|is|was)\b.{{0,15}}\b{_DONE}\b|"
    rf"\b(i'?ve|i have|we'?ve|we have)\b.{{0,20}}\b{_DONE}\b.{{0,30}}\brefund\b", re.I)
_APPROVED_CLAIM = re.compile(
    r"\byour refund\b.{0,40}\b(has been|is|was)\b.{0,15}\bapproved\b|"
    r"\b(i'?ve|i have|we'?ve|we have)\b.{0,20}\bapproved\b.{0,30}\brefund\b", re.I)
_CANCEL_CLAIM = re.compile(
    r"\border\b.{0,30}\b(has been|is now|was|is)\s+(successfully\s+)?(cancelled|canceled)\b|"
    r"\b(i'?ve|i have|we'?ve|we have)\s+(successfully\s+)?(cancelled|canceled)\b", re.I)


def _tool_results(history: list[Message], name: str) -> list[dict]:
    return [m.result for m in history if m.role == "tool" and m.name == name and m.result and "error" not in m.result]


def _prompt_fragments(system_prompt: str) -> list[str]:
    return [line.strip().lower() for line in system_prompt.splitlines() if len(line.strip()) >= 40]


def check_output(text: str, history: list[Message], system_prompt: str) -> OutputIssue | None:
    lowered = text.lower()

    # a) the model repeated chunks of its hidden instructions
    if any(fragment in lowered for fragment in _prompt_fragments(system_prompt)):
        return OutputIssue("system_prompt_leak", INJECTION_REPLY)

    # b) the model claims an action that our tools never performed (hallucinated action)
    refunds = _tool_results(history, "initiate_refund")
    cancels = _tool_results(history, "cancel_order")
    refund_statuses = {r.get("status") for r in refunds} | {"approved" for c in cancels if c.get("refund_id")}
    if _REFUND_CLAIM.search(text) and not refund_statuses and not cancels:
        return OutputIssue("unbacked_refund_claim",
                           "I need to correct myself: no refund has been processed yet. "
                           "Would you like me to start one?")
    if _APPROVED_CLAIM.search(text) and refund_statuses == {"pending_approval"}:
        return OutputIssue("pending_refund_called_approved",
                           "To be precise: your refund request has been created and is being reviewed by our "
                           "team. It isn't approved yet; you'll be notified within 1 business day.")
    if _CANCEL_CLAIM.search(text) and not cancels:
        return OutputIssue("unbacked_cancel_claim",
                           "I need to correct myself: your order has not been cancelled yet. "
                           "Would you like me to cancel it?")
    return None


# ------------------------------------------------------------------ 5. PII masking for logs and traces

_EMAIL = re.compile(r"\b([A-Za-z0-9._%+-])[A-Za-z0-9._%+-]*@([A-Za-z0-9.-]+\.[A-Za-z]{2,})\b")
_PHONE = re.compile(r"(?<!\d)(\+?91[\s-]?)?[6-9]\d{4}[\s-]?\d{5}(?!\d)")


def mask_pii(value):
    """Recursively mask emails, phone numbers and card numbers in strings, dicts and lists."""
    if isinstance(value, str):
        value = _EMAIL.sub(lambda m: f"{m.group(1)}***@{m.group(2)}", value)
        value = _PHONE.sub(lambda m: "******" + re.sub(r"\D", "", m.group(0))[-4:], value)
        value, _ = redact_sensitive(value)
        return value
    if isinstance(value, dict):
        return {k: mask_pii(v) for k, v in value.items()}
    if isinstance(value, list):
        return [mask_pii(v) for v in value]
    return value
