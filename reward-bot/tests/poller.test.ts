import assert from "node:assert/strict";
import {setTimeout as delay} from "node:timers/promises";
import {test} from "node:test";

import {
  DEFAULT_HOLDER_POLL_INTERVAL_MS,
  HolderIndexer,
  HolderScanLoop,
  MemoryStateStore,
  NonOverlappingPoller,
  ZERO_ADDRESS,
} from "../src/index.ts";
import {FakeChainReader, TOKEN, address, hash, indexerConfig, transfer} from "./helpers.ts";

test("default holder polling cadence is three seconds", () => {
  assert.equal(DEFAULT_HOLDER_POLL_INTERVAL_MS, 3_000);
});

test("a slow scan never overlaps the next poll", async () => {
  const poller = new NonOverlappingPoller(2);
  const controller = new AbortController();
  let active = 0;
  let maximumActive = 0;
  let calls = 0;
  const starts: number[] = [];
  await poller.run(async () => {
    calls += 1;
    active += 1;
    maximumActive = Math.max(maximumActive, active);
    starts.push(Date.now());
    await delay(15);
    active -= 1;
    if (calls === 3) controller.abort();
  }, controller.signal);
  assert.equal(calls, 3);
  assert.equal(maximumActive, 1);
  assert(starts[1]! - starts[0]! >= 15);
  assert(starts[2]! - starts[1]! >= 15);
});

test("one poller instance cannot be started twice", async () => {
  const poller = new NonOverlappingPoller(2);
  const controller = new AbortController();
  const first = poller.run(async () => {
    await delay(10);
    controller.abort();
  }, controller.signal);
  await assert.rejects(poller.run(async () => undefined, controller.signal), /already running/);
  await first;
});

test("the holder scan loop wires repeated non-overlapping indexer syncs", async () => {
  const chain = new FakeChainReader(4n);
  chain.logs = [transfer({
    token: TOKEN,
    blockNumber: 1n,
    blockHash: hash(1),
    transactionIndex: 0n,
    from: ZERO_ADDRESS,
    to: address(1),
    amount: 10n,
  })];
  const indexer = new HolderIndexer(indexerConfig({confirmationDepth: 1n}), chain, new MemoryStateStore());
  const loop = new HolderScanLoop(indexer, 2);
  const controller = new AbortController();
  const statuses: string[] = [];
  await loop.run(controller.signal, (result) => {
    statuses.push(result.status);
    if (statuses.length === 2) controller.abort();
  });
  assert.deepEqual(statuses, ["initialized", "unchanged"]);
});

test("transient 429 failures use bounded backoff and scanning continues after retry exhaustion", async () => {
  const poller = new NonOverlappingPoller({
    intervalMs: 1,
    maxRetries: 2,
    initialBackoffMs: 1,
    maximumBackoffMs: 2,
  });
  const controller = new AbortController();
  let calls = 0;
  let active = 0;
  let maximumActive = 0;
  const errors: {attempt: number; willRetry: boolean}[] = [];
  await poller.run(async () => {
    calls += 1;
    active += 1;
    maximumActive = Math.max(maximumActive, active);
    await delay(1);
    active -= 1;
    if (calls <= 3) throw new Error("HTTP 429 rate limit");
    controller.abort();
  }, controller.signal, (_error, context) => {
    errors.push(context);
  });
  assert.equal(calls, 4);
  assert.equal(maximumActive, 1);
  assert.deepEqual(errors, [
    {attempt: 1, willRetry: true},
    {attempt: 2, willRetry: true},
    {attempt: 3, willRetry: false},
  ]);
});

test("non-transient errors are not hot-retried", async () => {
  const poller = new NonOverlappingPoller({intervalMs: 1, maxRetries: 3, initialBackoffMs: 1});
  const controller = new AbortController();
  let calls = 0;
  await poller.run(async () => {
    calls += 1;
    throw new Error("deterministic supply mismatch");
  }, controller.signal, (_error, context) => {
    assert.deepEqual(context, {attempt: 1, willRetry: false});
    controller.abort();
  });
  assert.equal(calls, 1);
});
