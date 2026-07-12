import {readFile} from "node:fs/promises";

import {encodeAbiParameters, getAddress, keccak256, zeroAddress} from "viem";

import type {Address, Hex32} from "./types.ts";

export const ROUTE_CONFIG_SCHEMA = "thememes.direct-reward-routes.v1" as const;
export const ROBINHOOD_MAINNET_CHAIN_ID = 4663;
export const ROUTE_COUNT = 10;
export const MAX_INPUT_PER_LEG_WEI = 100_000_000_000_000_000n;
export const MAX_IMPACT_BPS = 100;
export const MAX_SLIPPAGE_BPS = 100;
export const MAX_QUOTE_AGE_BLOCKS = 2;
export const MAX_TRANSACTION_DEADLINE_SECONDS = 120;

interface AddressCodeHashBinding {
  readonly address: Address;
  readonly codeHash: Hex32;
}

export interface RoutePolicy {
  readonly holderPollIntervalMs: 3000;
  readonly finalityBlocks: number;
  readonly cycleIntervalSeconds: number;
  readonly minimumCycleWethWei: bigint;
  readonly maximumInputPerTokenWei: bigint;
  readonly maximumPriceImpactBps: number;
  readonly maximumSlippageBps: number;
  readonly maximumQuoteAgeBlocks: number;
  readonly transactionDeadlineSeconds: number;
  readonly maximumPayoutRecipientsPerBatch: number;
  readonly maximumGasCostBpsOfCycle: number;
  readonly gasReserveMultiplierBps: number;
  readonly estimatedGasPerApproval: number;
  readonly estimatedGasPerPayoutBatch: number;
  readonly estimatedGasPerV2Buy: number;
  readonly estimatedGasPerV3Buy: number;
  readonly estimatedGasPerV4Buy: number;
}

export interface PinnedInfrastructure {
  readonly sourceBlock: {
    readonly number: bigint;
    readonly hash: Hex32;
  };
  readonly weth: AddressCodeHashBinding;
  readonly v2Factory: AddressCodeHashBinding;
  readonly v2Router: AddressCodeHashBinding;
  readonly v3Factory: AddressCodeHashBinding;
  readonly v3Router: AddressCodeHashBinding;
  readonly v3Quoter: AddressCodeHashBinding;
  readonly v4PoolManager: AddressCodeHashBinding;
  readonly v4Quoter: AddressCodeHashBinding;
  readonly v4StateView: AddressCodeHashBinding;
  readonly v4UniversalRouter: AddressCodeHashBinding;
}

interface RouteBase {
  readonly slot: number;
  readonly symbol: string;
  readonly token: Address;
  readonly tokenCodeHash: Hex32;
}

export interface V2Route extends RouteBase {
  readonly venue: "v2";
  readonly pool: Address;
  readonly poolCodeHash: Hex32;
  readonly feeBps: number;
}

export interface V3Route extends RouteBase {
  readonly venue: "v3";
  readonly pool: Address;
  readonly poolCodeHash: Hex32;
  readonly fee: number;
  readonly referencePool: Address | null;
  readonly referencePoolCodeHash: Hex32 | null;
  readonly referenceFee: number | null;
  readonly maximumReferenceDeviationBps: number | null;
}

export interface V4Route extends RouteBase {
  readonly venue: "v4";
  readonly poolId: Hex32;
  readonly currency0: Address;
  readonly currency1: Address;
  readonly fee: number;
  readonly tickSpacing: number;
  readonly hooks: Address;
  readonly hookCodeHash: Hex32;
  readonly knownHookFeeBps: number;
}

export type RewardRoute = V2Route | V3Route | V4Route;

export interface RouteConfig {
  readonly schema: typeof ROUTE_CONFIG_SCHEMA;
  readonly chainId: typeof ROBINHOOD_MAINNET_CHAIN_ID;
  readonly fundingToken: Address;
  readonly policy: RoutePolicy;
  readonly pinnedInfrastructure: PinnedInfrastructure;
  readonly routes: readonly RewardRoute[];
}

type UnknownRecord = Record<string, unknown>;

function record(value: unknown, label: string): UnknownRecord {
  if (typeof value !== "object" || value === null || Array.isArray(value)) {
    throw new Error(`${label} must be an object`);
  }
  return value as UnknownRecord;
}

function exactKeys(value: UnknownRecord, allowed: readonly string[], label: string): void {
  const expected = [...allowed].sort();
  const actual = Object.keys(value).sort();
  if (actual.length !== expected.length || actual.some((key, index) => key !== expected[index])) {
    throw new Error(`${label} has unknown or missing fields`);
  }
}

function integer(value: unknown, label: string, minimum: number, maximum: number): number {
  if (!Number.isSafeInteger(value) || (value as number) < minimum || (value as number) > maximum) {
    throw new Error(`${label} must be an integer between ${minimum} and ${maximum}`);
  }
  return value as number;
}

function decimal(value: unknown, label: string): bigint {
  if (typeof value !== "string" || !/^(?:0|[1-9][0-9]*)$/.test(value)) {
    throw new Error(`${label} must be a canonical unsigned decimal string`);
  }
  const parsed = BigInt(value);
  if (parsed >= 1n << 256n) throw new Error(`${label} exceeds uint256`);
  return parsed;
}

function address(value: unknown, label: string, allowZero = false): Address {
  if (typeof value !== "string") throw new Error(`${label} must be an address`);
  let normalized: Address;
  try {
    normalized = getAddress(value) as Address;
  } catch {
    throw new Error(`${label} must be a valid EVM address`);
  }
  if (!allowZero && normalized === zeroAddress) throw new Error(`${label} cannot be zero`);
  return normalized;
}

function hash(value: unknown, label: string): Hex32 {
  if (typeof value !== "string" || !/^0x[0-9a-fA-F]{64}$/.test(value)) {
    throw new Error(`${label} must be bytes32`);
  }
  const normalized = value.toLowerCase() as Hex32;
  if (normalized === `0x${"0".repeat(64)}`) throw new Error(`${label} cannot be zero`);
  return normalized;
}

function symbol(value: unknown, label: string): string {
  if (typeof value !== "string" || value.length < 1 || value.length > 32 || !/^[\x20-\x7e]+$/.test(value)) {
    throw new Error(`${label} must be 1-32 printable ASCII characters`);
  }
  return value;
}

function binding(value: unknown, label: string): AddressCodeHashBinding {
  const input = record(value, label);
  exactKeys(input, ["address", "codeHash"], label);
  return {
    address: address(input.address, `${label}.address`),
    codeHash: hash(input.codeHash, `${label}.codeHash`),
  };
}

function parsePolicy(value: unknown): RoutePolicy {
  const input = record(value, "policy");
  exactKeys(input, [
    "holderPollIntervalMs",
    "finalityBlocks",
    "cycleIntervalSeconds",
    "minimumCycleWethWei",
    "maximumInputPerTokenWei",
    "maximumPriceImpactBps",
    "maximumSlippageBps",
    "maximumQuoteAgeBlocks",
    "transactionDeadlineSeconds",
    "maximumPayoutRecipientsPerBatch",
    "maximumGasCostBpsOfCycle",
    "gasReserveMultiplierBps",
    "estimatedGasPerApproval",
    "estimatedGasPerPayoutBatch",
    "estimatedGasPerV2Buy",
    "estimatedGasPerV3Buy",
    "estimatedGasPerV4Buy",
  ], "policy");

  const holderPollIntervalMs = integer(input.holderPollIntervalMs, "policy.holderPollIntervalMs", 3_000, 3_000);
  const finalityBlocks = integer(input.finalityBlocks, "policy.finalityBlocks", 1, 1_024);
  const cycleIntervalSeconds = integer(input.cycleIntervalSeconds, "policy.cycleIntervalSeconds", 60, 86_400);
  const minimumCycleWethWei = decimal(input.minimumCycleWethWei, "policy.minimumCycleWethWei");
  const maximumInputPerTokenWei = decimal(input.maximumInputPerTokenWei, "policy.maximumInputPerTokenWei");
  const maximumPriceImpactBps = integer(
    input.maximumPriceImpactBps,
    "policy.maximumPriceImpactBps",
    1,
    MAX_IMPACT_BPS,
  );
  const maximumSlippageBps = integer(
    input.maximumSlippageBps,
    "policy.maximumSlippageBps",
    1,
    MAX_SLIPPAGE_BPS,
  );
  const maximumQuoteAgeBlocks = integer(
    input.maximumQuoteAgeBlocks,
    "policy.maximumQuoteAgeBlocks",
    1,
    MAX_QUOTE_AGE_BLOCKS,
  );
  const transactionDeadlineSeconds = integer(
    input.transactionDeadlineSeconds,
    "policy.transactionDeadlineSeconds",
    1,
    MAX_TRANSACTION_DEADLINE_SECONDS,
  );
  const maximumPayoutRecipientsPerBatch = integer(
    input.maximumPayoutRecipientsPerBatch,
    "policy.maximumPayoutRecipientsPerBatch",
    1,
    32,
  );
  const maximumGasCostBpsOfCycle = integer(
    input.maximumGasCostBpsOfCycle,
    "policy.maximumGasCostBpsOfCycle",
    1,
    2_000,
  );
  const gasReserveMultiplierBps = integer(
    input.gasReserveMultiplierBps,
    "policy.gasReserveMultiplierBps",
    10_000,
    20_000,
  );
  const estimatedGasPerApproval = integer(
    input.estimatedGasPerApproval,
    "policy.estimatedGasPerApproval",
    21_000,
    200_000,
  );
  const estimatedGasPerPayoutBatch = integer(
    input.estimatedGasPerPayoutBatch,
    "policy.estimatedGasPerPayoutBatch",
    100_000,
    2_000_000,
  );
  const estimatedGasPerV2Buy = integer(input.estimatedGasPerV2Buy, "policy.estimatedGasPerV2Buy", 100_000, 1_000_000);
  const estimatedGasPerV3Buy = integer(input.estimatedGasPerV3Buy, "policy.estimatedGasPerV3Buy", 100_000, 1_000_000);
  const estimatedGasPerV4Buy = integer(input.estimatedGasPerV4Buy, "policy.estimatedGasPerV4Buy", 100_000, 2_000_000);

  if (minimumCycleWethWei === 0n) throw new Error("policy.minimumCycleWethWei must be positive");
  if (maximumInputPerTokenWei === 0n || maximumInputPerTokenWei > MAX_INPUT_PER_LEG_WEI) {
    throw new Error("policy.maximumInputPerTokenWei must be positive and at most 0.1 WETH");
  }
  if (minimumCycleWethWei > maximumInputPerTokenWei * BigInt(ROUTE_COUNT)) {
    throw new Error("policy.minimumCycleWethWei exceeds the ten-leg input cap");
  }

  return {
    holderPollIntervalMs: holderPollIntervalMs as 3000,
    finalityBlocks,
    cycleIntervalSeconds,
    minimumCycleWethWei,
    maximumInputPerTokenWei,
    maximumPriceImpactBps,
    maximumSlippageBps,
    maximumQuoteAgeBlocks,
    transactionDeadlineSeconds,
    maximumPayoutRecipientsPerBatch,
    maximumGasCostBpsOfCycle,
    gasReserveMultiplierBps,
    estimatedGasPerApproval,
    estimatedGasPerPayoutBatch,
    estimatedGasPerV2Buy,
    estimatedGasPerV3Buy,
    estimatedGasPerV4Buy,
  };
}

function parseInfrastructure(value: unknown): PinnedInfrastructure {
  const input = record(value, "pinnedInfrastructure");
  exactKeys(input, [
    "sourceBlock",
    "weth",
    "v2Factory",
    "v2Router",
    "v3Factory",
    "v3Router",
    "v3Quoter",
    "v4PoolManager",
    "v4Quoter",
    "v4StateView",
    "v4UniversalRouter",
  ], "pinnedInfrastructure");
  const source = record(input.sourceBlock, "pinnedInfrastructure.sourceBlock");
  exactKeys(source, ["number", "hash"], "pinnedInfrastructure.sourceBlock");
  return {
    sourceBlock: {
      number: BigInt(integer(source.number, "pinnedInfrastructure.sourceBlock.number", 1, Number.MAX_SAFE_INTEGER)),
      hash: hash(source.hash, "pinnedInfrastructure.sourceBlock.hash"),
    },
    weth: binding(input.weth, "pinnedInfrastructure.weth"),
    v2Factory: binding(input.v2Factory, "pinnedInfrastructure.v2Factory"),
    v2Router: binding(input.v2Router, "pinnedInfrastructure.v2Router"),
    v3Factory: binding(input.v3Factory, "pinnedInfrastructure.v3Factory"),
    v3Router: binding(input.v3Router, "pinnedInfrastructure.v3Router"),
    v3Quoter: binding(input.v3Quoter, "pinnedInfrastructure.v3Quoter"),
    v4PoolManager: binding(input.v4PoolManager, "pinnedInfrastructure.v4PoolManager"),
    v4Quoter: binding(input.v4Quoter, "pinnedInfrastructure.v4Quoter"),
    v4StateView: binding(input.v4StateView, "pinnedInfrastructure.v4StateView"),
    v4UniversalRouter: binding(input.v4UniversalRouter, "pinnedInfrastructure.v4UniversalRouter"),
  };
}

export function deriveV4PoolId(route: Pick<V4Route, "currency0" | "currency1" | "fee" | "tickSpacing" | "hooks">): Hex32 {
  return keccak256(encodeAbiParameters(
    [
      {type: "address"},
      {type: "address"},
      {type: "uint24"},
      {type: "int24"},
      {type: "address"},
    ],
    [route.currency0, route.currency1, route.fee, route.tickSpacing, route.hooks],
  )) as Hex32;
}

function parseRoute(value: unknown, expectedSlot: number): RewardRoute {
  const input = record(value, `routes[${expectedSlot}]`);
  const venue = input.venue;
  if (venue !== "v2" && venue !== "v3" && venue !== "v4") {
    throw new Error(`routes[${expectedSlot}].venue must be v2, v3 or v4`);
  }

  const common = {
    slot: integer(input.slot, `routes[${expectedSlot}].slot`, expectedSlot, expectedSlot),
    symbol: symbol(input.symbol, `routes[${expectedSlot}].symbol`),
    token: address(input.token, `routes[${expectedSlot}].token`),
    tokenCodeHash: hash(input.tokenCodeHash, `routes[${expectedSlot}].tokenCodeHash`),
  };

  if (venue === "v2") {
    exactKeys(input, ["slot", "symbol", "token", "tokenCodeHash", "venue", "pool", "poolCodeHash", "feeBps"], `routes[${expectedSlot}]`);
    return {
      ...common,
      venue,
      pool: address(input.pool, `routes[${expectedSlot}].pool`),
      poolCodeHash: hash(input.poolCodeHash, `routes[${expectedSlot}].poolCodeHash`),
      feeBps: integer(input.feeBps, `routes[${expectedSlot}].feeBps`, 1, 1_000),
    };
  }

  if (venue === "v3") {
    const referenceKeys = ["referencePool", "referencePoolCodeHash", "referenceFee", "maximumReferenceDeviationBps"] as const;
    const referenceFieldCount = referenceKeys.filter((key) => Object.hasOwn(input, key)).length;
    if (referenceFieldCount !== 0 && referenceFieldCount !== referenceKeys.length) {
      throw new Error(`routes[${expectedSlot}] must provide every reference-pool field or none`);
    }
    exactKeys(input, [
      "slot",
      "symbol",
      "token",
      "tokenCodeHash",
      "venue",
      "pool",
      "poolCodeHash",
      "fee",
      ...(referenceFieldCount === 0 ? [] : referenceKeys),
    ], `routes[${expectedSlot}]`);
    const pool = address(input.pool, `routes[${expectedSlot}].pool`);
    const fee = integer(input.fee, `routes[${expectedSlot}].fee`, 1, 1_000_000);
    const referencePool = referenceFieldCount === 0
      ? null
      : address(input.referencePool, `routes[${expectedSlot}].referencePool`);
    const referencePoolCodeHash = referenceFieldCount === 0
      ? null
      : hash(input.referencePoolCodeHash, `routes[${expectedSlot}].referencePoolCodeHash`);
    const referenceFee = referenceFieldCount === 0
      ? null
      : integer(input.referenceFee, `routes[${expectedSlot}].referenceFee`, 1, 1_000_000);
    const maximumReferenceDeviationBps = referenceFieldCount === 0
      ? null
      : integer(input.maximumReferenceDeviationBps, `routes[${expectedSlot}].maximumReferenceDeviationBps`, 1, 100);
    if (referencePool !== null && referencePool === pool) {
      throw new Error(`routes[${expectedSlot}] reference pool must differ from the primary pool`);
    }
    if (referenceFee !== null && referenceFee === fee) {
      throw new Error(`routes[${expectedSlot}] reference fee must differ from the primary fee`);
    }
    return {
      ...common,
      venue,
      pool,
      poolCodeHash: hash(input.poolCodeHash, `routes[${expectedSlot}].poolCodeHash`),
      fee,
      referencePool,
      referencePoolCodeHash,
      referenceFee,
      maximumReferenceDeviationBps,
    };
  }

  exactKeys(input, [
    "slot",
    "symbol",
    "token",
    "tokenCodeHash",
    "venue",
    "poolId",
    "currency0",
    "currency1",
    "fee",
    "tickSpacing",
    "hooks",
    "hookCodeHash",
    "knownHookFeeBps",
  ], `routes[${expectedSlot}]`);
  const route: V4Route = {
    ...common,
    venue,
    poolId: hash(input.poolId, `routes[${expectedSlot}].poolId`),
    currency0: address(input.currency0, `routes[${expectedSlot}].currency0`, true),
    currency1: address(input.currency1, `routes[${expectedSlot}].currency1`),
    fee: integer(input.fee, `routes[${expectedSlot}].fee`, 1, 1_000_000),
    tickSpacing: integer(input.tickSpacing, `routes[${expectedSlot}].tickSpacing`, 1, 8_388_607),
    hooks: address(input.hooks, `routes[${expectedSlot}].hooks`),
    hookCodeHash: hash(input.hookCodeHash, `routes[${expectedSlot}].hookCodeHash`),
    knownHookFeeBps: integer(input.knownHookFeeBps, `routes[${expectedSlot}].knownHookFeeBps`, 0, 1_000),
  };
  if (route.currency0 !== zeroAddress) throw new Error(`routes[${expectedSlot}] v4 input currency must be native ETH`);
  if (route.currency1 !== route.token) throw new Error(`routes[${expectedSlot}] v4 currency1 must equal token`);
  if (deriveV4PoolId(route) !== route.poolId) throw new Error(`routes[${expectedSlot}] v4 poolId does not match PoolKey`);
  return route;
}

export function parseRouteConfig(value: unknown): RouteConfig {
  const input = record(value, "route config");
  exactKeys(input, ["schema", "chainId", "fundingToken", "policy", "pinnedInfrastructure", "routes"], "route config");
  if (input.schema !== ROUTE_CONFIG_SCHEMA) throw new Error(`route config schema must be ${ROUTE_CONFIG_SCHEMA}`);
  const chainId = integer(input.chainId, "chainId", ROBINHOOD_MAINNET_CHAIN_ID, ROBINHOOD_MAINNET_CHAIN_ID);
  const fundingToken = address(input.fundingToken, "fundingToken");
  const policy = parsePolicy(input.policy);
  const pinnedInfrastructure = parseInfrastructure(input.pinnedInfrastructure);
  if (fundingToken !== pinnedInfrastructure.weth.address) {
    throw new Error("fundingToken must equal pinnedInfrastructure.weth.address");
  }
  if (!Array.isArray(input.routes) || input.routes.length !== ROUTE_COUNT) {
    throw new Error(`route config must contain exactly ${ROUTE_COUNT} routes`);
  }
  const routes = input.routes.map((route, slot) => parseRoute(route, slot));
  const tokens = new Set(routes.map((route) => route.token.toLowerCase()));
  if (tokens.size !== ROUTE_COUNT) throw new Error("route tokens must be unique");
  const poolIdentities = new Set(routes.map((route) => route.venue === "v4" ? route.poolId : route.pool.toLowerCase()));
  if (poolIdentities.size !== ROUTE_COUNT) throw new Error("route pool identities must be unique");

  return {
    schema: ROUTE_CONFIG_SCHEMA,
    chainId: chainId as typeof ROBINHOOD_MAINNET_CHAIN_ID,
    fundingToken,
    policy,
    pinnedInfrastructure,
    routes,
  };
}

export async function readRouteConfigFile(path: string | URL): Promise<RouteConfig> {
  const raw = await readFile(path, "utf8");
  let parsed: unknown;
  try {
    parsed = JSON.parse(raw) as unknown;
  } catch {
    throw new Error("route config is not valid JSON");
  }
  return parseRouteConfig(parsed);
}
