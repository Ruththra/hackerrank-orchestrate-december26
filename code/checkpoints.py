"""Durable per-case execution and spending state for the scored runner."""

from contextlib import contextmanager
from decimal import Decimal, ROUND_CEILING
from pathlib import Path
import sqlite3
from threading import Lock

from agent.provider import ModelError, parse_json
from agent.provenance import exact_json


class Checkpoints:
    def __init__(self, path: Path, identity: dict, cap: Decimal):
        self.cap = self.units(cap)
        self.lock = Lock()
        self.db = sqlite3.connect(path, timeout=20, check_same_thread=False)
        try:
            self.db.executescript("""
                PRAGMA journal_mode=WAL;
                PRAGMA synchronous=FULL;
                CREATE TABLE IF NOT EXISTS manifest (id INTEGER PRIMARY KEY CHECK(id=1), value TEXT);
                CREATE TABLE IF NOT EXISTS runs (
                    case_id TEXT, attempt INTEGER, result TEXT, PRIMARY KEY(case_id, attempt)
                );
                CREATE TABLE IF NOT EXISTS audits (
                    case_id TEXT, attempt INTEGER, result TEXT, PRIMARY KEY(case_id, attempt)
                );
                CREATE TABLE IF NOT EXISTS charges (
                    case_id TEXT, attempt INTEGER, provider TEXT, amount INTEGER, observed INTEGER DEFAULT 0
                );
            """)
            with self._write():
                self.db.execute("INSERT OR IGNORE INTO manifest VALUES (1, ?)", (exact_json(identity),))
                if self.db.execute("SELECT value FROM manifest").fetchone()[0] != exact_json(identity):
                    raise ValueError("Checkpoint release, model, or runtime settings differ")
        except BaseException:
            self.db.close()
            raise

    @staticmethod
    def units(dollars):
        return int((dollars * 1_000_000_000).to_integral_value(rounding=ROUND_CEILING))

    @contextmanager
    def _write(self):
        with self.lock:
            self.db.execute("BEGIN IMMEDIATE")
            with self.db:
                yield

    def claim(self, case, retry_failed, *, max_attempts=2, targeted=False):
        with self._write():
            prior = self.db.execute(
                """SELECT r.attempt, COALESCE(a.result, r.result) FROM runs r
                LEFT JOIN audits a USING(case_id, attempt) WHERE r.case_id=?
                ORDER BY r.attempt DESC LIMIT 1""", (case,)
            ).fetchone()
            attempt = 1
            if prior:
                number, result = prior
                if number >= max_attempts or (result and (not retry_failed or
                    (parse_json(result)["status"] != "FAIL" and not targeted))):
                    return None
                attempt = number + 1
            self.db.execute("INSERT INTO runs VALUES(?, ?, NULL)", (case, attempt))
            return attempt

    def finish(self, case, attempt, result):
        with self._write():
            if self.db.execute("UPDATE runs SET result=? WHERE case_id=? AND attempt=? AND result IS NULL",
                               (exact_json(result), case, attempt)).rowcount != 1:
                raise ValueError("Attempt checkpoint could not be finalized")

    def charge(self, case, attempt, provider, amount):
        units = self.units(amount)
        with self._write():
            used = self.db.execute("SELECT COALESCE(sum(amount), 0) FROM charges").fetchone()[0]
            if used + units > self.cap:
                raise ModelError("authorized_cost_limit")
            return self.db.execute("INSERT INTO charges(case_id,attempt,provider,amount) VALUES(?,?,?,?)",
                                   (case, attempt, provider, units)).lastrowid

    def settle(self, charge, amount):
        if amount is None:
            return
        with self._write():
            units = self.units(amount)
            reserved, = self.db.execute("SELECT amount FROM charges WHERE rowid=?", (charge,)).fetchone()
            self.db.execute("UPDATE charges SET amount=?, observed=1 WHERE rowid=?", (units, charge))
            exceeded = units > reserved
        if exceeded:
            raise ModelError("provider_usage_exceeded_reservation")

    def reconcile_gemini_http_rejections(self):
        """Release only unambiguous nonbillable HTTP errors already recorded in native traces."""
        reconciled = 0
        with self._write():
            for case, attempt, wire in self.db.execute("SELECT case_id,attempt,result FROM runs WHERE result IS NOT NULL"):
                calls = [call for event in parse_json(wire)["wire"]["run"]["events"]
                         for call in event.get("provider_attempts", ())
                         if call.get("error") not in ("authorized_cost_limit", "media_provider_cooldown")]
                raw = self.db.execute("SELECT rowid,observed FROM charges WHERE case_id=? AND attempt=? "
                                      "AND provider='gemini' ORDER BY rowid", (case, attempt)).fetchall()
                if len(raw) != len(calls):
                    continue
                for (charge, observed), call in zip(raw, calls, strict=True):
                    error = call.get("error") or ""
                    if not observed and error.startswith("provider_http_"):
                        status = error.removeprefix("provider_http_")
                        if status.isdecimal() and 400 <= int(status) <= 599:
                            self.db.execute("UPDATE charges SET amount=0,observed=1 WHERE rowid=?", (charge,))
                            reconciled += 1
        return reconciled

    def spending(self):
        with self.lock:
            billed, reserved = self.db.execute("""
                SELECT COALESCE(sum(CASE WHEN observed=1 THEN amount END),0),
                       COALESCE(sum(CASE WHEN observed=0 THEN amount END),0) FROM charges
            """).fetchone()
        return Decimal(billed) / 1_000_000_000, Decimal(reserved) / 1_000_000_000

    def record_audit(self, case, attempt, result):
        with self._write():
            self.db.execute("INSERT OR REPLACE INTO audits VALUES(?, ?, ?)", (case, attempt, exact_json(result)))

    def records(self, *, original=False):
        query = ("SELECT case_id, attempt, result FROM runs ORDER BY case_id,attempt" if original else
                 """SELECT r.case_id, r.attempt, COALESCE(a.result, r.result)
                 FROM runs r LEFT JOIN audits a USING(case_id, attempt) ORDER BY r.case_id,r.attempt""")
        with self.lock:
            rows = self.db.execute(query).fetchall()
        return [(case, attempt, parse_json(record) if record else None) for case, attempt, record in rows]
