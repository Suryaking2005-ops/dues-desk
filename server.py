"""Dues recovery app: FastAPI web app + MCP server. NO AI libraries or keys anywhere."""
import html, json, os, secrets
from datetime import date, datetime, timedelta
from typing import Optional

from fastapi import FastAPI, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from mcp.server.fastmcp import FastMCP
from mcp.server.transport_security import TransportSecuritySettings

from itsdangerous import BadSignature, TimestampSigner

import db

# --- config -----------------------------------------------------------------
MCP_SECRET = os.environ.get("MCP_SECRET", "change-me-long-random-string")  # part of the MCP URL
ADMIN_USER = os.environ.get("ADMIN_USER", "demo")
ADMIN_PASS = os.environ.get("ADMIN_PASS", "demo123")
BASE_URL = os.environ.get("BASE_URL", "http://localhost:8000")

db.init()

# --- MCP server: the only door Claude uses ----------------------------------
mcp = FastMCP(
    "Dues Recovery",
    stateless_http=True,
    json_response=True,
    streamable_http_path=f"/mcp/{MCP_SECRET}",
    transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
)


def _paise(rupees: float) -> int:
    return int(round(rupees * 100))


@mcp.tool()
def add_buyer(name: str, phone: str = "", email: str = "", credit_days: int = 30) -> dict:
    """Add a buyer (customer who buys on credit), or return the existing one with the same name."""
    with db.conn() as c:
        bid = db.get_or_create_buyer(c, name, phone or None, email or None, credit_days)
        b = c.execute("SELECT * FROM buyers WHERE id=?", (bid,)).fetchone()
        return {"buyer_id": bid, "name": b["name"], "credit_days": b["credit_days"],
                "statement_link": f"{BASE_URL}/s/{b['public_token']}"}


@mcp.tool()
def create_bill(
    buyer_name: str,
    total_rupees: float,
    items: list[dict],
    bill_date: str = "",
    credit_days: Optional[int] = None,
    bill_no: str = "",
    buyer_email: str = "",
    reminders: Optional[list[dict]] = None,
) -> dict:
    """Record a credit bill. Read it from the user's text or bill photo first.

    items: [{"name": str, "qty": number, "rate": number}]
    bill_date: YYYY-MM-DD (default today). credit_days: days until due (default = buyer's setting).
    reminders: [{"days_after_due": int (may be negative for pre-due), "subject": str, "message": str}]
      Write polite -> firm -> final messages yourself. The app only stores and sends them.
    """
    with db.conn() as c:
        bid = db.get_or_create_buyer(c, buyer_name, None, buyer_email or None, credit_days or 30)
        if buyer_email:
            c.execute("UPDATE buyers SET email=? WHERE id=?", (buyer_email, bid))
        buyer = c.execute("SELECT * FROM buyers WHERE id=?", (bid,)).fetchone()
        days = credit_days if credit_days is not None else buyer["credit_days"]
        bd = date.fromisoformat(bill_date) if bill_date else date.today()
        due = bd + timedelta(days=days)
        cur = c.execute(
            "INSERT INTO bills(buyer_id,bill_no,items_json,total_paise,bill_date,due_date) VALUES(?,?,?,?,?,?)",
            (bid, bill_no or None, json.dumps(items), _paise(total_rupees), bd.isoformat(), due.isoformat()),
        )
        bill_id = cur.lastrowid
        for r in reminders or []:
            send_on = (due + timedelta(days=int(r["days_after_due"]))).isoformat()
            c.execute("INSERT INTO reminders(bill_id,send_on,subject,message) VALUES(?,?,?,?)",
                      (bill_id, send_on, r["subject"], r["message"]))
        return {"bill_id": bill_id, "buyer": buyer["name"], "due_date": due.isoformat(),
                "reminders_scheduled": len(reminders or []),
                "statement_link": f"{BASE_URL}/s/{buyer['public_token']}",
                "dashboard": f"{BASE_URL}/bills/{bill_id}"}


@mcp.tool()
def list_dues(buyer_name: str = "", overdue_only: bool = False) -> dict:
    """List unpaid bills with balances. Optionally filter by buyer or overdue only."""
    q = ("SELECT b.*, y.name buyer_name FROM bills b JOIN buyers y ON y.id=b.buyer_id "
         "WHERE b.status!='paid'")
    args: list = []
    if buyer_name:
        q += " AND lower(y.name) LIKE ?"
        args.append(f"%{buyer_name.lower()}%")
    q += " ORDER BY b.due_date"
    with db.conn() as c:
        rows = [db.bill_view(c, r) for r in c.execute(q, args).fetchall()]
    if overdue_only:
        rows = [r for r in rows if r["overdue"]]
    total = sum(r["balance_paise"] for r in rows)
    return {"count": len(rows), "total_outstanding": db.rupees(total), "bills": rows}


@mcp.tool()
def record_payment(bill_id: int, amount_rupees: float, paid_on: str = "", note: str = "") -> dict:
    """Record a full or part payment against a bill."""
    with db.conn() as c:
        if not c.execute("SELECT 1 FROM bills WHERE id=?", (bill_id,)).fetchone():
            raise ValueError(f"No bill with id {bill_id}")
        c.execute("INSERT INTO payments(bill_id,amount_paise,paid_on,note) VALUES(?,?,?,?)",
                  (bill_id, _paise(amount_rupees), paid_on or date.today().isoformat(), note or None))
        db.refresh_status(c, bill_id)
        row = c.execute("SELECT b.*, y.name buyer_name FROM bills b JOIN buyers y ON y.id=b.buyer_id "
                        "WHERE b.id=?", (bill_id,)).fetchone()
        return db.bill_view(c, row)


@mcp.tool()
def get_buyer_statement(buyer_name: str) -> dict:
    """All bills and payments for one buyer, with the total they owe and a shareable link."""
    with db.conn() as c:
        y = c.execute("SELECT * FROM buyers WHERE lower(name) LIKE ?", (f"%{buyer_name.lower()}%",)).fetchone()
        if not y:
            raise ValueError("Buyer not found")
        rows = c.execute("SELECT b.*, CAST(? AS TEXT) buyer_name FROM bills b WHERE buyer_id=? ORDER BY due_date",
                         (y["name"], y["id"])).fetchall()
        bills = [db.bill_view(c, r) for r in rows]
        owed = sum(b["balance_paise"] for b in bills)
        return {"buyer": y["name"], "total_owed": db.rupees(owed), "bills": bills,
                "statement_link": f"{BASE_URL}/s/{y['public_token']}"}


# --- Demo seed: free hosting wipes the disk on restart, so re-create sample data when empty ---
def seed_demo():
    with db.conn() as c:
        if c.execute("SELECT COUNT(*) n FROM buyers").fetchone()["n"]:
            return
    today = date.today()
    rem = lambda who: [
        {"days_after_due": -2, "subject": "Friendly reminder: payment due soon",
         "message": f"Hello {who}, a gentle reminder that your payment is due in 2 days. Thank you!"},
        {"days_after_due": 3, "subject": "Payment overdue",
         "message": f"Hello {who}, your payment is now overdue. Please clear it at the earliest."}]
    create_bill("Sharma Traders", 48500, [{"name": "Copper cable 10m", "qty": 20, "rate": 1500},
                {"name": "MCB 32A", "qty": 10, "rate": 1850}], bill_date=(today - timedelta(days=45)).isoformat(),
                credit_days=30, bill_no="INV-101", reminders=rem("Sharma Traders"))
    create_bill("Mehta Hardware", 22000, [{"name": "Drill set", "qty": 4, "rate": 5500}],
                bill_date=(today - timedelta(days=10)).isoformat(), credit_days=30, bill_no="INV-102",
                reminders=rem("Mehta Hardware"))
    record_payment(1, 10000, note="Part payment, UPI")


if os.environ.get("SEED_DEMO", "1") == "1":
    seed_demo()


# --- Web app: dashboard (login) + bill page + public statement page ---------
app = FastAPI(lifespan=lambda a: mcp.session_manager.run())
signer = TimestampSigner(os.environ.get("SESSION_SECRET", MCP_SECRET + "-session"))
e = html.escape  # everything that came from Claude or a buyer is escaped before rendering


def _authed(request: Request) -> bool:
    tok = request.cookies.get("auth", "")
    try:
        return signer.unsign(tok, max_age=60 * 60 * 24 * 7).decode() == ADMIN_USER
    except BadSignature:
        return False


CSS = """<style>
:root{--bg:#f5f6fa;--card:#fff;--ink:#1c2230;--muted:#6b7280;--line:#e5e7eb;--brand:#4338ca;
--ok:#047857;--okbg:#d1fae5;--bad:#b91c1c;--badbg:#fee2e2;--warn:#b45309;--warnbg:#fef3c7;--info:#374151;--infobg:#e5e7eb}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--ink);font:16px/1.5 system-ui,-apple-system,"Segoe UI",Roboto,sans-serif}
.top{background:var(--brand);color:#fff;padding:.9rem 1rem}
.top .in{max-width:860px;margin:0 auto;display:flex;align-items:baseline;justify-content:space-between;gap:1rem}
.top a,.top b{color:#fff;text-decoration:none;font-weight:700;font-size:1.2rem}.top span{opacity:.85;font-size:.85rem}
main{max-width:860px;margin:0 auto;padding:1.25rem 1rem 3rem}
h2{margin:.2rem 0 .8rem;font-size:1.4rem}h3{margin:0 0 .7rem;font-size:1.05rem}a{color:var(--brand)}
.card{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:1rem 1.1rem;margin:1rem 0;box-shadow:0 1px 2px rgba(0,0,0,.04)}
.stats{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:.75rem;margin:.5rem 0 1rem}
.stat{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:.8rem 1rem}
.stat b{display:block;font-size:1.5rem}.stat span{color:var(--muted);font-size:.85rem}
.tablewrap{overflow-x:auto}table{width:100%;border-collapse:collapse}
th{font-size:.75rem;text-transform:uppercase;letter-spacing:.04em;color:var(--muted);text-align:left;padding:.55rem .6rem;border-bottom:1px solid var(--line);white-space:nowrap}
td{padding:.65rem .6rem;border-bottom:1px solid var(--line);vertical-align:middle}tr:last-child td{border-bottom:0}
input,textarea{font:inherit;padding:.5rem .6rem;border:1px solid #cfd4dc;border-radius:8px;background:#fff;max-width:100%}
input:focus,textarea:focus{outline:2px solid #c7d2fe;border-color:var(--brand)}
textarea{width:100%}label{font-size:.85rem;color:var(--muted);display:block;margin-top:.4rem}
button{font:inherit;font-weight:600;padding:.5rem 1rem;border-radius:8px;border:1px solid var(--brand);background:var(--brand);color:#fff;cursor:pointer;margin-top:.5rem}
button:hover{filter:brightness(1.1)}button.danger{background:#fff;color:var(--bad);border-color:#f3b4b4}
.row{display:flex;gap:.6rem;flex-wrap:wrap;align-items:flex-end}.row button{margin-top:0}
.badge{display:inline-block;padding:.12rem .6rem;border-radius:999px;font-size:.78rem;font-weight:700;white-space:nowrap;vertical-align:middle}
.b-paid{background:var(--okbg);color:var(--ok)}.b-over{background:var(--badbg);color:var(--bad)}
.b-open{background:var(--infobg);color:var(--info)}.b-part{background:var(--warnbg);color:var(--warn)}
.muted{color:var(--muted);font-size:.9rem}.big{font-size:2rem;font-weight:800;margin:.1rem 0 .6rem}
.login{max-width:360px;margin:10vh auto 0}.login input{width:100%;margin-bottom:.7rem}.login button{width:100%}
td button{margin:0;padding:.3rem .6rem;font-size:.8rem}
@media(max-width:560px){.row>*{flex:1 1 100%}.row input{width:100%}.stats{grid-template-columns:repeat(3,minmax(0,1fr));gap:.5rem}.stat{padding:.6rem .6rem}.stat b{font-size:.9rem}.stat span{font-size:.75rem}td,th{padding:.5rem .4rem}}
</style>"""


def _page(title: str, body: str, public: bool = False) -> HTMLResponse:
    brand = "<b>Dues Desk</b>" if public else "<a href=/>Dues Desk</a>"
    tag = "Account statement" if public else "Get paid on time"
    return HTMLResponse(f"<!doctype html><meta name=viewport content='width=device-width,initial-scale=1'>"
                        f"<title>{e(title)} &middot; Dues Desk</title>{CSS}<body>"
                        f"<div class=top><div class=in>{brand}<span>{tag}</span></div></div>"
                        f"<main>{body}</main></body>")


def _status(b: dict) -> str:
    if b["status"] == "paid":
        return "<span class='badge b-paid'>Paid</span>"
    if b["overdue"]:
        return "<span class='badge b-over'>Overdue</span>"
    if b["status"] == "part_paid":
        return "<span class='badge b-part'>Part paid</span>"
    return "<span class='badge b-open'>Open</span>"


@app.get("/", response_class=HTMLResponse)
def dashboard(request: Request):
    if not _authed(request):
        return _page("Login", "<div class='card login'><h2>Log in</h2><form method=post action=/login>"
                              "<input name=u placeholder=Username autocomplete=username>"
                              "<input name=p type=password placeholder=Password autocomplete=current-password>"
                              "<button>Log in</button></form></div>")
    d = list_dues()
    rows = "".join(
        f"<tr><td>{e(b['buyer'])}</td><td>{b['balance']}</td><td>{b['due_date']}</td>"
        f"<td>{_status(b)}</td><td><a href=/bills/{b['bill_id']}>open</a></td></tr>" for b in d["bills"])
    over = sum(1 for b in d["bills"] if b["overdue"])
    empty = "" if rows else "<tr><td colspan=5 class=muted>No unpaid bills.</tr>"
    return _page("Dues", f"<h2>Dues overview</h2><div class=stats>"
                         f"<div class=stat><span>Outstanding</span><b>{d['total_outstanding']}</b></div>"
                         f"<div class=stat><span>Overdue bills</span><b>{over}</b></div>"
                         f"<div class=stat><span>Unpaid bills</span><b>{d['count']}</b></div></div>"
                         f"<div class='card tablewrap'><table><tr><th>Buyer<th>Balance<th>Due<th>Status<th></tr>"
                         f"{rows}{empty}</table></div>")


@app.post("/login")
def login(u: str = Form(...), p: str = Form(...)):
    if not (secrets.compare_digest(u, ADMIN_USER) and secrets.compare_digest(p, ADMIN_PASS)):
        raise HTTPException(401, "Wrong login")
    r = RedirectResponse("/", status_code=303)
    r.set_cookie("auth", signer.sign(u).decode(), httponly=True, samesite="lax")
    return r


def _parse_items(text: str) -> list[dict]:
    """One item per line: name | qty | rate"""
    items = []
    for line in text.splitlines():
        if not line.strip():
            continue
        parts = [p.strip() for p in line.split("|")]
        try:
            items.append({"name": parts[0], "qty": float(parts[1]) if len(parts) > 1 else 1,
                          "rate": float(parts[2]) if len(parts) > 2 else 0})
        except ValueError:
            raise HTTPException(400, f"Bad item line: {line}. Use: name | qty | rate")
    return items


def _bill_or_404(c, bill_id):
    r = c.execute("SELECT b.*, y.name buyer_name, y.public_token FROM bills b JOIN buyers y ON y.id=b.buyer_id "
                  "WHERE b.id=?", (bill_id,)).fetchone()
    if not r:
        raise HTTPException(404)
    return r


@app.get("/bills/{bill_id}", response_class=HTMLResponse)
def bill_page(bill_id: int, request: Request):
    if not _authed(request):
        return RedirectResponse("/")
    with db.conn() as c:
        r = _bill_or_404(c, bill_id)
        v = db.bill_view(c, r)
        pays = c.execute("SELECT * FROM payments WHERE bill_id=? ORDER BY paid_on", (bill_id,)).fetchall()
        rems = c.execute("SELECT * FROM reminders WHERE bill_id=? ORDER BY send_on", (bill_id,)).fetchall()
    items = json.loads(r["items_json"])
    items_text = "\n".join(f"{i['name']} | {i['qty']:g} | {i['rate']:g}" for i in items)
    pay_rows = "".join(f"<tr><td>{p['paid_on']}<td>{db.rupees(p['amount_paise'])}<td>{e(p['note'] or '')}"
                       f"<td><form method=post action=/bills/{bill_id}/payments/{p['id']}/delete style=margin:0>"
                       f"<button class=danger>remove</button></form></tr>" for p in pays) or "<tr><td colspan=4 class=muted>No payments yet</tr>"
    rem_html = ""
    for m in rems:
        state = f"sent {e(m['sent_at'])}" if m["sent_at"] else "pending"
        rem_html += (f"<form method=post action=/bills/{bill_id}/reminders/{m['id']} class=card>"
                     f"<div class=muted>Send on {m['send_on']} &middot; {state}</div>"
                     f"<input name=subject value=\"{e(m['subject'], quote=True)}\" style=width:100%>"
                     f"<textarea name=message rows=4>{e(m['message'])}</textarea>"
                     f"<button>Save</button> <button class=danger formaction=/bills/{bill_id}/reminders/{m['id']}/delete>Delete</button></form>")
    note = "" if os.environ.get("SMTP_HOST") else (
        "<p class=muted>Preview only: email sending is switched off in this demo. "
        "Reminders are written by Claude, stored here, and can be edited.</p>")
    body = f"""<a href=/>&larr; back</a>
<h2>{e(v['buyer'])} &mdash; bill {e(v['bill_no'] or str(bill_id))} {_status(v)}</h2>
<div class=stats><div class=stat><span>Total</span><b>{v['total']}</b></div><div class=stat><span>Paid</span><b>{v['paid']}</b></div><div class=stat><span>Balance</span><b>{v['balance']}</b></div></div>
<p>
<span class=muted>Buyer's public page: <a href=/s/{r['public_token']} target=_blank>/s/{r['public_token']}</a></span></p>

<div class=card><h3>Edit bill</h3>
<form method=post action=/bills/{bill_id}/edit>
 <div class=row>
  <label>Bill no<br><input name=bill_no value="{e(r['bill_no'] or '', quote=True)}"></label>
  <label>Bill date<br><input type=date name=bill_date value={r['bill_date']}></label>
  <label>Due date<br><input type=date name=due_date value={r['due_date']}></label>
  <label>Total (&#8377;)<br><input name=total value={r['total_paise'] / 100:.2f}></label>
 </div>
 <label>Items (one per line: <code>name | qty | rate</code>)</label>
 <textarea name=items rows=5>{e(items_text)}</textarea>
 <label><input type=checkbox name=recalc> Set total from items (qty &times; rate)</label><br>
 <label>Notes<br><textarea name=notes rows=2>{e(r['notes'] or '')}</textarea></label>
 <button>Save changes</button>
</form></div>

<div class=card><h3>Payments</h3>
<div class=tablewrap><table><tr><th>Date<th>Amount<th>Note<th></tr>{pay_rows}</table></div>
<form method=post action=/bills/{bill_id}/pay class=row>
 <input name=amount placeholder="Amount (&#8377;)" required>
 <input type=date name=paid_on value={date.today().isoformat()}>
 <input name=note placeholder="Note (UPI ref, cash...)">
 <button>Record payment</button>
</form></div>

<h3>Reminders</h3>{note}{rem_html or '<p class=muted>No reminders scheduled.</p>'}"""
    return _page(f"Bill {bill_id}", body)


def _back(bill_id):
    return RedirectResponse(f"/bills/{bill_id}", status_code=303)


def _need_auth(request):
    if not _authed(request):
        raise HTTPException(401, "Login required")


@app.post("/bills/{bill_id}/edit")
def edit_bill(bill_id: int, request: Request, bill_no: str = Form(""), bill_date: str = Form(...),
              due_date: str = Form(...), total: float = Form(...), items: str = Form(""),
              notes: str = Form(""), recalc: Optional[str] = Form(None)):
    _need_auth(request)
    parsed = _parse_items(items)
    try:
        date.fromisoformat(bill_date); date.fromisoformat(due_date)
    except ValueError:
        raise HTTPException(400, "Bad date")
    if recalc and parsed:
        total = sum(i["qty"] * i["rate"] for i in parsed)
    with db.conn() as c:
        prev = _bill_or_404(c, bill_id)
        delta = (date.fromisoformat(due_date) - date.fromisoformat(prev["due_date"])).days
        c.execute("UPDATE bills SET bill_no=?, bill_date=?, due_date=?, total_paise=?, items_json=?, notes=? WHERE id=?",
                  (bill_no or None, bill_date, due_date, _paise(total), json.dumps(parsed), notes or None, bill_id))
        if delta:  # keep pending reminders in step with the new due date
            for m in c.execute("SELECT id, send_on FROM reminders WHERE bill_id=? AND sent_at IS NULL",
                               (bill_id,)).fetchall():
                shifted = (date.fromisoformat(m["send_on"]) + timedelta(days=delta)).isoformat()
                c.execute("UPDATE reminders SET send_on=? WHERE id=?", (shifted, m["id"]))
        db.refresh_status(c, bill_id)
    return _back(bill_id)


@app.post("/bills/{bill_id}/pay")
def pay(bill_id: int, request: Request, amount: float = Form(...), paid_on: str = Form(""), note: str = Form("")):
    _need_auth(request)
    if amount <= 0:
        raise HTTPException(400, "Amount must be positive")
    record_payment(bill_id, amount, paid_on, note)
    return _back(bill_id)


@app.post("/bills/{bill_id}/payments/{pid}/delete")
def delete_payment(bill_id: int, pid: int, request: Request):
    _need_auth(request)
    with db.conn() as c:
        c.execute("DELETE FROM payments WHERE id=? AND bill_id=?", (pid, bill_id))
        db.refresh_status(c, bill_id)
    return _back(bill_id)


@app.post("/bills/{bill_id}/reminders/{rid}")
def edit_reminder(bill_id: int, rid: int, request: Request, subject: str = Form(...), message: str = Form(...)):
    _need_auth(request)
    with db.conn() as c:
        c.execute("UPDATE reminders SET subject=?, message=? WHERE id=? AND bill_id=?", (subject, message, rid, bill_id))
    return _back(bill_id)


@app.post("/bills/{bill_id}/reminders/{rid}/delete")
def delete_reminder(bill_id: int, rid: int, request: Request):
    _need_auth(request)
    with db.conn() as c:
        c.execute("DELETE FROM reminders WHERE id=? AND bill_id=?", (rid, bill_id))
    return _back(bill_id)


@app.api_route("/health", methods=["GET", "HEAD"])  # uptime monitors often probe with HEAD
def health():
    return {"ok": True}


@app.get("/run-reminders")
def run_reminders_endpoint(key: str = ""):
    """Called daily by a free external scheduler (cron-job.org). Disabled unless CRON_KEY is set."""
    expected = os.environ.get("CRON_KEY", "")
    if not expected or not secrets.compare_digest(key, expected):
        raise HTTPException(403)
    import reminders
    reminders.run()
    return {"ok": True, "sending": bool(reminders.SMTP_HOST)}


@app.get("/s/{token}", response_class=HTMLResponse)
def public_statement(token: str):
    with db.conn() as c:
        y = c.execute("SELECT * FROM buyers WHERE public_token=?", (token,)).fetchone()
        if not y:
            raise HTTPException(404)
        rows = c.execute("SELECT b.*, CAST(? AS TEXT) buyer_name FROM bills b WHERE buyer_id=? ORDER BY due_date",
                         (y["name"], y["id"])).fetchall()
        bills = [db.bill_view(c, r) for r in rows]
    owed = sum(b["balance_paise"] for b in bills)
    trs = "".join(f"<tr><td>{e(str(b['bill_no'] or b['bill_id']))}<td>{b['bill_date']}<td>{b['total']}"
                  f"<td>{b['balance']}<td>{b['due_date']}<td>{_status(b)}</tr>"
                  for b in bills)
    return _page("Statement", f"<h2>Statement for {e(y['name'])}</h2>"
                              f"<div class=card><span class=muted>Total due</span><div class=big>{db.rupees(owed)}</div>"
                              f"<div class=tablewrap><table><tr><th>Bill<th>Date<th>Total<th>Balance<th>Due<th>Status</tr>{trs}</table></div></div>"
                              f"<p class=muted>Shared with you by your supplier using Dues Desk.</p>", public=True)


app.mount("/", mcp.streamable_http_app())  # exposes /mcp/<MCP_SECRET>
