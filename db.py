"""Database layer. Uses Postgres when DATABASE_URL is set (persistent, e.g. Neon),
otherwise a local SQLite file (handy for development). Same SQL works on both."""
import json, os, re, secrets, sqlite3
from datetime import date

DB_PATH = os.environ.get("DB_PATH", "dues.db")
_raw_url = os.environ.get("DATABASE_URL", "")
# Neon's copy button can give "psql 'postgresql://...'" -- pull the URL out of whatever was pasted
_m = re.search(r"postgres(?:ql)?://[^\s'\"]+", _raw_url)
DATABASE_URL = _m.group(0) if _m else _raw_url.strip()
USE_PG = bool(_m)

if USE_PG:
    import psycopg
    from psycopg.rows import dict_row


class _Result:
    def __init__(self, cur, lastrowid=None):
        self._cur, self.lastrowid = cur, lastrowid

    def fetchone(self):
        return self._cur.fetchone()

    def fetchall(self):
        return self._cur.fetchall()


class _Conn:
    """Tiny wrapper so the rest of the app doesn't care which database is underneath."""

    def __init__(self):
        if USE_PG:
            self.raw = psycopg.connect(DATABASE_URL, row_factory=dict_row, connect_timeout=15)
        else:
            self.raw = sqlite3.connect(DB_PATH)
            self.raw.row_factory = sqlite3.Row
            self.raw.execute("PRAGMA foreign_keys = ON")

    def execute(self, sql, args=()):
        if not USE_PG:
            cur = self.raw.execute(sql, args)
            return _Result(cur, cur.lastrowid)
        sql = sql.replace("?", "%s")
        is_insert = sql.lstrip().upper().startswith("INSERT")
        if is_insert:
            sql += " RETURNING id"
        cur = self.raw.execute(sql, tuple(args))
        return _Result(cur, cur.fetchone()["id"] if is_insert else None)

    def __enter__(self):
        return self

    def __exit__(self, et, ev, tb):
        try:
            self.raw.rollback() if et else self.raw.commit()
        finally:
            self.raw.close()


def conn():
    return _Conn()


def init():
    name = "schema_pg.sql" if USE_PG else "schema.sql"
    with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), name)) as f:
        script = f.read()
    c = _Conn()
    try:
        if USE_PG:
            c.raw.execute(script)
        else:
            c.raw.executescript(script)
        c.raw.commit()
    finally:
        c.raw.close()


def rupees(paise: int) -> str:
    return f"₹{paise / 100:,.2f}"


def paid_so_far(c, bill_id: int) -> int:
    r = c.execute("SELECT CAST(COALESCE(SUM(amount_paise),0) AS BIGINT) s FROM payments WHERE bill_id=?",
                  (bill_id,)).fetchone()
    return int(r["s"])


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
