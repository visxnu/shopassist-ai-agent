from shopassist.agent import EMPTY_REPLY, LLM_DOWN, Agent, Conversation, history_window
from shopassist.llm import GeminiClient, LLMError, LLMReply, Message, ScriptedLLM, ToolCall
from shopassist.models import Order, Refund, Ticket
from shopassist.tools import TOOLS, cancel_order


def run(agent, conv, text, ctx):
    return list(agent.run(conv, text, ctx))


def test_answer_without_tools(anjali):
    llm = ScriptedLLM(["Hi Anjali! How can I help?"])
    events = run(Agent(llm), Conversation(customer_id=1), "hello", anjali)
    assert [e["type"] for e in events] == ["user", "message", "done"]
    assert events[1]["text"] == "Hi Anjali! How can I help?"
    assert "talking to Anjali" in llm.last_system and "29 Nov 2026" in llm.last_system


def test_tool_loop_feeds_results_back_to_the_model(anjali):
    llm = ScriptedLLM([[("track_shipment", {"order_id": 1003})], "It's with BlueDart, arriving 1 Dec."])
    conv = Conversation(customer_id=1)
    events = run(Agent(llm), conv, "where is my watch?", anjali)

    assert [e["type"] for e in events] == ["user", "tool_call", "tool_result", "message", "done"]
    assert events[2]["ok"] and events[2]["result"]["status"] == "shipped"
    # second LLM call saw: user, assistant(tool call), tool(result)
    assert [m.role for m in llm.calls[1]] == ["user", "assistant", "tool"]
    assert llm.calls[1][2].result["carrier"]
    assert events[-1]["llm_calls"] == 2


def test_multi_step_refund_flow_changes_the_database(anjali, session):
    llm = ScriptedLLM([
        [("get_order", {"order_id": 1001})],
        "I can refund ₹1,798 for the earbuds and cable. Shall I go ahead?",
    ])
    agent, conv = Agent(llm), Conversation(customer_id=1)
    run(agent, conv, "earbuds broken, refund please (order 1001)", anjali)
    assert session.query(Refund).count() == 0            # nothing happens before the customer confirms

    llm.script = [[("initiate_refund", {"order_id": 1001, "reason": "Earbuds broken"})], "Done! Refund approved."]
    events = run(agent, conv, "yes please", anjali)
    assert events[2]["result"]["status"] == "approved"
    assert session.query(Refund).count() == 1
    # memory: the second turn's first LLM call contained the whole first turn
    assert [m.role for m in llm.calls[-2]][:4] == ["user", "assistant", "tool", "assistant"]


def test_tool_errors_are_passed_to_the_model_not_raised(anjali):
    llm = ScriptedLLM([[("get_order", {"order_id": 1005})], "I couldn't find that order on your account."])
    events = run(Agent(llm), Conversation(customer_id=1), "show order 1005", anjali)
    assert events[2]["ok"] is False and events[2]["result"]["error"] == "order_not_found"


def test_parallel_tool_calls(anjali):
    llm = ScriptedLLM([[("get_order", {"order_id": 1001}), ("search_policy", {"query": "refund timeline"})], "ok"])
    events = run(Agent(llm), Conversation(customer_id=1), "refund info for 1001", anjali)
    assert [e["name"] for e in events if e["type"] == "tool_result"] == ["get_order", "search_policy"]


def test_step_limit_escalates_to_human(anjali, session):
    llm = ScriptedLLM([[("list_my_orders", {})]] * 3)
    events = run(Agent(llm, max_steps=3), Conversation(customer_id=1), "something confusing", anjali)
    final = [e for e in events if e["type"] == "message"][0]
    assert final["fallback"] and "ticket #" in final["text"]
    assert session.query(Ticket).count() == 1


def test_llm_failure_rolls_back_the_turn(anjali):
    class Broken:
        def generate(self, *a):
            raise LLMError("503 overloaded")

    conv = Conversation(customer_id=1)
    events = run(Agent(Broken()), conv, "hello", anjali)
    assert events[1] == {**events[1], "type": "error", "message": LLM_DOWN}
    assert conv.messages == []          # history is clean, the user can simply retry


def test_empty_model_reply_gets_a_safe_message(anjali):
    events = run(Agent(ScriptedLLM([""])), Conversation(customer_id=1), "hmm", anjali)
    assert events[1]["text"] == EMPTY_REPLY


def test_history_window_never_starts_with_a_tool_result():
    msgs = []
    for i in range(30):
        msgs += [Message("user", f"q{i}"), Message("assistant", tool_calls=[ToolCall("x", {})]),
                 Message("tool", name="x", result={}), Message("assistant", f"a{i}")]
    window = history_window(msgs, limit=10)
    assert len(window) <= 10 and window[0].role == "user"


def test_cancel_unshipped_order(rahul, session):
    r = cancel_order(rahul, 1006, reason="Ordered by mistake")
    assert r["status"] == "cancelled" and "Cash on Delivery" in r["message"]
    assert session.get(Order, 1006).status == "cancelled"
    assert cancel_order(rahul, 1006)["error"] == "already_cancelled"
    assert cancel_order(rahul, 1005)["error"] == "already_shipped"


# --------------------------------------------------------------- Gemini retry rules (no network)

def _api_error(code, message):
    from google.genai import errors
    cls = errors.ServerError if code >= 500 else errors.ClientError
    return cls(code, {"error": {"code": code, "message": message, "status": "X"}})


def test_retry_rules():
    from shopassist.llm import should_retry
    assert should_retry(_api_error(504, "Deadline expired"))
    assert should_retry(_api_error(503, "overloaded"))
    assert should_retry(_api_error(429, "Generate content requests per minute limit exceeded"))
    assert not should_retry(_api_error(429, "Generate content requests per day limit exceeded on Free Tier"))
    assert not should_retry(_api_error(400, "bad request"))
    assert not should_retry(_api_error(404, "model not found"))


def test_gemini_client_gives_up_after_one_retry(monkeypatch):
    import pytest
    g = GeminiClient(api_key="test-key-not-used")
    calls = []

    def boom(**kw):
        calls.append(1)
        raise _api_error(504, "Deadline expired")

    monkeypatch.setattr(g._client.models, "generate_content", boom)
    monkeypatch.setattr("shopassist.llm.time.sleep", lambda s: None)
    with pytest.raises(LLMError):
        g.generate("sys", [Message("user", "hi")], TOOLS)
    assert len(calls) == 2

    calls.clear()
    monkeypatch.setattr(g._client.models, "generate_content",
                        lambda **kw: calls.append(1) or (_ for _ in ()).throw(_api_error(429, "requests per day")))
    with pytest.raises(LLMError):
        g.generate("sys", [Message("user", "hi")], TOOLS)
    assert len(calls) == 1          # daily quota: no pointless retry


# --------------------------------------------------------------- Gemini message conversion (no network)

def test_gemini_conversion_groups_tool_results_and_reuses_raw():
    g = GeminiClient(api_key="test-key-not-used")
    from google.genai import types as t
    raw = t.Content(role="model", parts=[t.Part(function_call=t.FunctionCall(id="a", name="get_order", args={"order_id": 1}))])
    msgs = [
        Message("user", "hi"),
        Message("assistant", tool_calls=[ToolCall("get_order", {"order_id": 1}, "a"),
                                         ToolCall("search_policy", {"query": "x"}, "b")], raw=raw),
        Message("tool", tool_call_id="a", name="get_order", result={"ok": 1}),
        Message("tool", tool_call_id="b", name="search_policy", result={"ok": 2}),
        Message("assistant", "done"),
    ]
    contents = g._contents(msgs)
    assert [c.role for c in contents] == ["user", "model", "user", "model"]
    assert contents[1] is raw                                   # thought signatures preserved
    assert [p.function_response.name for p in contents[2].parts] == ["get_order", "search_policy"]
    decls = g._tools(TOOLS)[0].function_declarations
    assert {d.name for d in decls} == {t.name for t in TOOLS}
