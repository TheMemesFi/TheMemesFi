import {join} from "node:path";

import {toFunctionSelector} from "viem";

import {encodeApprove, type DirectPayoutBatch, type DirectTokenBatchPlan} from "./batch-plan.ts";
import {
  AtomicCycleJournalStore,
  createCycleJournal,
  type CycleJournalState,
  type JournalTransaction,
  type TransactionIntent,
  type TransactionReceiptRecord,
} from "./cycle-journal.ts";
import {guardRoutesOnceAcrossProviders, guardStableRoutesAcrossProviders} from "./dual-route-guard.ts";
import {
  JournaledLiveExecutor,
  type ExecutionPolicy,
  type UnsignedTransactionPlan,
} from "./executor.ts";
import {
  closeCycleReservation,
  createFundingLedger,
  evaluateCycleGasGate,
  observeFundingBalance,
  reserveCycleFunding,
  type FundingLedgerState,
} from "./funding-ledger.ts";
import {HolderIndexer} from "./holder-indexer.ts";
import {JsonRpcChainReader} from "./json-rpc-reader.ts";
import type {GuardedLocalSigner} from "./local-signer.ts";
import {buildPurchasePlan, type UnsignedPurchaseRequest} from "./purchase-plan.ts";
import {
  AtomicRewardCycleStateStore,
  createRewardCycle,
  finalizeRewardPayout,
  nextCycleCarry,
  planRewardPayout,
  recordPurchaseFinalization,
  refreshPurchaseForExecution,
  type FinalizedPurchase,
  type RewardCycleState,
} from "./reward-runner.ts";
import {ViemRouteReader, type RouteQuoteBundle, type RouteReader} from "./route-guard.ts";
import {ROUTE_COUNT} from "./route-config.ts";
import {
  type RuntimeConfig,
} from "./runtime-config.ts";
import {
  AtomicRuntimeLedgerStore,
  mergeRuntimeRewardDust,
  rewardCarryForTokens,
  type RuntimeLedgerState,
} from "./runtime-ledger-store.ts";
import type {RewardBotRuntimeTasks} from "./service.ts";
import {reconcileAndFreezeHolderSnapshot} from "./snapshot.ts";
import {AtomicFileStateStore} from "./state-store.ts";
import type {Address, BlockRef, ChainReader, FrozenHolderSnapshot, Hex32, HolderStateStore} from "./types.ts";
import {
  ViemExecutionBackend,
  createRobinhoodPublicClient,
  requesterFromPublicClient,
  type RuntimeReadBackend,
} from "./viem-execution-backend.ts";

const UINT256_MAX = (1n << 256n) - 1n;
const PURCHASE_REQUEST_COUNT = 38;
const RECEIPT_POLL_MS = 3_000;
const MAX_RECEIPT_POLLS_PER_RUN = 1_200;

const APPROVE_SELECTOR = toFunctionSelector("approve(address,uint256)");
const WITHDRAW_SELECTOR = toFunctionSelector("withdraw(uint256)");
const V2_SWAP_SELECTOR = toFunctionSelector("swapExactTokensForTokens(uint256,uint256,address[],address,uint256)");
const V3_MULTICALL_SELECTOR = toFunctionSelector("multicall(uint256,bytes[])");
const V4_EXECUTE_SELECTOR = toFunctionSelector("execute(bytes,bytes[],uint256)");
const PUSH_BATCH_SELECTOR = toFunctionSelector("pushBatch(uint256,address,address[],uint256[])");

type Log = (message: string) => void;

interface RequiredIdentities {
  readonly operator: Address;
  readonly metfToken: Address;
  readonly metfCreationBlock: bigint;
  readonly batchPayout: Address;
  readonly batchPayoutCodeHash: Hex32;
  readonly snapshotExclusions: NonNullable<RuntimeConfig["snapshotExclusions"]>;
}

export interface DirectRewardRuntimeDependencies {
  readonly config: RuntimeConfig;
  readonly identities: RequiredIdentities;
  readonly primaryChain: ChainReader;
  readonly secondaryChain: ChainReader;
  readonly primaryRoutes: RouteReader;
  readonly secondaryRoutes: RouteReader;
  readonly primaryBackend: ViemExecutionBackend;
  readonly secondaryBackend: RuntimeConsensusBackend;
  readonly holderStore: HolderStateStore;
  readonly ledgerStore: AtomicRuntimeLedgerStore;
  readonly log?: Log;
  readonly sleep?: (milliseconds: number, signal: AbortSignal) => Promise<void>;
}

export interface RuntimeConsensusBackend extends RuntimeReadBackend {
  readBatchExecution(payoutContract: Address, batchId: Hex32): Promise<{
    readonly executed: boolean;
    readonly blockNumber: bigint;
    readonly blockHash: Hex32;
  }>;
}

function requiredIdentities(config: RuntimeConfig): RequiredIdentities {
  if (config.operator === null || config.metfToken === null || config.metfCreationBlock === null
    || config.batchPayout === null || config.batchPayoutCodeHash === null || config.snapshotExclusions === null) {
    throw new Error(
      "runtime requires verified mETF, creation block, operator, canonical pools and DirectBatchPayout identities",
    );
  }
  return Object.freeze({
    operator: config.operator,
    metfToken: config.metfToken,
    metfCreationBlock: config.metfCreationBlock,
    batchPayout: config.batchPayout,
    batchPayoutCodeHash: config.batchPayoutCodeHash,
    snapshotExclusions: config.snapshotExclusions,
  });
}

function abortableDelay(milliseconds: number, signal: AbortSignal): Promise<void> {
  if (signal.aborted || milliseconds <= 0) return Promise.resolve();
  return new Promise((resolve) => {
    const finish = (): void => {
      clearTimeout(timer);
      signal.removeEventListener("abort", finish);
      resolve();
    };
    const timer = setTimeout(finish, milliseconds);
    signal.addEventListener("abort", finish, {once: true});
  });
}

function sameCanonical(left: unknown, right: unknown): boolean {
  const encode = (value: unknown): string => JSON.stringify(
    value,
    (_key, child: unknown) => typeof child === "bigint" ? {$bigint: child.toString()} : child,
  );
  return encode(left) === encode(right);
}

function isSwap(request: UnsignedPurchaseRequest): boolean {
  return request.kind === "v2-swap-exact-tokens-for-tokens"
    || request.kind === "v3-exact-input-single"
    || request.kind === "v4-exact-input-single";
}

function asPurchaseBinding(request: UnsignedPurchaseRequest) {
  return Object.freeze({
    sequence: request.sequence,
    slot: request.slot,
    token: request.token,
    amountIn: request.amountIn,
    nonce: request.nonce,
    kind: request.kind,
    to: request.to,
    value: request.value,
    data: request.data,
    quoteBlockHash: request.quoteBlockHash,
    deadline: request.deadline,
  });
}

function intentPlan(intent: TransactionIntent): UnsignedTransactionPlan {
  if (intent.maxFeePerGas === undefined || intent.maxPriorityFeePerGas === undefined) {
    throw new Error("persisted live intent is missing EIP-1559 fee caps");
  }
  return Object.freeze({
    id: intent.id,
    kind: intent.kind,
    chainId: intent.chainId,
    cycleId: intent.cycleId,
    sequence: intent.sequence,
    from: intent.from,
    to: intent.to,
    nonce: intent.nonce,
    value: intent.value,
    data: intent.data,
    gasLimit: intent.gasLimit,
    maxFeePerGas: intent.maxFeePerGas,
    maxPriorityFeePerGas: intent.maxPriorityFeePerGas,
    ...(intent.quoteBlockHash === undefined ? {} : {quoteBlockHash: intent.quoteBlockHash}),
    ...(intent.deadline === undefined ? {} : {deadline: intent.deadline}),
    ...(intent.batchId === undefined ? {} : {batchId: intent.batchId}),
  });
}

function finalizedTransaction(journal: CycleJournalState, id: string): JournalTransaction & {status: "finalized"} {
  const transaction = journal.transactions.find((entry) => entry.intent.id === id);
  if (transaction === undefined || transaction.status !== "finalized") {
    throw new Error(`transaction ${id} lacks a finalized journal receipt`);
  }
  return transaction;
}

export class DirectRewardRuntimeTasks implements RewardBotRuntimeTasks {
  readonly #config: RuntimeConfig;
  readonly #identities: RequiredIdentities;
  readonly #primaryChain: ChainReader;
  readonly #secondaryChain: ChainReader;
  readonly #primaryRoutes: RouteReader;
  readonly #secondaryRoutes: RouteReader;
  readonly #primaryBackend: ViemExecutionBackend;
  readonly #secondaryBackend: RuntimeConsensusBackend;
  readonly #holderStore: HolderStateStore;
  readonly #holderIndexer: HolderIndexer;
  readonly #ledgerStore: AtomicRuntimeLedgerStore;
  readonly #log: Log;
  readonly #sleep: (milliseconds: number, signal: AbortSignal) => Promise<void>;

  constructor(dependencies: DirectRewardRuntimeDependencies) {
    this.#config = dependencies.config;
    this.#identities = dependencies.identities;
    this.#primaryChain = dependencies.primaryChain;
    this.#secondaryChain = dependencies.secondaryChain;
    this.#primaryRoutes = dependencies.primaryRoutes;
    this.#secondaryRoutes = dependencies.secondaryRoutes;
    this.#primaryBackend = dependencies.primaryBackend;
    this.#secondaryBackend = dependencies.secondaryBackend;
    this.#holderStore = dependencies.holderStore;
    this.#ledgerStore = dependencies.ledgerStore;
    this.#log = dependencies.log ?? (() => undefined);
    this.#sleep = dependencies.sleep ?? abortableDelay;
    this.#holderIndexer = new HolderIndexer({
      chainId: BigInt(this.#config.chainId),
      token: this.#identities.metfToken,
      creationBlock: this.#identities.metfCreationBlock,
      confirmationDepth: BigInt(this.#config.routeConfig.policy.finalityBlocks),
      maxBlockRange: 2_000n,
      maxLogRequestsPerSync: 32,
      maxLogsPerSync: 50_000,
    }, this.#primaryChain, this.#holderStore);
  }

  async scanFinalizedBlocks(signal: AbortSignal): Promise<void> {
    signal.throwIfAborted();
    const result = await this.#holderIndexer.syncOnce();
    if (result.state === null) return;
    const [secondaryBlock, secondarySupply] = await Promise.all([
      this.#secondaryChain.getBlock(result.state.cursor.number),
      this.#secondaryChain.getTotalSupply(result.state.token, result.state.cursor.number),
    ]);
    if (secondaryBlock === null || secondaryBlock.hash !== result.state.cursor.hash
      || secondarySupply !== result.state.trackedSupply) {
      throw new Error("secondary RPC disagrees with the persisted holder cursor or supply");
    }
    this.#log(`holder scan ${result.status} at finalized block ${result.state.cursor.number}`);
  }

  async runRewardCycle(signal: AbortSignal): Promise<void> {
    signal.throwIfAborted();
    let ledger = await this.#loadOrCreateLedger();
    ledger = await this.#recoverRuntimePointer(ledger);
    if (ledger.activeCycleId === null) {
      ledger = await this.#observeNewFunding(ledger);
      await this.#assertTrackedRewardDust(ledger);
      if (ledger.funding.availableWeth < this.#config.routeConfig.policy.minimumCycleWethWei) {
        this.#log("reward cycle waiting: confirmed WETH is below the minimum");
        return;
      }
      const planned = await this.#planNewCycle(ledger, signal);
      if (this.#config.mode === "dry-run") {
        this.#log(
          `dry-run plan ${planned.cycle.cycleId}: 10 buys, ${planned.cycle.gasGate.batchCount} payout batches; no signing`,
        );
        return;
      }
      await this.#cycleStore(planned.cycle.cycleId).save(planned.cycle);
      const reserved = reserveCycleFunding(ledger.funding, {
        cycleId: planned.cycle.cycleId,
        tokens: this.#config.routeConfig.routes.map((route) => route.token),
        minCycleWeth: this.#config.routeConfig.policy.minimumCycleWethWei,
        maxCycleWeth: this.#config.routeConfig.policy.maximumInputPerTokenWei * 10n,
        maxPerLegWeth: this.#config.routeConfig.policy.maximumInputPerTokenWei,
      });
      if (reserved.reservation.perLegInput !== planned.cycle.perLegInput) {
        throw new Error("persisted funding reservation differs from the preflight cycle plan");
      }
      ledger = Object.freeze({...ledger, activeCycleId: planned.cycle.cycleId, funding: reserved.state});
      await this.#ledgerStore.save(ledger);
    }

    if (this.#config.mode !== "live") return;
    const activeId = ledger.activeCycleId;
    if (activeId === null) throw new Error("live cycle lost its active cycle pointer");
    const cycleStore = this.#cycleStore(activeId);
    const stored = await cycleStore.load();
    if (stored === null) throw new Error(`active cycle ${activeId} has no persisted state`);
    let cycle = stored.state;
    ledger = await this.#reconcileFundingForCycle(ledger, cycle);

    if (cycle.status === "buying") {
      cycle = await this.#executePurchases(cycle, ledger, signal);
      ledger = (await this.#ledgerStore.load())?.state ?? ledger;
    }
    if (cycle.status === "purchased") {
      cycle = planRewardPayout(cycle);
      await cycleStore.save(cycle);
    }
    if (cycle.status === "payout-planned") {
      cycle = await this.#executePayouts(cycle, signal);
    }
    if (cycle.status === "complete") {
      const current = (await this.#ledgerStore.load())?.state ?? ledger;
      if (current.funding.reservations.length !== 0) {
        throw new Error("completed payout still has an open WETH reservation");
      }
      const completed: RuntimeLedgerState = Object.freeze({
        ...current,
        activeCycleId: null,
        lastCompletedCycleId: cycle.cycleId,
        rewardDust: mergeRuntimeRewardDust(current.rewardDust, nextCycleCarry(cycle)),
      });
      await this.#ledgerStore.save(completed);
      this.#log(`reward cycle ${cycle.cycleId} complete with ${cycle.payoutPlan?.totalBatchCount ?? 0} batches`);
    }
  }

  async #commonFinalizedBlock(): Promise<BlockRef> {
    const [primaryHead, secondaryHead] = await Promise.all([
      this.#primaryBackend.getHeadBlockNumber(),
      this.#secondaryBackend.getHeadBlockNumber(),
    ]);
    if (primaryHead !== secondaryHead) throw new Error("critical RPC providers have different chain heads");
    const depth = BigInt(this.#config.routeConfig.policy.finalityBlocks);
    if (primaryHead < depth) throw new Error("chain head is below finality depth");
    const number = primaryHead - depth;
    const [primary, secondary] = await Promise.all([
      this.#primaryBackend.getBlock(number),
      this.#secondaryBackend.getBlock(number),
    ]);
    if (primary === null || secondary === null || primary.hash !== secondary.hash) {
      throw new Error("critical RPC providers disagree on the finalized block");
    }
    return Object.freeze({number, hash: primary.hash});
  }

  async #loadOrCreateLedger(): Promise<RuntimeLedgerState> {
    const loaded = await this.#ledgerStore.load();
    if (loaded !== null) {
      const [primaryAnchor, secondaryAnchor] = await Promise.all([
        this.#primaryBackend.getBlock(loaded.state.funding.observation.blockNumber),
        this.#secondaryBackend.getBlock(loaded.state.funding.observation.blockNumber),
      ]);
      if (primaryAnchor === null || secondaryAnchor === null
        || primaryAnchor.hash !== loaded.state.funding.observation.blockHash
        || secondaryAnchor.hash !== loaded.state.funding.observation.blockHash) {
        throw new Error("persisted funding anchor is no longer canonical on both RPCs");
      }
      return loaded.state;
    }
    const block = await this.#commonFinalizedBlock();
    const [primaryBalance, secondaryBalance] = await Promise.all([
      this.#primaryBackend.getTokenBalance(this.#config.routeConfig.fundingToken, this.#identities.operator, block.number),
      this.#secondaryBackend.getTokenBalance(this.#config.routeConfig.fundingToken, this.#identities.operator, block.number),
    ]);
    if (primaryBalance !== secondaryBalance) throw new Error("RPC providers disagree on initial WETH funding balance");
    if (primaryBalance !== 0n) {
      throw new Error(
        "new runtime ledger requires a zero-WETH baseline; restore the audited state before handling existing funds",
      );
    }
    const funding = createFundingLedger({
      chainId: BigInt(this.#config.chainId),
      fundingToken: this.#config.routeConfig.fundingToken,
      operator: this.#identities.operator,
      baseline: {blockNumber: block.number, blockHash: block.hash, balance: primaryBalance},
      carriedIn: 0n,
    });
    const state: RuntimeLedgerState = Object.freeze({
      version: 1,
      activeCycleId: null,
      lastCompletedCycleId: null,
      rewardDust: Object.freeze([]),
      funding,
    });
    await this.#ledgerStore.save(state);
    return state;
  }

  async #observeNewFunding(ledger: RuntimeLedgerState): Promise<RuntimeLedgerState> {
    const block = await this.#commonFinalizedBlock();
    if (block.number <= ledger.funding.observation.blockNumber) return ledger;
    const [primaryBalance, secondaryBalance] = await Promise.all([
      this.#primaryBackend.getTokenBalance(this.#config.routeConfig.fundingToken, this.#identities.operator, block.number),
      this.#secondaryBackend.getTokenBalance(this.#config.routeConfig.fundingToken, this.#identities.operator, block.number),
    ]);
    if (primaryBalance !== secondaryBalance) throw new Error("RPC providers disagree on WETH funding balance");
    const next = Object.freeze({
      ...ledger,
      funding: observeFundingBalance(ledger.funding, {
        blockNumber: block.number,
        blockHash: block.hash,
        balance: primaryBalance,
      }),
    });
    await this.#ledgerStore.save(next);
    return next;
  }

  async #recoverRuntimePointer(ledger: RuntimeLedgerState): Promise<RuntimeLedgerState> {
    if (ledger.activeCycleId !== null) return ledger;
    const expected = (ledger.lastCompletedCycleId ?? 0n) + 1n;
    const orphan = await this.#cycleStore(expected).load();
    if (orphan === null) {
      if (ledger.funding.reservations.length !== 0) {
        throw new Error("funding reservation exists without an active or recoverable cycle");
      }
      return ledger;
    }
    if (orphan.state.status === "complete") {
      const recovered = Object.freeze({
        ...ledger,
        lastCompletedCycleId: expected,
        rewardDust: mergeRuntimeRewardDust(ledger.rewardDust, nextCycleCarry(orphan.state)),
      });
      await this.#ledgerStore.save(recovered);
      return recovered;
    }
    let funding = ledger.funding;
    if (funding.reservations.length === 0) {
      if (orphan.state.status === "buying") {
        const reserved = reserveCycleFunding(funding, {
          cycleId: expected,
          tokens: orphan.state.purchases.map((purchase) => purchase.token),
          minCycleWeth: this.#config.routeConfig.policy.minimumCycleWethWei,
          maxCycleWeth: orphan.state.totalPurchaseInput,
          maxPerLegWeth: orphan.state.perLegInput,
        });
        if (reserved.reservation.totalReserved !== orphan.state.totalPurchaseInput) {
          throw new Error("orphan cycle funding cannot be reconstructed exactly");
        }
        funding = reserved.state;
      } else if (funding.lastClosedCycleId !== expected) {
        throw new Error("orphan purchased cycle lacks a closed funding reservation");
      }
    } else if (funding.reservations[0]!.cycleId !== expected) {
      throw new Error("orphan cycle conflicts with the persisted funding reservation");
    }
    const recovered = Object.freeze({...ledger, activeCycleId: expected, funding});
    await this.#ledgerStore.save(recovered);
    return recovered;
  }

  async #planNewCycle(ledger: RuntimeLedgerState, signal: AbortSignal): Promise<{
    readonly cycle: RewardCycleState;
    readonly quotes: RouteQuoteBundle;
  }> {
    const holderState = await this.#holderStore.load();
    if (holderState === null || !holderState.snapshotReady) throw new Error("holder index is not ready for a finalized snapshot");
    const cycleId = (ledger.lastCompletedCycleId ?? 0n) + 1n;
    const [primarySnapshot, secondarySnapshot] = await Promise.all([
      reconcileAndFreezeHolderSnapshot(
        `cycle-${cycleId}`,
        holderState,
        this.#identities.snapshotExclusions,
        this.#primaryChain,
        8,
      ),
      reconcileAndFreezeHolderSnapshot(
        `cycle-${cycleId}`,
        holderState,
        this.#identities.snapshotExclusions,
        this.#secondaryChain,
        8,
      ),
    ]);
    if (!sameCanonical(primarySnapshot, secondarySnapshot)) {
      throw new Error("independent RPC snapshot reconciliations disagree");
    }
    const maximumCycle = this.#config.routeConfig.policy.maximumInputPerTokenWei * 10n;
    const cycleWeth = ledger.funding.availableWeth < maximumCycle ? ledger.funding.availableWeth : maximumCycle;
    const perLegInput = cycleWeth / 10n;
    const quotes = await guardStableRoutesAcrossProviders({
      config: this.#config.routeConfig,
      primary: this.#primaryRoutes,
      secondary: this.#secondaryRoutes,
      operator: this.#identities.operator,
      amountIn: perLegInput,
      sleep: (milliseconds) => this.#sleep(milliseconds, signal),
    });
    signal.throwIfAborted();
    await this.#assertBatchPayoutIdentity(quotes.quoteBlock.number);
    const [primaryGas, secondaryGas, primaryNative, secondaryNative] = await Promise.all([
      this.#primaryBackend.getSuggestedFees(),
      this.#secondaryBackend.getSuggestedFees(),
      this.#primaryBackend.getNativeBalance(this.#identities.operator, quotes.quoteBlock.number),
      this.#secondaryBackend.getNativeBalance(this.#identities.operator, quotes.quoteBlock.number),
    ]);
    if (primaryNative !== secondaryNative) throw new Error("RPC providers disagree on operator gas balance");
    const maxFeePerGas = primaryGas.maxFeePerGas > secondaryGas.maxFeePerGas
      ? primaryGas.maxFeePerGas
      : secondaryGas.maxFeePerGas;
    if (maxFeePerGas > this.#config.caps.maximumFeePerGasWei) throw new Error("suggested gas price exceeds runtime cap");
    const buyGasLimits = this.#config.routeConfig.routes.map((route) => {
      if (route.venue === "v2") {
        return BigInt(this.#config.routeConfig.policy.estimatedGasPerV2Buy)
          + 3n * BigInt(this.#config.routeConfig.policy.estimatedGasPerApproval);
      }
      if (route.venue === "v3") {
        return BigInt(this.#config.routeConfig.policy.estimatedGasPerV3Buy)
          + 3n * BigInt(this.#config.routeConfig.policy.estimatedGasPerApproval);
      }
      return BigInt(this.#config.routeConfig.policy.estimatedGasPerV4Buy)
        + BigInt(this.#config.routeConfig.policy.estimatedGasPerApproval);
    });
    const gasGate = evaluateCycleGasGate({
      cycleWeth: perLegInput * 10n,
      nativeGasBalance: primaryNative,
      nonzeroPayoutCounts: Array.from({length: ROUTE_COUNT}, () => primarySnapshot.holders.length),
      policy: {
        approvalGasLimit: BigInt(this.#config.routeConfig.policy.estimatedGasPerApproval),
        buyGasLimits,
        payoutBatchGasLimit: BigInt(this.#config.routeConfig.policy.estimatedGasPerPayoutBatch),
        maxFeePerGas,
        safetyBps: this.#config.routeConfig.policy.gasReserveMultiplierBps,
        maxCycleCostBps: this.#config.routeConfig.policy.maximumGasCostBpsOfCycle,
      },
    });
    if (!gasGate.passed) throw new Error(`cycle gas gate failed: ${gasGate.reasons.join("; ")}`);
    const baseNonce = await this.#primaryBackend.getPendingNonce(this.#identities.operator);
    const purchasePlan = buildPurchasePlan({
      config: this.#config.routeConfig,
      operator: this.#identities.operator,
      cycleWeth: perLegInput * 10n,
      baseNonce,
      currentHeadBlock: quotes.quoteBlock.number,
      currentTimestamp: quotes.quoteBlock.timestamp,
      quotes,
    });
    const carry = rewardCarryForTokens(
      ledger.rewardDust,
      this.#config.routeConfig.routes.map((route) => route.token),
    );
    const cycle = createRewardCycle({
      cycleId,
      snapshot: primarySnapshot,
      purchasePlan: {
        perLegInput: purchasePlan.perLegInput,
        requests: purchasePlan.requests.map(asPurchaseBinding),
      },
      payoutContract: this.#identities.batchPayout,
      operator: this.#identities.operator,
      carriedDust: carry,
      gasGate,
    });
    return Object.freeze({cycle, quotes});
  }

  async #assertTrackedRewardDust(ledger: RuntimeLedgerState): Promise<void> {
    if (ledger.rewardDust.length === 0) return;
    const block = await this.#commonFinalizedBlock();
    let nextIndex = 0;
    const workers = Array.from({length: Math.min(8, ledger.rewardDust.length)}, async () => {
      while (true) {
        const index = nextIndex;
        nextIndex += 1;
        const entry = ledger.rewardDust[index];
        if (entry === undefined) return;
        const [primary, secondary] = await Promise.all([
          this.#primaryBackend.getTokenBalance(entry.token, this.#identities.operator, block.number),
          this.#secondaryBackend.getTokenBalance(entry.token, this.#identities.operator, block.number),
        ]);
        if (primary !== secondary || primary !== entry.amount) {
          throw new Error(`tracked reward dust inventory drift for ${entry.token}`);
        }
      }
    });
    await Promise.all(workers);
  }

  async #assertBatchPayoutIdentity(blockNumber: bigint): Promise<void> {
    const [primary, secondary] = await Promise.all([
      this.#primaryBackend.getCodeHash(this.#identities.batchPayout, blockNumber),
      this.#secondaryBackend.getCodeHash(this.#identities.batchPayout, blockNumber),
    ]);
    if (primary !== this.#identities.batchPayoutCodeHash || secondary !== this.#identities.batchPayoutCodeHash) {
      throw new Error("DirectBatchPayout runtime codehash does not match the configured deployment evidence");
    }
  }

  async #executePurchases(
    initial: RewardCycleState,
    ledgerInput: RuntimeLedgerState,
    signal: AbortSignal,
  ): Promise<RewardCycleState> {
    let cycle = initial;
    let ledger = ledgerInput;
    const journalStore = this.#journalStore(cycle.cycleId);
    await this.#ensureJournal(journalStore, cycle.cycleId);
    const executor = this.#liveExecutor(cycle, journalStore);
    const baseNonce = cycle.purchases.reduce((minimum, purchase) => {
      const candidate = purchase.request.nonce - BigInt(purchase.request.sequence);
      return candidate < minimum ? candidate : minimum;
    }, UINT256_MAX);

    for (let sequence = 0; sequence < PURCHASE_REQUEST_COUNT; sequence += 1) {
      signal.throwIfAborted();
      const transactionId = `purchase-${sequence}`;
      let journal = (await journalStore.load())!;
      let transaction = journal.transactions.find((entry) => entry.intent.id === transactionId);
      let request: UnsignedPurchaseRequest | null = null;
      if (transaction === undefined) {
        const expectedNonce = baseNonce + BigInt(sequence);
        const pendingNonce = await this.#primaryBackend.getPendingNonce(this.#identities.operator);
        if (pendingNonce !== expectedNonce) {
          throw new Error(`operator nonce drift before purchase request ${sequence}`);
        }
        const quotes = await guardRoutesOnceAcrossProviders({
          config: this.#config.routeConfig,
          primary: this.#primaryRoutes,
          secondary: this.#secondaryRoutes,
          operator: this.#identities.operator,
          amountIn: cycle.perLegInput,
        });
        const plan = buildPurchasePlan({
          config: this.#config.routeConfig,
          operator: this.#identities.operator,
          cycleWeth: cycle.totalPurchaseInput,
          baseNonce,
          currentHeadBlock: quotes.quoteBlock.number,
          currentTimestamp: quotes.quoteBlock.timestamp,
          quotes,
        });
        request = plan.requests[sequence] ?? null;
        if (request === null || request.nonce !== expectedNonce) throw new Error("fresh purchase plan sequence is missing");
        await this.#assertWethAllowanceForRequest(request);
        if (isSwap(request)) {
          const purchase = cycle.purchases.find((entry) => entry.token === request!.token);
          if (purchase === undefined || purchase.status === "finalized") throw new Error("swap request does not match an open purchase");
          const [primaryBefore, secondaryBefore] = await Promise.all([
            this.#primaryBackend.getTokenBalance(request.token, this.#identities.operator),
            this.#secondaryBackend.getTokenBalance(request.token, this.#identities.operator),
          ]);
          if (primaryBefore !== secondaryBefore || primaryBefore !== purchase.carriedDust) {
            throw new Error(`unexplained pre-purchase reward inventory for ${request.token}`);
          }
          const unsigned = await this.#purchaseTransaction(cycle, request);
          const simulation = await this.#primaryBackend.simulate(unsigned);
          if (!simulation.success) throw new Error(`fresh purchase simulation failed: ${simulation.reason ?? "unknown"}`);
          cycle = refreshPurchaseForExecution(cycle, {
            request: asPurchaseBinding(request),
            refreshedAtBlock: quotes.quoteBlock.number,
            refreshedAtBlockHash: quotes.quoteBlock.hash,
            canonicalBlockHash: quotes.quoteBlock.hash,
            simulationSucceeded: true,
          });
          await this.#cycleStore(cycle.cycleId).save(cycle);
        }
        try {
          await this.#ensureFinalizedTransaction(
            executor,
            journalStore,
            await this.#purchaseTransaction(cycle, request),
            signal,
          );
        } catch (error) {
          await this.#resetUnexpectedWethAllowances(cycle, executor, journalStore, signal, error);
          throw error;
        }
        journal = (await journalStore.load())!;
        transaction = journal.transactions.find((entry) => entry.intent.id === transactionId);
      } else {
        try {
          await this.#ensureFinalizedTransaction(
            executor,
            journalStore,
            transaction.status === "intent" ? intentPlan(transaction.intent) : null,
            signal,
            transactionId,
          );
        } catch (error) {
          await this.#resetUnexpectedWethAllowances(cycle, executor, journalStore, signal, error);
          throw error;
        }
        journal = (await journalStore.load())!;
        transaction = journal.transactions.find((entry) => entry.intent.id === transactionId);
      }
      if (transaction === undefined || transaction.status !== "finalized") {
        throw new Error(`purchase request ${sequence} is not finalized after recovery`);
      }
      const swapPurchase = cycle.purchases.find((entry) => entry.request.sequence === sequence);
      if (swapPurchase !== undefined && swapPurchase.status !== "finalized") {
        if (swapPurchase.status !== "refreshed") throw new Error("finalized swap lacks its persisted fresh admission");
        const receipt = transaction.receipt;
        const [primaryHash, secondaryHash, primaryAfter, secondaryAfter] = await Promise.all([
          this.#primaryBackend.getCanonicalBlockHash(receipt.blockNumber),
          this.#secondaryBackend.getBlock(receipt.blockNumber).then((block) => block?.hash ?? null),
          this.#primaryBackend.getTokenBalance(swapPurchase.token, this.#identities.operator, receipt.blockNumber),
          this.#secondaryBackend.getTokenBalance(swapPurchase.token, this.#identities.operator, receipt.blockNumber),
        ]);
        if (primaryHash !== receipt.blockHash || secondaryHash !== receipt.blockHash || primaryAfter !== secondaryAfter) {
          throw new Error("purchase receipt or output balance lacks dual-RPC canonical agreement");
        }
        cycle = recordPurchaseFinalization(cycle, {
          token: swapPurchase.token,
          transactionHash: receipt.transactionHash,
          receiptBlockNumber: receipt.blockNumber,
          receiptBlockHash: receipt.blockHash,
          canonicalBlockHash: receipt.blockHash,
          receiptSuccess: receipt.success,
          balanceBefore: swapPurchase.carriedDust,
          balanceAfter: primaryAfter,
        });
        await this.#cycleStore(cycle.cycleId).save(cycle);
        ledger = await this.#reconcileFundingForCycle(ledger, cycle);
      }
    }
    if (cycle.status !== "purchased") throw new Error("all purchase requests completed without ten finalized token outputs");
    return cycle;
  }

  async #reconcileFundingForCycle(
    ledgerInput: RuntimeLedgerState,
    cycle: RewardCycleState,
  ): Promise<RuntimeLedgerState> {
    let ledger = ledgerInput;
    let reservation = ledger.funding.reservations.find((entry) => entry.cycleId === cycle.cycleId);
    if (reservation === undefined) {
      if (ledger.funding.lastClosedCycleId === cycle.cycleId) return ledger;
      if (cycle.status !== "buying") throw new Error("purchased cycle has neither an open nor closed funding reservation");
      const recovered = reserveCycleFunding(ledger.funding, {
        cycleId: cycle.cycleId,
        tokens: cycle.purchases.map((purchase) => purchase.token),
        minCycleWeth: cycle.totalPurchaseInput,
        maxCycleWeth: cycle.totalPurchaseInput,
        maxPerLegWeth: cycle.perLegInput,
      });
      ledger = Object.freeze({...ledger, funding: recovered.state});
      reservation = recovered.reservation;
    }
    const finalized = cycle.purchases
      .filter((purchase): purchase is FinalizedPurchase => purchase.status === "finalized")
      .sort((left, right) => left.receiptBlockNumber < right.receiptBlockNumber ? -1 : 1);
    for (const purchase of finalized) {
      reservation = ledger.funding.reservations.find((entry) => entry.cycleId === cycle.cycleId);
      if (reservation === undefined || reservation.confirmedTokens.includes(purchase.token)) continue;
      const [primaryBlock, secondaryBlock, primaryWeth, secondaryWeth] = await Promise.all([
        this.#primaryBackend.getBlock(purchase.receiptBlockNumber),
        this.#secondaryBackend.getBlock(purchase.receiptBlockNumber),
        this.#primaryBackend.getTokenBalance(
          this.#config.routeConfig.fundingToken,
          this.#identities.operator,
          purchase.receiptBlockNumber,
        ),
        this.#secondaryBackend.getTokenBalance(
          this.#config.routeConfig.fundingToken,
          this.#identities.operator,
          purchase.receiptBlockNumber,
        ),
      ]);
      if (primaryBlock === null || secondaryBlock === null || primaryBlock.hash !== purchase.receiptBlockHash
        || secondaryBlock.hash !== purchase.receiptBlockHash || primaryWeth !== secondaryWeth) {
        throw new Error("purchase WETH debit lacks dual-RPC canonical evidence");
      }
      ledger = Object.freeze({
        ...ledger,
        funding: observeFundingBalance(
          ledger.funding,
          {blockNumber: purchase.receiptBlockNumber, blockHash: purchase.receiptBlockHash, balance: primaryWeth},
          {kind: "purchase", cycleId: cycle.cycleId, token: purchase.token, amount: purchase.amountIn},
        ),
      });
    }
    reservation = ledger.funding.reservations.find((entry) => entry.cycleId === cycle.cycleId);
    if (reservation !== undefined && reservation.remainingReserved === 0n && reservation.confirmedTokens.length === ROUTE_COUNT) {
      ledger = Object.freeze({...ledger, funding: closeCycleReservation(ledger.funding, cycle.cycleId)});
    }
    await this.#ledgerStore.save(ledger);
    return ledger;
  }

  async #executePayouts(initial: RewardCycleState, signal: AbortSignal): Promise<RewardCycleState> {
    if (initial.payoutPlan === undefined) throw new Error("payout-planned cycle has no direct batch plan");
    const payoutPlan = initial.payoutPlan;
    let cycle = initial;
    const journalStore = this.#journalStore(cycle.cycleId);
    await this.#ensureJournal(journalStore, cycle.cycleId);
    const executor = this.#liveExecutor(cycle, journalStore);
    const baseNonce = cycle.purchases.reduce((minimum, purchase) => {
      const candidate = purchase.request.nonce - BigInt(purchase.request.sequence);
      return candidate < minimum ? candidate : minimum;
    }, UINT256_MAX);
    let sequence = PURCHASE_REQUEST_COUNT;
    for (const tokenPlan of payoutPlan.tokens) {
      signal.throwIfAborted();
      await this.#assertPayoutTokenIdentity(tokenPlan.token);
      await this.#assertExpectedPayoutInventory(cycle, tokenPlan, journalStore);
      const approvalId = `payout-approve-${tokenPlan.token.toLowerCase()}`;
      await this.#executePayoutCall(
        executor,
        journalStore,
        cycle.cycleId,
        approvalId,
        "approve",
        sequence,
        baseNonce + BigInt(sequence),
        tokenPlan.approvalCall.to,
        tokenPlan.approvalCall.data,
        undefined,
        signal,
      );
      sequence += 1;
      try {
        for (const batch of tokenPlan.batches) {
          await this.#assertPayoutTokenIdentity(tokenPlan.token);
          await this.#assertExpectedPayoutInventory(cycle, tokenPlan, journalStore);
          const id = `payout-push-${tokenPlan.token.toLowerCase()}-${batch.batchIndex}`;
          await this.#executePayoutCall(
            executor,
            journalStore,
            cycle.cycleId,
            id,
            "push-batch",
            sequence,
            baseNonce + BigInt(sequence),
            batch.pushCall.to,
            batch.pushCall.data,
            batch,
            signal,
          );
          sequence += 1;
        }
      } catch (error) {
        await this.#resetAllowanceAfterPayoutFailure(cycle, tokenPlan, executor, journalStore, signal, error);
        throw error;
      }
    }
    const block = await this.#commonFinalizedBlock();
    await this.#assertBatchPayoutIdentity(block.number);
    const observedBalances: {token: Address; balance: bigint}[] = [];
    const allowances: {token: Address; allowance: bigint}[] = [];
    const batches: {batchId: Hex32; executedOnchain: boolean; canonicalFinalizedJournalReceipt: boolean}[] = [];
    const journal = (await journalStore.load())!;
    for (const tokenPlan of payoutPlan.tokens) {
      const [primaryBalance, secondaryBalance, primaryAllowance, secondaryAllowance] = await Promise.all([
        this.#primaryBackend.getTokenBalance(tokenPlan.token, this.#identities.operator, block.number),
        this.#secondaryBackend.getTokenBalance(tokenPlan.token, this.#identities.operator, block.number),
        this.#primaryBackend.getAllowance(tokenPlan.token, this.#identities.operator, this.#identities.batchPayout, block.number),
        this.#secondaryBackend.getAllowance(tokenPlan.token, this.#identities.operator, this.#identities.batchPayout, block.number),
      ]);
      if (primaryBalance !== secondaryBalance || primaryAllowance !== secondaryAllowance) {
        throw new Error(`RPC providers disagree on final payout inventory for ${tokenPlan.token}`);
      }
      observedBalances.push({token: tokenPlan.token, balance: primaryBalance});
      allowances.push({token: tokenPlan.token, allowance: primaryAllowance});
      for (const batch of tokenPlan.batches) {
        const [replay, secondaryReplay] = await Promise.all([
          this.#primaryBackend.readBatchExecution(this.#identities.batchPayout, batch.batchId),
          this.#secondaryBackend.readBatchExecution(this.#identities.batchPayout, batch.batchId),
        ]);
        if (replay.executed !== secondaryReplay.executed || replay.blockNumber !== secondaryReplay.blockNumber
          || replay.blockHash !== secondaryReplay.blockHash) {
          throw new Error(`RPC providers disagree on executedBatch evidence for ${batch.batchId}`);
        }
        const id = `payout-push-${tokenPlan.token.toLowerCase()}-${batch.batchIndex}`;
        const transaction = finalizedTransaction(journal, id);
        const canonical = await this.#primaryBackend.getCanonicalBlockHash(transaction.receipt.blockNumber);
        batches.push({
          batchId: batch.batchId,
          executedOnchain: replay.executed,
          canonicalFinalizedJournalReceipt: canonical === transaction.receipt.blockHash,
        });
      }
    }
    cycle = finalizeRewardPayout(cycle, {observedBalances, allowances, batches});
    await this.#cycleStore(cycle.cycleId).save(cycle);
    return cycle;
  }

  async #assertExpectedPayoutInventory(
    cycle: RewardCycleState,
    tokenPlan: DirectTokenBatchPlan,
    journalStore: AtomicCycleJournalStore,
  ): Promise<void> {
    const journal = (await journalStore.load())!;
    let remaining = tokenPlan.dust;
    for (const batch of tokenPlan.batches) {
      const id = `payout-push-${tokenPlan.token.toLowerCase()}-${batch.batchIndex}`;
      const transaction = journal.transactions.find((entry) => entry.intent.id === id);
      if (transaction?.status !== "finalized") remaining += batch.totalAmount;
    }
    const approvalId = `payout-approve-${tokenPlan.token.toLowerCase()}`;
    const approval = journal.transactions.find((entry) => entry.intent.id === approvalId);
    const [primary, secondary, primaryAllowance, secondaryAllowance] = await Promise.all([
      this.#primaryBackend.getTokenBalance(tokenPlan.token, this.#identities.operator),
      this.#secondaryBackend.getTokenBalance(tokenPlan.token, this.#identities.operator),
      this.#primaryBackend.getAllowance(tokenPlan.token, this.#identities.operator, this.#identities.batchPayout),
      this.#secondaryBackend.getAllowance(tokenPlan.token, this.#identities.operator, this.#identities.batchPayout),
    ]);
    if (primary !== secondary || primary !== remaining) {
      throw new Error(`unexplained payout inventory movement for ${tokenPlan.token}`);
    }
    if (primaryAllowance !== secondaryAllowance) {
      throw new Error(`RPC providers disagree on payout allowance for ${tokenPlan.token}`);
    }
    if (approval?.status !== "submitted") {
      const expectedAllowance = approval?.status === "finalized" ? remaining - tokenPlan.dust : 0n;
      if (primaryAllowance !== expectedAllowance) {
        throw new Error(`unexpected payout allowance for ${tokenPlan.token}`);
      }
    }
    if (cycle.status !== "payout-planned") throw new Error("payout inventory check requires a frozen payout plan");
  }

  async #assertPayoutTokenIdentity(token: Address): Promise<void> {
    const route = this.#config.routeConfig.routes.find((candidate) => candidate.token === token);
    if (route === undefined) throw new Error(`payout token ${token} is outside the ten-token route set`);
    const block = await this.#commonFinalizedBlock();
    const [primaryToken, secondaryToken] = await Promise.all([
      this.#primaryBackend.getCodeHash(token, block.number),
      this.#secondaryBackend.getCodeHash(token, block.number),
    ]);
    if (primaryToken !== route.tokenCodeHash || secondaryToken !== route.tokenCodeHash) {
      throw new Error(`payout token codehash drift for ${token}`);
    }
    await this.#assertBatchPayoutIdentity(block.number);
  }

  async #resetUnexpectedWethAllowances(
    cycle: RewardCycleState,
    executor: JournaledLiveExecutor,
    journalStore: AtomicCycleJournalStore,
    signal: AbortSignal,
    originalError: unknown,
  ): Promise<void> {
    if (signal.aborted) return;
    const journal = (await journalStore.load())!;
    if (journal.transactions.some((entry) => entry.status !== "finalized")) return;
    for (const router of [
      this.#config.routeConfig.pinnedInfrastructure.v2Router.address,
      this.#config.routeConfig.pinnedInfrastructure.v3Router.address,
    ]) {
      const [primary, secondary] = await Promise.all([
        this.#primaryBackend.getAllowance(this.#config.routeConfig.fundingToken, this.#identities.operator, router),
        this.#secondaryBackend.getAllowance(this.#config.routeConfig.fundingToken, this.#identities.operator, router),
      ]);
      if (primary !== secondary) return;
      if (primary === 0n) continue;
      await this.#emergencyResetAllowance(
        cycle,
        executor,
        journalStore,
        this.#config.routeConfig.fundingToken,
        router,
        `emergency-weth-reset-${router.toLowerCase()}`,
        signal,
      ).catch((resetError: unknown) => {
        throw new Error(
          `purchase failed and WETH allowance reset also failed: ${String(originalError)}; ${String(resetError)}`,
        );
      });
    }
  }

  async #resetAllowanceAfterPayoutFailure(
    cycle: RewardCycleState,
    tokenPlan: DirectTokenBatchPlan,
    executor: JournaledLiveExecutor,
    journalStore: AtomicCycleJournalStore,
    signal: AbortSignal,
    originalError: unknown,
  ): Promise<void> {
    if (signal.aborted) return;
    const journal = (await journalStore.load())!;
    if (journal.transactions.some((entry) => entry.status !== "finalized")) return;
    const [primary, secondary] = await Promise.all([
      this.#primaryBackend.getAllowance(tokenPlan.token, this.#identities.operator, this.#identities.batchPayout),
      this.#secondaryBackend.getAllowance(tokenPlan.token, this.#identities.operator, this.#identities.batchPayout),
    ]);
    if (primary !== secondary || primary === 0n) return;
    await this.#emergencyResetAllowance(
      cycle,
      executor,
      journalStore,
      tokenPlan.token,
      this.#identities.batchPayout,
      `emergency-payout-reset-${tokenPlan.token.toLowerCase()}`,
      signal,
    ).catch((resetError: unknown) => {
      throw new Error(
        `payout failed and allowance reset also failed: ${String(originalError)}; ${String(resetError)}`,
      );
    });
  }

  async #emergencyResetAllowance(
    cycle: RewardCycleState,
    executor: JournaledLiveExecutor,
    journalStore: AtomicCycleJournalStore,
    token: Address,
    spender: Address,
    id: string,
    signal: AbortSignal,
  ): Promise<void> {
    const existing = (await journalStore.load())!.transactions.find((entry) => entry.intent.id === id);
    let plan: UnsignedTransactionPlan | null = null;
    if (existing === undefined) {
      const nonce = await this.#primaryBackend.getPendingNonce(this.#identities.operator);
      const fees = await this.#boundedFees();
      plan = Object.freeze({
        id,
        kind: "reset-allowance",
        chainId: BigInt(this.#config.chainId),
        cycleId: cycle.cycleId,
        sequence: 1_000_000,
        from: this.#identities.operator,
        to: token,
        nonce,
        value: 0n,
        data: encodeApprove(spender, 0n),
        gasLimit: BigInt(this.#config.routeConfig.policy.estimatedGasPerApproval),
        maxFeePerGas: fees.maxFeePerGas,
        maxPriorityFeePerGas: fees.maxPriorityFeePerGas,
      });
    } else if (existing.status === "intent") {
      plan = intentPlan(existing.intent);
    }
    await this.#ensureFinalizedTransaction(executor, journalStore, plan, signal, id);
    const [primary, secondary] = await Promise.all([
      this.#primaryBackend.getAllowance(token, this.#identities.operator, spender),
      this.#secondaryBackend.getAllowance(token, this.#identities.operator, spender),
    ]);
    if (primary !== 0n || secondary !== 0n) throw new Error("emergency allowance reset did not reach zero");
  }

  async #executePayoutCall(
    executor: JournaledLiveExecutor,
    journalStore: AtomicCycleJournalStore,
    cycleId: bigint,
    id: string,
    kind: "approve" | "push-batch",
    sequence: number,
    expectedNonce: bigint,
    to: Address,
    data: `0x${string}`,
    batch: DirectPayoutBatch | undefined,
    signal: AbortSignal,
  ): Promise<TransactionReceiptRecord> {
    const existing = (await journalStore.load())!.transactions.find((entry) => entry.intent.id === id);
    let plan: UnsignedTransactionPlan | null = null;
    if (existing === undefined) {
      const pendingNonce = await this.#primaryBackend.getPendingNonce(this.#identities.operator);
      if (pendingNonce !== expectedNonce) throw new Error(`operator nonce drift before ${id}`);
      const fees = await this.#boundedFees();
      plan = Object.freeze({
        id,
        kind,
        chainId: BigInt(this.#config.chainId),
        cycleId,
        sequence,
        from: this.#identities.operator,
        to,
        nonce: expectedNonce,
        value: 0n,
        data,
        gasLimit: BigInt(batch === undefined
          ? this.#config.routeConfig.policy.estimatedGasPerApproval
          : this.#config.routeConfig.policy.estimatedGasPerPayoutBatch),
        maxFeePerGas: fees.maxFeePerGas,
        maxPriorityFeePerGas: fees.maxPriorityFeePerGas,
        ...(batch === undefined ? {} : {batchId: batch.batchId, replay: batch.replay}),
      });
      if (plan.cycleId === 0n || (batch !== undefined && batch.replay.cycleId !== cycleId)) {
        throw new Error("payout transaction cycle ID is invalid");
      }
    } else if (existing.status === "intent") {
      plan = Object.freeze({
        ...intentPlan(existing.intent),
        ...(batch === undefined ? {} : {batchId: batch.batchId, replay: batch.replay}),
      });
    }
    return this.#ensureFinalizedTransaction(executor, journalStore, plan, signal, id);
  }

  async #purchaseTransaction(cycle: RewardCycleState, request: UnsignedPurchaseRequest): Promise<UnsignedTransactionPlan> {
    const fees = await this.#boundedFees();
    let gasLimit: bigint;
    if (request.kind === "v2-swap-exact-tokens-for-tokens") {
      gasLimit = BigInt(this.#config.routeConfig.policy.estimatedGasPerV2Buy);
    } else if (request.kind === "v3-exact-input-single") {
      gasLimit = BigInt(this.#config.routeConfig.policy.estimatedGasPerV3Buy);
    } else if (request.kind === "v4-exact-input-single") {
      gasLimit = BigInt(this.#config.routeConfig.policy.estimatedGasPerV4Buy);
    } else {
      gasLimit = BigInt(this.#config.routeConfig.policy.estimatedGasPerApproval);
    }
    return Object.freeze({
      id: `purchase-${request.sequence}`,
      kind: request.kind === "reset-weth-allowance" || request.kind === "approve-weth-exact" ? "approve" : "purchase",
      chainId: BigInt(this.#config.chainId),
      cycleId: cycle.cycleId,
      sequence: request.sequence,
      from: this.#identities.operator,
      to: request.to,
      nonce: request.nonce,
      value: request.value,
      data: request.data,
      gasLimit,
      maxFeePerGas: fees.maxFeePerGas,
      maxPriorityFeePerGas: fees.maxPriorityFeePerGas,
      ...(isSwap(request) ? {quoteBlockHash: request.quoteBlockHash, deadline: request.deadline} : {}),
    });
  }

  async #assertWethAllowanceForRequest(request: UnsignedPurchaseRequest): Promise<void> {
    if (request.venue === "v4") return;
    const router = request.venue === "v2"
      ? this.#config.routeConfig.pinnedInfrastructure.v2Router.address
      : this.#config.routeConfig.pinnedInfrastructure.v3Router.address;
    const [primary, secondary] = await Promise.all([
      this.#primaryBackend.getAllowance(this.#config.routeConfig.fundingToken, this.#identities.operator, router),
      this.#secondaryBackend.getAllowance(this.#config.routeConfig.fundingToken, this.#identities.operator, router),
    ]);
    if (primary !== secondary) throw new Error("RPC providers disagree on WETH router allowance");
    if (request.kind === "approve-weth-exact" && primary !== 0n) {
      throw new Error("WETH approval requires the prior zero-reset to be finalized");
    }
    if (isSwap(request) && primary !== request.amountIn) {
      throw new Error("WETH swap allowance differs from the exact admitted input");
    }
    if (request.kind === "reset-weth-allowance" && request.sequence % 4 === 3 && primary !== 0n) {
      throw new Error("post-swap WETH allowance was not consumed exactly");
    }
  }

  async #boundedFees(): Promise<{maxFeePerGas: bigint; maxPriorityFeePerGas: bigint}> {
    const [primary, secondary] = await Promise.all([
      this.#primaryBackend.getSuggestedFees(),
      this.#secondaryBackend.getSuggestedFees(),
    ]);
    const maxFeePerGas = primary.maxFeePerGas > secondary.maxFeePerGas ? primary.maxFeePerGas : secondary.maxFeePerGas;
    const maxPriorityFeePerGas = primary.maxPriorityFeePerGas > secondary.maxPriorityFeePerGas
      ? primary.maxPriorityFeePerGas
      : secondary.maxPriorityFeePerGas;
    if (maxFeePerGas <= 0n || maxFeePerGas > this.#config.caps.maximumFeePerGasWei
      || maxPriorityFeePerGas > this.#config.caps.maximumPriorityFeePerGasWei
      || maxPriorityFeePerGas > maxFeePerGas) {
      throw new Error("current EIP-1559 fee suggestion exceeds runtime caps");
    }
    return Object.freeze({maxFeePerGas, maxPriorityFeePerGas});
  }

  async #ensureFinalizedTransaction(
    executor: JournaledLiveExecutor,
    store: AtomicCycleJournalStore,
    newPlan: UnsignedTransactionPlan | null,
    signal: AbortSignal,
    explicitId?: string,
  ): Promise<TransactionReceiptRecord> {
    const id = explicitId ?? newPlan?.id;
    if (id === undefined) throw new Error("transaction recovery requires an ID or a new plan");
    let journal = (await store.load())!;
    let transaction = journal.transactions.find((entry) => entry.intent.id === id);
    if (transaction === undefined) {
      if (newPlan === null) throw new Error(`transaction ${id} has no persisted intent or new plan`);
      await executor.submitNew(newPlan);
    } else if (transaction.status === "intent") {
      await executor.resumePersistedIntent(newPlan ?? intentPlan(transaction.intent));
    }
    for (let poll = 0; poll < MAX_RECEIPT_POLLS_PER_RUN; poll += 1) {
      signal.throwIfAborted();
      const decision = await executor.recover(id);
      if (decision.action === "halt") throw new Error(`transaction ${id} halted: ${decision.reason}`);
      if (decision.action === "done") {
        journal = (await store.load())!;
        transaction = journal.transactions.find((entry) => entry.intent.id === id);
        if (transaction?.status !== "finalized") {
          throw new Error(`transaction ${id} completed without a persisted finalized receipt`);
        }
        return transaction.receipt;
      }
      await this.#sleep(RECEIPT_POLL_MS, signal);
    }
    throw new Error(`transaction ${id} did not finalize within the bounded polling window`);
  }

  #executionPolicy(): ExecutionPolicy {
    const allowed = new Map<Address, Set<`0x${string}`>>();
    const add = (target: Address, selector: `0x${string}`): void => {
      const selectors = allowed.get(target) ?? new Set<`0x${string}`>();
      selectors.add(selector);
      allowed.set(target, selectors);
    };
    add(this.#config.routeConfig.fundingToken, APPROVE_SELECTOR);
    add(this.#config.routeConfig.fundingToken, WITHDRAW_SELECTOR);
    add(this.#config.routeConfig.pinnedInfrastructure.v2Router.address, V2_SWAP_SELECTOR);
    add(this.#config.routeConfig.pinnedInfrastructure.v3Router.address, V3_MULTICALL_SELECTOR);
    add(this.#config.routeConfig.pinnedInfrastructure.v4UniversalRouter.address, V4_EXECUTE_SELECTOR);
    for (const route of this.#config.routeConfig.routes) add(route.token, APPROVE_SELECTOR);
    add(this.#identities.batchPayout, PUSH_BATCH_SELECTOR);
    return Object.freeze({
      chainId: BigInt(this.#config.chainId),
      sender: this.#identities.operator,
      maxGasLimit: this.#config.caps.maximumGas,
      maxNativeValue: this.#config.caps.maximumNativeValueWei,
      maxFeePerGas: this.#config.caps.maximumFeePerGasWei,
      maxPriorityFeePerGas: this.#config.caps.maximumPriorityFeePerGasWei,
      maxExactBroadcastAttempts: 3,
      allowedCalls: Object.freeze([...allowed.entries()].map(([target, selectors]) => Object.freeze({
        target,
        selectors: Object.freeze([...selectors]),
      }))),
    });
  }

  #liveExecutor(cycle: RewardCycleState, store: AtomicCycleJournalStore): JournaledLiveExecutor {
    if (cycle.operator !== this.#identities.operator || cycle.payoutContract !== this.#identities.batchPayout) {
      throw new Error("cycle identity differs from the live runtime");
    }
    return new JournaledLiveExecutor(this.#primaryBackend, this.#executionPolicy(), store);
  }

  async #ensureJournal(store: AtomicCycleJournalStore, cycleId: bigint): Promise<void> {
    if (await store.load() === null) await store.save(createCycleJournal(BigInt(this.#config.chainId), cycleId));
  }

  #cycleStore(cycleId: bigint): AtomicRewardCycleStateStore {
    if (cycleId <= 0n || cycleId > UINT256_MAX) throw new Error("cycleId is outside uint256");
    return new AtomicRewardCycleStateStore(join(this.#config.stateDirectory, "cycles", cycleId.toString(), "state.json"));
  }

  #journalStore(cycleId: bigint): AtomicCycleJournalStore {
    return new AtomicCycleJournalStore(join(this.#config.stateDirectory, "cycles", cycleId.toString(), "journal.json"));
  }
}

export async function createProductionRuntimeTasks(
  config: RuntimeConfig,
  signer: GuardedLocalSigner | null,
  log: Log = () => undefined,
): Promise<RewardBotRuntimeTasks> {
  const identities = requiredIdentities(config);
  if (config.mode === "live" && signer === null) throw new Error("live composition requires the guarded local signer");
  const primaryClient = createRobinhoodPublicClient(config.primaryRpcUrl);
  const secondaryUrl = config.secondaryRpcUrl ?? config.primaryRpcUrl;
  const secondaryClient = createRobinhoodPublicClient(secondaryUrl);
  const primaryBackend = new ViemExecutionBackend({
    rpc: requesterFromPublicClient(primaryClient),
    config,
    signer,
  });
  const secondaryBackend = new ViemExecutionBackend({
    rpc: requesterFromPublicClient(secondaryClient),
    config,
    signer: null,
  });
  const holderStore = new AtomicFileStateStore(join(config.stateDirectory, "holders.json"));
  const ledgerStore = new AtomicRuntimeLedgerStore(join(config.stateDirectory, "runtime-ledger.json"));
  return new DirectRewardRuntimeTasks({
    config,
    identities,
    primaryChain: new JsonRpcChainReader(config.primaryRpcUrl),
    secondaryChain: new JsonRpcChainReader(secondaryUrl),
    primaryRoutes: new ViemRouteReader(primaryClient),
    secondaryRoutes: new ViemRouteReader(secondaryClient),
    primaryBackend,
    secondaryBackend,
    holderStore,
    ledgerStore,
    log,
  });
}
