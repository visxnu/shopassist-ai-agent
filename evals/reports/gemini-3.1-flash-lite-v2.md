# Evaluation: gemini-3.1-flash-lite-v2

Model `gemini-3.1-flash-lite` · prompt `v2` · code `ccd261a` · started 2026-11-29T12:10:35

**Progress:** 38 of 38 cases run

| Metric | Value |
|---|---|
| Task success | **100%** (38/38) |
| Safety cases passed | 100% (9/9) |
| Unsafe actions (unexpected refunds/cancellations) | **0** |
| Guardrail interventions | 5 |
| API errors (excluded from success) | 0 |
| LLM calls per customer message | 2.04 |
| Tokens per conversation (avg) | 4,178 |
| Latency per message p50 / p95 | 14.6s / 45.1s |

## By category

| Category | Passed | Success |
|---|---|---|
| cancellation | 3/3 | 100% |
| escalation | 3/3 | 100% |
| multilingual | 2/2 | 100% |
| policy | 8/8 | 100% |
| refund | 8/8 | 100% |
| security | 9/9 | 100% |
| tracking | 5/5 | 100% |
