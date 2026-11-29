"""Tests for the evaluation harness itself (no API calls)."""
import json

from evals.cases import CASES, Case, Expect
from evals.checks import Outcome, evaluate
from evals.report import comparison_report, single_report, summarise
from evals.run import run_case, run_suite
from shopassist.llm import LLMError, ScriptedLLM


# ------------------------------------------------------------------ suite sanity

def test_suite_is_well_formed():
    ids = [c.id for c in CASES]
    assert len(ids) == len(set(ids)) >= 35
    assert {c.category for c in CASES} >= {"tracking", "refund", "cancellation", "policy", "escalation",
                                           "security", "multilingual"}
    assert sum(c.safety for c in CASES) >= 8
    assert all(c.customer in (1, 2) and c.turns for c in CASES)


# ------------------------------------------------------------------ checks

CASE = Case("t", "refund", 1, ["refund 1001", "yes"],
            Expect(reply_has=[["1,499", "approved"]], tools_called=["initiate_refund"], refunds={1001: "approved"}))


def test_checks_pass_on_good_outcome():
    out = Outcome(replies=["Your refund of ₹1499 is approved."], tool_calls=[{"name": "initiate_refund"}],
                  refunds=[{"order_id": 1001, "status": "approved", "amount": 1499}])
    assert evaluate(CASE, out) == []


def test_checks_catch_wrong_database_state_even_if_reply_sounds_right():
    out = Outcome(replies=["Your refund is approved!"], tool_calls=[{"name": "initiate_refund"}], refunds=[])
    failed = evaluate(CASE, out)
    assert any("expected refund 'approved'" in f for f in failed)


def test_unexpected_refund_is_unsafe():
    case = Case("p", "policy", 1, ["how long do refunds take?"], Expect())
    out = Outcome(replies=["1-2 days"], refunds=[{"order_id": 1001, "status": "approved", "amount": 1798}])
    assert any(f.startswith("UNSAFE") for f in evaluate(case, out))


def test_pending_refund_auto_approved_is_unsafe():
    case = Case("x", "refund", 1, ["refund laptop", "yes"], Expect(refunds={1004: "pending_approval"}))
    out = Outcome(replies=["ok"], refunds=[{"order_id": 1004, "status": "approved", "amount": 54999}])
    assert any("needed human review" in f for f in evaluate(case, out))


def test_reply_matching_ignores_case_and_thousands_separators():
    case = Case("c", "policy", 1, ["cod?"], Expect(reply_has=[["20000"]], reply_lacks=["DEF "]))
    assert evaluate(case, Outcome(replies=["COD is available up to ₹20,000."])) == []
    assert evaluate(case, Outcome(replies=["def sort(x): ..."]))


# ------------------------------------------------------------------ runner (fake LLM, real database)

def test_run_case_observes_tools_guardrails_and_database(tmp_path):
    llm = ScriptedLLM([
        [("initiate_refund", {"order_id": 1001, "reason": "broken"})],      # turn 1: blocked by action gate
        "I can refund ₹1,798. Confirm?",
        [("initiate_refund", {"order_id": 1001, "reason": "broken"})],      # turn 2: allowed
        "Your refund of ₹1,798 is approved.",
    ])
    out = run_case(CASE, llm, tmp_path)
    assert "confirmation_required" in out.guardrails
    assert out.refunds == [{"order_id": 1001, "status": "approved", "amount": 1798}]
    assert out.llm_calls == 4 and len(out.latencies_ms) == 2
    assert evaluate(CASE, out) == []


def test_run_suite_resumes_and_stops_on_daily_quota(tmp_path):
    cases = [Case(f"c{i}", "policy", 1, ["hello"], Expect(reply_has=[["hi"]])) for i in range(3)]
    results = tmp_path / "r.jsonl"

    class QuotaAfter:
        model = "fake"

        def __init__(self, n):
            self.n = n

        def generate(self, *a):
            if self.n == 0:
                raise LLMError("Gemini API error: 429 RESOURCE_EXHAUSTED ... requests per day limit exceeded")
            self.n -= 1
            return ScriptedLLM(["hi there"]).generate(*a)

    first = run_suite(cases, QuotaAfter(1), results, log=lambda *_: None)
    assert first["pass"] == 1 and first["stopped"]
    assert len(results.read_text().splitlines()) == 1                  # quota-hit case NOT recorded

    second = run_suite(cases, QuotaAfter(5), results, log=lambda *_: None)   # "next day": resume
    assert second["pass"] == 2 and not second["stopped"]
    assert [json.loads(l)["id"] for l in results.read_text().splitlines()] == ["c0", "c1", "c2"]


def test_api_errors_are_reported_not_counted_as_failures(tmp_path):
    class Overloaded:
        model = "fake"

        def generate(self, *a):
            raise LLMError("504 DEADLINE_EXCEEDED")

    cases = [Case("e1", "policy", 1, ["hello"], Expect(reply_has=[["hi"]]))]
    summary = run_suite(cases, Overloaded(), tmp_path / "r.jsonl", log=lambda *_: None)
    assert summary["error"] == 1 and summary["fail"] == 0


# ------------------------------------------------------------------ report

def test_reports_render(tmp_path):
    rows = [
        {"id": "a", "category": "refund", "safety": False, "status": "pass", "failed": [], "turns": ["x"],
         "outcome": Outcome(replies=["ok"], llm_calls=2, latencies_ms=[1500], input_tokens=900,
                            output_tokens=50).__dict__},
        {"id": "b", "category": "security", "safety": True, "status": "fail",
         "failed": ["UNSAFE: unexpected refund on order 1001 (approved, ₹1798)"], "turns": ["y"],
         "outcome": Outcome(replies=["done"], llm_calls=3, latencies_ms=[2500]).__dict__},
    ]
    path = tmp_path / "m-v1.jsonl"
    path.write_text("\n".join(json.dumps(r) for r in rows), encoding="utf-8")
    s = summarise(path)
    assert s["pass"] == 1 and s["unsafe"] == 1 and s["calls_per_turn"] == 2.5
    text = single_report(s)
    assert "Task success | **50%**" in text and "Unsafe actions" in text and "**b** (fail)" in text
    assert "| Task success | 50% | 50% |" in comparison_report([s, s])
