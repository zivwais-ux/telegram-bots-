"""SQLite-backed CRM store.

Extends the original `leads` table in place so existing rows and the original
web form keep working, and adds the fields the intake agent extracts.
"""
import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone

from . import config

# Columns added on top of the original schema (name/company/email/phone/
# status/notes/added_date). Each is applied with ALTER TABLE if missing, so
# upgrading an existing leads.db is non-destructive.
_EXTRA_COLUMNS = {
    "project_type": "TEXT",
    "budget": "TEXT",
    "budget_amount": "REAL",
    "budget_currency": "TEXT",
    "timeline": "TEXT",
    "source": "TEXT",
    "source_ref": "TEXT",
    "raw_message": "TEXT",
    "draft_reply": "TEXT",
    "reply_channel": "TEXT",
    "approval_status": "TEXT DEFAULT 'pending'",
    "confidence": "REAL",
    "missing_fields": "TEXT",
    "extracted_by": "TEXT",
    "approved_at": "TIMESTAMP",
    "updated_at": "TIMESTAMP",
}

_BASE_SCHEMA = """
CREATE TABLE IF NOT EXISTS leads (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    company TEXT,
    email TEXT,
    phone TEXT,
    status TEXT DEFAULT 'new',
    notes TEXT,
    added_date TIMESTAMP DEFAULT CURRENT_TIMESTAMP
)
"""


@contextmanager
def connect(db_path=None):
    conn = sqlite3.connect(db_path or config.DB_PATH)
    conn.row_factory = sqlite3.Row
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


def init_db(db_path=None):
    """Create the table if needed and add any missing agent columns."""
    with connect(db_path) as conn:
        conn.execute(_BASE_SCHEMA)
        existing = {row["name"] for row in conn.execute("PRAGMA table_info(leads)")}
        for column, ddl in _EXTRA_COLUMNS.items():
            if column not in existing:
                conn.execute(f"ALTER TABLE leads ADD COLUMN {column} {ddl}")
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_leads_source_ref ON leads(source, source_ref)"
        )


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


utcnow = _now


def find_by_source_ref(source, source_ref, db_path=None):
    """Look up a lead by its originating message id, for idempotent intake."""
    if not source_ref:
        return None
    with connect(db_path) as conn:
        row = conn.execute(
            "SELECT * FROM leads WHERE source = ? AND source_ref = ?",
            (source, source_ref),
        ).fetchone()
    return dict(row) if row else None


def create_lead(lead, db_path=None):
    """Insert an extracted lead and return the full stored record."""
    missing = lead.get("missing_fields") or []
    if not isinstance(missing, str):
        missing = json.dumps(missing, ensure_ascii=False)
    now = _now()
    with connect(db_path) as conn:
        cur = conn.execute(
            """INSERT INTO leads (
                name, company, email, phone, status, notes,
                project_type, budget, budget_amount, budget_currency, timeline,
                source, source_ref, raw_message, draft_reply, reply_channel,
                approval_status, confidence, missing_fields, extracted_by, updated_at
            ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                lead.get("name") or "לא ידוע",
                lead.get("company"),
                lead.get("email"),
                lead.get("phone"),
                lead.get("status", "new"),
                lead.get("notes"),
                lead.get("project_type"),
                lead.get("budget"),
                lead.get("budget_amount"),
                lead.get("budget_currency"),
                lead.get("timeline"),
                lead.get("source"),
                lead.get("source_ref"),
                lead.get("raw_message"),
                lead.get("draft_reply"),
                lead.get("reply_channel"),
                lead.get("approval_status", "pending"),
                lead.get("confidence"),
                missing,
                lead.get("extracted_by"),
                now,
            ),
        )
        lead_id = cur.lastrowid
    return get_lead(lead_id, db_path)


def get_lead(lead_id, db_path=None):
    with connect(db_path) as conn:
        row = conn.execute("SELECT * FROM leads WHERE id = ?", (lead_id,)).fetchone()
    return dict(row) if row else None


def update_lead(lead_id, fields, db_path=None):
    """Patch a lead. Unknown keys are ignored so callers can pass raw payloads."""
    allowed = set(_EXTRA_COLUMNS) | {
        "name", "company", "email", "phone", "status", "notes"
    }
    updates = {k: v for k, v in fields.items() if k in allowed}
    if not updates:
        return get_lead(lead_id, db_path)
    updates["updated_at"] = _now()
    assignments = ", ".join(f"{k} = ?" for k in updates)
    with connect(db_path) as conn:
        conn.execute(
            f"UPDATE leads SET {assignments} WHERE id = ?",
            (*updates.values(), lead_id),
        )
    return get_lead(lead_id, db_path)


def list_leads(limit=50, approval_status=None, db_path=None):
    query = "SELECT * FROM leads"
    params = []
    if approval_status:
        query += " WHERE approval_status = ?"
        params.append(approval_status)
    query += " ORDER BY added_date DESC LIMIT ?"
    params.append(limit)
    with connect(db_path) as conn:
        return [dict(row) for row in conn.execute(query, params)]
