"""A dependency-free asyncio job queue.

Features
--------
- Bounded concurrency (a fixed pool of worker tasks).
- Priority scheduling: higher ``priority`` runs first, FIFO within a level.
- Per-job timeout.
- Retries with exponential backoff and jitter. Both the random source and
  the sleep function are injectable, so tests can be fully deterministic
  and fast (no real waiting).
- A dead-letter list for jobs that exhaust their retries.
- Graceful shutdown that drains queued/running/retrying jobs, or a forced
  shutdown that cancels them.
- A metrics snapshot (submitted / completed / failed / retried / ...).

A job is an *async callable taking no arguments*. It must be a callable
(not a bare coroutine) because a retry has to call it again to get a fresh
coroutine::

    queue = JobQueue(max_concurrency=4, max_retries=3)
    handle = queue.submit(lambda: fetch(url), priority=10, timeout=5)
    result = await handle
    await queue.shutdown()          # drain, then stop the workers

The queue is bound to a single event loop and keeps everything in memory;
it is not a persistent/distributed queue.
"""

from __future__ import annotations

import asyncio
import itertools
import random
from dataclasses import dataclass
from typing import Any, Awaitable, Callable, Optional

__all__ = ["JobQueue", "JobHandle", "DeadLetter", "Metrics"]

# An async callable returning a result; called once per attempt.
JobFunc = Callable[[], Awaitable[Any]]
# Returns a float in [0, 1]; used for backoff jitter.
Rng = Callable[[], float]
# Async sleep; injectable so tests never really wait.
Sleep = Callable[[float], Awaitable[None]]


@dataclass(frozen=True)
class DeadLetter:
    """Record of a job that failed its final attempt."""

    job_id: int
    name: str
    attempts: int
    error_type: str
    error_message: str


@dataclass(frozen=True)
class Metrics:
    """Point-in-time snapshot of queue counters."""

    submitted: int = 0
    completed: int = 0
    failed: int = 0          # exhausted retries (== dead_lettered)
    retried: int = 0         # retry attempts scheduled
    timed_out: int = 0       # attempts killed by the per-job timeout
    cancelled: int = 0
    dead_lettered: int = 0
    active: int = 0          # currently executing
    pending: int = 0         # waiting in the priority queue
    retry_waiting: int = 0   # sleeping between attempts
    peak_active: int = 0     # high-water mark of `active`
    unfinished: int = 0      # pending + active + retry_waiting

    def as_dict(self) -> dict[str, int]:
        return dict(self.__dict__)


@dataclass
class _Job:
    job_id: int
    name: str
    func: JobFunc
    priority: int
    timeout: Optional[float]
    max_retries: int
    future: "asyncio.Future[Any]"
    attempts: int = 0
    task: Optional["asyncio.Task[Any]"] = None
    retry_task: Optional["asyncio.Task[None]"] = None
    cancel_requested: bool = False
    settled: bool = False


class JobHandle:
    """Handle for a submitted job: await it, or cancel it."""

    __slots__ = ("_job", "_queue")

    def __init__(self, job: _Job, queue: "JobQueue") -> None:
        self._job = job
        self._queue = queue

    @property
    def job_id(self) -> int:
        return self._job.job_id

    @property
    def name(self) -> str:
        return self._job.name

    @property
    def priority(self) -> int:
        return self._job.priority

    @property
    def attempts(self) -> int:
        return self._job.attempts

    @property
    def future(self) -> "asyncio.Future[Any]":
        return self._job.future

    def done(self) -> bool:
        return self._job.future.done()

    def cancelled(self) -> bool:
        return self._job.future.cancelled()

    def cancel(self) -> bool:
        """Cancel the job whether it is pending, retrying, or running.

        Returns False if the job had already finished.
        """
        job = self._job
        if job.future.done():
            return False
        job.cancel_requested = True
        if job.task is not None and not job.task.done():
            job.task.cancel()          # running: worker settles it
        elif job.retry_task is not None and not job.retry_task.done():
            job.retry_task.cancel()    # backoff wait: its handler settles it
        else:
            # Still queued: settle now so join()/drain don't wait for a
            # worker to dequeue a job that will never run.
            job.future.cancel()
            self._queue._cancelled += 1
            self._queue._finish(job)
        return True

    def __await__(self):
        return self._job.future.__await__()


class JobQueue:
    """Bounded-concurrency priority queue for async jobs.

    Parameters
    ----------
    max_concurrency: worker pool size (>= 1).
    max_retries:     default retries per job after the first attempt.
    base_delay:      backoff for the first retry, in seconds.
    max_delay:       cap for the (pre-jitter) backoff.
    rng:             callable returning a float in [0, 1] for jitter,
                     or a ``random.Random`` instance. Defaults to
                     ``random.random``.
    sleep:           async callable used for backoff waits.
                     Defaults to ``asyncio.sleep``.

    Backoff for retry ``n`` (1-based)::

        capped = min(max_delay, base_delay * 2 ** (n - 1))
        delay  = capped * (0.5 + 0.5 * rng())     # jitter in [50%, 100%]

    A job sleeping between retries does *not* hold a worker slot.
    """

    def __init__(
        self,
        max_concurrency: int = 4,
        max_retries: int = 3,
        base_delay: float = 0.1,
        max_delay: float = 30.0,
        rng: Rng | random.Random | None = None,
        sleep: Sleep | None = None,
    ) -> None:
        if max_concurrency < 1:
            raise ValueError("max_concurrency must be >= 1")
        if max_retries < 0:
            raise ValueError("max_retries must be >= 0")
        if base_delay < 0 or max_delay < 0:
            raise ValueError("delays must be >= 0")
        self._max_concurrency = max_concurrency
        self._max_retries = max_retries
        self._base_delay = base_delay
        self._max_delay = max_delay
        if rng is None:
            self._rng: Rng = random.random
        elif isinstance(rng, random.Random):
            self._rng = rng.random
        else:
            self._rng = rng
        self._sleep: Sleep = sleep if sleep is not None else asyncio.sleep

        self._queue: asyncio.PriorityQueue[tuple[int, int, _Job]] = (
            asyncio.PriorityQueue()
        )
        self._workers: list[asyncio.Task[None]] = []
        self._retry_tasks: set[asyncio.Task[None]] = set()
        self._ids = itertools.count(1)
        self._seq = itertools.count()  # FIFO tie-breaker within a priority
        self._idle = asyncio.Event()
        self._idle.set()
        self._closing = False
        self._stopped = False
        self._dead_letters: list[DeadLetter] = []

        # Counters (see Metrics).
        self._submitted = self._completed = self._failed = 0
        self._retried = self._timed_out = self._cancelled = 0
        self._active = self._peak_active = self._unfinished = 0

    # ------------------------------------------------------------------ API

    def submit(
        self,
        func: JobFunc,
        *,
        priority: int = 0,
        timeout: Optional[float] = None,
        max_retries: Optional[int] = None,
        name: Optional[str] = None,
    ) -> JobHandle:
        """Enqueue ``func`` and return its handle. Starts workers lazily."""
        if self._closing:
            raise RuntimeError("queue is shutting down; not accepting jobs")
        if not callable(func):
            raise TypeError("func must be an async callable taking no arguments")
        if timeout is not None and timeout <= 0:
            raise ValueError("timeout must be > 0")
        retries = self._max_retries if max_retries is None else max_retries
        if retries < 0:
            raise ValueError("max_retries must be >= 0")

        loop = asyncio.get_running_loop()
        job_id = next(self._ids)
        job = _Job(
            job_id=job_id,
            name=name or getattr(func, "__name__", None) or f"job-{job_id}",
            func=func,
            priority=priority,
            timeout=timeout,
            max_retries=retries,
            future=loop.create_future(),
        )
        self._ensure_workers()
        self._submitted += 1
        self._unfinished += 1
        self._idle.clear()
        self._enqueue(job)
        return JobHandle(job, self)

    async def join(self) -> None:
        """Wait until every submitted job has finished (any outcome)."""
        await self._idle.wait()

    async def shutdown(
        self, *, drain: bool = True, timeout: Optional[float] = None
    ) -> bool:
        """Stop accepting jobs and stop the workers.

        With ``drain=True`` (default) queued, running, and retry-waiting
        jobs are allowed to finish first. If ``timeout`` expires while
        draining, or ``drain=False``, remaining jobs are cancelled.

        Returns True iff all jobs finished on their own before the
        workers stopped. Idempotent.
        """
        if self._stopped:
            return self._unfinished == 0
        self._closing = True
        drained = self._unfinished == 0
        if drain and not drained:
            try:
                if timeout is None:
                    await self.join()
                else:
                    await asyncio.wait_for(self.join(), timeout)
                drained = True
            except TimeoutError:
                drained = False
        if not drained:
            await self._force_stop()
        else:
            await self._stop_workers()
        self._stopped = True
        return drained

    def metrics(self) -> Metrics:
        return Metrics(
            submitted=self._submitted,
            completed=self._completed,
            failed=self._failed,
            retried=self._retried,
            timed_out=self._timed_out,
            cancelled=self._cancelled,
            dead_lettered=len(self._dead_letters),
            active=self._active,
            pending=self._queue.qsize(),
            retry_waiting=len(self._retry_tasks),
            peak_active=self._peak_active,
            unfinished=self._unfinished,
        )

    @property
    def dead_letters(self) -> tuple[DeadLetter, ...]:
        return tuple(self._dead_letters)

    async def __aenter__(self) -> "JobQueue":
        self._ensure_workers()
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.shutdown(drain=True)

    # -------------------------------------------------------------- internals

    def _ensure_workers(self) -> None:
        if self._workers or self._stopped:
            return
        loop = asyncio.get_running_loop()
        self._workers = [
            loop.create_task(self._worker(), name=f"jobqueue-worker-{i}")
            for i in range(self._max_concurrency)
        ]

    def _enqueue(self, job: _Job) -> None:
        # Highest priority first; sequence keeps FIFO order within a level.
        self._queue.put_nowait((-job.priority, next(self._seq), job))

    def _finish(self, job: _Job) -> None:
        """Mark a job settled exactly once and update the idle signal."""
        if job.settled:
            return
        job.settled = True
        self._unfinished -= 1
        if self._unfinished == 0:
            self._idle.set()

    def _backoff_delay(self, retry_index: int) -> float:
        capped = min(self._max_delay, self._base_delay * 2 ** (retry_index - 1))
        jitter = min(1.0, max(0.0, self._rng()))
        return capped * (0.5 + 0.5 * jitter)

    async def _worker(self) -> None:
        while True:
            _, _, job = await self._queue.get()
            try:
                await self._run(job)
            finally:
                self._queue.task_done()

    async def _run(self, job: _Job) -> None:
        if job.settled:  # cancelled while pending, already accounted
            return
        if job.future.cancelled():  # future cancelled directly
            self._cancelled += 1
            self._finish(job)
            return

        job.attempts += 1
        self._active += 1
        self._peak_active = max(self._peak_active, self._active)
        try:
            coro = job.func()
            if not asyncio.iscoroutine(coro):
                raise TypeError(
                    f"job {job.name!r} did not return a coroutine; "
                    "pass an async callable"
                )
            awaitable: Awaitable[Any] = (
                asyncio.wait_for(coro, job.timeout)
                if job.timeout is not None
                else coro
            )
            job.task = asyncio.ensure_future(awaitable)
            result = await job.task
        except asyncio.CancelledError:
            self._active -= 1
            if job.settled:  # cancelled at the finish line; already counted
                if job.cancel_requested and not asyncio.current_task().cancelling():
                    return
                raise
            self._cancelled += 1
            if not job.future.done():
                job.future.cancel()
            self._finish(job)
            # A job-level cancel is swallowed so the worker lives on;
            # a worker-level cancel (forced shutdown) propagates.
            if job.cancel_requested and not asyncio.current_task().cancelling():
                return
            raise
        except BaseException as exc:  # job failure (incl. TimeoutError)
            self._active -= 1
            if job.settled:
                return
            if isinstance(exc, TimeoutError):
                self._timed_out += 1
            if job.attempts <= job.max_retries:
                self._retried += 1
                delay = self._backoff_delay(job.attempts)
                task = asyncio.ensure_future(self._retry_later(job, delay))
                job.retry_task = task
                self._retry_tasks.add(task)
                task.add_done_callback(self._retry_tasks.discard)
            else:
                self._failed += 1
                self._dead_letters.append(
                    DeadLetter(
                        job_id=job.job_id,
                        name=job.name,
                        attempts=job.attempts,
                        error_type=type(exc).__name__,
                        error_message=str(exc),
                    )
                )
                if not job.future.done():
                    job.future.set_exception(exc)
                self._finish(job)
        else:
            self._active -= 1
            if job.settled:
                return
            self._completed += 1
            if not job.future.done():
                job.future.set_result(result)
            self._finish(job)
        finally:
            job.task = None

    async def _retry_later(self, job: _Job, delay: float) -> None:
        try:
            await self._sleep(delay)
        except asyncio.CancelledError:
            job.retry_task = None
            self._cancelled += 1
            if not job.future.done():
                job.future.cancel()
            self._finish(job)
            raise
        job.retry_task = None
        if job.settled:
            return
        if job.future.cancelled():  # future cancelled directly
            self._cancelled += 1
            self._finish(job)
            return
        self._enqueue(job)

    async def _stop_workers(self) -> None:
        workers, self._workers = self._workers, []
        for worker in workers:
            worker.cancel()
        if workers:
            await asyncio.gather(*workers, return_exceptions=True)

    async def _force_stop(self) -> None:
        # Cancel backoff waits and workers; active jobs settle themselves
        # in _run, retry-waiting jobs settle in _retry_later.
        retry_tasks = list(self._retry_tasks)
        for task in retry_tasks:
            task.cancel()
        await self._stop_workers()
        if retry_tasks:
            await asyncio.gather(*retry_tasks, return_exceptions=True)
        # Whatever is still queued never started: cancel it here.
        while not self._queue.empty():
            _, _, job = self._queue.get_nowait()
            self._queue.task_done()
            if not job.settled:
                self._cancelled += 1
                if not job.future.done():
                    job.future.cancel()
                self._finish(job)
