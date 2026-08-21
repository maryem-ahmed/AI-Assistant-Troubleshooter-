"""
Mock Odoo REST API.

Simulates the subset of Odoo's external API surface this assistant needs:
  GET  /invoices/{id}                  -> invoice record + status
  POST /invoices/{id}/retry_approval    -> re-trigger approval workflow
  GET  /expenses/{id}                  -> expense record + status
  POST /expenses/{id}/mark_paid         -> mark expense as paid
  GET  /journal_entries/{id}            -> journal entry + validation errors

Design note: every endpoint here maps 1:1 to a real Odoo XML-RPC/REST call
(e.g. `execute_kw` on account.move, hr.expense). Swapping this module for a
real Odoo client later means changing ONLY odoo_client.py in the assistant
service — no changes to the LangGraph orchestrator or API layer.
"""
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel
from datetime import datetime, timedelta

app = FastAPI(title="Mock Odoo API")

# ---- Fake DB ---------------------------------------------------------

INVOICES = {
    "INV-2031": {
        "id": "INV-2031",
        "vendor": "Acme Supplies",
        "amount": 12500.0,
        "currency": "EGP",
        "status": "waiting_approval",
        "approver": "finance.manager@company.com",
        "submitted_at": (datetime.now() - timedelta(days=3)).isoformat(),
        "employee_id": "EMP-001",
        "history": [
            {"event": "submitted", "at": (datetime.now() - timedelta(days=3)).isoformat()},
        ],
    },
    "INV-2045": {
        "id": "INV-2045",
        "vendor": "Nile Print Co",
        "amount": 3200.0,
        "currency": "EGP",
        "status": "approved",
        "approver": "finance.manager@company.com",
        "submitted_at": (datetime.now() - timedelta(days=1)).isoformat(),
        "employee_id": "EMP-002",
        "history": [],
    },
}

EXPENSES = {
    "EXP-7781": {
        "id": "EXP-7781",
        "employee_id": "EMP-001",
        "description": "Client dinner",
        "amount": 850.0,
        "currency": "EGP",
        "status": "approved_not_paid",
        "submitted_at": (datetime.now() - timedelta(days=7)).isoformat(),
        "history": [
            {"event": "submitted", "at": (datetime.now() - timedelta(days=7)).isoformat()},
            {"event": "approved", "at": (datetime.now() - timedelta(days=5)).isoformat()},
        ],
    },
}

JOURNAL_ENTRIES = {
    "JE-501": {
        "id": "JE-501",
        "employee_id": "EMP-003",
        "status": "validation_error",
        "error": "Debit and credit lines do not balance (diff: 150.00 EGP)",
        "lines": [
            {"account": "6001 - Office Supplies", "debit": 1500.0, "credit": 0.0},
            {"account": "1000 - Bank", "debit": 0.0, "credit": 1350.0},
        ],
    },
}


# ---- Schemas -----------------------------------------------------------

class ActionResult(BaseModel):
    ok: bool
    id: str
    new_status: str
    message: str


# ---- Invoice endpoints ---------------------------------------------------

@app.get("/invoices/{invoice_id}")
def get_invoice(invoice_id: str):
    inv = INVOICES.get(invoice_id)
    if not inv:
        raise HTTPException(404, f"Invoice {invoice_id} not found")
    return inv


@app.post("/invoices/{invoice_id}/retry_approval", response_model=ActionResult)
def retry_approval(invoice_id: str):
    inv = INVOICES.get(invoice_id)
    if not inv:
        raise HTTPException(404, f"Invoice {invoice_id} not found")
    inv["status"] = "approved"
    inv["history"].append({"event": "approval_retried_and_approved", "at": datetime.now().isoformat()})
    return ActionResult(ok=True, id=invoice_id, new_status="approved",
                         message=f"Approval workflow re-triggered for {invoice_id}; auto-approved by mock rule.")


# ---- Expense endpoints ---------------------------------------------------

@app.get("/expenses/{expense_id}")
def get_expense(expense_id: str):
    exp = EXPENSES.get(expense_id)
    if not exp:
        raise HTTPException(404, f"Expense {expense_id} not found")
    return exp


@app.post("/expenses/{expense_id}/mark_paid", response_model=ActionResult)
def mark_paid(expense_id: str):
    exp = EXPENSES.get(expense_id)
    if not exp:
        raise HTTPException(404, f"Expense {expense_id} not found")
    exp["status"] = "paid"
    exp["history"].append({"event": "marked_paid", "at": datetime.now().isoformat()})
    return ActionResult(ok=True, id=expense_id, new_status="paid",
                         message=f"Expense {expense_id} marked as paid.")


# ---- Journal entry endpoints ---------------------------------------------

@app.get("/journal_entries/{entry_id}")
def get_journal_entry(entry_id: str):
    je = JOURNAL_ENTRIES.get(entry_id)
    if not je:
        raise HTTPException(404, f"Journal entry {entry_id} not found")
    return je


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=8000)
