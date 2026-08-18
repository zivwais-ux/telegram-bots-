# סוכן קליטת לידים

ליד נכנס במייל או בוואטסאפ → הסוכן מחלץ שם, טלפון, סוג פרויקט ותקציב משוער →
כותב רשומה ל-CRM → מכין טיוטת תשובה ראשונה → שולח לך לאישור בטלגרם.
**שום דבר לא נשלח ללקוח לפני שאתה מאשר.**

## הזרימה

```
מייל / וואטסאפ
      │  POST /webhook/email  |  POST /webhook/whatsapp
      ▼
 נרמול ההודעה           lead_agent/channels.py
      ▼
 חילוץ שדות (Claude)    lead_agent/extractor.py   ← נפילה חכמה ל-regex אם אין API
      ▼
 רשומה ב-CRM            lead_agent/db.py          (+ webhook ל-CRM חיצוני)
      ▼
 טיוטת תשובה ראשונה     lead_agent/reply.py
      ▼
 כרטיס אישור בטלגרם     lead_agent/telegram.py
      │
      ├─ ✅ אישור ושליחה → התשובה נשלחת בערוץ שממנו הליד הגיע
      ├─ ✏️ עריכה        → שולחים נוסח מתוקן בהודעת reply
      ├─ 🔄 טיוטה חדשה   → הסוכן מנסח מחדש
      └─ 🗑 דחייה        → הליד מסומן כנדחה, כלום לא נשלח
```

## מה מחולץ מכל הודעה

שם, חברה, טלפון (מנורמל ל-E.164), מייל, סוג פרויקט (מתוך רשימה סגורה), תיאור
הפרויקט, תקציב כלשון הלקוח + סכום מספרי + מטבע, לוח זמנים, שפת ההודעה, דחיפות,
ורשימת השדות שחסרים — שהם בדיוק מה שהטיוטה שואלת עליו. בנוסף `is_lead`, שמסנן
ספאם, ניוזלטרים והתראות אוטומטיות לפני שהם מגיעים ל-CRM.

## הפעלה

```bash
pip install -r requirements.txt
python app.py            # ברירת מחדל: http://0.0.0.0:5001
python -m unittest discover -s tests
```

## משתני סביבה

| משתנה | חובה | תפקיד |
|---|---|---|
| `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID` | ✅ | ערוץ האישור |
| `ANTHROPIC_API_KEY` | מומלץ | חילוץ וניסוח ב-Claude. בלעדיו הסוכן עובד על regex ותבניות |
| `INTAKE_SECRET` | מומלץ | סוד משותף ל-webhooks הנכנסים (`X-Intake-Secret`) |
| `TELEGRAM_WEBHOOK_SECRET` | מומלץ | אימות ה-callbacks מטלגרם |
| `CLAUDE_MODEL` | | ברירת מחדל `claude-opus-5` |
| `LEADS_DB_PATH` | | ברירת מחדל `leads.db` |
| `CRM_WEBHOOK_URL`, `CRM_WEBHOOK_TOKEN` | | שיקוף כל ליד ל-CRM חיצוני |
| `SMTP_HOST`, `SMTP_PORT`, `SMTP_USER`, `SMTP_PASSWORD`, `SMTP_FROM` | | שליחת התשובה במייל |
| `WHATSAPP_ACCOUNT_SID`, `WHATSAPP_AUTH_TOKEN`, `WHATSAPP_FROM` | | שליחה בוואטסאפ (Twilio) |
| `BUSINESS_NAME`, `BUSINESS_DESCRIPTION`, `AGENT_SIGNATURE` | | הקשר עסקי לניסוח הטיוטה |

בלי הגדרות SMTP/וואטסאפ הליד עדיין נקלט, מתועד ומאושר — הוא פשוט מסומן
`approved_not_sent` והסיבה מוצגת בטלגרם.

## חיבור הערוצים

**טלגרם** — רושמים את ה-webhook פעם אחת:

```bash
curl "https://api.telegram.org/bot$TELEGRAM_BOT_TOKEN/setWebhook" \
  -d "url=https://YOUR-HOST/telegram/webhook" \
  -d "secret_token=$TELEGRAM_WEBHOOK_SECRET"
```

**מייל** — מפנים אליו כל שירות שדוחף מייל נכנס כ-POST: SendGrid Inbound Parse,
Mailgun Routes, Postmark, או Zapier/Make. הפורמטים האלה מזוהים אוטומטית.

**וואטסאפ** — Twilio (form-encoded) או Meta / 360dialog Cloud API. שניהם נתמכים
באותו endpoint.

```bash
curl -X POST https://YOUR-HOST/webhook/email \
  -H "X-Intake-Secret: $INTAKE_SECRET" -H "Content-Type: application/json" \
  -d '{"from":"דנה לוי <dana@example.com>","subject":"אתר חדש",
       "text":"היי, מחפשת אתר תדמית. תקציב בערך 25 אלף שח. 054-1234567",
       "message_id":"<abc@mail>"}'
```

## Endpoints

| Method | Path | תיאור |
|---|---|---|
| `POST` | `/webhook/email` | קליטת ליד ממייל |
| `POST` | `/webhook/whatsapp` | קליטת ליד מוואטסאפ |
| `POST` | `/telegram/webhook` | אישור / עריכה / דחייה |
| `POST` | `/leads/<id>/approve` | אישור מחוץ לטלגרם |
| `GET` | `/leads`, `/leads/<id>` | קריאת ה-CRM (`?approval_status=pending`) |
| `POST` | `/add_lead`, `GET /` | הטופס הידני המקורי |
| `GET` | `/health` | אילו יכולות מוגדרות בפועל |

## החלטות שכדאי להכיר

- **ה-CRM הוא טבלת ה-SQLite הקיימת**, שהורחבה בהגירה לא-הרסנית: `leads.db`
  ותיק ממשיך לעבוד, השורות הישנות נשמרות והטופס הידני לא נשבר. ל-CRM חיצוני
  יש `CRM_WEBHOOK_URL`.
- **כפילויות נחסמות** לפי מזהה ההודעה של הספק, כך ש-retry של webhook לא יוצר
  ליד שני ולא מציף אותך בכרטיסים.
- **הסוכן לא נופל בלי Claude.** אין מפתח או ה-API לא זמין → חילוץ regex וטיוטת
  תבנית, עם `confidence: 0.35` שמסומן בכרטיס. עדיף ליד עם פערים מליד שאבד.
- **הטיוטה שואלת רק על מה שחסר**, בשפת ההודעה, ולא מתחייבת למחיר או לתאריך.
