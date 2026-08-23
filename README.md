# Finance AI Assistant & Troubleshooter

An AI assistant for a Finance department that does two things:

1. **Domain Expert** — answers policy questions via RAG over Finance policy docs, with source citations.
2. **Troubleshooter** — diagnoses issues with specific records (invoices, expenses, journal entries) using memory of past issues + live record state, and **executes real corrective actions** — but only after explicit human confirmation.

Full design rationale, workflow diagram, and trade-offs are in [`docs/architecture.md`](docs/architecture.md).

> **Note on Odoo integration:** no live Odoo instance was available, so Odoo's REST interface is simulated with a small FastAPI service (`mock_odoo/`). Every endpoint maps 1:1 to a real Odoo call, and swapping in a real instance is a two-function change — see the "Odoo Integration" section of the architecture doc.

## Why this matters: the human-in-the-loop guarantee

The one non-negotiable design choice in this project: **the system can propose an action, but a human must confirm it before anything is written to Odoo.**

This isn't a UI checkbox that could be skipped — it's enforced at the LangGraph execution level. The graph is compiled with `interrupt_before=["execute_action"]`, meaning the node that calls Odoo's write endpoints is physically unreachable until a human resumes the graph with an explicit `confirm=True`. A wrong diagnosis can at worst produce a bad *suggestion* — never a bad *write*. This is proven by the test suite (`test_hitl_decline_never_writes_to_odoo`).

## Architecture at a glance

```
Employee Query
      |
      v
Router (LangGraph)
      |
      +-- domain question --> RAG (ChromaDB + TF-IDF) --> Answer with citation
      |
      +-- troubleshooting query
                 |
                 v
         check_memory (SQLite: employee_id + record_id)
                 |
                 v
         query_odoo (GET current record state)
                 |
                 v
         diagnose (Claude, with rule-based fallback)
                 |
                 v
         propose_action  ---[LangGraph interrupt]---> PAUSED, awaiting confirmation
                 |                                              |
                 v                                              v
         execute_action (POST to Odoo, only if confirmed) <-----+
                 |
                 v
         log_memory
```

| Layer | Tech | File |
|---|---|---|
| Orchestrator | LangGraph `StateGraph` | `graph/orchestrator.py` |
| RAG | ChromaDB + TF-IDF embeddings | `rag/retriever.py` |
| Memory | SQLite | `memory/store.py` |
| Mock Odoo API | FastAPI | `mock_odoo/main.py` |
| Assistant API | FastAPI | `api/main.py` |
| Chat UI | Static HTML/JS | `frontend/index.html` |
| Diagnosis | Claude API, rule-based fallback | `graph/orchestrator.py` |

## Setup

```bash
python3 -m venv venv
source venv/bin/activate
pip install -r requirements.txt
```

## Run (2 terminals)

```bash
# Terminal 1 — mock Odoo API (port 8000)
python3 -m uvicorn mock_odoo.main:app --port 8000

# Terminal 2 — assistant API (port 8001)
python3 -m uvicorn api.main:app --port 8001
```

The RAG index builds automatically on first query (or run `python3 rag/retriever.py` to build it ahead of time).

## Try it

### Option A — the chat UI (recommended)

With both servers running, open `frontend/index.html` directly in your browser — no build step, no extra server. It's a single static file that talks to `localhost:8001` via CORS.

Type a question, or click one of the example chips. Troubleshooting queries that have a fix show a "Pending approval" card with **Confirm** / **Decline** buttons — clicking Confirm is what actually writes to Odoo.

### Option B — curl

**Domain question:**
```bash
curl -X POST http://localhost:8001/chat -H "Content-Type: application/json" \
  -d '{"employee_id": "EMP-001", "query": "What is the expense approval threshold for reimbursements over 5000 EGP?"}'
```

**Troubleshooting (pauses for confirmation):**
```bash
curl -X POST http://localhost:8001/chat -H "Content-Type: application/json" \
  -d '{"employee_id": "EMP-001", "query": "My invoice INV-2031 has been stuck in waiting approval for 3 days"}'
```
Response includes `"thread_id"` and `"needs_confirmation": true`.

**Confirm the action (this is what actually writes to Odoo):**
```bash
curl -X POST http://localhost:8001/confirm -H "Content-Type: application/json" \
  -d '{"thread_id": "<paste from above>", "confirm": true}'
```

### Sample data

| Type | ID | Initial state |
|---|---|---|
| Invoice | `INV-2031` | `waiting_approval` (>48h SLA breach → action proposed) |
| Invoice | `INV-2045` | `approved` (nothing to fix) |
| Expense | `EXP-7781` | `approved_not_paid` (action proposed: mark as paid) |
| Journal entry | `JE-501` | `validation_error` (no automated fix — needs manual correction) |

Odoo state resets whenever you restart `mock_odoo` (it's in-memory, not persisted).

## Tests

With both servers running:
```bash
pytest tests/test_e2e.py -v
```
Runs against the live servers (not mocked). Covers: domain answers with citations, troubleshooter correctly finds no action when there's nothing to fix, declining an action provably never touches Odoo, confirming an action provably does, and memory correctly recognizes a repeat issue for the same employee + record.


See `docs/architecture.md` for the full reasoning behind these and other design decisions (TF-IDF over default embeddings, SQLite over a vector store for memory, LLM diagnosis with a validated action allow-list).
