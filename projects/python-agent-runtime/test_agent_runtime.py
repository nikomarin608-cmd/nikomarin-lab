import json
import time
import unittest

from agent_runtime import Action, Registry, Runtime, replay


def scripted(*actions):
    """Deterministic simulated model: plays back a fixed script."""
    it = iter(actions)
    return lambda observations: next(it)


def base_registry(calls=None):
    reg = Registry()
    reg.register("add", lambda a, b: a + b,
                 schema={"a": int, "b": int}, required={"a", "b"},
                 cost_tokens=10)

    def wipe(target):
        if calls is not None:
            calls.append(target)
        return f"wiped {target}"

    reg.register("wipe", wipe, schema={"target": str}, required={"target"},
                 sensitive=True, cost_tokens=50)
    return reg


class RuntimeTests(unittest.TestCase):
    def test_happy_path_tool_then_final(self):
        seen = []
        script = iter([Action.call("add", a=2, b=3), Action.final("5")])

        def model(obs):
            seen.append(obs)
            return next(script)

        r = Runtime(base_registry(), {"add"}).run(model)
        self.assertEqual((r.status, r.final_text), ("completed", "5"))
        self.assertEqual(r.observations,
                         [{"tool": "add", "ok": True, "result": 5}])
        self.assertEqual(seen[1][0]["result"], 5)  # model saw the result
        self.assertEqual((r.steps_used, r.tokens_used), (2, 10))

    def test_unknown_tool_is_observation_not_crash(self):
        r = Runtime(base_registry(), {"add"}).run(
            scripted(Action.call("nope"), Action.final("ok")))
        self.assertEqual(r.status, "completed")
        self.assertEqual(r.observations[0]["error_type"], "tool_not_found")

    def test_registered_but_not_allowlisted_never_runs(self):
        calls = []
        r = Runtime(base_registry(calls), {"add"},  # wipe not allowed
                    approval=lambda n, a: True).run(
            scripted(Action.call("wipe", target="x"), Action.final("ok")))
        self.assertEqual(r.observations[0]["error_type"], "tool_not_allowed")
        self.assertEqual(calls, [])

    def test_missing_required_arg_rejected(self):
        r = Runtime(base_registry(), {"add"}).run(
            scripted(Action.call("add", a=1), Action.final("ok")))
        self.assertEqual(r.observations[0]["error_type"], "validation_error")
        self.assertIn("missing", r.observations[0]["error"])
        self.assertEqual(r.tokens_used, 0)  # never executed, never charged

    def test_extra_arg_rejected(self):
        r = Runtime(base_registry(), {"add"}).run(
            scripted(Action.call("add", a=1, b=2, evil=True),
                     Action.final("ok")))
        self.assertEqual(r.observations[0]["error_type"], "validation_error")
        self.assertIn("unexpected", r.observations[0]["error"])

    def test_wrong_type_rejected(self):
        r = Runtime(base_registry(), {"add"}).run(
            scripted(Action.call("add", a="1", b=2), Action.final("ok")))
        self.assertEqual(r.observations[0]["error_type"], "validation_error")

    def test_bool_is_not_an_int(self):
        r = Runtime(base_registry(), {"add"}).run(
            scripted(Action.call("add", a=True, b=2), Action.final("ok")))
        self.assertEqual(r.observations[0]["error_type"], "validation_error")

    def test_sensitive_tool_runs_when_approved(self):
        calls, asked = [], []
        r = Runtime(base_registry(calls), {"wipe"},
                    approval=lambda n, a: asked.append((n, a)) or True).run(
            scripted(Action.call("wipe", target="cache"), Action.final("ok")))
        self.assertEqual(calls, ["cache"])
        self.assertEqual(asked, [("wipe", {"target": "cache"})])
        self.assertTrue(r.observations[0]["ok"])

    def test_sensitive_tool_blocked_when_denied(self):
        calls = []
        r = Runtime(base_registry(calls), {"wipe"},
                    approval=lambda n, a: False).run(
            scripted(Action.call("wipe", target="cache"), Action.final("ok")))
        self.assertEqual(r.observations[0]["error_type"], "approval_denied")
        self.assertEqual((calls, r.tokens_used), ([], 0))

    def test_sensitive_tool_denied_without_approval_callback(self):
        calls = []
        r = Runtime(base_registry(calls), {"wipe"}).run(
            scripted(Action.call("wipe", target="cache"), Action.final("ok")))
        self.assertEqual(r.observations[0]["error_type"], "approval_denied")
        self.assertEqual(calls, [])

    def test_failing_approval_gate_fails_closed(self):
        calls = []

        def boom(name, args):
            raise RuntimeError("gate down")

        r = Runtime(base_registry(calls), {"wipe"}, approval=boom).run(
            scripted(Action.call("wipe", target="cache"), Action.final("ok")))
        self.assertEqual(r.observations[0]["error_type"], "approval_denied")
        self.assertEqual(calls, [])

    def test_step_budget_stops_runaway_model(self):
        reg, calls = Registry(), []
        reg.register("ping", lambda: calls.append(1) or "pong")
        r = Runtime(reg, {"ping"}, max_steps=3, max_repeats=99).run(
            lambda obs: Action.call("ping"))
        self.assertEqual(r.status, "step_budget_exceeded")
        self.assertEqual((r.steps_used, len(calls)), (3, 3))

    def test_token_budget_blocks_call_that_would_exceed_it(self):
        # add costs 10: budget 25 allows two calls, blocks the third.
        r = Runtime(base_registry(), {"add"}, token_budget=25,
                    max_repeats=99).run(lambda obs: Action.call("add", a=1, b=1))
        self.assertEqual(r.status, "token_budget_exceeded")
        self.assertEqual((r.tokens_used, len(r.observations)), (20, 2))

    def test_token_budget_exact_fit_is_allowed(self):
        r = Runtime(base_registry(), {"add"}, token_budget=10).run(
            scripted(Action.call("add", a=1, b=1), Action.final("ok")))
        self.assertEqual((r.status, r.tokens_used), ("completed", 10))

    def test_slow_tool_times_out_and_run_continues(self):
        reg = Registry()
        reg.register("slow", lambda: time.sleep(0.3) or "late", timeout_s=0.02)
        r = Runtime(reg, {"slow"}).run(
            scripted(Action.call("slow"), Action.final("recovered")))
        self.assertEqual(r.status, "completed")
        self.assertEqual(r.observations[0]["error_type"], "timeout")

    def test_tool_exception_becomes_observation(self):
        reg = Registry()

        def explode():
            raise ValueError("kaboom")

        reg.register("explode", explode, cost_tokens=7)
        r = Runtime(reg, {"explode"}).run(
            scripted(Action.call("explode"), Action.final("recovered")))
        self.assertEqual(r.status, "completed")
        self.assertEqual(r.observations[0]["error_type"], "tool_error")
        self.assertIn("kaboom", r.observations[0]["error"])
        self.assertEqual(r.tokens_used, 7)  # execution started, so charged

    def test_identical_consecutive_calls_trip_loop_detection(self):
        reg, calls = Registry(), []
        reg.register("ping", lambda: calls.append(1) or "pong")
        r = Runtime(reg, {"ping"}, max_repeats=2).run(
            lambda obs: Action.call("ping"))
        self.assertEqual(r.status, "loop_detected")
        self.assertEqual(len(calls), 2)  # third identical call never ran

    def test_same_tool_with_different_args_is_not_a_loop(self):
        r = Runtime(base_registry(), {"add"}, max_repeats=1).run(scripted(
            Action.call("add", a=1, b=1), Action.call("add", a=2, b=2),
            Action.call("add", a=1, b=1), Action.final("ok")))
        self.assertEqual(r.status, "completed")
        self.assertEqual(len(r.observations), 3)

    def test_replay_reconstructs_without_reexecuting_sensitive_tool(self):
        calls = []
        r = Runtime(base_registry(calls), {"add", "wipe"},
                    approval=lambda n, a: True).run(scripted(
            Action.call("add", a=1, b=2),
            Action.call("wipe", target="cache"), Action.final("done")))
        again = replay(json.loads(json.dumps(r.trace)))  # via JSON round-trip
        self.assertEqual(calls, ["cache"])  # replay executed nothing
        self.assertEqual(
            (again.status, again.final_text, again.observations,
             again.steps_used, again.tokens_used),
            (r.status, r.final_text, r.observations,
             r.steps_used, r.tokens_used))

    def test_replay_detects_tampered_trace(self):
        r = Runtime(base_registry(), {"add"}).run(
            scripted(Action.call("add", a=1, b=2), Action.final("3")))
        forged = json.loads(json.dumps(r.trace))
        forged[1]["result"] = 999
        with self.assertRaises(ValueError):
            replay(forged)

    def test_trace_is_json_serializable_and_structured(self):
        r = Runtime(base_registry(), {"add"}).run(
            scripted(Action.call("add", a=1, b=2), Action.final("3")))
        types = [e["type"] for e in json.loads(json.dumps(r.trace))]
        self.assertEqual(types, ["model_decision", "observation",
                                 "model_decision", "run_end"])

    def test_broken_model_is_isolated(self):
        def model(obs):
            raise RuntimeError("model down")

        r = Runtime(base_registry(), {"add"}).run(model)
        self.assertEqual(r.status, "model_error")

    def test_invalid_action_kind_is_model_error(self):
        r = Runtime(base_registry(), {"add"}).run(
            lambda obs: {"kind": "teleport"})
        self.assertEqual(r.status, "model_error")

    def test_dict_actions_are_accepted(self):
        r = Runtime(base_registry(), {"add"}).run(scripted(
            {"kind": "tool", "tool": "add", "args": {"a": 4, "b": 5}},
            {"kind": "final", "text": "9"}))
        self.assertEqual((r.status, r.observations[0]["result"]),
                         ("completed", 9))


if __name__ == "__main__":
    unittest.main()
