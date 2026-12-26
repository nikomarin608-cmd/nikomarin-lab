# Python SSRF Guard

Defensive validator for server-side URL fetching. Scheme allowlist, no embedded credentials, port allowlist, every DNS answer must be a public IP (one private answer poisons the whole result), IPv4-mapped IPv6 normalized, and obfuscated numeric hosts (decimal/hex/octal/short IPv4) rejected instead of parsed. Returns a pinned IP so the caller connects to the validated address with the original Host/SNI — closing the DNS-rebinding TOCTOU gap.

Run: `python3 -m unittest` — 6 tests. Defensive/isolated use only.
