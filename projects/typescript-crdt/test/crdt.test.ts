import assert from "node:assert/strict";
import test from "node:test";
import { LwwRegister, OrSet } from "../src/crdt.ts";

// Deterministic RNG so property tests are reproducible.
function rng(seed: number) {
  let s = seed >>> 0;
  return () => ((s = (s * 1664525 + 1013904223) >>> 0) / 2 ** 32);
}

test("LWW: later stamp wins, tie breaks by replica id", () => {
  const a = new LwwRegister("a", "init");
  const b = new LwwRegister("b", "init");
  a.set("from-a", 10);
  b.set("from-b", 10); // same stamp: "b" > "a"
  a.merge(b);
  b.merge(a);
  assert.equal(a.get(), "from-b");
  assert.equal(b.get(), "from-b");
  a.set("newer", 11);
  b.merge(a);
  assert.equal(b.get(), "newer");
});

test("OR-Set: concurrent add survives remove (add-wins)", () => {
  const a = new OrSet<string>("a");
  const b = new OrSet<string>("b");
  a.add("x");
  b.merge(a);
  b.remove("x"); // b removes the tag it observed
  a.add("x"); // concurrent re-add with a fresh tag
  a.merge(b);
  b.merge(a);
  assert.equal(a.has("x"), true);
  assert.equal(b.has("x"), true);
});

test("OR-Set: observed remove wins everywhere", () => {
  const a = new OrSet<string>("a");
  const b = new OrSet<string>("b");
  a.add("x");
  b.merge(a);
  b.remove("x");
  a.merge(b);
  assert.equal(a.has("x"), false);
  assert.deepEqual(a.values(), []);
});

test("property: replicas converge under random ops and merge orders", () => {
  for (let trial = 0; trial < 60; trial++) {
    const rand = rng(1000 + trial);
    const replicas = [new OrSet<number>("a"), new OrSet<number>("b"), new OrSet<number>("c")];
    for (let step = 0; step < 120; step++) {
      const r = replicas[Math.floor(rand() * 3)];
      const v = Math.floor(rand() * 6);
      if (rand() < 0.6) r.add(v);
      else r.remove(v);
      if (rand() < 0.3) {
        // random one-way gossip, possibly duplicated
        const from = replicas[Math.floor(rand() * 3)];
        const to = replicas[Math.floor(rand() * 3)];
        to.merge(from.clone());
        to.merge(from.clone()); // idempotence under duplicate delivery
      }
    }
    // Full exchange in different orders must converge identically.
    const snapshots = replicas.map((r) => r.clone());
    for (const r of replicas) for (const s of snapshots) r.merge(s.clone());
    const sorted = replicas.map((r) => r.values().sort((x, y) => x - y));
    assert.deepEqual(sorted[0], sorted[1], `trial ${trial}`);
    assert.deepEqual(sorted[1], sorted[2], `trial ${trial}`);
  }
});

test("property: LWW merge is commutative and idempotent", () => {
  const rand = rng(42);
  for (let i = 0; i < 200; i++) {
    const mk = (id: string) => {
      const r = new LwwRegister(id, 0);
      r.set(Math.floor(rand() * 100), Math.floor(rand() * 5));
      return r;
    };
    const a = mk("a");
    const b = mk("b");
    const ab = a.clone();
    ab.merge(b.clone());
    ab.merge(b.clone());
    const ba = b.clone();
    ba.merge(a.clone());
    assert.equal(ab.get(), ba.get());
  }
});
