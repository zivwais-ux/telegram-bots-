"""Lead intake service.

Two ways in:
  * the manual web form (kept from the original app), and
  * the intake agent webhooks — an email or WhatsApp message is parsed,
    written to the CRM, and answered with a draft the operator approves
    from Telegram.
"""
import hmac
import logging
import os

from flask import Flask, jsonify, request

from lead_agent import agent, config, db, telegram

logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"))
logger = logging.getLogger(__name__)

app = Flask(__name__)
db.init_db()


def _intake_authorized():
    """Constant-time check of the shared secret on the intake webhooks."""
    if not config.INTAKE_SECRET:
        return True
    provided = request.headers.get("X-Intake-Secret") or request.args.get("secret") or ""
    return hmac.compare_digest(provided, config.INTAKE_SECRET)


def _request_payload():
    """Accept JSON as well as the form encoding Twilio and SendGrid post."""
    payload = request.get_json(silent=True)
    if payload is None:
        payload = request.form.to_dict() or request.args.to_dict()
    return payload


@app.route("/", methods=["GET"])
def home():
    return '''<!DOCTYPE html>
<html dir="rtl">
<head>
    <meta charset="UTF-8">
    <title>טופס Lead</title>
    <style>
        body { font-family: Arial; padding: 20px; }
        form { max-width: 400px; }
        input, textarea { width: 100%; padding: 10px; margin: 10px 0; }
        button { padding: 10px 20px; background: #007bff; color: white; border: none; cursor: pointer; }
    </style>
</head>
<body>
    <h1>הוסף Lead</h1>
    <form id="leadForm">
        <input type="text" id="name" placeholder="שם" required><br>
        <input type="text" id="company" placeholder="חברה"><br>
        <input type="email" id="email" placeholder="מייל"><br>
        <input type="tel" id="phone" placeholder="טלפון"><br>
        <textarea id="notes" placeholder="הערות"></textarea><br>
        <button type="submit">שלח</button>
    </form>
    <div id="message"></div>

    <script>
    document.getElementById('leadForm').addEventListener('submit', async (e) => {
        e.preventDefault();
        const data = {
            name: document.getElementById('name').value,
            company: document.getElementById('company').value,
            email: document.getElementById('email').value,
            phone: document.getElementById('phone').value,
            notes: document.getElementById('notes').value
        };

        try {
            const response = await fetch('/add_lead', {
                method: 'POST',
                headers: {'Content-Type': 'application/json'},
                body: JSON.stringify(data)
            });

            if (response.ok) {
                document.getElementById('message').innerHTML = '✅ Lead נוסף!';
                document.getElementById('leadForm').reset();
            }
        } catch (error) {
            document.getElementById('message').innerHTML = '❌ שגיאה: ' + error;
        }
    });
    </script>
</body>
</html>'''


@app.route("/add_lead", methods=["POST"])
def add_lead_from_web():
    """Manual entry from the web form — no extraction, no draft."""
    try:
        data = request.get_json(silent=True) or {}
        if not data.get("name"):
            return jsonify({"error": "Name required"}), 400

        lead = db.create_lead({
            "name": data["name"],
            "company": data.get("company"),
            "email": data.get("email"),
            "phone": data.get("phone"),
            "notes": data.get("notes"),
            "source": "form",
            "approval_status": "manual",
        })
        telegram.send_message(
            f"🚀 <b>ליד חדש (טופס)</b>\n\n"
            f"👤 {data['name']}\n🏢 {data.get('company') or '—'}\n"
            f"📧 {data.get('email') or '—'}\n📞 {data.get('phone') or '—'}\n"
            f"📝 {data.get('notes') or '—'}"
        )
        return jsonify({"success": True, "lead_id": lead["id"]}), 201
    except Exception as exc:  # noqa: BLE001
        logger.exception("add_lead failed")
        return jsonify({"error": str(exc)}), 500


@app.route("/webhook/<channel>", methods=["POST"])
def intake_webhook(channel):
    """Inbound lead from email or WhatsApp — the agent's entry point."""
    if channel not in ("email", "whatsapp"):
        return jsonify({"error": "unknown channel"}), 404
    if not _intake_authorized():
        return jsonify({"error": "unauthorized"}), 401

    try:
        result = agent.intake(channel, _request_payload())
    except Exception as exc:  # noqa: BLE001
        logger.exception("intake failed for channel %s", channel)
        return jsonify({"error": str(exc)}), 500

    result.pop("lead", None)
    return jsonify(result), 201 if result["status"] == "created" else 200


@app.route("/telegram/webhook", methods=["POST"])
def telegram_webhook():
    """Approval taps and edited drafts come back here."""
    if config.TELEGRAM_WEBHOOK_SECRET:
        provided = request.headers.get("X-Telegram-Bot-Api-Secret-Token") or ""
        if not hmac.compare_digest(provided, config.TELEGRAM_WEBHOOK_SECRET):
            return jsonify({"error": "unauthorized"}), 401
    try:
        result = agent.handle_update(request.get_json(silent=True) or {})
    except Exception as exc:  # noqa: BLE001
        logger.exception("telegram update failed")
        return jsonify({"error": str(exc)}), 500
    return jsonify(result), 200


@app.route("/leads", methods=["GET"])
def get_leads():
    leads = db.list_leads(
        limit=int(request.args.get("limit", 50)),
        approval_status=request.args.get("approval_status"),
    )
    return jsonify(leads), 200


@app.route("/leads/<int:lead_id>", methods=["GET"])
def get_single_lead(lead_id):
    lead = db.get_lead(lead_id)
    if not lead:
        return jsonify({"error": "not found"}), 404
    return jsonify(lead), 200


@app.route("/leads/<int:lead_id>/approve", methods=["POST"])
def approve_lead(lead_id):
    """Approve outside Telegram (e.g. from a dashboard)."""
    lead, detail = agent.approve(lead_id)
    if not lead:
        return jsonify({"error": detail}), 404
    return jsonify({"lead": lead, "detail": detail}), 200


@app.route("/health", methods=["GET"])
def health():
    return jsonify({
        "ok": True,
        "telegram": bool(config.TELEGRAM_TOKEN and config.TELEGRAM_CHAT_ID),
        "claude": bool(config.ANTHROPIC_API_KEY),
        "email_sending": bool(config.SMTP_HOST),
        "whatsapp_sending": bool(config.WHATSAPP_ACCOUNT_SID),
        "external_crm": bool(config.CRM_WEBHOOK_URL),
    }), 200


if __name__ == "__main__":
    port = int(os.getenv("PORT", 5001))
    logger.info("Lead intake agent listening on http://0.0.0.0:%s", port)
    app.run(debug=False, host="0.0.0.0", port=port)
