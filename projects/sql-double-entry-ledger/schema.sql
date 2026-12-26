-- Double-entry ledger: every journal entry must balance (sum debits = sum credits).
-- Money is integer minor units; no floats anywhere.
PRAGMA foreign_keys = ON;

CREATE TABLE accounts (
  id          INTEGER PRIMARY KEY,
  code        TEXT NOT NULL UNIQUE,
  name        TEXT NOT NULL,
  kind        TEXT NOT NULL CHECK (kind IN ('asset','liability','equity','revenue','expense')),
  currency    TEXT NOT NULL CHECK (length(currency) = 3)
);

CREATE TABLE journal_entries (
  id          INTEGER PRIMARY KEY,
  posted_at   TEXT NOT NULL DEFAULT (datetime('now')),
  memo        TEXT NOT NULL DEFAULT '',
  idempotency_key TEXT UNIQUE
);

CREATE TABLE journal_lines (
  id          INTEGER PRIMARY KEY,
  entry_id    INTEGER NOT NULL REFERENCES journal_entries(id),
  account_id  INTEGER NOT NULL REFERENCES accounts(id),
  debit       INTEGER NOT NULL DEFAULT 0 CHECK (debit >= 0),
  credit      INTEGER NOT NULL DEFAULT 0 CHECK (credit >= 0),
  CHECK (debit = 0 OR credit = 0),
  CHECK (debit + credit > 0)
);

CREATE INDEX idx_lines_entry   ON journal_lines(entry_id);
CREATE INDEX idx_lines_account ON journal_lines(account_id);

-- Balance guard: an entry may only be "sealed" once its lines balance.
-- SQLite has no deferred constraint triggers, so sealing is an explicit
-- state transition checked by trigger.
ALTER TABLE journal_entries ADD COLUMN sealed INTEGER NOT NULL DEFAULT 0 CHECK (sealed IN (0,1));

CREATE TRIGGER trg_seal_balanced
BEFORE UPDATE OF sealed ON journal_entries
WHEN NEW.sealed = 1 AND OLD.sealed = 0
BEGIN
  SELECT RAISE(ABORT, 'entry does not balance')
  WHERE (SELECT COALESCE(SUM(debit),0) FROM journal_lines WHERE entry_id = NEW.id)
     <> (SELECT COALESCE(SUM(credit),0) FROM journal_lines WHERE entry_id = NEW.id)
     OR (SELECT COUNT(*) FROM journal_lines WHERE entry_id = NEW.id) < 2;
END;

-- Sealed entries are immutable.
CREATE TRIGGER trg_lines_immutable_ins
BEFORE INSERT ON journal_lines
WHEN (SELECT sealed FROM journal_entries WHERE id = NEW.entry_id) = 1
BEGIN SELECT RAISE(ABORT, 'sealed entry is immutable'); END;

CREATE TRIGGER trg_lines_immutable_upd
BEFORE UPDATE ON journal_lines
WHEN (SELECT sealed FROM journal_entries WHERE id = OLD.entry_id) = 1
BEGIN SELECT RAISE(ABORT, 'sealed entry is immutable'); END;

CREATE TRIGGER trg_lines_immutable_del
BEFORE DELETE ON journal_lines
WHEN (SELECT sealed FROM journal_entries WHERE id = OLD.entry_id) = 1
BEGIN SELECT RAISE(ABORT, 'sealed entry is immutable'); END;

CREATE VIEW account_balances AS
SELECT a.code, a.name, a.kind, a.currency,
       COALESCE(SUM(l.debit),0)  AS total_debit,
       COALESCE(SUM(l.credit),0) AS total_credit,
       COALESCE(SUM(l.debit),0) - COALESCE(SUM(l.credit),0) AS net_debit
FROM accounts a
LEFT JOIN journal_lines l ON l.account_id = a.id
  AND l.entry_id IN (SELECT id FROM journal_entries WHERE sealed = 1)
GROUP BY a.id;

CREATE VIEW trial_balance AS
SELECT currency,
       SUM(total_debit)  AS total_debit,
       SUM(total_credit) AS total_credit
FROM account_balances
GROUP BY currency;
