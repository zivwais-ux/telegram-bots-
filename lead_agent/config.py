"""Central configuration for the lead intake agent.

Every value is read from the environment so the agent can run unchanged in
local development and in production.
"""
import os

# --- Claude ---------------------------------------------------------------
ANTHROPIC_API_KEY = os.getenv("ANTHROPIC_API_KEY")
CLAUDE_MODEL = os.getenv("CLAUDE_MODEL", "claude-opus-5")

# --- Telegram (the approval channel) --------------------------------------
TELEGRAM_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN")
TELEGRAM_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID")
# Shared secret echoed by Telegram in the X-Telegram-Bot-Api-Secret-Token
# header. Set it when registering the webhook to reject forged callbacks.
TELEGRAM_WEBHOOK_SECRET = os.getenv("TELEGRAM_WEBHOOK_SECRET")

# --- Inbound webhook auth -------------------------------------------------
# Shared secret required on /webhook/email and /webhook/whatsapp, sent either
# as the X-Intake-Secret header or an ?secret= query parameter.
INTAKE_SECRET = os.getenv("INTAKE_SECRET")

# --- CRM ------------------------------------------------------------------
DB_PATH = os.getenv("LEADS_DB_PATH", "leads.db")
# Optional: mirror every new lead to an external CRM (HubSpot, Pipedrive,
# Monday, a Make/Zapier hook...). Left unset, the local SQLite table is the CRM.
CRM_WEBHOOK_URL = os.getenv("CRM_WEBHOOK_URL")
CRM_WEBHOOK_TOKEN = os.getenv("CRM_WEBHOOK_TOKEN")

# --- Outbound reply -------------------------------------------------------
SMTP_HOST = os.getenv("SMTP_HOST")
SMTP_PORT = int(os.getenv("SMTP_PORT", "587"))
SMTP_USER = os.getenv("SMTP_USER")
SMTP_PASSWORD = os.getenv("SMTP_PASSWORD")
SMTP_FROM = os.getenv("SMTP_FROM") or SMTP_USER

# Twilio-compatible WhatsApp sending.
WHATSAPP_ACCOUNT_SID = os.getenv("WHATSAPP_ACCOUNT_SID")
WHATSAPP_AUTH_TOKEN = os.getenv("WHATSAPP_AUTH_TOKEN")
WHATSAPP_FROM = os.getenv("WHATSAPP_FROM")  # e.g. "whatsapp:+972500000000"

# --- Business context fed to the drafting prompt --------------------------
BUSINESS_NAME = os.getenv("BUSINESS_NAME", "")
BUSINESS_DESCRIPTION = os.getenv("BUSINESS_DESCRIPTION", "")
AGENT_SIGNATURE = os.getenv("AGENT_SIGNATURE", "")
REPLY_LANGUAGE = os.getenv("REPLY_LANGUAGE", "he")

HTTP_TIMEOUT = float(os.getenv("HTTP_TIMEOUT", "15"))
