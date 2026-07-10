import type { Address } from "viem";

import type { ProjectCapabilities } from "./contracts";
import type { QuoteState, TradeAction } from "./quotes";

export type WalletState =
  | { status: "disconnected" }
  | { status: "wrongChain"; account: Address; chainId: number; expectedChainId: number }
  | { status: "rpcUnavailable"; account: Address; chainId: number }
  | { status: "connected"; account: Address; chainId: number };

export interface WalletObservation {
  hasProvider: boolean;
  account: Address | null;
  chainId: number | null;
  rpcReachable: boolean;
  targetChainId: number;
}

export function deriveWalletState(observation: WalletObservation): WalletState {
  if (!observation.hasProvider || !observation.account || observation.chainId === null) {
    return { status: "disconnected" };
  }

  if (observation.chainId !== observation.targetChainId) {
    return {
      status: "wrongChain",
      account: observation.account,
      chainId: observation.chainId,
      expectedChainId: observation.targetChainId,
    };
  }

  if (!observation.rpcReachable) {
    return { status: "rpcUnavailable", account: observation.account, chainId: observation.chainId };
  }

  return { status: "connected", account: observation.account, chainId: observation.chainId };
}

export const isWalletReady = (state: WalletState): state is Extract<WalletState, { status: "connected" }> =>
  state.status === "connected";

export function shouldUseDegradedPoolExit(
  action: TradeAction,
  project: {
    genesis: { state: number | null; trustworthy: boolean };
    capabilities: ProjectCapabilities;
  } | null,
): boolean {
  if (action !== "sellToETH" || !project) return false;
  const genesisAllowsIndependentExit = !project.genesis.trustworthy || project.genesis.state === 5;
  return genesisAllowsIndependentExit &&
    !project.capabilities.core.enabled &&
    project.capabilities.poolSell.enabled;
}

export function getWriteBlocker(input: {
  wallet: WalletState;
  receiptReady: boolean;
  project: {
    mintPaused: boolean | null;
    redeemPaused: boolean | null;
    genesis: { state: number | null; trustworthy: boolean };
    capabilities: ProjectCapabilities;
  } | null;
  quote: QuoteState;
  action: TradeAction;
}): string | null {
  if (input.wallet.status === "disconnected") return "Connect wallet to continue";
  if (input.wallet.status === "wrongChain") return "Switch to the configured Robinhood Chain network";
  if (input.wallet.status === "rpcUnavailable") return "Wallet RPC is unavailable";
  if (!input.receiptReady) return "A valid deployment receipt is required";
  if (!input.project) return "Verified on-chain state is unavailable";
  const genesisState = input.project.genesis.state;
  const genesisTrustworthy = input.project.genesis.trustworthy;
  if (input.action === "buy" && (!genesisTrustworthy || genesisState !== 5)) {
    return "Verified Genesis Finalized is required before buys";
  }
  if (input.action === "redeemInKind" && (!genesisTrustworthy || (genesisState !== 5 && genesisState !== 7))) {
    return "Verified Genesis must be Finalized or Recovery before in-kind redeem";
  }
  if (input.quote.status === "stale") return "Quote is stale — refresh required";
  if (input.quote.status !== "fresh") return "A complete fresh quote is required";
  if (input.action === "sellToETH") {
    if (input.quote.selected.route === "zap" && (
      !genesisTrustworthy || (genesisState !== 5 && genesisState !== 7)
    )) {
      return "Verified Genesis Finalized or Recovery is required for Zap-out";
    }
    if (input.quote.selected.route === "pool" && genesisTrustworthy && genesisState !== 5) {
      return "Canonical pool sells require Genesis Finalized";
    }
  }
  const capability = input.action === "redeemInKind"
    ? input.project.capabilities.inKind
    : input.quote.selected.route === "zap"
      ? input.project.capabilities.zap
      : input.action === "buy"
        ? input.project.capabilities.poolBuy
        : input.project.capabilities.poolSell;
  if (!capability.enabled) return capability.blockers[0] ?? "Selected route capability is unavailable";
  if (input.action === "buy" && input.quote.selected.route === "zap" && input.project.mintPaused) {
    return "New minting is paused";
  }
  const usesVaultRedeem = input.action === "redeemInKind" || input.quote.selected.route === "zap";
  if (usesVaultRedeem && input.action !== "buy" && input.project.redeemPaused) return "Vault redeems are paused";
  return null;
}
