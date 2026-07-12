import {
  computeDeviationBps,
  guardAndQuoteAllRoutes,
  type RouteQuoteBundle,
  type RouteReader,
} from "./route-guard.ts";
import {ROUTE_COUNT, type RouteConfig} from "./route-config.ts";
import type {Address} from "./types.ts";

function canonical(value: unknown): string {
  return JSON.stringify(value, (_key, child: unknown) => typeof child === "bigint" ? {$bigint: child.toString()} : child);
}

function requireProviderAgreement(primary: RouteQuoteBundle, secondary: RouteQuoteBundle): void {
  if (canonical(primary) !== canonical(secondary)) {
    throw new Error("independent route RPC providers disagree at the same canonical block");
  }
}

export async function guardRoutesOnceAcrossProviders(input: {
  readonly config: RouteConfig;
  readonly primary: RouteReader;
  readonly secondary: RouteReader;
  readonly operator: Address;
  readonly amountIn: bigint;
}): Promise<RouteQuoteBundle> {
  const [primaryHead, secondaryHead] = await Promise.all([
    input.primary.getHeadBlockNumber(),
    input.secondary.getHeadBlockNumber(),
  ]);
  if (primaryHead !== secondaryHead) throw new Error("route RPC providers have different current heads");
  const [primary, secondary] = await Promise.all([
    guardAndQuoteAllRoutes({...input, reader: input.primary, quoteBlockNumber: primaryHead}),
    guardAndQuoteAllRoutes({...input, reader: input.secondary, quoteBlockNumber: secondaryHead}),
  ]);
  requireProviderAgreement(primary, secondary);
  return primary;
}

export async function guardStableRoutesAcrossProviders(input: {
  readonly config: RouteConfig;
  readonly primary: RouteReader;
  readonly secondary: RouteReader;
  readonly operator: Address;
  readonly amountIn: bigint;
  readonly sleep?: (milliseconds: number) => Promise<void>;
}): Promise<RouteQuoteBundle> {
  const sleep = input.sleep ?? ((milliseconds: number) => new Promise((resolve) => setTimeout(resolve, milliseconds)));
  const [firstPrimaryHead, firstSecondaryHead] = await Promise.all([
    input.primary.getHeadBlockNumber(),
    input.secondary.getHeadBlockNumber(),
  ]);
  if (firstPrimaryHead !== firstSecondaryHead) throw new Error("route RPC providers have different first heads");
  const [firstPrimary, firstSecondary] = await Promise.all([
    guardAndQuoteAllRoutes({
      config: input.config,
      reader: input.primary,
      operator: input.operator,
      quoteBlockNumber: firstPrimaryHead,
      amountIn: input.amountIn,
    }),
    guardAndQuoteAllRoutes({
      config: input.config,
      reader: input.secondary,
      operator: input.operator,
      quoteBlockNumber: firstSecondaryHead,
      amountIn: input.amountIn,
    }),
  ]);
  requireProviderAgreement(firstPrimary, firstSecondary);

  await sleep(30_000);
  const [secondPrimaryHead, secondSecondaryHead] = await Promise.all([
    input.primary.getHeadBlockNumber(),
    input.secondary.getHeadBlockNumber(),
  ]);
  if (secondPrimaryHead !== secondSecondaryHead) throw new Error("route RPC providers have different second heads");
  if (secondPrimaryHead <= firstPrimaryHead) throw new Error("route stability gate requires a distinct newer head");
  const [secondPrimary, secondSecondary] = await Promise.all([
    guardAndQuoteAllRoutes({
      config: input.config,
      reader: input.primary,
      operator: input.operator,
      quoteBlockNumber: secondPrimaryHead,
      amountIn: input.amountIn,
    }),
    guardAndQuoteAllRoutes({
      config: input.config,
      reader: input.secondary,
      operator: input.operator,
      quoteBlockNumber: secondSecondaryHead,
      amountIn: input.amountIn,
    }),
  ]);
  requireProviderAgreement(secondPrimary, secondSecondary);
  if (secondPrimary.quoteBlock.timestamp - firstPrimary.quoteBlock.timestamp < 30n) {
    throw new Error("route stability observations must be at least 30 seconds apart");
  }
  if (firstPrimary.admissions.length !== ROUTE_COUNT || secondPrimary.admissions.length !== ROUTE_COUNT) {
    throw new Error("route stability gate requires two complete ten-route bundles");
  }
  const maximumDeviationBps = Math.min(100, input.config.policy.maximumPriceImpactBps);
  for (let slot = 0; slot < ROUTE_COUNT; slot += 1) {
    const before = firstPrimary.admissions[slot]!;
    const after = secondPrimary.admissions[slot]!;
    if (before.slot !== after.slot || before.venue !== after.venue || before.token !== after.token) {
      throw new Error(`route identity changed at slot ${slot}`);
    }
    if (computeDeviationBps(before.expectedAmountOut, after.expectedAmountOut) > maximumDeviationBps) {
      throw new Error(`route stability quote deviation exceeds cap at slot ${slot}`);
    }
  }
  return secondPrimary;
}
