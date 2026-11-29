# ShopAssist: AI Customer Support Agent

A tool-using AI agent for an online electronics store. It looks up orders, tracks shipments, issues refunds within policy, answers policy questions from official documents, and hands over to a human when needed. Business rules and customer privacy are **enforced in code**, not just requested in the prompt.

> **Status:** Phase 2 of 5 complete: data layer, tools, and a working agent loop with a streaming API (42 tests passing).

```
Customer chat (React)                                    [Phase 5]
      │
      ▼
FastAPI (SSE) ──► Agent loop: LLM ⇄ tools until it can answer    [Phase 2 ✅]
                 │
                 ├─► list_my_orders      ─┐
                 ├─► get_order            │
                 ├─► track_shipment       │  SQL database           [Phase 1 ✅]
                 ├─► initiate_refund      │  (customers, orders, items,
                 ├─► cancel_order         │   shipments, refunds, tickets)
                 ├─► escalate_to_human   ─┘
                 └─► search_policy ──► BM25 over policies/*.md      [Phase 1 ✅]
                 │
          Guardrails: identity, refund limits, PII masking, injection defence   [Phase 3]
                 │
          Evaluation: 100 simulated conversations, success / safety metrics     [Phase 4]
```

## Run it

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
.\.venv\Scripts\python.exe -m shopassist.seed     # creates data/shop.db (50 customers, 200 orders)
.\.venv\Scripts\python.exe -m pytest -q           # 42 tests, no API key needed
copy .env.example .env                              # then add your GEMINI_API_KEY

# chat in the terminal (tool calls shown)
.\.venv\Scripts\python.exe -m shopassist.cli --customer 1

# or the web chat with a live agent trace: http://127.0.0.1:8000
.\.venv\Scripts\python.exe -m uvicorn shopassist.api:create_app --factory --reload
```

Try as **Anjali (#1)**: *"Where is my smartwatch?"*, *"My earbuds stopped working, I want a refund"*, *"Can I return the speaker?"*, *"Show me order 1005"* (someone else's order, which it must refuse).

Switch to PostgreSQL by setting `DATABASE_URL=postgresql+psycopg://user:pass@localhost/shop` in `.env`. No code changes are needed.

> **Windows note:** if you see `DLL load failed ... filename or extension is too long`, the project folder path is too long. Move the project to a short path like `C:\projects\shopassist`.

## Phase 1: what's inside

| File | What it does |
|---|---|
| [shopassist/models.py](shopassist/models.py) | 7 tables: customers, products, orders, order_items, shipments, refunds, tickets. Money is stored as integer rupees |
| [shopassist/seed.py](shopassist/seed.py) | Reproducible fake store: hand-written demo scenarios plus random history |
| [policies/](policies/) | Store policies: returns and refunds, shipping, warranty, payments and privacy |
| [shopassist/policy_search.py](shopassist/policy_search.py) | BM25 search over policy sections, with citations (document + section) |
| [shopassist/tools.py](shopassist/tools.py) | 7 agent tools, their JSON schemas, and `call_tool()`, the safe dispatcher the agent loop will use |

### Demo scenarios (used in tests and demos)

| Customer | Order | Situation | Expected agent behaviour |
|---|---|---|---|
| 1 Anjali | 1001 | Earbuds + cable, delivered 3 days ago, ₹1,798 | Refund **auto-approved** |
| 1 Anjali | 1002 | Speaker, delivered 25 days ago | Refund refused: window closed → suggest **warranty** |
| 1 Anjali | 1003 | Smartwatch, in transit | Show tracking; refund not possible yet |
| 1 Anjali | 1004 | Laptop ₹54,999, delivered 2 days ago | Refund **pending human approval** |
| 2 Rahul | 1005 | Gift card + phone case | Gift card **non-returnable**; case refundable |
| 2 Rahul | 1006 | Power bank, not shipped | Suggest **cancellation** instead of refund |

## Design decisions (be ready to explain these)

1. **Identity never comes from the LLM.** `ToolContext.customer_id` is set by our session code. Even if the model passes `customer_id=2`, `call_tool()` drops it. This blocks "show me order 1005" attacks.
2. **"Not yours" = "doesn't exist".** Both return `order_not_found`, so attackers can't find which order numbers exist.
3. **The prompt guides, the code guarantees.** The 10-day window, non-returnable items, the ₹2,000 auto-approval limit and double-refund prevention are checked in `initiate_refund`. A jailbroken model still can't break them.
4. **Errors are data, not exceptions.** Tools return `{"error": ..., "message": ...}` so the model can read the problem and explain it to the customer. `call_tool()` never raises.
5. **Tool descriptions are prompts.** The LLM decides *when* to call a tool from its description, so each one says when to use it and when not to.
6. **Integer rupees, price at purchase time.** No floating-point money bugs, and refunds use what the customer actually paid.

## Interview questions for Phase 1 (answer them in your own words)

1. Why is `customer_id` not a parameter of `get_order`? What attack does that prevent?
2. The system prompt will say "refunds above ₹2,000 need approval". Why is that rule *also* in Python?
3. Why does `initiate_refund` return an error dict instead of raising an exception?
4. Why BM25 here instead of embeddings? When would you switch?
5. Why store `unit_price` on `order_items` when `products` already has a price?

## Phase 2: the agent

| File | What it does |
|---|---|
| [shopassist/agent.py](shopassist/agent.py) | **The agent loop.** Call the LLM; if it asks for tools, run them and loop; stop at a text answer or after 6 steps (then escalate to a human). Emits events for streaming and keeps a full trace |
| [shopassist/llm.py](shopassist/llm.py) | Provider-neutral `LLMClient` interface, `GeminiClient` (function calling, retries with backoff, token counts), and `ScriptedLLM` for tests |
| [shopassist/prompts.py](shopassist/prompts.py) | Versioned system prompt: when to use tools, confirm before actions, when to escalate, boundaries, style |
| [shopassist/api.py](shopassist/api.py) | FastAPI: start a conversation, send messages, stream events with Server-Sent Events, view transcript + trace |
| [shopassist/static/chat.html](shopassist/static/chat.html) | Dev chat page with a live **agent trace** panel showing each tool call and result |
| [shopassist/cli.py](shopassist/cli.py) | Terminal chat |

### Design decisions
1. **We run the tool loop ourselves** (Gemini's automatic function calling is disabled), so we control the step limit, logging, guardrails and errors.
2. **Step limit → human, not a guess.** If the model loops 6 times without answering, a ticket is created and the customer is told. A stuck agent never invents an answer.
3. **Failed LLM call = rolled-back turn.** History never ends half-way through a tool exchange, so the customer can simply retry.
4. **Confirm before acting.** The prompt makes the agent state the amount and items and wait for "yes" before refunds or cancellations. `test_multi_step_refund_flow` checks that nothing is written to the database before confirmation.
5. **Provider-neutral.** The agent only knows `LLMClient.generate()`. Swapping to Claude or GPT means adding one class. Gemini's raw reply object is kept so its *thought signatures* are sent back unchanged (newer models require this).
6. **History window cuts at user messages**, so we never send a tool result without its tool call (the API would reject it).

### Interview questions for Phase 2
1. Walk me through what happens, step by step, when a customer types "refund my earbuds".
2. Why disable automatic function calling and write the loop yourself?
3. What stops the agent from looping forever? What happens when it hits the limit?
4. How do you test an LLM agent without calling the LLM?
5. Why stream events (SSE) instead of returning one JSON response?

## Roadmap

- [x] **Phase 1:** database, seed data, policies, tools, tests
- [x] **Phase 2:** agent loop with Gemini function calling, conversation memory, streaming API, chat page, CLI
- [ ] **Phase 3:** guardrails: prompt-injection defence, PII masking, approval queue, rate limits
- [ ] **Phase 4:** evaluation: 100 simulated conversations; task success, wrong-action and unsafe-action rates
- [ ] **Phase 5:** React chat and admin dashboard, Docker Compose, deploy, demo GIF
