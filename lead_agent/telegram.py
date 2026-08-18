"""Telegram approval channel.

Every new lead is pushed as a card with inline buttons. Nothing is sent to the
lead until the operator taps "אישור ושליחה".
"""
import html
import logging
import re

import requests

from . import config

logger = logging.getLogger(__name__)

API_BASE = "https://api.telegram.org/bot{token}/{method}"

# Marker embedded in the "edit draft" prompt so the reply can be routed back
# to the right lead without server-side session state.
EDIT_MARKER = "✏️ עריכת טיוטה לליד #"
_EDIT_RE = re.compile(re.escape(EDIT_MARKER) + r"(\d+)")

PROJECT_LABELS = {
    "web_development": "פיתוח אתר",
    "mobile_app": "אפליקציה",
    "ecommerce": "חנות אונליין",
    "automation": "אוטומציה",
    "ai_agent": "סוכן AI",
    "design": "עיצוב",
    "marketing": "שיווק",
    "consulting": "ייעוץ",
    "maintenance": "תחזוקה",
    "renovation": "שיפוץ",
    "construction": "בנייה",
    "other": "אחר",
    "unknown": "לא ידוע",
}

CHANNEL_LABELS = {"email": "📧 מייל", "whatsapp": "💬 וואטסאפ"}


def _call(method, payload):
    if not config.TELEGRAM_TOKEN:
        logger.warning("TELEGRAM_BOT_TOKEN not set; skipping %s", method)
        return None
    try:
        response = requests.post(
            API_BASE.format(token=config.TELEGRAM_TOKEN, method=method),
            json=payload,
            timeout=config.HTTP_TIMEOUT,
        )
        data = response.json()
        if not data.get("ok"):
            logger.error("Telegram %s failed: %s", method, data)
        return data
    except requests.RequestException as exc:
        logger.error("Telegram %s error: %s", method, exc)
        return None


def _esc(value):
    return html.escape(str(value)) if value not in (None, "") else "—"


def format_lead_card(lead):
    missing = lead.get("missing_fields") or "[]"
    budget = lead.get("budget") or (
        f"{lead['budget_amount']:,.0f} {lead.get('budget_currency') or ''}".strip()
        if lead.get("budget_amount") else None
    )
    confidence = lead.get("confidence")
    lines = [
        "🎯 <b>ליד חדש</b>",
        "",
        f"👤 <b>שם:</b> {_esc(lead.get('name'))}",
        f"🏢 <b>חברה:</b> {_esc(lead.get('company'))}",
        f"📞 <b>טלפון:</b> {_esc(lead.get('phone'))}",
        f"📧 <b>מייל:</b> {_esc(lead.get('email'))}",
        f"🛠 <b>סוג פרויקט:</b> {_esc(PROJECT_LABELS.get(lead.get('project_type'), lead.get('project_type')))}",
        f"💰 <b>תקציב משוער:</b> {_esc(budget)}",
        f"🗓 <b>לוח זמנים:</b> {_esc(lead.get('timeline'))}",
        f"📥 <b>מקור:</b> {_esc(CHANNEL_LABELS.get(lead.get('source'), lead.get('source')))}",
    ]
    if lead.get("notes"):
        lines += ["", f"📝 {_esc(lead['notes'])}"]
    if confidence is not None:
        flag = "⚠️ " if confidence < 0.6 else ""
        lines.append(f"\n{flag}<i>ביטחון חילוץ: {confidence:.0%}</i>")
    if missing not in ("[]", "", None):
        lines.append(f"<i>חסר במקור: {_esc(missing)}</i>")
    lines += [
        "",
        "✍️ <b>טיוטת תשובה ראשונה:</b>",
        f"<pre>{_esc(lead.get('draft_reply'))}</pre>",
        "",
        f"<i>נשמר ב-CRM כליד #{lead['id']}</i>",
    ]
    return "\n".join(lines)


def approval_keyboard(lead_id):
    return {
        "inline_keyboard": [
            [
                {"text": "✅ אישור ושליחה", "callback_data": f"approve:{lead_id}"},
                {"text": "✏️ עריכה", "callback_data": f"edit:{lead_id}"},
            ],
            [
                {"text": "🔄 טיוטה חדשה", "callback_data": f"redraft:{lead_id}"},
                {"text": "🗑 דחייה", "callback_data": f"reject:{lead_id}"},
            ],
        ]
    }


def send_approval_request(lead, chat_id=None):
    return _call("sendMessage", {
        "chat_id": chat_id or config.TELEGRAM_CHAT_ID,
        "text": format_lead_card(lead),
        "parse_mode": "HTML",
        "reply_markup": approval_keyboard(lead["id"]),
    })


def update_card(chat_id, message_id, lead, footer=None, keyboard=None):
    text = format_lead_card(lead)
    if footer:
        text += f"\n\n{footer}"
    payload = {
        "chat_id": chat_id,
        "message_id": message_id,
        "text": text,
        "parse_mode": "HTML",
    }
    if keyboard is not None:
        payload["reply_markup"] = keyboard
    return _call("editMessageText", payload)


def answer_callback(callback_id, text=None):
    payload = {"callback_query_id": callback_id}
    if text:
        payload["text"] = text
    return _call("answerCallbackQuery", payload)


def send_message(text, chat_id=None, force_reply=False):
    payload = {
        "chat_id": chat_id or config.TELEGRAM_CHAT_ID,
        "text": text,
        "parse_mode": "HTML",
    }
    if force_reply:
        payload["reply_markup"] = {"force_reply": True, "selective": True}
    return _call("sendMessage", payload)


def request_draft_edit(lead_id, chat_id):
    return send_message(
        f"{EDIT_MARKER}{lead_id}\nשלח/י בהודעת תשובה את הנוסח המתוקן.",
        chat_id=chat_id,
        force_reply=True,
    )


def parse_edit_target(reply_to_text):
    """Return the lead id an 'edit draft' reply refers to, or None."""
    match = _EDIT_RE.search(reply_to_text or "")
    return int(match.group(1)) if match else None
