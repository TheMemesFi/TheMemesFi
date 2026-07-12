import {
  getAddress,
  keccak256,
  zeroAddress,
} from "viem";

import type {PublicClient} from "viem";
import type {Address, Hex32} from "./types.ts";
import {
  ROBINHOOD_MAINNET_CHAIN_ID,
  ROUTE_COUNT,
  deriveV4PoolId,
  type PinnedInfrastructure,
  type RewardRoute,
  type RouteConfig,
  type V2Route,
  type V3Route,
  type V4Route,
} from "./route-config.ts";

const UINT128_MAX = (1n << 128n) - 1n;
const MIN_SQRT_RATIO = 4_295_128_739n;
const MAX_SQRT_RATIO = 1_461_446_703_485_210_103_287_273_052_203_988_822_378_723_970_342n;
const BPS = 10_000n;

const ADDRESS_GETTER_ABI = [
  {
    type: "function",
    name: "factory",
    stateMutability: "view",
    inputs: [],
    outputs: [{name: "", type: "address"}],
  },
  {
    type: "function",
    name: "WETH",
    stateMutability: "view",
    inputs: [],
    outputs: [{name: "", type: "address"}],
  },
  {
    type: "function",
    name: "WETH9",
    stateMutability: "view",
    inputs: [],
    outputs: [{name: "", type: "address"}],
  },
  {
    type: "function",
    name: "poolManager",
    stateMutability: "view",
    inputs: [],
    outputs: [{name: "", type: "address"}],
  },
] as const;

const V2_FACTORY_ABI = [{
  type: "function",
  name: "getPair",
  stateMutability: "view",
  inputs: [{name: "tokenA", type: "address"}, {name: "tokenB", type: "address"}],
  outputs: [{name: "pair", type: "address"}],
}] as const;

const POOL_TOKEN_ABI = [
  {
    type: "function",
    name: "token0",
    stateMutability: "view",
    inputs: [],
    outputs: [{name: "", type: "address"}],
  },
  {
    type: "function",
    name: "token1",
    stateMutability: "view",
    inputs: [],
    outputs: [{name: "", type: "address"}],
  },
] as const;

const V2_PAIR_ABI = [{
  type: "function",
  name: "getReserves",
  stateMutability: "view",
  inputs: [],
  outputs: [
    {name: "reserve0", type: "uint112"},
    {name: "reserve1", type: "uint112"},
    {name: "blockTimestampLast", type: "uint32"},
  ],
}] as const;

const V2_ROUTER_ABI = [{
  type: "function",
  name: "getAmountsOut",
  stateMutability: "view",
  inputs: [{name: "amountIn", type: "uint256"}, {name: "path", type: "address[]"}],
  outputs: [{name: "amounts", type: "uint256[]"}],
}] as const;

const V3_FACTORY_ABI = [{
  type: "function",
  name: "getPool",
  stateMutability: "view",
  inputs: [
    {name: "tokenA", type: "address"},
    {name: "tokenB", type: "address"},
    {name: "fee", type: "uint24"},
  ],
  outputs: [{name: "pool", type: "address"}],
}] as const;

const V3_POOL_ABI = [
  {
    type: "function",
    name: "fee",
    stateMutability: "view",
    inputs: [],
    outputs: [{name: "", type: "uint24"}],
  },
  {
    type: "function",
    name: "liquidity",
    stateMutability: "view",
    inputs: [],
    outputs: [{name: "", type: "uint128"}],
  },
  {
    type: "function",
    name: "slot0",
    stateMutability: "view",
    inputs: [],
    outputs: [
      {name: "sqrtPriceX96", type: "uint160"},
      {name: "tick", type: "int24"},
      {name: "observationIndex", type: "uint16"},
      {name: "observationCardinality", type: "uint16"},
      {name: "observationCardinalityNext", type: "uint16"},
      {name: "feeProtocol", type: "uint8"},
      {name: "unlocked", type: "bool"},
    ],
  },
] as const;

const V3_QUOTER_ABI = [{
  type: "function",
  name: "quoteExactInputSingle",
  stateMutability: "nonpayable",
  inputs: [{
    name: "params",
    type: "tuple",
    components: [
      {name: "tokenIn", type: "address"},
      {name: "tokenOut", type: "address"},
      {name: "amountIn", type: "uint256"},
      {name: "fee", type: "uint24"},
      {name: "sqrtPriceLimitX96", type: "uint160"},
    ],
  }],
  outputs: [
    {name: "amountOut", type: "uint256"},
    {name: "sqrtPriceX96After", type: "uint160"},
    {name: "initializedTicksCrossed", type: "uint32"},
    {name: "gasEstimate", type: "uint256"},
  ],
}] as const;

const V4_STATE_VIEW_ABI = [
  {
    type: "function",
    name: "getSlot0",
    stateMutability: "view",
    inputs: [{name: "poolId", type: "bytes32"}],
    outputs: [
      {name: "sqrtPriceX96", type: "uint160"},
      {name: "tick", type: "int24"},
      {name: "protocolFee", type: "uint24"},
      {name: "lpFee", type: "uint24"},
    ],
  },
  {
    type: "function",
    name: "getLiquidity",
    stateMutability: "view",
    inputs: [{name: "poolId", type: "bytes32"}],
    outputs: [{name: "liquidity", type: "uint128"}],
  },
] as const;

const V4_QUOTER_ABI = [{
  type: "function",
  name: "quoteExactInputSingle",
  stateMutability: "nonpayable",
  inputs: [{
    name: "params",
    type: "tuple",
    components: [
      {
        name: "poolKey",
        type: "tuple",
        components: [
          {name: "currency0", type: "address"},
          {name: "currency1", type: "address"},
          {name: "fee", type: "uint24"},
          {name: "tickSpacing", type: "int24"},
          {name: "hooks", type: "address"},
        ],
      },
      {name: "zeroForOne", type: "bool"},
      {name: "exactAmount", type: "uint128"},
      {name: "hookData", type: "bytes"},
    ],
  }],
  outputs: [{name: "amountOut", type: "uint256"}, {name: "gasEstimate", type: "uint256"}],
}] as const;

export interface RouteBlock {
  readonly number: bigint;
  readonly hash: Hex32;
  readonly timestamp: bigint;
}

export interface V3QuoteResult {
  readonly amountOut: bigint;
  readonly sqrtPriceX96After: bigint;
  readonly initializedTicksCrossed: number;
  readonly gasEstimate: bigint;
}

export interface V4QuoteResult {
  readonly amountOut: bigint;
  readonly gasEstimate: bigint;
}

export interface V4PoolKey {
  readonly currency0: Address;
  readonly currency1: Address;
  readonly fee: number;
  readonly tickSpacing: number;
  readonly hooks: Address;
}

export interface RouteReader {
  getChainId(): Promise<bigint>;
  getHeadBlockNumber(): Promise<bigint>;
  getBlock(blockNumber: bigint): Promise<RouteBlock | null>;
  getCodeHash(contract: Address, blockNumber: bigint): Promise<Hex32>;
  getBoundAddress(contract: Address, getter: "factory" | "WETH" | "WETH9" | "poolManager", blockNumber: bigint): Promise<Address>;
  getV2Pair(factory: Address, tokenA: Address, tokenB: Address, blockNumber: bigint): Promise<Address>;
  getPoolTokens(pool: Address, blockNumber: bigint): Promise<readonly [Address, Address]>;
  getV2Reserves(pair: Address, blockNumber: bigint): Promise<readonly [bigint, bigint]>;
  quoteV2(router: Address, amountIn: bigint, path: readonly [Address, Address], account: Address, blockNumber: bigint): Promise<readonly bigint[]>;
  getV3Pool(factory: Address, tokenA: Address, tokenB: Address, fee: number, blockNumber: bigint): Promise<Address>;
  getV3PoolFee(pool: Address, blockNumber: bigint): Promise<number>;
  getV3Liquidity(pool: Address, blockNumber: bigint): Promise<bigint>;
  getV3Slot0(pool: Address, blockNumber: bigint): Promise<{readonly sqrtPriceX96: bigint; readonly unlocked: boolean}>;
  quoteV3(
    quoter: Address,
    tokenIn: Address,
    tokenOut: Address,
    fee: number,
    amountIn: bigint,
    sqrtPriceLimitX96: bigint,
    account: Address,
    blockNumber: bigint,
  ): Promise<V3QuoteResult>;
  getV4Slot0(stateView: Address, poolId: Hex32, blockNumber: bigint): Promise<{readonly sqrtPriceX96: bigint; readonly lpFee: number}>;
  getV4Liquidity(stateView: Address, poolId: Hex32, blockNumber: bigint): Promise<bigint>;
  quoteV4(
    quoter: Address,
    poolKey: V4PoolKey,
    zeroForOne: boolean,
    amountIn: bigint,
    account: Address,
    blockNumber: bigint,
  ): Promise<V4QuoteResult>;
}

export class ViemRouteReader implements RouteReader {
  readonly #client: PublicClient;

  constructor(client: PublicClient) {
    this.#client = client;
  }

  getChainId(): Promise<bigint> {
    return this.#client.getChainId().then(BigInt);
  }

  getHeadBlockNumber(): Promise<bigint> {
    return this.#client.getBlockNumber();
  }

  async getBlock(blockNumber: bigint): Promise<RouteBlock | null> {
    try {
      const block = await this.#client.getBlock({blockNumber, includeTransactions: false});
      if (block.hash === null) return null;
      return {number: block.number, hash: block.hash as Hex32, timestamp: block.timestamp};
    } catch {
      return null;
    }
  }

  async getCodeHash(contract: Address, blockNumber: bigint): Promise<Hex32> {
    const bytecode = await this.#client.getBytecode({address: contract, blockNumber});
    if (bytecode === undefined || bytecode === "0x") throw new Error(`no runtime code at ${contract}`);
    return keccak256(bytecode) as Hex32;
  }

  async getBoundAddress(
    contract: Address,
    getter: "factory" | "WETH" | "WETH9" | "poolManager",
    blockNumber: bigint,
  ): Promise<Address> {
    const value = await this.#client.readContract({
      address: contract,
      abi: ADDRESS_GETTER_ABI,
      functionName: getter,
      blockNumber,
    });
    return getAddress(value) as Address;
  }

  async getV2Pair(factory: Address, tokenA: Address, tokenB: Address, blockNumber: bigint): Promise<Address> {
    const value = await this.#client.readContract({
      address: factory,
      abi: V2_FACTORY_ABI,
      functionName: "getPair",
      args: [tokenA, tokenB],
      blockNumber,
    });
    return getAddress(value) as Address;
  }

  async getPoolTokens(pool: Address, blockNumber: bigint): Promise<readonly [Address, Address]> {
    const [token0, token1] = await Promise.all([
      this.#client.readContract({address: pool, abi: POOL_TOKEN_ABI, functionName: "token0", blockNumber}),
      this.#client.readContract({address: pool, abi: POOL_TOKEN_ABI, functionName: "token1", blockNumber}),
    ]);
    return [getAddress(token0) as Address, getAddress(token1) as Address];
  }

  async getV2Reserves(pair: Address, blockNumber: bigint): Promise<readonly [bigint, bigint]> {
    const [reserve0, reserve1] = await this.#client.readContract({
      address: pair,
      abi: V2_PAIR_ABI,
      functionName: "getReserves",
      blockNumber,
    });
    return [reserve0, reserve1];
  }

  async quoteV2(
    router: Address,
    amountIn: bigint,
    path: readonly [Address, Address],
    account: Address,
    blockNumber: bigint,
  ): Promise<readonly bigint[]> {
    return this.#client.readContract({
      address: router,
      abi: V2_ROUTER_ABI,
      functionName: "getAmountsOut",
      args: [amountIn, [...path]],
      account,
      blockNumber,
    });
  }

  async getV3Pool(factory: Address, tokenA: Address, tokenB: Address, fee: number, blockNumber: bigint): Promise<Address> {
    const value = await this.#client.readContract({
      address: factory,
      abi: V3_FACTORY_ABI,
      functionName: "getPool",
      args: [tokenA, tokenB, fee],
      blockNumber,
    });
    return getAddress(value) as Address;
  }

  async getV3PoolFee(pool: Address, blockNumber: bigint): Promise<number> {
    return this.#client.readContract({address: pool, abi: V3_POOL_ABI, functionName: "fee", blockNumber});
  }

  getV3Liquidity(pool: Address, blockNumber: bigint): Promise<bigint> {
    return this.#client.readContract({address: pool, abi: V3_POOL_ABI, functionName: "liquidity", blockNumber});
  }

  async getV3Slot0(pool: Address, blockNumber: bigint): Promise<{readonly sqrtPriceX96: bigint; readonly unlocked: boolean}> {
    const result = await this.#client.readContract({address: pool, abi: V3_POOL_ABI, functionName: "slot0", blockNumber});
    return {sqrtPriceX96: result[0], unlocked: result[6]};
  }

  async quoteV3(
    quoter: Address,
    tokenIn: Address,
    tokenOut: Address,
    fee: number,
    amountIn: bigint,
    sqrtPriceLimitX96: bigint,
    account: Address,
    blockNumber: bigint,
  ): Promise<V3QuoteResult> {
    const result = await this.#client.readContract({
      address: quoter,
      abi: V3_QUOTER_ABI,
      functionName: "quoteExactInputSingle",
      args: [{tokenIn, tokenOut, amountIn, fee, sqrtPriceLimitX96}],
      account,
      blockNumber,
    });
    return {
      amountOut: result[0],
      sqrtPriceX96After: result[1],
      initializedTicksCrossed: result[2],
      gasEstimate: result[3],
    };
  }

  async getV4Slot0(
    stateView: Address,
    poolId: Hex32,
    blockNumber: bigint,
  ): Promise<{readonly sqrtPriceX96: bigint; readonly lpFee: number}> {
    const result = await this.#client.readContract({
      address: stateView,
      abi: V4_STATE_VIEW_ABI,
      functionName: "getSlot0",
      args: [poolId],
      blockNumber,
    });
    return {sqrtPriceX96: result[0], lpFee: result[3]};
  }

  getV4Liquidity(stateView: Address, poolId: Hex32, blockNumber: bigint): Promise<bigint> {
    return this.#client.readContract({
      address: stateView,
      abi: V4_STATE_VIEW_ABI,
      functionName: "getLiquidity",
      args: [poolId],
      blockNumber,
    });
  }

  async quoteV4(
    quoter: Address,
    poolKey: V4PoolKey,
    zeroForOne: boolean,
    amountIn: bigint,
    account: Address,
    blockNumber: bigint,
  ): Promise<V4QuoteResult> {
    if (amountIn > UINT128_MAX) throw new Error("v4 quote input exceeds uint128");
    const result = await this.#client.readContract({
      address: quoter,
      abi: V4_QUOTER_ABI,
      functionName: "quoteExactInputSingle",
      args: [{poolKey, zeroForOne, exactAmount: amountIn, hookData: "0x"}],
      account,
      blockNumber,
    });
    return {amountOut: result[0], gasEstimate: result[1]};
  }
}

interface RouteAdmissionBase {
  readonly slot: number;
  readonly symbol: string;
  readonly token: Address;
  readonly venue: "v2" | "v3" | "v4";
  readonly amountIn: bigint;
  readonly baselineInput: bigint;
  readonly baselineAmountOut: bigint;
  readonly expectedAmountOut: bigint;
  readonly amountOutMinimum: bigint;
  readonly impactBps: number;
  readonly reverseAmountOut: bigint;
  readonly roundTripLossBps: number;
  readonly maximumRoundTripLossBps: number;
}

export interface V2RouteAdmission extends RouteAdmissionBase {
  readonly venue: "v2";
  readonly pool: Address;
  readonly token0: Address;
  readonly token1: Address;
  readonly reserve0: bigint;
  readonly reserve1: bigint;
}

export interface V3RouteAdmission extends RouteAdmissionBase {
  readonly venue: "v3";
  readonly pool: Address;
  readonly token0: Address;
  readonly token1: Address;
  readonly liquidity: bigint;
  readonly sqrtPriceX96: bigint;
  readonly sqrtPriceLimitX96: bigint;
  readonly zeroForOne: boolean;
  readonly sqrtPriceX96After: bigint;
  readonly initializedTicksCrossed: number;
  readonly referenceAmountOut: bigint | null;
  readonly referenceDeviationBps: number | null;
}

export interface V4RouteAdmission extends RouteAdmissionBase {
  readonly venue: "v4";
  readonly poolId: Hex32;
  readonly sqrtPriceX96: bigint;
  readonly liquidity: bigint;
  readonly lpFee: number;
  readonly gasEstimate: bigint;
}

export type RouteAdmission = V2RouteAdmission | V3RouteAdmission | V4RouteAdmission;

export interface RouteQuoteBundle {
  readonly chainId: typeof ROBINHOOD_MAINNET_CHAIN_ID;
  readonly quoteBlock: RouteBlock;
  readonly validThroughBlock: bigint;
  readonly deadline: bigint;
  readonly amountInPerRoute: bigint;
  readonly admissions: readonly RouteAdmission[];
}

function sameAddress(a: Address, b: Address): boolean {
  return a.toLowerCase() === b.toLowerCase();
}

function sameHash(a: Hex32, b: Hex32): boolean {
  return a.toLowerCase() === b.toLowerCase();
}

function requireSameAddress(actual: Address, expected: Address, label: string): void {
  if (!sameAddress(actual, expected)) throw new Error(`${label} identity mismatch`);
}

function ceilDiv(numerator: bigint, denominator: bigint): bigint {
  if (denominator <= 0n) throw new Error("division denominator must be positive");
  return numerator === 0n ? 0n : (numerator - 1n) / denominator + 1n;
}

function integerSqrt(value: bigint): bigint {
  if (value < 0n) throw new Error("cannot take square root of a negative integer");
  if (value < 2n) return value;
  let x = 1n << BigInt((value.toString(2).length + 1) >> 1);
  let y = (x + value / x) >> 1n;
  while (y < x) {
    x = y;
    y = (x + value / x) >> 1n;
  }
  return x;
}

export function deriveV3SqrtPriceLimitX96(
  currentSqrtPriceX96: bigint,
  zeroForOne: boolean,
  maximumAdverseMoveBps: number,
): bigint {
  if (currentSqrtPriceX96 <= MIN_SQRT_RATIO || currentSqrtPriceX96 >= MAX_SQRT_RATIO) {
    throw new Error("v3 current sqrt price is outside TickMath bounds");
  }
  if (!Number.isSafeInteger(maximumAdverseMoveBps) || maximumAdverseMoveBps < 1 || maximumAdverseMoveBps >= 10_000) {
    throw new Error("v3 adverse move cap must be 1-9999 bps");
  }
  const retained = 10_000n - BigInt(maximumAdverseMoveBps);
  if (zeroForOne) {
    const squared = currentSqrtPriceX96 * currentSqrtPriceX96 * retained / BPS;
    const limit = integerSqrt(squared);
    if (limit <= MIN_SQRT_RATIO || limit >= currentSqrtPriceX96) throw new Error("v3 lower sqrt price limit is invalid");
    return limit;
  }
  const numerator = currentSqrtPriceX96 * currentSqrtPriceX96 * BPS;
  const quotientCeil = ceilDiv(numerator, retained);
  let limit = integerSqrt(quotientCeil);
  if (limit * limit * retained < numerator) limit += 1n;
  if (limit <= currentSqrtPriceX96 || limit >= MAX_SQRT_RATIO) throw new Error("v3 upper sqrt price limit is invalid");
  return limit;
}

export function computeImpactBps(
  baselineInput: bigint,
  baselineAmountOut: bigint,
  targetInput: bigint,
  targetAmountOut: bigint,
): number {
  if (baselineInput <= 0n || baselineAmountOut <= 0n || targetInput <= baselineInput || targetAmountOut <= 0n) {
    throw new Error("invalid baseline or target quote");
  }
  const marginalTargetOutput = baselineAmountOut * targetInput;
  const actualTargetOutput = targetAmountOut * baselineInput;
  if (actualTargetOutput >= marginalTargetOutput) return 0;
  return Number(ceilDiv((marginalTargetOutput - actualTargetOutput) * BPS, marginalTargetOutput));
}

export function computeDeviationBps(a: bigint, b: bigint): number {
  if (a <= 0n || b <= 0n) throw new Error("cannot compare zero quotes");
  const smaller = a < b ? a : b;
  const difference = a > b ? a - b : b - a;
  const raw = ceilDiv(difference * BPS, smaller);
  return raw > 10_000n ? 10_001 : Number(raw);
}

/** Removes the deterministic v3 LP fee before comparing two different fee tiers. */
export function normalizeV3QuoteBeforeLpFee(amountOut: bigint, fee: number): bigint {
  if (amountOut <= 0n || !Number.isSafeInteger(fee) || fee < 0 || fee >= 1_000_000) {
    throw new Error("invalid v3 quote or fee for fee-neutral comparison");
  }
  return amountOut * 1_000_000n / (1_000_000n - BigInt(fee));
}

export function computeRoundTripLossBps(input: bigint, reverseOutput: bigint): number {
  if (input <= 0n || reverseOutput <= 0n) throw new Error("round-trip quote must be positive");
  if (reverseOutput >= input) return 0;
  return Number(ceilDiv((input - reverseOutput) * BPS, input));
}

function venueFeeBps(route: RewardRoute): number {
  if (route.venue === "v2") return route.feeBps;
  return Math.ceil(route.fee / 100);
}

function roundTripCap(config: RouteConfig, route: RewardRoute): number {
  const hookFee = route.venue === "v4" ? route.knownHookFeeBps : 0;
  return Math.min(
    5_000,
    2 * venueFeeBps(route)
      + 2 * hookFee
      + 2 * config.policy.maximumPriceImpactBps
      + config.policy.maximumSlippageBps,
  );
}

function minimumOutput(expectedAmountOut: bigint, slippageBps: number): bigint {
  const result = expectedAmountOut * (BPS - BigInt(slippageBps)) / BPS;
  if (result <= 0n) throw new Error("amountOutMinimum rounded to zero");
  return result;
}

function baselineInput(amountIn: bigint): bigint {
  const baseline = amountIn / 100n;
  if (baseline <= 0n || baseline >= amountIn) throw new Error("route input is too small for a reference quote");
  return baseline;
}

async function assertCodeHash(
  reader: RouteReader,
  binding: {readonly address: Address; readonly codeHash: Hex32},
  blockNumber: bigint,
  label: string,
): Promise<void> {
  const actual = await reader.getCodeHash(binding.address, blockNumber);
  if (!sameHash(actual, binding.codeHash)) throw new Error(`${label} runtime codehash mismatch`);
}

async function assertInfrastructure(
  reader: RouteReader,
  infrastructure: PinnedInfrastructure,
  blockNumber: bigint,
): Promise<void> {
  await Promise.all([
    assertCodeHash(reader, infrastructure.weth, blockNumber, "WETH"),
    assertCodeHash(reader, infrastructure.v2Factory, blockNumber, "v2 factory"),
    assertCodeHash(reader, infrastructure.v2Router, blockNumber, "v2 router"),
    assertCodeHash(reader, infrastructure.v3Factory, blockNumber, "v3 factory"),
    assertCodeHash(reader, infrastructure.v3Router, blockNumber, "v3 router"),
    assertCodeHash(reader, infrastructure.v3Quoter, blockNumber, "v3 quoter"),
    assertCodeHash(reader, infrastructure.v4PoolManager, blockNumber, "v4 PoolManager"),
    assertCodeHash(reader, infrastructure.v4Quoter, blockNumber, "v4 quoter"),
    assertCodeHash(reader, infrastructure.v4StateView, blockNumber, "v4 StateView"),
    assertCodeHash(reader, infrastructure.v4UniversalRouter, blockNumber, "v4 Universal Router"),
  ]);

  const [v2RouterFactory, v2RouterWeth, v3RouterFactory, v3RouterWeth, v3QuoterFactory, v3QuoterWeth,
    stateViewManager, v4QuoterManager, universalRouterManager] = await Promise.all([
    reader.getBoundAddress(infrastructure.v2Router.address, "factory", blockNumber),
    reader.getBoundAddress(infrastructure.v2Router.address, "WETH", blockNumber),
    reader.getBoundAddress(infrastructure.v3Router.address, "factory", blockNumber),
    reader.getBoundAddress(infrastructure.v3Router.address, "WETH9", blockNumber),
    reader.getBoundAddress(infrastructure.v3Quoter.address, "factory", blockNumber),
    reader.getBoundAddress(infrastructure.v3Quoter.address, "WETH9", blockNumber),
    reader.getBoundAddress(infrastructure.v4StateView.address, "poolManager", blockNumber),
    reader.getBoundAddress(infrastructure.v4Quoter.address, "poolManager", blockNumber),
    reader.getBoundAddress(infrastructure.v4UniversalRouter.address, "poolManager", blockNumber),
  ]);
  requireSameAddress(v2RouterFactory, infrastructure.v2Factory.address, "v2 router factory");
  requireSameAddress(v2RouterWeth, infrastructure.weth.address, "v2 router WETH");
  requireSameAddress(v3RouterFactory, infrastructure.v3Factory.address, "v3 router factory");
  requireSameAddress(v3RouterWeth, infrastructure.weth.address, "v3 router WETH");
  requireSameAddress(v3QuoterFactory, infrastructure.v3Factory.address, "v3 quoter factory");
  requireSameAddress(v3QuoterWeth, infrastructure.weth.address, "v3 quoter WETH");
  requireSameAddress(stateViewManager, infrastructure.v4PoolManager.address, "v4 StateView PoolManager");
  requireSameAddress(v4QuoterManager, infrastructure.v4PoolManager.address, "v4 quoter PoolManager");
  requireSameAddress(universalRouterManager, infrastructure.v4PoolManager.address, "v4 Universal Router PoolManager");
}

function validatePoolTokens(token0: Address, token1: Address, weth: Address, token: Address, label: string): void {
  const correct = (sameAddress(token0, weth) && sameAddress(token1, token))
    || (sameAddress(token0, token) && sameAddress(token1, weth));
  if (!correct || sameAddress(token0, token1)) throw new Error(`${label} has the wrong token pair`);
}

async function quoteV2Route(
  config: RouteConfig,
  reader: RouteReader,
  route: V2Route,
  operator: Address,
  blockNumber: bigint,
  amountIn: bigint,
): Promise<V2RouteAdmission> {
  await Promise.all([
    assertCodeHash(reader, {address: route.token, codeHash: route.tokenCodeHash}, blockNumber, `${route.symbol} token`),
    assertCodeHash(reader, {address: route.pool, codeHash: route.poolCodeHash}, blockNumber, `${route.symbol} v2 pair`),
  ]);
  const pair = await reader.getV2Pair(config.pinnedInfrastructure.v2Factory.address, config.fundingToken, route.token, blockNumber);
  requireSameAddress(pair, route.pool, `${route.symbol} factory pair`);
  const [tokens, reserves] = await Promise.all([
    reader.getPoolTokens(route.pool, blockNumber),
    reader.getV2Reserves(route.pool, blockNumber),
  ]);
  validatePoolTokens(tokens[0], tokens[1], config.fundingToken, route.token, `${route.symbol} v2 pair`);
  if (reserves[0] <= 0n || reserves[1] <= 0n) throw new Error(`${route.symbol} v2 pair has no active reserves`);

  const referenceInput = baselineInput(amountIn);
  const [small, target] = await Promise.all([
    reader.quoteV2(config.pinnedInfrastructure.v2Router.address, referenceInput, [config.fundingToken, route.token], operator, blockNumber),
    reader.quoteV2(config.pinnedInfrastructure.v2Router.address, amountIn, [config.fundingToken, route.token], operator, blockNumber),
  ]);
  if (small.length !== 2 || target.length !== 2 || small[0] !== referenceInput || target[0] !== amountIn) {
    throw new Error(`${route.symbol} v2 router returned malformed quotes`);
  }
  const baselineAmountOut = small[1] ?? 0n;
  const expectedAmountOut = target[1] ?? 0n;
  const impactBps = computeImpactBps(referenceInput, baselineAmountOut, amountIn, expectedAmountOut);
  if (impactBps > config.policy.maximumPriceImpactBps) throw new Error(`${route.symbol} price impact exceeds cap`);
  const reverse = await reader.quoteV2(
    config.pinnedInfrastructure.v2Router.address,
    expectedAmountOut,
    [route.token, config.fundingToken],
    operator,
    blockNumber,
  );
  if (reverse.length !== 2 || reverse[0] !== expectedAmountOut || (reverse[1] ?? 0n) <= 0n) {
    throw new Error(`${route.symbol} reverse v2 quote failed`);
  }
  const reverseAmountOut = reverse[1]!;
  const maximumRoundTripLossBps = roundTripCap(config, route);
  const roundTripLossBps = computeRoundTripLossBps(amountIn, reverseAmountOut);
  if (roundTripLossBps > maximumRoundTripLossBps) throw new Error(`${route.symbol} round-trip loss exceeds cap`);
  return {
    slot: route.slot,
    symbol: route.symbol,
    token: route.token,
    venue: route.venue,
    amountIn,
    baselineInput: referenceInput,
    baselineAmountOut,
    expectedAmountOut,
    amountOutMinimum: minimumOutput(expectedAmountOut, config.policy.maximumSlippageBps),
    impactBps,
    reverseAmountOut,
    roundTripLossBps,
    maximumRoundTripLossBps,
    pool: route.pool,
    token0: tokens[0],
    token1: tokens[1],
    reserve0: reserves[0],
    reserve1: reserves[1],
  };
}

async function validateV3Pool(
  config: RouteConfig,
  reader: RouteReader,
  token: Address,
  pool: Address,
  poolCodeHash: Hex32,
  fee: number,
  label: string,
  blockNumber: bigint,
): Promise<{readonly token0: Address; readonly token1: Address; readonly liquidity: bigint; readonly sqrtPriceX96: bigint}> {
  await assertCodeHash(reader, {address: pool, codeHash: poolCodeHash}, blockNumber, label);
  const factoryPool = await reader.getV3Pool(
    config.pinnedInfrastructure.v3Factory.address,
    config.fundingToken,
    token,
    fee,
    blockNumber,
  );
  requireSameAddress(factoryPool, pool, `${label} factory pool`);
  const [tokens, liveFee, liquidity, slot0] = await Promise.all([
    reader.getPoolTokens(pool, blockNumber),
    reader.getV3PoolFee(pool, blockNumber),
    reader.getV3Liquidity(pool, blockNumber),
    reader.getV3Slot0(pool, blockNumber),
  ]);
  validatePoolTokens(tokens[0], tokens[1], config.fundingToken, token, label);
  if (liveFee !== fee) throw new Error(`${label} fee mismatch`);
  if (liquidity <= 0n || slot0.sqrtPriceX96 <= 0n || !slot0.unlocked) throw new Error(`${label} is not active`);
  return {token0: tokens[0], token1: tokens[1], liquidity, sqrtPriceX96: slot0.sqrtPriceX96};
}

async function quoteV3Route(
  config: RouteConfig,
  reader: RouteReader,
  route: V3Route,
  operator: Address,
  blockNumber: bigint,
  amountIn: bigint,
): Promise<V3RouteAdmission> {
  await assertCodeHash(reader, {address: route.token, codeHash: route.tokenCodeHash}, blockNumber, `${route.symbol} token`);
  const primary = await validateV3Pool(
    config,
    reader,
    route.token,
    route.pool,
    route.poolCodeHash,
    route.fee,
    `${route.symbol} v3 pool`,
    blockNumber,
  );
  const zeroForOne = sameAddress(primary.token0, config.fundingToken);
  const sqrtPriceLimitX96 = deriveV3SqrtPriceLimitX96(
    primary.sqrtPriceX96,
    zeroForOne,
    config.policy.maximumPriceImpactBps,
  );
  const reverseSqrtPriceLimitX96 = deriveV3SqrtPriceLimitX96(
    primary.sqrtPriceX96,
    !zeroForOne,
    config.policy.maximumPriceImpactBps,
  );
  const referenceInput = baselineInput(amountIn);
  const [small, target] = await Promise.all([
    reader.quoteV3(
      config.pinnedInfrastructure.v3Quoter.address,
      config.fundingToken,
      route.token,
      route.fee,
      referenceInput,
      sqrtPriceLimitX96,
      operator,
      blockNumber,
    ),
    reader.quoteV3(
      config.pinnedInfrastructure.v3Quoter.address,
      config.fundingToken,
      route.token,
      route.fee,
      amountIn,
      sqrtPriceLimitX96,
      operator,
      blockNumber,
    ),
  ]);
  if (target.sqrtPriceX96After === sqrtPriceLimitX96) {
    throw new Error(`${route.symbol} v3 quote reached its sqrt-price limit and may be partially filled`);
  }
  if (
    (zeroForOne && (target.sqrtPriceX96After < sqrtPriceLimitX96 || target.sqrtPriceX96After > primary.sqrtPriceX96))
    || (!zeroForOne && (target.sqrtPriceX96After > sqrtPriceLimitX96 || target.sqrtPriceX96After < primary.sqrtPriceX96))
  ) {
    throw new Error(`${route.symbol} v3 quote returned an impossible post-swap price`);
  }
  const impactBps = computeImpactBps(referenceInput, small.amountOut, amountIn, target.amountOut);
  if (impactBps > config.policy.maximumPriceImpactBps) throw new Error(`${route.symbol} price impact exceeds cap`);

  let referenceAmountOut: bigint | null = null;
  let referenceDeviationBps: number | null = null;
  if (
    route.referencePool !== null
    && route.referencePoolCodeHash !== null
    && route.referenceFee !== null
    && route.maximumReferenceDeviationBps !== null
  ) {
    const referencePool = await validateV3Pool(
      config,
      reader,
      route.token,
      route.referencePool,
      route.referencePoolCodeHash,
      route.referenceFee,
      `${route.symbol} reference v3 pool`,
      blockNumber,
    );
    const referenceZeroForOne = sameAddress(referencePool.token0, config.fundingToken);
    const referenceLimit = deriveV3SqrtPriceLimitX96(
      referencePool.sqrtPriceX96,
      referenceZeroForOne,
      config.policy.maximumPriceImpactBps,
    );
    const referenceQuote = await reader.quoteV3(
      config.pinnedInfrastructure.v3Quoter.address,
      config.fundingToken,
      route.token,
      route.referenceFee,
      amountIn,
      referenceLimit,
      operator,
      blockNumber,
    );
    if (referenceQuote.sqrtPriceX96After === referenceLimit) {
      throw new Error(`${route.symbol} reference v3 quote reached its sqrt-price limit`);
    }
    referenceAmountOut = referenceQuote.amountOut;
    referenceDeviationBps = computeDeviationBps(
      normalizeV3QuoteBeforeLpFee(target.amountOut, route.fee),
      normalizeV3QuoteBeforeLpFee(referenceAmountOut, route.referenceFee),
    );
    if (referenceDeviationBps > route.maximumReferenceDeviationBps) {
      throw new Error(`${route.symbol} primary/reference quote deviation exceeds cap`);
    }
  }

  const reverse = await reader.quoteV3(
    config.pinnedInfrastructure.v3Quoter.address,
    route.token,
    config.fundingToken,
    route.fee,
    target.amountOut,
    reverseSqrtPriceLimitX96,
    operator,
    blockNumber,
  );
  if (reverse.sqrtPriceX96After === reverseSqrtPriceLimitX96) {
    throw new Error(`${route.symbol} reverse v3 quote reached its sqrt-price limit`);
  }
  const maximumRoundTripLossBps = roundTripCap(config, route);
  const roundTripLossBps = computeRoundTripLossBps(amountIn, reverse.amountOut);
  if (roundTripLossBps > maximumRoundTripLossBps) throw new Error(`${route.symbol} round-trip loss exceeds cap`);
  return {
    slot: route.slot,
    symbol: route.symbol,
    token: route.token,
    venue: route.venue,
    amountIn,
    baselineInput: referenceInput,
    baselineAmountOut: small.amountOut,
    expectedAmountOut: target.amountOut,
    amountOutMinimum: minimumOutput(target.amountOut, config.policy.maximumSlippageBps),
    impactBps,
    reverseAmountOut: reverse.amountOut,
    roundTripLossBps,
    maximumRoundTripLossBps,
    pool: route.pool,
    token0: primary.token0,
    token1: primary.token1,
    liquidity: primary.liquidity,
    sqrtPriceX96: primary.sqrtPriceX96,
    sqrtPriceLimitX96,
    zeroForOne,
    sqrtPriceX96After: target.sqrtPriceX96After,
    initializedTicksCrossed: target.initializedTicksCrossed,
    referenceAmountOut,
    referenceDeviationBps,
  };
}

async function quoteV4Route(
  config: RouteConfig,
  reader: RouteReader,
  route: V4Route,
  operator: Address,
  blockNumber: bigint,
  amountIn: bigint,
): Promise<V4RouteAdmission> {
  if (amountIn > UINT128_MAX) throw new Error(`${route.symbol} v4 input exceeds uint128`);
  if (deriveV4PoolId(route) !== route.poolId) throw new Error(`${route.symbol} v4 PoolKey identity mismatch`);
  await Promise.all([
    assertCodeHash(reader, {address: route.token, codeHash: route.tokenCodeHash}, blockNumber, `${route.symbol} token`),
    assertCodeHash(reader, {address: route.hooks, codeHash: route.hookCodeHash}, blockNumber, `${route.symbol} hook`),
  ]);
  const [slot0, liquidity] = await Promise.all([
    reader.getV4Slot0(config.pinnedInfrastructure.v4StateView.address, route.poolId, blockNumber),
    reader.getV4Liquidity(config.pinnedInfrastructure.v4StateView.address, route.poolId, blockNumber),
  ]);
  if (slot0.sqrtPriceX96 <= 0n || liquidity <= 0n) throw new Error(`${route.symbol} v4 pool is not initialized with liquidity`);
  if (slot0.lpFee !== route.fee) throw new Error(`${route.symbol} v4 live LP fee mismatch`);
  const poolKey: V4PoolKey = {
    currency0: route.currency0,
    currency1: route.currency1,
    fee: route.fee,
    tickSpacing: route.tickSpacing,
    hooks: route.hooks,
  };
  const referenceInput = baselineInput(amountIn);
  const [small, target] = await Promise.all([
    reader.quoteV4(config.pinnedInfrastructure.v4Quoter.address, poolKey, true, referenceInput, operator, blockNumber),
    reader.quoteV4(config.pinnedInfrastructure.v4Quoter.address, poolKey, true, amountIn, operator, blockNumber),
  ]);
  const impactBps = computeImpactBps(referenceInput, small.amountOut, amountIn, target.amountOut);
  if (impactBps > config.policy.maximumPriceImpactBps) throw new Error(`${route.symbol} price impact exceeds cap`);
  if (target.amountOut > UINT128_MAX) throw new Error(`${route.symbol} v4 reverse quote input exceeds uint128`);
  const reverse = await reader.quoteV4(
    config.pinnedInfrastructure.v4Quoter.address,
    poolKey,
    false,
    target.amountOut,
    operator,
    blockNumber,
  );
  const maximumRoundTripLossBps = roundTripCap(config, route);
  const roundTripLossBps = computeRoundTripLossBps(amountIn, reverse.amountOut);
  if (roundTripLossBps > maximumRoundTripLossBps) throw new Error(`${route.symbol} round-trip loss exceeds cap`);
  return {
    slot: route.slot,
    symbol: route.symbol,
    token: route.token,
    venue: route.venue,
    amountIn,
    baselineInput: referenceInput,
    baselineAmountOut: small.amountOut,
    expectedAmountOut: target.amountOut,
    amountOutMinimum: minimumOutput(target.amountOut, config.policy.maximumSlippageBps),
    impactBps,
    reverseAmountOut: reverse.amountOut,
    roundTripLossBps,
    maximumRoundTripLossBps,
    poolId: route.poolId,
    sqrtPriceX96: slot0.sqrtPriceX96,
    liquidity,
    lpFee: slot0.lpFee,
    gasEstimate: target.gasEstimate,
  };
}

async function quoteRoute(
  config: RouteConfig,
  reader: RouteReader,
  route: RewardRoute,
  operator: Address,
  blockNumber: bigint,
  amountIn: bigint,
): Promise<RouteAdmission> {
  if (route.venue === "v2") return quoteV2Route(config, reader, route, operator, blockNumber, amountIn);
  if (route.venue === "v3") return quoteV3Route(config, reader, route, operator, blockNumber, amountIn);
  return quoteV4Route(config, reader, route, operator, blockNumber, amountIn);
}

function assertFresh(head: bigint, quoteBlock: bigint, maximumAge: number): void {
  if (quoteBlock > head || head - quoteBlock > BigInt(maximumAge)) throw new Error("route quote block is stale or in the future");
}

export async function guardAndQuoteAllRoutes(input: {
  readonly config: RouteConfig;
  readonly reader: RouteReader;
  readonly operator: Address;
  readonly quoteBlockNumber: bigint;
  readonly amountIn: bigint;
}): Promise<RouteQuoteBundle> {
  const {config, reader, quoteBlockNumber, amountIn} = input;
  const operator = getAddress(input.operator) as Address;
  if (operator === zeroAddress) throw new Error("operator cannot be zero");
  if (config.chainId !== ROBINHOOD_MAINNET_CHAIN_ID || config.routes.length !== ROUTE_COUNT) {
    throw new Error("route config is not a ten-route Robinhood Mainnet config");
  }
  if (amountIn <= 0n || amountIn > config.policy.maximumInputPerTokenWei) {
    throw new Error("per-route WETH input exceeds the configured 0.1 WETH cap");
  }
  const chainId = await reader.getChainId();
  if (chainId !== BigInt(config.chainId)) throw new Error("RPC chain ID mismatch");
  const initialHead = await reader.getHeadBlockNumber();
  assertFresh(initialHead, quoteBlockNumber, config.policy.maximumQuoteAgeBlocks);
  const [sourceBlock, quoteBlock] = await Promise.all([
    reader.getBlock(config.pinnedInfrastructure.sourceBlock.number),
    reader.getBlock(quoteBlockNumber),
  ]);
  if (sourceBlock === null || !sameHash(sourceBlock.hash, config.pinnedInfrastructure.sourceBlock.hash)) {
    throw new Error("pinned infrastructure source block hash mismatch");
  }
  if (quoteBlock === null || quoteBlock.number !== quoteBlockNumber) throw new Error("quote block is unavailable");
  await assertInfrastructure(reader, config.pinnedInfrastructure, quoteBlockNumber);

  const admissions = await Promise.all(config.routes.map(
    (route) => quoteRoute(config, reader, route, operator, quoteBlockNumber, amountIn),
  ));
  if (admissions.length !== ROUTE_COUNT) throw new Error("all ten routes must pass before a purchase plan exists");

  const [finalHead, canonicalQuoteBlock] = await Promise.all([
    reader.getHeadBlockNumber(),
    reader.getBlock(quoteBlockNumber),
  ]);
  assertFresh(finalHead, quoteBlockNumber, config.policy.maximumQuoteAgeBlocks);
  if (canonicalQuoteBlock === null || !sameHash(canonicalQuoteBlock.hash, quoteBlock.hash)) {
    throw new Error("quote block changed during route preflight");
  }
  return {
    chainId: ROBINHOOD_MAINNET_CHAIN_ID,
    quoteBlock,
    validThroughBlock: quoteBlock.number + BigInt(config.policy.maximumQuoteAgeBlocks),
    deadline: quoteBlock.timestamp + BigInt(config.policy.transactionDeadlineSeconds),
    amountInPerRoute: amountIn,
    admissions,
  };
}

function sameRouteIdentity(a: RouteAdmission, b: RouteAdmission): boolean {
  if (a.slot !== b.slot || a.venue !== b.venue || !sameAddress(a.token, b.token) || a.amountIn !== b.amountIn) {
    return false;
  }
  if (a.venue === "v2" && b.venue === "v2") return sameAddress(a.pool, b.pool);
  if (a.venue === "v3" && b.venue === "v3") return sameAddress(a.pool, b.pool);
  if (a.venue === "v4" && b.venue === "v4") return sameHash(a.poolId, b.poolId);
  return false;
}

export async function guardStableRoutes(input: {
  readonly config: RouteConfig;
  readonly reader: RouteReader;
  readonly operator: Address;
  readonly amountIn: bigint;
  readonly sleep?: (milliseconds: number) => Promise<void>;
}): Promise<RouteQuoteBundle> {
  const sleep = input.sleep ?? ((milliseconds: number) => new Promise((resolve) => setTimeout(resolve, milliseconds)));
  const firstHead = await input.reader.getHeadBlockNumber();
  const first = await guardAndQuoteAllRoutes({...input, quoteBlockNumber: firstHead});
  await sleep(30_000);
  const secondHead = await input.reader.getHeadBlockNumber();
  if (secondHead <= first.quoteBlock.number) throw new Error("stability guard requires a distinct newer canonical head");
  const second = await guardAndQuoteAllRoutes({...input, quoteBlockNumber: secondHead});
  if (second.quoteBlock.timestamp - first.quoteBlock.timestamp < 30n) {
    throw new Error("stability guard observations must be at least 30 seconds apart");
  }
  if (first.admissions.length !== ROUTE_COUNT || second.admissions.length !== ROUTE_COUNT) {
    throw new Error("stability guard requires two complete ten-route bundles");
  }
  const maximumDeviationBps = Math.min(100, input.config.policy.maximumPriceImpactBps);
  for (let slot = 0; slot < ROUTE_COUNT; slot += 1) {
    const earlier = first.admissions[slot]!;
    const later = second.admissions[slot]!;
    if (!sameRouteIdentity(earlier, later)) throw new Error(`stability route identity changed at slot ${slot}`);
    const deviation = computeDeviationBps(earlier.expectedAmountOut, later.expectedAmountOut);
    if (deviation > maximumDeviationBps) throw new Error(`stability quote deviation exceeds cap at slot ${slot}`);
  }
  return second;
}
