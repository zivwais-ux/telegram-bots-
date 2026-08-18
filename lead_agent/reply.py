"""Draft the first reply to a lead.

The draft is never sent automatically — it is stored on the CRM record and
shown in Telegram for approval.
"""
import logging

from . import config
from .extractor import _client

logger = logging.getLogger(__name__)

_FIELD_LABELS = {
    "name": "the lead's full name",
    "phone": "a phone number",
    "email": "an email address",
    "project_type": "what kind of project this is",
    "budget": "the approximate budget",
    "timeline": "the desired timeline",
}

SYSTEM_PROMPT = """You write the first reply a small business sends to an inbound lead.

Requirements:
- Write in the language given as `Reply language`. If it is Hebrew, use natural business Hebrew, not translated English.
- Keep it short: a greeting by name, one sentence showing you understood their request, the questions you were asked to ask, and a clear next step.
- Ask only about the fields listed under `Still missing`. Never ask for something the lead already provided.
- Never quote a price, promise a delivery date, or commit to anything. Offer a short call instead.
- Match the channel: an email reply may have a subject line; a WhatsApp reply must be a single short message with no subject and no formal letter layout.
- Output only the message text itself. No preamble, no commentary, no placeholders like [NAME] — if a name is unknown, use a neutral greeting instead."""


def _channel_note(channel):
    if channel == "whatsapp":
        return ("Channel: WhatsApp. Write one short message (up to ~60 words), "
                "warm and direct, no subject line.")
    return ("Channel: email. Start with 'נושא: ...' (or 'Subject: ...' in English) "
            "on the first line, then a blank line, then the body (up to ~120 words).")


def build_prompt(lead, channel):
    missing = lead.get("missing_fields") or []
    lines = [
        _channel_note(channel),
        f"Reply language: {lead.get('language') or config.REPLY_LANGUAGE}",
        "",
        "Lead details:",
        f"- Name: {lead.get('name') or 'unknown'}",
        f"- Company: {lead.get('company') or 'unknown'}",
        f"- Project type: {lead.get('project_type') or 'unknown'}",
        f"- What they asked for: {lead.get('project_description') or 'unclear'}",
        f"- Budget: {lead.get('budget') or 'not mentioned'}",
        f"- Timeline: {lead.get('timeline') or 'not mentioned'}",
        f"- Urgency: {lead.get('urgency') or 'medium'}",
        "",
        "Still missing (ask about these, and nothing else): "
        + (", ".join(_FIELD_LABELS.get(f, f) for f in missing) or "nothing — just confirm and propose a call"),
    ]
    if config.BUSINESS_NAME:
        lines += ["", f"You are writing on behalf of: {config.BUSINESS_NAME}"]
    if config.BUSINESS_DESCRIPTION:
        lines.append(f"What the business does: {config.BUSINESS_DESCRIPTION}")
    if config.AGENT_SIGNATURE:
        lines.append(f"Sign off as: {config.AGENT_SIGNATURE}")
    return "\n".join(lines)


def _fallback_draft(lead, channel):
    """Template used when Claude is unavailable, so approval still has content."""
    name = lead.get("name")
    greeting = f"היי {name}," if name else "היי,"
    questions = {
        "phone": "מה מספר הטלפון הנוח ליצירת קשר?",
        "email": "מה כתובת המייל שלך?",
        "project_type": "על איזה סוג פרויקט מדובר?",
        "budget": "מה טווח התקציב המשוער?",
        "timeline": "מתי היית רוצה להתחיל?",
        "name": "איך אפשר לפנות אליך?",
    }
    asks = [questions[f] for f in (lead.get("missing_fields") or []) if f in questions]
    body = [greeting, "תודה על הפנייה — קיבלתי את הפרטים ואשמח לעזור."]
    if asks:
        body.append("כדי לתת הצעה מדויקת, כמה שאלות קצרות:")
        body.extend(f"• {ask}" for ask in asks)
    body.append("נוח לך שנקבע שיחה קצרה השבוע?")
    if config.AGENT_SIGNATURE:
        body.append(config.AGENT_SIGNATURE)
    text = "\n".join(body)
    if channel == "email":
        text = "נושא: תודה על הפנייה\n\n" + text
    return text


def draft_reply(lead, channel="email"):
    """Return the draft first reply as plain text."""
    try:
        client = _client()
        response = client.messages.create(
            model=config.CLAUDE_MODEL,
            max_tokens=2000,
            system=SYSTEM_PROMPT,
            thinking={"type": "adaptive"},
            output_config={"effort": "medium"},
            messages=[{"role": "user", "content": build_prompt(lead, channel)}],
        )
        text = "".join(b.text for b in response.content if b.type == "text").strip()
        return text or _fallback_draft(lead, channel)
    except Exception as exc:  # noqa: BLE001 - a draft must always exist to approve
        logger.warning("Claude drafting failed (%s); using template draft", exc)
        return _fallback_draft(lead, channel)
