import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";

import { App } from "../src/App";
import { DeferredClaimDialog, DeferredClaimsPanel, genesisStepStatus, GenesisRail, PortfolioPanel, TradePanel } from "../src/components";
import type { ProjectState } from "../src/contracts";
import type { QuoteState } from "../src/quotes";

describe("App", () => {
  it("renders the three actions and permanent unaudited risk disclosure", () => {
    const html = renderToStaticMarkup(<App />);
    expect(html).toContain("Buy");
    expect(html).toContain("Sell to ETH");
    expect(html).toContain("Redeem in kind");
    expect(html).toContain("UNAUDITED");
    expect(html).toContain("No guaranteed price floor");
    expect(html).toContain("Configured");
    expect(html).toContain("LiquidityPending");
    expect(html).toContain("Recovery");
    expect(html).toContain("Verify contracts &amp; addresses");
    expect(html).toContain("In-kind redeem guarantees quantity claims, not ETH value");
    expect(html).toContain("Phase 0 never rebalances");
    expect(html).not.toContain("100% backed");
    expect(html).not.toContain("always redeem");
    expect(html).not.toContain('status-value ok">Unavailable');
  });
});

describe("TradePanel", () => {
  it("does not mislabel a five-token in-kind output as ETH", () => {
    const quote = {
      status: "fresh",
      routes: [],
      selected: {
        route: "inKind",
        expectedOutput: 15n,
        minimumOutput: 15n,
        quotedAtMs: 1,
        blockNumber: 1n,
        costs: { projectFee: 0n, lpFee: 0n, underlyingFees: 0n, priceImpact: 0n, gas: 0n, total: 0n },
        failureBehavior: "Failed legs become claims",
        execution: {
          kind: "redeemInKind",
          shares: 1n,
          expectedAmounts: [10n * 10n ** 18n, 20n * 10n ** 18n, 30n * 10n ** 18n, 40n * 10n ** 18n, 50n * 10n ** 18n],
          minimumAmounts: [9n * 10n ** 18n, 19n * 10n ** 18n, 29n * 10n ** 18n, 38n * 10n ** 18n, 48n * 10n ** 18n],
        },
      },
    } satisfies Extract<QuoteState, { status: "fresh" }>;
    const html = renderToStaticMarkup(
      <TradePanel
        action="redeemInKind"
        amount="1"
        quote={quote}
        blocker={null}
        transactionStatus={null}
        onAction={() => undefined}
        onAmount={() => undefined}
        onReview={() => undefined}
        onRefresh={() => undefined}
      />,
    );
    expect(html).toContain("Five proportional outputs");
    expect(html).toContain("See constituent quantities");
    expect(html).toContain("Expected 10");
    expect(html).toContain("Minimum 9");
    expect(html).not.toContain("15 ETH");
  });

  it("shows LP and underlying fees as separate cost rows", () => {
    const quote = {
      status: "fresh",
      routes: [],
      selected: {
        route: "pool",
        expectedOutput: 15n,
        minimumOutput: 14n,
        quotedAtMs: 1,
        blockNumber: 1n,
        costs: { projectFee: 1n, lpFee: 2n, underlyingFees: 3n, priceImpact: 4n, gas: 5n, total: 15n },
        failureBehavior: "reverts",
        execution: { kind: "pool", amountIn: 1n, amountOutMinimum: 14n, value: 1n },
      },
    } satisfies Extract<QuoteState, { status: "fresh" }>;
    const html = renderToStaticMarkup(
      <TradePanel
        action="buy"
        amount="1"
        quote={quote}
        blocker={null}
        transactionStatus={null}
        onAction={() => undefined}
        onAmount={() => undefined}
        onReview={() => undefined}
        onRefresh={() => undefined}
      />,
    );
    expect(html).toContain("LP fee");
    expect(html).toContain("Estimated underlying fees");
    expect(html).not.toContain("LP / underlying fees");
  });

  it("provides complete ARIA table roles for the route comparison", () => {
    const html = renderToStaticMarkup(
      <TradePanel
        action="buy"
        amount=""
        quote={{ status: "idle" }}
        blocker="Enter an amount"
        transactionStatus={null}
        onAction={() => undefined}
        onAmount={() => undefined}
        onReview={() => undefined}
        onRefresh={() => undefined}
      />,
    );
    expect(html.match(/role="columnheader"/g)).toHaveLength(4);
    expect(html.match(/role="cell"/g)).toHaveLength(8);
  });

  it("labels the absent canonical pool honestly in Recovery Zap-only mode", () => {
    const zapRoute = {
      route: "zap",
      complete: true,
      expectedOutput: 100n,
      minimumOutput: 95n,
      quotedAtMs: 1,
      blockNumber: 1n,
      blockHash: `0x${"a".repeat(64)}`,
      costs: { projectFee: 1n, lpFee: 0n, underlyingFees: 1n, priceImpact: 1n, gas: 1n, total: 4n },
      failureBehavior: "reverts",
      execution: { kind: "zapOut", shares: 1n, minEthPerLeg: [1n, 1n, 1n, 1n, 1n], minTotalEth: 95n },
    } as const;
    const quote = {
      status: "fresh",
      routes: [zapRoute],
      selected: { ...zapRoute },
    } satisfies Extract<QuoteState, { status: "fresh" }>;
    const html = renderToStaticMarkup(
      <TradePanel
        action="sellToETH"
        genesisState={7}
        amount="1"
        quote={quote}
        blocker={null}
        transactionStatus={null}
        onAction={() => undefined}
        onAmount={() => undefined}
        onReview={() => undefined}
        onRefresh={() => undefined}
      />,
    );
    expect(html).toContain("Canonical v4 pool");
    expect(html).toContain("Unavailable · launch pool not finalized");
    expect(html).toContain("Best net");
  });

  it("labels the Genesis-degraded pool-only exit and never fabricates Zap availability", () => {
    const poolRoute = {
      route: "pool",
      complete: true,
      expectedOutput: 100n,
      minimumOutput: 95n,
      quotedAtMs: 1,
      blockNumber: 1n,
      blockHash: `0x${"a".repeat(64)}`,
      costs: { projectFee: 1n, lpFee: 1n, underlyingFees: 0n, priceImpact: 1n, gas: 1n, total: 4n },
      failureBehavior: "reverts",
      execution: { kind: "pool", amountIn: 1n, amountOutMinimum: 95n, value: 0n },
    } as const;
    const quote = { status: "fresh", routes: [poolRoute], selected: { ...poolRoute } } satisfies Extract<QuoteState, { status: "fresh" }>;
    const html = renderToStaticMarkup(
      <TradePanel
        action="sellToETH"
        degradedPoolExit
        routeCapabilities={{ pool: true, zap: false }}
        amount="1"
        quote={quote}
        blocker={null}
        transactionStatus={null}
        onAction={() => undefined}
        onAmount={() => undefined}
        onReview={() => undefined}
        onRefresh={() => undefined}
      />,
    );
    expect(html).toContain("EXIT-ONLY DEGRADED MODE");
    expect(html).toContain("Genesis/core verification is unavailable");
    expect(html).toContain("Unavailable · degraded system verification");
    expect(html).toContain("Best net");
  });
});

describe("GenesisRail", () => {
  it("renders the connected user's concrete Refund claim amounts", () => {
    const project = {
      basket: [
        { symbol: "CASHCAT", decimals: 18 },
        { symbol: "DIH", decimals: 18 },
        { symbol: "ARROW", decimals: 18 },
        { symbol: "MARIAN", decimals: 18 },
        { symbol: "4663", decimals: 18 },
      ],
      genesis: {
        state: 6,
        label: "Refund",
        remainingSeconds: 0n,
        trancheNonce: 2n,
        totalExecutedETH: 10n,
        userCommittedETH: 2n * 10n ** 18n,
        metfClaimed: false,
        claims: {
          metf: 0n,
          refundEth: 1n * 10n ** 18n,
          refundTokens: [1n * 10n ** 18n, 2n, null, 4n, 5n],
          recoveryFee: 0n,
        },
      },
    } as unknown as ProjectState;
    const html = renderToStaticMarkup(<GenesisRail project={project} />);
    expect(html).toContain("Refund ETH");
    expect(html).toContain("1 ETH");
    expect(html).toContain("CASHCAT 1");
    expect(html).toContain("ARROW unavailable");
    expect(html).toContain("Tranche nonce");
    expect(html).toContain("Genesis reserves 1% of participant ETH exactly once");
    expect(html).toContain("Refund or Recovery returns it pro rata");
    expect(html).toContain("no second Zap fee");
    expect(html).not.toContain("Executed tranches");
  });

  it("does not mark mutually exclusive Genesis branches as passed", () => {
    expect(genesisStepStatus(6, 5)).toBe("");
    expect(genesisStepStatus(6, 6)).toBe("active");
    expect(genesisStepStatus(7, 5)).toBe("");
    expect(genesisStepStatus(7, 6)).toBe("");
    expect(genesisStepStatus(7, 7)).toBe("active");
  });
});

describe("DeferredClaimDialog", () => {
  it("shows the gross debit separately from the enforced minimum net before wallet send", () => {
    const html = renderToStaticMarkup(
      <DeferredClaimDialog
        review={{
          symbol: "DIH",
          token: "0x0000000000000000000000000000000000000002",
          decimals: 18,
          units: 4n * 10n ** 17n,
          grossQuote: 4n * 10n ** 17n,
          minNetAmount: 388n * 10n ** 15n,
          receiver: "0x0000000000000000000000000000000000000013",
          target: "0x0000000000000000000000000000000000000102",
          blockNumber: 123n,
        }}
        accepted={false}
        busy={false}
        error={null}
        onAccepted={() => undefined}
        onCancel={() => undefined}
        onConfirm={() => undefined}
      />,
    );
    expect(html).toContain("Confirm DIH deferred claim");
    expect(html).toContain("Current gross quote");
    expect(html).toContain("Minimum net received");
    expect(html).toContain("the gross quote is not the exact received amount");
    expect(html).toContain("disabled");
  });
});

describe("PortfolioPanel", () => {
  it("uses the on-chain amount per mETF rather than quote-service basket quantities", () => {
    const project = {
      metfBalance: 0n,
      mintPaused: false,
      redeemPaused: false,
      basket: [
        { symbol: "CASHCAT", decimals: 18, amountPerMetf: 7n * 10n ** 18n, deferredUnits: 0n, quarantined: false, balanceQueryable: false },
        { symbol: "DIH", decimals: 18, amountPerMetf: 2n, deferredUnits: 0n, quarantined: false, balanceQueryable: true },
        { symbol: "ARROW", decimals: 18, amountPerMetf: 3n, deferredUnits: 0n, quarantined: false, balanceQueryable: true },
        { symbol: "MARIAN", decimals: 18, amountPerMetf: 4n, deferredUnits: 0n, quarantined: false, balanceQueryable: true },
        { symbol: "4663", decimals: 18, amountPerMetf: 5n, deferredUnits: 0n, quarantined: false, balanceQueryable: true },
      ],
    } as unknown as ProjectState;
    const bundle = {
      market: {
        indicativeNav: 0n,
        executableEthExit: 0n,
        executableEthExitIncludesProjectFee: true,
        poolMarketPrice: 0n,
        premiumDiscountBps: 0,
        basket: [
          { symbol: "CASHCAT", amountPerMetf: 999n, startWeightBps: 2000, currentWeightBps: 5000 },
          { symbol: "DIH", amountPerMetf: 999n, startWeightBps: 2000, currentWeightBps: 1500 },
          { symbol: "ARROW", amountPerMetf: 999n, startWeightBps: 2000, currentWeightBps: 1400 },
          { symbol: "MARIAN", amountPerMetf: 999n, startWeightBps: 2000, currentWeightBps: 1200 },
          { symbol: "4663", amountPerMetf: 999n, startWeightBps: 2000, currentWeightBps: 900 },
        ],
      },
    } as unknown as import("../src/quotes").TradeQuoteBundle;
    const html = renderToStaticMarkup(
      <PortfolioPanel wallet={{ status: "connected", account: "0x1111111111111111111111111111111111111111", chainId: 46630 }} project={project} bundle={bundle} stateError={null} />,
    );
    expect(html).toContain("50.00% · 7");
    expect(html).toContain("accounting telemetry");
    expect(html).toContain("Executable ETH exit (after project fee)");
    expect(html).not.toContain("+50.00%");
  });

  it("labels a market exit as before project fee when the quote says so", () => {
    const bundle = {
      market: {
        indicativeNav: 0n,
        executableEthExit: 1n,
        executableEthExitIncludesProjectFee: false,
        poolMarketPrice: 0n,
        premiumDiscountBps: 0,
        basket: [],
      },
    } as unknown as import("../src/quotes").TradeQuoteBundle;
    const html = renderToStaticMarkup(
      <PortfolioPanel wallet={{ status: "disconnected" }} project={null} bundle={bundle} stateError={null} />,
    );
    expect(html).toContain("Executable ETH exit (before project fee)");
  });
});

describe("DeferredClaimsPanel", () => {
  it("renders an explicit user-selected partial-unit action only for open claims", () => {
    const project = {
      capabilities: { core: { enabled: true, blockers: [] } },
      basket: [
        { symbol: "CASHCAT", decimals: 18, deferredUnits: 0n },
        { symbol: "DIH", decimals: 18, deferredUnits: 1n * 10n ** 18n },
        { symbol: "ARROW", decimals: 18, deferredUnits: 0n },
        { symbol: "MARIAN", decimals: 18, deferredUnits: 0n },
        { symbol: "4663", decimals: 18, deferredUnits: 0n },
      ],
    } as unknown as ProjectState;
    const html = renderToStaticMarkup(
      <DeferredClaimsPanel
        project={project}
        busyIndex={null}
        status={null}
        error={null}
        onClaim={() => undefined}
      />,
    );
    expect(html).toContain('aria-label="DIH deferred claim"');
    expect(html).toContain("1 units available");
    expect(html).toContain("Review DIH claim");
    expect(html).not.toContain("Review CASHCAT claim");
  });
});
