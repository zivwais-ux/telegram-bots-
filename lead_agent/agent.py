"""The lead intake agent.

    inbound message -> extract fields -> write the CRM record ->
    draft the first reply -> ask the operator for approval

Nothing reaches the lead without an explicit approval tap in Telegram.
"""
import json
import logging

from . import channels, db, extractor, reply, senders, telegram

logger = logging.getLogger(__name__)


def _notes(extracted):
    parts = [extracted.get("summary") or extracted.get("project_description") or ""]
    if extracted.get("urgency") == "high":
        parts.append("[דחוף]")
    return " ".join(p for p in parts if p).strip() or None


def intake(channel, payload):
    """Process one inbound message end to end.

    Returns a dict describing what happened: created / duplicate / ignored.
    """
    message = channels.parse(channel, payload)
    if not message["body"] and not message.get("subject"):
        return {"status": "ignored", "reason": "empty message"}

    existing = db.find_by_source_ref(channel, message.get("source_ref"))
    if existing:
        return {"status": "duplicate", "lead_id": existing["id"]}

    extracted = extractor.extract(message)

    if not extracted.get("is_lead", True):
        logger.info("Message from %s classified as not-a-lead; skipping",
                    message.get("sender_email") or message.get("sender_phone"))
        return {"status": "ignored", "reason": "not a lead"}

    lead = db.create_lead({
        "name": extracted.get("name") or message.get("sender_name") or "לא ידוע",
        "company": extracted.get("company") or None,
        "email": extracted.get("email") or message.get("sender_email"),
        "phone": extracted.get("phone") or message.get("sender_phone"),
        "notes": _notes(extracted),
        "project_type": extracted.get("project_type"),
        "budget": extracted.get("budget") or None,
        "budget_amount": extracted.get("budget_amount") or None,
        "budget_currency": extracted.get("budget_currency") or None,
        "timeline": extracted.get("timeline") or None,
        "source": channel,
        "source_ref": message.get("source_ref"),
        "raw_message": message.get("body"),
        "reply_channel": channel,
        "confidence": extracted.get("confidence"),
        "missing_fields": extracted.get("missing_fields"),
        "extracted_by": extracted.get("extracted_by"),
        "approval_status": "pending",
        "status": "new",
    })

    draft = reply.draft_reply(
        {**extracted, "missing_fields": extracted.get("missing_fields") or []}, channel
    )
    lead = db.update_lead(lead["id"], {"draft_reply": draft})

    senders.push_to_external_crm(lead)
    telegram.send_approval_request(lead)

    return {"status": "created", "lead_id": lead["id"], "lead": lead}


def regenerate_draft(lead_id):
    """Re-draft the first reply for an existing lead."""
    lead = db.get_lead(lead_id)
    if not lead:
        return None
    try:
        missing = json.loads(lead.get("missing_fields") or "[]")
    except (ValueError, TypeError):
        missing = []
    draft = reply.draft_reply(
        {
            "name": lead.get("name"),
            "company": lead.get("company"),
            "project_type": lead.get("project_type"),
            "project_description": lead.get("raw_message"),
            "budget": lead.get("budget"),
            "timeline": lead.get("timeline"),
            "missing_fields": missing,
            "language": None,
        },
        lead.get("reply_channel") or lead.get("source") or "email",
    )
    return db.update_lead(lead_id, {"draft_reply": draft})


def approve(lead_id):
    """Send the approved draft and mark the lead as contacted."""
    lead = db.get_lead(lead_id)
    if not lead:
        return None, "הליד לא נמצא"
    if lead.get("approval_status") == "approved":
        return lead, "כבר אושר קודם"

    sent, detail = senders.send_reply(lead)
    updated = db.update_lead(lead_id, {
        "approval_status": "approved",
        "status": "contacted" if sent else "approved_not_sent",
        "approved_at": db.utcnow(),
    })
    senders.push_to_external_crm(updated)
    return updated, detail


def reject(lead_id):
    lead = db.get_lead(lead_id)
    if not lead:
        return None
    return db.update_lead(lead_id, {"approval_status": "rejected", "status": "dropped"})


def set_draft(lead_id, text):
    return db.update_lead(lead_id, {"draft_reply": text})


# --- Telegram callback routing -------------------------------------------

def handle_callback(callback):
    """Handle a tap on one of the approval buttons."""
    data = callback.get("data") or ""
    message = callback.get("message") or {}
    chat_id = (message.get("chat") or {}).get("id")
    message_id = message.get("message_id")
    callback_id = callback.get("id")

    action, _, raw_id = data.partition(":")
    if not raw_id.isdigit():
        telegram.answer_callback(callback_id, "פעולה לא מוכרת")
        return {"status": "ignored"}
    lead_id = int(raw_id)

    if action == "approve":
        lead, detail = approve(lead_id)
        if not lead:
            telegram.answer_callback(callback_id, detail)
            return {"status": "not_found"}
        telegram.answer_callback(callback_id, detail)
        telegram.update_card(chat_id, message_id, lead,
                             footer=f"✅ <b>אושר</b> — {detail}", keyboard={"inline_keyboard": []})
        return {"status": "approved", "lead_id": lead_id, "detail": detail}

    if action == "reject":
        lead = reject(lead_id)
        telegram.answer_callback(callback_id, "הליד נדחה")
        if lead:
            telegram.update_card(chat_id, message_id, lead,
                                 footer="🗑 <b>נדחה</b>", keyboard={"inline_keyboard": []})
        return {"status": "rejected", "lead_id": lead_id}

    if action == "redraft":
        telegram.answer_callback(callback_id, "מכין טיוטה חדשה…")
        lead = regenerate_draft(lead_id)
        if lead:
            telegram.update_card(chat_id, message_id, lead,
                                 keyboard=telegram.approval_keyboard(lead_id))
        return {"status": "redrafted", "lead_id": lead_id}

    if action == "edit":
        telegram.answer_callback(callback_id, "שלח/י את הנוסח המתוקן")
        telegram.request_draft_edit(lead_id, chat_id)
        return {"status": "edit_requested", "lead_id": lead_id}

    telegram.answer_callback(callback_id, "פעולה לא מוכרת")
    return {"status": "ignored"}


def handle_message(message):
    """Handle a plain Telegram message — used for the 'edit draft' reply."""
    reply_to = (message.get("reply_to_message") or {}).get("text")
    lead_id = telegram.parse_edit_target(reply_to)
    if lead_id is None:
        return {"status": "ignored"}

    text = (message.get("text") or "").strip()
    if not text:
        return {"status": "ignored"}

    lead = set_draft(lead_id, text)
    if not lead:
        return {"status": "not_found"}
    telegram.send_approval_request(lead, chat_id=(message.get("chat") or {}).get("id"))
    return {"status": "draft_updated", "lead_id": lead_id}


def handle_update(update):
    """Entry point for a Telegram webhook update."""
    if "callback_query" in update:
        return handle_callback(update["callback_query"])
    if "message" in update:
        return handle_message(update["message"])
    return {"status": "ignored"}
