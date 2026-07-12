import assert from "node:assert/strict";
import {test} from "node:test";

import {allocateActualOutputs, reconcileAndFreezeHolderSnapshot, ZERO_ADDRESS} from "../src/index.ts";
import {freezeHolderSnapshotUnchecked} from "../src/snapshot.ts";
import type {HolderState, RewardOutput, SnapshotExclusionPolicy} from "../src/index.ts";
import {FakeChainReader, TOKEN, address, hash, transfer} from "./helpers.ts";

function stateWithHolders(count: number, excluded: string): HolderState {
  const balances = new Map(Array.from({length: count}, (_, index) => [address(index + 1), BigInt(index % 7 + 1)] as const));
  balances.set(excluded as `0x${string}`, 777n);
  let trackedSupply = 0n;
  for (const value of balances.values()) trackedSupply += value;
  return {
    version: 1,
    chainId: 4663n,
    token: TOKEN,
    creationBlock: 1n,
    cursor: {number: 123n, hash: hash(123)},
    trackedSupply,
    balances,
    snapshotReady: true,
  };
}

function outputs(): RewardOutput[] {
  return Array.from({length: 10}, (_, index) => ({
    token: address(80_000 + (9 - index)),
    actualOutput: 1_000_003n + BigInt(index),
  }));
}

function readerForState(state: HolderState): FakeChainReader {
  const reader = new FakeChainReader(state.cursor.number + 1n);
  reader.logs = [...state.balances.entries()].map(([account, balance], index) => transfer({
    token: state.token,
    blockNumber: state.creationBlock,
    blockHash: hash(state.creationBlock),
    transactionIndex: BigInt(index),
    from: ZERO_ADDRESS,
    to: account,
    amount: balance,
  }));
  return reader;
}

function productionExclusions(operator = address(70_000)): SnapshotExclusionPolicy {
  return {
    operator,
    payout: address(70_001),
    burnAddresses: [address(0xdead)],
    poolAddresses: [address(70_002)],
  };
}

function stable(value: unknown): string {
  return JSON.stringify(value, (_key, entry: unknown) => typeof entry === "bigint" ? entry.toString() : entry);
}

test("a frozen cycle snapshot applies exclusions and cannot drift with live state", () => {
  const excluded = address(70_000);
  const state = stateWithHolders(1_201, excluded);
  const snapshot = freezeHolderSnapshotUnchecked("cycle-0001", state, [excluded.toUpperCase().replace("0X", "0x")]);
  assert.equal(snapshot.holders.length, 1_201);
  assert.equal(snapshot.totalSupply - snapshot.eligibleSupply, 777n);
  assert(Object.isFrozen(snapshot));
  assert(Object.isFrozen(snapshot.holders));
  assert(Object.isFrozen(snapshot.holders[0]!));
  assert.throws(() => (snapshot.holders as unknown[]).push({}), TypeError);

  const originalFirst = snapshot.holders[0]!.balance;
  (state.balances as Map<`0x${string}`, bigint>).set(snapshot.holders[0]!.account, 999_999n);
  assert.equal(snapshot.holders[0]!.balance, originalFirst);
  assert.equal(snapshot.blockNumber, 123n);
  assert.equal(snapshot.blockHash, hash(123));
});

test("actual outputs are allocated deterministically across exactly ten tokens", () => {
  const excluded = address(70_000);
  const snapshot = freezeHolderSnapshotUnchecked("cycle-0002", stateWithHolders(1_101, excluded), [excluded]);
  const forward = allocateActualOutputs(snapshot, outputs());
  const reverse = allocateActualOutputs(snapshot, [...outputs()].reverse());
  assert.equal(stable(forward), stable(reverse));
  assert.equal(forward.tokens.length, 10);
  assert.equal(forward.holderCount, 1_101);
  for (const token of forward.tokens) {
    assert.equal(token.distributed + token.dust, token.actualOutput);
    assert(token.dust >= 0n);
    assert(token.payouts.length <= forward.holderCount);
    assert.deepEqual(
      [...token.payouts].map((entry) => entry.holder),
      [...token.payouts].map((entry) => entry.holder).sort(),
    );
    for (const payout of token.payouts) assert(payout.amount > 0n);
  }
});

test("floor allocation identifies dust and omits zero-value transfers", () => {
  const balances = new Map([[address(1), 1n], [address(2), 2n], [address(3), 3n]]);
  const state: HolderState = {
    version: 1,
    chainId: 4663n,
    token: TOKEN,
    creationBlock: 1n,
    cursor: {number: 5n, hash: hash(5)},
    trackedSupply: 6n,
    balances,
    snapshotReady: true,
  };
  const snapshot = freezeHolderSnapshotUnchecked("cycle-floor", state, []);
  const rewards = Array.from({length: 10}, (_, index) => ({token: address(81_000 + index), actualOutput: 5n}));
  const plan = allocateActualOutputs(snapshot, rewards);
  for (const token of plan.tokens) {
    assert.deepEqual(token.payouts.map((payout) => payout.amount), [1n, 2n]);
    assert.equal(token.distributed, 3n);
    assert.equal(token.dust, 2n);
  }
});

test("allocation rejects a non-ten, duplicate, negative, or zero-address reward set", () => {
  const snapshot = freezeHolderSnapshotUnchecked("cycle-validation", stateWithHolders(2, address(70_000)), []);
  assert.throws(() => allocateActualOutputs(snapshot, outputs().slice(0, 9)), /exactly ten/);
  const duplicate = outputs();
  duplicate[9] = duplicate[0]!;
  assert.throws(() => allocateActualOutputs(snapshot, duplicate), /duplicate reward token/);
  const negative = outputs();
  negative[0] = {...negative[0]!, actualOutput: -1n};
  assert.throws(() => allocateActualOutputs(snapshot, negative), /cannot be negative/);
  const zero = outputs();
  zero[0] = {...zero[0]!, token: address(0)};
  assert.throws(() => allocateActualOutputs(snapshot, zero), /zero address/);
});

test("production snapshot reconciliation verifies 1,000+ balances at bounded concurrency", async () => {
  const excluded = address(70_000);
  const state = stateWithHolders(1_001, excluded);
  const reader = readerForState(state);
  reader.balanceReadDelayMs = 1;
  const snapshot = await reconcileAndFreezeHolderSnapshot(
    "cycle-reconciled",
    state,
    productionExclusions(excluded),
    reader,
    7,
  );
  assert.equal(snapshot.holders.length, 1_001);
  assert(snapshot.exclusions.includes(excluded));
  assert(snapshot.exclusions.includes(address(70_001)));
  assert(snapshot.exclusions.includes(address(70_002)));
  assert(snapshot.exclusions.includes(address(0xdead)));
  assert(reader.maximumActiveBalanceReads > 1);
  assert(reader.maximumActiveBalanceReads <= 7);
  assert.equal(reader.activeBalanceReads, 0);
});

test("production snapshot reconciliation rejects any pinned balance mismatch", async () => {
  const excluded = address(70_000);
  const state = stateWithHolders(5, excluded);
  const reader = readerForState(state);
  const account = address(3);
  reader.balanceOverrides.set(account, state.balances.get(account)! + 1n);
  await assert.rejects(
    reconcileAndFreezeHolderSnapshot("cycle-mismatch", state, productionExclusions(excluded), reader, 2),
    new RegExp(`balance mismatch for ${account}`),
  );
});

test("production snapshot reconciliation rejects cursor blockhash drift", async () => {
  const excluded = address(70_000);
  const state = stateWithHolders(5, excluded);
  const reader = readerForState(state);
  reader.blockReadOverride = (blockNumber, call) => call === 2
    ? {number: blockNumber, hash: hash(blockNumber, 99)}
    : undefined;
  await assert.rejects(
    reconcileAndFreezeHolderSnapshot("cycle-reorg", state, productionExclusions(excluded), reader, 2),
    /block hash changed/,
  );
});

test("snapshot balance concurrency is hard-bounded to 1..32", async () => {
  const state = stateWithHolders(2, address(70_000));
  const reader = readerForState(state);
  await assert.rejects(
    reconcileAndFreezeHolderSnapshot("cycle-low", state, productionExclusions(), reader, 0),
    /between 1 and 32/,
  );
  await assert.rejects(
    reconcileAndFreezeHolderSnapshot("cycle-high", state, productionExclusions(), reader, 33),
    /between 1 and 32/,
  );
});

test("production snapshots require explicit operator, payout, burn, and pool exclusions", async () => {
  const state = stateWithHolders(2, address(70_000));
  const reader = readerForState(state);
  await assert.rejects(
    reconcileAndFreezeHolderSnapshot(
      "cycle-no-burn",
      state,
      {...productionExclusions(), burnAddresses: []},
      reader,
    ),
    /burn-address exclusion is required/,
  );
  await assert.rejects(
    reconcileAndFreezeHolderSnapshot(
      "cycle-no-pool",
      state,
      {...productionExclusions(), poolAddresses: []},
      reader,
    ),
    /pool-address exclusion is required/,
  );
  await assert.rejects(
    reconcileAndFreezeHolderSnapshot(
      "cycle-zero-operator",
      state,
      {...productionExclusions(), operator: address(0)},
      reader,
    ),
    /operator must be a nonzero explicit exclusion/,
  );
});

test("an incomplete bootstrap checkpoint cannot be frozen into a payout snapshot", async () => {
  const state = {...stateWithHolders(2, address(70_000)), snapshotReady: false};
  await assert.rejects(
    reconcileAndFreezeHolderSnapshot(
      "cycle-catching-up",
      state,
      productionExclusions(),
      readerForState(state),
    ),
    /still catching up/,
  );
});
