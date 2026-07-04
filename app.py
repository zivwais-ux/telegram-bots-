import os
import sqlite3
from flask import Flask, request, jsonify
import requests

app = Flask(__name__)
DB_PATH = "leads.db"
TOKEN = os.getenv("TELEGRAM_BOT_TOKEN")
CHAT_ID = os.getenv("TELEGRAM_CHAT_ID")  # Your personal Telegram ID

def init_db():
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute('''CREATE TABLE IF NOT EXISTS leads (
        id INTEGER PRIMARY KEY,
        name TEXT NOT NULL,
        company TEXT,
        email TEXT,
        phone TEXT,
        status TEXT DEFAULT 'new',
        notes TEXT,
        added_date TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    )''')
    conn.commit()
    conn.close()

init_db()

def send_telegram_notification(name, company, email, phone, notes):
    """Send notification to Telegram"""
    if not TOKEN or not CHAT_ID:
        print("⚠️ TELEGRAM_BOT_TOKEN or TELEGRAM_CHAT_ID not set")
        return
    
    message = f"""
🚀 *Lead Baru!*

👤 *Nama:* {name}
🏢 *Perusahaan:* {company or 'N/A'}
📧 *Email:* {email or 'N/A'}
📞 *Telepon:* {phone or 'N/A'}
📝 *Catatan:* {notes or 'N/A'}
"""
    
    url = f"https://api.telegram.org/bot{TOKEN}/sendMessage"
    data = {
        "chat_id": CHAT_ID,
        "text": message,
        "parse_mode": "Markdown"
    }
    
    try:
        response = requests.post(url, data=data)
        if response.status_code == 200:
            print(f"✅ Notifikasi Telegram dikirim untuk: {name}")
        else:
            print(f"❌ Gagal mengirim notifikasi: {response.text}")
    except Exception as e:
        print(f"❌ Error saat mengirim Telegram: {str(e)}")

@app.route('/', methods=['GET'])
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

@app.route('/add_lead', methods=['POST'])
def add_lead_from_web():
    try:
        data = request.json
        if not data or 'name' not in data:
            return jsonify({"error": "Name required"}), 400
        
        conn = sqlite3.connect(DB_PATH)
        c = conn.cursor()
        c.execute('''INSERT INTO leads (name, company, email, phone, notes, status)
                    VALUES (?, ?, ?, ?, ?, 'new')''',
                (data.get('name'), data.get('company'), data.get('email'), data.get('phone'), data.get('notes')))
        conn.commit()
        lead_id = c.lastrowid
        conn.close()
        
        # Send Telegram notification
        send_telegram_notification(
            data.get('name'),
            data.get('company'),
            data.get('email'),
            data.get('phone'),
            data.get('notes')
        )
        
        return jsonify({"success": True, "lead_id": lead_id}), 201
    except Exception as e:
        return jsonify({"error": str(e)}), 500

@app.route('/leads', methods=['GET'])
def get_leads():
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute("SELECT id, name, company, email, status FROM leads ORDER BY added_date DESC")
    leads = c.fetchall()
    conn.close()
    leads_list = [{"id": l[0], "name": l[1], "company": l[2], "email": l[3], "status": l[4]} for l in leads]
    return jsonify(leads_list), 200

if __name__ == "__main__":
    print("🚀 Bot API Server Starting...")
    port = int(os.getenv("PORT", 5001))
    print(f"✅ Bot is running on http://0.0.0.0:{port}")
    app.run(debug=False, host='0.0.0.0', port=port)
