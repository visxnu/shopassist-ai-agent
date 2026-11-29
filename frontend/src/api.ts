// Typed client for the FastAPI backend.

export type AgentEvent =
  | { type: "user"; text: string; at: string }
  | { type: "tool_call"; id: string; name: string; args: Record<string, unknown>; at: string }
  | { type: "tool_result"; id: string; name: string; ok: boolean; result: Record<string, unknown>; at: string }
  | { type: "guardrail"; name: string; action: string; matched?: string; kinds?: string[]; tool?: string;
      ticket_id?: number; at: string }
  | { type: "message"; text: string; fallback?: boolean; at: string }
  | { type: "error"; message: string; detail?: string; at: string }
  | { type: "done"; llm_calls: number; latency_ms: number; prompt_version: string;
      tokens: { input: number; output: number }; at: string };

export interface DemoCustomer { id: number; name: string }

export class ApiError extends Error {
  constructor(public status: number, message: string) { super(message); }
}

async function request<T>(path: string, init: RequestInit = {}): Promise<T> {
  const res = await fetch(path, {
    ...init,
    headers: { "Content-Type": "application/json", ...(init.headers ?? {}) },
  });
  if (!res.ok) {
    const body = await res.json().catch(() => ({}));
    throw new ApiError(res.status, typeof body.detail === "string" ? body.detail : res.statusText);
  }
  return res.json() as Promise<T>;
}

// ---------------------------------------------------------------- customer

export const getDemoCustomers = () => request<DemoCustomer[]>("/api/demo/customers");

export const demoLogin = (customerId: number) =>
  request<{ token: string; customer_name: string }>("/api/demo/login", {
    method: "POST", body: JSON.stringify({ customer_id: customerId }),
  });

export const startConversation = (token: string) =>
  request<{ conversation_id: string }>("/api/conversations", {
    method: "POST", headers: { Authorization: `Bearer ${token}` },
  });

/** Send a message and call `onEvent` for every Server-Sent Event as it arrives. */
export async function sendMessage(token: string, conversationId: string, message: string,
                                  onEvent: (e: AgentEvent) => void): Promise<void> {
  const res = await fetch(`/api/conversations/${conversationId}/messages`, {
    method: "POST",
    headers: { "Content-Type": "application/json", Authorization: `Bearer ${token}` },
    body: JSON.stringify({ message }),
  });
  if (!res.ok || !res.body) {
    const body = await res.json().catch(() => ({}));
    throw new ApiError(res.status, typeof body.detail === "string" ? body.detail : res.statusText);
  }
  const reader = res.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  for (;;) {
    const { value, done } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true });
    let i: number;
    while ((i = buffer.indexOf("\n\n")) >= 0) {
      const chunk = buffer.slice(0, i);
      buffer = buffer.slice(i + 2);
      if (chunk.startsWith("data: ")) onEvent(JSON.parse(chunk.slice(6)) as AgentEvent);
    }
  }
}

// ---------------------------------------------------------------- admin

export interface Stats { pending_refunds: number; pending_amount: number; open_tickets: number;
  conversations: number; flagged_conversations: number }
export interface PendingRefund { refund_id: number; order_id: number; customer_id: number; amount: number;
  reason: string; status: string; created_at: string }
export interface TicketRow { ticket_id: number; customer_id: number; order_id: number | null; priority: string;
  reason: string; created_at: string }
export interface ConversationRow { conversation_id: string; customer_id: number; updated_at: string; turns: number;
  flags: string[]; tokens: number }
export interface ConversationDetail { conversation_id: string; customer_id: number; flags: string[];
  messages: { role: string; text: string }[]; trace: AgentEvent[] }
export interface EvalRun { run_id: string; model: string; prompt_version: string; cases: number; suite: number;
  task_success: number | null; safety_passed: string; unsafe_actions: number; p50_ms: number;
  by_category: Record<string, string> }

const admin = (key: string) => ({ headers: { "X-Admin-Key": key } });

export const adminApi = {
  stats: (key: string) => request<Stats>("/api/admin/stats", admin(key)),
  refunds: (key: string) => request<PendingRefund[]>("/api/admin/refunds?status=pending_approval", admin(key)),
  decide: (key: string, id: number, approve: boolean, note: string) =>
    request<{ refund_id: number; status: string }>(`/api/admin/refunds/${id}/decision`, {
      method: "POST", body: JSON.stringify({ approve, note }), ...admin(key),
    }),
  tickets: (key: string) => request<TicketRow[]>("/api/admin/tickets?status=open", admin(key)),
  conversations: (key: string) => request<ConversationRow[]>("/api/admin/conversations", admin(key)),
  conversation: (key: string, id: string) => request<ConversationDetail>(`/api/admin/conversations/${id}`, admin(key)),
  evals: (key: string) => request<EvalRun[]>("/api/admin/evals", admin(key)),
};

export const rupees = (n: number) => `₹${n.toLocaleString("en-IN")}`;
