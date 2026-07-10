import { describe, expect, it } from "vitest";
import type { Address, Hex } from "viem";

import { createQuoteHandler } from "../api/quote";
import type { DeploymentReceipt } from "../src/config";
import { fetchTradeQuoteBundle } from "../src/quotes";
import {
  DeterministicQuoteEngine,
  type CanonicalUnderlyingRoute,
  type PinnedQuoteSource,
  type QuoteEngineDeployment,
  type QuoteServiceIdentity,
} from "../server/quote-engine";

const address = (digit: string) => `0x${digit.repeat(40)}` as Address;
const hash = (digit: string) => `0x${digit.repeat(64)}` as Hex;
const commit = "a".repeat(40);
const origin = "https://thememeetf.com";
const endpoint = `${origin}/api/quote`;
const tokens = [address("1"), address("2"), address("3"), address("4"), address("5")] as const;
const routeHash = hash("a");
const poolId = hash("b");

const identity: QuoteServiceIdentity = {
  serviceVersion: commit,
  serviceIdentitySha256: "c".repeat(64),
  serviceArtifactSha256: "d".repeat(64),
};

const routes = tokens.map((token, index) => ({
  index,
  token,
  venue: index === 2 ? "v2" : "v3",
  router: address(index === 2 ? "6" : "7"),
  factory: address(index === 2 ? "8" : "9"),
  pool: `0x${(index + 10).toString(16).padStart(40, "0")}` as Address,
  fee: index === 2 ? 0 : 10_000,
  poolCodehash: hash(String(index + 1)),
})) as unknown as QuoteEngineDeployment["routes"];

const deployment: QuoteEngineDeployment = {
  chainId: 46630,
  routeHash,
  poolId,
  metf: address("a"),
  vault: address("b"),
  zapRouter: address("c"),
  feeCollector: `0x${"16".repeat(20)}`,
  feeHook: address("d"),
  poolManager: `0x${"17".repeat(20)}`,
  v4Quoter: address("e"),
  weth: address("f"),
  tokens,
  routes,
};

class StackSource implements PinnedQuoteSource {
  readonly blockNumber = 12_345n;
  readonly blockHash = hash("f");
  readonly timestampMs = 1_800_000_000_000;
  readonly gasPrice = 2n;
  private readonly rate = 10n;
  private readonly balance = 100n * 10n ** 18n;
  private readonly supply = 1_000n * 10n ** 18n;

  async projectFeeBps() { return 100n; }
  async quoteV4ExactInput(amountIn: bigint, zeroForOne: boolean) {
    return { amount: zeroForOne ? amountIn * 2n : amountIn / 2n, gasEstimate: 100_000n };
  }
  async quoteUnderlyingExactInput(_route: CanonicalUnderlyingRoute, amountIn: bigint, direction: "buy" | "sell") {
    return { amount: direction === "buy" ? amountIn * this.rate : amountIn / this.rate, gasEstimate: 80_000n };
  }
  async quoteUnderlyingExactOutput(_route: CanonicalUnderlyingRoute, amountOut: bigint) {
    return { amount: (amountOut + this.rate - 1n) / this.rate, gasEstimate: 80_000n };
  }
  async mintState() {
    return {
      balances: [this.balance, this.balance, this.balance, this.balance, this.balance] as const,
      effectiveSupplies: [this.supply, this.supply, this.supply, this.supply, this.supply] as const,
    };
  }
  async previewMint(received: readonly [bigint, bigint, bigint, bigint, bigint]) {
    const shares = received.reduce((minimum, amount) => {
      const candidate = (amount * (this.supply + 1n)) / (this.balance + 1n);
      return candidate < minimum ? candidate : minimum;
    }, (1n << 255n) - 1n);
    const used = (shares * (this.balance + 1n) + this.supply) / (this.supply + 1n);
    return { shares, usedAmounts: [used, used, used, used, used] as const };
  }
  async previewRedeem(shares: bigint) {
    const amount = (this.balance * shares) / this.supply;
    return [amount, amount, amount, amount, amount] as const;
  }
}

const receipt = {
  chainId: 46630,
  routeHash,
  canonicalPoolKey: { poolId },
  quoteService: {
    endpoint,
    serviceVersion: identity.serviceVersion,
    serviceIdentitySha256: identity.serviceIdentitySha256,
    serviceArtifactSha256: identity.serviceArtifactSha256,
  },
} as unknown as DeploymentReceipt;

describe("real engine to API to client quote contract", () => {
  it("round-trips one closed, receipt-bound, block-bound Zap/pool buy bundle", async () => {
    const source = new StackSource();
    const engine = new DeterministicQuoteEngine(
      deployment,
      identity,
      { open: async () => source },
      { nowMs: () => source.timestampMs },
    );
    const handler = createQuoteHandler(engine, {
      origin,
      chainId: 46630,
      routeHash,
      poolId,
      serviceVersion: identity.serviceVersion,
      serviceIdentitySha256: identity.serviceIdentitySha256,
      serviceArtifactSha256: identity.serviceArtifactSha256,
    });
    const fetcher: typeof fetch = async (input, init) => {
      const headers = new Headers(init?.headers);
      headers.set("origin", origin);
      headers.set("sec-fetch-site", "same-origin");
      const url = typeof input === "string" || input instanceof URL ? input.toString() : input.url;
      return await handler(new Request(url, { ...init, headers }));
    };

    const bundle = await fetchTradeQuoteBundle({
      receipt,
      action: "buy",
      amountIn: 100n * 10n ** 18n,
      genesisState: 5,
      account: address("e"),
      fetcher,
    });
    expect(bundle.blockNumber).toBe(source.blockNumber);
    expect(bundle.blockHash).toBe(source.blockHash);
    expect(bundle.serviceIdentitySha256).toBe(identity.serviceIdentitySha256);
    expect(bundle.routes.map((route) => route.route)).toEqual(["pool", "zap"]);
    const zap = bundle.routes.find((route) => route.route === "zap");
    expect(zap?.execution.kind).toBe("zapIn");
    if (zap?.execution.kind !== "zapIn") throw new Error("missing Zap-in execution");
    expect(zap.execution.expectedTokenRefunds).toHaveLength(5);
  });
});
