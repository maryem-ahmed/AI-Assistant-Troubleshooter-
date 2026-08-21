"""
Simple SQLite memory store: past troubleshooting issues per employee.

Deliberately dumb — one table, no ORM. This is not the interesting part
of the system; don't over-invest here.
"""
import sqlite3
import json
from datetime import datetime
from pathlib import Path
from typing import Optional

DB_PATH = Path(__file__).parent / "memory.db"


def _conn():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def init_db():
    with _conn() as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS issues (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                employee_id TEXT NOT NULL,
                record_type TEXT NOT NULL,     -- 'invoice' | 'expense' | 'journal_entry'
                record_id TEXT NOT NULL,       -- e.g. 'INV-2031'
                query TEXT NOT NULL,           -- the employee's original message
                diagnosis TEXT,                -- what the LLM concluded
                action_taken TEXT,             -- e.g. 'retry_approval' or None
                resolved INTEGER DEFAULT 0,
                created_at TEXT NOT NULL
            )
        """)


def log_issue(employee_id: str, record_type: str, record_id: str, query: str,
              diagnosis: str = "", action_taken: Optional[str] = None, resolved: bool = False):
    with _conn() as conn:
        conn.execute(
            """INSERT INTO issues
               (employee_id, record_type, record_id, query, diagnosis, action_taken, resolved, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
            (employee_id, record_type, record_id, query, diagnosis, action_taken,
             int(resolved), datetime.now().isoformat())
        )


def get_history_for_record(employee_id: str, record_id: str) -> list[dict]:
    """Past issues for this exact employee+record — this is what powers
    'you had this same invoice issue last week'."""
    with _conn() as conn:
        rows = conn.execute(
            """SELECT * FROM issues WHERE employee_id = ? AND record_id = ?
               ORDER BY created_at DESC""",
            (employee_id, record_id)
        ).fetchall()
        return [dict(r) for r in rows]


def get_history_for_employee(employee_id: str, limit: int = 10) -> list[dict]:
    with _conn() as conn:
        rows = conn.execute(
            """SELECT * FROM issues WHERE employee_id = ?
               ORDER BY created_at DESC LIMIT ?""",
            (employee_id, limit)
        ).fetchall()
        return [dict(r) for r in rows]


if __name__ == "__main__":
    init_db()
    print(f"Initialized DB at {DB_PATH}")
