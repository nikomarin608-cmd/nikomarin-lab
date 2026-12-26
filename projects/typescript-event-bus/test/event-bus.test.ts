import assert from "node:assert/strict";
import { describe, test } from "node:test";
import { EventBus } from "../src/event-bus.ts";

type Events = {
  "user:created": { id: string; email: string };
  "order:paid": { orderId: string; totalCents: number };
  ping: number;
  shutdown: void;
};

const tick = () => new Promise<void>((resolve) => setTimeout(resolve, 5));

describe("EventBus", () => {
  test("on/emit delivers the typed payload", async () => {
    const bus = new EventBus<Events>();
    const seen: string[] = [];
    bus.on("user:created", (user) => seen.push(`${user.id}:${user.email}`));
    const result = await bus.emit("user:created", {
      id: "u1",
      email: "a@example.com",
    });
    assert.deepEqual(seen, ["u1:a@example.com"]);
    assert.deepEqual(result, {
      event: "user:created",
      delivered: 1,
      failed: 0,
      errors: [],
    });
  });

  test("void-payload events emit with no argument", async () => {
    const bus = new EventBus<Events>();
    let calls = 0;
    bus.on("shutdown", () => {
      calls += 1;
    });
    await bus.emit("shutdown");
    assert.equal(calls, 1);
  });

  test("async handlers are awaited before emit resolves", async () => {
    const bus = new EventBus<Events>();
    const order: string[] = [];
    bus.on("ping", async () => {
      await tick();
      order.push("slow");
    });
    bus.on("ping", () => {
      order.push("fast");
    });
    const result = await bus.emit("ping", 1);
    assert.equal(result.delivered, 2);
    assert.deepEqual(order, ["fast", "slow"]); // both done by resolution
  });

  test("once fires exactly once, even under concurrent emits", async () => {
    const bus = new EventBus<Events>();
    let calls = 0;
    bus.once("ping", async () => {
      calls += 1;
      await tick();
    });
    await Promise.all([bus.emit("ping", 1), bus.emit("ping", 2)]);
    await bus.emit("ping", 3);
    assert.equal(calls, 1);
    assert.equal(bus.listenerCount("ping"), 0);
  });

  test("once handler re-emitting its own event is not re-delivered", async () => {
    const bus = new EventBus<Events>();
    let calls = 0;
    bus.once("ping", async () => {
      calls += 1;
      await bus.emit("ping", 99);
    });
    await bus.emit("ping", 1);
    assert.equal(calls, 1);
  });

  test("off removes a handler and reports whether it did", async () => {
    const bus = new EventBus<Events>();
    let calls = 0;
    const handler = () => {
      calls += 1;
    };
    bus.on("ping", handler);
    assert.equal(bus.off("ping", handler), true);
    assert.equal(bus.off("ping", handler), false);
    await bus.emit("ping", 1);
    assert.equal(calls, 0);
  });

  test("off removes a once handler by its original function", async () => {
    const bus = new EventBus<Events>();
    let calls = 0;
    const handler = () => {
      calls += 1;
    };
    bus.once("ping", handler);
    assert.equal(bus.off("ping", handler), true);
    await bus.emit("ping", 1);
    assert.equal(calls, 0);
  });

  test("the unsubscribe function returned by on/once detaches the handler", async () => {
    const bus = new EventBus<Events>();
    let calls = 0;
    const unsubscribe = bus.on("ping", () => {
      calls += 1;
    });
    await bus.emit("ping", 1);
    unsubscribe();
    unsubscribe(); // idempotent
    await bus.emit("ping", 2);
    assert.equal(calls, 1);
  });

  test("a throwing handler does not break the others (error isolation)", async () => {
    const bus = new EventBus<Events>();
    const seen: string[] = [];
    bus.on("ping", () => seen.push("before"));
    bus.on("ping", () => {
      throw new Error("boom");
    });
    bus.on("ping", () => seen.push("after"));
    const result = await bus.emit("ping", 1); // resolves, does not reject
    assert.deepEqual(seen, ["before", "after"]);
    assert.equal(result.delivered, 2);
    assert.equal(result.failed, 1);
    assert.match(String(result.errors[0]), /boom/);
  });

  test("a rejecting async handler is isolated and reported via onError", async () => {
    const reported: Array<{ error: unknown; event: string; payload: unknown }> = [];
    const bus = new EventBus<Events>({
      onError: (error, event, payload) => reported.push({ error, event, payload }),
    });
    let healthy = 0;
    bus.on("ping", async () => {
      await tick();
      throw new Error("async boom");
    });
    bus.on("ping", () => {
      healthy += 1;
    });
    const result = await bus.emit("ping", 42);
    assert.equal(healthy, 1);
    assert.equal(result.failed, 1);
    assert.equal(reported.length, 1);
    assert.equal(reported[0]?.event, "ping");
    assert.equal(reported[0]?.payload, 42);
    assert.match(String(reported[0]?.error), /async boom/);
  });

  test("a throwing onError hook does not break emit", async () => {
    const bus = new EventBus<Events>({
      onError: () => {
        throw new Error("hook boom");
      },
    });
    bus.on("ping", () => {
      throw new Error("handler boom");
    });
    const result = await bus.emit("ping", 1);
    assert.equal(result.failed, 1);
  });

  test("wildcard listener receives every event with name and payload", async () => {
    const bus = new EventBus<Events>();
    const seen: Array<[string, unknown]> = [];
    bus.onAny((event, payload) => seen.push([event, payload]));
    await bus.emit("ping", 7);
    await bus.emit("order:paid", { orderId: "o1", totalCents: 500 });
    assert.deepEqual(seen, [
      ["ping", 7],
      ["order:paid", { orderId: "o1", totalCents: 500 }],
    ]);
  });

  test("wildcard errors are isolated from specific handlers; offAny detaches", async () => {
    const bus = new EventBus<Events>();
    let specific = 0;
    const badWildcard = () => {
      throw new Error("wildcard boom");
    };
    bus.onAny(badWildcard);
    bus.on("ping", () => {
      specific += 1;
    });
    const result = await bus.emit("ping", 1);
    assert.equal(specific, 1);
    assert.equal(result.delivered, 1);
    assert.equal(result.failed, 1);
    assert.equal(bus.offAny(badWildcard), true);
    assert.equal(bus.offAny(badWildcard), false);
    assert.equal((await bus.emit("ping", 2)).failed, 0);
  });

  test("max-listener hook fires once per crossing, then re-arms", () => {
    const warnings: Array<[string, number, number]> = [];
    const bus = new EventBus<Events>({
      maxListeners: 2,
      onMaxListenersExceeded: (event, count, max) =>
        warnings.push([event, count, max]),
    });
    const handler = () => {};
    bus.on("ping", handler);
    bus.on("ping", handler);
    assert.deepEqual(warnings, []); // at the limit: fine
    const unsub3 = bus.on("ping", handler);
    bus.on("ping", handler); // still above: no second warning
    assert.deepEqual(warnings, [["ping", 3, 2]]);
    unsub3();
    bus.off("ping", handler); // back to the limit: re-armed
    bus.on("ping", handler);
    assert.deepEqual(warnings, [
      ["ping", 3, 2],
      ["ping", 3, 2],
    ]);
  });

  test("maxListeners 0 means unlimited; invalid values throw", () => {
    const bus = new EventBus<Events>({ maxListeners: 0 });
    for (let i = 0; i < 25; i += 1) bus.on("ping", () => {});
    assert.equal(bus.listenerCount("ping"), 25);
    assert.equal(bus.getMaxListeners(), 0);
    bus.setMaxListeners(5);
    assert.equal(bus.getMaxListeners(), 5);
    assert.throws(() => bus.setMaxListeners(-1), RangeError);
    assert.throws(() => bus.setMaxListeners(1.5), RangeError);
    assert.throws(() => new EventBus<Events>({ maxListeners: -1 }), RangeError);
  });

  test("emit with no listeners resolves with a zero result", async () => {
    const bus = new EventBus<Events>();
    assert.deepEqual(await bus.emit("ping", 1), {
      event: "ping",
      delivered: 0,
      failed: 0,
      errors: [],
    });
  });

  test("handlers added during an emit are not called for that emit", async () => {
    const bus = new EventBus<Events>();
    const seen: string[] = [];
    bus.on("ping", () => {
      seen.push("first");
      bus.on("ping", () => seen.push("late"));
    });
    await bus.emit("ping", 1);
    assert.deepEqual(seen, ["first"]);
    await bus.emit("ping", 2);
    assert.deepEqual(seen, ["first", "first", "late"]);
  });

  test("listenerCount, eventNames and clear track registrations", async () => {
    const bus = new EventBus<Events>();
    bus.on("ping", () => {});
    bus.on("ping", () => {});
    bus.on("shutdown", () => {});
    bus.onAny(() => {});
    assert.equal(bus.listenerCount("ping"), 2);
    assert.equal(bus.listenerCount(), 4); // includes wildcard
    assert.deepEqual(bus.eventNames().sort(), ["ping", "shutdown"]);
    bus.clear("ping");
    assert.equal(bus.listenerCount("ping"), 0);
    assert.deepEqual(bus.eventNames(), ["shutdown"]);
    bus.clear(); // everything, wildcard included
    assert.equal(bus.listenerCount(), 0);
    assert.equal((await bus.emit("shutdown")).delivered, 0);
  });

  test("invalid event names and handlers are rejected", () => {
    const bus = new EventBus<Events>();
    assert.throws(
      () => bus.on("" as "ping", () => {}),
      TypeError,
    );
    assert.throws(
      () => bus.on("ping", undefined as never),
      TypeError,
    );
    assert.throws(() => bus.onAny(undefined as never), TypeError);
  });
});
