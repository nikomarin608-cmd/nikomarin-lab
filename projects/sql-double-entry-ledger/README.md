# SQL Double-Entry Ledger

A tiny double-entry accounting ledger in pure SQL (SQLite dialect), built while
learning toward senior-level database design.

## Design

- Money is integer minor units — no floats, ever.
- Every journal entry must balance: total debits = total credits, at least two lines.
- Entries start unsealed; sealing is a state transition guarded by a trigger that
  rejects unbalanced entries. Sealed entries are immutable (insert/update/delete
  on their lines all raise).
- `idempotency_key` is unique, so a retried posting cannot double-book.
- Balances and trial balance are views over sealed entries only.

## Run the tests

```bash
python3 -m unittest test_ledger -v
```

7 tests: balanced sealing, unbalanced rejection, immutability, line CHECKs,
unsealed exclusion, idempotency.

## Notes

SQLite has no deferred constraint triggers, so "balance at commit time" is
modelled as an explicit seal step — the same pattern used by append-only
ledgers in production systems.
