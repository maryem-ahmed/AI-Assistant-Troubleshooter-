# Finance AI Assistant & Troubleshooter

See `docs/architecture.md` for the full design writeup.

## Setup

```bash
pip install -r requirements.txt
```

Diagnosis uses Claude via the Anthropic API when `ANTHROPIC_API_KEY` is set,
and falls back to deterministic rules otherwise — the app runs fully
without a key, just with simpler diagnosis text.

```bash
export ANTHROPIC_API_KEY=your-key-here   # optional
```

## Run (2 terminals)

```bash
# Terminal 1 — mock Odoo API (port 8000)
python3 -m uvicorn mock_odoo.main:app --port 8000

# Terminal 2 — assistant API (port 8001)
python3 -m uvicorn api.main:app --port 8001
```

The RAG index builds automatically on first query (or run
`python3 rag/retriever.py` to build it ahead of time).

## Try it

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

**Sample data available:**
- Invoices: `INV-2031` (waiting_approval), `INV-2045` (approved)
- Expenses: `EXP-7781` (approved_not_paid)
- Journal entries: `JE-501` (validation_error)

## Tests

With both servers running:
```bash
pytest tests/test_e2e.py -v
```
Covers both use cases end-to-end, including that declining a proposed
action provably never touches the Odoo record, and confirming provably does.

## Demo script for Loom (matches the deliverable requirement)

1. **Query (10s):** Domain question above → answer with source citation.
2. **Troubleshooting/Memory (30s):** Run the invoice troubleshooting query
   twice for the same employee — second response includes "this employee
   had N prior issue(s) with this exact record."
3. **Odoo Action (20s):** Show `GET /invoices/INV-2031` before and after
   calling `/confirm` — status flips from `waiting_approval` to `approved`.
4. **Close:** One sentence on why `execute_action` is unreachable without
   human confirmation — this is enforced by LangGraph's `interrupt_before`,
   not a UI checkbox.
