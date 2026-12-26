"""A small, dependency-free, safety-first agent runtime.

The "model" is any deterministic callable: it receives the observations so
far and returns an Action (call a tool, or finish). No network, no real LLM.
Every guardrail -- allowlist, schema validation, approval, budgets, timeout,
loop detection -- is enforced by the runtime, never trusted to the model.
"""
from __future__ import annotations

import concurrent.futures
import hashlib
import json
from dataclasses import dataclass, field
from typing import Any, Callable

Model = Callable[[list[dict]], "Action | dict"]
Approval = Callable[[str, dict], bool]


@dataclass(frozen=True)
class Action:
    kind: str  # "tool" | "final"
    tool: str | None = None
    args: dict = field(default_factory=dict)
    text: str = ""

    @staticmethod
    def call(tool: str, **args: Any) -> "Action":
        return Action("tool", tool, args)

    @staticmethod
    def final(text: str) -> "Action":
        return Action("final", text=text)


@dataclass(frozen=True)
class Tool:
    name: str
    fn: Callable[..., Any]
    schema: dict[str, type]          # arg name -> expected type
    required: frozenset[str]
    sensitive: bool = False
    timeout_s: float = 5.0
    cost_tokens: int = 1             # simulated cost, charged on execution


class Registry:
    def __init__(self) -> None:
        self._tools: dict[str, Tool] = {}

    def register(self, name, fn, schema=None, required=(), sensitive=False,
                 timeout_s=5.0, cost_tokens=1) -> Tool:
        if not name or name in self._tools:
            raise ValueError(f"invalid or duplicate tool name: {name!r}")
        schema = dict(schema or {})
        required = frozenset(required)
        if not required <= schema.keys():
            raise ValueError("required args must be declared in schema")
        if timeout_s <= 0 or cost_tokens < 0:
            raise ValueError("timeout_s must be > 0 and cost_tokens >= 0")
        tool = Tool(name, fn, schema, required, sensitive, timeout_s, cost_tokens)
        self._tools[name] = tool
        return tool

    def get(self, name: str) -> Tool | None:
        return self._tools.get(name)


@dataclass
class RunResult:
    status: str  # completed | step_budget_exceeded | token_budget_exceeded
    #            | loop_detected | model_error
    final_text: str
    observations: list[dict]
    trace: list[dict]
    steps_used: int
    tokens_used: int


def _jsonable(value: Any) -> Any:
    try:
        json.dumps(value)
        return value
    except (TypeError, ValueError):
        return repr(value)


def _type_ok(value: Any, expected: type) -> bool:
    if expected is bool:
        return isinstance(value, bool)
    if isinstance(value, bool):        # bool is an int subclass; reject it
        return False
    if expected is float:
        return isinstance(value, (int, float))
    return isinstance(value, expected)


def validate_args(tool: Tool, args: Any) -> str | None:
    """Return an error message, or None when args match the schema exactly."""
    if not isinstance(args, dict):
        return "args must be an object"
    extra = sorted(args.keys() - tool.schema.keys())
    if extra:
        return f"unexpected args: {extra}"
    missing = sorted(tool.required - args.keys())
    if missing:
        return f"missing required args: {missing}"
    for key, value in args.items():
        if not _type_ok(value, tool.schema[key]):
            return f"arg {key!r} must be {tool.schema[key].__name__}"
    return None


class _Trace:
    """Append-only, hash-chained event log: tampering breaks the chain."""

    def __init__(self) -> None:
        self.events: list[dict] = []
        self._prev = "0" * 64

    def add(self, type_: str, **fields: Any) -> dict:
        event = {"seq": len(self.events), "type": type_, **fields,
                 "prev_hash": self._prev}
        canonical = json.dumps(event, sort_keys=True, default=repr)
        event["hash"] = hashlib.sha256(canonical.encode()).hexdigest()
        self._prev = event["hash"]
        self.events.append(event)
        return event


class Runtime:
    def __init__(self, registry: Registry, allowed_tools, *,
                 approval: Approval | None = None,
                 max_steps: int = 10, token_budget: int = 1000,
                 max_repeats: int = 2) -> None:
        if max_steps <= 0 or token_budget < 0 or max_repeats <= 0:
            raise ValueError("budgets must be positive (token_budget >= 0)")
        self.registry = registry
        self.allowed = frozenset(allowed_tools)   # explicit allowlist
        self.approval = approval
        self.max_steps, self.token_budget = max_steps, token_budget
        self.max_repeats = max_repeats            # consecutive identical calls

    def run(self, model: Model) -> RunResult:
        trace, observations = _Trace(), []
        steps = tokens = 0
        last_sig, repeats = None, 0

        def finish(status: str, text: str = "") -> RunResult:
            trace.add("run_end", status=status, final_text=text,
                      steps_used=steps, tokens_used=tokens)
            return RunResult(status, text, observations, trace.events,
                             steps, tokens)

        def observe(obs: dict) -> None:
            observations.append(obs)
            trace.add("observation", **obs)

        while steps < self.max_steps:
            try:
                raw = model([dict(o) for o in observations])
                action = raw if isinstance(raw, Action) else Action(
                    raw["kind"], raw.get("tool"), raw.get("args") or {},
                    raw.get("text", ""))
                if action.kind not in ("tool", "final"):
                    raise ValueError(f"unknown action kind: {action.kind!r}")
            except Exception as exc:  # a broken model must not crash the host
                trace.add("model_error", error=f"{type(exc).__name__}: {exc}")
                return finish("model_error")
            steps += 1
            trace.add("model_decision", step=steps, kind=action.kind,
                      tool=action.tool, args=_jsonable(action.args),
                      text=action.text)
            if action.kind == "final":
                return finish("completed", action.text)

            sig = (action.tool, json.dumps(action.args, sort_keys=True,
                                           default=repr))
            repeats = repeats + 1 if sig == last_sig else 1
            last_sig = sig
            if repeats > self.max_repeats:
                trace.add("loop_detected", tool=action.tool,
                          args=_jsonable(action.args), repeats=repeats)
                return finish("loop_detected")

            tool = self.registry.get(action.tool or "")
            if tool is None or tool.name not in self.allowed:
                reason = "tool_not_found" if tool is None else "tool_not_allowed"
                observe({"tool": action.tool, "ok": False,
                         "error_type": reason, "error": reason})
                continue
            if (err := validate_args(tool, action.args)) is not None:
                observe({"tool": tool.name, "ok": False,
                         "error_type": "validation_error", "error": err})
                continue
            if tool.sensitive:
                granted = False
                if self.approval is not None:
                    try:
                        granted = bool(self.approval(tool.name, dict(action.args)))
                    except Exception:
                        granted = False  # a failing gate fails closed
                trace.add("approval", tool=tool.name,
                          args=_jsonable(action.args), granted=granted)
                if not granted:
                    observe({"tool": tool.name, "ok": False,
                             "error_type": "approval_denied",
                             "error": "sensitive tool was not approved"})
                    continue
            if tokens + tool.cost_tokens > self.token_budget:
                trace.add("token_budget_exceeded", tool=tool.name,
                          cost_tokens=tool.cost_tokens, tokens_used=tokens,
                          token_budget=self.token_budget)
                return finish("token_budget_exceeded")
            tokens += tool.cost_tokens  # charged once execution starts,
            observe(self._execute(tool, action.args))  # even on error/timeout
        trace.add("step_budget_exceeded", max_steps=self.max_steps)
        return finish("step_budget_exceeded")

    @staticmethod
    def _execute(tool: Tool, args: dict) -> dict:
        pool = concurrent.futures.ThreadPoolExecutor(max_workers=1)
        try:
            result = pool.submit(tool.fn, **args).result(timeout=tool.timeout_s)
            return {"tool": tool.name, "ok": True, "result": _jsonable(result)}
        except concurrent.futures.TimeoutError:
            return {"tool": tool.name, "ok": False, "error_type": "timeout",
                    "error": f"tool exceeded {tool.timeout_s}s"}
        except Exception as exc:  # tool errors become observations
            return {"tool": tool.name, "ok": False, "error_type": "tool_error",
                    "error": f"{type(exc).__name__}: {exc}"}
        finally:
            pool.shutdown(wait=False, cancel_futures=True)


def replay(trace: list[dict]) -> RunResult:
    """Rebuild a run from its trace, executing nothing.

    Verifies the hash chain, then deterministically reconstructs the
    observations, final text, status and budgets -- so a sensitive tool is
    never re-run during replay.
    """
    prev, observations, end = "0" * 64, [], None
    for i, event in enumerate(trace):
        if event.get("seq") != i or event.get("prev_hash") != prev:
            raise ValueError(f"trace chain broken at seq {i}")
        body = {k: v for k, v in event.items() if k != "hash"}
        digest = hashlib.sha256(
            json.dumps(body, sort_keys=True, default=repr).encode()).hexdigest()
        if digest != event.get("hash"):
            raise ValueError(f"trace event {i} was tampered with")
        prev = event["hash"]
        if event["type"] == "observation":
            observations.append({k: v for k, v in event.items()
                                 if k not in ("seq", "type", "prev_hash", "hash")})
        elif event["type"] == "run_end":
            end = event
    if end is None:
        raise ValueError("trace has no run_end event")
    return RunResult(end["status"], end["final_text"], observations,
                     list(trace), end["steps_used"], end["tokens_used"])


if __name__ == "__main__":  # tiny deterministic demo, no network
    reg = Registry()
    reg.register("add", lambda a, b: a + b,
                 schema={"a": int, "b": int}, required={"a", "b"})
    reg.register("wipe", lambda target: f"wiped {target}",
                 schema={"target": str}, required={"target"}, sensitive=True)
    script = iter([Action.call("add", a=2, b=3),
                   Action.call("wipe", target="cache"),
                   Action.final("done")])
    result = Runtime(reg, allowed_tools={"add", "wipe"},
                     approval=lambda name, args: False).run(lambda obs: next(script))
    print(result.status, result.final_text, result.observations)
    print("replay:", replay(result.trace).status)
