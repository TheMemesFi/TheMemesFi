import assert from "node:assert/strict";
import {mkdtemp, stat} from "node:fs/promises";
import {tmpdir} from "node:os";
import {join} from "node:path";
import {test} from "node:test";

import {
  assertFrozenSnapshot,
  AtomicRewardCycleStateStore,
  assertRewardInventory,
  createRewardCycle,
  finalizeRewardPayout,
  nextCycleCarry,
  planRewardPayout,
  refreshPurchaseForExecution,
  recordPurchaseFinalization,
} from "../src/reward-runner.ts";
import {evaluateCycleGasGate} from "../src/funding-ledger.ts";
import {freezeHolderSnapshotUnchecked} from "../src/snapshot.ts";
import type {HolderState} from "../src/types.ts";
import {TOKEN, address, hash} from "./helpers.ts";

const REWARDS = Array.from({length: 10}, (_, index) => address(80_000 + index));

function snapshot(holderCount = 700) {
  const balances = new Map(Array.from({length: holderCount}, (_, index) => [address(index + 1), 1n] as const));
  const state: HolderState = {
    version: 1,
    chainId: 4663n,
    token: TOKEN,
    creationBlock: 1n,
    cursor: {number: 600n, hash: hash(600)},
    trackedSupply: BigInt(holderCount),
    balances,
  };
  return freezeHolderSnapshotUnchecked("cycle-77", state, []);
}

function purchasePlan() {
  return {
    perLegInput: 1_000n,
    requests: REWARDS.map((token, index) => ({
      sequence: index,
      slot: index,
      token,
      amountIn: 1_000n,
      nonce: BigInt(20 + index),
      kind: index === 0
        ? "v2-swap-exact-tokens-for-tokens"
        : index === 9
          ? "v4-exact-input-single"
          : "v3-exact-input-single",
      to: address(70_000 + index),
      value: index === 9 ? 100n : 0n,
      data: "0x1234" as const,
      quoteBlockHash: hash(590),
      deadline: 1_800_000_000n,
    })),
  };
}

function gasGate(holderCount = 700) {
  return evaluateCycleGasGate({
    cycleWeth: 10_000n,
    nativeGasBalance: 1_000n,
    nonzeroPayoutCounts: Array(10).fill(holderCount),
    policy: {
      approvalGasLimit: 1n, buyGasLimits: Array(10).fill(1n), payoutBatchGasLimit: 1n,
      maxFeePerGas: 1n, safetyBps: 12_000, maxCycleCostBps: 2_000,
    },
  });
}

function zeroCarry() {
  return REWARDS.map((token) => ({token, amount: 0n}));
}

function refresh(cycle: ReturnType<typeof createRewardCycle>, index: number) {
  return refreshPurchaseForExecution(cycle, {
    request: purchasePlan().requests[index]!,
    refreshedAtBlock: 600n + BigInt(index),
    refreshedAtBlockHash: hash(600 + index),
    canonicalBlockHash: hash(600 + index),
    simulationSucceeded: true,
  });
}

test("one frozen snapshot and exactly ten actual purchase deltas gate payout planning", () => {
  const frozen = snapshot();
  let cycle = createRewardCycle({
    cycleId: 77n,
    snapshot: frozen,
    purchasePlan: purchasePlan(),
    payoutContract: address(99_001),
    operator: address(99_002),
    carriedDust: REWARDS.map((token, index) => ({token, amount: index === 0 ? 50n : 0n})),
    gasGate: gasGate(),
  });
  assert.equal(cycle.status, "buying");
  cycle = refresh(cycle, 0);
  cycle = recordPurchaseFinalization(cycle, {
    token: REWARDS[0]!,
    transactionHash: hash(1_000),
    receiptBlockNumber: 601n,
    receiptBlockHash: hash(601),
    canonicalBlockHash: hash(601),
    balanceBefore: 50n,
    balanceAfter: 1_050n,
  });
  assert.throws(() => planRewardPayout(cycle), /all ten purchases/);
  assert.throws(() => assertRewardInventory(cycle, REWARDS[0]!, 1_049n), /unexplained reward-token balance/);
  assert.doesNotThrow(() => assertRewardInventory(cycle, REWARDS[0]!, 1_050n));

  for (let index = 1; index < 10; index += 1) {
    cycle = refresh(cycle, index);
    cycle = recordPurchaseFinalization(cycle, {
      token: REWARDS[index]!,
      transactionHash: hash(1_000 + index),
      receiptBlockNumber: 601n + BigInt(index),
      receiptBlockHash: hash(601 + index),
      canonicalBlockHash: hash(601 + index),
      balanceBefore: 0n,
      balanceAfter: 1_000n + BigInt(index),
    });
  }
  assert.equal(cycle.status, "purchased");
  const planned = planRewardPayout(cycle);
  assert.equal(planned.status, "payout-planned");
  assert.equal(planned.payoutPlan!.tokens.length, 10);
  assert.equal(planned.payoutPlan!.totalBatchCount, 220);
  assert.equal(planned.payoutPlan!.tokens[0]!.batches[0]!.recipients.length, 32);
});

test("full open-cycle state survives every crash phase in a private content-addressed file", async () => {
  const directory = await mkdtemp(join(tmpdir(), "metf-cycle-state-"));
  const store = new AtomicRewardCycleStateStore(join(directory, "cycle-77.json"));
  let state = createRewardCycle({
    cycleId: 77n, snapshot: snapshot(3), purchasePlan: purchasePlan(),
    payoutContract: address(99_001), operator: address(99_002), carriedDust: zeroCarry(), gasGate: gasGate(3),
  });
  const hashes = new Set<string>();
  hashes.add(await store.save(state));
  assert.equal((await stat(join(directory, "cycle-77.json"))).mode & 0o077, 0);
  assert.equal((await store.load())!.state.status, "buying");

  state = refresh(state, 0);
  state = recordPurchaseFinalization(state, {
    token: REWARDS[0]!, transactionHash: hash(4_000), receiptBlockNumber: 900n,
    receiptBlockHash: hash(900), canonicalBlockHash: hash(900), balanceBefore: 0n, balanceAfter: 5n,
  });
  hashes.add(await store.save(state));
  assert.equal((await store.load())!.state.purchases.filter((entry) => entry.status === "finalized").length, 1);

  for (let index = 1; index < 10; index += 1) {
    state = refresh(state, index);
    state = recordPurchaseFinalization(state, {
      token: REWARDS[index]!, transactionHash: hash(4_000 + index), receiptBlockNumber: 900n + BigInt(index),
      receiptBlockHash: hash(900 + index), canonicalBlockHash: hash(900 + index), balanceBefore: 0n, balanceAfter: 5n,
    });
  }
  hashes.add(await store.save(state));
  assert.equal((await store.load())!.state.status, "purchased");

  state = planRewardPayout(state);
  hashes.add(await store.save(state));
  const planned = (await store.load())!.state;
  assert.equal(planned.status, "payout-planned");
  assert.equal(planned.payoutPlan!.totalBatchCount, state.payoutPlan!.totalBatchCount);

  const completion = {
    observedBalances: state.payoutPlan!.tokens.map((entry) => ({token: entry.token, balance: entry.dust})),
    allowances: state.payoutPlan!.tokens.map((entry) => ({token: entry.token, allowance: 0n})),
    batches: state.payoutPlan!.tokens.flatMap((entry) => entry.batches.map((batch) => ({
      batchId: batch.batchId, executedOnchain: true, canonicalFinalizedJournalReceipt: true,
    }))),
  };
  state = finalizeRewardPayout(state, completion);
  hashes.add(await store.save(state));
  const complete = await store.load();
  assert.equal(complete!.state.status, "complete");
  assert.equal(complete!.state.carryOut!.length, 10);
  assert.equal(hashes.size, 5);
  assert.equal(complete!.contentHash, [...hashes][4]);
});

test("snapshot replacement, duplicate buy, zero output and receipt reorg fail closed", () => {
  const frozen = snapshot(2);
  const cycle = createRewardCycle({
    cycleId: 77n,
    snapshot: frozen,
    purchasePlan: purchasePlan(),
    payoutContract: address(99_001),
    operator: address(99_002),
    carriedDust: zeroCarry(),
    gasGate: gasGate(2),
  });
  const replacement = {...frozen, blockHash: hash(600, 1)};
  assert.throws(() => assertFrozenSnapshot(cycle, replacement), /frozen snapshot/);
  const refreshed = refresh(cycle, 0);
  assert.throws(() => recordPurchaseFinalization(refreshed, {
    token: REWARDS[0]!, transactionHash: hash(1), receiptBlockNumber: 601n,
    receiptBlockHash: hash(601), canonicalBlockHash: hash(601, 1), balanceBefore: 0n, balanceAfter: 1n,
  }), /reorg/);
  assert.throws(() => recordPurchaseFinalization(refreshed, {
    token: REWARDS[0]!, transactionHash: hash(1), receiptBlockNumber: 601n,
    receiptBlockHash: hash(601), canonicalBlockHash: hash(601), balanceBefore: 1n, balanceAfter: 1n,
  }), /positive actual balance delta/);
  const bought = recordPurchaseFinalization(refreshed, {
    token: REWARDS[0]!, transactionHash: hash(1), receiptBlockNumber: 601n,
    receiptBlockHash: hash(601), canonicalBlockHash: hash(601), balanceBefore: 0n, balanceAfter: 1n,
  });
  assert.throws(() => recordPurchaseFinalization(bought, {
    token: REWARDS[0]!, transactionHash: hash(2), receiptBlockNumber: 602n,
    receiptBlockHash: hash(602), canonicalBlockHash: hash(602), balanceBefore: 1n, balanceAfter: 2n,
  }), /already finalized/);
});

test("cycle dust is the only inventory carried into the same token after a two-cycle crash restart", async () => {
  let first = createRewardCycle({
    cycleId: 77n, snapshot: snapshot(3), purchasePlan: purchasePlan(),
    payoutContract: address(99_001), operator: address(99_002), carriedDust: zeroCarry(), gasGate: gasGate(3),
  });
  for (let index = 0; index < 10; index += 1) {
    first = refresh(first, index);
    first = recordPurchaseFinalization(first, {
      token: REWARDS[index]!, transactionHash: hash(2_000 + index), receiptBlockNumber: 700n + BigInt(index),
      receiptBlockHash: hash(700 + index), canonicalBlockHash: hash(700 + index), balanceBefore: 0n, balanceAfter: 5n,
    });
  }
  first = planRewardPayout(first);
  const dust = first.payoutPlan!.tokens.map((entry) => ({token: entry.token, balance: entry.dust}));
  const completion = {
    observedBalances: dust,
    allowances: first.payoutPlan!.tokens.map((entry) => ({token: entry.token, allowance: 0n})),
    batches: first.payoutPlan!.tokens.flatMap((entry) => entry.batches.map((batch) => ({
      batchId: batch.batchId, executedOnchain: true, canonicalFinalizedJournalReceipt: true,
    }))),
  };
  assert.throws(() => finalizeRewardPayout(first, {
    ...completion,
    batches: completion.batches.map((entry, index) => index === 0 ? {...entry, executedOnchain: false} : entry),
  }), /lacks onchain replay state/);
  assert.throws(() => finalizeRewardPayout(first, {
    ...completion,
    allowances: completion.allowances.map((entry, index) => index === 0 ? {...entry, allowance: 1n} : entry),
  }), /allowance.*not zero/);
  first = finalizeRewardPayout(first, completion);
  const directory = await mkdtemp(join(tmpdir(), "metf-two-cycle-"));
  const firstStore = new AtomicRewardCycleStateStore(join(directory, "cycle-77.json"));
  await firstStore.save(first);
  const restartedFirst = (await firstStore.load())!.state;
  const carry = nextCycleCarry(restartedFirst);
  assert(carry.every((entry) => entry.amount === 2n));

  const secondSnapshot = {...snapshot(3), cycleId: "cycle-78"};
  let second = createRewardCycle({
    cycleId: 78n, snapshot: Object.freeze(secondSnapshot), purchasePlan: purchasePlan(),
    payoutContract: address(99_001), operator: address(99_002), carriedDust: carry, gasGate: gasGate(3),
  });
  second = refresh(second, 0);
  second = recordPurchaseFinalization(second, {
    token: REWARDS[0]!, transactionHash: hash(3_000), receiptBlockNumber: 800n,
    receiptBlockHash: hash(800), canonicalBlockHash: hash(800), balanceBefore: 2n, balanceAfter: 7n,
  });
  const secondStore = new AtomicRewardCycleStateStore(join(directory, "cycle-78.json"));
  await secondStore.save(second);
  second = (await secondStore.load())!.state;
  const firstToken = second.purchases.find((entry) => entry.token === REWARDS[0])!;
  assert.equal(firstToken.status, "finalized");
  if (firstToken.status === "finalized") assert.equal(firstToken.payoutInventory, 7n);
});
