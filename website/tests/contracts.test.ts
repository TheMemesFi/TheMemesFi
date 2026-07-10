import { describe, expect, it } from "vitest";
import { keccak256, type Address, type Hex } from "viem";

import {
  calculateGenesisClaims,
  isZapRouteBindingVerified,
  readCodeStatus,
  readProjectState,
  readRedeemPreview,
} from "../src/contracts";
import type { DeploymentReceipt } from "../src/config";

const bytecode = "0x6000" as Hex;
const codehash = keccak256(bytecode);
const addresses = Array.from({ length: 19 }, (_, index) =>
  `0x${(index + 1).toString(16).padStart(40, "0")}` as Address,
);
const symbols = ["CASHCAT", "DIH", "ARROW", "MARIAN", "4663"] as const;
const contractKeys = [
  "metf",
  "basketVault",
  "zapRouter",
  "feeCollector",
  "feeHook",
  "genesisEscrow",
  "liquiditySeedEscrow",
  "liquidityLock",
] as const;
const infrastructureKeys = ["poolManager", "positionManager", "universalRouter", "quoter", "permit2"] as const;

const contracts = Object.fromEntries(
  contractKeys.map((key, index) => [key, { address: addresses[index], codehash }]),
) as DeploymentReceipt["contracts"];
const infrastructure = Object.fromEntries(
  infrastructureKeys.map((key, index) => [key, { address: addresses[index + 13], codehash }]),
) as DeploymentReceipt["infrastructure"];

const receipt = {
  chainId: 46630,
  contracts,
  tokens: symbols.map((symbol, index) => ({ symbol, address: addresses[index + 8], decimals: 18 })),
  routeHash: `0x${"a".repeat(64)}`,
  canonicalPoolKey: { poolId: `0x${"b".repeat(64)}` },
  infrastructure,
} as unknown as DeploymentReceipt;

function makeProjectClient(options: {
  mismatchAddress?: Address;
  badRouteBinding?: boolean;
  badPoolBinding?: boolean;
  failOptionalReads?: boolean;
} = {}) {
  return {
    async getBytecode({ address }: { address: Address }) {
      return address === options.mismatchAddress ? ("0x6001" as Hex) : bytecode;
    },
    async getBlockNumber() {
      return 12_345n;
    },
    async getBlock() {
      return { timestamp: 1_800_000_000n };
    },
    async readContract(request: { address: Address; functionName: string; args?: readonly unknown[] }) {
      const { address, functionName, args = [] } = request;
      const optionalRead = address === contracts.zapRouter.address ||
        address === contracts.feeHook.address ||
        address === contracts.feeCollector.address ||
        address === receipt.infrastructure.permit2.address ||
        (address === contracts.metf.address && functionName === "allowance");
      if (options.failOptionalReads && optionalRead) throw new Error("optional RPC read failed");
      if (address === contracts.metf.address && functionName === "balanceOf") return 100n;
      if (address === contracts.metf.address && functionName === "totalSupply") return 1_000n;
      if (address === contracts.metf.address && functionName === "allowance") return 0n;
      if (address === receipt.infrastructure.permit2.address && functionName === "allowance") return [0n, 0, 0];
      if (address === contracts.basketVault.address && functionName === "basket") return receipt.tokens.map((token) => token.address);
      if (address === contracts.basketVault.address && functionName === "mintPaused") return false;
      if (address === contracts.basketVault.address && functionName === "redeemPausedUntil") return 0n;
      if (address === contracts.basketVault.address && functionName === "quarantined") return args[0] === receipt.tokens[2].address;
      if (address === contracts.basketVault.address && functionName === "deferredUnits") return args[1] === receipt.tokens[1].address ? 7n : 0n;
      if (address === contracts.basketVault.address && functionName === "balanceStatus") {
        const queryable = args[0] !== receipt.tokens[0].address;
        return [queryable, queryable ? 10_000n : 9_000n, 9_000n, 0n];
      }
      if (address === contracts.zapRouter.address && functionName === "routeHash") return receipt.routeHash;
      if (address === contracts.zapRouter.address && functionName === "computeRouteHash") {
        return options.badRouteBinding ? `0x${"c".repeat(64)}` : receipt.routeHash;
      }
      if (address === contracts.zapRouter.address && functionName === "routesFinalized") return true;
      if (address === contracts.zapRouter.address && functionName === "setupAuthority") return "0x0000000000000000000000000000000000000000";
      if (address === contracts.feeHook.address && functionName === "canonicalPoolId") {
        return options.badPoolBinding ? `0x${"d".repeat(64)}` : receipt.canonicalPoolKey.poolId;
      }
      if (address === contracts.genesisEscrow.address && functionName === "state") return 1;
      if (address === contracts.genesisEscrow.address && functionName === "windowEnd") return 1_800_001_000n;
      if (address === contracts.genesisEscrow.address && functionName === "launchDeadline") return 1_800_010_000n;
      if (address === contracts.genesisEscrow.address && functionName === "totalExecutedETH") return 25n;
      if (address === contracts.genesisEscrow.address && functionName === "basketBudget") return 100n;
      if (address === contracts.genesisEscrow.address && functionName === "userCommittedETH") return 5n;
      if (address === contracts.genesisEscrow.address && functionName === "metfClaimed") return false;
      if (address === contracts.genesisEscrow.address && functionName === "trancheNonce") return 3n;
      if (address === contracts.feeCollector.address && functionName === "totalProjectFeesReceived") return 9n;
      if (address === contracts.liquiditySeedEscrow.address && functionName === "prefundedETH") return 11n;
      if (address === contracts.liquidityLock.address && functionName === "lockedTokenId") return 12n;
      throw new Error(`unexpected ${address}:${functionName}`);
    },
  };
}

describe("receipt-bound contract state", () => {
  it("records runtime evidence for all eight project and five infrastructure contracts", async () => {
    const seen: Address[] = [];
    const status = await readCodeStatus(
      {
        async getBytecode({ address }) {
          seen.push(address);
          return bytecode;
        },
      },
      receipt,
    );
    expect(seen).toEqual([
      ...contractKeys.map((key) => contracts[key].address),
      ...infrastructureKeys.map((key) => infrastructure[key].address),
    ]);
    expect(status.verifiedCount).toBe(13);
  });

  it("classifies mismatches without turning every optional dependency into a global blocker", async () => {
    const hookStatus = await readCodeStatus(makeProjectClient({ mismatchAddress: contracts.feeHook.address }), receipt);
    expect(hookStatus.project.feeHook.status).toBe("mismatch");
    expect(hookStatus.verifiedCount).toBe(12);

    const routerStatus = await readCodeStatus(makeProjectClient({ mismatchAddress: infrastructure.universalRouter.address }), receipt);
    expect(routerStatus.infrastructure.universalRouter.status).toBe("mismatch");
  });

  it("accepts a Zap route binding only when both hashes, finalization and renounced setup authority agree", () => {
    const valid = {
      storedRouteHash: receipt.routeHash,
      computedRouteHash: receipt.routeHash,
      receiptRouteHash: receipt.routeHash,
      routesFinalized: true,
      setupAuthority: "0x0000000000000000000000000000000000000000" as Address,
    };
    expect(isZapRouteBindingVerified(valid)).toBe(true);
    expect(isZapRouteBindingVerified({ ...valid, storedRouteHash: `0x${"d".repeat(64)}` })).toBe(false);
    expect(isZapRouteBindingVerified({ ...valid, computedRouteHash: `0x${"c".repeat(64)}` })).toBe(false);
    expect(isZapRouteBindingVerified({ ...valid, routesFinalized: false })).toBe(false);
    expect(isZapRouteBindingVerified({ ...valid, setupAuthority: addresses[18] })).toBe(false);
  });

  it("reads balances, claims, pauses, quarantine, route, pool and Genesis state", async () => {
    const state = await readProjectState(makeProjectClient(), receipt, addresses[18]);
    expect(state.blockNumber).toBe(12_345n);
    expect(state.metfBalance).toBe(100n);
    expect(state.basket[1].deferredUnits).toBe(7n);
    expect(state.basket[2].quarantined).toBe(true);
    expect(state.basket[0]).toMatchObject({ balanceQueryable: false, freeBalance: 9_000n, accountedBalance: 9_000n });
    expect(state.basket[1].balanceQueryable).toBe(true);
    expect(state.genesis.label).toBe("Open");
    expect(state.genesis.trancheNonce).toBe(3n);
    expect(state.genesis.claims).toEqual({
      metf: 0n,
      refundEth: 0n,
      refundTokens: [0n, 0n, 0n, 0n, 0n],
      recoveryFee: 0n,
    });
    expect(state.routeHashVerified).toBe(true);
    expect(state.canonicalPoolVerified).toBe(true);
    expect(state.capabilities).toMatchObject({
      core: { enabled: true },
      inKind: { enabled: true },
      zap: { enabled: true },
      poolBuy: { enabled: true },
      poolSell: { enabled: true },
    });
    expect(state.approvals).toEqual({
      metfToZap: 0n,
      metfToPermit2: 0n,
      permit2ToUniversalRouter: 0n,
      permit2Expiration: 0,
    });
  });

  it("keeps in-kind enabled across every optional Zap, pool and Quoter runtime mismatch", async () => {
    const irrelevantToInKind = [
      contracts.zapRouter.address,
      contracts.feeCollector.address,
      contracts.feeHook.address,
      infrastructure.poolManager.address,
      infrastructure.universalRouter.address,
      infrastructure.permit2.address,
      infrastructure.quoter.address,
    ];
    for (const mismatchAddress of irrelevantToInKind) {
      const state = await readProjectState(makeProjectClient({ mismatchAddress }), receipt, addresses[18]);
      expect(state.capabilities.inKind.enabled, mismatchAddress).toBe(true);
    }
  });

  it("blocks only capabilities whose exact runtime or binding dependency is invalid", async () => {
    for (const mismatchAddress of [contracts.zapRouter.address, contracts.feeCollector.address]) {
      const state = await readProjectState(makeProjectClient({ mismatchAddress }), receipt, addresses[18]);
      expect(state.capabilities.zap.enabled, mismatchAddress).toBe(false);
      expect(state.capabilities.inKind.enabled, mismatchAddress).toBe(true);
    }
    for (const mismatchAddress of [
      contracts.feeHook.address,
      contracts.feeCollector.address,
      infrastructure.poolManager.address,
      infrastructure.universalRouter.address,
    ]) {
      const state = await readProjectState(makeProjectClient({ mismatchAddress }), receipt, addresses[18]);
      expect(state.capabilities.poolBuy.enabled, mismatchAddress).toBe(false);
      expect(state.capabilities.poolSell.enabled, mismatchAddress).toBe(false);
      expect(state.capabilities.inKind.enabled, mismatchAddress).toBe(true);
    }
    const badRoute = await readProjectState(makeProjectClient({ badRouteBinding: true }), receipt, addresses[18]);
    expect(badRoute.capabilities.zap.enabled).toBe(false);
    expect(badRoute.capabilities.poolBuy.enabled).toBe(true);
    expect(badRoute.capabilities.poolSell.enabled).toBe(true);
    expect(badRoute.capabilities.inKind.enabled).toBe(true);

    const badPool = await readProjectState(makeProjectClient({ badPoolBinding: true }), receipt, addresses[18]);
    expect(badPool.capabilities.poolBuy.enabled).toBe(false);
    expect(badPool.capabilities.poolSell.enabled).toBe(false);
    expect(badPool.capabilities.zap.enabled).toBe(true);
    expect(badPool.capabilities.inKind.enabled).toBe(true);
  });

  it("does not make Permit2 a pool-buy dependency but requires it for pool sells", async () => {
    const state = await readProjectState(
      makeProjectClient({ mismatchAddress: infrastructure.permit2.address }),
      receipt,
      addresses[18],
    );
    expect(state.capabilities.poolBuy.enabled).toBe(true);
    expect(state.capabilities.poolSell.enabled).toBe(false);
  });

  it("treats Quoter and optional telemetry read failures as warnings, not in-kind blockers", async () => {
    const quoterMismatch = await readProjectState(
      makeProjectClient({ mismatchAddress: infrastructure.quoter.address }),
      receipt,
      addresses[18],
    );
    expect(quoterMismatch.capabilities.inKind.enabled).toBe(true);
    expect(quoterMismatch.capabilities.poolBuy.enabled).toBe(true);
    expect(quoterMismatch.capabilities.poolSell.enabled).toBe(true);
    expect(quoterMismatch.capabilities.warnings.join(" ")).toMatch(/quoter/i);

    const failedOptionalReads = await readProjectState(makeProjectClient({ failOptionalReads: true }), receipt, addresses[18]);
    expect(failedOptionalReads.capabilities.inKind.enabled).toBe(true);
    expect(failedOptionalReads.capabilities.zap.enabled).toBe(false);
    expect(failedOptionalReads.capabilities.poolBuy.enabled).toBe(false);
    expect(failedOptionalReads.capabilities.poolSell.enabled).toBe(false);
    expect(failedOptionalReads.totalProjectFeesReceived).toBeNull();
  });

  it("keeps the independent pool-sell exit open across every non-mETF core runtime drift", async () => {
    for (const mismatchAddress of [
      contracts.basketVault.address,
      contracts.genesisEscrow.address,
      contracts.liquidityLock.address,
      contracts.liquiditySeedEscrow.address,
      infrastructure.positionManager.address,
    ]) {
      const state = await readProjectState(makeProjectClient({ mismatchAddress }), receipt, addresses[18]);
      expect(state.capabilities.core.enabled, mismatchAddress).toBe(false);
      expect(state.capabilities.inKind.enabled, mismatchAddress).toBe(false);
      expect(state.capabilities.zap.enabled, mismatchAddress).toBe(false);
      expect(state.capabilities.poolBuy.enabled, mismatchAddress).toBe(false);
      expect(state.capabilities.poolSell.enabled, mismatchAddress).toBe(true);
    }
  });

  it("treats mETF runtime drift as relevant to every token write path", async () => {
    const state = await readProjectState(
      makeProjectClient({ mismatchAddress: contracts.metf.address }),
      receipt,
      addresses[18],
    );
    expect(state.capabilities.inKind.enabled).toBe(false);
    expect(state.capabilities.zap.enabled).toBe(false);
    expect(state.capabilities.poolBuy.enabled).toBe(false);
    expect(state.capabilities.poolSell.enabled).toBe(false);
  });

  it("keeps ZapRouter completely irrelevant to both pool directions", async () => {
    const state = await readProjectState(
      makeProjectClient({ mismatchAddress: contracts.zapRouter.address }),
      receipt,
      addresses[18],
    );
    expect(state.capabilities.zap.enabled).toBe(false);
    expect(state.capabilities.inKind.enabled).toBe(true);
    expect(state.capabilities.poolBuy.enabled).toBe(true);
    expect(state.capabilities.poolSell.enabled).toBe(true);
  });

  it("marks a drifted Genesis as degraded while preserving verified pool-sell capability", async () => {
    const state = await readProjectState(
      makeProjectClient({ mismatchAddress: contracts.genesisEscrow.address }),
      receipt,
      addresses[18],
    );
    expect(state.genesis).toMatchObject({ state: null, trustworthy: false, label: "Unavailable" });
    expect(state.capabilities.poolSell.enabled).toBe(true);
    expect(state.capabilities.warnings.join(" ")).toMatch(/degraded.*pool.*sell|pool.*sell.*degraded/i);
  });
});

describe("Genesis claim display math", () => {
  it("shows exact pro-rata mETF, Refund and Recovery claims for the active state", () => {
    const common = {
      userCommittedETH: 20n,
      totalCommittedETH: 100n,
      metfClaimed: false,
      refundEthBalance: 500n,
      refundEthAvailableUnits: 20n,
      refundEthRemainingUnits: 80n,
      refundTokenPayouts: [1n, 2n, null, 4n, 5n] as const,
      recoveryFeeBalance: 250n,
      recoveryFeeAvailableUnits: 20n,
      recoveryFeeRemainingUnits: 100n,
    };
    expect(calculateGenesisClaims({ ...common, state: 5 }).metf).toBe(199_999_999_999_999_999_999_800_000n);
    expect(calculateGenesisClaims({ ...common, state: 6 })).toMatchObject({
      refundEth: 125n,
      refundTokens: [1n, 2n, null, 4n, 5n],
    });
    expect(calculateGenesisClaims({ ...common, state: 7 })).toMatchObject({
      metf: 199_999_999_999_999_999_999_800_000n,
      recoveryFee: 50n,
    });
  });

  it("never divides by zero or repeats a claimed mETF entitlement", () => {
    expect(
      calculateGenesisClaims({
        state: 7,
        userCommittedETH: 20n,
        totalCommittedETH: 0n,
        metfClaimed: true,
        refundEthBalance: 0n,
        refundEthAvailableUnits: 0n,
        refundEthRemainingUnits: 0n,
        refundTokenPayouts: [null, null, null, null, null],
        recoveryFeeBalance: 1n,
        recoveryFeeAvailableUnits: 1n,
        recoveryFeeRemainingUnits: 0n,
      }),
    ).toMatchObject({ metf: 0n, refundEth: 0n, recoveryFee: 0n });
  });
});

describe("in-kind quote evidence", () => {
  it("includes a live gas estimate in the on-chain redeem preview", async () => {
    const client = {
      async getBlockNumber() { return 999n; },
      async readContract() { return [1n, 2n, 3n, 4n, 5n]; },
      async estimateContractGas() { return 21_000n; },
      async getGasPrice() { return 2n; },
    };
    const preview = await readRedeemPreview(
      client,
      receipt,
      10n,
      addresses[18],
      1_000,
    );
    expect(preview).toMatchObject({
      shares: 10n,
      blockNumber: 999n,
      quotedAtMs: 1_000,
      gasCost: 42_000n,
      amounts: [1n, 2n, 3n, 4n, 5n],
      minimumAmounts: [0n, 1n, 2n, 3n, 4n],
    });
  });

  it("floors every in-kind minimum to 97 percent of its independent preview leg", async () => {
    let estimatedArgs: readonly unknown[] = [];
    const client = {
      async getBlockNumber() { return 999n; },
      async readContract() { return [101n, 200n, 999n, 10_000n, 0n]; },
      async estimateContractGas(request: { args: readonly unknown[] }) {
        estimatedArgs = request.args;
        return 21_000n;
      },
      async getGasPrice() { return 2n; },
    };
    const preview = await readRedeemPreview(client, receipt, 10n, addresses[18]);
    expect(preview.minimumAmounts).toEqual([97n, 194n, 969n, 9_700n, 0n]);
    expect(estimatedArgs[1]).toEqual(preview.minimumAmounts);
  });
});
