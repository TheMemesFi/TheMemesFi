import assert from "node:assert/strict";
import {test} from "node:test";

import {HolderIndexer, MemoryStateStore, ZERO_ADDRESS} from "../src/index.ts";
import type {RawTransferLog} from "../src/index.ts";
import {FakeChainReader, TOKEN, address, hash, indexerConfig, transfer} from "./helpers.ts";

function balanceEntries(state: NonNullable<Awaited<ReturnType<HolderIndexer["syncOnce"]>>["state"]>) {
  return [...state.balances.entries()].sort(([left], [right]) => left.localeCompare(right));
}

test("initial replay, finalized increments, restart, and full replay converge exactly", async () => {
  const alice = address(1);
  const bob = address(2);
  const carol = address(3);
  const chain = new FakeChainReader(7n);
  chain.logs = [
    transfer({token: TOKEN, blockNumber: 1n, blockHash: hash(1), transactionIndex: 0n, from: ZERO_ADDRESS, to: alice, amount: 1_000n}),
    transfer({token: TOKEN, blockNumber: 3n, blockHash: hash(3), transactionIndex: 0n, from: alice, to: bob, amount: 200n}),
    transfer({token: TOKEN, blockNumber: 5n, blockHash: hash(5), transactionIndex: 0n, from: bob, to: carol, amount: 50n}),
  ];
  const store = new MemoryStateStore();
  const indexer = new HolderIndexer(indexerConfig(), chain, store);

  const initial = await indexer.syncOnce();
  assert.equal(initial.status, "initialized");
  assert.equal(initial.state?.cursor.number, 5n);
  assert.deepEqual(balanceEntries(initial.state!), [[alice, 800n], [bob, 150n], [carol, 50n]]);

  chain.logs.push(
    transfer({token: TOKEN, blockNumber: 6n, blockHash: hash(6), transactionIndex: 0n, from: alice, to: bob, amount: 100n}),
    transfer({token: TOKEN, blockNumber: 7n, blockHash: hash(7), transactionIndex: 0n, from: carol, to: ZERO_ADDRESS, amount: 10n}),
  );
  chain.head = 9n;
  const incremental = await indexer.syncOnce();
  assert.equal(incremental.status, "advanced");
  assert.equal(incremental.fromBlock, 6n);
  assert.equal(incremental.state?.cursor.number, 7n);

  const freshStore = new MemoryStateStore();
  const freshIndexer = new HolderIndexer(indexerConfig(), chain, freshStore);
  await freshIndexer.syncOnce();
  const fresh = await freshIndexer.syncOnce();
  assert.deepEqual(balanceEntries(incremental.state!), balanceEntries(fresh.state!));
  assert.equal(incremental.state?.trackedSupply, fresh.state?.trackedSupply);
  assert.deepEqual(incremental.state?.cursor, fresh.state?.cursor);

  const requestCount = chain.logRequests.length;
  const restarted = await new HolderIndexer(indexerConfig(), chain, store).syncOnce();
  assert.equal(restarted.status, "unchanged");
  assert.equal(restarted.logRequestCount, 0);
  assert.equal(chain.logRequests.length, requestCount);
});

test("only finalized blocks are processed", async () => {
  const alice = address(1);
  const bob = address(2);
  const chain = new FakeChainReader(10n);
  chain.logs = [
    transfer({token: TOKEN, blockNumber: 1n, blockHash: hash(1), transactionIndex: 0n, from: ZERO_ADDRESS, to: alice, amount: 100n}),
    transfer({token: TOKEN, blockNumber: 8n, blockHash: hash(8), transactionIndex: 0n, from: alice, to: bob, amount: 20n}),
  ];
  const indexer = new HolderIndexer(
    indexerConfig({confirmationDepth: 3n, maxBlockRange: 10n}),
    chain,
    new MemoryStateStore(),
  );
  const first = await indexer.syncOnce();
  assert.equal(first.state?.cursor.number, 7n);
  assert.equal(first.state?.balances.get(bob), undefined);
  chain.head = 11n;
  const second = await indexer.syncOnce();
  assert.equal(second.state?.cursor.number, 8n);
  assert.equal(second.state?.balances.get(bob), 20n);
});

test("cursor hash drift triggers a clean creation-block rebuild", async () => {
  const alice = address(1);
  const bob = address(2);
  const carol = address(3);
  const chain = new FakeChainReader(7n);
  chain.logs = [
    transfer({token: TOKEN, blockNumber: 1n, blockHash: hash(1), transactionIndex: 0n, from: ZERO_ADDRESS, to: alice, amount: 1_000n}),
    transfer({token: TOKEN, blockNumber: 5n, blockHash: hash(5), transactionIndex: 0n, from: alice, to: bob, amount: 100n}),
  ];
  const store = new MemoryStateStore();
  const indexer = new HolderIndexer(indexerConfig(), chain, store);
  const before = await indexer.syncOnce();
  assert.equal(before.state?.balances.get(bob), 100n);

  chain.blocks.set(5n, hash(5, 1));
  chain.logs = [
    chain.logs[0]!,
    transfer({token: TOKEN, blockNumber: 5n, blockHash: hash(5, 1), transactionIndex: 0n, from: alice, to: carol, amount: 300n}),
  ];
  const after = await indexer.syncOnce();
  assert.equal(after.status, "rebuilt-after-reorg");
  assert.equal(after.fromBlock, 1n);
  assert.equal(after.state?.balances.get(bob), undefined);
  assert.equal(after.state?.balances.get(carol), 300n);
  assert.equal(after.state?.cursor.hash, hash(5, 1));
});

test("a failed reorg rebuild never replaces the previous atomic state", async () => {
  const alice = address(1);
  const chain = new FakeChainReader(7n);
  chain.logs = [
    transfer({token: TOKEN, blockNumber: 1n, blockHash: hash(1), transactionIndex: 0n, from: ZERO_ADDRESS, to: alice, amount: 100n}),
  ];
  const store = new MemoryStateStore();
  const indexer = new HolderIndexer(indexerConfig(), chain, store);
  const before = await indexer.syncOnce();
  chain.blocks.set(5n, hash(5, 8));
  chain.totalSupplyOverride = 999n;
  await assert.rejects(indexer.syncOnce(), /does not reconcile/);
  const persisted = await store.load();
  assert.deepEqual(persisted?.cursor, before.state?.cursor);
  assert.deepEqual(balanceEntries(persisted!), balanceEntries(before.state!));
});

test("bounded adaptive log ranges split only range-size failures", async () => {
  const alice = address(1);
  const chain = new FakeChainReader(21n);
  chain.logs = [
    transfer({token: TOKEN, blockNumber: 1n, blockHash: hash(1), transactionIndex: 0n, from: ZERO_ADDRESS, to: alice, amount: 100n}),
  ];
  chain.maximumLogSpan = 3n;
  const result = await new HolderIndexer(
    indexerConfig({confirmationDepth: 1n, maxBlockRange: 20n, maxLogRequestsPerSync: 32}),
    chain,
    new MemoryStateStore(),
  ).syncOnce();
  assert.equal(result.state?.cursor.number, 20n);
  assert(result.logRequestCount > 1);
  assert(result.logRequestCount <= 32);

  const failing = new FakeChainReader(4n);
  failing.getLogsError = new Error("HTTP 429 rate limit");
  await assert.rejects(
    new HolderIndexer(indexerConfig({confirmationDepth: 1n}), failing, new MemoryStateStore()).syncOnce(),
    /rate limit/,
  );
  assert.equal(failing.logRequests.length, 1);
});

test("long initial history advances in atomically persisted bounded steps", async () => {
  const alice = address(1);
  const chain = new FakeChainReader(22n);
  chain.logs = [
    transfer({token: TOKEN, blockNumber: 1n, blockHash: hash(1), transactionIndex: 0n, from: ZERO_ADDRESS, to: alice, amount: 100n}),
  ];
  const store = new MemoryStateStore();
  const config = indexerConfig({confirmationDepth: 2n, maxBlockRange: 5n, maxLogRequestsPerSync: 1});
  const cursors: bigint[] = [];
  for (let run = 0; run < 4; run += 1) {
    const result = await new HolderIndexer(config, chain, store).syncOnce();
    cursors.push(result.state!.cursor.number);
    assert.equal(result.logRequestCount, 1);
    assert.equal(result.state?.snapshotReady, run === 3);
  }
  assert.deepEqual(cursors, [5n, 10n, 15n, 20n]);
  assert.equal((await store.load())?.balances.get(alice), 100n);
});

test("the per-sync raw Transfer-log cap fails closed before persistence", async () => {
  const chain = new FakeChainReader(3n);
  chain.logs = Array.from({length: 3}, (_, index) => transfer({
    token: TOKEN,
    blockNumber: 1n,
    blockHash: hash(1),
    transactionIndex: BigInt(index),
    from: ZERO_ADDRESS,
    to: address(index + 1),
    amount: 1n,
  }));
  const store = new MemoryStateStore();
  await assert.rejects(
    new HolderIndexer(indexerConfig({confirmationDepth: 1n, maxLogsPerSync: 2}), chain, store).syncOnce(),
    /Transfer-log cap 2 exceeded/,
  );
  assert.equal(await store.load(), null);
});

test("zero-value spam neither creates holders nor changes supply", async () => {
  const alice = address(1);
  const spam = address(2);
  const chain = new FakeChainReader(4n);
  chain.logs = [
    transfer({token: TOKEN, blockNumber: 1n, blockHash: hash(1), transactionIndex: 0n, from: ZERO_ADDRESS, to: alice, amount: 100n}),
    transfer({token: TOKEN, blockNumber: 2n, blockHash: hash(2), transactionIndex: 0n, from: spam, to: address(3), amount: 0n}),
  ];
  const result = await new HolderIndexer(indexerConfig({confirmationDepth: 1n}), chain, new MemoryStateStore()).syncOnce();
  assert.deepEqual(balanceEntries(result.state!), [[alice, 100n]]);
  assert.equal(result.state?.trackedSupply, 100n);
});

test("provider log order is normalized before balance application", async () => {
  const alice = address(1);
  const bob = address(2);
  const chain = new FakeChainReader(4n);
  chain.logs = [
    transfer({token: TOKEN, blockNumber: 1n, blockHash: hash(1), transactionIndex: 0n, from: ZERO_ADDRESS, to: alice, amount: 100n}),
    transfer({token: TOKEN, blockNumber: 2n, blockHash: hash(2), transactionIndex: 0n, from: alice, to: bob, amount: 25n}),
  ];
  chain.transformLogs = (logs) => [...logs].reverse();
  const result = await new HolderIndexer(indexerConfig({confirmationDepth: 1n}), chain, new MemoryStateStore()).syncOnce();
  assert.deepEqual(balanceEntries(result.state!), [[alice, 75n], [bob, 25n]]);
});

test("malformed and conflicting Transfer logs fail closed while exact duplicates dedupe", async (t) => {
  const alice = address(1);
  const base = transfer({
    token: TOKEN,
    blockNumber: 1n,
    blockHash: hash(1),
    transactionIndex: 0n,
    from: ZERO_ADDRESS,
    to: alice,
    amount: 100n,
  });
  const cases: {name: string; mutate: (log: RawTransferLog) => RawTransferLog; pattern: RegExp}[] = [
    {name: "removed", mutate: (log) => ({...log, removed: true}), pattern: /removed=false/},
    {name: "wrong token", mutate: (log) => ({...log, address: address(404)}), pattern: /wrong token/},
    {name: "topic count", mutate: (log) => ({...log, topics: ["0x00"]}), pattern: /three topics/},
    {name: "short data", mutate: (log) => ({...log, data: "0x01"}), pattern: /ABI word/},
    {name: "unpadded address", mutate: (log) => {
      const topics = [...(log.topics as readonly unknown[])];
      topics[1] = `0x${"1".repeat(64)}`;
      return {...log, topics};
    }, pattern: /padded address/},
  ];
  for (const scenario of cases) {
    await t.test(scenario.name, async () => {
      const chain = new FakeChainReader(3n);
      chain.logs = [base];
      chain.transformLogs = () => [scenario.mutate(base)];
      await assert.rejects(
        new HolderIndexer(indexerConfig({confirmationDepth: 1n}), chain, new MemoryStateStore()).syncOnce(),
        scenario.pattern,
      );
    });
  }

  await t.test("exact duplicate", async () => {
    const chain = new FakeChainReader(3n);
    chain.logs = [base];
    chain.transformLogs = (logs) => [logs[0]!, logs[0]!];
    const result = await new HolderIndexer(indexerConfig({confirmationDepth: 1n}), chain, new MemoryStateStore()).syncOnce();
    assert.equal(result.state?.trackedSupply, 100n);
  });

  await t.test("conflicting duplicate", async () => {
    const chain = new FakeChainReader(3n);
    chain.logs = [base];
    chain.transformLogs = (logs) => [logs[0]!, {...logs[0]!, data: `0x${"0".repeat(63)}1`}];
    await assert.rejects(
      new HolderIndexer(indexerConfig({confirmationDepth: 1n}), chain, new MemoryStateStore()).syncOnce(),
      /conflicting duplicate Transfer log/,
    );
  });
});

test("every intermediate Transfer-log block hash is checked against the canonical chain", async () => {
  const alice = address(1);
  const chain = new FakeChainReader(4n);
  chain.logs = [transfer({
    token: TOKEN,
    blockNumber: 1n,
    blockHash: hash(1, 55),
    transactionIndex: 0n,
    from: ZERO_ADDRESS,
    to: alice,
    amount: 100n,
  })];
  await assert.rejects(
    new HolderIndexer(indexerConfig({confirmationDepth: 1n}), chain, new MemoryStateStore()).syncOnce(),
    /not canonical/,
  );
});

test("onchain total supply must reconcile with the complete Transfer ledger", async () => {
  const alice = address(1);
  const chain = new FakeChainReader(3n);
  chain.logs = [
    transfer({token: TOKEN, blockNumber: 1n, blockHash: hash(1), transactionIndex: 0n, from: ZERO_ADDRESS, to: alice, amount: 100n}),
  ];
  chain.totalSupplyOverride = 101n;
  const store = new MemoryStateStore();
  await assert.rejects(
    new HolderIndexer(indexerConfig({confirmationDepth: 1n}), chain, store).syncOnce(),
    /totalSupply 101 does not reconcile/,
  );
  assert.equal(await store.load(), null);
});

test("a full replay supports more than one thousand holders", async () => {
  const chain = new FakeChainReader(3n);
  chain.logs = Array.from({length: 1_201}, (_, index) => transfer({
    token: TOKEN,
    blockNumber: 1n,
    blockHash: hash(1),
    transactionIndex: BigInt(index),
    from: ZERO_ADDRESS,
    to: address(index + 1),
    amount: 1n,
  }));
  const result = await new HolderIndexer(
    indexerConfig({confirmationDepth: 1n, maxBlockRange: 10n}),
    chain,
    new MemoryStateStore(),
  ).syncOnce();
  assert.equal(result.state?.balances.size, 1_201);
  assert.equal(result.state?.trackedSupply, 1_201n);
});
