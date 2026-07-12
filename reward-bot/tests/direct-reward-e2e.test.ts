import assert from "node:assert/strict";
import {mkdtemp, readFile, rm} from "node:fs/promises";
import {tmpdir} from "node:os";
import {join} from "node:path";
import {test} from "node:test";

import {evaluateCycleGasGate} from "../src/funding-ledger.ts";
import {HolderIndexer} from "../src/holder-indexer.ts";
import {buildPurchasePlan} from "../src/purchase-plan.ts";
import {readRouteConfigFile} from "../src/route-config.ts";
import type {RouteAdmission, RouteQuoteBundle} from "../src/route-guard.ts";
import {
  AtomicRewardCycleStateStore,
  createRewardCycle,
  finalizeRewardPayout,
  nextCycleCarry,
  planRewardPayout,
  refreshPurchaseForExecution,
  recordPurchaseFinalization,
} from "../src/reward-runner.ts";
import {reconcileAndFreezeHolderSnapshot} from "../src/snapshot.ts";
import {AtomicFileStateStore} from "../src/state-store.ts";
import type {Address, HolderState, SnapshotExclusionPolicy} from "../src/types.ts";
import {ZERO_ADDRESS} from "../src/hex.ts";
import {FakeChainReader, TOKEN, address, hash, indexerConfig, transfer} from "./helpers.ts";

const CYCLE_ID = 77n;
const ELIGIBLE_HOLDER_COUNT = 700;
const OPERATOR = address(99_002);
const PAYOUT = address(99_001);
const BURN = address(0xdead);
const METF_POOL = address(99_003);

function buildHolderChain(reverseLogs: boolean): FakeChainReader {
  const chain = new FakeChainReader(4n);
  const logs = [
    ...Array.from({length: ELIGIBLE_HOLDER_COUNT}, (_, index) => transfer({
      token: TOKEN,
      blockNumber: 1n,
      blockHash: hash(1),
      transactionIndex: BigInt(index),
      from: ZERO_ADDRESS,
      to: address(index + 1),
      amount: 1n,
    })),
    ...[
      [OPERATOR, 17n],
      [PAYOUT, 19n],
      [BURN, 23n],
      [METF_POOL, 29n],
    ].map(([to, amount], index) => transfer({
      token: TOKEN,
      blockNumber: 1n,
      blockHash: hash(1),
      transactionIndex: BigInt(ELIGIBLE_HOLDER_COUNT + index),
      from: ZERO_ADDRESS,
      to: to as Address,
      amount: amount as bigint,
    })),
  ];
  chain.logs = reverseLogs ? logs.reverse() : logs;
  return chain;
}

function snapshotPolicy(): SnapshotExclusionPolicy {
  return {
    operator: OPERATOR,
    payout: PAYOUT,
    burnAddresses: [BURN],
    poolAddresses: [METF_POOL],
  };
}

function canonicalBytes(value: unknown): string {
  return JSON.stringify(value, (_key, entry: unknown) => typeof entry === "bigint" ? {$uint256: entry.toString()} : entry);
}

function quoteAdmissions(
  config: Awaited<ReturnType<typeof readRouteConfigFile>>,
  amountIn: bigint,
): readonly RouteAdmission[] {
  return config.routes.map((route) => {
    const expectedAmountOut = 700_003n + BigInt(route.slot);
    const common = {
      slot: route.slot,
      symbol: route.symbol,
      token: route.token,
      amountIn,
      baselineInput: amountIn / 10n,
      baselineAmountOut: expectedAmountOut / 10n,
      expectedAmountOut,
      amountOutMinimum: expectedAmountOut * 9_900n / 10_000n,
      impactBps: 1,
      reverseAmountOut: amountIn * 9_900n / 10_000n,
      roundTripLossBps: 100,
      maximumRoundTripLossBps: 1_000,
    } as const;
    if (route.venue === "v2") {
      return {
        ...common,
        venue: "v2" as const,
        pool: route.pool,
        token0: config.fundingToken,
        token1: route.token,
        reserve0: 1_000_000_000_000_000_000n,
        reserve1: 1_000_000_000_000_000_000n,
      };
    }
    if (route.venue === "v3") {
      const sqrtPriceX96 = 1n << 96n;
      const zeroForOne = config.fundingToken.toLowerCase() < route.token.toLowerCase();
      const boundedSqrtPriceX96 = zeroForOne ? sqrtPriceX96 - 1n : sqrtPriceX96 + 1n;
      return {
        ...common,
        venue: "v3" as const,
        pool: route.pool,
        token0: config.fundingToken,
        token1: route.token,
        liquidity: 1_000_000_000_000_000_000n,
        sqrtPriceX96,
        sqrtPriceLimitX96: boundedSqrtPriceX96,
        zeroForOne,
        sqrtPriceX96After: boundedSqrtPriceX96,
        initializedTicksCrossed: 0,
        referenceAmountOut: route.referencePool === null ? null : expectedAmountOut,
        referenceDeviationBps: route.referencePool === null ? null : 0,
      };
    }
    return {
      ...common,
      venue: "v4" as const,
      poolId: route.poolId,
      sqrtPriceX96: 1n << 96n,
      liquidity: 1_000_000_000_000_000_000n,
      lpFee: route.fee,
      gasEstimate: 500_000n,
    };
  });
}

test("offline Direct Reward v1: 700 holders -> ten typed buys -> 220 crash-safe payout batches", async () => {
  const directory = await mkdtemp(join(tmpdir(), "metf-direct-reward-e2e-"));
  const chainA = buildHolderChain(false);
  const chainB = buildHolderChain(true);
  const statePathA = join(directory, "holders-a.json");
  const statePathB = join(directory, "holders-b.json");
  const config = indexerConfig({
    confirmationDepth: 1n,
    maxBlockRange: 10n,
    maxLogRequestsPerSync: 16,
    maxLogsPerSync: 1_000,
  });

  const indexedA = await new HolderIndexer(config, chainA, new AtomicFileStateStore(statePathA)).syncOnce();
  const indexedB = await new HolderIndexer(config, chainB, new AtomicFileStateStore(statePathB)).syncOnce();
  assert.equal(indexedA.state?.snapshotReady, true);
  assert.equal(indexedB.state?.snapshotReady, true);
  assert.equal(indexedA.state?.balances.size, ELIGIBLE_HOLDER_COUNT + 4);
  assert.equal(await readFile(statePathA, "utf8"), await readFile(statePathB, "utf8"));

  const holderStateA = indexedA.state as HolderState;
  const holderStateB = indexedB.state as HolderState;
  const snapshotA = await reconcileAndFreezeHolderSnapshot(
    `cycle-${CYCLE_ID}`,
    holderStateA,
    snapshotPolicy(),
    chainA,
    16,
  );
  const snapshotB = await reconcileAndFreezeHolderSnapshot(
    `cycle-${CYCLE_ID}`,
    holderStateB,
    snapshotPolicy(),
    chainB,
    16,
  );
  assert.equal(canonicalBytes(snapshotA), canonicalBytes(snapshotB));
  assert.equal(snapshotA.holders.length, ELIGIBLE_HOLDER_COUNT);
  assert.equal(snapshotA.eligibleSupply, 700n);
  assert(snapshotA.exclusions.includes(OPERATOR));
  assert(snapshotA.exclusions.includes(PAYOUT));
  assert(snapshotA.exclusions.includes(BURN));
  assert(snapshotA.exclusions.includes(METF_POOL));

  const routes = await readRouteConfigFile(new URL("../config/routes.mainnet.json", import.meta.url));
  const cycleWeth = 10_000_000_000_000_000n;
  const perLegInput = cycleWeth / 10n;
  const quoteBlock = {number: 7_900_000n, hash: hash(7_900_000), timestamp: 1_800_000_000n};
  const quotes: RouteQuoteBundle = {
    chainId: 4663,
    quoteBlock,
    validThroughBlock: quoteBlock.number + BigInt(routes.policy.maximumQuoteAgeBlocks),
    deadline: quoteBlock.timestamp + BigInt(routes.policy.transactionDeadlineSeconds),
    amountInPerRoute: perLegInput,
    admissions: quoteAdmissions(routes, perLegInput),
  };
  const purchasePlan = buildPurchasePlan({
    config: routes,
    operator: OPERATOR,
    cycleWeth,
    baseNonce: 50n,
    currentHeadBlock: quoteBlock.number,
    currentTimestamp: quoteBlock.timestamp,
    quotes,
  });
  const swapRequests = purchasePlan.requests.filter((request) =>
    request.kind === "v2-swap-exact-tokens-for-tokens"
    || request.kind === "v3-exact-input-single"
    || request.kind === "v4-exact-input-single");
  assert.equal(swapRequests.length, 10);
  assert.deepEqual(new Set(swapRequests.map((request) => request.venue)), new Set(["v2", "v3", "v4"]));

  const gasGate = evaluateCycleGasGate({
    cycleWeth,
    nativeGasBalance: 10_000n,
    nonzeroPayoutCounts: Array(10).fill(ELIGIBLE_HOLDER_COUNT),
    policy: {
      approvalGasLimit: 1n,
      buyGasLimits: Array(10).fill(1n),
      payoutBatchGasLimit: 1n,
      maxFeePerGas: 1n,
      safetyBps: 12_000,
      maxCycleCostBps: 2_000,
    },
  });
  assert.equal(gasGate.batchCount, 220);
  assert.equal(gasGate.passed, true);

  let cycle = createRewardCycle({
    cycleId: CYCLE_ID,
    snapshot: snapshotA,
    purchasePlan,
    payoutContract: PAYOUT,
    operator: OPERATOR,
    carriedDust: routes.routes.map((route) => ({token: route.token, amount: 0n})),
    gasGate,
  });
  const cyclePath = join(directory, "cycle-77.json");
  const firstProcessStore = new AtomicRewardCycleStateStore(cyclePath);
  await firstProcessStore.save(cycle);

  for (let index = 0; index < 5; index += 1) {
    const request = swapRequests[index]!;
    const receiptBlockNumber = 7_900_100n + BigInt(index);
    cycle = refreshPurchaseForExecution(cycle, {
      request,
      refreshedAtBlock: quoteBlock.number + BigInt(index),
      refreshedAtBlockHash: hash(7_900_010 + index),
      canonicalBlockHash: hash(7_900_010 + index),
      simulationSucceeded: true,
    });
    cycle = recordPurchaseFinalization(cycle, {
      token: request.token,
      transactionHash: hash(8_000_000 + index),
      receiptBlockNumber,
      receiptBlockHash: hash(receiptBlockNumber),
      canonicalBlockHash: hash(receiptBlockNumber),
      receiptSuccess: true,
      balanceBefore: 0n,
      balanceAfter: 700_003n + BigInt(request.slot),
    });
  }
  await firstProcessStore.save(cycle);

  const restartedStore = new AtomicRewardCycleStateStore(cyclePath);
  const restarted = await restartedStore.load();
  assert(restarted !== null);
  cycle = restarted.state;
  assert.equal(cycle.status, "buying");
  assert.equal(cycle.purchases.filter((purchase) => purchase.status === "finalized").length, 5);

  for (let index = 5; index < 10; index += 1) {
    const request = swapRequests[index]!;
    const receiptBlockNumber = 7_900_100n + BigInt(index);
    cycle = refreshPurchaseForExecution(cycle, {
      request,
      refreshedAtBlock: quoteBlock.number + BigInt(index),
      refreshedAtBlockHash: hash(7_900_010 + index),
      canonicalBlockHash: hash(7_900_010 + index),
      simulationSucceeded: true,
    });
    cycle = recordPurchaseFinalization(cycle, {
      token: request.token,
      transactionHash: hash(8_000_000 + index),
      receiptBlockNumber,
      receiptBlockHash: hash(receiptBlockNumber),
      canonicalBlockHash: hash(receiptBlockNumber),
      receiptSuccess: true,
      balanceBefore: 0n,
      balanceAfter: 700_003n + BigInt(request.slot),
    });
  }
  assert.equal(cycle.status, "purchased");
  cycle = planRewardPayout(cycle);
  assert.equal(cycle.status, "payout-planned");
  assert.equal(cycle.payoutPlan?.totalBatchCount, 220);
  const payoutTransfers = cycle.payoutPlan!.tokens.reduce(
    (total, token) => total + token.batches.reduce((subtotal, batch) => subtotal + batch.recipients.length, 0),
    0,
  );
  assert.equal(payoutTransfers, 7_000);
  assert.deepEqual(
    cycle.payoutPlan!.tokens.map((token) => token.dust).sort((left, right) => Number(left - right)),
    [3n, 4n, 5n, 6n, 7n, 8n, 9n, 10n, 11n, 12n],
  );
  assert.equal(cycle.payoutPlan!.tokens.reduce((sum, token) => sum + token.dust, 0n), 75n);
  const excludedRecipients = new Set([OPERATOR, PAYOUT, BURN, METF_POOL, ZERO_ADDRESS]);
  for (const token of cycle.payoutPlan!.tokens) {
    assert.equal(token.batches.length, 22);
    assert.equal(token.batches.reduce((sum, batch) => sum + batch.recipients.length, 0), 700);
    for (const batch of token.batches) {
      assert(batch.recipients.every((recipient) => !excludedRecipients.has(recipient)));
    }
  }

  cycle = finalizeRewardPayout(cycle, {
    observedBalances: cycle.payoutPlan!.tokens.map((token) => ({token: token.token, balance: token.dust})),
    allowances: cycle.payoutPlan!.tokens.map((token) => ({token: token.token, allowance: 0n})),
    batches: cycle.payoutPlan!.tokens.flatMap((token) => token.batches.map((batch) => ({
      batchId: batch.batchId,
      executedOnchain: true,
      canonicalFinalizedJournalReceipt: true,
    }))),
  });
  assert.equal(cycle.status, "complete");
  assert.equal(nextCycleCarry(cycle).reduce((sum, entry) => sum + entry.amount, 0n), 75n);
  const finalHash = await restartedStore.save(cycle);
  const finalReload = await restartedStore.load();
  assert.equal(finalReload?.contentHash, finalHash);
  assert.equal(finalReload?.state.status, "complete");
  assert.equal(finalReload?.state.completionEvidence?.batches.length, 220);
  await rm(directory, {recursive: true, force: true});
});
