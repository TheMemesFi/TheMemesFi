import { useState, type ReactNode } from "react";
import { parseUnits, type Address } from "viem";

import { GENESIS_LABELS, type ProjectState } from "./contracts";
import { BASKET_SYMBOLS, INFRASTRUCTURE_KEYS, PROJECT_CONTRACT_KEYS, type DeploymentReceipt } from "./config";
import { formatBps, formatDuration, formatTimestamp, formatTokenAmount, formatWeightBps, shortAddress, shortHash } from "./format";
import type { QuoteState, TradeAction, TradeQuoteBundle } from "./quotes";
import type { WalletState } from "./state";

const DASH = "—";

function LogoMark() {
  return (
    <svg className="logo-mark" viewBox="0 0 48 18" aria-hidden="true">
      <path d="M7 1h7L8 17H1z" />
      <path d="M18 1h7l-6 16h-7z" />
      <path d="M29 1h7l-6 16h-7z" />
      <path d="M40 1h7l-6 16h-7z" />
    </svg>
  );
}

function ExternalIcon() {
  return (
    <svg viewBox="0 0 24 24" aria-hidden="true">
      <path d="M14 4h6v6M20 4l-9 9" />
      <path d="M11 6H5a1 1 0 0 0-1 1v12a1 1 0 0 0 1 1h12a1 1 0 0 0 1-1v-6" />
    </svg>
  );
}

function ShieldIcon() {
  return (
    <svg viewBox="0 0 24 24" aria-hidden="true">
      <path d="M12 3 4.5 6v5.5c0 4.6 3 7.8 7.5 9.5 4.5-1.7 7.5-4.9 7.5-9.5V6z" />
      <path d="M12 8v5M12 16h.01" />
    </svg>
  );
}

function WarningIcon() {
  return (
    <svg viewBox="0 0 24 24" aria-hidden="true">
      <path d="M10.3 4.2 2.6 18a2 2 0 0 0 1.7 3h15.4a2 2 0 0 0 1.7-3L13.7 4.2a2 2 0 0 0-3.4 0Z" />
      <path d="M12 9v5M12 17.5h.01" />
    </svg>
  );
}

function Spinner() {
  return <span className="spinner" aria-hidden="true" />;
}

function walletMeta(wallet: WalletState) {
  switch (wallet.status) {
    case "connected":
      return { primary: "Robinhood Chain", secondary: shortAddress(wallet.account) };
    case "wrongChain":
      return { primary: `Wrong chain · ${wallet.chainId}`, secondary: `Expected ${wallet.expectedChainId}` };
    case "rpcUnavailable":
      return { primary: "Robinhood Chain", secondary: "RPC unavailable" };
    default:
      return { primary: "Robinhood Chain", secondary: "Unavailable / Disconnected" };
  }
}

export function Header(props: {
  wallet: WalletState;
  busy: boolean;
  onConnect: () => void;
  onSwitchChain: () => void;
}) {
  const meta = walletMeta(props.wallet);
  const wrongChain = props.wallet.status === "wrongChain";
  return (
    <header className="app-header">
      <div className="brand-lockup" aria-label="mETF">
        <span className="brand">mETF</span>
        <LogoMark />
      </div>
      <strong className="unaudited">UNAUDITED</strong>
      <div className={`wallet-meta wallet-${props.wallet.status}`}>
        <span className="status-dot" aria-hidden="true" />
        <span>
          <strong>{meta.primary}</strong>
          <small>{meta.secondary}</small>
        </span>
      </div>
      <button
        type="button"
        className="connect-button"
        onClick={wrongChain ? props.onSwitchChain : props.onConnect}
        disabled={props.busy || props.wallet.status === "connected"}
      >
        {props.busy ? <Spinner /> : null}
        {props.wallet.status === "connected" ? shortAddress(props.wallet.account) : wrongChain ? "Switch chain" : "Connect wallet"}
      </button>
    </header>
  );
}

function StatusValue({ children, tone, role }: { children: ReactNode; tone?: "ok" | "warn" | "bad"; role?: "cell" }) {
  return <span className={tone ? `status-value ${tone}` : "status-value"} role={role}>{children}</span>;
}

function amountForAction(action: TradeAction, value: bigint) {
  return `${formatTokenAmount(value, 18, 6)} ${action === "buy" ? "mETF" : "ETH"}`;
}

function quoteStatusLabel(state: QuoteState) {
  switch (state.status) {
    case "loading": return "Quoting…";
    case "fresh": return `Fresh · block ${state.selected.blockNumber}`;
    case "stale": return "Stale · refresh required";
    case "unavailable": return state.reason ?? "Unavailable";
    default: return "Enter an amount";
  }
}

function CostRows({ quote, action }: { quote: QuoteState; action: TradeAction }) {
  const costs = quote.status === "fresh" ? quote.selected.costs : null;
  const unit = action === "buy" ? "ETH" : "ETH";
  const formatCost = (value?: bigint) => (value === undefined ? DASH : `${formatTokenAmount(value, 18, 6)} ${unit}`);
  return (
    <div className="cost-box">
      <div><span>Project fee</span><StatusValue>{formatCost(costs?.projectFee)}</StatusValue></div>
      <div><span>Estimated LP fee</span><StatusValue>{formatCost(costs?.lpFee)}</StatusValue></div>
      <div><span>Estimated underlying fees</span><StatusValue>{formatCost(costs?.underlyingFees)}</StatusValue></div>
      <div><span>Estimated price impact</span><StatusValue>{formatCost(costs?.priceImpact)}</StatusValue></div>
      <div><span>Estimated gas</span><StatusValue>{formatCost(costs?.gas)}</StatusValue></div>
      <div className="cost-total"><strong>Estimated total cost</strong><StatusValue>{formatCost(costs?.total)}</StatusValue></div>
    </div>
  );
}

function RouteRows({
  quote,
  action,
  tokenDecimals,
  genesisState,
  degradedPoolExit,
  routeCapabilities,
}: {
  quote: QuoteState;
  action: TradeAction;
  tokenDecimals?: readonly number[];
  genesisState?: number | null;
  degradedPoolExit?: boolean;
  routeCapabilities?: { pool: boolean; zap: boolean };
}) {
  if (action === "redeemInKind") {
    const execution = quote.status === "fresh" && quote.selected.execution.kind === "redeemInKind" ? quote.selected.execution : null;
    return (
      <div className="in-kind-grid" aria-label="In-kind constituent output">
        {(["CASHCAT", "DIH", "ARROW", "MARIAN", "4663"] as const).map((symbol, index) => (
          <div key={symbol}>
            <span>{symbol}</span>
            <strong>Expected {execution ? formatTokenAmount(execution.expectedAmounts[index], tokenDecimals?.[index] ?? 18, 6) : DASH}</strong>
            <small>Minimum {execution ? formatTokenAmount(execution.minimumAmounts[index], tokenDecimals?.[index] ?? 18, 6) : DASH}</small>
          </div>
        ))}
      </div>
    );
  }
  const routeByName = (name: "pool" | "zap") =>
    "routes" in quote ? quote.routes.find((route) => route.route === name) : undefined;
  const zapRoute = routeByName("zap");
  const zapIn = action === "buy" && zapRoute?.execution.kind === "zapIn"
    ? zapRoute.execution
    : null;
  const refundDisclosure = zapIn
    ? zapIn.expectedTokenRefunds
      .map((amount, index) => amount === 0n ? null : `${BASKET_SYMBOLS[index]} ${formatTokenAmount(amount, tokenDecimals?.[index] ?? 18, 6)}`)
      .filter((value): value is string => value !== null)
      .join(" · ")
    : "";
  return (
    <div>
    <div className="route-table" role="table" aria-label="Complete route comparison">
      <div className="route-head" role="row"><span role="columnheader">Route</span><span role="columnheader">Expected output</span><span role="columnheader">Minimum output</span><span role="columnheader">Status</span></div>
      {(["pool", "zap"] as const).map((routeName) => {
        const route = routeByName(routeName);
        const selected = quote.status === "fresh" && quote.selected.route === routeName;
        const recoveryPoolUnavailable = genesisState === 7 && routeName === "pool" && !route;
        const degradedZapUnavailable = degradedPoolExit && routeName === "zap" && !route;
        const runtimeEnabled = routeCapabilities?.[routeName] ?? true;
        return (
          <div className={`route-row${selected ? " selected" : ""}`} role="row" key={routeName}>
            <span className="route-name" role="cell">
              <span className="route-radio" aria-hidden="true" />
              <span>{routeName === "pool" ? "Canonical v4 pool" : "Zap"}{recoveryPoolUnavailable
                ? <small>Launch pool not finalized</small>
                : degradedZapUnavailable
                  ? <small>System verification degraded</small>
                  : null}</span>
            </span>
            <span role="cell">{route ? amountForAction(action, route.expectedOutput) : DASH}</span>
            <span role="cell">{route ? amountForAction(action, route.minimumOutput) : DASH}</span>
            <StatusValue role="cell" tone={route?.complete && runtimeEnabled ? "ok" : undefined}>{route
              ? !runtimeEnabled
                ? "Runtime blocked"
                : selected
                  ? "Best net"
                  : "Available"
              : recoveryPoolUnavailable
                ? "Unavailable · launch pool not finalized"
                : degradedZapUnavailable
                  ? "Unavailable · degraded system verification"
                : "Unavailable"}</StatusValue>
          </div>
        );
      })}
    </div>
    {refundDisclosure ? <p className="quote-refund-note">Estimated unused constituent tokens returned by the Zap: {refundDisclosure}</p> : null}
    </div>
  );
}

export function TradePanel(props: {
  action: TradeAction;
  genesisState?: number | null;
  degradedPoolExit?: boolean;
  routeCapabilities?: { pool: boolean; zap: boolean };
  amount: string;
  quote: QuoteState;
  blocker: string | null;
  transactionStatus: string | null;
  tokenDecimals?: readonly number[];
  onAction: (action: TradeAction) => void;
  onAmount: (value: string) => void;
  onReview: () => void;
  onRefresh: () => void;
}) {
  const output = props.quote.status === "fresh" ? props.quote.selected : null;
  const labels = props.action === "buy"
    ? ["Expected mETF", "Minimum mETF"]
    : props.action === "sellToETH"
      ? ["Expected ETH", "Minimum ETH"]
      : ["Five proportional outputs", "Failed legs become claims"];
  const primaryOutput = props.action === "redeemInKind"
    ? (output ? "See constituent quantities" : DASH)
    : (output ? amountForAction(props.action, output.expectedOutput) : DASH);
  const minimumOutput = props.action === "redeemInKind"
    ? (output ? "Deferred only on a failed leg" : DASH)
    : (output ? amountForAction(props.action, output.minimumOutput) : DASH);
  return (
    <section className="trade-panel" aria-label="Trade mETF">
      <div className="trade-tabs" role="tablist" aria-label="Trade action">
        {([[
          "buy", "Buy"], ["sellToETH", "Sell to ETH"], ["redeemInKind", "Redeem in kind"]] as const).map(([value, label]) => (
          <button key={value} type="button" role="tab" aria-selected={props.action === value} onClick={() => props.onAction(value)}>{label}</button>
        ))}
      </div>
      <div className="trade-body">
        <label className="amount-label" htmlFor="trade-amount">{props.action === "buy" ? "You pay" : "You redeem"}</label>
        <div className="amount-control">
          <input
            id="trade-amount"
            value={props.amount}
            onChange={(event) => props.onAmount(event.target.value)}
            placeholder="Enter amount"
            inputMode="decimal"
            autoComplete="off"
            spellCheck={false}
          />
          <span className="asset-selector"><span className="eth-glyph" aria-hidden="true">◆</span>{props.action === "buy" ? "ETH" : "mETF"}</span>
        </div>
        <RouteRows
          quote={props.quote}
          action={props.action}
          tokenDecimals={props.tokenDecimals}
          genesisState={props.genesisState}
          degradedPoolExit={props.degradedPoolExit}
          routeCapabilities={props.routeCapabilities}
        />
        {props.degradedPoolExit ? (
          <p className="degraded-exit-warning"><strong>EXIT-ONLY DEGRADED MODE</strong> · Genesis/core verification is unavailable. Only the independently verified canonical-pool sell path remains enabled.</p>
        ) : null}
        <CostRows quote={props.quote} action={props.action} />
        <div className="output-box">
          <div><span>{labels[0]}</span><strong>{primaryOutput}</strong></div>
          <div><span>{labels[1]}</span><strong>{minimumOutput}</strong></div>
        </div>
        <button className="review-button" type="button" disabled={Boolean(props.blocker)} onClick={props.onReview}>
          {props.quote.status === "loading" ? <Spinner /> : null}
          {props.blocker ?? `Review ${props.action === "buy" ? "buy" : props.action === "sellToETH" ? "sale" : "in-kind redeem"}`}
        </button>
        <div className="quote-foot">
          <span>{quoteStatusLabel(props.quote)}</span>
          {props.quote.status === "stale" || props.quote.status === "unavailable" ? <button type="button" onClick={props.onRefresh}>Refresh</button> : null}
        </div>
        {props.transactionStatus ? <p className="transaction-status" role="status">{props.transactionStatus}</p> : null}
      </div>
    </section>
  );
}

export function PortfolioPanel(props: {
  wallet: WalletState;
  project: ProjectState | null;
  bundle: TradeQuoteBundle | null;
  stateError: string | null;
  claimBusyIndex?: number | null;
  claimStatus?: string | null;
  claimError?: string | null;
  onClaim?: (index: number, units: bigint) => void;
}) {
  const market = props.bundle?.market;
  const deferred = props.project && props.project.basket.every((token) => token.deferredUnits !== null)
    ? props.project.basket.reduce((sum, token) => sum + (token.deferredUnits ?? 0n), 0n)
    : null;
  const quarantine = props.project && props.project.basket.every((token) => token.quarantined !== null)
    ? props.project.basket.filter((token) => token.quarantined).map((token) => token.symbol).join(", ")
    : null;
  const exitFeeLabel = market
    ? market.executableEthExitIncludesProjectFee
      ? "Executable ETH exit (after project fee)"
      : "Executable ETH exit (before project fee)"
    : "Executable ETH exit";
  return (
    <section className="portfolio-panel" aria-labelledby="portfolio-title">
      <h2 id="portfolio-title">Portfolio &amp; NAV</h2>
      <div className="metric-row strong"><span>mETF balance</span><StatusValue>{props.project?.metfBalance !== null && props.project?.metfBalance !== undefined ? `${formatTokenAmount(props.project.metfBalance, 18, 6)} mETF` : props.wallet.status === "connected" ? DASH : "Not connected"}</StatusValue></div>
      <div className="metric-group">
        <div className="metric-row"><span>Indicative NAV</span><StatusValue>{market ? `${formatTokenAmount(market.indicativeNav, 18, 6)} ETH` : DASH}</StatusValue></div>
        <div className="metric-row"><span>{exitFeeLabel}</span><StatusValue>{market ? `${formatTokenAmount(market.executableEthExit, 18, 6)} ETH` : DASH}</StatusValue></div>
        <div className="metric-row"><span>Pool market price</span><StatusValue>{market && props.project?.genesis?.state !== 7 ? `${formatTokenAmount(market.poolMarketPrice, 18, 6)} ETH` : DASH}</StatusValue></div>
      </div>
      <div className="metric-row strong"><span>Premium / discount</span><StatusValue tone={market && market.premiumDiscountBps > 0 ? "warn" : undefined}>{market ? formatBps(market.premiumDiscountBps) : DASH}</StatusValue></div>
      <div className="exposure-head"><strong>Basket exposure</strong><span>Start 20% · drifted now</span></div>
      <div className="exposure-list">
        {(["CASHCAT", "DIH", "ARROW", "MARIAN", "4663"] as const).map((symbol, index) => {
          const item = market?.basket[index];
          const onchain = props.project?.basket[index];
          const amountPerMetf = onchain?.amountPerMetf !== null && onchain?.amountPerMetf !== undefined
            ? formatTokenAmount(onchain.amountPerMetf, onchain.decimals, 4)
            : DASH;
          const exposureValue = item
            ? `${formatWeightBps(item.currentWeightBps)} · ${amountPerMetf}`
            : onchain
              ? `${DASH} · ${amountPerMetf}`
              : DASH;
          return (
            <div className="exposure-row" key={symbol}>
              <span>{symbol}</span>
              <span className="exposure-track"><span style={{ width: `${item ? Math.max(item.currentWeightBps / 100, 1) : 0}%` }} /></span>
              <span>{exposureValue}{onchain?.balanceQueryable === false ? <small>accounting telemetry</small> : null}</span>
            </div>
          );
        })}
      </div>
      <div className="status-list">
        <div className="metric-row"><span>Deferred claims</span><StatusValue tone={deferred !== null && deferred > 0n ? "warn" : undefined}>{deferred === null ? "Unavailable" : `${formatTokenAmount(deferred, 18, 6)} units`}</StatusValue></div>
        <div className="metric-row"><span>Mint pause</span><StatusValue tone={props.project?.mintPaused === null || props.project?.mintPaused === undefined ? undefined : props.project.mintPaused ? "bad" : "ok"}>{props.project?.mintPaused === null || props.project?.mintPaused === undefined ? "Unavailable" : props.project.mintPaused ? "Paused" : "Open"}</StatusValue></div>
        <div className="metric-row"><span>Redeem pause</span><StatusValue tone={props.project?.redeemPaused === null || props.project?.redeemPaused === undefined ? undefined : props.project.redeemPaused ? "bad" : "ok"}>{props.project?.redeemPaused === null || props.project?.redeemPaused === undefined ? "Unavailable" : props.project.redeemPaused ? "Paused" : "Open"}</StatusValue></div>
        <div className="metric-row"><span>Quarantine</span><StatusValue tone={quarantine === null ? undefined : quarantine ? "warn" : "ok"}>{quarantine === null ? "Unavailable" : quarantine || "None"}</StatusValue></div>
      </div>
      <DeferredClaimsPanel
        project={props.project}
        busyIndex={props.claimBusyIndex ?? null}
        status={props.claimStatus ?? null}
        error={props.claimError ?? null}
        onClaim={props.onClaim ?? (() => undefined)}
      />
      {props.stateError ? <p className="inline-error">{props.stateError}</p> : null}
    </section>
  );
}

export function DeferredClaimsPanel(props: {
  project: ProjectState | null;
  busyIndex: number | null;
  status: string | null;
  error: string | null;
  onClaim: (index: number, units: bigint) => void;
}) {
  const [inputs, setInputs] = useState<Record<number, string>>({});
  const claims = props.project?.basket
    .map((token, index) => ({ token, index }))
    .filter(({ token }) => token.deferredUnits !== null && token.deferredUnits > 0n) ?? [];
  if (claims.length === 0) return null;
  return (
    <section className="deferred-claims" aria-labelledby="deferred-claims-title">
      <h3 id="deferred-claims-title">Deferred constituent claims</h3>
      <p>Select a unit amount. The app reads the current gross Vault-debit quote and applies a 3% minimum-net haircut before the wallet request.</p>
      {claims.map(({ token, index }) => {
        const value = inputs[index] ?? "";
        let units: bigint | null = null;
        try {
          units = /^\d*(?:\.\d{0,18})?$/.test(value) && value
            ? parseUnits(value, 18)
            : null;
        } catch {
          units = null;
        }
        const available = token.deferredUnits ?? 0n;
        const invalid = units === null || units <= 0n || units > available;
        return (
          <fieldset key={`${token.address}-${index}`} aria-label={`${token.symbol} deferred claim`}>
            <legend>{token.symbol} · {formatTokenAmount(available, 18, 6)} units available</legend>
            <label>
              <span>Units to claim</span>
              <input
                value={value}
                inputMode="decimal"
                autoComplete="off"
                spellCheck={false}
                onChange={(event) => {
                  if (/^\d*(?:\.\d{0,18})?$/.test(event.target.value)) {
                    setInputs((current) => ({ ...current, [index]: event.target.value }));
                  }
                }}
              />
            </label>
            <button
              type="button"
              disabled={invalid || props.busyIndex !== null || props.project?.capabilities.core.enabled !== true}
              onClick={() => {
                if (units !== null) props.onClaim(index, units);
              }}
            >
              {props.busyIndex === index ? <Spinner /> : null}
              Review {token.symbol} claim
            </button>
          </fieldset>
        );
      })}
      {props.status ? <p className="transaction-status" role="status">{props.status}</p> : null}
      {props.error ? <p className="inline-error" role="alert">{props.error}</p> : null}
    </section>
  );
}

export function genesisStepStatus(currentState: number, step: number): "active" | "passed" | "" {
  if (currentState === step) return "active";
  if (currentState === 6) return step === 0 || step === 1 ? "passed" : "";
  if (currentState === 7) return step >= 0 && step <= 4 ? "passed" : "";
  return step >= 0 && step < currentState ? "passed" : "";
}

export function GenesisRail({ project }: { project: ProjectState | null }) {
  const claims = project?.genesis.claims;
  const refundTokens = project && claims && project.genesis.state === 6
    ? claims.refundTokens.map((amount, index) => `${project.basket[index].symbol} ${amount === null ? "unavailable" : formatTokenAmount(amount, project.basket[index].decimals, 6)}`).join(" · ")
    : null;
  return (
    <section className="genesis-panel" aria-labelledby="genesis-title">
      <div className="genesis-heading">
        <h2 id="genesis-title">Genesis state</h2>
        <span>{project ? project.genesis.label : "State unavailable"}</span>
      </div>
      <div className="genesis-scroll">
        <ol className="genesis-rail">
          {GENESIS_LABELS.map((label, index) => (
            <li key={label} className={project?.genesis.state !== null && project?.genesis.state !== undefined ? genesisStepStatus(project.genesis.state, index) : ""}>
              <span aria-hidden="true" />
              <small>{label}</small>
            </li>
          ))}
        </ol>
      </div>
      <p className="genesis-fee-note">Genesis reserves 1% of participant ETH exactly once. It is earned only after Finalized; Refund or Recovery returns it pro rata, and Genesis basket execution adds no second Zap fee.</p>
      {project ? (
        <div className="genesis-facts">
          <span>Remaining <strong>{project.genesis.remainingSeconds === null ? DASH : formatDuration(project.genesis.remainingSeconds)}</strong></span>
          <span>Tranche nonce <strong>{project.genesis.trancheNonce === null ? DASH : project.genesis.trancheNonce.toString()}</strong></span>
          <span>Executed ETH <strong>{project.genesis.totalExecutedETH === null ? DASH : formatTokenAmount(project.genesis.totalExecutedETH, 18, 5)}</strong></span>
          <span>Your commitment <strong>{project.genesis.userCommittedETH === null ? DASH : `${formatTokenAmount(project.genesis.userCommittedETH, 18, 5)} ETH`}</strong></span>
          <span>Your mETF claim <strong>{project.genesis.metfClaimed === null ? "Unavailable" : project.genesis.metfClaimed ? "Claimed" : claims && claims.metf > 0n ? `${formatTokenAmount(claims.metf, 18, 6)} mETF` : "Not available"}</strong></span>
          {project.genesis.state === 6 && claims ? <span>Refund ETH <strong>{formatTokenAmount(claims.refundEth, 18, 6)} ETH</strong></span> : null}
          {refundTokens ? <span className="genesis-basket-claim">Refund basket <strong>{refundTokens}</strong></span> : null}
          {project.genesis.state === 7 && claims ? <span>Recovery fee <strong>{formatTokenAmount(claims.recoveryFee, 18, 6)} ETH</strong></span> : null}
        </div>
      ) : null}
    </section>
  );
}

function EvidenceLink({ href, children }: { href: string; children: ReactNode }) {
  return <a href={href} target="_blank" rel="noreferrer">{children}<ExternalIcon /></a>;
}

export function VerificationPanel(props: {
  receipt: DeploymentReceipt | null;
  receiptStatus: "loading" | "valid" | "invalid";
  receiptError: string | null;
  project: ProjectState | null;
}) {
  const capabilityNotices = props.project
    ? [...new Set([
        ...props.project.capabilities.inKind.blockers,
        ...props.project.capabilities.zap.blockers,
        ...props.project.capabilities.poolBuy.blockers,
        ...props.project.capabilities.poolSell.blockers,
        ...props.project.capabilities.warnings,
      ])]
    : [];
  return (
    <details className="verification-panel">
      <summary><span className="verify-title"><ShieldIcon />Verify contracts &amp; addresses</span><span className={`receipt-state ${props.receiptStatus}`}>{props.receiptStatus === "valid" ? "Receipt valid" : props.receiptStatus === "loading" ? "Checking…" : "Writes blocked"}</span></summary>
      <div className="verification-body">
        {!props.receipt ? (
          <p className="receipt-empty">No schema-valid deployment receipt is loaded. No address or fallback fixture is presented as live, and every transaction remains disabled.{props.receiptError ? ` ${props.receiptError}` : ""}</p>
        ) : (
          <>
            <div className="evidence-meta">
              <span>Chain <strong>{props.receipt.chainId}</strong></span>
              <span>Commit <strong>{props.receipt.gitCommit.slice(0, 12)}</strong></span>
              <span>Deploy block <strong>{props.receipt.deploymentBlock.number}</strong></span>
              <span>Runtime code <strong>{props.project ? `${props.project.codeStatus.verifiedCount}/13 verified` : "Awaiting wallet RPC"}</strong></span>
              <span>In-kind <strong>{props.project ? (props.project.capabilities.inKind.enabled ? "Enabled" : "Blocked") : "Awaiting verification"}</strong></span>
              <span>Zap <strong>{props.project ? (props.project.capabilities.zap.enabled ? "Enabled" : "Blocked") : "Awaiting verification"}</strong></span>
              <span>Pool buy <strong>{props.project ? (props.project.capabilities.poolBuy.enabled ? "Enabled" : "Blocked") : "Awaiting verification"}</strong></span>
              <span>Pool sell <strong>{props.project ? (props.project.capabilities.poolSell.enabled ? "Enabled" : "Blocked") : "Awaiting verification"}</strong></span>
            </div>
            <div className="address-columns">
              <div>
                <h3>Project contracts · 8</h3>
                {PROJECT_CONTRACT_KEYS.map((key) => {
                  const item = props.receipt!.contracts[key];
                  return <div className="address-row" key={key}><span>{key}</span><EvidenceLink href={item.sourceVerificationUrl}>{shortAddress(item.address)}</EvidenceLink></div>;
                })}
                <h3 className="infrastructure-heading">Infrastructure · 5</h3>
                {INFRASTRUCTURE_KEYS.map((key) => {
                  const item = props.receipt!.infrastructure[key];
                  return <div className="address-row" key={key}><span>{key}</span><EvidenceLink href={`${props.receipt!.explorerBaseUrl}/address/${item.address}`}>{shortAddress(item.address)}</EvidenceLink></div>;
                })}
              </div>
              <div>
                <h3>Basket tokens · 5</h3>
                {props.receipt.tokens.map((token) => <div className="address-row" key={token.symbol}><span>{token.symbol}</span><EvidenceLink href={`${props.receipt!.explorerBaseUrl}/address/${token.address}`}>{shortAddress(token.address)}</EvidenceLink></div>)}
              </div>
            </div>
            <div className="hash-row"><span>Route hash</span><code title={props.receipt.routeHash}>{shortHash(props.receipt.routeHash)}</code></div>
            <div className="hash-row"><span>Canonical pool key</span><code title={props.receipt.canonicalPoolKey.poolId}>{shortHash(props.receipt.canonicalPoolKey.poolId)}</code></div>
            {capabilityNotices.length ? <p className="capability-warnings">{capabilityNotices.join(" · ")}</p> : null}
          </>
        )}
      </div>
    </details>
  );
}

export function RiskBand() {
  return (
    <details className="risk-band">
      <summary><WarningIcon /><strong>UNAUDITED</strong><span>· Foreign-token, liquidity, sequencer and RPC risk</span><span>· No guaranteed price floor</span><span>· Project fees are developer revenue, not holder accrual.</span></summary>
      <div className="risk-expanded">
        <p>In-kind redeem guarantees quantity claims, not ETH value. Early sellers can receive better underlying execution; later exits meet pools already moved by earlier sales.</p>
        <p>Arbitrage redemptions can reflexively push both indicative NAV and pool price down.</p>
        <p>An untransferable constituent can create a deferred claim. An untradeable constituent can block the ETH Zap-out.</p>
        <p>Phase 0 never rebalances. A 10× winner can dominate the basket instead of being reset to 20%.</p>
        <p>The single-key Guardian, foreign-token contracts, sequencer, wallet RPC and missing external audit remain independent risks.</p>
      </div>
    </details>
  );
}

export function ConfirmationDialog(props: {
  action: TradeAction;
  quote: QuoteState;
  accepted: boolean;
  busy: boolean;
  transactionCount: number;
  error: string | null;
  onAccepted: (accepted: boolean) => void;
  onCancel: () => void;
  onConfirm: () => void;
}) {
  if (props.quote.status !== "fresh") return null;
  const selected = props.quote.selected;
  const inKind = selected.execution.kind === "redeemInKind";
  return (
    <div className="dialog-backdrop" role="presentation" onMouseDown={props.onCancel}>
      <section className="confirmation-dialog" role="dialog" aria-modal="true" aria-labelledby="confirmation-title" onMouseDown={(event) => event.stopPropagation()}>
        <div className="dialog-head"><div><strong className="unaudited">UNAUDITED</strong><h2 id="confirmation-title">Confirm {props.action === "buy" ? "mETF buy" : props.action === "sellToETH" ? "mETF sale" : "in-kind redeem"}</h2></div><button type="button" aria-label="Close confirmation" onClick={props.onCancel}>×</button></div>
        <dl className="confirmation-grid">
          <div><dt>Selected route</dt><dd>{selected.route === "pool" ? "Canonical v4 pool" : selected.route === "zap" ? "Five-leg Zap" : "BasketVault in kind"}</dd></div>
          <div><dt>Expected output</dt><dd>{inKind ? "Five proportional constituent quantities" : formatTokenAmount(selected.expectedOutput, 18, 6)}</dd></div>
          <div><dt>Contract minimum</dt><dd>{inKind ? "Per-leg minima shown in trade panel" : formatTokenAmount(selected.minimumOutput, 18, 6)}</dd></div>
          <div><dt>Project fee</dt><dd>{formatTokenAmount(selected.costs.projectFee, 18, 6)} ETH</dd></div>
          <div><dt>Estimated LP fee</dt><dd>{formatTokenAmount(selected.costs.lpFee, 18, 6)} ETH</dd></div>
          <div><dt>Estimated underlying fees</dt><dd>{formatTokenAmount(selected.costs.underlyingFees, 18, 6)} ETH</dd></div>
          <div><dt>Estimated price impact</dt><dd>{formatTokenAmount(selected.costs.priceImpact, 18, 6)} ETH</dd></div>
          <div><dt>Estimated gas</dt><dd>{formatTokenAmount(selected.costs.gas, 18, 6)} ETH</dd></div>
          <div><dt>Estimated total cost</dt><dd>{formatTokenAmount(selected.costs.total, 18, 6)} ETH</dd></div>
          <div><dt>Quote evidence</dt><dd>Block {selected.blockNumber.toString()} · {formatTimestamp(selected.quotedAtMs)}</dd></div>
          <div><dt>Wallet transactions</dt><dd>{props.transactionCount || 1}{props.transactionCount > 1 ? " (approvals first; execution requires a fresh review)" : ""}</dd></div>
          <div className="failure-row"><dt>Failure behavior</dt><dd>{selected.failureBehavior}</dd></div>
        </dl>
        <label className="accept-risk"><input type="checkbox" checked={props.accepted} onChange={(event) => props.onAccepted(event.target.checked)} /><span>I understand this code has no external audit and the quote is not guaranteed until execution.</span></label>
        {props.error ? <p className="inline-error">{props.error}</p> : null}
        <div className="dialog-actions"><button type="button" className="secondary-button" onClick={props.onCancel}>Cancel</button><button type="button" className="confirm-button" disabled={!props.accepted || props.busy} onClick={props.onConfirm}>{props.busy ? <Spinner /> : null}Confirm in wallet</button></div>
      </section>
    </div>
  );
}

export function DeferredClaimDialog(props: {
  review: {
    symbol: string;
    token: Address;
    decimals: number;
    units: bigint;
    grossQuote: bigint;
    minNetAmount: bigint;
    receiver: Address;
    target: Address;
    blockNumber: bigint;
  };
  accepted: boolean;
  busy: boolean;
  error: string | null;
  onAccepted: (accepted: boolean) => void;
  onCancel: () => void;
  onConfirm: () => void;
}) {
  const review = props.review;
  return (
    <div className="dialog-backdrop" role="presentation" onMouseDown={props.onCancel}>
      <section className="confirmation-dialog" role="dialog" aria-modal="true" aria-labelledby="deferred-confirmation-title" onMouseDown={(event) => event.stopPropagation()}>
        <div className="dialog-head">
          <div><strong className="unaudited">UNAUDITED</strong><h2 id="deferred-confirmation-title">Confirm {review.symbol} deferred claim</h2></div>
          <button type="button" aria-label="Close deferred claim confirmation" onClick={props.onCancel}>×</button>
        </div>
        <dl className="confirmation-grid">
          <div><dt>Claim units</dt><dd>{formatTokenAmount(review.units, 18, 6)}</dd></div>
          <div><dt>Constituent token</dt><dd><code title={review.token}>{review.symbol} · {shortAddress(review.token)}</code></dd></div>
          <div><dt>Current gross quote</dt><dd>{formatTokenAmount(review.grossQuote, review.decimals, 6)} {review.symbol}</dd></div>
          <div><dt>Minimum net received</dt><dd>{formatTokenAmount(review.minNetAmount, review.decimals, 6)} {review.symbol}</dd></div>
          <div><dt>Receiver</dt><dd><code title={review.receiver}>{shortAddress(review.receiver)}</code></dd></div>
          <div><dt>Target contract</dt><dd><code title={review.target}>BasketVault · {shortAddress(review.target)}</code></dd></div>
          <div><dt>Preview evidence</dt><dd>Block {review.blockNumber.toString()}</dd></div>
          <div className="failure-row"><dt>Failure behavior</dt><dd>The wallet request is blocked if runtime state, available units, gross quote or the 3% minimum-net haircut changes before confirmation.</dd></div>
        </dl>
        <label className="accept-risk"><input type="checkbox" checked={props.accepted} onChange={(event) => props.onAccepted(event.target.checked)} /><span>I understand this code has no external audit, the gross quote is not the exact received amount, and only the minimum net is enforced.</span></label>
        {props.error ? <p className="inline-error">{props.error}</p> : null}
        <div className="dialog-actions">
          <button type="button" className="secondary-button" onClick={props.onCancel}>Cancel</button>
          <button type="button" className="confirm-button" disabled={!props.accepted || props.busy} onClick={props.onConfirm}>{props.busy ? <Spinner /> : null}Confirm in wallet</button>
        </div>
      </section>
    </div>
  );
}
