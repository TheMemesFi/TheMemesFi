import { useCallback, useEffect, useMemo, useState } from "react";
import {
  createPublicClient,
  createWalletClient,
  defineChain,
  parseUnits,
  type Address,
} from "viem";

import {
  ConfirmationDialog,
  DeferredClaimDialog,
  GenesisRail,
  Header,
  PortfolioPanel,
  RiskBand,
  TradePanel,
  VerificationPanel,
} from "./components";
import { loadDeploymentReceipt, type DeploymentReceipt } from "./config";
import {
  readDeferredClaimPreview,
  readProjectState,
  readRedeemPreview,
  type DeferredClaimPreviewClient,
  type ProjectReadClient,
  type ProjectState,
  type RedeemPreviewClient,
} from "./contracts";
import {
  classifyQuoteState,
  fetchTradeQuoteBundle,
  type QuoteState,
  type RedeemPreview,
  type RouteQuote,
  type TradeAction,
  type TradeQuoteBundle,
} from "./quotes";
import { deriveWalletState, getWriteBlocker, shouldUseDegradedPoolExit } from "./state";
import { buildDeferredClaimPlan, buildTransactionSequence } from "./transactions";
import { asTransport, observeProvider, type InjectedProvider } from "./wallet";

type ReceiptStatus = "loading" | "valid" | "invalid";

interface QuoteRequestState {
  phase: "idle" | "loading" | "ready" | "error";
  routes: readonly RouteQuote[];
  bundle: TradeQuoteBundle | null;
  redeemPreview?: RedeemPreview;
  error?: string;
}

interface DeferredClaimReview {
  index: number;
  symbol: string;
  token: Address;
  decimals: number;
  units: bigint;
  availableUnits: bigint;
  grossQuote: bigint;
  minNetAmount: bigint;
  receiver: Address;
  target: Address;
  blockNumber: bigint;
}

const EMPTY_QUOTE: QuoteRequestState = { phase: "idle", routes: [], bundle: null };
const TARGET_CHAIN_ID = 46630;

function errorMessage(error: unknown): string {
  if (error instanceof Error && error.message) return error.message;
  return "Unknown wallet or RPC error";
}

function makeChain(receipt: DeploymentReceipt | null) {
  return defineChain({
    id: receipt?.chainId ?? TARGET_CHAIN_ID,
    name: receipt?.networkName ?? "Robinhood Chain Testnet",
    nativeCurrency: { name: "Ether", symbol: "ETH", decimals: 18 },
    rpcUrls: { default: { http: [] } },
    blockExplorers: receipt ? { default: { name: "Explorer", url: receipt.explorerBaseUrl } } : undefined,
  });
}

export function App() {
  const [receipt, setReceipt] = useState<DeploymentReceipt | null>(null);
  const [receiptStatus, setReceiptStatus] = useState<ReceiptStatus>("loading");
  const [receiptError, setReceiptError] = useState<string | null>(null);
  const [walletObservation, setWalletObservation] = useState<{
    hasProvider: boolean;
    account: Address | null;
    chainId: number | null;
    rpcReachable: boolean;
  }>({ hasProvider: false, account: null, chainId: null, rpcReachable: false });
  const [walletBusy, setWalletBusy] = useState(false);
  const [project, setProject] = useState<ProjectState | null>(null);
  const [projectError, setProjectError] = useState<string | null>(null);
  const [observedBlock, setObservedBlock] = useState(0n);
  const [action, setAction] = useState<TradeAction>("buy");
  const [amount, setAmount] = useState("");
  const [quoteRequest, setQuoteRequest] = useState<QuoteRequestState>(EMPTY_QUOTE);
  const [quoteRefresh, setQuoteRefresh] = useState(0);
  const [clockMs, setClockMs] = useState(() => Date.now());
  const [confirmationOpen, setConfirmationOpen] = useState(false);
  const [riskAccepted, setRiskAccepted] = useState(false);
  const [transactionBusy, setTransactionBusy] = useState(false);
  const [transactionError, setTransactionError] = useState<string | null>(null);
  const [transactionStatus, setTransactionStatus] = useState<string | null>(null);
  const [claimBusyIndex, setClaimBusyIndex] = useState<number | null>(null);
  const [claimStatus, setClaimStatus] = useState<string | null>(null);
  const [claimError, setClaimError] = useState<string | null>(null);
  const [claimReview, setClaimReview] = useState<DeferredClaimReview | null>(null);
  const [claimRiskAccepted, setClaimRiskAccepted] = useState(false);

  const chain = useMemo(() => makeChain(receipt), [receipt]);
  const provider: InjectedProvider | undefined = typeof window === "undefined" ? undefined : window.ethereum;
  const wallet = deriveWalletState({
    ...walletObservation,
    targetChainId: receipt?.chainId ?? TARGET_CHAIN_ID,
  });
  const degradedPoolExit = shouldUseDegradedPoolExit(action, project);

  const readClient = useMemo(() => {
    if (!provider) return null;
    return createPublicClient({ chain, transport: asTransport(provider) });
  }, [provider, chain]);

  useEffect(() => {
    const receiptUrl = import.meta.env.VITE_METF_RECEIPT_URL || "/deployments/46630.json";
    const controller = new AbortController();
    setReceiptStatus("loading");
    loadDeploymentReceipt(receiptUrl, (input, init) => fetch(input, { ...init, signal: controller.signal }))
      .then((loaded) => {
        setReceipt(loaded);
        setReceiptStatus("valid");
        setReceiptError(null);
      })
      .catch((error) => {
        if (controller.signal.aborted) return;
        setReceipt(null);
        setReceiptStatus("invalid");
        setReceiptError(errorMessage(error));
      });
    return () => controller.abort();
  }, []);

  const refreshWallet = useCallback(async (requestAccounts = false) => {
    if (!provider) {
      setWalletObservation({ hasProvider: false, account: null, chainId: null, rpcReachable: false });
      return;
    }
    try {
      const observed = await observeProvider(provider, requestAccounts);
      setObservedBlock(observed.blockNumber);
      setWalletObservation({ hasProvider: true, account: observed.account, chainId: observed.chainId, rpcReachable: true });
    } catch (error) {
      setWalletObservation((current) => ({ ...current, hasProvider: true, rpcReachable: false }));
      throw error;
    }
  }, [provider]);

  useEffect(() => {
    if (!provider) return;
    void refreshWallet(false).catch(() => undefined);
    const listener = () => void refreshWallet(false).catch(() => undefined);
    provider.on?.("accountsChanged", listener);
    provider.on?.("chainChanged", listener);
    return () => {
      provider.removeListener?.("accountsChanged", listener);
      provider.removeListener?.("chainChanged", listener);
    };
  }, [provider, refreshWallet]);

  const connect = async () => {
    setWalletBusy(true);
    setProjectError(null);
    try {
      await refreshWallet(true);
    } catch (error) {
      setProjectError(errorMessage(error));
    } finally {
      setWalletBusy(false);
    }
  };

  const switchChain = async () => {
    if (!provider) return;
    setWalletBusy(true);
    try {
      await provider.request({
        method: "wallet_switchEthereumChain",
        params: [{ chainId: `0x${(receipt?.chainId ?? TARGET_CHAIN_ID).toString(16)}` }],
      });
      await refreshWallet(false);
    } catch (error) {
      setProjectError(`${errorMessage(error)}. Add the network in your wallet, then retry.`);
    } finally {
      setWalletBusy(false);
    }
  };

  useEffect(() => {
    if (!readClient || !receipt || wallet.status !== "connected") {
      setProject(null);
      return;
    }
    let cancelled = false;
    const load = async () => {
      try {
        const next = await readProjectState(readClient as unknown as ProjectReadClient, receipt, wallet.account);
        if (cancelled) return;
        setProject(next);
        setObservedBlock(next.blockNumber);
        setProjectError(null);
      } catch (error) {
        if (cancelled) return;
        setProject(null);
        setProjectError(errorMessage(error));
      }
    };
    void load();
    const timer = window.setInterval(() => void load(), 8_000);
    return () => {
      cancelled = true;
      window.clearInterval(timer);
    };
  }, [readClient, receipt, wallet.status, wallet.status === "connected" ? wallet.account : null]);

  useEffect(() => {
    if (!readClient || wallet.status !== "connected") return;
    const poll = async () => {
      try {
        const block = await readClient.getBlockNumber();
        setObservedBlock(block);
        setWalletObservation((current) => ({ ...current, rpcReachable: true }));
      } catch {
        setWalletObservation((current) => ({ ...current, rpcReachable: false }));
      }
    };
    const timer = window.setInterval(() => void poll(), 1_500);
    return () => window.clearInterval(timer);
  }, [readClient, wallet.status]);

  useEffect(() => {
    const timer = window.setInterval(() => setClockMs(Date.now()), 1_000);
    return () => window.clearInterval(timer);
  }, []);

  const parsedAmount = useMemo(() => {
    if (!amount || !/^\d*(?:\.\d{0,18})?$/.test(amount)) return null;
    try {
      const value = parseUnits(amount, 18);
      return value > 0n ? value : null;
    } catch {
      return null;
    }
  }, [amount]);

  useEffect(() => {
    if (!parsedAmount) {
      setQuoteRequest(EMPTY_QUOTE);
      return;
    }
    if (!receipt || !readClient || wallet.status !== "connected" || !project) {
      setQuoteRequest({ phase: "error", routes: [], bundle: null, error: "Wallet, receipt and verified chain state are required" });
      return;
    }
    const controller = new AbortController();
    setQuoteRequest({ phase: "loading", routes: [], bundle: null });
    const load = async () => {
      try {
        if (action === "redeemInKind") {
          if (!project.capabilities.inKind.enabled) {
            throw new Error(project.capabilities.inKind.blockers[0] ?? "In-kind capability is unavailable");
          }
          const preview = await readRedeemPreview(readClient as unknown as RedeemPreviewClient, receipt, parsedAmount, wallet.account);
          if (controller.signal.aborted) return;
          setQuoteRequest({ phase: "ready", routes: [], bundle: null, redeemPreview: preview });
        } else {
          const bundle = await fetchTradeQuoteBundle({
            receipt,
            action,
            amountIn: parsedAmount,
            account: wallet.account,
            genesisState: project.genesis.state,
            degradedPoolExit,
            signal: controller.signal,
          });
          if (controller.signal.aborted) return;
          setQuoteRequest({ phase: "ready", routes: bundle.routes, bundle });
        }
      } catch (error) {
        if (controller.signal.aborted) return;
        setQuoteRequest({ phase: "error", routes: [], bundle: null, error: errorMessage(error) });
      }
    };
    void load();
    return () => controller.abort();
  }, [
    parsedAmount,
    action,
    receipt,
    readClient,
    wallet.status,
    wallet.status === "connected" ? wallet.account : null,
    project?.genesis.state,
    project?.capabilities.inKind.enabled,
    degradedPoolExit,
    quoteRefresh,
  ]);

  const quote: QuoteState = useMemo(() => classifyQuoteState({
    phase: quoteRequest.phase,
    action,
    genesisState: project?.genesis.state ?? null,
    degradedPoolExit,
    routeCapabilities: project ? {
      pool: action === "buy" ? project.capabilities.poolBuy.enabled : project.capabilities.poolSell.enabled,
      zap: project.capabilities.zap.enabled,
    } : undefined,
    routes: quoteRequest.routes,
    nowMs: clockMs,
    currentBlock: observedBlock,
    redeemPreview: quoteRequest.redeemPreview,
    error: quoteRequest.error,
  }), [
    quoteRequest,
    action,
    clockMs,
    observedBlock,
    project?.genesis.state,
    degradedPoolExit,
    project?.capabilities.poolBuy.enabled,
    project?.capabilities.poolSell.enabled,
    project?.capabilities.zap.enabled,
  ]);

  const blocker = getWriteBlocker({
    wallet,
    receiptReady: receiptStatus === "valid" && Boolean(receipt),
    project,
    quote,
    action,
  });

  const plannedTransactions = useMemo(() => {
    if (!receipt || !project || wallet.status !== "connected" || quote.status !== "fresh") return 0;
    try {
      return buildTransactionSequence({
        action,
        account: wallet.account,
        receipt,
        quote: quote.selected,
        approvals: project.approvals,
        capabilities: project.capabilities,
        nowSeconds: Math.floor(clockMs / 1_000),
      }).length;
    } catch {
      return 0;
    }
  }, [receipt, project, wallet, quote, action, clockMs]);

  const openConfirmation = () => {
    if (blocker) return;
    setRiskAccepted(false);
    setTransactionError(null);
    setConfirmationOpen(true);
  };

  const submitTransaction = async () => {
    if (!provider || !readClient || !receipt || wallet.status !== "connected" || quote.status !== "fresh") return;
    setTransactionBusy(true);
    setTransactionError(null);
    try {
      setTransactionStatus("Re-verifying runtime code and on-chain state…");
      const liveProject = await readProjectState(
        readClient as unknown as ProjectReadClient,
        receipt,
        wallet.account,
      );
      setProject(liveProject);
      setObservedBlock(liveProject.blockNumber);
      const liveDegradedPoolExit = shouldUseDegradedPoolExit(action, liveProject);
      const liveQuote = classifyQuoteState({
        phase: quoteRequest.phase,
        action,
        genesisState: liveProject.genesis.state,
        degradedPoolExit: liveDegradedPoolExit,
        routeCapabilities: {
          pool: action === "buy"
            ? liveProject.capabilities.poolBuy.enabled
            : liveProject.capabilities.poolSell.enabled,
          zap: liveProject.capabilities.zap.enabled,
        },
        routes: quoteRequest.routes,
        redeemPreview: quoteRequest.redeemPreview,
        error: quoteRequest.error,
        nowMs: Date.now(),
        currentBlock: liveProject.blockNumber,
      });
      if (liveQuote.status !== "fresh" || liveQuote.selected.route !== quote.selected.route) {
        throw new Error("Capability or quote mode changed — refresh and review again");
      }
      const liveBlocker = getWriteBlocker({
        wallet,
        receiptReady: receiptStatus === "valid",
        project: liveProject,
        quote: liveQuote,
        action,
      });
      if (liveBlocker) throw new Error(liveBlocker);
      const plans = buildTransactionSequence({
        action,
        account: wallet.account,
        receipt,
        quote: liveQuote.selected,
        approvals: liveProject.approvals,
        capabilities: liveProject.capabilities,
        nowSeconds: Math.floor(Date.now() / 1_000),
      });
      const walletClient = createWalletClient({ account: wallet.account, chain, transport: asTransport(provider) });
      const prerequisitePlans = plans.slice(0, -1).filter((plan) => plan.kind === "approval");
      const plansToSend = prerequisitePlans.length > 0 ? prerequisitePlans : plans;
      let lastHash: `0x${string}` | null = null;
      for (let index = 0; index < plansToSend.length; index += 1) {
        const plan = plansToSend[index];
        setTransactionStatus(`Step ${index + 1}/${plansToSend.length}: ${plan.label}`);
        const hash = await walletClient.sendTransaction({
          account: plan.account,
          to: plan.to,
          data: plan.data,
          value: plan.value,
        });
        lastHash = hash;
        setTransactionStatus(`${plan.label} submitted ${hash.slice(0, 12)}…`);
        if (readClient) await readClient.waitForTransactionReceipt({ hash, confirmations: 1 });
      }
      if (prerequisitePlans.length > 0) {
        if (readClient) {
          const refreshed = await readProjectState(readClient as unknown as ProjectReadClient, receipt, wallet.account);
          setProject(refreshed);
          setObservedBlock(refreshed.blockNumber);
        }
        setTransactionStatus("Approvals confirmed. Review a fresh execution quote before the swap.");
        setConfirmationOpen(false);
        setQuoteRefresh((value) => value + 1);
        return;
      }
      setTransactionStatus(lastHash ? `Confirmed ${lastHash.slice(0, 12)}…` : "Confirmed");
      setConfirmationOpen(false);
      setQuoteRefresh((value) => value + 1);
    } catch (error) {
      setTransactionError(errorMessage(error));
    } finally {
      setTransactionBusy(false);
    }
  };

  const reviewDeferredClaim = async (index: number, units: bigint) => {
    if (!provider || !readClient || !receipt || wallet.status !== "connected") return;
    setClaimBusyIndex(index);
    setClaimStatus("Reading the current gross claim quote…");
    setClaimError(null);
    try {
      const liveProject = await readProjectState(
        readClient as unknown as ProjectReadClient,
        receipt,
        wallet.account,
      );
      if (!liveProject.capabilities.core.enabled) {
        throw new Error(liveProject.capabilities.core.blockers[0] ?? "Core runtime verification failed");
      }
      const claim = liveProject.basket[index];
      const receiptToken = receipt.tokens[index];
      if (!claim || !receiptToken || claim.address.toLowerCase() !== receiptToken.address.toLowerCase()) {
        throw new Error("Deferred claim is outside the immutable receipt basket");
      }
      const available = claim.deferredUnits;
      if (available === null || units <= 0n || units > available) {
        throw new Error("Claim units exceed the currently available deferred units");
      }
      const preview = await readDeferredClaimPreview(
        readClient as unknown as DeferredClaimPreviewClient,
        receipt,
        wallet.account,
        claim.address,
        units,
      );
      if (!preview.queryable || preview.quotedUnits !== units || preview.effectiveSupply <= 0n || preview.payout <= 0n) {
        throw new Error("Deferred claim preview is unavailable or inconsistent");
      }
      const minNetAmount = (preview.payout * 97n) / 100n;
      if (minNetAmount <= 0n) throw new Error("Deferred claim minimum payout rounds to zero");
      setProject(liveProject);
      setObservedBlock(liveProject.blockNumber);
      setClaimRiskAccepted(false);
      setClaimReview({
        index,
        symbol: claim.symbol,
        token: claim.address,
        decimals: claim.decimals,
        units,
        availableUnits: available,
        grossQuote: preview.payout,
        minNetAmount,
        receiver: wallet.account,
        target: receipt.contracts.basketVault.address,
        blockNumber: liveProject.blockNumber,
      });
      setClaimStatus(null);
    } catch (error) {
      setClaimStatus(null);
      setClaimError(errorMessage(error));
    } finally {
      setClaimBusyIndex(null);
    }
  };

  const submitDeferredClaim = async () => {
    if (!provider || !readClient || !receipt || wallet.status !== "connected" || !claimReview) return;
    const reviewed = claimReview;
    setClaimBusyIndex(reviewed.index);
    setClaimStatus("Re-verifying the reviewed claim before wallet confirmation…");
    setClaimError(null);
    try {
      if (
        wallet.account.toLowerCase() !== reviewed.receiver.toLowerCase()
        || receipt.contracts.basketVault.address.toLowerCase() !== reviewed.target.toLowerCase()
      ) {
        throw new Error("Wallet, receipt or claim target changed — review again");
      }
      const liveProject = await readProjectState(
        readClient as unknown as ProjectReadClient,
        receipt,
        wallet.account,
      );
      if (!liveProject.capabilities.core.enabled) {
        throw new Error(liveProject.capabilities.core.blockers[0] ?? "Core runtime verification failed");
      }
      const claim = liveProject.basket[reviewed.index];
      const receiptToken = receipt.tokens[reviewed.index];
      if (
        !claim || !receiptToken
        || claim.address.toLowerCase() !== reviewed.token.toLowerCase()
        || receiptToken.address.toLowerCase() !== reviewed.token.toLowerCase()
      ) {
        throw new Error("Deferred claim is outside the immutable receipt basket");
      }
      const available = claim.deferredUnits;
      if (available === null || reviewed.units <= 0n || reviewed.units > available) {
        throw new Error("Claim units exceed the currently available deferred units");
      }
      if (available !== reviewed.availableUnits) {
        setClaimReview(null);
        setClaimRiskAccepted(false);
        throw new Error("Available claim units changed — review the claim again");
      }
      const preview = await readDeferredClaimPreview(
        readClient as unknown as DeferredClaimPreviewClient,
        receipt,
        wallet.account,
        reviewed.token,
        reviewed.units,
      );
      const currentMinNet = (preview.payout * 97n) / 100n;
      if (
        !preview.queryable || preview.quotedUnits !== reviewed.units || preview.effectiveSupply <= 0n
        || preview.payout <= 0n || currentMinNet <= 0n
      ) {
        throw new Error("Deferred claim preview is unavailable or inconsistent");
      }
      if (preview.payout !== reviewed.grossQuote || currentMinNet !== reviewed.minNetAmount) {
        setClaimReview(null);
        setClaimRiskAccepted(false);
        throw new Error("Claim quote changed — review the current gross quote and minimum again");
      }
      const plan = buildDeferredClaimPlan({
        account: wallet.account,
        receipt,
        token: reviewed.token,
        availableUnits: available,
        units: reviewed.units,
        minNetAmount: reviewed.minNetAmount,
      });
      const walletClient = createWalletClient({ account: wallet.account, chain, transport: asTransport(provider) });
      setClaimStatus(`Claiming ${reviewed.symbol} units…`);
      const hash = await walletClient.sendTransaction({
        account: plan.account,
        to: plan.to,
        data: plan.data,
        value: plan.value,
      });
      await readClient.waitForTransactionReceipt({ hash, confirmations: 1 });
      const refreshed = await readProjectState(
        readClient as unknown as ProjectReadClient,
        receipt,
        wallet.account,
      );
      setProject(refreshed);
      setObservedBlock(refreshed.blockNumber);
      const expectedRemaining = available - reviewed.units;
      if (refreshed.basket[reviewed.index]?.deferredUnits !== expectedRemaining) {
        throw new Error("Claim confirmed, but the remaining on-chain units could not be verified");
      }
      setClaimStatus(`Claim confirmed · ${reviewed.symbol} remaining units verified`);
      setClaimReview(null);
      setClaimRiskAccepted(false);
      setQuoteRefresh((value) => value + 1);
    } catch (error) {
      setClaimStatus(null);
      setClaimError(errorMessage(error));
    } finally {
      setClaimBusyIndex(null);
    }
  };

  return (
    <div className="app-shell">
      <Header wallet={wallet} busy={walletBusy} onConnect={() => void connect()} onSwitchChain={() => void switchChain()} />
      <main className="workspace">
        <div className="primary-grid">
          <TradePanel
            action={action}
            genesisState={project?.genesis.state}
            degradedPoolExit={degradedPoolExit}
            routeCapabilities={project ? {
              pool: action === "buy" ? project.capabilities.poolBuy.enabled : project.capabilities.poolSell.enabled,
              zap: project.capabilities.zap.enabled,
            } : undefined}
            amount={amount}
            quote={quote}
            blocker={blocker}
            transactionStatus={transactionStatus}
            tokenDecimals={project?.basket.map((token) => token.decimals)}
            onAction={(next) => {
              setAction(next);
              setTransactionStatus(null);
            }}
            onAmount={(value) => {
              if (/^\d*(?:\.\d{0,18})?$/.test(value)) setAmount(value);
            }}
            onReview={openConfirmation}
            onRefresh={() => setQuoteRefresh((value) => value + 1)}
          />
          <PortfolioPanel
            wallet={wallet}
            project={project}
            bundle={quoteRequest.bundle}
            stateError={projectError}
            claimBusyIndex={claimBusyIndex}
            claimStatus={claimStatus}
            claimError={claimError}
            onClaim={(index, units) => void reviewDeferredClaim(index, units)}
          />
        </div>
        <GenesisRail project={project} />
        <VerificationPanel
          receipt={receipt}
          receiptStatus={receiptStatus}
          receiptError={receiptError}
          project={project}
        />
      </main>
      <RiskBand />
      {confirmationOpen ? (
        <ConfirmationDialog
          action={action}
          quote={quote}
          accepted={riskAccepted}
          busy={transactionBusy}
          transactionCount={plannedTransactions}
          error={transactionError}
          onAccepted={setRiskAccepted}
          onCancel={() => setConfirmationOpen(false)}
          onConfirm={() => void submitTransaction()}
        />
      ) : null}
      {claimReview ? (
        <DeferredClaimDialog
          review={claimReview}
          accepted={claimRiskAccepted}
          busy={claimBusyIndex !== null}
          error={claimError}
          onAccepted={setClaimRiskAccepted}
          onCancel={() => {
            setClaimReview(null);
            setClaimRiskAccepted(false);
            setClaimError(null);
          }}
          onConfirm={() => void submitDeferredClaim()}
        />
      ) : null}
    </div>
  );
}
