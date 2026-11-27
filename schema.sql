-- Money is stored in paise (integer) to avoid float errors.
CREATE TABLE IF NOT EXISTS buyers (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  name TEXT NOT NULL UNIQUE,
  phone TEXT,
  email TEXT,
  credit_days INTEGER NOT NULL DEFAULT 30,
  public_token TEXT NOT NULL UNIQUE,      -- used in the public statement link
  created_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS bills (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  buyer_id INTEGER NOT NULL REFERENCES buyers(id),
  bill_no TEXT,
  items_json TEXT NOT NULL DEFAULT '[]',   -- [{"name","qty","rate"}]
  total_paise INTEGER NOT NULL,
  bill_date TEXT NOT NULL,                 -- YYYY-MM-DD
  due_date TEXT NOT NULL,                  -- YYYY-MM-DD
  status TEXT NOT NULL DEFAULT 'open',     -- open | part_paid | paid
  notes TEXT,
  created_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS payments (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  bill_id INTEGER NOT NULL REFERENCES bills(id),
  amount_paise INTEGER NOT NULL,
  paid_on TEXT NOT NULL,
  note TEXT
);

-- Reminder text is written by Claude when the bill is created; the app only stores and sends it.
CREATE TABLE IF NOT EXISTS reminders (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  bill_id INTEGER NOT NULL REFERENCES bills(id),
  send_on TEXT NOT NULL,                   -- YYYY-MM-DD
  subject TEXT NOT NULL,
  message TEXT NOT NULL,
  sent_at TEXT
);

CREATE INDEX IF NOT EXISTS idx_bills_buyer ON bills(buyer_id);
CREATE INDEX IF NOT EXISTS idx_rem_due ON reminders(send_on, sent_at);
