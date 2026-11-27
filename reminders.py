"""Run daily by a cron job (Render Cron / Railway cron): python reminders.py
Sends stored reminder emails that are due. No AI here."""
import os, smtplib
from datetime import date, datetime
from email.message import EmailMessage
import db

SMTP_HOST, SMTP_PORT = os.environ.get("SMTP_HOST", ""), int(os.environ.get("SMTP_PORT", "587"))
SMTP_USER, SMTP_PASS = os.environ.get("SMTP_USER", ""), os.environ.get("SMTP_PASS", "")
FROM = os.environ.get("MAIL_FROM", SMTP_USER)


def send(to, subject, body):
    if not SMTP_HOST:
        print(f"[dry-run] to={to} subject={subject}\n{body}\n")
        return
    m = EmailMessage(); m["From"], m["To"], m["Subject"] = FROM, to, subject; m.set_content(body)
    with smtplib.SMTP(SMTP_HOST, SMTP_PORT) as s:
        s.starttls(); s.login(SMTP_USER, SMTP_PASS); s.send_message(m)


def run():
    if not SMTP_HOST:  # demo mode: never send, never mark anything as sent
        print("[email sending disabled: SMTP_HOST not set]")
        return
    with db.conn() as c:
        due = c.execute(
            "SELECT r.*, y.email, b.status FROM reminders r JOIN bills b ON b.id=r.bill_id "
            "JOIN buyers y ON y.id=b.buyer_id WHERE r.sent_at IS NULL AND r.send_on<=?",
            (date.today().isoformat(),)).fetchall()
        for r in due:
            if r["status"] == "paid" or not r["email"]:
                c.execute("UPDATE reminders SET sent_at='skipped' WHERE id=?", (r["id"],)); continue
            send(r["email"], r["subject"], r["message"])
            c.execute("UPDATE reminders SET sent_at=? WHERE id=?", (datetime.utcnow().isoformat(timespec='seconds'), r["id"]))


if __name__ == "__main__":
    db.init(); run()
