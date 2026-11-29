"""LLM layer: one small interface, so the agent doesn't care which provider is behind it.

The agent keeps the conversation in OUR format (a list of Message objects).
Each client converts that to its provider's format. Swapping Gemini for
Claude or OpenAI means writing one new class here, nothing else changes.
That's also what lets tests use ScriptedLLM: no API key, no cost, no randomness.
"""
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Protocol

from .tools import ToolSpec


@dataclass
class ToolCall:
    name: str
    args: dict
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:12])


@dataclass
class Message:
    role: str                                   # "user" | "assistant" | "tool"
    content: str = ""
    tool_calls: list[ToolCall] = field(default_factory=list)   # assistant asking to run tools
    tool_call_id: str | None = None             # for role="tool"
    name: str | None = None                     # tool name, for role="tool"
    result: dict | None = None                  # tool output, for role="tool"
    raw: Any = None                             # provider's original object (see GeminiClient)


@dataclass
class LLMReply:
    text: str
    tool_calls: list[ToolCall]
    input_tokens: int = 0
    output_tokens: int = 0
    raw: Any = None              # provider's original reply object, kept for the next request


class LLMClient(Protocol):
    def generate(self, system: str, messages: list[Message], tools: list[ToolSpec]) -> LLMReply: ...


class LLMError(RuntimeError):
    pass


# --------------------------------------------------------------------------- Gemini

def should_retry(exc: Exception) -> bool:
    """Retry brief overloads (500/503/504) and per-minute rate limits.
    Never retry a used-up DAILY quota: it can't succeed and only wastes time."""
    code = getattr(exc, "code", None)
    if code in (500, 503, 504):
        return True
    if code == 429:
        text = str(exc).lower()
        return "per day" not in text and "perday" not in text
    return False


class GeminiClient:
    """Google Gemini via the google-genai SDK, with automatic function calling DISABLED:
    we run the tool loop ourselves so we can enforce limits, log every step and apply guardrails."""

    RETRIES = 2     # every attempt counts against the quota, so retry once at most

    def __init__(self, api_key: str, model: str = "gemini-3.5-flash", temperature: float = 0.2,
                 timeout_s: int = 30):
        from google import genai
        from google.genai import types

        if not api_key:
            raise LLMError("GEMINI_API_KEY is not set. Copy .env.example to .env and add your key.")
        # Always set a timeout: an overloaded model must fail fast, never hang the customer's chat.
        self._client = genai.Client(api_key=api_key, http_options=types.HttpOptions(timeout=timeout_s * 1000))
        self._t = types
        self.model = model
        self.temperature = temperature

    def _tools(self, tools: list[ToolSpec]):
        t = self._t
        return [t.Tool(function_declarations=[
            t.FunctionDeclaration(name=s.name, description=s.description, parameters_json_schema=s.parameters)
            for s in tools
        ])]

    def _contents(self, messages: list[Message]):
        t = self._t
        out = []
        for m in messages:
            if m.role == "user":
                out.append(t.Content(role="user", parts=[t.Part(text=m.content)]))
            elif m.role == "assistant":
                # Re-send the model's own Content object untouched: newer Gemini models attach
                # "thought signatures" to function calls and reject the request if they are missing.
                if m.raw is not None:
                    out.append(m.raw)
                else:
                    parts = [t.Part(text=m.content)] if m.content else []
                    parts += [t.Part(function_call=t.FunctionCall(id=c.id, name=c.name, args=c.args))
                              for c in m.tool_calls]
                    out.append(t.Content(role="model", parts=parts))
            elif m.role == "tool":
                part = t.Part(function_response=t.FunctionResponse(id=m.tool_call_id, name=m.name, response=m.result))
                # consecutive tool results go into one turn, like the model's parallel calls
                if out and out[-1].role == "user" and out[-1].parts and out[-1].parts[0].function_response:
                    out[-1].parts.append(part)
                else:
                    out.append(t.Content(role="user", parts=[part]))
        return out

    def generate(self, system: str, messages: list[Message], tools: list[ToolSpec]) -> LLMReply:
        from google.genai import errors

        t = self._t
        config = t.GenerateContentConfig(
            system_instruction=system,
            tools=self._tools(tools),
            automatic_function_calling=t.AutomaticFunctionCallingConfig(disable=True),
            temperature=self.temperature,
        )
        for attempt in range(self.RETRIES):
            try:
                resp = self._client.models.generate_content(
                    model=self.model, contents=self._contents(messages), config=config)
                break
            except (errors.ServerError, errors.ClientError) as exc:
                if not should_retry(exc) or attempt == self.RETRIES - 1:
                    raise LLMError(f"Gemini API error: {exc}") from exc
                time.sleep(2 ** attempt)        # short backoff before the single retry

        candidate = resp.candidates[0] if resp.candidates else None
        content = candidate.content if candidate else None
        parts = (content.parts or []) if content else []
        text = "".join(p.text for p in parts if p.text and not p.thought)
        calls = [ToolCall(name=p.function_call.name, args=dict(p.function_call.args or {}),
                          id=p.function_call.id or uuid.uuid4().hex[:12])
                 for p in parts if p.function_call]
        usage = resp.usage_metadata
        return LLMReply(text=text.strip(), tool_calls=calls,
                        input_tokens=(usage.prompt_token_count or 0) if usage else 0,
                        output_tokens=(usage.candidates_token_count or 0) if usage else 0,
                        raw=content)


# --------------------------------------------------------------------------- test double

class ScriptedLLM:
    """Plays back pre-written replies. Each item is either a string (final answer)
    or a list of (tool_name, args) tuples (tool calls). Records what it was sent."""

    def __init__(self, script: list):
        self.script = list(script)
        self.calls: list[list[Message]] = []

    def generate(self, system: str, messages: list[Message], tools: list[ToolSpec]) -> LLMReply:
        self.calls.append(list(messages))
        self.last_system = system
        if not self.script:
            raise AssertionError("ScriptedLLM ran out of replies")
        step = self.script.pop(0)
        if isinstance(step, str):
            return LLMReply(text=step, tool_calls=[])
        return LLMReply(text="", tool_calls=[ToolCall(name=n, args=a) for n, a in step])
