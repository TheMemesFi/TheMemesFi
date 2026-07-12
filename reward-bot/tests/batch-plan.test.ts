import assert from "node:assert/strict";
import {test} from "node:test";

import {buildDirectBatchPlan, MAX_BATCH_RECIPIENTS} from "../src/batch-plan.ts";
import {allocateActualOutputs, freezeHolderSnapshotUnchecked} from "../src/snapshot.ts";
import type {HolderState} from "../src/types.ts";
import {TOKEN, address, hash} from "./helpers.ts";

function allocationFor(holderCount: number) {
  const balances = new Map(Array.from({length: holderCount}, (_, index) => [address(index + 1), 1n] as const));
  const state: HolderState = {
    version: 1,
    chainId: 4663n,
    token: TOKEN,
    creationBlock: 1n,
    cursor: {number: 500n, hash: hash(500)},
    trackedSupply: BigInt(holderCount),
    balances,
  };
  const snapshot = freezeHolderSnapshotUnchecked("cycle-42", state, []);
  return allocateActualOutputs(snapshot, Array.from({length: 10}, (_, index) => ({
    token: address(80_000 + index),
    actualOutput: BigInt(holderCount) * 1_000n + BigInt(index),
  })));
}

test("700 holders become deterministic address-sorted batches of at most 32 per token", () => {
  const payout = address(99_001);
  const operator = address(99_002);
  const plan = buildDirectBatchPlan({cycleId: 42n, operator, payoutContract: payout, allocation: allocationFor(700)});
  assert.equal(plan.tokens.length, 10);
  assert.equal(plan.totalBatchCount, 220);
  for (const token of plan.tokens) {
    assert.equal(token.batches.length, 22);
    assert.equal(token.approvalCall.data.slice(0, 10), "0x095ea7b3");
    assert.equal(token.resetAllowanceCall.data.slice(0, 10), "0x095ea7b3");
    assert.equal(token.approvalAmount, token.batches.reduce((sum, batch) => sum + batch.totalAmount, 0n));
    for (const batch of token.batches) {
      assert(batch.recipients.length >= 1 && batch.recipients.length <= MAX_BATCH_RECIPIENTS);
      assert.equal(batch.recipients.length, batch.amounts.length);
      assert.deepEqual([...batch.recipients], [...batch.recipients].sort());
      assert.equal(batch.pushCall.to, payout);
      assert.equal(batch.pushCall.data.slice(0, 10), "0x04837eb3");
      assert.equal(batch.replay.sender, operator);
      assert.equal(batch.replay.cycleId, 42n);
    }
  }
});

test("approve and reset calldata bind only payout contract and exact amount", () => {
  const payout = address(99_001);
  const plan = buildDirectBatchPlan({
    cycleId: 42n, operator: address(99_002), payoutContract: payout, allocation: allocationFor(33),
  });
  const token = plan.tokens[0]!;
  assert.equal(token.approvalCall.to, token.token);
  assert.equal(token.approvalCall.data.slice(10, 74), payout.slice(2).padStart(64, "0"));
  assert.equal(BigInt(`0x${token.approvalCall.data.slice(74, 138)}`), token.approvalAmount);
  assert.equal(BigInt(`0x${token.resetAllowanceCall.data.slice(74, 138)}`), 0n);
  assert.equal(token.batches.length, 2);
});

test("batchId matches the DirectBatchPayout abi.encode domain vector", () => {
  const plan = buildDirectBatchPlan({
    cycleId: 42n,
    operator: address(99_002),
    payoutContract: address(99_001),
    allocation: allocationFor(2),
  });
  assert.equal(
    plan.tokens[0]!.batches[0]!.batchId,
    "0x936fc38cd25269d8b6ef9c36cb6b859eda35efece3b66783428e2742fcc0a25e",
  );
});

test("batch plan rejects a non-uint256 cycle and malformed allocation order", () => {
  const input = {operator: address(99_002), payoutContract: address(99_001), allocation: allocationFor(2)};
  assert.throws(() => buildDirectBatchPlan({...input, cycleId: -1n}), /uint256/);
  assert.throws(() => buildDirectBatchPlan({...input, cycleId: 0n}), /greater than zero/);
  const allocation = allocationFor(2);
  const first = allocation.tokens[0]!;
  const malformed = {...allocation, tokens: [{...first, payouts: [...first.payouts].reverse()}, ...allocation.tokens.slice(1)]};
  assert.throws(() => buildDirectBatchPlan({...input, cycleId: 42n, allocation: malformed}), /strictly address-sorted/);
});
