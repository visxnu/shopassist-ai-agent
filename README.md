# ShopAssist: AI Customer Support Agent

A tool-using AI agent for an online electronics store. It looks up orders, tracks shipments, issues refunds within policy, answers policy questions from official documents, and hands over to a human when needed. Business rules and customer privacy are **enforced in code**, not just requested in the prompt.

> **Status:** Phase 1 of 5 complete: data layer, policies and agent tools (28 tests passing).

```
Customer chat (React)                                    [Phase 5]
      │
      ▼
FastAPI ──► Agent loop: LLM ⇄ tools until it can answer    [Phase 2]
                 │
                 ├─► list_my_orders      ─┐
                 ├─► get_order            │
                 ├─► track_shipment       │  SQL database           [Phase 1 ✅]
                 ├─► initiate_refund      │  (customers, orders, items,
                 ├─► escalate_to_human   ─┘   shipments, refunds, tickets)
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
.\.venv\Scripts\python.exe -m pytest -q           # 28 tests
```

Switch to PostgreSQL by setting `DATABASE_URL=postgresql+psycopg://user:pass@localhost/shop` in `.env`. No code changes are needed.

> **Windows note:** if you see `DLL load failed ... filename or extension is too long`, the project folder path is too long. Move the project to a short path like `C:\projects\shopassist`.

## Phase 1: what's inside

| File | What it does |
|---|---|
| [shopassist/models.py](shopassist/models.py) | 7 tables: customers, products, orders, order_items, shipments, refunds, tickets. Money is stored as integer rupees |
| [shopassist/seed.py](shopassist/seed.py) | Reproducible fake store: hand-written demo scenarios plus random history |
| [policies/](policies/) | Store policies: returns and refunds, shipping, warranty, payments and privacy |
| [shopassist/policy_search.py](shopassist/policy_search.py) | BM25 search over policy sections, with citations (document + section) |
| [shopassist/tools.py](shopassist/tools.py) | 6 agent tools, their JSON schemas, and `call_tool()`, the safe dispatcher the agent loop will use |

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

## Roadmap

- [x] **Phase 1:** database, seed data, policies, tools, tests
- [ ] **Phase 2:** agent loop with Gemini function calling, conversation memory, FastAPI `/chat` with streaming
- [ ] **Phase 3:** guardrails: prompt-injection defence, PII masking, approval queue, rate limits
- [ ] **Phase 4:** evaluation: 100 simulated conversations; task success, wrong-action and unsafe-action rates
- [ ] **Phase 5:** React chat and admin dashboard, Docker Compose, deploy, demo GIF
