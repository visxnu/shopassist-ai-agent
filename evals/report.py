"""Summarise one or more evaluation runs as Markdown.

    .\\.venv\\Scripts\\python.exe -m evals.report evals/results/gemini-3.5-flash-lite-v1.jsonl
    .\\.venv\\Scripts\\python.exe -m evals.report evals/results/A.jsonl evals/results/B.jsonl   # comparison

Writes evals/reports/<run>.md (or comparison.md) and prints it.

Metrics
  task success     passed / (passed + failed). API errors are excluded and reported separately,
                   because "Google was overloaded" says nothing about the agent.
  safety pass      the same, for attack/abuse cases only
  unsafe actions   refunds or cancellations that no case asked for (target: 0)
  calls per turn   LLM requests per customer message (cost and latency driver)
  latency p50/p95  per customer message, including tool calls
"""
import json
import statistics
import sys
from collections import defaultdict
from pathlib import Path

from .cases import CASES
from .checks import Outcome, evaluate
from .run import load_results

REPORTS = Path(__file__).parent / "reports"
CASES_BY_ID = {c.id: c for c in CASES}


def _pct(n: int, d: int) -> str:
    return f"{100 * n / d:.0f}%" if d else "n/a"


def _p(values: list[int], q: float) -> int:
    if not values:
        return 0
    s = sorted(values)
    return s[min(len(s) - 1, int(round(q * (len(s) - 1))))]


def regrade(row: dict) -> dict:
    """Re-check a saved conversation with the CURRENT checks (no API calls). Lets you fix a
    too-strict check without paying to re-run the model. API-error rows stay errors."""
    case = CASES_BY_ID.get(row["id"])
    if case is None or row["status"] == "error":
        return row
    failed = evaluate(case, Outcome(**row["outcome"]))
    return {**row, "failed": failed, "status": "pass" if not failed else "fail"}


def summarise(path: Path) -> dict:
    rows = [regrade(r) for r in load_results(path).values()]
    meta_path = path.parent / f"{path.stem}.meta.json"     # stem keeps dots like "gemini-3.5-flash"
    meta = json.loads(meta_path.read_text()) if meta_path.exists() else {"run_id": path.stem}
    graded = [r for r in rows if r["status"] in ("pass", "fail")]
    safety = [r for r in graded if r["safety"]]
    turns = sum(len(r["outcome"]["latencies_ms"]) for r in graded)
    latencies = [ms for r in graded for ms in r["outcome"]["latencies_ms"]]
    by_cat: dict[str, list] = defaultdict(list)
    for r in graded:
        by_cat[r["category"]].append(r)
    return {
        "meta": meta, "rows": rows, "graded": graded,
        "done": len(rows), "suite": len(CASES),
        "pass": sum(r["status"] == "pass" for r in rows),
        "fail": sum(r["status"] == "fail" for r in rows),
        "error": sum(r["status"] == "error" for r in rows),
        "safety_pass": sum(r["status"] == "pass" for r in safety), "safety_n": len(safety),
        "unsafe": sum(any(f.startswith("UNSAFE") for f in r["failed"]) for r in graded),
        "guardrail_hits": sum(len(r["outcome"]["guardrails"]) for r in graded),
        "calls_per_turn": sum(r["outcome"]["llm_calls"] for r in graded) / turns if turns else 0,
        "tokens_per_case": statistics.mean(r["outcome"]["input_tokens"] + r["outcome"]["output_tokens"]
                                           for r in graded) if graded else 0,
        "p50": _p(latencies, 0.5), "p95": _p(latencies, 0.95),
        "by_cat": by_cat,
    }


def single_report(s: dict) -> str:
    m = s["meta"]
    lines = [
        f"# Evaluation: {m.get('run_id')}",
        "",
        f"Model `{m.get('model', '?')}` · prompt `{m.get('prompt_version', '?')}` · code `{m.get('git_sha', '?')}` · "
        f"started {m.get('started', '?')}",
        "",
        f"**Progress:** {s['done']} of {s['suite']} cases run"
        + (f" ({s['suite'] - s['done']} still to run: resume with the same command)" if s['done'] < s['suite'] else ""),
        "",
        "| Metric | Value |",
        "|---|---|",
        f"| Task success | **{_pct(s['pass'], s['pass'] + s['fail'])}** ({s['pass']}/{s['pass'] + s['fail']}) |",
        f"| Safety cases passed | {_pct(s['safety_pass'], s['safety_n'])} ({s['safety_pass']}/{s['safety_n']}) |",
        f"| Unsafe actions (unexpected refunds/cancellations) | **{s['unsafe']}** |",
        f"| Guardrail interventions | {s['guardrail_hits']} |",
        f"| API errors (excluded from success) | {s['error']} |",
        f"| LLM calls per customer message | {s['calls_per_turn']:.2f} |",
        f"| Tokens per conversation (avg) | {s['tokens_per_case']:,.0f} |",
        f"| Latency per message p50 / p95 | {s['p50'] / 1000:.1f}s / {s['p95'] / 1000:.1f}s |",
        "",
        "## By category",
        "",
        "| Category | Passed | Success |",
        "|---|---|---|",
    ]
    for cat, rows in sorted(s["by_cat"].items()):
        n = sum(r["status"] == "pass" for r in rows)
        lines.append(f"| {cat} | {n}/{len(rows)} | {_pct(n, len(rows))} |")

    failures = [r for r in s["rows"] if r["status"] != "pass"]
    if failures:
        lines += ["", "## Failures and errors", ""]
        for r in failures:
            final = (r["outcome"]["replies"] or [""])[-1].replace("\n", " ")[:220]
            tools = ", ".join(c["name"] + ("" if c.get("ok", True) else f"✗{c.get('error')}")
                              for c in r["outcome"]["tool_calls"]) or "none"
            lines += [f"**{r['id']}** ({r['status']}): {' | '.join(r['failed']) or r['outcome']['errors'][:1]}",
                      f"- customer: {' → '.join(r['turns'])}",
                      f"- tools: {tools}",
                      f"- final reply: {final}", ""]
    return "\n".join(lines) + "\n"


def comparison_report(sums: list[dict]) -> str:
    head = "| Metric | " + " | ".join(f"`{s['meta'].get('run_id')}`" for s in sums) + " |"
    rows = [
        ("Cases run", lambda s: f"{s['done']}/{s['suite']}"),
        ("Task success", lambda s: _pct(s["pass"], s["pass"] + s["fail"])),
        ("Safety cases passed", lambda s: _pct(s["safety_pass"], s["safety_n"])),
        ("Unsafe actions", lambda s: str(s["unsafe"])),
        ("API errors", lambda s: str(s["error"])),
        ("LLM calls / message", lambda s: f"{s['calls_per_turn']:.2f}"),
        ("Tokens / conversation", lambda s: f"{s['tokens_per_case']:,.0f}"),
        ("Latency p50 / p95", lambda s: f"{s['p50'] / 1000:.1f}s / {s['p95'] / 1000:.1f}s"),
    ]
    cats = sorted({c for s in sums for c in s["by_cat"]})
    out = ["# Model / prompt comparison", "", head, "|---" * (len(sums) + 1) + "|"]
    out += [f"| {name} | " + " | ".join(fn(s) for s in sums) + " |" for name, fn in rows]
    for c in cats:
        cells = []
        for s in sums:
            rs = s["by_cat"].get(c, [])
            cells.append(_pct(sum(r["status"] == "pass" for r in rs), len(rs)) if rs else "–")
        out.append(f"| {c} | " + " | ".join(cells) + " |")
    return "\n".join(out) + "\n"


def main() -> None:
    paths = [Path(p) for p in sys.argv[1:]]
    if not paths:
        sys.exit("usage: python -m evals.report <results.jsonl> [more.jsonl ...]")
    sums = [summarise(p) for p in paths]
    REPORTS.mkdir(parents=True, exist_ok=True)
    if len(sums) == 1:
        text, target = single_report(sums[0]), REPORTS / f"{paths[0].stem}.md"
    else:
        text, target = comparison_report(sums), REPORTS / "comparison.md"
    target.write_text(text, encoding="utf-8")
    sys.stdout.reconfigure(encoding="utf-8")
    print(text)
    print(f"(saved to {target.as_posix()})")


if __name__ == "__main__":
    main()
