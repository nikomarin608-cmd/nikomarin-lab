import sqlite3
import unittest
from pathlib import Path

SCHEMA = Path(__file__).with_name("schema.sql").read_text()


class LedgerTest(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.db.executescript(SCHEMA)
        self.db.executemany(
            "INSERT INTO accounts(code,name,kind,currency) VALUES (?,?,?,?)",
            [("1000", "Cash", "asset", "USD"),
             ("4000", "Sales", "revenue", "USD"),
             ("5000", "Rent", "expense", "USD")],
        )
        self.acct = {r[1]: r[0] for r in self.db.execute("SELECT id,code FROM accounts")}

    def entry(self, lines, key=None):
        cur = self.db.execute(
            "INSERT INTO journal_entries(memo,idempotency_key) VALUES ('t',?)", (key,))
        eid = cur.lastrowid
        for code, debit, credit in lines:
            self.db.execute(
                "INSERT INTO journal_lines(entry_id,account_id,debit,credit) VALUES (?,?,?,?)",
                (eid, self.acct[code], debit, credit))
        return eid

    def seal(self, eid):
        self.db.execute("UPDATE journal_entries SET sealed=1 WHERE id=?", (eid,))

    def test_balanced_entry_seals_and_balances(self):
        eid = self.entry([("1000", 10000, 0), ("4000", 0, 10000)])
        self.seal(eid)
        rows = dict((r[0], r[1]) for r in self.db.execute(
            "SELECT code, net_debit FROM account_balances"))
        self.assertEqual(rows["1000"], 10000)
        self.assertEqual(rows["4000"], -10000)
        tb = self.db.execute("SELECT total_debit,total_credit FROM trial_balance").fetchone()
        self.assertEqual(tb, (10000, 10000))

    def test_unbalanced_entry_cannot_seal(self):
        eid = self.entry([("1000", 10000, 0), ("4000", 0, 9999)])
        with self.assertRaises(sqlite3.IntegrityError):
            self.seal(eid)

    def test_single_line_cannot_seal(self):
        eid = self.entry([("1000", 0, 0 + 5), ("1000", 0, 5)])  # balanced but same side
        with self.assertRaises(sqlite3.IntegrityError):
            self.seal(eid)

    def test_sealed_entry_immutable(self):
        eid = self.entry([("1000", 500, 0), ("4000", 0, 500)])
        self.seal(eid)
        with self.assertRaises(sqlite3.IntegrityError):
            self.db.execute(
                "INSERT INTO journal_lines(entry_id,account_id,debit) VALUES (?,?,1)",
                (eid, self.acct["1000"]))
        with self.assertRaises(sqlite3.IntegrityError):
            self.db.execute("DELETE FROM journal_lines WHERE entry_id=?", (eid,))

    def test_line_checks(self):
        eid = self.entry([("1000", 500, 0), ("4000", 0, 500)])
        with self.assertRaises(sqlite3.IntegrityError):  # both sides
            self.db.execute(
                "INSERT INTO journal_lines(entry_id,account_id,debit,credit) VALUES (?,?,1,1)",
                (eid, self.acct["1000"]))
        with self.assertRaises(sqlite3.IntegrityError):  # negative
            self.db.execute(
                "INSERT INTO journal_lines(entry_id,account_id,debit) VALUES (?,?,-1)",
                (eid, self.acct["1000"]))

    def test_unsealed_not_in_balances(self):
        self.entry([("1000", 777, 0), ("4000", 0, 777)])
        net = self.db.execute(
            "SELECT net_debit FROM account_balances WHERE code='1000'").fetchone()[0]
        self.assertEqual(net, 0)

    def test_idempotency_key_unique(self):
        self.entry([("1000", 1, 0), ("4000", 0, 1)], key="order-1")
        with self.assertRaises(sqlite3.IntegrityError):
            self.entry([("1000", 1, 0), ("4000", 0, 1)], key="order-1")


if __name__ == "__main__":
    unittest.main()
