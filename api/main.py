"""
Assistant API. Two endpoints:
  POST /chat     -> runs the graph up to (and including) the interrupt point.
                     Returns either a domain answer, or a diagnosis +
                     proposed action awaiting confirmation.
  POST /confirm  -> resumes a paused graph with the employee's decision.

Thread continuity (so /confirm knows which paused run to resume) is handled
via LangGraph's checkpointer + a thread_id we mint per conversation turn.
"""
import sys
from pathlib import Path
sys.path.append(str(Path(__file__).parent.parent))

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel
import uuid

from graph.orchestrator import graph

app = FastAPI(title="Finance Assistant API")

# Local demo only — a standalone HTML frontend (opened via file:// or a
# separate dev server) needs this to call the API from the browser.
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

# thread_id -> last known state snapshot (so /confirm can report before/after)
_last_state_cache = {}


class ChatRequest(BaseModel):
    employee_id: str
    query: str


class ChatResponse(BaseModel):
    thread_id: str
    intent: str
    answer: str | None = None
    source: str | None = None
    diagnosis: str | None = None
    record_type: str | None = None
    record_id: str | None = None
    proposed_action: str | None = None
    needs_confirmation: bool = False


class ConfirmRequest(BaseModel):
    thread_id: str
    confirm: bool


@app.post("/chat", response_model=ChatResponse)
def chat(req: ChatRequest):
    thread_id = str(uuid.uuid4())
    config = {"configurable": {"thread_id": thread_id}}

    result = graph.invoke(
        {"employee_id": req.employee_id, "query": req.query},
        config=config,
    )
    _last_state_cache[thread_id] = result

    if result["intent"] == "domain":
        hits = result.get("rag_hits") or []
        return ChatResponse(
            thread_id=thread_id,
            intent="domain",
            answer=result.get("answer"),
            source=hits[0]["source"] if hits else None,
        )

    # Troubleshoot path: graph paused before execute_action (interrupt_before)
    proposed = result.get("proposed_action")
    return ChatResponse(
        thread_id=thread_id,
        intent="troubleshoot",
        diagnosis=result.get("diagnosis"),
        record_type=result.get("record_type"),
        record_id=result.get("record_id"),
        proposed_action=proposed,
        needs_confirmation=bool(proposed),
    )


@app.post("/confirm")
def confirm(req: ConfirmRequest):
    config = {"configurable": {"thread_id": req.thread_id}}
    state = graph.get_state(config)
    if not state or not state.next:
        raise HTTPException(400, "No paused action found for this thread_id (already resolved or invalid).")

    # Inject the human's decision, then resume execution from the interrupt point.
    graph.update_state(config, {"confirm": req.confirm})
    result = graph.invoke(None, config=config)

    return {
        "thread_id": req.thread_id,
        "action_result": result.get("action_result"),
    }


@app.get("/health")
def health():
    return {"status": "ok"}


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=8001)
