"""Normalize inbound email / WhatsApp payloads into one message shape.

Every provider posts a different JSON (or form) body. Each parser here maps
one provider family onto the same dict:

    {
      "channel": "email" | "whatsapp",
      "sender_name": str | None,
      "sender_email": str | None,
      "sender_phone": str | None,
      "subject": str | None,
      "body": str,
      "source_ref": str | None,   # provider message id, used for idempotency
    }
"""
import re

_HTML_TAG = re.compile(r"<[^>]+>")
_WS = re.compile(r"[ \t]*\n[ \t]*")
_ADDRESS = re.compile(r"^\s*(?:\"?(?P<name>[^\"<]*?)\"?\s*)?<?(?P<email>[^\s<>]+@[^\s<>]+?)>?\s*$")


def strip_html(text):
    if not text:
        return ""
    text = re.sub(r"(?is)<(script|style).*?</\1>", " ", text)
    text = re.sub(r"(?i)<br\s*/?>|</p>", "\n", text)
    text = _HTML_TAG.sub(" ", text)
    text = (text.replace("&nbsp;", " ").replace("&amp;", "&")
                .replace("&lt;", "<").replace("&gt;", ">").replace("&quot;", '"'))
    text = re.sub(r"[ \t]{2,}", " ", text)
    return _WS.sub("\n", text).strip()


def split_address(value):
    """'Dana Levi <dana@x.com>' -> ('Dana Levi', 'dana@x.com')."""
    if not value:
        return None, None
    match = _ADDRESS.match(value)
    if not match:
        return value.strip() or None, None
    name = (match.group("name") or "").strip() or None
    return name, match.group("email").strip().lower()


def _first(payload, *keys):
    for key in keys:
        value = payload.get(key)
        if value not in (None, ""):
            return value
    return None


def parse_email(payload):
    """Handles SendGrid Inbound Parse, Mailgun, Postmark, Zapier and plain JSON."""
    sender = _first(payload, "from", "From", "sender", "FromFull", "from_email")
    if isinstance(sender, dict):  # Postmark FromFull
        sender_name = sender.get("Name")
        sender_email = (sender.get("Email") or "").lower() or None
    else:
        sender_name, sender_email = split_address(sender)

    sender_name = _first(payload, "from_name", "FromName") or sender_name

    body = _first(payload, "text", "TextBody", "body-plain", "body", "stripped-text")
    if not body:
        body = strip_html(_first(payload, "html", "HtmlBody", "body-html") or "")

    return {
        "channel": "email",
        "sender_name": sender_name,
        "sender_email": sender_email,
        "sender_phone": None,
        "subject": _first(payload, "subject", "Subject"),
        "body": (body or "").strip(),
        "source_ref": _first(payload, "message_id", "MessageID", "Message-Id", "id"),
    }


def _clean_phone(value):
    if not value:
        return None
    value = str(value).replace("whatsapp:", "").strip()
    cleaned = re.sub(r"[^\d+]", "", value)
    return cleaned or None


def parse_whatsapp(payload):
    """Handles Twilio (form-encoded), 360dialog/Meta Cloud API and plain JSON."""
    # Meta / 360dialog Cloud API nests the message under entry->changes->value.
    try:
        value = payload["entry"][0]["changes"][0]["value"]
        message = value["messages"][0]
        contacts = value.get("contacts") or [{}]
        return {
            "channel": "whatsapp",
            "sender_name": (contacts[0].get("profile") or {}).get("name"),
            "sender_email": None,
            "sender_phone": _clean_phone(message.get("from")),
            "subject": None,
            "body": ((message.get("text") or {}).get("body")
                     or (message.get("button") or {}).get("text") or "").strip(),
            "source_ref": message.get("id"),
        }
    except (KeyError, IndexError, TypeError):
        pass

    return {
        "channel": "whatsapp",
        "sender_name": _first(payload, "ProfileName", "profile_name", "name"),
        "sender_email": None,
        "sender_phone": _clean_phone(_first(payload, "From", "from", "WaId", "phone")),
        "subject": None,
        "body": str(_first(payload, "Body", "body", "text", "message") or "").strip(),
        "source_ref": _first(payload, "MessageSid", "SmsMessageSid", "message_id", "id"),
    }


PARSERS = {"email": parse_email, "whatsapp": parse_whatsapp}


def parse(channel, payload):
    if channel not in PARSERS:
        raise ValueError(f"unsupported channel: {channel}")
    return PARSERS[channel](payload or {})
