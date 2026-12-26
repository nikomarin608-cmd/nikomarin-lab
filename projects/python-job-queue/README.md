# python-job-queue

A small, dependency-free **asyncio job queue** for Python 3.11+ — the kind
of in-process work queue you reach for when firing off bare
`asyncio.create_task` calls is not enough: you want a concurrency cap,
priorities, timeouts, retries that don't hammer a failing dependency,
and a record of what ultimately failed.

## Features

- **Bounded concurrency** — a fixed pool of worker tasks
  (`max_concurrency`); extra jobs wait in the queue.
- **Priority scheduling** — higher `priority` runs first; FIFO within a
  priority level.
- **Per-job timeout** — an attempt that overruns is cancelled and counts
  as a failure.
- **Exponential backoff with jitter** — retry *n* waits
  `min(max_delay, base_delay * 2**(n-1)) * (0.5 + 0.5 * rng())`.
  A job sleeping between retries does **not** hold a worker slot, so one
  flaky job can't stall the pool.
- **Dead-letter list** — jobs that exhaust their retries land in
  `queue.dead_letters` with job id, name, attempt count, and the final
  error; the handle re-raises that error when awaited.
- **Graceful shutdown** — `shutdown(drain=True)` stops accepting jobs and
  waits for queued/running/retry-waiting jobs to finish;
  `shutdown(drain=False)` (or a drain `timeout`) cancels what's left.
  Returns `True` iff everything finished on its own. Idempotent.
- **Metrics** — `queue.metrics()` returns an immutable snapshot:
  submitted, completed, failed, retried, timed out, cancelled,
  dead-lettered, active, pending, retry-waiting, peak active, unfinished.
- **Cancellation** — `handle.cancel()` works whether the job is queued,
  running, or waiting to retry; the worker survives and takes the next job.
- **Testable by design** — the jitter source (`rng`) and the backoff
  `sleep` are injectable, so tests assert exact delays with zero real
  waiting.

## Usage

A job is an **async callable taking no arguments** — a callable, not a
bare coroutine, because a retry must call it again for a fresh coroutine:

```python
import asyncio
from queue import JobQueue

async def fetch(url: str) -> str:
    ...  # your async work

async def main() -> None:
    async with JobQueue(max_concurrency=4, max_retries=3,
                        base_delay=0.2, max_delay=10) as q:
        urgent = q.submit(lambda: fetch("https://example.com/a"),
                          priority=10, timeout=5, name="fetch-a")
        normal = q.submit(lambda: fetch("https://example.com/b"))
        print(await urgent)
        print(await normal)
        print(q.metrics())
        for letter in q.dead_letters:
            print("gave up on", letter.name, letter.error_type)
    # leaving the block drains the queue, then stops the workers

asyncio.run(main())
```

Per-job overrides: `submit(func, priority=…, timeout=…, max_retries=…,
name=…)`. `await queue.join()` waits for all submitted jobs without
shutting down.

## Semantics worth knowing

- Attempts = `1 + max_retries`. Every failure — exception or timeout —
  is retryable; there is no error classification.
- The timeout applies **per attempt**, not across all retries.
- Cancelling a queued job settles it immediately, so `join()` and
  draining shutdown don't wait for a worker to dequeue it.
- After `shutdown()` begins, `submit()` raises `RuntimeError`.
- In-memory and single-loop by design: no persistence, no distribution,
  no cross-process workers. If the process dies, queued jobs die with it.
- Note the module is named `queue.py`, which shadows the stdlib `queue`
  module for code run from this directory — import it as shown above and
  don't rely on stdlib `queue` in the same process.

## Tests

```sh
python3 -m unittest -v
```

14 deterministic tests (priority/FIFO order, concurrency cap, exact
backoff delays with injected rng/sleep, jitter + cap, dead letters,
timeouts, retry not holding a worker, drain/forced/timed-out shutdown,
cancelling pending and active jobs, validation). They run in ~0.1 s
because backoff sleep is faked.
