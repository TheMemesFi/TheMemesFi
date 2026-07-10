import { describe, expect, it } from "vitest";
import type { Address, Hex } from "viem";

import {
  DeterministicQuoteEngine,
  type CanonicalUnderlyingRoute,
  type MintState,
  type PinnedQuoteSource,
  type QuoteEngineDeployment,
  type QuoteEngineRequest,
  type QuoteServiceIdentity,
} from "../server/quote-engine";

const address = (digit: string) => `0x${digit.repeat(40)}` as Address;
const hash = (digit: string) => `0x${digit.repeat(64)}` as Hex;

const tokens = [address("1"), address("2"), address("3"), address("4"), address("5")] as const;
const tokenRates = [11n, 7n, 19n, 5n, 13n] as const;
const balances = [100n, 250n, 90n, 500n, 180n].map((value) => value * 10n ** 18n) as
  [bigint, bigint, bigint, bigint, bigint];
const effectiveSupplies = [1_000n, 1_000n, 1_000n, 1_000n, 1_000n].map((value) => value * 10n ** 18n) as
  [bigint, bigint, bigint, bigint, bigint];

const routes = tokens.map((token, index) => ({
  index,
  token,
  venue: index === 2 ? "v2" : "v3",
  router: address(index === 2 ? "a" : "b"),
  factory: address(index === 2 ? "c" : "d"),
  pool: address(String(index + 5)),
  fee: index === 2 ? 0 : 10_000,
  poolCodehash: hash(String(index + 1)),
})) as unknown as QuoteEngineDeployment["routes"];

const deployment: QuoteEngineDeployment = {
  chainId: 4663,
  routeHash: hash("a"),
  poolId: hash("b"),
  metf: address("6"),
  vault: address("7"),
  zapRouter: address("8"),
  feeCollector: `0x${"16".repeat(20)}`,
  feeHook: address("9"),
  poolManager: `0x${"17".repeat(20)}`,
  v4Quoter: address("a"),
  weth: address("b"),
  tokens,
  routes,
};

const identity: QuoteServiceIdentity = {
  serviceVersion: "metf-quote-v1.0.0",
  serviceIdentitySha256: "c".repeat(64),
  serviceArtifactSha256: "d".repeat(64),
};

function ceilDiv(numerator: bigint, denominator: bigint) {
  return (numerator + denominator - 1n) / denominator;
}

class Source implements PinnedQuoteSource {
  readonly blockNumber = 9_999n;
  readonly blockHash = hash("e");
  readonly timestampMs = 1_700_000_000_000;
  readonly gasPrice = 2n;
  readonly touchedBlocks = new Set<bigint>();
  failIndex: number | null = null;
  failExactOutput = false;
  unboundedExactOutput = false;
  hookFeeBps = 100n;
  feeReads = 0;

  private touch() {
    this.touchedBlocks.add(this.blockNumber);
  }

  async projectFeeBps() {
    this.touch();
    this.feeReads += 1;
    return this.hookFeeBps;
  }

  async quoteV4ExactInput(amountIn: bigint, zeroForOne: boolean) {
    this.touch();
    return { amount: zeroForOne ? amountIn * 2n : amountIn / 2n, gasEstimate: 100_000n };
  }

  async quoteUnderlyingExactInput(route: CanonicalUnderlyingRoute, amountIn: bigint, _direction: "buy" | "sell") {
    this.touch();
    if (route.index === this.failIndex) throw new Error("constituent route unavailable");
    return { amount: amountIn * tokenRates[route.index], gasEstimate: route.venue === "v2" ? 0n : 90_000n };
  }

  async quoteUnderlyingExactOutput(route: CanonicalUnderlyingRoute, amountOut: bigint) {
    this.touch();
    if (this.failExactOutput) throw new Error("exact-output RPC failed");
    if (this.unboundedExactOutput) return { amount: 1n, gasEstimate: 90_000n };
    if (route.index === this.failIndex) throw new Error("constituent route unavailable");
    return { amount: ceilDiv(amountOut, tokenRates[route.index]), gasEstimate: 90_000n };
  }

  async mintState(): Promise<MintState> {
    this.touch();
    return { balances, effectiveSupplies };
  }

  async previewMint(received: readonly [bigint, bigint, bigint, bigint, bigint]) {
    this.touch();
    let shares = (1n << 255n) - 1n;
    for (let index = 0; index < 5; index += 1) {
      const candidate = (received[index] * (effectiveSupplies[index] + 1n)) / (balances[index] + 1n);
      if (candidate < shares) shares = candidate;
    }
    const usedAmounts = balances.map((balance, index) =>
      ceilDiv(shares * (balance + 1n), effectiveSupplies[index] + 1n)
    ) as [bigint, bigint, bigint, bigint, bigint];
    return { shares, usedAmounts };
  }

  async previewRedeem(shares: bigint) {
    this.touch();
    return balances.map((balance, index) => (balance * shares) / effectiveSupplies[index]) as
      [bigint, bigint, bigint, bigint, bigint];
  }
}

function request(overrides: Partial<QuoteEngineRequest> = {}): QuoteEngineRequest {
  return {
    schemaVersion: 1,
    chainId: 4663,
    account: address("f"),
    action: "buy",
    amountIn: 100n * 10n ** 18n,
    genesisState: 5,
    degradedPoolExit: false,
    routeHash: deployment.routeHash,
    poolId: deployment.poolId,
    ...identity,
    ...overrides,
  };
}

function engine(source: Source) {
  return new DeterministicQuoteEngine(
    deployment,
    identity,
    { open: async () => source },
    { nowMs: () => source.timestampMs },
  );
}

describe("deterministic pinned quote engine", () => {
  it("builds a proportional Zap-in instead of fixed twenty-percent splits", async () => {
    const source = new Source();
    const bundle = await engine(source).quote(request());
    const zap = bundle.routes.find((route) => route.route === "zap");
    expect(zap?.execution.kind).toBe("zapIn");
    const splits = (zap?.execution.ethSplits as string[]).map(BigInt);
    const fee = request().amountIn / 100n;
    expect(splits.reduce((total, value) => total + value, 0n)).toBe(request().amountIn - fee);
    expect(new Set(splits.map(String)).size).toBeGreaterThan(1);
    expect((zap?.execution.minTokenOut as string[])).toHaveLength(5);
    expect((zap?.execution.expectedTokenRefunds as string[])).toHaveLength(5);
    expect(BigInt(zap?.minimumOutput as string)).toBeGreaterThan(0n);
    expect(bundle.blockNumber).toBe(source.blockNumber.toString());
    expect(bundle.blockHash).toBe(source.blockHash);
    expect(source.touchedBlocks).toEqual(new Set([source.blockNumber]));
  });

  it("quotes both complete sell routes and applies the Zap fee after five sale legs", async () => {
    const bundle = await engine(new Source()).quote(request({ action: "sellToETH", amountIn: 10n ** 18n }));
    expect(bundle.routes.map((route) => route.route)).toEqual(["pool", "zap"]);
    const zap = bundle.routes[1];
    expect(zap.execution.kind).toBe("zapOut");
    expect(zap.execution.minEthPerLeg).toHaveLength(5);
    expect(BigInt(zap.minimumOutput)).toBeLessThan(BigInt(zap.expectedOutput));
    expect(BigInt(zap.costs.projectFee)).toBeGreaterThan(0n);
    expect(bundle.market?.basket).toHaveLength(5);
    expect(bundle.market?.basket.reduce((total, item) => total + item.currentWeightBps, 0)).toBe(10_000);
  });

  it("returns only the canonical pool and no fabricated market data in degraded exit mode", async () => {
    const bundle = await engine(new Source()).quote(request({
      action: "sellToETH",
      genesisState: null,
      degradedPoolExit: true,
      routeHash: undefined,
    }));
    expect(bundle.routes).toHaveLength(1);
    expect(bundle.routes[0].route).toBe("pool");
    expect(bundle.market).toBeNull();
    expect(bundle.routeHash).toBeUndefined();
  });

  it("fails the complete quote when any constituent route fails", async () => {
    const source = new Source();
    source.failIndex = 3;
    await expect(engine(source).quote(request())).rejects.toThrow("constituent route unavailable");
  });

  it("does not reinterpret an exact-output RPC failure as a safe search bound", async () => {
    const source = new Source();
    source.failExactOutput = true;
    await expect(engine(source).quote(request())).rejects.toThrow("exact-output RPC failed");
  });

  it("fails closed when the bounded proportional search cannot establish an upper bound", async () => {
    const source = new Source();
    source.unboundedExactOutput = true;
    await expect(engine(source).quote(request())).rejects.toThrow("did not find a safe upper bound");
  });

  it("reads a reduced hook fee from the same pinned state", async () => {
    const reducedSource = new Source();
    reducedSource.hookFeeBps = 25n;
    const reduced = await engine(reducedSource).quote(request({
      action: "sellToETH",
      genesisState: null,
      degradedPoolExit: true,
      routeHash: undefined,
    }));
    const full = await engine(new Source()).quote(request({
      action: "sellToETH",
      genesisState: null,
      degradedPoolExit: true,
      routeHash: undefined,
    }));
    expect(BigInt(reduced.routes[0].costs.projectFee)).toBeLessThan(BigInt(full.routes[0].costs.projectFee));
  });

  it("times out a hanging source before a stale quote can be returned", async () => {
    let aborted = false;
    const quoteEngine = new DeterministicQuoteEngine(
      deployment,
      identity,
      {
        open: async (_deployment, _scope, signal) => await new Promise<PinnedQuoteSource>((_resolve, reject) => {
          signal?.addEventListener("abort", () => {
            aborted = true;
            reject(new Error("RPC aborted"));
          }, { once: true });
        }),
      },
      { deadlineMs: 5 },
    );
    await expect(quoteEngine.quote(request())).rejects.toThrow("fail-closed deadline");
    expect(aborted).toBe(true);
  });

  it("rejects receipt, service identity and Genesis mismatches before opening a source", async () => {
    let opened = 0;
    const quoteEngine = new DeterministicQuoteEngine(deployment, identity, {
      open: async () => {
        opened += 1;
        return new Source();
      },
    });
    await expect(quoteEngine.quote(request({ routeHash: hash("f") }))).rejects.toThrow("route hash mismatch");
    await expect(quoteEngine.quote(request({ serviceIdentitySha256: "0".repeat(64) }))).rejects.toThrow("service identity mismatch");
    await expect(quoteEngine.quote(request({ genesisState: 4 }))).rejects.toThrow("require Finalized");
    expect(opened).toBe(0);
  });

  it("allows Recovery only as the single Zap-out route", async () => {
    const source = new Source();
    let scope = "";
    const recoveryEngine = new DeterministicQuoteEngine(
      deployment,
      identity,
      { open: async (_deployment, selectedScope) => { scope = selectedScope; return source; } },
      { nowMs: () => source.timestampMs },
    );
    const bundle = await recoveryEngine.quote(request({ action: "sellToETH", genesisState: 7, amountIn: 10n ** 18n }));
    expect(bundle.routes.map((route) => route.route)).toEqual(["zap"]);
    expect(bundle.market).toBeNull();
    expect(scope).toBe("zap-only");
    expect(source.feeReads).toBe(0);
    await expect(engine(new Source()).quote(request({ action: "buy", genesisState: 7 }))).rejects.toThrow("Recovery");
  });
});
