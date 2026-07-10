import { describe, expect, it } from "vitest";

import { deriveWalletState, getWriteBlocker, shouldUseDegradedPoolExit } from "../src/state";
import type { QuoteState } from "../src/quotes";

const account = "0x1111111111111111111111111111111111111111" as const;

describe("deriveWalletState", () => {
  it("reports disconnected when no injected account exists", () => {
    expect(
      deriveWalletState({ hasProvider: false, account: null, chainId: null, rpcReachable: false, targetChainId: 46630 }),
    ).toEqual({ status: "disconnected" });
  });

  it("keeps the wrong-chain state distinct", () => {
    expect(
      deriveWalletState({ hasProvider: true, account, chainId: 1, rpcReachable: true, targetChainId: 46630 }),
    ).toEqual({ status: "wrongChain", account, chainId: 1, expectedChainId: 46630 });
  });

  it("keeps an RPC failure distinct from disconnect", () => {
    expect(
      deriveWalletState({ hasProvider: true, account, chainId: 46630, rpcReachable: false, targetChainId: 46630 }),
    ).toEqual({ status: "rpcUnavailable", account, chainId: 46630 });
  });

  it("reports connected only on the configured reachable chain", () => {
    expect(
      deriveWalletState({ hasProvider: true, account, chainId: 46630, rpcReachable: true, targetChainId: 46630 }),
    ).toEqual({ status: "connected", account, chainId: 46630 });
  });
});

describe("degraded pool-exit priority", () => {
  const capabilities = {
    core: { enabled: false, blockers: ["core drift"] },
    inKind: { enabled: false, blockers: ["core drift"] },
    zap: { enabled: false, blockers: ["core drift"] },
    poolBuy: { enabled: false, blockers: ["core drift"] },
    poolSell: { enabled: true, blockers: [] },
    warnings: [],
  };

  it("never overrides trustworthy Recovery with a pool-only quote mode", () => {
    expect(shouldUseDegradedPoolExit("sellToETH", {
      genesis: { state: 7, trustworthy: true },
      capabilities,
    })).toBe(false);
  });

  it("allows exit-only mode only for untrusted Genesis or trustworthy Finalized", () => {
    expect(shouldUseDegradedPoolExit("sellToETH", {
      genesis: { state: null, trustworthy: false },
      capabilities,
    })).toBe(true);
    expect(shouldUseDegradedPoolExit("sellToETH", {
      genesis: { state: 5, trustworthy: true },
      capabilities,
    })).toBe(true);
    expect(shouldUseDegradedPoolExit("buy", {
      genesis: { state: null, trustworthy: false },
      capabilities,
    })).toBe(false);
  });
});

describe("write guards", () => {
  const wallet = { status: "connected", account, chainId: 46630 } as const;
  const freshQuote = (route: "pool" | "zap" | "inKind" = "pool") => ({
    status: "fresh",
    routes: [],
    selected: {
      route,
      expectedOutput: 1n,
      minimumOutput: 1n,
      quotedAtMs: 1,
      blockNumber: 1n,
      costs: { projectFee: 0n, lpFee: 0n, underlyingFees: 0n, priceImpact: 0n, gas: 0n, total: 0n },
      failureBehavior: "reverts",
      execution: route === "inKind"
        ? { kind: "redeemInKind" as const, shares: 1n, expectedAmounts: [1n, 1n, 1n, 1n, 1n] as const, minimumAmounts: [0n, 0n, 0n, 0n, 0n] as const }
        : route === "zap"
          ? { kind: "zapOut" as const, shares: 1n, minEthPerLeg: [1n, 1n, 1n, 1n, 1n] as const, minTotalEth: 1n }
          : { kind: "pool" as const, amountIn: 1n, amountOutMinimum: 1n, value: 1n },
    },
  }) satisfies Extract<QuoteState, { status: "fresh" }>;
  const project = {
    mintPaused: false,
    redeemPaused: false,
    genesis: { state: 5, trustworthy: true },
    capabilities: {
      core: { enabled: true, blockers: [] },
      inKind: { enabled: true, blockers: [] },
      zap: { enabled: true, blockers: [] },
      poolBuy: { enabled: true, blockers: [] },
      poolSell: { enabled: true, blockers: [] },
      warnings: [],
    },
  };

  it("requires a validated receipt and verified on-chain state", () => {
    expect(getWriteBlocker({ wallet, receiptReady: false, project, quote: freshQuote(), action: "buy" })).toMatch(/receipt/i);
  });

  it("uses only the exact selected route capability", () => {
    const limited = {
      ...project,
      capabilities: {
        ...project.capabilities,
        zap: { enabled: false, blockers: ["Zap route binding mismatch"] },
        poolBuy: { enabled: false, blockers: ["feeHook runtime mismatch"] },
        poolSell: { enabled: false, blockers: ["Permit2 runtime mismatch"] },
      },
    };
    expect(getWriteBlocker({ wallet, receiptReady: true, project: limited, quote: freshQuote("inKind"), action: "redeemInKind" })).toBeNull();
    expect(getWriteBlocker({ wallet, receiptReady: true, project: limited, quote: freshQuote("zap"), action: "sellToETH" })).toMatch(/zap route binding/i);
    expect(getWriteBlocker({ wallet, receiptReady: true, project: limited, quote: freshQuote("pool"), action: "buy" })).toMatch(/feehook runtime/i);
    expect(getWriteBlocker({ wallet, receiptReady: true, project: limited, quote: freshQuote("pool"), action: "sellToETH" })).toMatch(/permit2 runtime/i);
  });

  it("blocks only the Zap/Vault buy while minting is paused", () => {
    expect(
      getWriteBlocker({ wallet, receiptReady: true, project: { ...project, mintPaused: true }, quote: freshQuote("zap"), action: "buy" }),
    ).toMatch(/minting is paused/i);
    expect(
      getWriteBlocker({ wallet, receiptReady: true, project: { ...project, mintPaused: true }, quote: freshQuote("pool"), action: "buy" }),
    ).toBeNull();
  });

  it("blocks in-kind and Zap-out while redeem is paused but leaves a pool sale possible", () => {
    expect(
      getWriteBlocker({ wallet, receiptReady: true, project: { ...project, redeemPaused: true }, quote: freshQuote("inKind"), action: "redeemInKind" }),
    ).toMatch(/redeems are paused/i);
    expect(
      getWriteBlocker({ wallet, receiptReady: true, project: { ...project, redeemPaused: true }, quote: freshQuote("zap"), action: "sellToETH" }),
    ).toMatch(/redeems are paused/i);
    expect(
      getWriteBlocker({ wallet, receiptReady: true, project: { ...project, redeemPaused: true }, quote: freshQuote("pool"), action: "sellToETH" }),
    ).toBeNull();
  });

  it("permits only a fresh complete route", () => {
    expect(getWriteBlocker({ wallet, receiptReady: true, project, quote: freshQuote(), action: "buy" })).toBeNull();
    expect(getWriteBlocker({ wallet, receiptReady: true, project, quote: { status: "stale", routes: [] }, action: "buy" })).toMatch(/stale/i);
  });

  it("fails closed before Finalized even when a quote is fresh", () => {
    for (const state of [0, 1, 2, 3, 4, 6]) {
      const preLaunch = { ...project, genesis: { state, trustworthy: true } };
      expect(getWriteBlocker({ wallet, receiptReady: true, project: preLaunch, quote: freshQuote("pool"), action: "buy" })).toMatch(/genesis finalized/i);
      expect(getWriteBlocker({ wallet, receiptReady: true, project: preLaunch, quote: freshQuote("pool"), action: "sellToETH" })).toMatch(/genesis finalized/i);
      expect(getWriteBlocker({ wallet, receiptReady: true, project: preLaunch, quote: freshQuote("inKind"), action: "redeemInKind" })).toMatch(/finalized or recovery/i);
    }
  });

  it("allows only in-kind and Zap-out in Recovery", () => {
    const recovery = { ...project, genesis: { state: 7, trustworthy: true } };
    expect(getWriteBlocker({ wallet, receiptReady: true, project: recovery, quote: freshQuote("pool"), action: "buy" })).toMatch(/genesis finalized/i);
    expect(getWriteBlocker({ wallet, receiptReady: true, project: recovery, quote: freshQuote("pool"), action: "sellToETH" })).toMatch(/pool.*finalized/i);
    expect(getWriteBlocker({ wallet, receiptReady: true, project: recovery, quote: freshQuote("zap"), action: "sellToETH" })).toBeNull();
    expect(getWriteBlocker({ wallet, receiptReady: true, project: recovery, quote: freshQuote("inKind"), action: "redeemInKind" })).toBeNull();
  });

  it("keeps only the verified pool-sell exit open when Genesis is degraded", () => {
    const degraded = {
      ...project,
      genesis: { state: null, trustworthy: false },
      capabilities: {
        ...project.capabilities,
        core: { enabled: false, blockers: ["GenesisEscrow runtime mismatch"] },
        inKind: { enabled: false, blockers: ["GenesisEscrow runtime mismatch"] },
        zap: { enabled: false, blockers: ["GenesisEscrow runtime mismatch"] },
        poolBuy: { enabled: false, blockers: ["GenesisEscrow runtime mismatch"] },
        poolSell: { enabled: true, blockers: [] },
      },
    };
    expect(getWriteBlocker({ wallet, receiptReady: true, project: degraded, quote: freshQuote("pool"), action: "sellToETH" })).toBeNull();
    expect(getWriteBlocker({ wallet, receiptReady: true, project: degraded, quote: freshQuote("pool"), action: "buy" })).toMatch(/verified genesis finalized/i);
    expect(getWriteBlocker({ wallet, receiptReady: true, project: degraded, quote: freshQuote("inKind"), action: "redeemInKind" })).toMatch(/verified genesis/i);
    expect(getWriteBlocker({ wallet, receiptReady: true, project: degraded, quote: freshQuote("zap"), action: "sellToETH" })).toMatch(/verified genesis/i);
  });
});
