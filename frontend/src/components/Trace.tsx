import type { AgentEvent } from "../api";

const GUARDRAIL_LABELS: Record<string, string> = {
  prompt_injection: "Prompt injection blocked",
  sensitive_data: "Sensitive data removed",
  confirmation_required: "Action blocked: customer hasn't confirmed",
  forced_escalation: "Legal threat: escalated to a human",
  unbacked_refund_claim: "False refund claim corrected",
  pending_refund_called_approved: "'Approved' claim corrected",
  unbacked_cancel_claim: "False cancellation claim corrected",
  system_prompt_leak: "System prompt leak blocked",
};

/** Step-by-step view of what the agent did: tool calls, results, guardrails. */
export function Trace({ events }: { events: AgentEvent[] }) {
  const shown = events.filter((e) => e.type !== "user" && e.type !== "message");
  if (!shown.length) {
    return <p className="muted small">Tool calls, results and guardrail decisions appear here as the agent works.</p>;
  }
  return (
    <ol className="trace">
      {shown.map((e, i) => {
        switch (e.type) {
          case "tool_call":
            return (
              <li key={i} className="trace-item call">
                <span className="trace-kind">call</span>
                <code>{e.name}({Object.entries(e.args).map(([k, v]) => `${k}=${JSON.stringify(v)}`).join(", ")})</code>
              </li>
            );
          case "tool_result":
            return (
              <li key={i} className={`trace-item ${e.ok ? "ok" : "bad"}`}>
                <details>
                  <summary>
                    <span className="trace-kind">{e.ok ? "result" : "error"}</span>
                    {e.name}{!e.ok && `: ${String(e.result.error)}`}
                  </summary>
                  <pre>{JSON.stringify(e.result, null, 2)}</pre>
                </details>
              </li>
            );
          case "guardrail":
            return (
              <li key={i} className="trace-item guard">
                <span className="trace-kind">guardrail</span>
                {GUARDRAIL_LABELS[e.name] ?? e.name}
                {e.matched && <span className="muted small"> · “{e.matched}”</span>}
                {e.kinds && <span className="muted small"> · {e.kinds.join(", ")}</span>}
              </li>
            );
          case "error":
            return (
              <li key={i} className="trace-item bad">
                <span className="trace-kind">error</span>{e.detail?.slice(0, 160) ?? e.message}
              </li>
            );
          case "done":
            return (
              <li key={i} className="trace-item done">
                {(e.latency_ms / 1000).toFixed(1)}s · {e.llm_calls} LLM call{e.llm_calls === 1 ? "" : "s"} ·
                prompt {e.prompt_version}
              </li>
            );
          default:
            return null;
        }
      })}
    </ol>
  );
}
