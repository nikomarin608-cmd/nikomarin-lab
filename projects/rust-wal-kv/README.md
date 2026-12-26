# Rust WAL Key-Value Store

Append-only write-ahead log with CRC-32-checked records (implemented from scratch, no dependencies). On open, replay stops at the first torn or corrupt record and truncates it — a crash mid-write never applies a partial record. Compaction rewrites live entries to a temp file, fsyncs, and atomically renames over the log.

Run: `cargo test` — 6 tests: known CRC vector, reopen persistence, torn-tail recovery, corruption stop, compaction shrink, binary keys/values. Clippy clean with `-D warnings`.
