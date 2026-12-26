# TypeScript Event Bus

A strongly-typed event bus with async handlers and error isolation.
Zero dependencies; the whole implementation is one file
([`src/event-bus.ts`](src/event-bus.ts)).

The event map is the contract — event names are keys, payload types are
values — so a typo'd event name or a wrong payload shape is a compile-time
error, not a runtime surprise:

```ts
import { EventBus } from "./src/event-bus.ts";

type Events = {
  "user:created": { id: string; email: string };
  "order:paid": { orderId: string; totalCents: number };
  shutdown: void;
};

const bus = new EventBus<Events>({
  maxListeners: 10, // warn (via hook or console) past this many per event
  onError: (error, event) => console.error(event, error),
});

bus.on("user:created", async (user) => {
  await sendWelcomeEmail(user.email); // user is fully typed
});

const unsubscribe = bus.once("shutdown", () => cleanup());
bus.onAny((event, payload) => log(event, payload)); // wildcard listener

const result = await bus.emit("order:paid", { orderId: "o1", totalCents: 500 });
await bus.emit("shutdown"); // void payloads take no argument
// result: { event, delivered, failed, errors }
unsubscribe();
```

## Features

- **Typed event map** — `on` / `once` / `off` / `emit` are all checked
  against it, including `void` events that take no payload argument.
- **`on` / `once` / `off`** — `on` and `once` return an unsubscribe
  function; `off` removes by the original handler (including `once`
  handlers) and reports whether anything was removed.
- **Async handlers with error isolation** — handlers may return promises;
  `emit` awaits all of them. A handler that throws or rejects never stops
  the others and never rejects `emit`: failures come back in the
  `EmitResult` (`delivered` / `failed` / `errors`) and are reported to the
  optional `onError` hook.
- **Wildcard listener** — `onAny` / `offAny` receive every event with its
  name and payload, typed per event.
- **Max-listener warning hook** — exceeding `maxListeners` (default 10,
  `0` = unlimited) fires `onMaxListenersExceeded` once per crossing, so a
  listener leak is visible without warning spam. It re-arms after the
  count drops back to the limit.

## Semantics worth knowing

- `once` listeners are removed **before** their handler runs, so a handler
  that re-emits its own event — or a second emit racing the first — cannot
  deliver it twice.
- `emit` snapshots the listener list: handlers added during an emit are
  not called for that emit.
- Specific handlers are invoked before wildcard handlers, each group in
  registration order; once started, async handlers run concurrently.
- Errors thrown by the `onError` / `onMaxListenersExceeded` hooks
  themselves are swallowed — a broken hook must not break the bus.

## API

| Method | Description |
| --- | --- |
| `on(event, handler)` | Subscribe; returns an unsubscribe function |
| `once(event, handler)` | Subscribe for a single delivery |
| `off(event, handler)` | Remove a handler; returns `boolean` |
| `onAny(handler)` / `offAny(handler)` | Wildcard subscribe / remove |
| `emit(event, payload?)` | `Promise<EmitResult>`; never rejects due to a handler |
| `listenerCount(event?)` | Count for one event, or total incl. wildcard |
| `eventNames()` | Events with at least one specific listener |
| `clear(event?)` | Remove one event's listeners, or everything |
| `getMaxListeners()` / `setMaxListeners(n)` | Read / set the warning limit |

Options: `maxListeners`, `onMaxListenersExceeded(event, count, max)`,
`onError(error, event, payload)`.

## Run the tests

Requires Node.js ≥ 22.6 (native TypeScript type-stripping; tested on
Node 24). No install step and no build step:

```sh
npm test
# or directly:
node --test test/event-bus.test.ts
```

19 tests cover typed delivery, `once` under concurrency and re-emission,
`off`/unsubscribe, sync and async error isolation, wildcard delivery and
isolation, the max-listener hook's fire/re-arm behaviour, snapshotting,
and input validation. A `tsconfig.json` (strict mode) is included for
editors and for `tsc --noEmit` where TypeScript is available.
