/**
 * A strongly-typed, dependency-free event bus.
 *
 * The event map is the contract: event names are keys, payload types are
 * values. `on`, `once`, `off` and `emit` are all checked against it, so a
 * typo'd event name or a wrong payload shape is a compile-time error.
 *
 * ```ts
 * type Events = {
 *   "user:created": { id: string; email: string };
 *   "order:paid": { orderId: string; totalCents: number };
 *   shutdown: void;
 * };
 * const bus = new EventBus<Events>();
 * bus.on("user:created", (user) => console.log(user.id)); // user is typed
 * await bus.emit("user:created", { id: "u1", email: "a@example.com" });
 * await bus.emit("shutdown"); // void payloads take no argument
 * ```
 */

export type EventMap = Record<string, unknown>;

export type Handler<Payload> = (payload: Payload) => void | Promise<void>;

export type WildcardHandler<Events extends EventMap> = <
  K extends keyof Events & string,
>(
  event: K,
  payload: Events[K],
) => void | Promise<void>;

export interface EmitResult {
  /** Name of the emitted event. */
  event: string;
  /** Handlers (specific + wildcard) that completed without throwing. */
  delivered: number;
  /** Handlers that threw or rejected. Their errors are in `errors`. */
  failed: number;
  /** Every error thrown by a handler, in handler-registration order. */
  errors: unknown[];
}

export interface EventBusOptions<Events extends EventMap> {
  /**
   * Warn when one event (or the wildcard list) exceeds this many listeners.
   * `0` means unlimited. Default: 10, mirroring Node's EventEmitter.
   */
  maxListeners?: number;
  /**
   * Called once each time a listener list crosses above `maxListeners`
   * (it can fire again after the count drops back to the limit).
   * Without a hook, a warning is written to `console.warn`.
   */
  onMaxListenersExceeded?: (event: string, count: number, max: number) => void;
  /**
   * Called for every handler error during `emit`. Handler errors never
   * reject `emit` and never stop other handlers; this hook is for logging
   * or metrics. Errors thrown by the hook itself are swallowed.
   */
  onError?: (error: unknown, event: string, payload: unknown) => void;
}

type AnyHandler = (payload: never) => void | Promise<void>;
type AnyWildcardHandler = (
  event: string,
  payload: never,
) => void | Promise<void>;

interface Entry<H> {
  /** What emit actually invokes (for `once`, a wrapper is unnecessary:
   *  the entry is removed before invocation, so this is `original`). */
  handler: H;
  /** The function the caller passed; `off` matches against this. */
  original: H;
  once: boolean;
}

const WILDCARD_KEY = "*";

export class EventBus<Events extends EventMap> {
  readonly #listeners = new Map<string, Set<Entry<AnyHandler>>>();
  readonly #wildcard = new Set<Entry<AnyWildcardHandler>>();
  /** Lists currently above the limit, so the warning fires once per crossing. */
  readonly #warned = new Set<string>();
  #maxListeners: number;
  readonly #onMaxListenersExceeded:
    | ((event: string, count: number, max: number) => void)
    | undefined;
  readonly #onError:
    | ((error: unknown, event: string, payload: unknown) => void)
    | undefined;

  constructor(options: EventBusOptions<Events> = {}) {
    this.#maxListeners = validateMaxListeners(options.maxListeners ?? 10);
    this.#onMaxListenersExceeded = options.onMaxListenersExceeded;
    this.#onError = options.onError;
  }

  /** Subscribe to an event. Returns an unsubscribe function. */
  on<K extends keyof Events & string>(
    event: K,
    handler: Handler<Events[K]>,
  ): () => void {
    return this.#add(event, handler as AnyHandler, false);
  }

  /**
   * Subscribe for a single delivery. The listener is removed *before* the
   * handler runs, so re-emitting the same event from inside the handler
   * (or a concurrent emit) cannot deliver it twice.
   */
  once<K extends keyof Events & string>(
    event: K,
    handler: Handler<Events[K]>,
  ): () => void {
    return this.#add(event, handler as AnyHandler, true);
  }

  /**
   * Remove a handler previously passed to `on` or `once`.
   * Returns true if a listener was removed.
   */
  off<K extends keyof Events & string>(
    event: K,
    handler: Handler<Events[K]>,
  ): boolean {
    const set = this.#listeners.get(event);
    if (!set) return false;
    for (const entry of set) {
      if (entry.original === (handler as AnyHandler)) {
        set.delete(entry);
        if (set.size === 0) this.#listeners.delete(event);
        this.#afterRemove(event, set.size);
        return true;
      }
    }
    return false;
  }

  /** Subscribe to every event. Returns an unsubscribe function. */
  onAny(handler: WildcardHandler<Events>): () => void {
    assertHandler(handler);
    const entry: Entry<AnyWildcardHandler> = {
      handler: handler as AnyWildcardHandler,
      original: handler as AnyWildcardHandler,
      once: false,
    };
    this.#wildcard.add(entry);
    this.#checkMax(WILDCARD_KEY, this.#wildcard.size);
    return () => {
      if (this.#wildcard.delete(entry)) {
        this.#afterRemove(WILDCARD_KEY, this.#wildcard.size);
      }
    };
  }

  /** Remove a wildcard handler. Returns true if one was removed. */
  offAny(handler: WildcardHandler<Events>): boolean {
    for (const entry of this.#wildcard) {
      if (entry.original === (handler as AnyWildcardHandler)) {
        this.#wildcard.delete(entry);
        this.#afterRemove(WILDCARD_KEY, this.#wildcard.size);
        return true;
      }
    }
    return false;
  }

  /**
   * Emit an event and await every handler (specific first, then wildcard,
   * each in registration order of invocation). Handlers run concurrently
   * once started; a handler that throws or rejects is isolated — the rest
   * still run, `emit` still resolves, and the failure is reported in the
   * returned {@link EmitResult} and via the `onError` hook.
   *
   * The listener list is snapshotted: handlers added during an emit are
   * not called for that emit.
   */
  async emit<K extends keyof Events & string>(
    event: K,
    ...args: Events[K] extends void ? [] : [payload: Events[K]]
  ): Promise<EmitResult> {
    assertEventName(event);
    const payload = args[0] as never;

    const specific = [...(this.#listeners.get(event) ?? [])];
    const wildcard = [...this.#wildcard];

    // Remove `once` listeners before invoking anything, so a handler that
    // re-emits (or a second emit racing this one) cannot re-deliver them.
    for (const entry of specific) {
      if (entry.once) this.#removeEntry(event, entry);
    }

    const tasks: Array<Promise<void>> = [
      ...specific.map((entry) =>
        invoke(() => entry.handler(payload)),
      ),
      ...wildcard.map((entry) =>
        invoke(() => entry.handler(event, payload)),
      ),
    ];
    const settled = await Promise.allSettled(tasks);

    const errors: unknown[] = [];
    let delivered = 0;
    for (const outcome of settled) {
      if (outcome.status === "fulfilled") {
        delivered += 1;
      } else {
        errors.push(outcome.reason);
        this.#reportError(outcome.reason, event, payload);
      }
    }
    return { event, delivered, failed: errors.length, errors };
  }

  /** Listener count for one event, or the total (incl. wildcard) if omitted. */
  listenerCount<K extends keyof Events & string>(event?: K): number {
    if (event !== undefined) return this.#listeners.get(event)?.size ?? 0;
    let total = this.#wildcard.size;
    for (const set of this.#listeners.values()) total += set.size;
    return total;
  }

  /** Names of events that currently have at least one specific listener. */
  eventNames(): string[] {
    return [...this.#listeners.keys()];
  }

  /** Remove listeners for one event, or everything (incl. wildcard). */
  clear<K extends keyof Events & string>(event?: K): void {
    if (event !== undefined) {
      this.#listeners.delete(event);
      this.#warned.delete(event);
      return;
    }
    this.#listeners.clear();
    this.#wildcard.clear();
    this.#warned.clear();
  }

  getMaxListeners(): number {
    return this.#maxListeners;
  }

  /** Set the per-event listener limit; `0` disables the warning. */
  setMaxListeners(max: number): void {
    this.#maxListeners = validateMaxListeners(max);
    // Re-arm warnings so lists already over the new limit warn on next add.
    this.#warned.clear();
  }

  #add(event: string, handler: AnyHandler, once: boolean): () => void {
    assertEventName(event);
    assertHandler(handler);
    let set = this.#listeners.get(event);
    if (!set) {
      set = new Set();
      this.#listeners.set(event, set);
    }
    const entry: Entry<AnyHandler> = { handler, original: handler, once };
    set.add(entry);
    this.#checkMax(event, set.size);
    return () => {
      this.#removeEntry(event, entry);
    };
  }

  #removeEntry(event: string, entry: Entry<AnyHandler>): void {
    const set = this.#listeners.get(event);
    if (!set || !set.delete(entry)) return;
    if (set.size === 0) this.#listeners.delete(event);
    this.#afterRemove(event, set.size);
  }

  #afterRemove(key: string, size: number): void {
    if (size <= this.#maxListeners) this.#warned.delete(key);
  }

  #checkMax(key: string, count: number): void {
    const max = this.#maxListeners;
    if (max === 0 || count <= max || this.#warned.has(key)) return;
    this.#warned.add(key);
    try {
      if (this.#onMaxListenersExceeded) {
        this.#onMaxListenersExceeded(key, count, max);
      } else {
        console.warn(
          `EventBus: ${count} listeners for "${key}" exceeds maxListeners (${max}); possible listener leak`,
        );
      }
    } catch {
      // A broken warning hook must not break subscription.
    }
  }

  #reportError(error: unknown, event: string, payload: unknown): void {
    try {
      this.#onError?.(error, event, payload);
    } catch {
      // A broken error hook must not break emit's error isolation.
    }
  }
}

/** Run a handler, converting a synchronous throw into a rejection. */
async function invoke(run: () => void | Promise<void>): Promise<void> {
  await run();
}

function assertEventName(event: unknown): void {
  if (typeof event !== "string" || event.length === 0) {
    throw new TypeError("event name must be a non-empty string");
  }
}

function assertHandler(handler: unknown): void {
  if (typeof handler !== "function") {
    throw new TypeError("handler must be a function");
  }
}

function validateMaxListeners(max: number): number {
  if (!Number.isInteger(max) || max < 0) {
    throw new RangeError("maxListeners must be a non-negative integer (0 = unlimited)");
  }
  return max;
}
