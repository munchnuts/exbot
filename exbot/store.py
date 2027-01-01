"""SQLite storage. Every write is safe to repeat, so redelivered messages and restarts change nothing."""
import sqlite3
from datetime import datetime

from .model import Entry, Expense, Rule, RuleSpec, month_of, months_between, rule_cents

SCHEMA = """
CREATE TABLE IF NOT EXISTS rules (
  id INTEGER PRIMARY KEY,
  message_id INTEGER NOT NULL UNIQUE,
  kind TEXT NOT NULL CHECK (kind IN ('recur', 'spread')),
  category TEXT NOT NULL, cents INTEGER NOT NULL, item TEXT NOT NULL, remarks TEXT NOT NULL,
  start TEXT NOT NULL, end TEXT,
  status TEXT NOT NULL CHECK (status IN ('active', 'stopped', 'deleted'))
);
CREATE TABLE IF NOT EXISTS entries (
  id INTEGER PRIMARY KEY,
  message_id INTEGER UNIQUE,
  rule_id INTEGER REFERENCES rules(id), month TEXT,
  kind TEXT NOT NULL CHECK (kind IN ('typed', 'recur', 'spread')),
  at TEXT NOT NULL,
  category TEXT NOT NULL, cents INTEGER NOT NULL, item TEXT NOT NULL, remarks TEXT NOT NULL,
  status TEXT NOT NULL CHECK (status IN ('pending', 'active', 'deleted')),
  UNIQUE (rule_id, month)
);
"""


def _expense(r: sqlite3.Row) -> Expense:
    return Expense(r["category"], r["cents"], r["item"], r["remarks"])


def _entry(r: sqlite3.Row) -> Entry:
    return Entry(r["id"], r["kind"], datetime.fromisoformat(r["at"]), _expense(r), r["status"], r["rule_id"])


def _rule(r: sqlite3.Row) -> Rule:
    return Rule(r["id"], RuleSpec(r["kind"], _expense(r), r["start"], r["end"]), r["status"])


class Store:
    def __init__(self, path: str):
        self.db = sqlite3.connect(path)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(SCHEMA)

    def categories(self) -> list[str]:
        """Categories in use, sorted. Names are compared ignoring case by callers."""
        return [r[0] for r in self.db.execute(
            "SELECT category FROM entries WHERE status = 'active' "
            "UNION SELECT category FROM rules WHERE status != 'deleted' ORDER BY 1")]

    def save_typed(self, message_id: int, at: datetime, expense: Expense, *, pending: bool) -> Entry:
        """Insert, or update the entry already made from this message (an edit keeps its original time).

        A deleted entry stays deleted, so a late redelivery cannot undo an Undo.
        """
        with self.db:
            self.db.execute(
                "INSERT INTO entries (message_id, kind, at, category, cents, item, remarks, status) "
                "VALUES (?, 'typed', ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT (message_id) DO UPDATE SET category = excluded.category, cents = excluded.cents, "
                "item = excluded.item, remarks = excluded.remarks, status = excluded.status "
                "WHERE entries.status != 'deleted'",
                (message_id, at.isoformat(), expense.category, expense.cents, expense.item, expense.remarks,
                 "pending" if pending else "active"))
        return _entry(self.db.execute("SELECT * FROM entries WHERE message_id = ?", (message_id,)).fetchone())

    def entry(self, entry_id: int) -> Entry | None:
        r = self.db.execute("SELECT * FROM entries WHERE id = ?", (entry_id,)).fetchone()
        return _entry(r) if r else None

    def confirm(self, entry_id: int, category: str) -> None:
        """Accept a pending entry, under the category the user picked."""
        with self.db:
            self.db.execute("UPDATE entries SET status = 'active', category = ? WHERE id = ? AND status = 'pending'",
                            (category, entry_id))

    def delete_entry(self, entry_id: int) -> None:
        """Soft delete: the row stays so post_due will not log a removed month again."""
        with self.db:
            self.db.execute("UPDATE entries SET status = 'deleted' WHERE id = ?", (entry_id,))

    def entries(self, month: str | None = None) -> list[Entry]:
        """Active entries in time order, optionally for one month."""
        rows = self.db.execute("SELECT * FROM entries WHERE status = 'active' ORDER BY at, id")
        return [e for e in map(_entry, rows) if month is None or month_of(e.at) == month]

    def add_rule(self, message_id: int, spec: RuleSpec) -> Rule:
        e = spec.expense
        with self.db:
            self.db.execute(
                "INSERT INTO rules (message_id, kind, category, cents, item, remarks, start, end, status) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'active') ON CONFLICT (message_id) DO NOTHING",
                (message_id, spec.kind, e.category, e.cents, e.item, e.remarks, spec.start, spec.end))
        return _rule(self.db.execute("SELECT * FROM rules WHERE message_id = ?", (message_id,)).fetchone())

    def rules(self) -> list[Rule]:
        """Everything except deleted rules, oldest first."""
        return [_rule(r) for r in self.db.execute("SELECT * FROM rules WHERE status != 'deleted' ORDER BY id")]

    def stop_rule(self, rule_id: int) -> None:
        """No more entries; the ones already logged stay."""
        with self.db:
            self.db.execute("UPDATE rules SET status = 'stopped' WHERE id = ? AND status = 'active'", (rule_id,))

    def delete_rule(self, rule_id: int) -> None:
        """Remove the rule and everything it logged (for a mistyped command)."""
        with self.db:
            self.db.execute("UPDATE rules SET status = 'deleted' WHERE id = ?", (rule_id,))
            self.db.execute("UPDATE entries SET status = 'deleted' WHERE rule_id = ?", (rule_id,))

    def post_due(self, now: datetime) -> list[Entry]:
        """Log every active rule's months up to now that are not logged yet. Returns the new entries."""
        new: list[Entry] = []
        with self.db:
            for rule in self.rules():
                if rule.status != "active":
                    continue
                spec, e = rule.spec, rule.spec.expense
                last = min(spec.end or month_of(now), month_of(now))
                for month in months_between(spec.start, last):
                    row = self.db.execute(
                        "INSERT INTO entries (rule_id, month, kind, at, category, cents, item, remarks, status) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'active') ON CONFLICT (rule_id, month) DO NOTHING RETURNING *",
                        (rule.id, month, spec.kind, datetime.strptime(month + "01", "%Y%m%d").isoformat(),
                         e.category, rule_cents(spec, month), e.item, e.remarks)).fetchone()
                    if row:
                        new.append(_entry(row))
        return new
