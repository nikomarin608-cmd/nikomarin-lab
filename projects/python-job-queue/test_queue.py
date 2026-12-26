"""Deterministic, fast tests for queue.JobQueue.

Backoff never really sleeps: every queue that retries gets a fake async
sleep that only records the requested delays, plus a fixed rng.
Run with:  python3 -m unittest -v
"""

import asyncio
import unittest

from queue import JobQueue


def fake_sleep(delays):
    async def _sleep(delay):
        delays.append(delay)

    return _sleep


async def wait_until(predicate, tries=1000):
    for _ in range(tries):
        if predicate():
            return
        await asyncio.sleep(0)
    raise AssertionError("condition never became true")


class JobQueueTests(unittest.IsolatedAsyncioTestCase):
    async def test_completes_and_reports_metrics(self):
        async with JobQueue(max_concurrency=2) as q:
            async def work():
                return 42

            handle = q.submit(work, name="answer")
            self.assertEqual(await handle, 42)
            self.assertTrue(handle.done())
            self.assertEqual(handle.attempts, 1)
            m = q.metrics()
            self.assertEqual(
                (m.submitted, m.completed, m.failed, m.unfinished), (1, 1, 0, 0)
            )
            self.assertEqual(q.dead_letters, ())

    async def test_priority_order_then_fifo(self):
        q = JobQueue(max_concurrency=1)
        gate = asyncio.Event()
        order = []

        async def blocker():
            await gate.wait()

        def make(label):
            async def job():
                order.append(label)

            return job

        first = q.submit(blocker)
        await wait_until(lambda: q.metrics().active == 1)
        q.submit(make("low"), priority=1)
        q.submit(make("high-a"), priority=10)
        q.submit(make("mid"), priority=5)
        q.submit(make("high-b"), priority=10)  # FIFO within priority 10
        gate.set()
        await q.join()
        await first
        self.assertEqual(order, ["high-a", "high-b", "mid", "low"])
        self.assertTrue(await q.shutdown())

    async def test_bounded_concurrency(self):
        q = JobQueue(max_concurrency=2)
        gate = asyncio.Event()
        started = 0

        async def job():
            nonlocal started
            started += 1
            await gate.wait()

        handles = [q.submit(job) for _ in range(6)]
        await wait_until(lambda: started == 2)
        await asyncio.sleep(0)  # give any extra worker a chance to misbehave
        self.assertEqual(started, 2)
        self.assertEqual(q.metrics().pending, 4)
        gate.set()
        await q.join()
        for h in handles:
            await h
        self.assertEqual(q.metrics().peak_active, 2)
        self.assertEqual(q.metrics().completed, 6)
        await q.shutdown()

    async def test_retry_with_exponential_backoff_then_success(self):
        delays = []
        q = JobQueue(
            max_concurrency=1, max_retries=3, base_delay=0.2, max_delay=10,
            rng=lambda: 0.0, sleep=fake_sleep(delays),
        )
        calls = 0

        async def flaky():
            nonlocal calls
            calls += 1
            if calls < 3:
                raise ValueError("boom")
            return "ok"

        self.assertEqual(await q.submit(flaky), "ok")
        self.assertEqual(calls, 3)
        # rng()=0 -> delay = 50% of capped: 0.2*0.5, 0.4*0.5
        self.assertEqual(delays, [0.1, 0.2])
        m = q.metrics()
        self.assertEqual((m.retried, m.completed, m.failed), (2, 1, 0))
        await q.shutdown()

    async def test_backoff_jitter_and_cap(self):
        delays = []
        rolls = iter([1.0, 0.5, 0.0])
        q = JobQueue(
            max_concurrency=1, max_retries=3, base_delay=1.0, max_delay=1.5,
            rng=lambda: next(rolls), sleep=fake_sleep(delays),
        )

        async def always_fails():
            raise RuntimeError("nope")

        with self.assertRaises(RuntimeError):
            await q.submit(always_fails)
        # capped: 1.0, 1.5, 1.5 -> jitter factors 1.0, 0.75, 0.5
        self.assertEqual(delays, [1.0, 1.125, 0.75])
        await q.shutdown()

    async def test_dead_letter_after_exhausting_retries(self):
        delays = []
        q = JobQueue(
            max_concurrency=1, max_retries=2, base_delay=0.1,
            rng=lambda: 0.0, sleep=fake_sleep(delays),
        )

        async def bad():
            raise KeyError("missing")

        handle = q.submit(bad, name="bad-job")
        with self.assertRaises(KeyError):
            await handle
        self.assertEqual(handle.attempts, 3)  # 1 try + 2 retries
        (letter,) = q.dead_letters
        self.assertEqual(letter.job_id, handle.job_id)
        self.assertEqual(letter.name, "bad-job")
        self.assertEqual(letter.attempts, 3)
        self.assertEqual(letter.error_type, "KeyError")
        self.assertIn("missing", letter.error_message)
        m = q.metrics()
        self.assertEqual((m.failed, m.dead_lettered, m.retried), (1, 1, 2))
        await q.shutdown()

    async def test_per_job_timeout_retries_then_dead_letters(self):
        delays = []
        q = JobQueue(
            max_concurrency=1, max_retries=1, base_delay=0.1,
            rng=lambda: 0.0, sleep=fake_sleep(delays),
        )

        async def hangs():
            await asyncio.sleep(60)

        handle = q.submit(hangs, timeout=0.01, name="hangs")
        with self.assertRaises(TimeoutError):
            await handle
        self.assertEqual(handle.attempts, 2)
        m = q.metrics()
        self.assertEqual((m.timed_out, m.retried, m.dead_lettered), (2, 1, 1))
        self.assertEqual(q.dead_letters[0].error_type, "TimeoutError")
        await q.shutdown()

    async def test_retry_wait_does_not_hold_worker(self):
        # With one worker, a job in backoff must let other jobs run.
        release_retry = asyncio.Event()
        delays = []

        async def gated_sleep(delay):
            delays.append(delay)
            await release_retry.wait()

        q = JobQueue(
            max_concurrency=1, max_retries=1, base_delay=5,
            rng=lambda: 0.0, sleep=gated_sleep,
        )
        calls = 0

        async def flaky():
            nonlocal calls
            calls += 1
            if calls == 1:
                raise ValueError("first attempt")
            return "recovered"

        async def other():
            return "other"

        flaky_handle = q.submit(flaky)
        await wait_until(lambda: q.metrics().retry_waiting == 1)
        self.assertEqual(await q.submit(other), "other")  # worker was free
        release_retry.set()
        self.assertEqual(await flaky_handle, "recovered")
        await q.shutdown()

    async def test_graceful_shutdown_drains_and_rejects_new_jobs(self):
        q = JobQueue(max_concurrency=1)
        gate = asyncio.Event()
        done = []

        async def job(label):
            await gate.wait()
            done.append(label)
            return label

        h1 = q.submit(lambda: job("a"))
        h2 = q.submit(lambda: job("b"))
        shutdown_task = asyncio.create_task(q.shutdown(drain=True))
        await asyncio.sleep(0)
        self.assertFalse(shutdown_task.done())  # still draining

        async def late():
            return None

        with self.assertRaises(RuntimeError):
            q.submit(late)
        gate.set()
        self.assertTrue(await shutdown_task)
        self.assertEqual([await h1, await h2], ["a", "b"])
        self.assertEqual(done, ["a", "b"])
        self.assertTrue(await q.shutdown())  # idempotent

    async def test_forced_shutdown_cancels_pending_and_active(self):
        q = JobQueue(max_concurrency=1)
        gate = asyncio.Event()

        async def blocker():
            await gate.wait()

        active = q.submit(blocker, name="active")
        pending = q.submit(blocker, name="pending")
        await wait_until(lambda: q.metrics().active == 1)
        self.assertFalse(await q.shutdown(drain=False))
        self.assertTrue(active.cancelled())
        self.assertTrue(pending.cancelled())
        m = q.metrics()
        self.assertEqual((m.cancelled, m.unfinished, m.completed), (2, 0, 0))

    async def test_shutdown_timeout_forces_cancellation(self):
        q = JobQueue(max_concurrency=1)
        gate = asyncio.Event()

        async def blocker():
            await gate.wait()

        handle = q.submit(blocker)
        await wait_until(lambda: q.metrics().active == 1)
        self.assertFalse(await q.shutdown(drain=True, timeout=0.02))
        self.assertTrue(handle.cancelled())
        self.assertEqual(q.metrics().unfinished, 0)

    async def test_cancel_pending_job(self):
        q = JobQueue(max_concurrency=1)
        gate = asyncio.Event()
        ran = []

        async def blocker():
            await gate.wait()

        async def victim():
            ran.append(True)

        first = q.submit(blocker)
        await wait_until(lambda: q.metrics().active == 1)
        victim_handle = q.submit(victim)
        self.assertTrue(victim_handle.cancel())
        self.assertFalse(victim_handle.cancel())  # already settled
        gate.set()
        await q.join()
        await first
        self.assertEqual(ran, [])
        self.assertTrue(victim_handle.cancelled())
        self.assertEqual(q.metrics().cancelled, 1)
        await q.shutdown()

    async def test_cancel_active_job_worker_survives(self):
        q = JobQueue(max_concurrency=1)
        started = asyncio.Event()
        gate = asyncio.Event()

        async def long_job():
            started.set()
            await gate.wait()

        async def next_job():
            return "next"

        handle = q.submit(long_job)
        await started.wait()
        self.assertTrue(handle.cancel())
        with self.assertRaises(asyncio.CancelledError):
            await handle
        self.assertEqual(await q.submit(next_job), "next")
        self.assertEqual(q.metrics().cancelled, 1)
        await q.shutdown()

    async def test_validation(self):
        with self.assertRaises(ValueError):
            JobQueue(max_concurrency=0)
        with self.assertRaises(ValueError):
            JobQueue(max_retries=-1)
        q = JobQueue()
        with self.assertRaises(TypeError):
            q.submit(42)  # not callable
        with self.assertRaises(ValueError):
            q.submit(lambda: asyncio.sleep(0), timeout=0)
        with self.assertRaises(ValueError):
            q.submit(lambda: asyncio.sleep(0), max_retries=-1)
        await q.shutdown()
        with self.assertRaises(RuntimeError):
            q.submit(lambda: asyncio.sleep(0))


if __name__ == "__main__":
    unittest.main()
