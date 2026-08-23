# Intelligent Role-Based AI Assistant & Troubleshooter — Finance

## 1. Use Cases

### Domain Expert (RAG)
Answers policy questions by retrieving from Finance policy documents and citing the source.

- "What's the expense approval threshold for reimbursements over 5,000 EGP?"
- "How do I submit a vendor invoice for payment?"
- "What's our policy on late payment penalties?"

### Troubleshooter (Memory + Odoo actions)
Diagnoses issues with specific records by combining employee history with live
Odoo record state, then executes a corrective action — only after human confirmation.

- "My invoice #INV-2031 has been stuck in 'waiting approval' for 3 days"
- "I submitted an expense report last week and it's not showing as paid"
- "I keep getting a validation error when posting this journal entry"

## 2. Architecture

```
Employee Query
      |
      v
Router (LangGraph node, keyword+entity based)
      |
      +-- domain question ------------------+
      |                                      v
      |                            RAG (ChromaDB, TF-IDF embeddings)
      |                            over Finance policy docs
      |                                      |
      |                                      v
      |                            Answer with source citation
      |
      +-- troubleshooting query
                 |
                 v
         check_memory (SQLite, keyed by employee_id + record_id)
                 |
                 v
         query_odoo (GET record from mock/real Odoo API)
                 |
                 v
         diagnose (rules over record state + memory; LLM-swappable)
                 |
                 v
         propose_action  ---[LangGraph interrupt_before]---> PAUSED
                 |                                              |
                 |                              employee confirms / declines
                 |                                              |
                 v                                              v
         execute_action (POST to Odoo, only on confirm=True) <--+
                 |
                 v
         log_memory (SQLite: query, diagnosis, action, resolved)
```

### Components

| Component | Tech | Notes |
|---|---|---|
| Router/Orchestrator | LangGraph `StateGraph` | Single graph, two branches merging at `END`. Decides domain vs. troubleshoot, and whether to execute. |
| RAG layer | ChromaDB + TF-IDF | Chunked by markdown `##` section. TF-IDF chosen over ChromaDB's default ONNX embedding function specifically to avoid a runtime download dependency — see "Design Decisions" below. |
| Memory layer | SQLite (`memory/store.py`) | One `issues` table, keyed by `employee_id` + `record_id`. No ORM, no vector store — overkill for this scope. |
| Odoo integration layer | Mock FastAPI service (`mock_odoo/`) | 5 endpoints simulating Odoo's REST/XML-RPC surface for invoices, expenses, journal entries. See section 3. |
| Diagnosis | Claude (Anthropic API) with rule-based fallback | Reasons over the live Odoo record + employee's history + raw query. Falls back to deterministic rules if `ANTHROPIC_API_KEY` isn't set or the API call fails — diagnosis is never a single point of failure. See section 4. |
| Human-in-the-loop checkpoint | LangGraph `interrupt_before=["execute_action"]` | The graph **cannot** reach the Odoo write call without external resumption. This is enforced at the graph-execution level, not a UI-layer gate that could be bypassed. |
| Frontend | Static HTML/JS (`frontend/index.html`) | No build step, no framework — talks to the assistant API directly via CORS. Renders proposed actions as explicit Confirm/Decline controls so the HITL step is visible, not just logged in JSON. |

### Human-in-the-loop design (non-negotiable, and the point of the system)

The graph is compiled with:
```python
graph.compile(checkpointer=MemorySaver(), interrupt_before=["execute_action"])
```
This means `execute_action` — the only node that calls a Odoo POST endpoint —
never runs during the initial `graph.invoke()` **when an action is actually
proposed**. The graph halts and returns control to the API layer with the
diagnosis and proposed action. A real Odoo write only happens if the caller
later calls `graph.invoke(None, config)` after injecting `confirm=True` into
the state via `graph.update_state()`. If the employee declines,
`execute_action` still runs (to reach `log_memory` cleanly) but explicitly
skips the HTTP call and records the cancellation.

When diagnosis finds nothing actionable (e.g. a journal entry validation
error, which needs a manual fix), the graph routes straight from
`propose_action` to `log_memory` without ever touching `execute_action` —
there's nothing to confirm, so there's no reason to force a confirmation
round-trip. This is a conditional edge (`route_after_diagnosis`), not a
change to the interrupt itself: the interrupt still guards the only node
capable of writing to Odoo.

This matters for a Finance system specifically: a hallucinated or wrong
diagnosis can at worst produce a bad *suggestion*, never a bad *write*.

## 3. Odoo Integration (mocked)

No live Odoo instance was available, so Odoo's REST/XML-RPC interface is
simulated with a small FastAPI service (`mock_odoo/main.py`) exposing:

- `GET /invoices/{id}` — invoice record + status
- `POST /invoices/{id}/retry_approval` — re-trigger approval workflow
- `GET /expenses/{id}` — expense record + status
- `POST /expenses/{id}/mark_paid` — simulate a payment run trigger
- `GET /journal_entries/{id}` — journal entry + validation error detail

**Swap path to real Odoo:** only `graph/orchestrator.py`'s `query_odoo` and
`execute_action` nodes call `ODOO_BASE_URL` via HTTP. Point `ODOO_BASE_URL`
at a real Odoo instance's REST layer (or replace the `httpx` calls with
`xmlrpc.client` calls to `execute_kw` on `account.move` / `hr.expense`) and
nothing else in the graph, memory layer, or API changes.

## 4. Design Decisions Worth Flagging

- **TF-IDF over ChromaDB's default embedding function.** ChromaDB's default
  `onnx_mini_lm_l6_v2` downloads a model from an external host on first use.
  On a restricted network this fails outright (confirmed during build — see
  commit history / dev notes). TF-IDF is fully local and deterministic, at
  the cost of purely semantic matching (won't catch heavy paraphrasing).
  Reasonable for a small, keyword-heavy policy corpus; swap for a real
  sentence embedding model if the doc set grows or queries get looser.
- **Diagnosis: Claude with a rule-based fallback, not Claude alone.**
  `diagnose()` calls the Anthropic API (`claude-sonnet-5`) with the live
  Odoo record, this employee's history for that record, and their raw
  query, and asks for a diagnosis plus one of a fixed allow-list of actions
  (`retry_approval`, `mark_paid`, or none). Two safety details:
  - If `ANTHROPIC_API_KEY` isn't set, the API call fails, or the model's
    JSON doesn't parse, it falls back to the original deterministic rules
    — diagnosis is never a single point of failure for the whole flow.
  - The model's `proposed_action` is validated against the same allow-list
    used by `execute_action`. If it proposes anything outside that list,
    the action is dropped (kept as `null`) and only the diagnosis text is
    kept. An LLM is never trusted to invent a new write action — the set
    of things it's *allowed* to propose is fixed in code, not in the prompt.
  - `rule_based_diagnose()` is kept as a standalone function specifically so
    it doubles as the fallback and as a fast, free path for local testing.
- **Memory is SQLite, not a vector store.** Lookups are by exact
  `employee_id` + `record_id`, which doesn't need semantic search. A vector
  store would add complexity with no benefit here.

## 5. Testing

`tests/test_e2e.py` runs against the live servers (not mocked) and covers:
- Domain expert returns a cited policy answer.
- Troubleshooter correctly returns no proposed action for a record with
  nothing to fix (e.g. already-approved invoice).
- Declining a proposed action leaves the Odoo record provably unchanged.
- Confirming a proposed action provably changes the Odoo record.
- A second query about the same employee + record surfaces "prior issue"
  from memory.

One real bug these tests caught during development: the graph originally
interrupted before `execute_action` unconditionally, even when `diagnose()`
found nothing actionable — which meant `log_memory` never ran and those
cases were silently dropped. Fixed by adding a conditional edge
(`route_after_diagnosis`) that only routes through the interrupt-guarded
`execute_action` node when there's an actual action to confirm.

Run with:
```bash
# servers must be running first (see README)
pytest tests/test_e2e.py -v
```

## 6. What's Not Built (explicitly out of scope for 48h)

- Real Odoo XML-RPC client (interface designed for a drop-in swap, not built)
- Multi-turn conversational memory within a single chat session (each `/chat`
  call is stateless aside from the employee/record history lookup)
- Auth/permissions on the assistant API
