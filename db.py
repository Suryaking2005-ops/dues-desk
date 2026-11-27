import json, os, secrets, sqlite3
from datetime import date, datetime, timedelta

DB_PATH = os.environ.get("DB_PATH", "dues.db")


def conn():
    c = sqlite3.connect(DB_PATH)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA foreign_keys = ON")
    return c


def init():
    with conn() as c, open(os.path.join(os.path.dirname(__file__), "schema.sql")) as f:
        c.executescript(f.read())


def rupees(paise: int) -> str:
    return f"₹{paise / 100:,.2f}"


def paid_so_far(c, bill_id: int) -> int:
    r = c.execute("SELECT COALESCE(SUM(amount_paise),0) s FROM payments WHERE bill_id=?", (bill_id,)).fetchone()
    return r["s"]


def refresh_status(c, bill_id: int):
    total = c.execute("SELECT total_paise FROM bills WHERE id=?", (bill_id,)).fetchone()["total_paise"]
    paid = paid_so_far(c, bill_id)
    status = "paid" if paid >= total else ("part_paid" if paid > 0 else "open")
    c.execute("UPDATE bills SET status=? WHERE id=?", (status, bill_id))


def get_or_create_buyer(c, name, phone=None, email=None, credit_days=30):
    row = c.execute("SELECT * FROM buyers WHERE lower(name)=lower(?)", (name.strip(),)).fetchone()
    if row:
        return row["id"]
    cur = c.execute(
        "INSERT INTO buyers(name,phone,email,credit_days,public_token) VALUES(?,?,?,?,?)",
        (name.strip(), phone, email, credit_days, secrets.token_urlsafe(8)),
    )
    return cur.lastrowid


def bill_view(c, row):
    total = row["total_paise"]
    paid = paid_so_far(c, row["id"])
    return {
        "bill_id": row["id"],
        "buyer": row["buyer_name"] if "buyer_name" in row.keys() else None,
        "bill_no": row["bill_no"],
        "total": rupees(total),
        "paid": rupees(paid),
        "balance": rupees(total - paid),
        "balance_paise": total - paid,
        "bill_date": row["bill_date"],
        "due_date": row["due_date"],
        "status": row["status"],
        "overdue": row["status"] != "paid" and row["due_date"] < date.today().isoformat(),
    }
