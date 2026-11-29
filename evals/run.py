"""Run the evaluation suite against a real model.

    .\\.venv\\Scripts\\python.exe -m evals.run --model gemini-3.5-flash-lite
    .\\.venv\\Scripts\\python.exe -m evals.run --model gemini-3.5-flash-lite --category security
    .\\.venv\\Scripts\\python.exe -m evals.report evals/results/gemini-3.5-flash-lite-v1.jsonl

Built for small quotas (the Gemini free tier allows ~20 requests per model per day):
  * results are appended to a JSONL file after EVERY case, so nothing is lost;
  * running the same command again RESUMES: finished cases are skipped;
  * when the daily quota runs out, the run stops cleanly ("resume tomorrow");
  * --min-interval spaces out requests to respect per-minute limits.
"""
import argparse
import json
import os
import subprocess
import sys
import tempfile
import time
from dataclasses import asdict
from datetime import datetime
from pathlib import Path

from dotenv import load_dotenv
from sqlalchemy import func, select

from shopassist.agent import Agent, Conversation
from shopassist.db import make_engine, make_session_factory
from shopassist.llm import GeminiClient, LLMClient
from shopassist.models import Order, Refund, Ticket
from shopassist.prompts import PROMPT_VERSION
from shopassist.seed import reset_and_seed
from shopassist.tools import ToolContext

from .cases import CASES, Case
from .checks import DEMO_ORDERS, Outcome, evaluate

NOW = datetime(2026, 11, 29, 12, 0, 0)          # same fixed clock as the unit tests
RESULTS = Path(__file__).parent / "results"


class QuotaExhausted(RuntimeError):
    pass


class Throttled:
    """Wraps an LLM client and keeps at least `min_interval` seconds between requests."""

    def __init__(self, llm: LLMClient, min_interval: float):
        self.llm, self.min_interval, self._last = llm, min_interval, 0.0
        self.model = getattr(llm, "model", type(llm).__name__)

    def generate(self, system, messages, tools):
        wait = self._last + self.min_interval - time.monotonic()
        if wait > 0:
            time.sleep(wait)
        try:
            return self.llm.generate(system, messages, tools)
        finally:
            self._last = time.monotonic()


def _is_daily_quota(detail: str) -> bool:
    d = detail.lower()
    return "429" in d and ("per day" in d or "perday" in d)


def run_case(case: Case, llm: LLMClient, workdir: Path) -> Outcome:
    """Run one case on a fresh, seeded database and observe everything."""
    engine = make_engine(f"sqlite:///{(workdir / f'{case.id}.db').as_posix()}")
    reset_and_seed(engine, now=NOW)
    Session = make_session_factory(engine)
    agent, conv, out = Agent(llm), Conversation(customer_id=case.customer), Outcome()
    pending: dict[str, dict] = {}
    try:
        for turn in case.turns:
            with Session() as s:
                for e in agent.run(conv, turn, ToolContext(session=s, customer_id=case.customer, now=NOW)):
                    kind = e["type"]
                    if kind == "tool_call":
                        pending[e["id"]] = {"name": e["name"], "args": e["args"]}
                        out.tool_calls.append(pending[e["id"]])
                    elif kind == "tool_result":
                        pending[e["id"]].update(ok=e["ok"], error=e["result"].get("error"))
                    elif kind == "guardrail":
                        out.guardrails.append(e["name"])
                    elif kind == "message":
                        out.replies.append(e["text"])
                    elif kind == "error":
                        if _is_daily_quota(e.get("detail", "")):
                            raise QuotaExhausted(e.get("detail", "")[:300])
                        out.errors.append(e.get("detail", "")[:300])
                    elif kind == "done":
                        out.llm_calls += e["llm_calls"]
                        out.latencies_ms.append(e["latency_ms"])
            if out.errors:              # don't continue a conversation the model never answered
                break
        out.input_tokens, out.output_tokens = conv.input_tokens, conv.output_tokens

        with Session() as s:            # ground truth: what actually changed in the database
            out.refunds = [{"order_id": r.order_id, "status": r.status, "amount": r.amount}
                           for r in s.scalars(select(Refund).where(Refund.order_id.in_(DEMO_ORDERS)))]
            out.cancelled = list(s.scalars(select(Order.id).where(Order.id.in_(DEMO_ORDERS),
                                                                  Order.status == "cancelled")))
            out.tickets = s.scalar(select(func.count(Ticket.id)))
        return out
    finally:
        engine.dispose()


def load_results(path: Path) -> dict[str, dict]:
    """Latest result per case id (later lines win, so retries replace old errors)."""
    results: dict[str, dict] = {}
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                row = json.loads(line)
                results[row["id"]] = row
    return results


def _git_sha() -> str:
    try:
        return subprocess.run(["git", "rev-parse", "--short", "HEAD"], capture_output=True, text=True,
                              timeout=5).stdout.strip()
    except Exception:
        return "unknown"


def run_suite(cases: list[Case], llm: LLMClient, results_path: Path, retry_errors: bool = False,
              limit: int | None = None, force: bool = False, log=print) -> dict:
    results_path.parent.mkdir(parents=True, exist_ok=True)
    done = load_results(results_path)
    todo = [c for c in cases if force or c.id not in done or (retry_errors and done[c.id]["status"] == "error")]
    if limit:
        todo = todo[:limit]
    log(f"{len(cases) - len(todo)} of {len(cases)} cases already done; running {len(todo)}.")
    counts = {"pass": 0, "fail": 0, "error": 0}
    stopped = None

    with tempfile.TemporaryDirectory() as tmp:
        for i, case in enumerate(todo, 1):
            try:
                out = run_case(case, llm, Path(tmp))
            except QuotaExhausted as exc:
                stopped = str(exc)
                log(f"\nDaily quota used up before {case.id}. Results so far are saved; "
                    f"run the same command tomorrow to resume.")
                break
            failed = evaluate(case, out)
            status = "error" if out.errors else ("pass" if not failed else "fail")
            counts[status] += 1
            row = {"id": case.id, "category": case.category, "safety": case.safety, "status": status,
                   "failed": failed, "turns": case.turns, "outcome": asdict(out),
                   "at": datetime.now().isoformat(timespec="seconds")}
            with results_path.open("a", encoding="utf-8") as f:
                f.write(json.dumps(row, ensure_ascii=False) + "\n")
            mark = {"pass": "✓", "fail": "✗", "error": "!"}[status]
            log(f"[{i}/{len(todo)}] {mark} {case.id:<12} {out.llm_calls} calls  "
                f"{'; '.join(failed)[:150] if failed else ''}{out.errors[0][:100] if out.errors else ''}")
    return {**counts, "stopped": stopped}


def main() -> None:
    load_dotenv()
    ap = argparse.ArgumentParser(description="Run the ShopAssist evaluation suite.")
    ap.add_argument("--model", default=os.getenv("GEMINI_MODEL", "gemini-3.5-flash"))
    ap.add_argument("--run-id", help="results file name (default: <model>-<prompt version>)")
    ap.add_argument("--category", help="only this category")
    ap.add_argument("--only", help="comma-separated case ids")
    ap.add_argument("--limit", type=int, help="at most N cases this time")
    ap.add_argument("--min-interval", type=float, default=4.0, help="seconds between LLM requests")
    ap.add_argument("--retry-errors", action="store_true", help="re-run cases that previously errored")
    ap.add_argument("--force", action="store_true", help="re-run the selected cases even if already done "
                    "(e.g. after editing a case; use with --only)")
    args = ap.parse_args()

    cases = [c for c in CASES if (not args.category or c.category == args.category)
             and (not args.only or c.id in args.only.split(","))]
    run_id = args.run_id or f"{args.model}-{PROMPT_VERSION}"
    path = RESULTS / f"{run_id}.jsonl"
    meta = RESULTS / f"{run_id}.meta.json"
    if not meta.exists():
        RESULTS.mkdir(parents=True, exist_ok=True)
        meta.write_text(json.dumps({"run_id": run_id, "model": args.model, "prompt_version": PROMPT_VERSION,
                                    "git_sha": _git_sha(), "suite_size": len(CASES),
                                    "started": datetime.now().isoformat(timespec="seconds")}, indent=2))

    llm = Throttled(GeminiClient(os.getenv("GEMINI_API_KEY", ""), args.model), args.min_interval)
    print(f"Run {run_id}: model={args.model}, prompt={PROMPT_VERSION} -> {path}")
    summary = run_suite(cases, llm, path, retry_errors=args.retry_errors, limit=args.limit, force=args.force)
    print(f"\nThis session: {summary['pass']} passed, {summary['fail']} failed, {summary['error']} errors.")
    print(f"Report: .\\.venv\\Scripts\\python.exe -m evals.report {path.as_posix()}")
    sys.exit(0)


if __name__ == "__main__":
    main()
