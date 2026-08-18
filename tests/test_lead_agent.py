"""Tests for the lead intake agent.

Claude, Telegram and outbound sending are all stubbed, so the whole pipeline
is exercised offline.
"""
import json
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from lead_agent import agent, channels, db, extractor, reply, senders, telegram  # noqa: E402


class ChannelParsingTests(unittest.TestCase):
    def test_sendgrid_email(self):
        parsed = channels.parse("email", {
            "from": "דנה לוי <dana@example.com>",
            "subject": "בקשה להצעת מחיר",
            "text": "היי, אני צריכה אתר תדמית. תקציב עד 20 אלף ש\"ח. 054-1234567",
            "message_id": "<abc@mail>",
        })
        self.assertEqual(parsed["sender_email"], "dana@example.com")
        self.assertEqual(parsed["sender_name"], "דנה לוי")
        self.assertEqual(parsed["source_ref"], "<abc@mail>")

    def test_postmark_style_and_html_only_body(self):
        parsed = channels.parse("email", {
            "FromFull": {"Name": "Alex Cohen", "Email": "Alex@Example.COM"},
            "Subject": "Quote",
            "HtmlBody": "<p>Hi,<br>I need a <b>mobile app</b>.</p><script>x()</script>",
        })
        self.assertEqual(parsed["sender_email"], "alex@example.com")
        self.assertIn("mobile app", parsed["body"])
        self.assertNotIn("<b>", parsed["body"])
        self.assertNotIn("x()", parsed["body"])

    def test_twilio_whatsapp(self):
        parsed = channels.parse("whatsapp", {
            "From": "whatsapp:+972501234567",
            "ProfileName": "יוסי",
            "Body": "שלום, מעוניין באוטומציה",
            "MessageSid": "SM123",
        })
        self.assertEqual(parsed["sender_phone"], "+972501234567")
        self.assertEqual(parsed["sender_name"], "יוסי")

    def test_meta_cloud_api_whatsapp(self):
        parsed = channels.parse("whatsapp", {"entry": [{"changes": [{"value": {
            "contacts": [{"profile": {"name": "Rina"}}],
            "messages": [{"from": "972521112222", "id": "wamid.1",
                          "text": {"body": "צריכה חנות אונליין"}}],
        }}]}]})
        self.assertEqual(parsed["sender_phone"], "972521112222")
        self.assertEqual(parsed["body"], "צריכה חנות אונליין")
        self.assertEqual(parsed["source_ref"], "wamid.1")

    def test_unknown_channel_rejected(self):
        with self.assertRaises(ValueError):
            channels.parse("sms", {})


class RegexFallbackTests(unittest.TestCase):
    def test_extracts_contact_budget_and_type(self):
        message = channels.parse("email", {
            "from": "Dana <dana@example.com>",
            "text": 'היי, אני צריכה אתר תדמית חדש. התקציב שלי הוא בערך 25 אלף ש"ח. '
                    'אפשר לחזור אליי ל-054-1234567',
        })
        data = extractor.extract_with_regex(message)
        self.assertEqual(data["email"], "dana@example.com")
        self.assertEqual(data["phone"], "0541234567")
        self.assertEqual(data["project_type"], "web_development")
        self.assertEqual(data["budget_amount"], 25000)
        self.assertEqual(data["budget_currency"], "ILS")
        self.assertEqual(data["language"], "he")

    def test_dollar_budget(self):
        message = channels.parse("email", {"from": "a@b.com", "text": "Need an app, budget $12,000"})
        data = extractor.extract_with_regex(message)
        self.assertEqual(data["budget_amount"], 12000)
        self.assertEqual(data["budget_currency"], "USD")

    def test_missing_fields_reported(self):
        message = channels.parse("whatsapp", {"From": "whatsapp:+972500000000", "Body": "היי"})
        data = extractor.extract_with_regex(message)
        self.assertIn("budget", data["missing_fields"])
        self.assertIn("email", data["missing_fields"])
        self.assertNotIn("phone", data["missing_fields"])

    def test_extract_falls_back_when_claude_fails(self):
        with mock.patch.object(extractor, "extract_with_claude", side_effect=RuntimeError("no key")):
            data = extractor.extract({"channel": "email", "body": "צריך אתר", "subject": ""})
        self.assertEqual(data["extracted_by"], "regex-fallback")


class DraftTests(unittest.TestCase):
    def test_template_draft_asks_only_for_missing_fields(self):
        draft = reply._fallback_draft(
            {"name": "דנה", "missing_fields": ["budget", "timeline"]}, "whatsapp"
        )
        self.assertIn("דנה", draft)
        self.assertIn("תקציב", draft)
        self.assertIn("להתחיל", draft)
        self.assertNotIn("טלפון", draft)
        self.assertFalse(draft.startswith("נושא:"))

    def test_email_draft_carries_subject_line(self):
        draft = reply._fallback_draft({"name": "דנה", "missing_fields": []}, "email")
        self.assertTrue(draft.startswith("נושא:"))
        subject, body = senders.split_subject(draft)
        self.assertEqual(subject, "תודה על הפנייה")
        self.assertNotIn("נושא:", body)

    def test_prompt_lists_missing_fields_and_channel(self):
        prompt = reply.build_prompt(
            {"name": "Dana", "missing_fields": ["phone"], "language": "he"}, "whatsapp"
        )
        self.assertIn("WhatsApp", prompt)
        self.assertIn("a phone number", prompt)


class PipelineTests(unittest.TestCase):
    """Full intake -> CRM -> draft -> approval flow against a temp database."""

    def setUp(self):
        import tempfile

        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        patcher = mock.patch.object(
            db.config, "DB_PATH", os.path.join(self._tmp.name, "test.db")
        )
        patcher.start()
        self.addCleanup(patcher.stop)
        db.init_db()

        self.sent_cards = []
        self.delivered = []

        for target, attr, value in (
            (extractor, "extract_with_claude", mock.Mock(side_effect=RuntimeError("offline"))),
            (reply, "_client", mock.Mock(side_effect=RuntimeError("offline"))),
            (telegram, "send_approval_request",
             mock.Mock(side_effect=lambda lead, chat_id=None: self.sent_cards.append(lead))),
            (telegram, "update_card", mock.Mock()),
            (telegram, "answer_callback", mock.Mock()),
            (telegram, "request_draft_edit", mock.Mock()),
            (senders, "send_reply",
             mock.Mock(side_effect=lambda lead: (self.delivered.append(lead) or (True, "נשלח")))),
            (senders, "push_to_external_crm", mock.Mock(return_value=None)),
        ):
            p = mock.patch.object(target, attr, value)
            p.start()
            self.addCleanup(p.stop)

    def _incoming_email(self, message_id="<m1@mail>"):
        return {
            "from": "דנה לוי <dana@example.com>",
            "subject": "אתר חדש",
            "text": 'היי, מחפשת אתר תדמית. תקציב בערך 25 אלף ש"ח. 054-1234567',
            "message_id": message_id,
        }

    def test_intake_creates_record_and_draft(self):
        result = agent.intake("email", self._incoming_email())
        self.assertEqual(result["status"], "created")

        lead = db.get_lead(result["lead_id"])
        self.assertEqual(lead["email"], "dana@example.com")
        self.assertEqual(lead["project_type"], "web_development")
        self.assertEqual(lead["budget_amount"], 25000)
        self.assertEqual(lead["source"], "email")
        self.assertEqual(lead["approval_status"], "pending")
        self.assertTrue(lead["draft_reply"])
        self.assertEqual(lead["raw_message"], channels.parse("email", self._incoming_email())["body"])
        self.assertEqual(len(self.sent_cards), 1, "operator should get exactly one approval card")

    def test_nothing_is_sent_before_approval(self):
        agent.intake("email", self._incoming_email())
        self.assertEqual(self.delivered, [], "the lead must not be contacted automatically")

    def test_duplicate_message_is_not_reprocessed(self):
        first = agent.intake("email", self._incoming_email())
        second = agent.intake("email", self._incoming_email())
        self.assertEqual(second["status"], "duplicate")
        self.assertEqual(second["lead_id"], first["lead_id"])
        self.assertEqual(len(self.sent_cards), 1)

    def test_non_lead_is_skipped(self):
        with mock.patch.object(extractor, "extract_with_regex",
                               return_value={"is_lead": False, "missing_fields": []}):
            result = agent.intake("email", self._incoming_email("<spam@mail>"))
        self.assertEqual(result["status"], "ignored")
        self.assertEqual(db.list_leads(), [])

    def test_empty_message_is_ignored(self):
        self.assertEqual(agent.intake("whatsapp", {"From": "whatsapp:+9725"})["status"], "ignored")

    def test_approve_sends_and_marks_contacted(self):
        lead_id = agent.intake("email", self._incoming_email())["lead_id"]
        agent.handle_update({"callback_query": {
            "id": "cb1", "data": f"approve:{lead_id}",
            "message": {"message_id": 5, "chat": {"id": 42}},
        }})
        lead = db.get_lead(lead_id)
        self.assertEqual(lead["approval_status"], "approved")
        self.assertEqual(lead["status"], "contacted")
        self.assertEqual(len(self.delivered), 1)
        self.assertTrue(lead["approved_at"])

    def test_double_approval_does_not_send_twice(self):
        lead_id = agent.intake("email", self._incoming_email())["lead_id"]
        agent.approve(lead_id)
        agent.approve(lead_id)
        self.assertEqual(len(self.delivered), 1)

    def test_approve_records_failure_without_claiming_delivery(self):
        lead_id = agent.intake("email", self._incoming_email())["lead_id"]
        with mock.patch.object(senders, "send_reply", return_value=(False, "SMTP is not configured")):
            lead, detail = agent.approve(lead_id)
        self.assertEqual(lead["status"], "approved_not_sent")
        self.assertIn("SMTP", detail)

    def test_reject_drops_the_lead(self):
        lead_id = agent.intake("email", self._incoming_email())["lead_id"]
        agent.handle_update({"callback_query": {
            "id": "cb2", "data": f"reject:{lead_id}",
            "message": {"message_id": 5, "chat": {"id": 42}},
        }})
        lead = db.get_lead(lead_id)
        self.assertEqual(lead["approval_status"], "rejected")
        self.assertEqual(self.delivered, [])

    def test_edited_draft_replaces_the_stored_one(self):
        lead_id = agent.intake("email", self._incoming_email())["lead_id"]
        result = agent.handle_update({"message": {
            "chat": {"id": 42},
            "text": "היי דנה, נוח לך שנדבר מחר?",
            "reply_to_message": {"text": f"{telegram.EDIT_MARKER}{lead_id}\nשלח/י..."},
        }})
        self.assertEqual(result["status"], "draft_updated")
        self.assertEqual(db.get_lead(lead_id)["draft_reply"], "היי דנה, נוח לך שנדבר מחר?")

    def test_unrelated_telegram_message_is_ignored(self):
        self.assertEqual(agent.handle_update({"message": {"text": "שלום"}})["status"], "ignored")

    def test_missing_fields_stored_as_json(self):
        lead_id = agent.intake("whatsapp", {
            "From": "whatsapp:+972501234567", "Body": "היי, מעוניין באוטומציה", "MessageSid": "SM9",
        })["lead_id"]
        self.assertIsInstance(json.loads(db.get_lead(lead_id)["missing_fields"]), list)


class SchemaMigrationTests(unittest.TestCase):
    def test_existing_database_is_upgraded_in_place(self):
        import sqlite3
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "legacy.db")
            conn = sqlite3.connect(path)
            conn.execute("""CREATE TABLE leads (
                id INTEGER PRIMARY KEY, name TEXT NOT NULL, company TEXT, email TEXT,
                phone TEXT, status TEXT DEFAULT 'new', notes TEXT,
                added_date TIMESTAMP DEFAULT CURRENT_TIMESTAMP)""")
            conn.execute("INSERT INTO leads (name, email) VALUES ('ותיק', 'old@example.com')")
            conn.commit()
            conn.close()

            db.init_db(path)

            with db.connect(path) as conn:
                columns = {r["name"] for r in conn.execute("PRAGMA table_info(leads)")}
                rows = list(conn.execute("SELECT name FROM leads"))
            self.assertIn("project_type", columns)
            self.assertIn("draft_reply", columns)
            self.assertEqual(rows[0]["name"], "ותיק", "existing rows must survive the migration")


class CardRenderingTests(unittest.TestCase):
    def test_card_escapes_html_and_shows_draft(self):
        card = telegram.format_lead_card({
            "id": 7, "name": "<script>", "project_type": "web_development",
            "draft_reply": "היי & שלום", "confidence": 0.42, "missing_fields": "[]",
            "source": "email",
        })
        self.assertNotIn("<script>", card)
        self.assertIn("&lt;script&gt;", card)
        self.assertIn("פיתוח אתר", card)
        self.assertIn("היי &amp; שלום", card)
        self.assertIn("⚠️", card, "low confidence should be flagged")

    def test_keyboard_encodes_lead_id(self):
        data = [b["callback_data"] for row in telegram.approval_keyboard(9)["inline_keyboard"] for b in row]
        self.assertEqual(sorted(data), ["approve:9", "edit:9", "redraft:9", "reject:9"])

    def test_edit_marker_round_trip(self):
        self.assertEqual(telegram.parse_edit_target(f"{telegram.EDIT_MARKER}123\nfoo"), 123)
        self.assertIsNone(telegram.parse_edit_target("hello"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
