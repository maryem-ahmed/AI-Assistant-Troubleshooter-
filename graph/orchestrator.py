"""
LangGraph orchestrator for the Finance Assistant.

Flow:
  router -> (domain_expert | troubleshooter_intake)
  troubleshooter_intake -> check_memory -> query_odoo -> diagnose -> propose_action
  propose_action --[INTERRUPT: waits for human confirmation]--> execute_action -> log_memory

HITL is implemented with LangGraph's `interrupt_before`, not a custom flag.
The graph literally pauses before execute_action and returns control to the
caller (the FastAPI layer). Resuming with confirm=True continues to
execute_action; confirm=False routes to a cancelled/no-op end state.
"""
import re
import sys
import os
import json
from pathlib import Path
from typing import TypedDict, Optional, Literal

sys.path.append(str(Path(__file__).parent.parent))

from langgraph.graph import StateGraph, END
from langgraph.checkpoint.memory import MemorySaver

from rag.retriever import retrieve
from memory.store import init_db, log_issue, get_history_for_record
import httpx
import anthropic

ODOO_BASE_URL = "http://localhost:8000"


class AssistantState(TypedDict, total=False):
    employee_id: str
    query: str
    intent: Literal["domain", "troubleshoot"]
    # domain path
    rag_hits: list
    answer: str
    # troubleshoot path
    record_type: Optional[str]      # invoice | expense | journal_entry
    record_id: Optional[str]
    memory_hits: list
    odoo_record: dict
    diagnosis: str
    proposed_action: Optional[str]  # e.g. "retry_approval"
    action_result: Optional[dict]
    confirm: Optional[bool]         # set by caller when resuming after interrupt


# ---- Nodes ---------------------------------------------------------------

def router(state: AssistantState) -> AssistantState:
    q = state["query"].lower()
    troubleshoot_signals = ["stuck", "error", "not showing", "not working", "failed",
                             "issue", "problem", "still", "keeps", "won't", "wont"]
    is_troubleshoot = any(sig in q for sig in troubleshoot_signals) or _extract_record_id(q) is not None
    state["intent"] = "troubleshoot" if is_troubleshoot else "domain"
    return state


def _extract_record_id(text: str) -> Optional[str]:
    m = re.search(r"\b(INV-\d+|EXP-\d+|JE-\d+)\b", text.upper())
    return m.group(1) if m else None


def domain_expert(state: AssistantState) -> AssistantState:
    hits = retrieve(state["query"], k=3)
    state["rag_hits"] = hits
    if not hits:
        state["answer"] = "I couldn't find anything in the policy docs for that — please check with Finance Ops directly."
        return state
    top = hits[0]
    state["answer"] = (
        f"{top['text'][:600]}\n\n(Source: {top['source']})"
    )
    return state


def troubleshooter_intake(state: AssistantState) -> AssistantState:
    record_id = _extract_record_id(state["query"])
    if record_id and record_id.startswith("INV"):
        state["record_type"] = "invoice"
    elif record_id and record_id.startswith("EXP"):
        state["record_type"] = "expense"
    elif record_id and record_id.startswith("JE"):
        state["record_type"] = "journal_entry"
    state["record_id"] = record_id
    return state


def check_memory(state: AssistantState) -> AssistantState:
    if not state.get("record_id"):
        state["memory_hits"] = []
        return state
    state["memory_hits"] = get_history_for_record(state["employee_id"], state["record_id"])
    return state


def query_odoo(state: AssistantState) -> AssistantState:
    record_id = state.get("record_id")
    record_type = state.get("record_type")
    if not record_id or not record_type:
        state["odoo_record"] = {}
        return state
    endpoint_map = {
        "invoice": f"/invoices/{record_id}",
        "expense": f"/expenses/{record_id}",
        "journal_entry": f"/journal_entries/{record_id}",
    }
    try:
        resp = httpx.get(f"{ODOO_BASE_URL}{endpoint_map[record_type]}", timeout=5.0)
        resp.raise_for_status()
        state["odoo_record"] = resp.json()
    except Exception as e:
        state["odoo_record"] = {"error": str(e)}
    return state


def rule_based_diagnose(state: AssistantState) -> AssistantState:
    """
    Deterministic fallback diagnosis — used when no ANTHROPIC_API_KEY is set,
    or if the LLM call fails/times out. Also useful for fast local testing
    without burning API calls.
    """
    record = state.get("odoo_record", {})
    mem = state.get("memory_hits", [])
    prefix = ""
    if mem:
        prefix = f"Note: this employee had {len(mem)} prior issue(s) with this exact record. "

    if not record or record.get("error"):
        state["diagnosis"] = prefix + "Could not find this record in Odoo — verify the ID."
        state["proposed_action"] = None
        return state

    status = record.get("status")
    if state.get("record_type") == "invoice" and status == "waiting_approval":
        state["diagnosis"] = prefix + (
            f"Invoice {record['id']} has been waiting_approval since {record['submitted_at']}. "
            "This exceeds the 48h SLA. Recommended action: retry the approval workflow."
        )
        state["proposed_action"] = "retry_approval"
    elif state.get("record_type") == "expense" and status == "approved_not_paid":
        state["diagnosis"] = prefix + (
            f"Expense {record['id']} was approved but payment hasn't been triggered. "
            "Recommended action: mark as paid (simulating a payment run trigger)."
        )
        state["proposed_action"] = "mark_paid"
    elif state.get("record_type") == "journal_entry" and status == "validation_error":
        state["diagnosis"] = prefix + (
            f"Journal entry {record['id']} fails validation: {record.get('error')}. "
            "This requires a manual line-item correction — not something the assistant can auto-fix."
        )
        state["proposed_action"] = None
    else:
        state["diagnosis"] = prefix + f"Record status is '{status}' — no automated action defined for this state."
        state["proposed_action"] = None
    return state


def diagnose(state: AssistantState) -> AssistantState:
    """
    LLM-based diagnosis when ANTHROPIC_API_KEY is set, reasoning over the
    live Odoo record + this employee's history + their raw query. Falls
    back to rule_based_diagnose() with no API key, on any API error, or if
    the model returns something we can't parse — diagnosis must never be a
    single point of failure for the whole flow.
    """
    if not os.environ.get("ANTHROPIC_API_KEY"):
        return rule_based_diagnose(state)

    record = state.get("odoo_record", {})
    mem = state.get("memory_hits", [])

    if not record or record.get("error"):
        return rule_based_diagnose(state)

    VALID_ACTIONS = {"retry_approval", "mark_paid", None}

    prompt = f"""You are a Finance Ops troubleshooting assistant. Diagnose this employee's issue
using ONLY the data below — do not invent facts not present here.

Employee query: "{state['query']}"

Record type: {state.get('record_type')}
Current Odoo record: {json.dumps(record)}

This employee's past issues with this exact record ({len(mem)} found):
{json.dumps(mem) if mem else "None"}

Available actions you may propose (nothing else):
- "retry_approval": re-trigger an invoice's approval workflow (only valid if record_type is invoice and status is waiting_approval)
- "mark_paid": mark an approved expense as paid (only valid if record_type is expense and status is approved_not_paid)
- null: no automated action available (e.g. journal entry validation errors need a manual fix)

Respond with ONLY a JSON object, no other text:
{{"diagnosis": "<2-3 sentence explanation for the employee, mention prior issues if any>", "proposed_action": "<retry_approval|mark_paid|null>"}}"""

    try:
        client = anthropic.Anthropic()
        resp = client.messages.create(
            model="claude-sonnet-5",
            max_tokens=300,
            messages=[{"role": "user", "content": prompt}],
        )
        raw = resp.content[0].text.strip()
        raw = re.sub(r"^```json\s*|\s*```$", "", raw.strip())
        parsed = json.loads(raw)

        action = parsed.get("proposed_action")
        action = None if action in (None, "null", "None", "") else action
        if action not in VALID_ACTIONS:
            # Model proposed something outside the allow-list — never trust
            # an LLM to invent a new write action. Drop it, keep the diagnosis text.
            action = None

        state["diagnosis"] = parsed.get("diagnosis", "").strip() or "No diagnosis text returned."
        state["proposed_action"] = action
        return state
    except Exception as e:
        state["diagnosis_source_error"] = str(e)  # kept for debugging, harmless if unused
        return rule_based_diagnose(state)


def propose_action(state: AssistantState) -> AssistantState:
    """Terminal node before the interrupt. Nothing to compute — the interrupt
    happens on the edge INTO execute_action, defined in build_graph()."""
    return state


def execute_action(state: AssistantState) -> AssistantState:
    # This node only ever runs AFTER the graph has been resumed post-interrupt.
    # If the human declined, we skip the Odoo call entirely — this is the
    # actual enforcement point of the HITL guarantee, not just a UI gate.
    if not state.get("confirm"):
        state["action_result"] = {"ok": False, "message": "Action cancelled — not confirmed by employee."}
        return state

    record_id = state["record_id"]
    action = state["proposed_action"]
    action_map = {
        "retry_approval": f"/invoices/{record_id}/retry_approval",
        "mark_paid": f"/expenses/{record_id}/mark_paid",
    }
    if not action or action not in action_map:
        state["action_result"] = {"ok": False, "message": "No valid action to execute."}
        return state
    try:
        resp = httpx.post(f"{ODOO_BASE_URL}{action_map[action]}", timeout=5.0)
        resp.raise_for_status()
        state["action_result"] = resp.json()
    except Exception as e:
        state["action_result"] = {"ok": False, "message": str(e)}
    return state


def log_memory(state: AssistantState) -> AssistantState:
    if state.get("record_id"):
        log_issue(
            employee_id=state["employee_id"],
            record_type=state.get("record_type") or "unknown",
            record_id=state["record_id"],
            query=state["query"],
            diagnosis=state.get("diagnosis", ""),
            action_taken=state.get("proposed_action") if state.get("confirm") else None,
            resolved=bool(state.get("action_result", {}).get("ok")),
        )
    return state


# ---- Graph assembly --------------------------------------------------

def route_intent(state: AssistantState) -> str:
    return "domain_expert" if state["intent"] == "domain" else "troubleshooter_intake"


def route_after_diagnosis(state: AssistantState) -> str:
    """Only pause for human confirmation when there's actually an action
    proposed. If diagnose() found nothing actionable, skip straight to
    logging — there's nothing to confirm, and the issue should still be
    remembered for next time."""
    return "execute_action" if state.get("proposed_action") else "log_memory"


def build_graph():
    init_db()
    g = StateGraph(AssistantState)

    g.add_node("router", router)
    g.add_node("domain_expert", domain_expert)
    g.add_node("troubleshooter_intake", troubleshooter_intake)
    g.add_node("check_memory", check_memory)
    g.add_node("query_odoo", query_odoo)
    g.add_node("diagnose", diagnose)
    g.add_node("propose_action", propose_action)
    g.add_node("execute_action", execute_action)
    g.add_node("log_memory", log_memory)

    g.set_entry_point("router")
    g.add_conditional_edges("router", route_intent, {
        "domain_expert": "domain_expert",
        "troubleshooter_intake": "troubleshooter_intake",
    })
    g.add_edge("domain_expert", END)

    g.add_edge("troubleshooter_intake", "check_memory")
    g.add_edge("check_memory", "query_odoo")
    g.add_edge("query_odoo", "diagnose")
    g.add_edge("diagnose", "propose_action")
    g.add_conditional_edges("propose_action", route_after_diagnosis, {
        "execute_action": "execute_action",
        "log_memory": "log_memory",
    })
    g.add_edge("execute_action", "log_memory")
    g.add_edge("log_memory", END)

    checkpointer = MemorySaver()
    # Interrupt BEFORE execute_action ever runs on the first pass through —
    # this is the human-in-the-loop checkpoint. The graph halts here and
    # returns to the caller; nothing is written to Odoo until resumed.
    return g.compile(checkpointer=checkpointer, interrupt_before=["execute_action"])


graph = build_graph()
