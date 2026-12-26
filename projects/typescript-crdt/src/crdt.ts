// Two state-based CRDTs. Merge is commutative, associative and
// idempotent, so replicas that exchange states in any order, any
// number of times, converge to the same value.

/** Last-writer-wins register. Ties break by replica id, deterministically. */
export class LwwRegister<T> {
  readonly replica: string;
  private value: T;
  private stamp: number;
  private writer: string;

  constructor(replica: string, value: T, stamp = 0, writer = replica) {
    this.replica = replica;
    this.value = value;
    this.stamp = stamp;
    this.writer = writer;
  }

  set(value: T, now: number): void {
    if (now > this.stamp || (now === this.stamp && this.replica > this.writer)) {
      this.value = value;
      this.stamp = now;
      this.writer = this.replica;
    }
  }

  get(): T {
    return this.value;
  }

  merge(other: LwwRegister<T>): void {
    if (
      other.stamp > this.stamp ||
      (other.stamp === this.stamp && other.writer > this.writer)
    ) {
      this.value = other.value;
      this.stamp = other.stamp;
      this.writer = other.writer;
    }
  }

  clone(): LwwRegister<T> {
    return new LwwRegister(this.replica, this.value, this.stamp, this.writer);
  }
}

/**
 * Observed-remove set: each add carries a unique tag; remove deletes
 * only the tags it has observed, so a concurrent add survives a remove
 * ("add-wins"). Removed tags are kept as tombstones for merging.
 */
export class OrSet<T> {
  private adds = new Map<string, { value: T; tags: Set<string> }>();
  private tombstones = new Set<string>();
  private counter = 0;

  readonly replica: string;

  constructor(replica: string) {
    this.replica = replica;
  }

  private key(value: T): string {
    return JSON.stringify(value);
  }

  add(value: T): void {
    const tag = `${this.replica}:${++this.counter}`;
    const k = this.key(value);
    const entry = this.adds.get(k) ?? { value, tags: new Set<string>() };
    entry.tags.add(tag);
    this.adds.set(k, entry);
  }

  remove(value: T): void {
    const entry = this.adds.get(this.key(value));
    if (!entry) return;
    for (const tag of entry.tags) this.tombstones.add(tag);
  }

  has(value: T): boolean {
    const entry = this.adds.get(this.key(value));
    if (!entry) return false;
    for (const tag of entry.tags) if (!this.tombstones.has(tag)) return true;
    return false;
  }

  values(): T[] {
    return [...this.adds.values()]
      .filter((e) => [...e.tags].some((t) => !this.tombstones.has(t)))
      .map((e) => e.value);
  }

  merge(other: OrSet<T>): void {
    for (const [k, entry] of other.adds) {
      const mine = this.adds.get(k) ?? { value: entry.value, tags: new Set<string>() };
      for (const tag of entry.tags) mine.tags.add(tag);
      this.adds.set(k, mine);
    }
    for (const tag of other.tombstones) this.tombstones.add(tag);
  }

  clone(): OrSet<T> {
    const copy = new OrSet<T>(this.replica);
    copy.counter = this.counter;
    copy.merge(this);
    return copy;
  }
}
