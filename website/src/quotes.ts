import type { Address, Hex } from "viem";

import { BASKET_SYMBOLS, type DeploymentReceipt } from "./config";

export const QUOTE_MAX_AGE_MS = 15_000;
export const QUOTE_MAX_BLOCK_AGE = 200n;

export type TradeAction = "buy" | "sellToETH" | "redeemInKind";
export type RouteName = "pool" | "zap";

export interface CostBreakdown {
  projectFee: bigint;
  lpFee: bigint;
  underlyingFees: bigint;
  priceImpact: bigint;
  gas: bigint;
  total: bigint;
}

export type QuoteExecution =
  | { kind: "pool"; amountIn: bigint; amountOutMinimum: bigint; value: bigint }
  | {
      kind: "zapIn";
      ethSplits: readonly [bigint, bigint, bigint, bigint, bigint];
      minTokenOut: readonly [bigint, bigint, bigint, bigint, bigint];
      expectedTokenRefunds: readonly [bigint, bigint, bigint, bigint, bigint];
      minShares: bigint;
      value: bigint;
    }
  | {
      kind: "zapOut";
      shares: bigint;
      minEthPerLeg: readonly [bigint, bigint, bigint, bigint, bigint];
      minTotalEth: bigint;
    }
  | {
      kind: "redeemInKind";
      shares: bigint;
      expectedAmounts: readonly [bigint, bigint, bigint, bigint, bigint];
      minimumAmounts: readonly [bigint, bigint, bigint, bigint, bigint];
    };

export interface RouteQuote {
  route: RouteName;
  complete: boolean;
  expectedOutput: bigint;
  minimumOutput: bigint;
  quotedAtMs: number;
  blockNumber: bigint;
  blockHash: Hex;
  costs: CostBreakdown;
  failureBehavior: string;
  execution: QuoteExecution;
}

export interface SelectedQuote {
  route: RouteName | "inKind";
  expectedOutput: bigint;
  minimumOutput: bigint;
  quotedAtMs: number;
  blockNumber: bigint;
  blockHash?: Hex;
  costs: CostBreakdown;
  failureBehavior: string;
  execution: QuoteExecution;
}

export interface RedeemPreview {
  amounts: readonly [bigint, bigint, bigint, bigint, bigint];
  minimumAmounts: readonly [bigint, bigint, bigint, bigint, bigint];
  quotedAtMs: number;
  blockNumber: bigint;
  shares?: bigint;
  gasCost?: bigint;
}

export interface MarketSnapshot {
  indicativeNav: bigint;
  executableEthExit: bigint;
  executableEthExitIncludesProjectFee: boolean;
  poolMarketPrice: bigint;
  premiumDiscountBps: number;
  basket: readonly {
    symbol: (typeof BASKET_SYMBOLS)[number];
    amountPerMetf: bigint;
    startWeightBps: 2000;
    currentWeightBps: number;
  }[];
}

export interface TradeQuoteBundle {
  action: Exclude<TradeAction, "redeemInKind">;
  amountIn: bigint;
  serviceVersion: string;
  serviceIdentitySha256: string;
  serviceArtifactSha256: string;
  quotedAtMs: number;
  blockNumber: bigint;
  blockHash: Hex;
  routes: readonly RouteQuote[];
  market: MarketSnapshot | null;
}

export type QuoteState =
  | { status: "idle" }
  | { status: "loading" }
  | { status: "fresh"; routes: readonly RouteQuote[]; selected: SelectedQuote }
  | { status: "stale"; routes: readonly RouteQuote[] }
  | { status: "unavailable"; reason?: string };

export interface QuoteClock {
  nowMs: number;
  currentBlock: bigint;
}

function evidenceIsFresh(quotedAtMs: number, blockNumber: bigint, clock: QuoteClock): boolean {
  const timeAge = clock.nowMs - quotedAtMs;
  const blockAge = clock.currentBlock - blockNumber;
  return timeAge >= 0 && timeAge <= QUOTE_MAX_AGE_MS && blockAge >= 0n && blockAge <= QUOTE_MAX_BLOCK_AGE;
}

export function isQuoteFresh(quote: Pick<RouteQuote, "quotedAtMs" | "blockNumber">, clock: QuoteClock): boolean {
  return evidenceIsFresh(quote.quotedAtMs, quote.blockNumber, clock);
}

export function selectBestRoute(routes: readonly RouteQuote[], clock: QuoteClock): RouteQuote | undefined {
  const pool = routes.filter((quote) => quote.route === "pool");
  const zap = routes.filter((quote) => quote.route === "zap");
  if (pool.length !== 1 || zap.length !== 1) return undefined;
  if (!pool[0].complete || !zap[0].complete || !isQuoteFresh(pool[0], clock) || !isQuoteFresh(zap[0], clock)) {
    return undefined;
  }
  return zap[0].expectedOutput > pool[0].expectedOutput ? zap[0] : pool[0];
}

export function classifyQuoteState(input: {
  phase: "idle" | "loading" | "ready" | "error";
  action: TradeAction;
  genesisState: number | null;
  degradedPoolExit?: boolean;
  routeCapabilities?: { pool: boolean; zap: boolean };
  routes: readonly RouteQuote[];
  nowMs: number;
  currentBlock: bigint;
  redeemPreview?: RedeemPreview;
  error?: string;
}): QuoteState {
  if (input.phase === "idle") return { status: "idle" };
  if (input.phase === "loading") return { status: "loading" };
  if (input.phase === "error") return { status: "unavailable", reason: input.error };

  const clock = { nowMs: input.nowMs, currentBlock: input.currentBlock };
  if (input.action === "redeemInKind") {
    const preview = input.redeemPreview;
    if (!preview) return { status: "unavailable", reason: "On-chain redeem preview is missing" };
    if (!evidenceIsFresh(preview.quotedAtMs, preview.blockNumber, clock)) return { status: "stale", routes: [] };
    const expected = preview.amounts.reduce((sum, amount) => sum + amount, 0n);
    const minimum = preview.minimumAmounts.reduce((sum, amount) => sum + amount, 0n);
    return {
      status: "fresh",
      routes: [],
      selected: {
        route: "inKind",
        expectedOutput: expected,
        minimumOutput: minimum,
        quotedAtMs: preview.quotedAtMs,
        blockNumber: preview.blockNumber,
        costs: {
          projectFee: 0n,
          lpFee: 0n,
          underlyingFees: 0n,
          priceImpact: 0n,
          gas: preview.gasCost ?? 0n,
          total: preview.gasCost ?? 0n,
        },
        failureBehavior: "An unsettled constituent leg becomes proportional deferred claim units. A completed transfer below its per-leg 3% haircut minimum reverts the redemption.",
        execution: {
          kind: "redeemInKind",
          shares: preview.shares ?? 0n,
          expectedAmounts: preview.amounts,
          minimumAmounts: preview.minimumAmounts,
        },
      },
    };
  }

  if (input.degradedPoolExit) {
    if (input.action !== "sellToETH") {
      return { status: "unavailable", reason: "Degraded exit mode supports only pool sells" };
    }
    if (input.routes.length !== 1 || input.routes[0].route !== "pool" || !input.routes[0].complete) {
      return { status: "unavailable", reason: "Degraded exit requires exactly one complete pool route" };
    }
    if (!isQuoteFresh(input.routes[0], clock)) return { status: "stale", routes: input.routes };
    return { status: "fresh", routes: input.routes, selected: { ...input.routes[0] } };
  }

  if (input.genesisState === 7) {
    if (input.action !== "sellToETH") {
      return { status: "unavailable", reason: "Recovery supports only Zap-out sales" };
    }
    if (input.routes.length !== 1 || input.routes[0].route !== "zap" || !input.routes[0].complete) {
      return { status: "unavailable", reason: "Recovery requires exactly one complete Zap route" };
    }
    if (!isQuoteFresh(input.routes[0], clock)) return { status: "stale", routes: input.routes };
    return { status: "fresh", routes: input.routes, selected: { ...input.routes[0] } };
  }

  if (input.genesisState !== 5) {
    return { status: "unavailable", reason: "Market routes require Genesis Finalized" };
  }

  const hasBothRoutes = input.routes.filter((route) => route.route === "pool").length === 1 &&
    input.routes.filter((route) => route.route === "zap").length === 1;
  if (!hasBothRoutes || input.routes.some((route) => !route.complete)) {
    return { status: "unavailable", reason: "Both complete unsplit routes are required" };
  }
  if (input.routes.some((route) => !isQuoteFresh(route, clock))) return { status: "stale", routes: input.routes };
  const routeCapabilities = input.routeCapabilities ?? { pool: true, zap: true };
  const capableRoutes = input.routes.filter((route) => routeCapabilities[route.route]);
  const selected = capableRoutes.length === 2
    ? selectBestRoute(capableRoutes, clock)
    : capableRoutes.length === 1
      ? capableRoutes[0]
      : undefined;
  if (!selected) return { status: "unavailable", reason: "No executable route" };
  return { status: "fresh", routes: input.routes, selected: { ...selected } };
}

function object(value: unknown, label: string): Record<string, unknown> {
  if (!value || typeof value !== "object" || Array.isArray(value)) throw new Error(`${label} must be an object`);
  return value as Record<string, unknown>;
}

function exactKeys(value: Record<string, unknown>, keys: readonly string[], label: string): void {
  const present = Object.keys(value).sort();
  const expected = [...keys].sort();
  if (present.length !== expected.length || present.some((key, index) => key !== expected[index])) {
    throw new Error(`${label} must contain exactly ${keys.join(", ")}`);
  }
}

function stringValue(value: unknown, label: string): string {
  if (typeof value !== "string" || value.length === 0) throw new Error(`${label} must be a non-empty string`);
  return value;
}

function uint(value: unknown, label: string): bigint {
  const candidate = stringValue(value, label);
  if (!/^(0|[1-9][0-9]*)$/.test(candidate)) throw new Error(`${label} must be an unsigned decimal string`);
  return BigInt(candidate);
}

function safeInteger(value: unknown, label: string): number {
  if (typeof value !== "number" || !Number.isSafeInteger(value) || value < 0) {
    throw new Error(`${label} must be a non-negative safe integer`);
  }
  return value;
}

function booleanValue(value: unknown, label: string): boolean {
  if (typeof value !== "boolean") throw new Error(`${label} must be a boolean`);
  return value;
}

function address(value: unknown, label: string): Address {
  const candidate = stringValue(value, label);
  if (!/^0x[0-9a-fA-F]{40}$/.test(candidate)) throw new Error(`${label} must be an address`);
  return candidate as Address;
}

function hexData(value: unknown, label: string): Hex {
  const candidate = stringValue(value, label);
  if (!/^0x(?:[0-9a-fA-F]{2})+$/.test(candidate)) throw new Error(`${label} must be non-empty byte data`);
  return candidate as Hex;
}

function bytes32(value: unknown, label: string): Hex {
  const candidate = stringValue(value, label);
  if (!/^0x[0-9a-fA-F]{64}$/.test(candidate) || /^0x0{64}$/.test(candidate)) {
    throw new Error(`${label} must be a non-zero 32-byte hash`);
  }
  return candidate as Hex;
}

function tuple5(value: unknown, label: string): [bigint, bigint, bigint, bigint, bigint] {
  if (!Array.isArray(value) || value.length !== 5) throw new Error(`${label} must have five values`);
  return value.map((item, index) => uint(item, `${label}[${index}]`)) as [bigint, bigint, bigint, bigint, bigint];
}

function parseCosts(value: unknown, label: string): CostBreakdown {
  const input = object(value, label);
  exactKeys(input, ["projectFee", "lpFee", "underlyingFees", "priceImpact", "gas", "total"], label);
  const costs = {
    projectFee: uint(input.projectFee, `${label}.projectFee`),
    lpFee: uint(input.lpFee, `${label}.lpFee`),
    underlyingFees: uint(input.underlyingFees, `${label}.underlyingFees`),
    priceImpact: uint(input.priceImpact, `${label}.priceImpact`),
    gas: uint(input.gas, `${label}.gas`),
    total: uint(input.total, `${label}.total`),
  };
  const computed = costs.projectFee + costs.lpFee + costs.underlyingFees + costs.priceImpact + costs.gas;
  if (costs.total !== computed) throw new Error(`${label}.total must equal the five disclosed cost classes`);
  return costs;
}

function parseRoute(
  value: unknown,
  receipt: DeploymentReceipt,
  action: Exclude<TradeAction, "redeemInKind">,
  amountIn: bigint,
  quotedAtMs: number,
  blockNumber: bigint,
  blockHash: Hex,
  label: string,
): RouteQuote {
  const input = object(value, label);
  exactKeys(input, ["route", "complete", "expectedOutput", "minimumOutput", "costs", "failureBehavior", "execution"], label);
  if (input.route !== "pool" && input.route !== "zap") throw new Error(`${label}.route is invalid`);
  if (input.complete !== true) throw new Error(`${label} must be a complete unsplit quote`);
  const expectedOutput = uint(input.expectedOutput, `${label}.expectedOutput`);
  const minimumOutput = uint(input.minimumOutput, `${label}.minimumOutput`);
  if (expectedOutput === 0n || minimumOutput === 0n) throw new Error(`${label} must disclose a positive output and minimum`);
  if (minimumOutput > expectedOutput) throw new Error(`${label}.minimumOutput exceeds expected output`);
  const failureBehavior = stringValue(input.failureBehavior, `${label}.failureBehavior`);
  const executionInput = object(input.execution, `${label}.execution`);
  let execution: QuoteExecution;

  if (input.route === "pool") {
    exactKeys(executionInput, ["kind", "amountIn", "amountOutMinimum", "value"], `${label}.execution`);
    if (executionInput.kind !== "pool") throw new Error(`${label} pool quote must carry pool execution`);
    const poolAmountIn = uint(executionInput.amountIn, `${label}.execution.amountIn`);
    const amountOutMinimum = uint(executionInput.amountOutMinimum, `${label}.execution.amountOutMinimum`);
    execution = {
      kind: "pool",
      amountIn: poolAmountIn,
      amountOutMinimum,
      value: uint(executionInput.value, `${label}.execution.value`),
    };
    if (
      execution.amountIn !== amountIn ||
      execution.amountOutMinimum !== minimumOutput ||
      (action === "buy" && execution.value !== amountIn) ||
      (action === "sellToETH" && execution.value !== 0n)
    ) {
      throw new Error(`${label} pool execution does not match the input, action and disclosed minimum`);
    }
  } else if (action === "buy") {
    exactKeys(executionInput, ["kind", "ethSplits", "minTokenOut", "expectedTokenRefunds", "minShares", "value"], `${label}.execution`);
    if (executionInput.kind !== "zapIn") throw new Error(`${label} buy Zap quote must carry zapIn execution`);
    const valueIn = uint(executionInput.value, `${label}.execution.value`);
    const ethSplits = tuple5(executionInput.ethSplits, `${label}.execution.ethSplits`);
    const minTokenOut = tuple5(executionInput.minTokenOut, `${label}.execution.minTokenOut`);
    const expectedTokenRefunds = tuple5(executionInput.expectedTokenRefunds, `${label}.execution.expectedTokenRefunds`);
    if (ethSplits.some((amount) => amount === 0n) || minTokenOut.some((amount) => amount === 0n)) {
      throw new Error(`${label} Zap-in requires a positive minimum and split for every leg`);
    }
    const splitTotal = ethSplits.reduce((sum, amount) => sum + amount, 0n);
    const projectFee = (valueIn * 100n) / 10_000n;
    if (valueIn !== amountIn || splitTotal !== valueIn - projectFee) {
      throw new Error(`${label} Zap-in split is not bound to input less the one-percent fee`);
    }
    execution = {
      kind: "zapIn",
      ethSplits,
      minTokenOut,
      expectedTokenRefunds,
      minShares: uint(executionInput.minShares, `${label}.execution.minShares`),
      value: valueIn,
    };
    if (execution.minShares !== minimumOutput) throw new Error(`${label} Zap-in contract minimum does not match disclosure`);
  } else {
    exactKeys(executionInput, ["kind", "shares", "minEthPerLeg", "minTotalEth"], `${label}.execution`);
    if (executionInput.kind !== "zapOut") throw new Error(`${label} sell Zap quote must carry zapOut execution`);
    const minEthPerLeg = tuple5(executionInput.minEthPerLeg, `${label}.execution.minEthPerLeg`);
    if (minEthPerLeg.some((amount) => amount === 0n)) throw new Error(`${label} Zap-out requires a positive minimum for every leg`);
    execution = {
      kind: "zapOut",
      shares: uint(executionInput.shares, `${label}.execution.shares`),
      minEthPerLeg,
      minTotalEth: uint(executionInput.minTotalEth, `${label}.execution.minTotalEth`),
    };
    if (execution.shares !== amountIn || execution.minTotalEth !== minimumOutput) {
      throw new Error(`${label} Zap-out execution does not match input and disclosed minimum`);
    }
  }

  return {
    route: input.route,
    complete: true,
    expectedOutput,
    minimumOutput,
    quotedAtMs,
    blockNumber,
    blockHash,
    costs: parseCosts(input.costs, `${label}.costs`),
    failureBehavior,
    execution,
  };
}

function parseMarket(value: unknown): MarketSnapshot {
  const input = object(value, "market");
  exactKeys(input, ["indicativeNav", "executableEthExit", "executableEthExitIncludesProjectFee", "poolMarketPrice", "premiumDiscountBps", "basket"], "market");
  if (!Array.isArray(input.basket) || input.basket.length !== BASKET_SYMBOLS.length) {
    throw new Error("market.basket must contain the five constituents");
  }
  const basket = input.basket.map((value, index) => {
    const item = object(value, `market.basket[${index}]`);
    exactKeys(item, ["symbol", "amountPerMetf", "startWeightBps", "currentWeightBps"], `market.basket[${index}]`);
    if (item.symbol !== BASKET_SYMBOLS[index]) throw new Error("Market basket order does not match the receipt");
    const startWeightBps = safeInteger(item.startWeightBps, `market.basket[${index}].startWeightBps`);
    const currentWeightBps = safeInteger(item.currentWeightBps, `market.basket[${index}].currentWeightBps`);
    if (startWeightBps !== 2000 || currentWeightBps > 10_000) throw new Error("Market basket weights are invalid");
    return {
      symbol: BASKET_SYMBOLS[index],
      amountPerMetf: uint(item.amountPerMetf, `market.basket[${index}].amountPerMetf`),
      startWeightBps: 2000 as const,
      currentWeightBps,
    };
  });
  if (basket.reduce((sum, item) => sum + item.currentWeightBps, 0) !== 10_000) {
    throw new Error("Current basket weights must total 100 percent");
  }
  const premiumDiscountBps = input.premiumDiscountBps;
  if (typeof premiumDiscountBps !== "number" || !Number.isSafeInteger(premiumDiscountBps)) {
    throw new Error("market.premiumDiscountBps must be an integer");
  }
  return {
    indicativeNav: uint(input.indicativeNav, "market.indicativeNav"),
    executableEthExit: uint(input.executableEthExit, "market.executableEthExit"),
    executableEthExitIncludesProjectFee: booleanValue(
      input.executableEthExitIncludesProjectFee,
      "market.executableEthExitIncludesProjectFee",
    ),
    poolMarketPrice: uint(input.poolMarketPrice, "market.poolMarketPrice"),
    premiumDiscountBps,
    basket,
  };
}

export function parseTradeQuoteBundle(
  value: unknown,
  receipt: DeploymentReceipt,
  action: Exclude<TradeAction, "redeemInKind">,
  amountIn: bigint,
  genesisState: number | null,
  degradedPoolExit = false,
): TradeQuoteBundle {
  const input = object(value, "quote bundle");
  if (degradedPoolExit && action !== "sellToETH") throw new Error("Degraded exit supports only pool sells");
  if (!degradedPoolExit && genesisState === 7 && action !== "sellToETH") {
    throw new Error("Recovery supports only sellToETH Zap quotes");
  }
  if (!degradedPoolExit && genesisState !== 5 && genesisState !== 7) {
    throw new Error("Market quotes require Genesis Finalized or Recovery");
  }
  exactKeys(input, [
    "schemaVersion",
    "chainId",
    "serviceVersion",
    "serviceIdentitySha256",
    "serviceArtifactSha256",
    "action",
    "amountIn",
    ...(degradedPoolExit ? [] : ["routeHash"]),
    "poolId",
    "quotedAtMs",
    "blockNumber",
    "blockHash",
    "routes",
    "market",
  ], "quote bundle");
  if (input.schemaVersion !== 1) throw new Error("Unsupported quote schema");
  if (input.chainId !== receipt.chainId) throw new Error("Quote chain does not match deployment receipt");
  if (input.serviceVersion !== receipt.quoteService.serviceVersion) {
    throw new Error("Quote service version does not match deployment receipt");
  }
  if (input.serviceIdentitySha256 !== receipt.quoteService.serviceIdentitySha256) {
    throw new Error("Quote service identity does not match deployment receipt");
  }
  if (input.serviceArtifactSha256 !== receipt.quoteService.serviceArtifactSha256) {
    throw new Error("Quote service artifact does not match deployment receipt");
  }
  if (input.action !== action) throw new Error("Quote action does not match request");
  if (uint(input.amountIn, "quote input amount") !== amountIn) throw new Error("Quote input amount does not match request");
  if (!degradedPoolExit && input.routeHash !== receipt.routeHash) {
    throw new Error("Quote route hash does not match deployment receipt");
  }
  if (input.poolId !== receipt.canonicalPoolKey.poolId) throw new Error("Quote pool ID does not match deployment receipt");
  const quotedAtMs = safeInteger(input.quotedAtMs, "quotedAtMs");
  const blockNumber = uint(input.blockNumber, "blockNumber");
  const blockHash = bytes32(input.blockHash, "blockHash");
  if (!Array.isArray(input.routes)) throw new Error("quote bundle routes must be an array");
  if (degradedPoolExit && input.routes.length !== 1) {
    throw new Error("Degraded exit quote bundle needs exactly one pool route");
  }
  if (!degradedPoolExit && genesisState === 7 && input.routes.length !== 1) {
    throw new Error("Recovery quote bundle needs exactly one Zap route");
  }
  if (!degradedPoolExit && genesisState === 5 && input.routes.length !== 2) {
    throw new Error("Quote bundle needs exactly two routes");
  }
  const routes = input.routes.map((route, index) =>
    parseRoute(route, receipt, action, amountIn, quotedAtMs, blockNumber, blockHash, `routes[${index}]`),
  );
  if (degradedPoolExit && (routes.length !== 1 || routes[0].route !== "pool")) {
    throw new Error("Degraded exit quote bundle needs exactly one pool route");
  }
  if (!degradedPoolExit && genesisState === 7 && (routes.length !== 1 || routes[0].route !== "zap")) {
    throw new Error("Recovery quote bundle needs exactly one Zap route");
  }
  if (!degradedPoolExit && genesisState === 5 && (
    routes[0].route === routes[1].route ||
    !routes.some((route) => route.route === "pool") ||
    !routes.some((route) => route.route === "zap")
  )) {
    throw new Error("Quote bundle needs one pool and one Zap route");
  }
  const marketUnavailable = degradedPoolExit || genesisState === 7;
  if (marketUnavailable && input.market !== null) {
    throw new Error("Recovery and degraded exits must not fabricate market telemetry");
  }
  const market = marketUnavailable ? null : parseMarket(input.market);
  return {
    action,
    amountIn,
    serviceVersion: receipt.quoteService.serviceVersion,
    serviceIdentitySha256: receipt.quoteService.serviceIdentitySha256,
    serviceArtifactSha256: receipt.quoteService.serviceArtifactSha256,
    quotedAtMs,
    blockNumber,
    blockHash,
    routes,
    market,
  };
}

export async function fetchTradeQuoteBundle(input: {
  receipt: DeploymentReceipt;
  action: Exclude<TradeAction, "redeemInKind">;
  amountIn: bigint;
  genesisState: number | null;
  degradedPoolExit?: boolean;
  account: Address;
  fetcher?: typeof fetch;
  signal?: AbortSignal;
}): Promise<TradeQuoteBundle> {
  const fetcher = input.fetcher ?? fetch;
  const response = await fetcher(input.receipt.quoteService.endpoint, {
    method: "POST",
    cache: "no-store",
    signal: input.signal,
    headers: { "content-type": "application/json", accept: "application/json" },
    body: JSON.stringify({
      schemaVersion: 1,
      chainId: input.receipt.chainId,
      account: input.account,
      action: input.action,
      amountIn: input.amountIn.toString(),
      genesisState: input.genesisState,
      degradedPoolExit: input.degradedPoolExit ?? false,
      routeHash: input.degradedPoolExit ? undefined : input.receipt.routeHash,
      poolId: input.receipt.canonicalPoolKey.poolId,
      serviceVersion: input.receipt.quoteService.serviceVersion,
      serviceIdentitySha256: input.receipt.quoteService.serviceIdentitySha256,
      serviceArtifactSha256: input.receipt.quoteService.serviceArtifactSha256,
    }),
  });
  if (!response.ok) throw new Error(`Quote service unavailable (${response.status})`);
  return parseTradeQuoteBundle(
    await response.json(),
    input.receipt,
    input.action,
    input.amountIn,
    input.genesisState,
    input.degradedPoolExit ?? false,
  );
}
