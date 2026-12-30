"""Cross-process cost guard for the fixed GLM-4-FlashX-250414 tariff."""
from contextlib import closing
from pathlib import Path
import sqlite3
import time


class Meter:
    # 128K context plus output margin. On ambiguous failure retain that upper bound.
    RESERVE = 150_000

    def __init__(self, path, label, *, token_cap):
        self.path, self.label = Path(path), label
        with closing(self._connect()) as db, db:
            db.execute("CREATE TABLE IF NOT EXISTS settings (id INTEGER PRIMARY KEY, cap INTEGER NOT NULL)")
            db.execute("INSERT OR IGNORE INTO settings VALUES(1, ?)", (token_cap,))
            if db.execute("SELECT cap FROM settings WHERE id=1").fetchone()[0] != token_cap:
                raise ValueError("Shared experiment cap mismatch")
            db.execute("""CREATE TABLE IF NOT EXISTS usage (
                id INTEGER PRIMARY KEY, label TEXT, started REAL, done REAL, status TEXT,
                input INTEGER, output INTEGER, reserved INTEGER)""")

    def _connect(self):
        return sqlite3.connect(self.path, timeout=10)

    def reserve(self):
        with closing(self._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            cap = db.execute("SELECT cap FROM settings WHERE id=1").fetchone()[0]
            used = db.execute("SELECT COALESCE(SUM(reserved),0) FROM usage").fetchone()[0]
            if used + self.RESERVE > cap:
                raise RuntimeError("Shared GLM experiment cap reached")
            return db.execute("INSERT INTO usage (label, started, status, reserved) VALUES (?,?,?,?)",
                              (self.label, time.time(), "reserved", self.RESERVE)).lastrowid

    def settle(self, slot, data):
        u = data.get("usage") or {}
        p, c = u.get("prompt_tokens"), u.get("completion_tokens")
        if (type(p) is not int or type(c) is not int or p <= 0 or c < 0
                or p + c > self.RESERVE or u.get("total_tokens", p + c) != p + c):
            raise RuntimeError("Invalid GLM usage, retaining full reservation")
        self._finish(slot, "ok", p, c, p+c)

    def reject(self, slot, status):
        self._finish(slot, str(status), 0, 0, 0 if status == 429 else self.RESERVE)

    def _finish(self, slot, status, p, c, reserved):
        with closing(self._connect()) as db, db:
            changed = db.execute("""UPDATE usage SET done=?, status=?, input=?, output=?, reserved=?
                WHERE id=? AND status='reserved' AND label=?""",
                (time.time(), status, p, c, reserved, slot, self.label))
            if changed.rowcount != 1:
                raise RuntimeError("Unknown or settled GLM reservation")
