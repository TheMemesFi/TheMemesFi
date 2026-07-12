import assert from "node:assert/strict";
import {test} from "node:test";

import {
  abortCycleReservationBeforePurchase,
  assertFundingAnchor,
  closeCycleReservation,
  createFundingLedger,
  evaluateCycleGasGate,
  observeFundingBalance,
  reserveCycleFunding,
} from "../src/funding-ledger.ts";
import {address, hash} from "./helpers.ts";

const WETH = address(91_000);
const OPERATOR = address(91_001);
const TOKENS = Array.from({length: 10}, (_, index) => address(92_000 + index));

test("funding is only a positive finalized operator WETH balance delta", () => {
  const initial = createFundingLedger({
    chainId: 4663n,
    fundingToken: WETH,
    operator: OPERATOR,
    baseline: {blockNumber: 100n, blockHash: hash(100), balance: 1_000n},
    carriedIn: 1_000n,
  });
  const funded = observeFundingBalance(initial, {blockNumber: 101n, blockHash: hash(101), balance: 1_125n});
  assert.equal(funded.confirmedReceived, 125n);
  assert.equal(funded.availableWeth, 1_125n);
  assert.throws(
    () => observeFundingBalance(funded, {blockNumber: 102n, blockHash: hash(102), balance: 1_124n}),
    /unexplained WETH debit/,
  );
});

test("a cycle starts only above threshold, reserves ten equal capped legs, and accounts exact debits", () => {
  const initial = createFundingLedger({
    chainId: 4663n,
    fundingToken: WETH,
    operator: OPERATOR,
    baseline: {blockNumber: 100n, blockHash: hash(100), balance: 1_003n},
    carriedIn: 1_003n,
  });
  const reserved = reserveCycleFunding(initial, {
    cycleId: 7n,
    tokens: [...TOKENS].reverse(),
    minCycleWeth: 500n,
    maxCycleWeth: 900n,
    maxPerLegWeth: 80n,
  });
  assert.equal(reserved.reservation.perLegInput, 80n);
  assert.equal(reserved.reservation.totalReserved, 800n);
  assert.equal(reserved.state.availableWeth, 203n);
  assert.deepEqual(reserved.reservation.tokens, [...TOKENS].sort());

  const afterFirstBuy = observeFundingBalance(
    reserved.state,
    {blockNumber: 101n, blockHash: hash(101), balance: 923n},
    {kind: "purchase", cycleId: 7n, token: TOKENS[0]!, amount: 80n},
  );
  assert.equal(afterFirstBuy.confirmedPurchaseInputs, 80n);
  assert.equal(afterFirstBuy.availableWeth, 203n);
  assert.equal(afterFirstBuy.reservations[0]!.remainingReserved, 720n);

  const withConcurrentFunding = observeFundingBalance(
    afterFirstBuy,
    {blockNumber: 102n, blockHash: hash(102), balance: 848n},
    {kind: "purchase", cycleId: 7n, token: TOKENS[1]!, amount: 80n},
  );
  assert.equal(withConcurrentFunding.confirmedReceived, 5n);
  assert.equal(withConcurrentFunding.availableWeth, 208n);
  assert.equal(withConcurrentFunding.reservations[0]!.remainingReserved, 640n);
});

test("threshold, duplicate purchase, wrong debit and reorg anchor fail closed", () => {
  const initial = createFundingLedger({
    chainId: 4663n,
    fundingToken: WETH,
    operator: OPERATOR,
    baseline: {blockNumber: 100n, blockHash: hash(100), balance: 99n},
    carriedIn: 99n,
  });
  assert.throws(() => reserveCycleFunding(initial, {
    cycleId: 1n, tokens: TOKENS, minCycleWeth: 100n, maxCycleWeth: 1_000n, maxPerLegWeth: 100n,
  }), /below the cycle minimum/);
  assert.throws(() => assertFundingAnchor(initial, hash(100, 1)), /reorg/);

  const enough = observeFundingBalance(initial, {blockNumber: 101n, blockHash: hash(101), balance: 1_099n});
  const reserved = reserveCycleFunding(enough, {
    cycleId: 1n, tokens: TOKENS, minCycleWeth: 100n, maxCycleWeth: 1_000n, maxPerLegWeth: 100n,
  }).state;
  assert.throws(() => observeFundingBalance(
    reserved,
    {blockNumber: 102n, blockHash: hash(102), balance: 1_000n},
    {kind: "purchase", cycleId: 1n, token: TOKENS[0]!, amount: 99n},
  ), /must equal the reserved per-leg input/);
  const bought = observeFundingBalance(
    reserved,
    {blockNumber: 102n, blockHash: hash(102), balance: 999n},
    {kind: "purchase", cycleId: 1n, token: TOKENS[0]!, amount: 100n},
  );
  assert.throws(() => observeFundingBalance(
    bought,
    {blockNumber: 103n, blockHash: hash(103), balance: 899n},
    {kind: "purchase", cycleId: 1n, token: TOKENS[0]!, amount: 100n},
  ), /already confirmed/);
});

test("completed reservations close boundedly while only untouched reservations may abort", () => {
  const initial = createFundingLedger({
    chainId: 4663n, fundingToken: WETH, operator: OPERATOR,
    baseline: {blockNumber: 1n, blockHash: hash(1), balance: 2_000n}, carriedIn: 2_000n,
  });
  const first = reserveCycleFunding(initial, {
    cycleId: 1n, tokens: TOKENS, minCycleWeth: 100n, maxCycleWeth: 1_000n, maxPerLegWeth: 100n,
  }).state;
  assert.throws(() => reserveCycleFunding(first, {
    cycleId: 2n, tokens: TOKENS, minCycleWeth: 100n, maxCycleWeth: 1_000n, maxPerLegWeth: 100n,
  }), /only one active cycle/);
  const aborted = abortCycleReservationBeforePurchase(first, 1n);
  assert.equal(aborted.availableWeth, 2_000n);
  assert.equal(aborted.reservations.length, 0);
  assert.equal(aborted.lastClosedCycleId, 1n);

  let active = reserveCycleFunding(aborted, {
    cycleId: 2n, tokens: TOKENS, minCycleWeth: 100n, maxCycleWeth: 1_000n, maxPerLegWeth: 100n,
  }).state;
  for (let index = 0; index < 10; index += 1) {
    active = observeFundingBalance(
      active,
      {blockNumber: BigInt(2 + index), blockHash: hash(2 + index), balance: 2_000n - BigInt(index + 1) * 100n},
      {kind: "purchase", cycleId: 2n, token: TOKENS[index]!, amount: 100n},
    );
    if (index === 0) assert.throws(() => abortCycleReservationBeforePurchase(active, 2n), /partial cycle/);
  }
  const closed = closeCycleReservation(active, 2n);
  assert.equal(closed.reservations.length, 0);
  assert.equal(closed.lastClosedCycleId, 2n);
  assert.throws(() => reserveCycleFunding(closed, {
    cycleId: 2n, tokens: TOKENS, minCycleWeth: 100n, maxCycleWeth: 1_000n, maxPerLegWeth: 100n,
  }), /advance/);
});

test("700-holder gas economics wait on insufficient reserve or more than 20 percent cost", () => {
  const pass = evaluateCycleGasGate({
    cycleWeth: 10_000n,
    nativeGasBalance: 1_000n,
    nonzeroPayoutCounts: Array(10).fill(700),
    policy: {
      approvalGasLimit: 1n,
      buyGasLimits: Array(10).fill(1n),
      payoutBatchGasLimit: 1n,
      maxFeePerGas: 1n,
      safetyBps: 12_000,
      maxCycleCostBps: 2_000,
    },
  });
  assert.equal(pass.batchCount, 220);
  assert.equal(pass.requiredNativeReserve, 288n);
  assert.equal(pass.passed, true);
  const noReserve = evaluateCycleGasGate({
    cycleWeth: 10_000n, nativeGasBalance: 100n, nonzeroPayoutCounts: Array(10).fill(700),
    policy: {approvalGasLimit: 1n, buyGasLimits: Array(10).fill(1n), payoutBatchGasLimit: 1n,
      maxFeePerGas: 1n, safetyBps: 12_000, maxCycleCostBps: 2_000},
  });
  assert.equal(noReserve.passed, false);
  assert.match(noReserve.reasons.join(" "), /native gas reserve/);
  const uneconomic = evaluateCycleGasGate({
    cycleWeth: 1_000n, nativeGasBalance: 1_000n, nonzeroPayoutCounts: Array(10).fill(700),
    policy: {approvalGasLimit: 1n, buyGasLimits: Array(10).fill(1n), payoutBatchGasLimit: 1n,
      maxFeePerGas: 1n, safetyBps: 12_000, maxCycleCostBps: 2_000},
  });
  assert.equal(uneconomic.passed, false);
  assert.match(uneconomic.reasons.join(" "), /2000 bps/);
});
