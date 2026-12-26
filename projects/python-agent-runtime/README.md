# Python Agent Runtime

A small, dependency-free, safety-first runtime for tool-using agents.
The model is simulated and deterministic — any callable that receives the
observations so far and returns an `Action` (call a tool, or finish).
No network, no real LLM, no API keys.

## Run

```bash
python3 agent_runtime.py          # tiny deterministic demo
python3 -m unittest -v            # 24 tests
```

Requires Python 3.10+. Standard library only.

## Example

```python
from agent_runtime import Action, Registry, Runtime, replay

reg = Registry()
reg.register("add", lambda a, b: a + b,
             schema={"a": int, "b": int}, required={"a", "b"})
reg.register("wipe", lambda target: f"wiped {target}",
             schema={"target": str}, required={"target"}, sensitive=True)

script = iter([Action.call("add", a=2, b=3),
               Action.call("wipe", target="cache"),
               Action.final("done")])
result = Runtime(reg, allowed_tools={"add", "wipe"},
                 approval=lambda name, args: False,   # deny sensitive tools
                 max_steps=10, token_budget=1000).run(lambda obs: next(script))

print(result.status, result.observations)
print(replay(result.trace).status)   # rebuilds the run, executes nothing
```

## Design decisions

- **The runtime enforces, the model proposes.** Every guardrail lives in
  `Runtime.run`, in a fixed order: loop check → allowlist → schema
  validation → approval gate → token budget → execution. A model (real or
  simulated) cannot skip a step by asking nicely.
- **Allowlist, not denylist.** Tools must be both registered *and* named in
  `allowed_tools`. Anything else becomes an error observation.
- **Strict argument schemas.** Each tool declares `arg -> type` plus a
  required set. Missing, extra, or wrongly-typed arguments are rejected
  before execution — including `bool` passed where `int` is expected
  (`bool` is an `int` subclass in Python, a classic validation hole).
  `int` is accepted where `float` is expected.
- **Sensitive tools fail closed.** They need an approval callback returning
  `True` for that exact call. No callback, a `False`, or a callback that
  raises all mean *denied* — and the denial is an observation, so the model
  can change plans instead of crashing.
- **Budgets are hard stops.** `max_steps` caps model decisions;
  `token_budget` caps the simulated per-tool `cost_tokens`, checked *before*
  execution (a call that would exceed the budget never runs; an exact fit
  is allowed). Cost is charged once execution starts, even if the tool then
  errors or times out. Invalid/denied calls are never charged.
- **Errors are observations.** Unknown tools, validation failures, denials,
  timeouts, tool exceptions, and even a broken model never crash the host —
  they come back as `{"ok": False, "error_type": ..., "error": ...}` or a
  terminal `model_error` status.
- **Per-tool timeouts.** Each tool runs in a worker thread with its own
  `timeout_s`; a slow tool yields a `timeout` observation and the run
  continues.
- **Loop detection.** The same tool with identical arguments more than
  `max_repeats` times *in a row* stops the run before the extra call
  executes. Interleaved or differently-parameterised calls are fine.
- **Replayable, tamper-evident trace.** Every decision, approval,
  observation, and budget/loop event is appended to a hash-chained,
  JSON-serializable trace. `replay(trace)` verifies the chain and
  deterministically reconstructs status, final text, observations, and
  budgets — executing **nothing**, so sensitive tools are never re-run.

## Security notes

- Default-deny everywhere: unregistered, unlisted, unapproved, over-budget,
  and malformed calls do not execute.
- The trace hash chain detects after-the-fact edits, but it is not a
  signature: anyone who can rewrite the whole trace can recompute the chain.
  Sign the final hash if you need authenticity.
- Tool results are coerced to JSON-safe values (`repr` fallback) so traces
  stay serializable; treat observation text as untrusted input downstream.

## Limitations

- Timeouts cannot kill a running thread (a Python limitation): a timed-out
  tool keeps running in the background until it returns. For hard isolation,
  run untrusted tools in a subprocess or sandbox.
- Schema types are plain Python types — no nested validation, ranges, or
  string patterns. Validate deeper inside the tool when it matters.
- Token cost is a flat simulated number per tool, not a real tokenizer or
  billing meter.
- One run is single-threaded and sequential; no parallel tool calls,
  streaming, persistence, or retries.
- Loop detection only catches *consecutive* identical calls; a model
  alternating two calls is bounded by the step/token budgets instead.
