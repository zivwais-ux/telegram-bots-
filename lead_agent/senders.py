"""Delivery of the approved reply, and optional mirroring to an external CRM."""
import logging
import smtplib
from email.message import EmailMessage

import requests

from . import config

logger = logging.getLogger(__name__)


def split_subject(draft):
    """Pull a leading 'נושא: ...' / 'Subject: ...' line out of an email draft."""
    lines = (draft or "").splitlines()
    if lines:
        first = lines[0].strip()
        for prefix in ("נושא:", "Subject:", "subject:"):
            if first.startswith(prefix):
                subject = first[len(prefix):].strip()
                body = "\n".join(lines[1:]).lstrip("\n")
                return subject, body
    return None, draft or ""


def send_email(to_address, draft, fallback_subject="תודה על הפנייה"):
    if not (config.SMTP_HOST and config.SMTP_FROM):
        return False, "SMTP is not configured"
    if not to_address:
        return False, "the lead has no email address"

    subject, body = split_subject(draft)
    message = EmailMessage()
    message["Subject"] = subject or fallback_subject
    message["From"] = config.SMTP_FROM
    message["To"] = to_address
    message.set_content(body)

    try:
        with smtplib.SMTP(config.SMTP_HOST, config.SMTP_PORT, timeout=config.HTTP_TIMEOUT) as smtp:
            smtp.starttls()
            if config.SMTP_USER:
                smtp.login(config.SMTP_USER, config.SMTP_PASSWORD or "")
            smtp.send_message(message)
        return True, "נשלח במייל"
    except Exception as exc:  # noqa: BLE001 - surfaced to the operator in Telegram
        logger.error("SMTP send failed: %s", exc)
        return False, f"שגיאת SMTP: {exc}"


def send_whatsapp(to_phone, draft):
    if not (config.WHATSAPP_ACCOUNT_SID and config.WHATSAPP_AUTH_TOKEN and config.WHATSAPP_FROM):
        return False, "WhatsApp is not configured"
    if not to_phone:
        return False, "the lead has no phone number"

    url = (f"https://api.twilio.com/2010-04-01/Accounts/"
           f"{config.WHATSAPP_ACCOUNT_SID}/Messages.json")
    try:
        response = requests.post(
            url,
            auth=(config.WHATSAPP_ACCOUNT_SID, config.WHATSAPP_AUTH_TOKEN),
            data={
                "From": config.WHATSAPP_FROM,
                "To": to_phone if to_phone.startswith("whatsapp:") else f"whatsapp:{to_phone}",
                "Body": draft,
            },
            timeout=config.HTTP_TIMEOUT,
        )
        if response.status_code >= 300:
            logger.error("WhatsApp send failed: %s %s", response.status_code, response.text)
            return False, f"שגיאת וואטסאפ: {response.status_code}"
        return True, "נשלח בוואטסאפ"
    except requests.RequestException as exc:
        logger.error("WhatsApp send error: %s", exc)
        return False, f"שגיאת וואטסאפ: {exc}"


def send_reply(lead):
    """Deliver the approved draft over the channel the lead arrived on."""
    channel = lead.get("reply_channel") or lead.get("source")
    if channel == "whatsapp":
        return send_whatsapp(lead.get("phone"), lead.get("draft_reply"))
    return send_email(lead.get("email"), lead.get("draft_reply"))


def push_to_external_crm(lead):
    """Best-effort mirror of the record to an external CRM webhook."""
    if not config.CRM_WEBHOOK_URL:
        return None
    headers = {}
    if config.CRM_WEBHOOK_TOKEN:
        headers["Authorization"] = f"Bearer {config.CRM_WEBHOOK_TOKEN}"
    try:
        response = requests.post(
            config.CRM_WEBHOOK_URL, json=lead, headers=headers, timeout=config.HTTP_TIMEOUT
        )
        if response.status_code >= 300:
            logger.error("CRM webhook returned %s: %s", response.status_code, response.text)
            return False
        return True
    except requests.RequestException as exc:
        logger.error("CRM webhook error: %s", exc)
        return False
