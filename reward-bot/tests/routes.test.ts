import assert from "node:assert/strict";
import {readFile} from "node:fs/promises";
import test from "node:test";

import {decodeFunctionData, getAddress, parseAbi, zeroAddress, type Hex} from "viem";

import {
  MAX_INPUT_PER_LEG_WEI,
  deriveV4PoolId,
  parseRouteConfig,
  readRouteConfigFile,
  type RouteConfig,
  type V3Route,
} from "../src/route-config.ts";
import {
  computeImpactBps,
  deriveV3SqrtPriceLimitX96,
  guardAndQuoteAllRoutes,
  guardStableRoutes,
  normalizeV3QuoteBeforeLpFee,
  type RouteBlock,
  type RouteReader,
  type V3QuoteResult,
  type V4PoolKey,
  type V4QuoteResult,
} from "../src/route-guard.ts";
import {buildPurchasePlan} from "../src/purchase-plan.ts";
import {
  guardRoutesOnceAcrossProviders,
  guardStableRoutesAcrossProviders,
} from "../src/dual-route-guard.ts";
import type {Address, Hex32} from "../src/types.ts";

const CONFIG_URL = new URL("../config/routes.mainnet.json", import.meta.url);
const CONFIG = await readRouteConfigFile(CONFIG_URL);
const OPERATOR = getAddress("0x1111111111111111111111111111111111111111") as Address;
const QUOTE_BLOCK = 8_000_000n;
const PER_LEG_INPUT = 1_000_000_000_000_000n;
const Q96 = 1n << 96n;

function blockHash(block: bigint): Hex32 {
  return `0x${block.toString(16).padStart(64, "0")}` as Hex32;
}

function sleep(milliseconds: number): Promise<void> {
  return new Promise((resolve) => setTimeout(resolve, milliseconds));
}

function sortedTokens(a: Address, b: Address): readonly [Address, Address] {
  return a.toLowerCase() < b.toLowerCase() ? [a, b] : [b, a];
}

class FakeRouteReader implements RouteReader {
  readonly config: RouteConfig;
  head = QUOTE_BLOCK;
  quoteScaleBps = 10_000n;
  degradeLargeForwardQuotes = false;
  reverseLoss = false;
  hitV3Limit = false;
  referenceDeviationBps = 0n;
  wrongFactoryPool = false;
  wrongCodeAddress: Address | null = null;
  quoteDelayMs = 0;
  autoAdvanceBlockMs = 0;
  readonly startedAt = Date.now();
  readonly codeHashes = new Map<string, Hex32>();

  constructor(config = CONFIG) {
    this.config = config;
    const infrastructure = config.pinnedInfrastructure;
    for (const item of [
      infrastructure.weth,
      infrastructure.v2Factory,
      infrastructure.v2Router,
      infrastructure.v3Factory,
      infrastructure.v3Router,
      infrastructure.v3Quoter,
      infrastructure.v4PoolManager,
      infrastructure.v4Quoter,
      infrastructure.v4StateView,
      infrastructure.v4UniversalRouter,
    ]) this.codeHashes.set(item.address.toLowerCase(), item.codeHash);
    for (const route of config.routes) {
      this.codeHashes.set(route.token.toLowerCase(), route.tokenCodeHash);
      if (route.venue === "v2" || route.venue === "v3") {
        this.codeHashes.set(route.pool.toLowerCase(), route.poolCodeHash);
      }
      if (route.venue === "v3" && route.referencePool !== null && route.referencePoolCodeHash !== null) {
        this.codeHashes.set(route.referencePool.toLowerCase(), route.referencePoolCodeHash);
      }
      if (route.venue === "v4") this.codeHashes.set(route.hooks.toLowerCase(), route.hookCodeHash);
    }
  }

  getChainId(): Promise<bigint> {
    return Promise.resolve(4663n);
  }

  getHeadBlockNumber(): Promise<bigint> {
    if (this.autoAdvanceBlockMs > 0) {
      return Promise.resolve(this.head + BigInt(Math.floor((Date.now() - this.startedAt) / this.autoAdvanceBlockMs)));
    }
    return Promise.resolve(this.head);
  }

  getBlock(blockNumber: bigint): Promise<RouteBlock | null> {
    if (blockNumber === this.config.pinnedInfrastructure.sourceBlock.number) {
      return Promise.resolve({
        number: blockNumber,
        hash: this.config.pinnedInfrastructure.sourceBlock.hash,
        timestamp: 1_000_000n,
      });
    }
    return Promise.resolve({
      number: blockNumber,
      hash: blockHash(blockNumber),
      timestamp: 2_000_000n + (blockNumber - QUOTE_BLOCK) * 2n,
    });
  }

  getCodeHash(contract: Address, _blockNumber: bigint): Promise<Hex32> {
    if (this.wrongCodeAddress !== null && contract.toLowerCase() === this.wrongCodeAddress.toLowerCase()) {
      return Promise.resolve(blockHash(0xdeadn));
    }
    const codeHash = this.codeHashes.get(contract.toLowerCase());
    if (codeHash === undefined) throw new Error(`unknown fake code address ${contract}`);
    return Promise.resolve(codeHash);
  }

  getBoundAddress(
    contract: Address,
    getter: "factory" | "WETH" | "WETH9" | "poolManager",
    _blockNumber: bigint,
  ): Promise<Address> {
    const infrastructure = this.config.pinnedInfrastructure;
    if (getter === "factory") {
      if (contract.toLowerCase() === infrastructure.v2Router.address.toLowerCase()) {
        return Promise.resolve(infrastructure.v2Factory.address);
      }
      return Promise.resolve(infrastructure.v3Factory.address);
    }
    if (getter === "WETH" || getter === "WETH9") return Promise.resolve(this.config.fundingToken);
    return Promise.resolve(infrastructure.v4PoolManager.address);
  }

  getV2Pair(_factory: Address, _tokenA: Address, _tokenB: Address, _blockNumber: bigint): Promise<Address> {
    if (this.wrongFactoryPool) return Promise.resolve(OPERATOR);
    const route = this.config.routes.find((item) => item.venue === "v2");
    if (route === undefined || route.venue !== "v2") throw new Error("missing fake v2 route");
    return Promise.resolve(route.pool);
  }

  getPoolTokens(pool: Address, _blockNumber: bigint): Promise<readonly [Address, Address]> {
    for (const route of this.config.routes) {
      if ((route.venue === "v2" || route.venue === "v3") && route.pool.toLowerCase() === pool.toLowerCase()) {
        return Promise.resolve(sortedTokens(this.config.fundingToken, route.token));
      }
      if (route.venue === "v3" && route.referencePool?.toLowerCase() === pool.toLowerCase()) {
        return Promise.resolve(sortedTokens(this.config.fundingToken, route.token));
      }
    }
    throw new Error(`unknown fake pool ${pool}`);
  }

  getV2Reserves(_pair: Address, _blockNumber: bigint): Promise<readonly [bigint, bigint]> {
    return Promise.resolve([10n ** 24n, 2n * 10n ** 24n]);
  }

  async quoteV2(
    _router: Address,
    amountIn: bigint,
    path: readonly [Address, Address],
    _account: Address,
    _blockNumber: bigint,
  ): Promise<readonly bigint[]> {
    if (this.quoteDelayMs > 0) await sleep(this.quoteDelayMs);
    const forward = path[0].toLowerCase() === this.config.fundingToken.toLowerCase();
    return [amountIn, this.quoteAmount(amountIn, forward, false)];
  }

  getV3Pool(
    _factory: Address,
    _tokenA: Address,
    tokenB: Address,
    fee: number,
    _blockNumber: bigint,
  ): Promise<Address> {
    if (this.wrongFactoryPool) return Promise.resolve(OPERATOR);
    for (const route of this.config.routes) {
      if (route.venue !== "v3" || route.token.toLowerCase() !== tokenB.toLowerCase()) continue;
      if (route.fee === fee) return Promise.resolve(route.pool);
      if (route.referenceFee === fee && route.referencePool !== null) return Promise.resolve(route.referencePool);
    }
    return Promise.resolve(zeroAddress as Address);
  }

  getV3PoolFee(pool: Address, _blockNumber: bigint): Promise<number> {
    for (const route of this.config.routes) {
      if (route.venue !== "v3") continue;
      if (route.pool.toLowerCase() === pool.toLowerCase()) return Promise.resolve(route.fee);
      if (route.referencePool?.toLowerCase() === pool.toLowerCase() && route.referenceFee !== null) {
        return Promise.resolve(route.referenceFee);
      }
    }
    throw new Error(`unknown fake v3 pool ${pool}`);
  }

  getV3Liquidity(_pool: Address, _blockNumber: bigint): Promise<bigint> {
    return Promise.resolve(10n ** 24n);
  }

  getV3Slot0(_pool: Address, _blockNumber: bigint): Promise<{readonly sqrtPriceX96: bigint; readonly unlocked: boolean}> {
    return Promise.resolve({sqrtPriceX96: Q96, unlocked: true});
  }

  async quoteV3(
    _quoter: Address,
    tokenIn: Address,
    tokenOut: Address,
    fee: number,
    amountIn: bigint,
    sqrtPriceLimitX96: bigint,
    _account: Address,
    _blockNumber: bigint,
  ): Promise<V3QuoteResult> {
    if (this.quoteDelayMs > 0) await sleep(this.quoteDelayMs);
    const forward = tokenIn.toLowerCase() === this.config.fundingToken.toLowerCase();
    const cashcat = this.config.routes[0]!;
    const reference = forward
      && tokenOut.toLowerCase() === cashcat.token.toLowerCase()
      && cashcat.venue === "v3"
      && cashcat.referenceFee === fee;
    return {
      amountOut: this.quoteAmount(amountIn, forward, reference),
      sqrtPriceX96After: this.hitV3Limit && forward && amountIn >= PER_LEG_INPUT ? sqrtPriceLimitX96 : Q96,
      initializedTicksCrossed: 1,
      gasEstimate: 100_000n,
    };
  }

  getV4Slot0(
    _stateView: Address,
    _poolId: Hex32,
    _blockNumber: bigint,
  ): Promise<{readonly sqrtPriceX96: bigint; readonly lpFee: number}> {
    const route = this.config.routes.find((item) => item.venue === "v4");
    if (route === undefined || route.venue !== "v4") throw new Error("missing fake v4 route");
    return Promise.resolve({sqrtPriceX96: Q96, lpFee: route.fee});
  }

  getV4Liquidity(_stateView: Address, _poolId: Hex32, _blockNumber: bigint): Promise<bigint> {
    return Promise.resolve(10n ** 24n);
  }

  async quoteV4(
    _quoter: Address,
    _poolKey: V4PoolKey,
    zeroForOne: boolean,
    amountIn: bigint,
    _account: Address,
    _blockNumber: bigint,
  ): Promise<V4QuoteResult> {
    if (this.quoteDelayMs > 0) await sleep(this.quoteDelayMs);
    return {amountOut: this.quoteAmount(amountIn, zeroForOne, false), gasEstimate: 120_000n};
  }

  private quoteAmount(amountIn: bigint, forward: boolean, reference: boolean): bigint {
    if (!forward) return this.reverseLoss ? amountIn / 4n : amountIn / 2n;
    let output = amountIn * 2n * this.quoteScaleBps / 10_000n;
    if (reference && this.referenceDeviationBps !== 0n) {
      output = output * (10_000n + this.referenceDeviationBps) / 10_000n;
    }
    if (this.degradeLargeForwardQuotes && amountIn >= PER_LEG_INPUT) output = output * 9_800n / 10_000n;
    return output;
  }
}

interface MutableRawConfig {
  chainId: number;
  policy: Record<string, unknown>;
  routes: Array<Record<string, unknown>>;
}

async function mutableRawConfig(): Promise<MutableRawConfig> {
  return JSON.parse(await readFile(CONFIG_URL, "utf8")) as MutableRawConfig;
}

test("the checked-in config parses as exactly ten fixed v2/v3/v4 routes", () => {
  assert.equal(CONFIG.chainId, 4663);
  assert.equal(CONFIG.routes.length, 10);
  assert.deepEqual(CONFIG.routes.map((route) => route.slot), [0, 1, 2, 3, 4, 5, 6, 7, 8, 9]);
  assert.deepEqual(
    CONFIG.routes.reduce<Record<string, number>>((counts, route) => {
      counts[route.venue] = (counts[route.venue] ?? 0) + 1;
      return counts;
    }, {}),
    {v3: 8, v2: 1, v4: 1},
  );
  const v4 = CONFIG.routes.find((route) => route.venue === "v4");
  assert.ok(v4 !== undefined && v4.venue === "v4");
  assert.equal(deriveV4PoolId(v4), v4.poolId);
  const cashcat = CONFIG.routes[0];
  assert.ok(cashcat?.venue === "v3" && cashcat.referencePool !== null);
});

test("config parser rejects wrong chain, unsafe policy, missing route and mismatched v4 PoolId", async () => {
  const wrongChain = await mutableRawConfig();
  wrongChain.chainId = 46630;
  assert.throws(() => parseRouteConfig(wrongChain), /chainId/i);

  const unsafeImpact = await mutableRawConfig();
  unsafeImpact.policy.maximumPriceImpactBps = 101;
  assert.throws(() => parseRouteConfig(unsafeImpact), /maximumPriceImpactBps/i);

  const unsafeInput = await mutableRawConfig();
  unsafeInput.policy.maximumInputPerTokenWei = (MAX_INPUT_PER_LEG_WEI + 1n).toString();
  assert.throws(() => parseRouteConfig(unsafeInput), /0\.1 WETH/i);

  const unsafeGasShare = await mutableRawConfig();
  unsafeGasShare.policy.maximumGasCostBpsOfCycle = 2_001;
  assert.throws(() => parseRouteConfig(unsafeGasShare), /maximumGasCostBpsOfCycle/i);

  const underReservedGas = await mutableRawConfig();
  underReservedGas.policy.gasReserveMultiplierBps = 9_999;
  assert.throws(() => parseRouteConfig(underReservedGas), /gasReserveMultiplierBps/i);

  const missing = await mutableRawConfig();
  missing.routes.pop();
  assert.throws(() => parseRouteConfig(missing), /exactly 10/i);

  const badPoolId = await mutableRawConfig();
  badPoolId.routes[4]!.poolId = blockHash(123n);
  assert.throws(() => parseRouteConfig(badPoolId), /PoolKey/i);

  const partialReference = await mutableRawConfig();
  delete partialReference.routes[0]!.referenceFee;
  assert.throws(() => parseRouteConfig(partialReference), /every reference-pool field/i);
});

test("fresh preflight binds all venues, both v3 directions, reference pool and reverse quotes", async () => {
  const reader = new FakeRouteReader();
  const bundle = await guardAndQuoteAllRoutes({
    config: CONFIG,
    reader,
    operator: OPERATOR,
    quoteBlockNumber: QUOTE_BLOCK,
    amountIn: PER_LEG_INPUT,
  });
  assert.equal(bundle.admissions.length, 10);
  assert.equal(bundle.amountInPerRoute, PER_LEG_INPUT);
  assert.ok(bundle.admissions.every((admission) => admission.impactBps === 0));
  assert.ok(bundle.admissions.every((admission) => admission.reverseAmountOut === PER_LEG_INPUT));
  const v3 = bundle.admissions.filter((admission) => admission.venue === "v3");
  assert.ok(v3.some((admission) => admission.zeroForOne && admission.sqrtPriceLimitX96 < admission.sqrtPriceX96));
  assert.ok(v3.some((admission) => !admission.zeroForOne && admission.sqrtPriceLimitX96 > admission.sqrtPriceX96));
  assert.ok(v3.every((admission) => admission.sqrtPriceLimitX96 !== 0n));
  const cashcat = v3.find((admission) => admission.slot === 0);
  assert.equal(cashcat?.referenceDeviationBps, 71);
});

test("route guard rejects wrong factory pool, codehash, stale quote, impact, reverse loss and reference divergence", async () => {
  async function rejected(mutator: (reader: FakeRouteReader) => void, pattern: RegExp): Promise<void> {
    const reader = new FakeRouteReader();
    mutator(reader);
    await assert.rejects(() => guardAndQuoteAllRoutes({
      config: CONFIG,
      reader,
      operator: OPERATOR,
      quoteBlockNumber: QUOTE_BLOCK,
      amountIn: PER_LEG_INPUT,
    }), pattern);
  }
  await rejected((reader) => { reader.wrongFactoryPool = true; }, /identity mismatch/i);
  await rejected((reader) => { reader.wrongCodeAddress = CONFIG.routes[2]!.token; }, /codehash mismatch/i);
  await rejected((reader) => { reader.head = QUOTE_BLOCK + 3n; }, /stale/i);
  await rejected((reader) => { reader.degradeLargeForwardQuotes = true; }, /price impact exceeds cap/i);
  await rejected((reader) => { reader.reverseLoss = true; }, /round-trip loss exceeds cap/i);
  await rejected((reader) => { reader.hitV3Limit = true; }, /partially filled/i);
  await rejected((reader) => { reader.referenceDeviationBps = 200n; }, /reference quote deviation exceeds cap/i);
});

test("ten route admissions execute concurrently enough to remain within a two-block quote window", async () => {
  const reader = new FakeRouteReader();
  reader.quoteDelayMs = 50;
  reader.autoAdvanceBlockMs = 100;
  const bundle = await guardAndQuoteAllRoutes({
    config: CONFIG,
    reader,
    operator: OPERATOR,
    quoteBlockNumber: QUOTE_BLOCK,
    amountIn: PER_LEG_INPUT,
  });
  assert.equal(bundle.admissions.length, 10);
  assert.ok((await reader.getHeadBlockNumber()) - QUOTE_BLOCK <= 2n);
});

test("30-second stability guard returns only a distinct stable second bundle", async () => {
  const reader = new FakeRouteReader();
  const result = await guardStableRoutes({
    config: CONFIG,
    reader,
    operator: OPERATOR,
    amountIn: PER_LEG_INPUT,
    sleep: () => {
      reader.head += 15n;
      reader.quoteScaleBps = 10_050n;
      return Promise.resolve();
    },
  });
  assert.equal(result.quoteBlock.number, QUOTE_BLOCK + 15n);
  assert.equal(result.admissions[1]!.expectedAmountOut, PER_LEG_INPUT * 2n * 10_050n / 10_000n);
});

test("30-second stability guard rejects no head advance and manipulated second quotes", async () => {
  const noAdvance = new FakeRouteReader();
  await assert.rejects(() => guardStableRoutes({
    config: CONFIG,
    reader: noAdvance,
    operator: OPERATOR,
    amountIn: PER_LEG_INPUT,
    sleep: () => Promise.resolve(),
  }), /distinct newer canonical head/i);

  const manipulated = new FakeRouteReader();
  await assert.rejects(() => guardStableRoutes({
    config: CONFIG,
    reader: manipulated,
    operator: OPERATOR,
    amountIn: PER_LEG_INPUT,
    sleep: () => {
      manipulated.head += 15n;
      manipulated.quoteScaleBps = 10_200n;
      return Promise.resolve();
    },
  }), /stability quote deviation exceeds cap/i);
});

test("sqrt-price limit math is direction-correct and impact rounds up", () => {
  const lower = deriveV3SqrtPriceLimitX96(Q96, true, 100);
  const upper = deriveV3SqrtPriceLimitX96(Q96, false, 100);
  assert.ok(lower < Q96 && lower > 4_295_128_739n);
  assert.ok(upper > Q96);
  assert.equal(computeImpactBps(100n, 200n, 10_000n, 19_998n), 1);
});

test("purchase plan contains ten equal typed swaps plus exact allowance resets and a native v4 leg", async () => {
  const reader = new FakeRouteReader();
  const quotes = await guardAndQuoteAllRoutes({
    config: CONFIG,
    reader,
    operator: OPERATOR,
    quoteBlockNumber: QUOTE_BLOCK,
    amountIn: PER_LEG_INPUT,
  });
  const plan = buildPurchasePlan({
    config: CONFIG,
    operator: OPERATOR,
    cycleWeth: PER_LEG_INPUT * 10n,
    baseNonce: 77n,
    currentHeadBlock: QUOTE_BLOCK,
    currentTimestamp: quotes.quoteBlock.timestamp,
    quotes,
  });
  assert.equal(plan.perLegInput, PER_LEG_INPUT);
  assert.equal(plan.unallocatedWeth, 0n);
  assert.equal(plan.requests.length, 38);
  const swaps = plan.requests.filter((request) => request.kind === "v2-swap-exact-tokens-for-tokens"
    || request.kind === "v3-exact-input-single"
    || request.kind === "v4-exact-input-single");
  assert.equal(swaps.length, 10);
  assert.equal(new Set(swaps.map((request) => request.token.toLowerCase())).size, 10);
  assert.ok(swaps.every((request) => request.amountIn === PER_LEG_INPUT));
  assert.deepEqual(plan.requests.map((request) => request.nonce), Array.from({length: 38}, (_, index) => 77n + BigInt(index)));

  const resets = plan.requests.filter((request) => request.kind === "reset-weth-allowance");
  const approvals = plan.requests.filter((request) => request.kind === "approve-weth-exact");
  assert.equal(resets.length, 18);
  assert.equal(approvals.length, 9);
  assert.ok(resets.every((request) => request.allowanceAmount === 0n));
  assert.ok(approvals.every((request) => request.allowanceAmount === PER_LEG_INPUT));

  const v2Request = swaps.find((request) => request.kind === "v2-swap-exact-tokens-for-tokens");
  assert.ok(v2Request !== undefined);
  const decodedV2 = decodeFunctionData({
    abi: parseAbi(["function swapExactTokensForTokens(uint256,uint256,address[],address,uint256) returns (uint256[])"]),
    data: v2Request.data,
  });
  assert.equal(decodedV2.functionName, "swapExactTokensForTokens");
  assert.deepEqual(decodedV2.args?.[2], [CONFIG.fundingToken, v2Request.token]);
  assert.equal(decodedV2.args?.[3], OPERATOR);

  const v3Request = swaps.find((request) => request.kind === "v3-exact-input-single");
  assert.ok(v3Request !== undefined);
  const decodedMulticall = decodeFunctionData({
    abi: parseAbi(["function multicall(uint256 deadline, bytes[] data) payable returns (bytes[] results)"]),
    data: v3Request.data,
  });
  assert.equal(decodedMulticall.functionName, "multicall");
  assert.equal(decodedMulticall.args?.[0], plan.deadline);
  assert.equal(decodedMulticall.args?.[1].length, 1);

  const unwrap = plan.requests.find((request) => request.kind === "unwrap-weth");
  const v4Request = swaps.find((request) => request.kind === "v4-exact-input-single");
  assert.ok(unwrap !== undefined && v4Request !== undefined);
  assert.equal(unwrap.to, CONFIG.fundingToken);
  assert.equal(unwrap.value, 0n);
  assert.equal(v4Request.value, PER_LEG_INPUT);
  const decodedV4 = decodeFunctionData({
    abi: parseAbi(["function execute(bytes commands,bytes[] inputs,uint256 deadline) payable"]),
    data: v4Request.data,
  });
  assert.equal(decodedV4.functionName, "execute");
  assert.equal(decodedV4.args?.[0], "0x10");
  assert.equal(decodedV4.args?.[1].length, 1);
  assert.equal(decodedV4.args?.[2], plan.deadline);
});

test("purchase plan fails closed on a missing route, stale bundle or oversized equal leg", async () => {
  const reader = new FakeRouteReader();
  const quotes = await guardAndQuoteAllRoutes({
    config: CONFIG,
    reader,
    operator: OPERATOR,
    quoteBlockNumber: QUOTE_BLOCK,
    amountIn: PER_LEG_INPUT,
  });
  const base = {
    config: CONFIG,
    operator: OPERATOR,
    cycleWeth: PER_LEG_INPUT * 10n,
    baseNonce: 0n,
    currentHeadBlock: QUOTE_BLOCK,
    currentTimestamp: quotes.quoteBlock.timestamp,
    quotes,
  };
  assert.throws(() => buildPurchasePlan({...base, currentHeadBlock: QUOTE_BLOCK + 3n}), /stale/i);
  assert.throws(() => buildPurchasePlan({...base, quotes: {...quotes, admissions: quotes.admissions.slice(0, 9)}}), /all ten/i);
  assert.throws(() => buildPurchasePlan({...base, cycleWeth: (MAX_INPUT_PER_LEG_WEI + 1n) * 10n}), /0\.1 WETH/i);
});

test("reference pool route is pinned to the independently configured fee and identity", () => {
  const route = CONFIG.routes[0] as V3Route;
  assert.equal(route.fee, 3_000);
  assert.equal(route.referenceFee, 10_000);
  assert.notEqual(route.pool, route.referencePool);
});

test("cross-pool comparison removes deterministic v3 fee-tier differences", () => {
  const raw = 1_000_000n;
  assert.equal(normalizeV3QuoteBeforeLpFee(raw, 3_000), 1_003_009n);
  assert.equal(normalizeV3QuoteBeforeLpFee(raw, 10_000), 1_010_101n);
  assert.throws(() => normalizeV3QuoteBeforeLpFee(raw, 1_000_000), /invalid v3/);
});

test("dual-provider route gates require byte-identical quotes at the same two stable heads", async () => {
  const primary = new FakeRouteReader();
  const secondary = new FakeRouteReader();
  const once = await guardRoutesOnceAcrossProviders({
    config: CONFIG,
    primary,
    secondary,
    operator: OPERATOR,
    amountIn: PER_LEG_INPUT,
  });
  assert.equal(once.admissions.length, 10);

  const stable = await guardStableRoutesAcrossProviders({
    config: CONFIG,
    primary,
    secondary,
    operator: OPERATOR,
    amountIn: PER_LEG_INPUT,
    sleep: async () => {
      primary.head += 16n;
      secondary.head += 16n;
    },
  });
  assert.equal(stable.quoteBlock.number, QUOTE_BLOCK + 16n);
});

test("dual-provider route gates fail closed on head or quote disagreement", async () => {
  const primary = new FakeRouteReader();
  const lagging = new FakeRouteReader();
  lagging.head -= 1n;
  await assert.rejects(
    guardRoutesOnceAcrossProviders({
      config: CONFIG,
      primary,
      secondary: lagging,
      operator: OPERATOR,
      amountIn: PER_LEG_INPUT,
    }),
    /different current heads/,
  );

  const divergent = new FakeRouteReader();
  divergent.quoteScaleBps = 9_999n;
  await assert.rejects(
    guardRoutesOnceAcrossProviders({
      config: CONFIG,
      primary: new FakeRouteReader(),
      secondary: divergent,
      operator: OPERATOR,
      amountIn: PER_LEG_INPUT,
    }),
    /providers disagree/,
  );
});
