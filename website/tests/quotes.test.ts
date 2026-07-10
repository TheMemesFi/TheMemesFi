import { describe, expect, it } from "vitest";

import {
  classifyQuoteState,
  fetchTradeQuoteBundle,
  isQuoteFresh,
  parseTradeQuoteBundle,
  selectBestRoute,
  type RouteQuote,
} from "../src/quotes";
import type { DeploymentReceipt } from "../src/config";

const nowMs = 1_000_000;
const currentBlock = 10_000n;

function route(routeName: "pool" | "zap", output: bigint, overrides: Partial<RouteQuote> = {}): RouteQuote {
  return {
    route: routeName,
    complete: true,
    expectedOutput: output,
    minimumOutput: output - 1n,
    quotedAtMs: nowMs,
    blockNumber: currentBlock,
    blockHash: `0x${"f".repeat(64)}`,
    costs: {
      projectFee: 1n,
      lpFee: 1n,
      underlyingFees: 1n,
      priceImpact: 1n,
      gas: 1n,
      total: 5n,
    },
    failureBehavior: "The complete route reverts when minimum output is not met.",
    execution: { kind: "pool", amountIn: 1n, amountOutMinimum: output - 1n, value: 1n },
    ...overrides,
  };
}

describe("quote freshness", () => {
  it("accepts the exact 15-second and 200-block boundaries", () => {
    const quote = route("pool", 10n, { quotedAtMs: nowMs - 15_000, blockNumber: currentBlock - 200n });
    expect(isQuoteFresh(quote, { nowMs, currentBlock })).toBe(true);
  });

  it("expires when either time or block age exceeds its limit", () => {
    expect(isQuoteFresh(route("pool", 10n, { quotedAtMs: nowMs - 15_001 }), { nowMs, currentBlock })).toBe(false);
    expect(isQuoteFresh(route("pool", 10n, { blockNumber: currentBlock - 201n }), { nowMs, currentBlock })).toBe(false);
  });

  it("rejects future timestamps and blocks", () => {
    expect(isQuoteFresh(route("pool", 10n, { quotedAtMs: nowMs + 1 }), { nowMs, currentBlock })).toBe(false);
    expect(isQuoteFresh(route("pool", 10n, { blockNumber: currentBlock + 1n }), { nowMs, currentBlock })).toBe(false);
  });
});

describe("unsplit route selection", () => {
  it("selects the greater complete net output", () => {
    expect(selectBestRoute([route("pool", 99n), route("zap", 101n)], { nowMs, currentBlock })?.route).toBe("zap");
  });

  it("uses the canonical pool as a deterministic equal-output tie break", () => {
    expect(selectBestRoute([route("zap", 100n), route("pool", 100n)], { nowMs, currentBlock })?.route).toBe("pool");
  });

  it("disables selection when either comparison route is missing or incomplete", () => {
    expect(selectBestRoute([route("pool", 100n)], { nowMs, currentBlock })).toBeUndefined();
    expect(
      selectBestRoute([route("pool", 100n), route("zap", 101n, { complete: false })], { nowMs, currentBlock }),
    ).toBeUndefined();
  });

  it("marks the whole comparison stale when one route is stale", () => {
    const routes = [route("pool", 100n), route("zap", 101n, { quotedAtMs: nowMs - 15_001 })];
    expect(classifyQuoteState({ phase: "ready", action: "buy", genesisState: 5, routes, nowMs, currentBlock })).toEqual({
      status: "stale",
      routes,
    });
  });

  it("keeps both Finalized quotes but selects only a runtime-capable route", () => {
    const routes = [route("pool", 110n), route("zap", 100n)];
    expect(classifyQuoteState({
      phase: "ready",
      action: "buy",
      genesisState: 5,
      routes,
      routeCapabilities: { pool: false, zap: true },
      nowMs,
      currentBlock,
    })).toMatchObject({ status: "fresh", routes, selected: { route: "zap" } });
    expect(classifyQuoteState({
      phase: "ready",
      action: "buy",
      genesisState: 5,
      routes,
      routeCapabilities: { pool: false, zap: false },
      nowMs,
      currentBlock,
    }).status).toBe("unavailable");
  });

  it("lets in-kind redeem become fresh without an ETH route quote", () => {
    expect(
      classifyQuoteState({
        phase: "ready",
        action: "redeemInKind",
        genesisState: 5,
        routes: [],
        nowMs,
        currentBlock,
        redeemPreview: {
          amounts: [1n, 2n, 3n, 4n, 5n],
          minimumAmounts: [0n, 1n, 2n, 3n, 4n],
          quotedAtMs: nowMs,
          blockNumber: currentBlock,
          gasCost: 9n,
        },
      }),
    ).toMatchObject({
      status: "fresh",
      selected: {
        route: "inKind",
        costs: { gas: 9n, total: 9n },
        execution: {
          expectedAmounts: [1n, 2n, 3n, 4n, 5n],
          minimumAmounts: [0n, 1n, 2n, 3n, 4n],
        },
      },
    });
  });
});

describe("Recovery Zap-only route", () => {
  const zapOut = (overrides: Partial<RouteQuote> = {}) => route("zap", 100n, {
    execution: { kind: "zapOut", shares: 1n, minEthPerLeg: [1n, 1n, 1n, 1n, 1n], minTotalEth: 99n },
    ...overrides,
  });

  it("selects exactly one complete fresh Zap-out without fabricating a pool quote", () => {
    const quote = classifyQuoteState({
      phase: "ready",
      action: "sellToETH",
      genesisState: 7,
      routes: [zapOut()],
      nowMs,
      currentBlock,
    });
    expect(quote).toMatchObject({ status: "fresh", routes: [{ route: "zap" }], selected: { route: "zap" } });
  });

  it("rejects stale, missing, extra, pool-only and wrong-action Recovery evidence", () => {
    expect(classifyQuoteState({
      phase: "ready", action: "sellToETH", genesisState: 7,
      routes: [zapOut({ quotedAtMs: nowMs - 15_001 })], nowMs, currentBlock,
    }).status).toBe("stale");
    expect(classifyQuoteState({
      phase: "ready", action: "sellToETH", genesisState: 7, routes: [], nowMs, currentBlock,
    }).status).toBe("unavailable");
    expect(classifyQuoteState({
      phase: "ready", action: "sellToETH", genesisState: 7,
      routes: [zapOut(), route("pool", 90n)], nowMs, currentBlock,
    }).status).toBe("unavailable");
    expect(classifyQuoteState({
      phase: "ready", action: "sellToETH", genesisState: 7,
      routes: [route("pool", 90n)], nowMs, currentBlock,
    }).status).toBe("unavailable");
    expect(classifyQuoteState({
      phase: "ready", action: "buy", genesisState: 7, routes: [zapOut()], nowMs, currentBlock,
    }).status).toBe("unavailable");
  });
});

describe("degraded Genesis pool-only exit", () => {
  it("selects one fresh pool sell without requiring core or Zap evidence", () => {
    const pool = route("pool", 100n);
    expect(classifyQuoteState({
      phase: "ready",
      action: "sellToETH",
      genesisState: null,
      degradedPoolExit: true,
      routes: [pool],
      routeCapabilities: { pool: true, zap: false },
      nowMs,
      currentBlock,
    })).toMatchObject({ status: "fresh", routes: [pool], selected: { route: "pool" } });
  });

  it("rejects stale, missing, extra, Zap-only and wrong-action degraded exit evidence", () => {
    expect(classifyQuoteState({
      phase: "ready", action: "sellToETH", genesisState: null, degradedPoolExit: true,
      routes: [route("pool", 100n, { quotedAtMs: nowMs - 15_001 })], nowMs, currentBlock,
    }).status).toBe("stale");
    expect(classifyQuoteState({
      phase: "ready", action: "sellToETH", genesisState: null, degradedPoolExit: true,
      routes: [], nowMs, currentBlock,
    }).status).toBe("unavailable");
    expect(classifyQuoteState({
      phase: "ready", action: "sellToETH", genesisState: null, degradedPoolExit: true,
      routes: [route("pool", 100n), route("zap", 90n)], nowMs, currentBlock,
    }).status).toBe("unavailable");
    expect(classifyQuoteState({
      phase: "ready", action: "sellToETH", genesisState: null, degradedPoolExit: true,
      routes: [route("zap", 90n)], nowMs, currentBlock,
    }).status).toBe("unavailable");
    expect(classifyQuoteState({
      phase: "ready", action: "buy", genesisState: null, degradedPoolExit: true,
      routes: [route("pool", 100n)], nowMs, currentBlock,
    }).status).toBe("unavailable");
  });
});

describe("trade quote receipt binding", () => {
  const receipt = {
    chainId: 46630,
    routeHash: `0x${"a".repeat(64)}`,
    canonicalPoolKey: { poolId: `0x${"b".repeat(64)}` },
    contracts: { zapRouter: { address: "0x2222222222222222222222222222222222222222" } },
    infrastructure: {
      universalRouter: {
        address: "0x3333333333333333333333333333333333333333",
        codehash: `0x${"c".repeat(64)}`,
      },
    },
    quoteService: {
      endpoint: "https://thememeetf.com/api/quote",
      serviceVersion: "a".repeat(40),
      serviceIdentitySha256: "b".repeat(64),
      serviceArtifactSha256: "c".repeat(64),
    },
  } as unknown as DeploymentReceipt;

  function bundle(): unknown {
    const costs = {
      projectFee: "10",
      lpFee: "3",
      underlyingFees: "4",
      priceImpact: "5",
      gas: "6",
      total: "28",
    };
    return {
      schemaVersion: 1,
      chainId: 46630,
      serviceVersion: receipt.quoteService.serviceVersion,
      serviceIdentitySha256: receipt.quoteService.serviceIdentitySha256,
      serviceArtifactSha256: receipt.quoteService.serviceArtifactSha256,
      action: "buy",
      amountIn: "1000",
      routeHash: receipt.routeHash,
      poolId: receipt.canonicalPoolKey.poolId,
      quotedAtMs: nowMs,
      blockNumber: currentBlock.toString(),
      blockHash: `0x${"d".repeat(64)}`,
      routes: [
        {
          route: "pool",
          complete: true,
          expectedOutput: "970",
          minimumOutput: "950",
          costs,
          failureBehavior: "The whole exact-input pool swap reverts below minimum output.",
          execution: {
            kind: "pool",
            amountIn: "1000",
            amountOutMinimum: "950",
            value: "1000",
          },
        },
        {
          route: "zap",
          complete: true,
          expectedOutput: "980",
          minimumOutput: "960",
          costs,
          failureBehavior: "The whole five-leg Zap reverts below a minimum.",
          execution: {
            kind: "zapIn",
            ethSplits: ["198", "198", "198", "198", "198"],
            minTokenOut: ["1", "2", "3", "4", "5"],
            expectedTokenRefunds: ["0", "1", "0", "2", "0"],
            minShares: "960",
            value: "1000",
          },
        },
      ],
      market: {
        indicativeNav: "100",
        executableEthExit: "96",
        executableEthExitIncludesProjectFee: true,
        poolMarketPrice: "101",
        premiumDiscountBps: 100,
        basket: [
          { symbol: "CASHCAT", amountPerMetf: "1", startWeightBps: 2000, currentWeightBps: 5000 },
          { symbol: "DIH", amountPerMetf: "2", startWeightBps: 2000, currentWeightBps: 1500 },
          { symbol: "ARROW", amountPerMetf: "3", startWeightBps: 2000, currentWeightBps: 1400 },
          { symbol: "MARIAN", amountPerMetf: "4", startWeightBps: 2000, currentWeightBps: 1200 },
          { symbol: "4663", amountPerMetf: "5", startWeightBps: 2000, currentWeightBps: 900 },
        ],
      },
    };
  }

  function recoveryBundle(): unknown {
    const candidate = bundle() as {
      action: string;
      routes: unknown[];
    };
    candidate.action = "sellToETH";
    (candidate as { market?: unknown }).market = null;
    candidate.routes = [{
      route: "zap",
      complete: true,
      expectedOutput: "980",
      minimumOutput: "960",
      costs: {
        projectFee: "10",
        lpFee: "3",
        underlyingFees: "4",
        priceImpact: "5",
        gas: "6",
        total: "28",
      },
      failureBehavior: "The whole five-leg Zap-out reverts below a minimum.",
      execution: {
        kind: "zapOut",
        shares: "1000",
        minEthPerLeg: ["1", "2", "3", "4", "5"],
        minTotalEth: "960",
      },
    }];
    return candidate;
  }

  function degradedPoolBundle(): unknown {
    const candidate = bundle() as { action: string; routes: unknown[]; market?: unknown; routeHash?: unknown };
    candidate.action = "sellToETH";
    candidate.market = null;
    delete candidate.routeHash;
    candidate.routes = [{
      route: "pool",
      complete: true,
      expectedOutput: "970",
      minimumOutput: "950",
      costs: {
        projectFee: "10",
        lpFee: "3",
        underlyingFees: "4",
        priceImpact: "5",
        gas: "6",
        total: "28",
      },
      failureBehavior: "The pool exit reverts below minimum output.",
      execution: { kind: "pool", amountIn: "1000", amountOutMinimum: "950", value: "0" },
    }];
    return candidate;
  }

  it("parses two receipt-bound unsplit routes and market evidence", () => {
    const parsed = parseTradeQuoteBundle(bundle(), receipt, "buy", 1000n, 5);
    expect(parsed.routes).toHaveLength(2);
    expect(parsed.routes[1].execution.kind).toBe("zapIn");
    if (!parsed.market) throw new Error("Finalized quote market evidence missing");
    expect(parsed.market.executableEthExitIncludesProjectFee).toBe(true);
    expect(parsed.market.basket.reduce((sum, item) => sum + item.currentWeightBps, 0)).toBe(10_000);
  });

  it("rejects a quote for another route hash or input amount", () => {
    const badHash = bundle() as { routeHash: string };
    badHash.routeHash = `0x${"f".repeat(64)}`;
    expect(() => parseTradeQuoteBundle(badHash, receipt, "buy", 1000n, 5)).toThrow(/route hash/i);
    expect(() => parseTradeQuoteBundle(bundle(), receipt, "buy", 999n, 5)).toThrow(/input amount/i);
  });

  it("rejects quote-service version, identity or artifact drift", () => {
    const wrongVersion = bundle() as { serviceVersion: string };
    wrongVersion.serviceVersion = "d".repeat(40);
    expect(() => parseTradeQuoteBundle(wrongVersion, receipt, "buy", 1000n, 5)).toThrow(/service version/i);

    const wrongEvidence = bundle() as { serviceIdentitySha256: string };
    wrongEvidence.serviceIdentitySha256 = "d".repeat(64);
    expect(() => parseTradeQuoteBundle(wrongEvidence, receipt, "buy", 1000n, 5)).toThrow(/service identity/i);

    const wrongArtifact = bundle() as { serviceArtifactSha256: string };
    wrongArtifact.serviceArtifactSha256 = "d".repeat(64);
    expect(() => parseTradeQuoteBundle(wrongArtifact, receipt, "buy", 1000n, 5)).toThrow(/service artifact/i);
  });

  it("binds one non-zero block hash and rejects response extensions", () => {
    const parsed = parseTradeQuoteBundle(bundle(), receipt, "buy", 1000n, 5);
    expect(parsed.blockHash).toBe(`0x${"d".repeat(64)}`);
    expect(parsed.routes.every((route) => route.blockHash === parsed.blockHash)).toBe(true);

    const zeroBlock = bundle() as { blockHash: string };
    zeroBlock.blockHash = `0x${"0".repeat(64)}`;
    expect(() => parseTradeQuoteBundle(zeroBlock, receipt, "buy", 1000n, 5)).toThrow(/blockHash/i);

    const extended = bundle() as Record<string, unknown>;
    extended.rpcUrl = "https://attacker.invalid";
    expect(() => parseTradeQuoteBundle(extended, receipt, "buy", 1000n, 5)).toThrow(/exactly/i);
  });

  it("parses the five expected Zap-in token refunds and rejects hidden execution fields", () => {
    const parsed = parseTradeQuoteBundle(bundle(), receipt, "buy", 1000n, 5);
    expect(parsed.routes[1].execution).toMatchObject({
      kind: "zapIn",
      expectedTokenRefunds: [0n, 1n, 0n, 2n, 0n],
    });
    const extended = bundle() as { routes: Array<{ execution: Record<string, unknown> }> };
    extended.routes[1].execution.hiddenRefund = "1";
    expect(() => parseTradeQuoteBundle(extended, receipt, "buy", 1000n, 5)).toThrow(/execution must contain exactly/i);
  });

  it("rejects pool execution amounts that diverge from the request or disclosure", () => {
    const badAmount = bundle() as { routes: Array<{ execution: { amountIn?: string } }> };
    badAmount.routes[0].execution.amountIn = "999";
    expect(() => parseTradeQuoteBundle(badAmount, receipt, "buy", 1000n, 5)).toThrow(/pool execution/i);
  });

  it("rejects zero-output and zero-leg minima", () => {
    const zeroLeg = bundle() as { routes: Array<{ execution: { minTokenOut?: string[] } }> };
    zeroLeg.routes[1].execution.minTokenOut![2] = "0";
    expect(() => parseTradeQuoteBundle(zeroLeg, receipt, "buy", 1000n, 5)).toThrow(/positive minimum/i);

    const zeroPool = bundle() as { routes: Array<{ minimumOutput: string; execution: { amountOutMinimum?: string } }> };
    zeroPool.routes[0].minimumOutput = "0";
    zeroPool.routes[0].execution.amountOutMinimum = "0";
    expect(() => parseTradeQuoteBundle(zeroPool, receipt, "buy", 1000n, 5)).toThrow(/positive output/i);
  });

  it("requires an explicit fee-inclusion fact for executable ETH exit", () => {
    const missing = bundle() as { market: { executableEthExitIncludesProjectFee?: boolean } };
    delete missing.market.executableEthExitIncludesProjectFee;
    expect(() => parseTradeQuoteBundle(missing, receipt, "buy", 1000n, 5)).toThrow(/includesProjectFee/i);

    const invalid = bundle() as { market: { executableEthExitIncludesProjectFee: unknown } };
    invalid.market.executableEthExitIncludesProjectFee = "yes";
    expect(() => parseTradeQuoteBundle(invalid, receipt, "buy", 1000n, 5)).toThrow(/includesProjectFee/i);
  });

  it("parses exactly one Zap-out route in Recovery and rejects dishonest shapes", () => {
    const parsed = parseTradeQuoteBundle(recoveryBundle(), receipt, "sellToETH", 1000n, 7);
    expect(parsed.routes).toHaveLength(1);
    expect(parsed.routes[0]).toMatchObject({ route: "zap", execution: { kind: "zapOut" } });
    expect(parsed.market).toBeNull();

    const missing = recoveryBundle() as { routes: unknown[] };
    missing.routes = [];
    expect(() => parseTradeQuoteBundle(missing, receipt, "sellToETH", 1000n, 7)).toThrow(/exactly one.*zap/i);

    const extra = recoveryBundle() as { routes: unknown[] };
    extra.routes.push((bundle() as { routes: unknown[] }).routes[0]);
    expect(() => parseTradeQuoteBundle(extra, receipt, "sellToETH", 1000n, 7)).toThrow(/exactly one.*zap/i);

    expect(() => parseTradeQuoteBundle(bundle(), receipt, "buy", 1000n, 7)).toThrow(/recovery.*sell/i);
  });

  it("parses exactly one pool sell route for a degraded Genesis exit", () => {
    const parsed = parseTradeQuoteBundle(degradedPoolBundle(), receipt, "sellToETH", 1000n, null, true);
    expect(parsed.routes).toHaveLength(1);
    expect(parsed.routes[0]).toMatchObject({ route: "pool", execution: { kind: "pool" } });
    expect(parsed.market).toBeNull();

    const extra = degradedPoolBundle() as { routes: unknown[] };
    extra.routes.push((recoveryBundle() as { routes: unknown[] }).routes[0]);
    expect(() => parseTradeQuoteBundle(extra, receipt, "sellToETH", 1000n, null, true)).toThrow(/exactly one.*pool/i);
    expect(() => parseTradeQuoteBundle(recoveryBundle(), receipt, "sellToETH", 1000n, null, true)).toThrow(/exactly one.*pool|must contain exactly/i);
    expect(() => parseTradeQuoteBundle(bundle(), receipt, "buy", 1000n, null, true)).toThrow(/degraded.*sell/i);
  });

  it("sends the complete receipt-bound service identity to the quote endpoint", async () => {
    let observed: Record<string, unknown> | undefined;
    const fetcher = async (_input: RequestInfo | URL, init?: RequestInit) => {
      observed = JSON.parse(String(init?.body)) as Record<string, unknown>;
      return new Response(JSON.stringify(bundle()), { status: 200, headers: { "content-type": "application/json" } });
    };
    await fetchTradeQuoteBundle({
      receipt,
      action: "buy",
      amountIn: 1000n,
      genesisState: 5,
      account: "0x1111111111111111111111111111111111111111",
      fetcher: fetcher as typeof fetch,
    });
    expect(observed).toMatchObject({
      serviceVersion: receipt.quoteService.serviceVersion,
      serviceIdentitySha256: receipt.quoteService.serviceIdentitySha256,
      serviceArtifactSha256: receipt.quoteService.serviceArtifactSha256,
      routeHash: receipt.routeHash,
      poolId: receipt.canonicalPoolKey.poolId,
    });
  });
});
