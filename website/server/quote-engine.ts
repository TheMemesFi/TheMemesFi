import type { Address, Hex } from "viem";

export const QUOTE_SCHEMA_VERSION = 1 as const;
export const PROJECT_FEE_BPS = 100n;
export const BPS_DENOMINATOR = 10_000n;
export const FEE_DENOMINATOR = 1_000_000n;
export const POOL_LP_FEE_PIPS = 3_000n;
export const SLIPPAGE_BPS = 300n;
export const METF_UNIT = 10n ** 18n;
export const SEARCH_EXPANSIONS = 12;
// Twenty-four bisections leave less than 0.000006% of a one-doubling search
// interval while keeping the receipt inside the UI's short freshness window.
export const SEARCH_ITERATIONS = 24;
export const DEFAULT_QUOTE_DEADLINE_MS = 8_000;
export const MAX_PINNED_HEAD_AGE_MS = 10_000;

export type QuoteAction = "buy" | "sellToETH";
export type RouteVenue = "v2" | "v3";
export type QuoteRuntimeScope = "pool-only" | "zap-only" | "full";

export interface QuoteServiceIdentity {
  serviceVersion: string;
  serviceIdentitySha256: string;
  serviceArtifactSha256: string;
}

export interface QuoteEngineRequest extends QuoteServiceIdentity {
  schemaVersion: 1;
  chainId: 4663 | 46630;
  account: Address;
  action: QuoteAction;
  amountIn: bigint;
  genesisState: number | null;
  degradedPoolExit: boolean;
  routeHash?: Hex;
  poolId: Hex;
}

export interface CanonicalUnderlyingRoute {
  index: number;
  token: Address;
  venue: RouteVenue;
  router: Address;
  factory: Address;
  pool: Address;
  fee: number;
  poolCodehash: Hex;
}

export interface QuoteEngineDeployment {
  chainId: 4663 | 46630;
  routeHash: Hex;
  poolId: Hex;
  metf: Address;
  vault: Address;
  zapRouter: Address;
  feeCollector: Address;
  feeHook: Address;
  poolManager: Address;
  v4Quoter: Address;
  weth: Address;
  tokens: readonly [Address, Address, Address, Address, Address];
  routes: readonly [
    CanonicalUnderlyingRoute,
    CanonicalUnderlyingRoute,
    CanonicalUnderlyingRoute,
    CanonicalUnderlyingRoute,
    CanonicalUnderlyingRoute,
  ];
}

export interface QuoteGasPolicy {
  poolRouterOverhead: bigint;
  zapInBase: bigint;
  zapOutBase: bigint;
  v2Leg: bigint;
}

export const DEFAULT_GAS_POLICY: QuoteGasPolicy = Object.freeze({
  poolRouterOverhead: 280_000n,
  zapInBase: 850_000n,
  zapOutBase: 1_300_000n,
  v2Leg: 180_000n,
});

export interface ProtocolQuote {
  amount: bigint;
  gasEstimate: bigint;
}

export interface MintState {
  balances: readonly [bigint, bigint, bigint, bigint, bigint];
  effectiveSupplies: readonly [bigint, bigint, bigint, bigint, bigint];
}

export interface MintPreview {
  shares: bigint;
  usedAmounts: readonly [bigint, bigint, bigint, bigint, bigint];
}

/**
 * Every read made through this object MUST use blockNumber. Implementations must
 * reject archive/RPC responses that cannot honor the pinned block.
 */
export interface PinnedQuoteSource {
  readonly blockNumber: bigint;
  readonly blockHash: Hex;
  readonly timestampMs: number;
  readonly gasPrice: bigint;
  projectFeeBps(): Promise<bigint>;
  quoteV4ExactInput(amountIn: bigint, zeroForOne: boolean): Promise<ProtocolQuote>;
  quoteUnderlyingExactInput(
    route: CanonicalUnderlyingRoute,
    amountIn: bigint,
    direction: "buy" | "sell",
  ): Promise<ProtocolQuote>;
  quoteUnderlyingExactOutput(route: CanonicalUnderlyingRoute, amountOut: bigint): Promise<ProtocolQuote>;
  mintState(): Promise<MintState>;
  previewMint(received: readonly [bigint, bigint, bigint, bigint, bigint]): Promise<MintPreview>;
  previewRedeem(shares: bigint): Promise<readonly [bigint, bigint, bigint, bigint, bigint]>;
}

export interface QuoteSourceFactory {
  open(
    deployment: QuoteEngineDeployment,
    scope: QuoteRuntimeScope,
    signal?: AbortSignal,
  ): Promise<PinnedQuoteSource>;
}

interface CostBreakdown {
  projectFee: bigint;
  lpFee: bigint;
  underlyingFees: bigint;
  priceImpact: bigint;
  gas: bigint;
  total: bigint;
}

interface RouteQuoteJson {
  route: "pool" | "zap";
  complete: true;
  expectedOutput: string;
  minimumOutput: string;
  costs: Record<keyof CostBreakdown, string>;
  failureBehavior: string;
  execution: Record<string, unknown>;
}

export interface QuoteBundleJson extends QuoteServiceIdentity {
  schemaVersion: 1;
  chainId: 4663 | 46630;
  action: QuoteAction;
  amountIn: string;
  routeHash?: Hex;
  poolId: Hex;
  quotedAtMs: number;
  blockNumber: string;
  blockHash: Hex;
  routes: readonly RouteQuoteJson[];
  market: null | {
    indicativeNav: string;
    executableEthExit: string;
    executableEthExitIncludesProjectFee: true;
    poolMarketPrice: string;
    premiumDiscountBps: number;
    basket: readonly {
      symbol: "CASHCAT" | "DIH" | "ARROW" | "MARIAN" | "4663";
      amountPerMetf: string;
      startWeightBps: 2000;
      currentWeightBps: number;
    }[];
  };
}

export interface QuoteEngineOptions {
  deadlineMs?: number;
  nowMs?: () => number;
}

const SYMBOLS = ["CASHCAT", "DIH", "ARROW", "MARIAN", "4663"] as const;

function assert(condition: unknown, message: string): asserts condition {
  if (!condition) throw new Error(message);
}

function minimumAfterSlippage(value: bigint): bigint {
  const result = (value * (BPS_DENOMINATOR - SLIPPAGE_BPS)) / BPS_DENOMINATOR;
  assert(result > 0n, "Quote output is too small for a positive three-percent minimum");
  return result;
}

function projectFee(gross: bigint, bps: bigint): bigint {
  return (gross * bps) / BPS_DENOMINATOR;
}

function grossFromNet(net: bigint, bps: bigint): bigint {
  if (bps === 0n) return net;
  assert(bps < BPS_DENOMINATOR, "Project fee must remain below 100 percent");
  let gross = (net * BPS_DENOMINATOR + (BPS_DENOMINATOR - bps) - 1n) / (BPS_DENOMINATOR - bps);
  while (gross - projectFee(gross, bps) < net) gross += 1n;
  while (gross > 0n && gross - 1n - projectFee(gross - 1n, bps) >= net) gross -= 1n;
  return gross;
}

function routeFeePips(route: CanonicalUnderlyingRoute): bigint {
  return route.venue === "v2" ? POOL_LP_FEE_PIPS : BigInt(route.fee);
}

function feeInputEstimate(amountIn: bigint, feePips: bigint): bigint {
  return (amountIn * feePips) / FEE_DENOMINATOR;
}

function feeOutputEquivalent(amountOut: bigint, feePips: bigint): bigint {
  if (feePips === 0n) return 0n;
  assert(feePips < FEE_DENOMINATOR, "Route fee must remain below 100 percent");
  return (amountOut * feePips) / (FEE_DENOMINATOR - feePips);
}

function quoteProbeAmount(amountIn: bigint): bigint {
  const probe = amountIn / 1_000n;
  return probe > 0n ? probe : 1n;
}

function buyImpactEstimate(
  grossInput: bigint,
  ethCostBasis: bigint,
  actualOut: bigint,
  probeInput: bigint,
  probeOut: bigint,
): bigint {
  assert(actualOut > 0n && probeOut > 0n, "Protocol quote returned zero output");
  const linearOut = (probeOut * grossInput) / probeInput;
  if (linearOut <= actualOut || linearOut === 0n) return 0n;
  return (ethCostBasis * (linearOut - actualOut)) / linearOut;
}

function sellImpactEstimate(actualOut: bigint, amountIn: bigint, probeOut: bigint, probeInput: bigint): bigint {
  assert(actualOut > 0n && probeOut > 0n, "Protocol quote returned zero output");
  const linearOut = (probeOut * amountIn) / probeInput;
  return linearOut > actualOut ? linearOut - actualOut : 0n;
}

function makeCosts(input: Omit<CostBreakdown, "total">): CostBreakdown {
  return { ...input, total: input.projectFee + input.lpFee + input.underlyingFees + input.priceImpact + input.gas };
}

function costsJson(costs: CostBreakdown): Record<keyof CostBreakdown, string> {
  return {
    projectFee: costs.projectFee.toString(),
    lpFee: costs.lpFee.toString(),
    underlyingFees: costs.underlyingFees.toString(),
    priceImpact: costs.priceImpact.toString(),
    gas: costs.gas.toString(),
    total: costs.total.toString(),
  };
}

function tupleStrings(values: readonly bigint[]): [string, string, string, string, string] {
  assert(values.length === 5, "Expected exactly five values");
  return values.map((value) => value.toString()) as [string, string, string, string, string];
}

function sum(values: readonly bigint[]): bigint {
  return values.reduce((total, value) => total + value, 0n);
}

function validateDeployment(deployment: QuoteEngineDeployment): void {
  assert(deployment.routes.length === 5 && deployment.tokens.length === 5, "Quote deployment needs five routes and tokens");
  const routeTokens = new Set<string>();
  deployment.routes.forEach((route, index) => {
    assert(route.index === index, "Canonical route index/order mismatch");
    assert(route.token.toLowerCase() === deployment.tokens[index].toLowerCase(), "Canonical route token mismatch");
    assert(route.venue === "v2" || route.venue === "v3", "Canonical route venue is unsupported");
    assert(route.venue === "v2" ? route.fee === 0 : route.fee > 0, "Canonical route fee is inconsistent with venue");
    const normalized = route.token.toLowerCase();
    assert(!routeTokens.has(normalized), "Canonical route token is duplicated");
    routeTokens.add(normalized);
  });
}

function validateRequest(request: QuoteEngineRequest, deployment: QuoteEngineDeployment, identity: QuoteServiceIdentity): void {
  assert(request.schemaVersion === QUOTE_SCHEMA_VERSION, "Unsupported quote request schema");
  assert(request.chainId === deployment.chainId, "Quote request chain does not match deployment");
  assert(request.poolId.toLowerCase() === deployment.poolId.toLowerCase(), "Quote request pool does not match deployment");
  assert(request.amountIn > 0n, "Quote amount must be positive");
  assert(request.serviceVersion === identity.serviceVersion, "Quote service version mismatch");
  assert(request.serviceIdentitySha256 === identity.serviceIdentitySha256, "Quote service identity mismatch");
  assert(request.serviceArtifactSha256 === identity.serviceArtifactSha256, "Quote service artifact mismatch");

  if (request.degradedPoolExit) {
    assert(request.action === "sellToETH", "Degraded mode supports only pool sells");
    return;
  }
  assert(request.routeHash?.toLowerCase() === deployment.routeHash.toLowerCase(), "Quote request route hash mismatch");
  if (request.genesisState === 7) {
    assert(request.action === "sellToETH", "Recovery supports only Zap-out");
    return;
  }
  assert(request.genesisState === 5, "Market quotes require Finalized or Recovery");
}

function requiredTokensForShares(shares: bigint, state: MintState): [bigint, bigint, bigint, bigint, bigint] {
  return state.balances.map((balance, index) => {
    const numerator = shares * (balance + 1n);
    const denominator = state.effectiveSupplies[index] + 1n;
    return (numerator + denominator - 1n) / denominator;
  }) as [bigint, bigint, bigint, bigint, bigint];
}

async function exactOutputCosts(
  source: PinnedQuoteSource,
  deployment: QuoteEngineDeployment,
  shares: bigint,
  state: MintState,
): Promise<[bigint, bigint, bigint, bigint, bigint]> {
  const required = requiredTokensForShares(shares, state);
  const costs = await Promise.all(required.map((amount, index) =>
    source.quoteUnderlyingExactOutput(deployment.routes[index], amount).then((quote) => quote.amount)
  ));
  assert(costs.every((value) => value > 0n), "Exact-output route returned zero input");
  return costs as [bigint, bigint, bigint, bigint, bigint];
}

async function findBoundedShares(
  source: PinnedQuoteSource,
  deployment: QuoteEngineDeployment,
  state: MintState,
  initialShares: bigint,
  netEth: bigint,
): Promise<{ shares: bigint; costs: [bigint, bigint, bigint, bigint, bigint] }> {
  assert(initialShares > 0n, "Initial proportional mint quote returned zero shares");
  let low = initialShares;
  let lowCosts = await exactOutputCosts(source, deployment, low, state);
  assert(sum(lowCosts) <= netEth, "Equal-split mint is not reproducible through exact-output quotes");

  let high = low * 2n;
  if (high <= low) high = low + 1n;
  let bounded = false;
  for (let expansion = 0; expansion < SEARCH_EXPANSIONS; expansion += 1) {
    const highCosts = await exactOutputCosts(source, deployment, high, state);
    if (sum(highCosts) > netEth) {
      bounded = true;
      break;
    }
    low = high;
    lowCosts = highCosts;
    high *= 2n;
  }
  assert(bounded, "Proportional exact-output search did not find a safe upper bound");

  for (let iteration = 0; iteration < SEARCH_ITERATIONS && high - low > 1n; iteration += 1) {
    const middle = low + (high - low) / 2n;
    const middleCosts = await exactOutputCosts(source, deployment, middle, state);
    if (sum(middleCosts) <= netEth) {
      low = middle;
      lowCosts = middleCosts;
    } else {
      high = middle;
    }
  }
  return { shares: low, costs: lowCosts };
}

function distributeRemainder(costs: readonly bigint[], total: bigint): [bigint, bigint, bigint, bigint, bigint] {
  const base = sum(costs);
  assert(base > 0n && base <= total, "Invalid exact-output cost basis");
  const remainder = total - base;
  const splits = costs.map((cost) => cost + (remainder * cost) / base);
  let assigned = sum(splits);
  for (let index = 0; assigned < total; index = (index + 1) % 5) {
    splits[index] += 1n;
    assigned += 1n;
  }
  assert(sum(splits) === total && splits.every((value) => value > 0n), "Final ETH split is invalid");
  return splits as [bigint, bigint, bigint, bigint, bigint];
}

async function poolQuote(
  source: PinnedQuoteSource,
  request: QuoteEngineRequest,
  feeBps: bigint,
  gasPolicy: QuoteGasPolicy,
): Promise<RouteQuoteJson> {
  const zeroForOne = request.action === "buy";
  const quote = await source.quoteV4ExactInput(request.amountIn, zeroForOne);
  assert(quote.amount > 0n, "Canonical v4 quote returned zero output");
  const probeInput = quoteProbeAmount(request.amountIn);
  const probe = await source.quoteV4ExactInput(probeInput, zeroForOne);

  let projectFeeAmount: bigint;
  let lpFee: bigint;
  let impact: bigint;
  if (request.action === "buy") {
    projectFeeAmount = projectFee(request.amountIn, feeBps);
    const ammInput = request.amountIn - projectFeeAmount;
    lpFee = feeInputEstimate(ammInput, POOL_LP_FEE_PIPS);
    impact = buyImpactEstimate(request.amountIn, ammInput - lpFee, quote.amount, probeInput, probe.amount);
  } else {
    const grossNative = grossFromNet(quote.amount, feeBps);
    projectFeeAmount = grossNative - quote.amount;
    lpFee = feeOutputEquivalent(grossNative, POOL_LP_FEE_PIPS);
    impact = sellImpactEstimate(quote.amount, request.amountIn, probe.amount, probeInput);
  }
  const costs = makeCosts({
    projectFee: projectFeeAmount,
    lpFee,
    underlyingFees: 0n,
    priceImpact: impact,
    gas: (quote.gasEstimate + gasPolicy.poolRouterOverhead) * source.gasPrice,
  });
  const minimum = minimumAfterSlippage(quote.amount);
  return {
    route: "pool",
    complete: true,
    expectedOutput: quote.amount.toString(),
    minimumOutput: minimum.toString(),
    costs: costsJson(costs),
    failureBehavior: "The complete exact-input canonical-pool swap reverts if its three-percent minimum is not met.",
    execution: {
      kind: "pool",
      amountIn: request.amountIn.toString(),
      amountOutMinimum: minimum.toString(),
      value: request.action === "buy" ? request.amountIn.toString() : "0",
    },
  };
}

async function zapInQuote(
  source: PinnedQuoteSource,
  deployment: QuoteEngineDeployment,
  request: QuoteEngineRequest,
  gasPolicy: QuoteGasPolicy,
): Promise<RouteQuoteJson> {
  const fee = projectFee(request.amountIn, PROJECT_FEE_BPS);
  const netEth = request.amountIn - fee;
  assert(netEth >= 5n, "Zap-in amount is too small for five positive route legs");

  const equalSplits = [0n, 1n, 2n, 3n, 4n].map((index) => netEth / 5n + (index < Number(netEth % 5n) ? 1n : 0n)) as
    [bigint, bigint, bigint, bigint, bigint];
  const equalQuotes = await Promise.all(equalSplits.map((split, index) =>
    source.quoteUnderlyingExactInput(deployment.routes[index], split, "buy")
  ));
  const equalReceived = equalQuotes.map((quote) => quote.amount) as [bigint, bigint, bigint, bigint, bigint];
  assert(equalReceived.every((value) => value > 0n), "Equal-split route returned zero constituent output");
  const initialPreview = await source.previewMint(equalReceived);
  const state = await source.mintState();
  const bounded = await findBoundedShares(source, deployment, state, initialPreview.shares, netEth);
  const ethSplits = distributeRemainder(bounded.costs, netEth);
  const finalQuotes = await Promise.all(ethSplits.map((split, index) =>
    source.quoteUnderlyingExactInput(deployment.routes[index], split, "buy")
  ));
  const received = finalQuotes.map((quote) => quote.amount) as [bigint, bigint, bigint, bigint, bigint];
  assert(received.every((value) => value > 0n), "Zap-in route returned zero constituent output");
  const preview = await source.previewMint(received);
  assert(preview.shares >= bounded.shares && preview.shares > 0n, "Final proportional mint preview regressed below the bounded quote");
  assert(preview.usedAmounts.every((amount, index) => amount > 0n && amount <= received[index]), "Vault mint preview returned invalid used amounts");
  const expectedTokenRefunds = received.map((amount, index) => amount - preview.usedAmounts[index]) as
    [bigint, bigint, bigint, bigint, bigint];

  const minTokenOut = received.map(minimumAfterSlippage) as [bigint, bigint, bigint, bigint, bigint];
  const minShares = minimumAfterSlippage(preview.shares);
  const probes = await Promise.all(ethSplits.map((split, index) =>
    source.quoteUnderlyingExactInput(deployment.routes[index], quoteProbeAmount(split), "buy")
  ));
  let underlyingFees = 0n;
  let impact = 0n;
  let quoteGas = 0n;
  for (let index = 0; index < 5; index += 1) {
    const routeFee = routeFeePips(deployment.routes[index]);
    underlyingFees += feeInputEstimate(ethSplits[index], routeFee);
    const probeInput = quoteProbeAmount(ethSplits[index]);
    impact += buyImpactEstimate(
      ethSplits[index],
      ethSplits[index] - feeInputEstimate(ethSplits[index], routeFee),
      received[index],
      probeInput,
      probes[index].amount,
    );
    quoteGas += finalQuotes[index].gasEstimate || gasPolicy.v2Leg;
  }
  const costs = makeCosts({
    projectFee: fee,
    lpFee: 0n,
    underlyingFees,
    priceImpact: impact,
    gas: (quoteGas + gasPolicy.zapInBase) * source.gasPrice,
  });

  return {
    route: "zap",
    complete: true,
    expectedOutput: preview.shares.toString(),
    minimumOutput: minShares.toString(),
    costs: costsJson(costs),
    failureBehavior: "All five constituent buys and the proportional Vault mint execute atomically or the entire Zap reverts.",
    execution: {
      kind: "zapIn",
      ethSplits: tupleStrings(ethSplits),
      minTokenOut: tupleStrings(minTokenOut),
      minShares: minShares.toString(),
      expectedTokenRefunds: tupleStrings(expectedTokenRefunds),
      value: request.amountIn.toString(),
    },
  };
}

async function zapOutQuote(
  source: PinnedQuoteSource,
  deployment: QuoteEngineDeployment,
  request: QuoteEngineRequest,
  gasPolicy: QuoteGasPolicy,
): Promise<RouteQuoteJson> {
  const amounts = await source.previewRedeem(request.amountIn);
  assert(amounts.every((value) => value > 0n), "Zap-out preview needs five positive constituent legs");
  const legQuotes = await Promise.all(amounts.map((amount, index) =>
    source.quoteUnderlyingExactInput(deployment.routes[index], amount, "sell")
  ));
  const grossLegs = legQuotes.map((quote) => quote.amount) as [bigint, bigint, bigint, bigint, bigint];
  assert(grossLegs.every((value) => value > 0n), "Zap-out route returned zero ETH output");
  const grossEth = sum(grossLegs);
  const fee = projectFee(grossEth, PROJECT_FEE_BPS);
  const netEth = grossEth - fee;
  const minEthPerLeg = grossLegs.map(minimumAfterSlippage) as [bigint, bigint, bigint, bigint, bigint];
  const minTotalEth = minimumAfterSlippage(netEth);

  const probes = await Promise.all(amounts.map((amount, index) =>
    source.quoteUnderlyingExactInput(deployment.routes[index], quoteProbeAmount(amount), "sell")
  ));
  let underlyingFees = 0n;
  let impact = 0n;
  let quoteGas = 0n;
  for (let index = 0; index < 5; index += 1) {
    const routeFee = routeFeePips(deployment.routes[index]);
    underlyingFees += feeOutputEquivalent(grossLegs[index], routeFee);
    const probeInput = quoteProbeAmount(amounts[index]);
    impact += sellImpactEstimate(grossLegs[index], amounts[index], probes[index].amount, probeInput);
    quoteGas += legQuotes[index].gasEstimate || gasPolicy.v2Leg;
  }
  const costs = makeCosts({
    projectFee: fee,
    lpFee: 0n,
    underlyingFees,
    priceImpact: impact,
    gas: (quoteGas + gasPolicy.zapOutBase) * source.gasPrice,
  });

  return {
    route: "zap",
    complete: true,
    expectedOutput: netEth.toString(),
    minimumOutput: minTotalEth.toString(),
    costs: costsJson(costs),
    failureBehavior: "The Vault redeem is atomic; each failed sale leg returns its token or books proportional inventory units, and the transaction reverts below the total ETH minimum.",
    execution: {
      kind: "zapOut",
      shares: request.amountIn.toString(),
      minEthPerLeg: tupleStrings(minEthPerLeg),
      minTotalEth: minTotalEth.toString(),
    },
  };
}

async function marketSnapshot(source: PinnedQuoteSource, deployment: QuoteEngineDeployment, feeBps: bigint) {
  const amounts = await source.previewRedeem(METF_UNIT);
  assert(amounts.every((amount) => amount > 0n), "Market snapshot needs five positive constituent amounts");
  const basketQuotes = await Promise.all(amounts.map((amount, index) => source.quoteUnderlyingExactInput(
    deployment.routes[index],
    amount,
    "sell",
  )));
  const basketValues = basketQuotes.map((quote) => quote.amount);
  const basketProbeInputs = amounts.map(quoteProbeAmount) as [bigint, bigint, bigint, bigint, bigint];
  const basketProbes = await Promise.all(basketProbeInputs.map((amount, index) => source.quoteUnderlyingExactInput(
    deployment.routes[index],
    amount,
    "sell",
  )));
  const marginalBasketValues = basketProbes.map((probe, index) => {
    const feePips = routeFeePips(deployment.routes[index]);
    const afterFeeLinearValue = (probe.amount * amounts[index]) / basketProbeInputs[index];
    return feePips === 0n
      ? afterFeeLinearValue
      : (afterFeeLinearValue * FEE_DENOMINATOR) / (FEE_DENOMINATOR - feePips);
  });
  const indicativeNav = sum(marginalBasketValues);
  assert(indicativeNav > 0n, "Market snapshot NAV is zero");
  const grossExecutableExit = sum(basketValues);
  const executableEthExit = grossExecutableExit - projectFee(grossExecutableExit, PROJECT_FEE_BPS);
  const poolProbeInput = quoteProbeAmount(METF_UNIT);
  const poolProbe = await source.quoteV4ExactInput(poolProbeInput, false);
  assert(poolProbe.amount > 0n, "Market snapshot pool price is zero");
  const linearPoolNet = (poolProbe.amount * METF_UNIT) / poolProbeInput;
  const beforeProjectFee = grossFromNet(linearPoolNet, feeBps);
  const poolMarketPrice = (beforeProjectFee * FEE_DENOMINATOR) / (FEE_DENOMINATOR - POOL_LP_FEE_PIPS);
  const signedDifference = poolMarketPrice >= indicativeNav
    ? ((poolMarketPrice - indicativeNav) * BPS_DENOMINATOR) / indicativeNav
    : -((indicativeNav - poolMarketPrice) * BPS_DENOMINATOR) / indicativeNav;
  const premiumDiscountBps = Number(signedDifference);
  assert(Number.isSafeInteger(premiumDiscountBps), "Market premium/discount is outside safe integer range");

  const weights = marginalBasketValues.map((value) => Number((value * BPS_DENOMINATOR) / indicativeNav));
  let missing = 10_000 - weights.reduce((total, weight) => total + weight, 0);
  for (let index = 0; missing > 0; index = (index + 1) % 5) {
    weights[index] += 1;
    missing -= 1;
  }
  return {
    indicativeNav: indicativeNav.toString(),
    executableEthExit: executableEthExit.toString(),
    executableEthExitIncludesProjectFee: true as const,
    poolMarketPrice: poolMarketPrice.toString(),
    premiumDiscountBps,
    basket: SYMBOLS.map((symbol, index) => ({
      symbol,
      amountPerMetf: amounts[index].toString(),
      startWeightBps: 2000 as const,
      currentWeightBps: weights[index],
    })),
  };
}

export class DeterministicQuoteEngine {
  private readonly deadlineMs: number;
  private readonly nowMs: () => number;

  constructor(
    private readonly deployment: QuoteEngineDeployment,
    private readonly identity: QuoteServiceIdentity,
    private readonly sourceFactory: QuoteSourceFactory,
    options: QuoteEngineOptions = {},
  ) {
    validateDeployment(deployment);
    this.deadlineMs = options.deadlineMs ?? DEFAULT_QUOTE_DEADLINE_MS;
    this.nowMs = options.nowMs ?? Date.now;
    assert(Number.isSafeInteger(this.deadlineMs) && this.deadlineMs > 0 && this.deadlineMs <= 15_000, "Quote deadline is invalid");
  }

  async quote(request: QuoteEngineRequest): Promise<QuoteBundleJson> {
    validateRequest(request, this.deployment, this.identity);
    const controller = new AbortController();
    let timer: ReturnType<typeof setTimeout> | undefined;
    const deadline = new Promise<never>((_, reject) => {
      timer = setTimeout(() => {
        reject(new Error("Quote computation exceeded its fail-closed deadline"));
        controller.abort("quote deadline");
      }, this.deadlineMs);
    });
    try {
      return await Promise.race([this.quotePinned(request, controller.signal), deadline]);
    } finally {
      if (timer !== undefined) clearTimeout(timer);
    }
  }

  private async quotePinned(request: QuoteEngineRequest, signal: AbortSignal): Promise<QuoteBundleJson> {
    const scope: QuoteRuntimeScope = request.degradedPoolExit
      ? "pool-only"
      : request.genesisState === 7
        ? "zap-only"
        : "full";
    const source = await this.sourceFactory.open(this.deployment, scope, signal);
    assert(source.blockNumber > 0n, "Quote source returned an invalid pinned block");
    assert(/^0x[0-9a-fA-F]{64}$/.test(source.blockHash), "Quote source returned an invalid block hash");
    assert(Number.isSafeInteger(source.timestampMs) && source.timestampMs > 0, "Quote source returned an invalid timestamp");
    assert(source.gasPrice > 0n, "Quote source returned an invalid gas price");
    const headAge = this.nowMs() - source.timestampMs;
    assert(headAge >= 0 && headAge <= MAX_PINNED_HEAD_AGE_MS, "Pinned quote block is stale or from the future");
    const feeBps = scope === "zap-only" ? PROJECT_FEE_BPS : await source.projectFeeBps();
    assert(feeBps >= 0n && feeBps <= PROJECT_FEE_BPS, "FeeHook project fee violates the reduce-only bound");

    let routes: RouteQuoteJson[];
    if (request.degradedPoolExit) {
      routes = [await poolQuote(source, request, feeBps, DEFAULT_GAS_POLICY)];
    } else if (request.genesisState === 7) {
      routes = [await zapOutQuote(source, this.deployment, request, DEFAULT_GAS_POLICY)];
    } else {
      routes = await Promise.all([
        poolQuote(source, request, feeBps, DEFAULT_GAS_POLICY),
        request.action === "buy"
          ? zapInQuote(source, this.deployment, request, DEFAULT_GAS_POLICY)
          : zapOutQuote(source, this.deployment, request, DEFAULT_GAS_POLICY),
      ]);
    }

    return {
      schemaVersion: QUOTE_SCHEMA_VERSION,
      chainId: this.deployment.chainId,
      action: request.action,
      amountIn: request.amountIn.toString(),
      ...(request.degradedPoolExit ? {} : { routeHash: this.deployment.routeHash }),
      poolId: this.deployment.poolId,
      quotedAtMs: source.timestampMs,
      blockNumber: source.blockNumber.toString(),
      blockHash: source.blockHash,
      routes,
      market: request.degradedPoolExit || request.genesisState === 7
        ? null
        : await marketSnapshot(source, this.deployment, feeBps),
      ...this.identity,
    };
  }
}
