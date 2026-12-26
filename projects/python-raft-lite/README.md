# Python Raft Lite

Deterministic Raft simulation — leader election and log replication with no sockets, threads or wall clock, so partitions and crashes are scripted exactly in tests. Covers majority commit, minority-partition safety, committed entries surviving a leader crash, stale candidates being refused, one vote per term, and follower catch-up.

Run: `python3 -m unittest` — 6 tests.
