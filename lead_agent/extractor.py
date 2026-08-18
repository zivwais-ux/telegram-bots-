"""Turn a free-text lead message into structured CRM fields.

Uses Claude with a JSON-schema structured output. If no API key is configured,
falls back to regex heuristics so the pipeline still produces a record.
"""
import json
import logging
import re

from . import config

logger = logging.getLogger(__name__)

PROJECT_TYPES = [
    "web_development", "mobile_app", "ecommerce", "automation", "ai_agent",
    "design", "marketing", "consulting", "maintenance", "renovation",
    "construction", "other", "unknown",
]

EXTRACTION_SCHEMA = {
    "type": "object",
    "properties": {
        "name": {"type": "string", "description": "Full name of the person. Empty string if absent."},
        "company": {"type": "string"},
        "email": {"type": "string"},
        "phone": {"type": "string", "description": "Digits and an optional leading +. Empty string if absent."},
        "project_type": {"type": "string", "enum": PROJECT_TYPES},
        "project_description": {"type": "string", "description": "One sentence, in the language of the message."},
        "budget": {"type": "string", "description": "Budget as the lead phrased it, e.g. '20-30 אלף ש\"ח'. Empty if not mentioned."},
        "budget_amount": {"type": "number", "description": "Numeric estimate; midpoint of a range. 0 if unknown."},
        "budget_currency": {"type": "string", "description": "ILS, USD, EUR... Empty if unknown."},
        "timeline": {"type": "string", "description": "When they want to start or finish. Empty if not mentioned."},
        "language": {"type": "string", "description": "ISO 639-1 code of the message language, e.g. he, en, ar, ru."},
        "urgency": {"type": "string", "enum": ["low", "medium", "high"]},
        "is_lead": {"type": "boolean", "description": "False for spam, newsletters, invoices or automated notifications."},
        "confidence": {"type": "number", "description": "0-1 confidence in the extraction as a whole."},
        "missing_fields": {
            "type": "array",
            "items": {"type": "string", "enum": ["name", "phone", "email", "project_type", "budget", "timeline"]},
            "description": "Fields the message does not state and that the first reply should ask about.",
        },
        "summary": {"type": "string", "description": "Two short sentences for the CRM notes field."},
    },
    "required": [
        "name", "company", "email", "phone", "project_type", "project_description",
        "budget", "budget_amount", "budget_currency", "timeline", "language",
        "urgency", "is_lead", "confidence", "missing_fields", "summary",
    ],
    "additionalProperties": False,
}

SYSTEM_PROMPT = """You extract sales-lead details from raw inbound messages (email or WhatsApp).

Rules:
- Extract only what the message actually states. Never invent a phone number, a budget or a name.
- Leave a string field empty ("") and a number field 0 when the information is absent, and list the field in missing_fields.
- Normalize Israeli phone numbers to E.164 (+972...) when the local form is unambiguous; otherwise keep the digits as written.
- A budget range becomes budget_amount = the midpoint, with the original wording kept in budget.
- Mark is_lead = false for spam, newsletters, automated notifications, invoices, or messages from an existing supplier.
- The message may be in Hebrew, English, Arabic or Russian. Report its language in `language`, and write project_description and summary in that same language."""

_EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")
_PHONE_RE = re.compile(r"(?:\+?\d[\d\-\s().]{7,}\d)")
_BUDGET_RE = re.compile(
    r"(?:(?P<sym>[₪$€])\s*)?(?P<num>\d{1,3}(?:[,.]\d{3})+|\d+(?:\.\d+)?)\s*"
    r"(?P<mult>אלף|k|K|thousand)?\s*(?P<cur>ש[\"״']?ח|שקל(?:ים)?|ILS|NIS|USD|EUR|dollars?|euros?)?",
)
_CURRENCY_BY_SYMBOL = {"₪": "ILS", "$": "USD", "€": "EUR"}

_PROJECT_KEYWORDS = {
    "web_development": ["אתר", "website", "web app", "אתר אינטרנט", "לנדינג", "landing"],
    "mobile_app": ["אפליקציה", "app", "אנדרואיד", "android", "ios", "אייפון"],
    "ecommerce": ["חנות", "shopify", "ecommerce", "e-commerce", "וורדפרס", "woocommerce"],
    "automation": ["אוטומציה", "automation", "workflow", "זapier", "zapier", "אינטגרציה", "integration"],
    "ai_agent": ["סוכן", "agent", "בוט", "bot", "ai", "בינה מלאכותית", "chatbot", "gpt"],
    "design": ["עיצוב", "design", "לוגו", "logo", "מיתוג", "branding", "ux", "ui"],
    "marketing": ["שיווק", "marketing", "קידום", "seo", "פרסום", "ads", "קמפיין"],
    "consulting": ["ייעוץ", "consulting", "consultation"],
    "renovation": ["שיפוץ", "שיפוצים", "renovation", "remodel"],
    "construction": ["בנייה", "בניה", "construction", "קבלן"],
    "maintenance": ["תחזוקה", "maintenance", "support", "תמיכה"],
}


def _client():
    import anthropic

    if config.ANTHROPIC_API_KEY:
        return anthropic.Anthropic(api_key=config.ANTHROPIC_API_KEY)
    return anthropic.Anthropic()


def _build_prompt(message):
    parts = [f"Channel: {message.get('channel')}"]
    if message.get("subject"):
        parts.append(f"Subject: {message['subject']}")
    if message.get("sender_name"):
        parts.append(f"Sender name (from the channel metadata): {message['sender_name']}")
    if message.get("sender_email"):
        parts.append(f"Sender email (from the channel metadata): {message['sender_email']}")
    if message.get("sender_phone"):
        parts.append(f"Sender phone (from the channel metadata): {message['sender_phone']}")
    parts.append("\n--- message body ---\n" + (message.get("body") or ""))
    return "\n".join(parts)


def extract_with_claude(message):
    client = _client()
    response = client.messages.create(
        model=config.CLAUDE_MODEL,
        max_tokens=4000,
        system=SYSTEM_PROMPT,
        thinking={"type": "adaptive"},
        output_config={
            "effort": "medium",
            "format": {"type": "json_schema", "schema": EXTRACTION_SCHEMA},
        },
        messages=[{"role": "user", "content": _build_prompt(message)}],
    )
    text = next(b.text for b in response.content if b.type == "text")
    data = json.loads(text)
    data["extracted_by"] = config.CLAUDE_MODEL
    return data


def _guess_project_type(text):
    lowered = text.lower()
    for project_type, keywords in _PROJECT_KEYWORDS.items():
        if any(keyword.lower() in lowered for keyword in keywords):
            return project_type
    return "unknown"


def _guess_budget(text):
    """Best-effort budget parse. Returns (raw_text, amount, currency)."""
    best = None
    for match in _BUDGET_RE.finditer(text):
        if not (match.group("sym") or match.group("cur") or match.group("mult")):
            continue
        amount = float(match.group("num").replace(",", ""))
        if match.group("mult"):
            amount *= 1000
        currency = _CURRENCY_BY_SYMBOL.get(match.group("sym") or "")
        raw_currency = (match.group("cur") or "").lower()
        if not currency and raw_currency:
            if raw_currency.startswith(("ש", "ils", "nis")):
                currency = "ILS"
            elif raw_currency.startswith(("usd", "dollar")):
                currency = "USD"
            elif raw_currency.startswith(("eur", "euro")):
                currency = "EUR"
        if best is None or amount > best[1]:
            best = (match.group(0).strip(), amount, currency or "")
    return best or ("", 0, "")


def extract_with_regex(message):
    """Offline fallback: no API key, or Claude is unreachable."""
    body = message.get("body") or ""
    haystack = " ".join(filter(None, [message.get("subject"), body]))

    email = message.get("sender_email")
    if not email:
        found = _EMAIL_RE.search(haystack)
        email = found.group(0).lower() if found else ""

    phone = message.get("sender_phone") or ""
    if not phone:
        found = _PHONE_RE.search(haystack)
        phone = re.sub(r"[^\d+]", "", found.group(0)) if found else ""

    budget_raw, budget_amount, currency = _guess_budget(haystack)
    project_type = _guess_project_type(haystack)

    missing = [
        field for field, value in (
            ("name", message.get("sender_name")),
            ("phone", phone),
            ("email", email),
            ("budget", budget_raw),
        ) if not value
    ]
    if project_type == "unknown":
        missing.append("project_type")

    return {
        "name": message.get("sender_name") or "",
        "company": "",
        "email": email,
        "phone": phone,
        "project_type": project_type,
        "project_description": body[:200],
        "budget": budget_raw,
        "budget_amount": budget_amount,
        "budget_currency": currency,
        "timeline": "",
        "language": "he" if re.search(r"[֐-׿]", haystack) else "en",
        "urgency": "medium",
        "is_lead": bool(body.strip()),
        "confidence": 0.35,
        "missing_fields": missing,
        "summary": body[:280],
        "extracted_by": "regex-fallback",
    }


def extract(message):
    """Extract lead fields, degrading to regex if Claude is unavailable."""
    try:
        return extract_with_claude(message)
    except Exception as exc:  # noqa: BLE001 - intake must never lose a lead
        logger.warning("Claude extraction failed (%s); using regex fallback", exc)
        return extract_with_regex(message)
