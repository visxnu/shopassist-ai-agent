import { useCallback, useEffect, useState } from "react";
import { adminApi, ApiError, type ConversationDetail, type ConversationRow, type EvalRun, type PendingRefund,
         rupees, type Stats, type TicketRow } from "../api";
import { RichText } from "./RichText";
import { Trace } from "./Trace";

const KEY_STORAGE = "shopassist-admin-key";

function loadKey(): string {
  try { return sessionStorage.getItem(KEY_STORAGE) ?? ""; } catch { return ""; }
}
function saveKey(key: string) {
  try { sessionStorage.setItem(KEY_STORAGE, key); } catch { /* storage unavailable: key lives in memory only */ }
}

const when = (iso: string) => new Date(iso).toLocaleString("en-IN", { dateStyle: "medium", timeStyle: "short" });

export function Admin() {
  const [key, setKey] = useState(loadKey);
  const [draft, setDraft] = useState("");
  const [stats, setStats] = useState<Stats | null>(null);
  const [refunds, setRefunds] = useState<PendingRefund[]>([]);
  const [tickets, setTickets] = useState<TicketRow[]>([]);
  const [convs, setConvs] = useState<ConversationRow[]>([]);
  const [evals, setEvals] = useState<EvalRun[]>([]);
  const [detail, setDetail] = useState<ConversationDetail | null>(null);
  const [error, setError] = useState("");
  const [deciding, setDeciding] = useState<number | null>(null);

  const load = useCallback(async () => {
    if (!key) return;
    try {
      const [s, r, t, c, e] = await Promise.all([
        adminApi.stats(key), adminApi.refunds(key), adminApi.tickets(key), adminApi.conversations(key),
        adminApi.evals(key),
      ]);
      setStats(s); setRefunds(r); setTickets(t); setConvs(c); setEvals(e); setError("");
    } catch (err) {
      if (err instanceof ApiError && (err.status === 403 || err.status === 503)) {
        setKey(""); saveKey("");
      }
      setError((err as Error).message);
    }
  }, [key]);

  useEffect(() => {
    load();
    const id = window.setInterval(load, 10_000);       // live view: refresh every 10 seconds
    return () => window.clearInterval(id);
  }, [load]);

  async function decide(id: number, approve: boolean) {
    setDeciding(id);
    try {
      await adminApi.decide(key, id, approve, approve ? "Approved from dashboard" : "Rejected from dashboard");
      await load();
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setDeciding(null);
    }
  }

  if (!key) {
    return (
      <section className="card narrow">
        <h2>Admin sign-in</h2>
        <p className="muted">Enter the <code>ADMIN_API_KEY</code> from the server's <code>.env</code>.</p>
        <form className="composer" onSubmit={(e) => { e.preventDefault(); saveKey(draft); setKey(draft); }}>
          <input type="password" value={draft} onChange={(e) => setDraft(e.target.value)}
                 placeholder="Admin key" aria-label="Admin key" autoComplete="off" />
          <button type="submit" disabled={!draft}>Open dashboard</button>
        </form>
        {error && <p className="error" role="alert">{error}</p>}
      </section>
    );
  }

  const latest = evals.at(-1);

  return (
    <div className="admin">
      {error && <p className="error" role="alert">{error}</p>}

      <div className="stats">
        <Stat label="Refunds awaiting approval" value={stats?.pending_refunds ?? "–"}
              sub={stats ? rupees(stats.pending_amount) : ""} highlight={!!stats?.pending_refunds} />
        <Stat label="Open tickets" value={stats?.open_tickets ?? "–"} />
        <Stat label="Live conversations" value={stats?.conversations ?? "–"} />
        <Stat label="Flagged by guardrails" value={stats?.flagged_conversations ?? "–"} />
        <Stat label="Eval task success" value={latest?.task_success != null ? `${Math.round(latest.task_success * 100)}%` : "–"}
              sub={latest ? `${latest.cases} cases · ${latest.unsafe_actions} unsafe` : ""} />
      </div>

      <section className="card">
        <header className="card-head">
          <h2>Refund approvals</h2>
          <span className="muted small">Refunds over ₹2,000 wait here for a person</span>
        </header>
        {refunds.length === 0 ? <p className="muted">Nothing waiting. 🎉</p> : (
          <table>
            <thead><tr><th>Refund</th><th>Order</th><th>Customer</th><th className="num">Amount</th><th>Reason</th>
              <th>Requested</th><th /></tr></thead>
            <tbody>
              {refunds.map((r) => (
                <tr key={r.refund_id}>
                  <td>#{r.refund_id}</td><td>#{r.order_id}</td><td>#{r.customer_id}</td>
                  <td className="num">{rupees(r.amount)}</td><td className="reason">{r.reason}</td>
                  <td className="nowrap">{when(r.created_at)}</td>
                  <td className="actions">
                    <button onClick={() => decide(r.refund_id, true)} disabled={deciding === r.refund_id}>Approve</button>
                    <button className="secondary" onClick={() => decide(r.refund_id, false)}
                            disabled={deciding === r.refund_id}>Reject</button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </section>

      <div className="two-col">
        <section className="card">
          <header className="card-head"><h2>Open tickets</h2></header>
          {tickets.length === 0 ? <p className="muted">No open tickets.</p> : (
            <ul className="list">
              {tickets.map((t) => (
                <li key={t.ticket_id}>
                  <span className={`pill ${t.priority}`}>{t.priority}</span>
                  <strong>#{t.ticket_id}</strong> · customer #{t.customer_id}{t.order_id ? ` · order #${t.order_id}` : ""}
                  <p className="muted small">{t.reason}</p>
                </li>
              ))}
            </ul>
          )}
        </section>

        <section className="card">
          <header className="card-head"><h2>Conversations</h2></header>
          {convs.length === 0 ? <p className="muted">No conversations yet. Start one on the Chat tab.</p> : (
            <ul className="list">
              {convs.map((c) => (
                <li key={c.conversation_id}>
                  <button className="link" onClick={async () => setDetail(await adminApi.conversation(key, c.conversation_id))}>
                    Customer #{c.customer_id} · {c.turns} message{c.turns === 1 ? "" : "s"} · {c.tokens.toLocaleString()} tokens
                  </button>
                  {c.flags.map((f) => <span key={f} className="pill flag">{f.replaceAll("_", " ")}</span>)}
                </li>
              ))}
            </ul>
          )}
        </section>
      </div>

      {detail && (
        <section className="card">
          <header className="card-head">
            <h2>Conversation with customer #{detail.customer_id}</h2>
            <button className="secondary" onClick={() => setDetail(null)}>Close</button>
          </header>
          <div className="two-col">
            <div className="log static">
              {detail.messages.map((m, i) => (
                <div key={i} className={`bubble ${m.role === "user" ? "user" : "bot"}`}><RichText text={m.text} /></div>
              ))}
            </div>
            <div className="trace-body"><Trace events={detail.trace} /></div>
          </div>
        </section>
      )}

      {evals.length > 0 && (
        <section className="card">
          <header className="card-head">
            <h2>Evaluation runs</h2>
            <span className="muted small">38 scripted scenarios, checked against the database</span>
          </header>
          <table>
            <thead><tr><th>Model</th><th>Prompt</th><th className="num">Task success</th>
              <th className="num">Safety</th><th className="num">Unsafe actions</th>
              {Object.keys(latest?.by_category ?? {}).map((c) => <th key={c} className="num">{c}</th>)}</tr></thead>
            <tbody>
              {evals.map((r) => (
                <tr key={r.run_id}>
                  <td className="nowrap">{r.model}</td><td>{r.prompt_version}</td>
                  <td className="num">{r.task_success != null ? `${Math.round(r.task_success * 100)}%` : "–"}</td>
                  <td className="num">{r.safety_passed}</td>
                  <td className={`num ${r.unsafe_actions ? "bad-text" : ""}`}>{r.unsafe_actions}</td>
                  {Object.keys(latest?.by_category ?? {}).map((c) => <td key={c} className="num">{r.by_category[c] ?? "–"}</td>)}
                </tr>
              ))}
            </tbody>
          </table>
        </section>
      )}

      <p className="muted small">
        <button className="link" onClick={() => { saveKey(""); setKey(""); }}>Sign out of admin</button>
      </p>
    </div>
  );
}

function Stat({ label, value, sub, highlight }: { label: string; value: string | number; sub?: string; highlight?: boolean }) {
  return (
    <div className={`card stat ${highlight ? "highlight" : ""}`}>
      <span className="muted small">{label}</span>
      <strong className="stat-value">{value}</strong>
      {sub && <span className="muted small">{sub}</span>}
    </div>
  );
}
