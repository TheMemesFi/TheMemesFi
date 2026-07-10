import { describe, expect, it } from "vitest";

import { decodeFunctionData, toFunctionSelector } from "viem";

import { buildDeferredClaimPlan, buildTransactionPlan, buildTransactionSequence } from "../src/transactions";
import type { DeploymentReceipt } from "../src/config";
import type { SelectedQuote } from "../src/quotes";

const account = "0x1111111111111111111111111111111111111111" as const;
const zap = "0x2222222222222222222222222222222222222222" as const;
const vault = "0x3333333333333333333333333333333333333333" as const;
const router = "0x4444444444444444444444444444444444444444" as const;
const permit2 = "0x5555555555555555555555555555555555555555" as const;

const receipt = {
  chainId: 46630,
  canonicalPoolKey: {
    currency0: "0x0000000000000000000000000000000000000000",
    currency1: "0x6666666666666666666666666666666666666666",
    fee: 3000,
    tickSpacing: 60,
    hooks: "0x7777777777777777777777777777777777777777",
  },
  contracts: {
    zapRouter: { address: zap },
    basketVault: { address: vault },
    metf: { address: "0x6666666666666666666666666666666666666666" },
  },
  tokens: [
    { symbol: "CASHCAT", address: "0x8888888888888888888888888888888888888888", decimals: 18 },
    { symbol: "DIH", address: "0x9999999999999999999999999999999999999999", decimals: 18 },
    { symbol: "ARROW", address: "0xaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa", decimals: 18 },
    { symbol: "MARIAN", address: "0xbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb", decimals: 18 },
    { symbol: "4663", address: "0xcccccccccccccccccccccccccccccccccccccccc", decimals: 18 },
  ],
  infrastructure: {
    universalRouter: { address: router, codehash: `0x${"1".repeat(64)}` },
    permit2: { address: permit2, codehash: `0x${"2".repeat(64)}` },
  },
} as unknown as DeploymentReceipt;
const capabilities = {
  core: { enabled: true, blockers: [] },
  inKind: { enabled: true, blockers: [] },
  zap: { enabled: true, blockers: [] },
  poolBuy: { enabled: true, blockers: [] },
  poolSell: { enabled: true, blockers: [] },
  warnings: [],
} as const;

function selected(execution: SelectedQuote["execution"]): SelectedQuote {
  return {
    route: execution.kind === "redeemInKind" ? "inKind" : execution.kind === "pool" ? "pool" : "zap",
    expectedOutput: 100n,
    minimumOutput: 95n,
    quotedAtMs: 1_000,
    blockNumber: 10n,
    costs: { projectFee: 1n, lpFee: 1n, underlyingFees: 1n, priceImpact: 1n, gas: 1n, total: 5n },
    failureBehavior: "reverts",
    execution,
  };
}

describe("buildTransactionPlan", () => {
  it("encodes an exact partial deferred-unit claim and rejects over-claiming", () => {
    const plan = buildDeferredClaimPlan({
      account,
      receipt,
      token: receipt.tokens[1].address,
      availableUnits: 1n * 10n ** 18n,
      units: 4n * 10n ** 17n,
      minNetAmount: 77n,
    });
    expect(plan.to).toBe(vault);
    expect(plan.value).toBe(0n);
    expect(plan.data.slice(0, 10)).toBe(toFunctionSelector("claim(address,uint256,address,uint256)"));
    expect(decodeFunctionData({
      abi: [{
        type: "function",
        name: "claim",
        stateMutability: "nonpayable",
        inputs: [
          { name: "token", type: "address" },
          { name: "units", type: "uint256" },
          { name: "receiver", type: "address" },
          { name: "minNetAmount", type: "uint256" },
        ],
        outputs: [
          { name: "debit", type: "uint256" },
          { name: "credit", type: "uint256" },
        ],
      }] as const,
      data: plan.data,
    }).args).toEqual([receipt.tokens[1].address, 4n * 10n ** 17n, account, 77n]);
    expect(() => buildDeferredClaimPlan({
      account,
      receipt,
      token: receipt.tokens[1].address,
      availableUnits: 1n,
      units: 2n,
      minNetAmount: 1n,
    })).toThrow(/available deferred units/i);
  });

  it("binds a Zap-in to the immutable ZapRouter and receiver", () => {
    const plan = buildTransactionPlan({
      action: "buy",
      account,
      receipt,
      quote: selected({
        kind: "zapIn",
        ethSplits: [198n, 198n, 198n, 198n, 198n],
        minTokenOut: [1n, 2n, 3n, 4n, 5n],
        expectedTokenRefunds: [0n, 0n, 0n, 0n, 0n],
        minShares: 95n,
        value: 1_000n,
      }),
    });
    expect(plan.to).toBe(zap);
    expect(plan.value).toBe(1_000n);
    expect(plan.data).toMatch(/^0x[0-9a-f]+$/);
  });

  it("rejects a malformed Zap split before any wallet write", () => {
    expect(() =>
      buildTransactionPlan({
        action: "buy",
        account,
        receipt,
        quote: selected({
          kind: "zapIn",
          ethSplits: [199n, 198n, 198n, 198n, 198n],
          minTokenOut: [1n, 2n, 3n, 4n, 5n],
          expectedTokenRefunds: [0n, 0n, 0n, 0n, 0n],
          minShares: 95n,
          value: 1_000n,
        }),
      }),
    ).toThrow(/99 percent/i);
  });

  it("locally encodes the exact canonical pool instead of trusting server calldata", () => {
    const plan = buildTransactionPlan({
      action: "buy",
      account,
      receipt,
      quote: selected({ kind: "pool", amountIn: 1_000n, amountOutMinimum: 95n, value: 1_000n }),
    });
    expect(plan.to).toBe(router);
    expect(plan.value).toBe(1_000n);
    expect(plan.data).toMatch(/^0x[0-9a-f]+$/);
  });

  it("builds in-kind redemption without an ETH route", () => {
    const plan = buildTransactionPlan({
      action: "redeemInKind",
      account,
      receipt,
      quote: selected({
        kind: "redeemInKind",
        shares: 10n,
        expectedAmounts: [2n, 3n, 4n, 5n, 6n],
        minimumAmounts: [1n, 2n, 3n, 4n, 5n],
      }),
    });
    expect(plan.to).toBe(vault);
    expect(plan.value).toBe(0n);
  });

  it("prepends exact-amount ERC20 and Permit2 approvals to a pool sale when needed", () => {
    const quote = selected({ kind: "pool", amountIn: 100n, amountOutMinimum: 95n, value: 0n });
    const plans = buildTransactionSequence({
      action: "sellToETH",
      account,
      receipt,
      quote,
      approvals: {
        metfToZap: 0n,
        metfToPermit2: 0n,
        permit2ToUniversalRouter: 0n,
        permit2Expiration: 0,
      },
      capabilities,
      nowSeconds: 1_000,
    });
    expect(plans.map((plan) => plan.label)).toEqual(["Approve mETF for Permit2", "Approve Universal Router in Permit2", "Swap through canonical v4 pool"]);
    expect(plans[0].to).toBe(receipt.contracts.metf.address);
    expect(plans[1].to).toBe(permit2);
    expect(plans[2].to).toBe(router);
  });

  it("prepends only the ZapRouter approval required by a Zap sale", () => {
    const quote = selected({
      kind: "zapOut",
      shares: 100n,
      minEthPerLeg: [1n, 1n, 1n, 1n, 1n],
      minTotalEth: 95n,
    });
    const plans = buildTransactionSequence({
      action: "sellToETH",
      account,
      receipt,
      quote,
      approvals: {
        metfToZap: 0n,
        metfToPermit2: 0n,
        permit2ToUniversalRouter: 0n,
        permit2Expiration: 0,
      },
      capabilities,
      nowSeconds: 1_000,
    });
    expect(plans.map((plan) => plan.label)).toEqual(["Approve mETF for ZapRouter", "Sell through five-leg Zap"]);
  });

  it("applies the selected capability gate before constructing approval paths", () => {
    const poolQuote = selected({ kind: "pool", amountIn: 100n, amountOutMinimum: 95n, value: 0n });
    expect(() => buildTransactionSequence({
      action: "sellToETH",
      account,
      receipt,
      quote: poolQuote,
      approvals: { metfToZap: 0n, metfToPermit2: 0n, permit2ToUniversalRouter: 0n, permit2Expiration: 0 },
      capabilities: { ...capabilities, poolSell: { enabled: false, blockers: ["Universal Router runtime mismatch"] } },
      nowSeconds: 1_000,
    })).toThrow(/universal router runtime/i);

    const zapQuote = selected({
      kind: "zapOut",
      shares: 100n,
      minEthPerLeg: [1n, 1n, 1n, 1n, 1n],
      minTotalEth: 95n,
    });
    expect(buildTransactionSequence({
      action: "sellToETH",
      account,
      receipt,
      quote: zapQuote,
      approvals: { metfToZap: 0n, metfToPermit2: 0n, permit2ToUniversalRouter: 0n, permit2Expiration: 0 },
      capabilities: { ...capabilities, poolSell: { enabled: false, blockers: ["Universal Router runtime mismatch"] } },
      nowSeconds: 1_000,
    }).map((plan) => plan.label)).toEqual(["Approve mETF for ZapRouter", "Sell through five-leg Zap"]);
  });

  it("uses poolBuy without Permit2 but requires poolSell before any Permit2 approval", () => {
    const permit2Drift = {
      ...capabilities,
      poolBuy: { enabled: true, blockers: [] },
      poolSell: { enabled: false, blockers: ["Permit2 runtime mismatch"] },
    };
    expect(buildTransactionSequence({
      action: "buy",
      account,
      receipt,
      quote: selected({ kind: "pool", amountIn: 100n, amountOutMinimum: 95n, value: 100n }),
      approvals: { metfToZap: 0n, metfToPermit2: 0n, permit2ToUniversalRouter: 0n, permit2Expiration: 0 },
      capabilities: permit2Drift,
      nowSeconds: 1_000,
    }).map((plan) => plan.label)).toEqual(["Swap through canonical v4 pool"]);

    expect(() => buildTransactionSequence({
      action: "sellToETH",
      account,
      receipt,
      quote: selected({ kind: "pool", amountIn: 100n, amountOutMinimum: 95n, value: 0n }),
      approvals: { metfToZap: 0n, metfToPermit2: 0n, permit2ToUniversalRouter: 0n, permit2Expiration: 0 },
      capabilities: permit2Drift,
      nowSeconds: 1_000,
    })).toThrow(/permit2 runtime/i);
  });
});
