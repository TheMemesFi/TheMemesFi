import {normalizeAddress} from "./hex.ts";
import {keccak256} from "viem";
import type {BatchReplayCheck} from "./batch-plan.ts";
import {
  determineRecovery,
  recordExactBroadcastAttempt,
  recordFinalizedReceipt,
  recordTransactionIntent,
  recordTransactionSubmitted,
} from "./cycle-journal.ts";
import type {
  ChainRecoveryObservation,
  CycleJournalState,
  CycleJournalStore,
  JournalTransactionKind,
  RecoveryDecision,
  TransactionIntent,
  TransactionReceiptRecord,
} from "./cycle-journal.ts";
import type {Address, Hex32} from "./types.ts";

export interface UnsignedTransactionPlan {
  readonly id: string;
  readonly kind: JournalTransactionKind;
  readonly chainId: bigint;
  readonly cycleId: bigint;
  readonly sequence: number;
  readonly from: Address;
  readonly to: Address;
  readonly nonce: bigint;
  readonly value: bigint;
  readonly data: `0x${string}`;
  readonly gasLimit: bigint;
  readonly maxFeePerGas: bigint;
  readonly maxPriorityFeePerGas: bigint;
  readonly quoteBlockHash?: Hex32;
  readonly deadline?: bigint;
  readonly batchId?: Hex32;
  readonly replay?: BatchReplayCheck;
}

export interface TransactionSimulation {
  readonly success: boolean;
  readonly gasUsed: bigint;
  readonly returnData?: `0x${string}`;
  readonly reason?: string;
}

export interface PreparedTransaction {
  readonly transactionHash: Hex32;
  readonly rawTransaction: `0x${string}`;
}

export interface SimulationBackend {
  simulate(plan: UnsignedTransactionPlan): Promise<TransactionSimulation>;
  isBatchExecuted?(check: BatchReplayCheck): Promise<boolean>;
}

export interface LiveExecutionBackend extends SimulationBackend {
  getPendingNonce(account: Address): Promise<bigint>;
  /** Signing/preparation is supplied by the operations runtime; this package loads no secret. */
  prepareTransaction(plan: UnsignedTransactionPlan): Promise<PreparedTransaction>;
  broadcastRawTransaction(rawTransaction: `0x${string}`): Promise<Hex32>;
  getTransactionObservation(transactionHash: Hex32): Promise<ChainRecoveryObservation>;
  getCanonicalBlockHash(blockNumber: bigint): Promise<Hex32 | null>;
  getCurrentTimestamp(): Promise<bigint>;
  readBatchExecution?(payoutContract: Address, batchId: Hex32): Promise<{
    readonly executed: boolean;
    readonly blockNumber: bigint;
    readonly blockHash: Hex32;
  }>;
}

export interface ExecutionPolicy {
  readonly chainId: bigint;
  readonly sender: Address;
  readonly maxGasLimit: bigint;
  readonly maxNativeValue: bigint;
  readonly maxFeePerGas: bigint;
  readonly maxPriorityFeePerGas: bigint;
  readonly maxExactBroadcastAttempts: number;
  readonly allowedCalls: readonly {
    readonly target: Address;
    readonly selectors: readonly `0x${string}`[];
  }[];
}

function validatePolicyPlan(policy: ExecutionPolicy, plan: UnsignedTransactionPlan): void {
  if (plan.chainId !== policy.chainId) throw new Error("transaction chain does not match execution policy");
  if (normalizeAddress(plan.from, "plan.from") !== normalizeAddress(policy.sender, "policy.sender")) {
    throw new Error("transaction sender does not match execution policy");
  }
  if (plan.value < 0n || plan.value > policy.maxNativeValue) throw new Error("transaction native value exceeds policy cap");
  if (plan.gasLimit <= 0n || plan.gasLimit > policy.maxGasLimit) throw new Error("transaction gas limit exceeds policy cap");
  if (plan.maxFeePerGas <= 0n || plan.maxFeePerGas > policy.maxFeePerGas) throw new Error("maxFeePerGas exceeds policy cap");
  if (plan.maxPriorityFeePerGas < 0n || plan.maxPriorityFeePerGas > policy.maxPriorityFeePerGas ||
      plan.maxPriorityFeePerGas > plan.maxFeePerGas) throw new Error("maxPriorityFeePerGas exceeds policy or transaction cap");
  if (!Number.isSafeInteger(policy.maxExactBroadcastAttempts) || policy.maxExactBroadcastAttempts < 1 ||
      policy.maxExactBroadcastAttempts > 5) throw new Error("maxExactBroadcastAttempts must be between 1 and 5");
  if (!/^0x(?:[0-9a-fA-F]{2}){4,}$/.test(plan.data)) throw new Error("transaction calldata must contain a selector");
  const target = normalizeAddress(plan.to, "plan.to");
  const selector = plan.data.slice(0, 10).toLowerCase();
  const admission = policy.allowedCalls.find((entry) => normalizeAddress(entry.target) === target);
  if (admission === undefined || !admission.selectors.some((entry) => entry.toLowerCase() === selector)) {
    throw new Error(`transaction target/selector ${target}/${selector} is not admitted`);
  }
  if (plan.replay !== undefined) {
    if (normalizeAddress(plan.replay.payoutContract) !== target) throw new Error("replay check payout target differs from call target");
    if (normalizeAddress(plan.replay.sender) !== normalizeAddress(plan.from)) throw new Error("replay check sender differs from call sender");
    if (plan.replay.cycleId !== plan.cycleId) throw new Error("replay check cycle differs from call cycle");
  }
}

async function preflight(
  backend: SimulationBackend,
  policy: ExecutionPolicy,
  plan: UnsignedTransactionPlan,
): Promise<TransactionSimulation> {
  validatePolicyPlan(policy, plan);
  if (plan.replay !== undefined) {
    if (backend.isBatchExecuted === undefined) throw new Error("batch replay lookup is required for pushBatch");
    if (await backend.isBatchExecuted(plan.replay)) throw new Error("planned payout batch is already executed onchain");
  }
  const simulation = await backend.simulate(plan);
  if (!simulation.success) throw new Error(`transaction simulation failed${simulation.reason === undefined ? "" : `: ${simulation.reason}`}`);
  if (simulation.gasUsed < 0n || simulation.gasUsed > plan.gasLimit || simulation.gasUsed > policy.maxGasLimit) {
    throw new Error("simulated gas exceeds transaction or policy cap");
  }
  return Object.freeze({...simulation});
}

export class DryRunExecutor {
  readonly #backend: SimulationBackend;
  readonly #policy: ExecutionPolicy;

  constructor(backend: SimulationBackend, policy: ExecutionPolicy) {
    this.#backend = backend;
    this.#policy = policy;
  }

  async execute(plan: UnsignedTransactionPlan): Promise<{
    readonly mode: "dry-run";
    readonly plan: UnsignedTransactionPlan;
    readonly simulation: TransactionSimulation;
  }> {
    const simulation = await preflight(this.#backend, this.#policy, plan);
    return Object.freeze({mode: "dry-run", plan, simulation});
  }
}

function intentFromPlan(plan: UnsignedTransactionPlan, createdAt: string): TransactionIntent {
  return {
    id: plan.id,
    kind: plan.kind,
    chainId: plan.chainId,
    cycleId: plan.cycleId,
    sequence: plan.sequence,
    from: plan.from,
    to: plan.to,
    nonce: plan.nonce,
    value: plan.value,
    data: plan.data,
    gasLimit: plan.gasLimit,
    maxFeePerGas: plan.maxFeePerGas,
    maxPriorityFeePerGas: plan.maxPriorityFeePerGas,
    ...(plan.quoteBlockHash === undefined ? {} : {quoteBlockHash: plan.quoteBlockHash}),
    ...(plan.deadline === undefined ? {} : {deadline: plan.deadline}),
    ...(plan.batchId === undefined ? {} : {batchId: plan.batchId}),
    createdAt,
  };
}

function requireJournal(state: CycleJournalState | null, plan: UnsignedTransactionPlan): CycleJournalState {
  if (state === null) throw new Error("cycle journal must be created before live execution");
  if (state.chainId !== plan.chainId || state.cycleId !== plan.cycleId) throw new Error("transaction plan does not match cycle journal domain");
  return state;
}

export class JournaledLiveExecutor {
  readonly #backend: LiveExecutionBackend;
  readonly #policy: ExecutionPolicy;
  readonly #store: CycleJournalStore;
  readonly #clock: () => string;

  constructor(
    backend: LiveExecutionBackend,
    policy: ExecutionPolicy,
    store: CycleJournalStore,
    clock: () => string = () => new Date().toISOString(),
  ) {
    this.#backend = backend;
    this.#policy = policy;
    this.#store = store;
    this.#clock = clock;
  }

  async submitNew(plan: UnsignedTransactionPlan): Promise<Hex32> {
    const state = requireJournal(await this.#store.load(), plan);
    if (state.transactions.some((entry) => entry.intent.id === plan.id)) {
      throw new Error(`transaction ${plan.id} already exists; use recovery instead of blind resubmission`);
    }
    return this.#preparePersistAndBroadcast(state, plan, false);
  }

  async resumePersistedIntent(plan: UnsignedTransactionPlan): Promise<Hex32> {
    const state = requireJournal(await this.#store.load(), plan);
    const transaction = state.transactions.find((entry) => entry.intent.id === plan.id);
    if (transaction === undefined || transaction.status !== "intent") {
      throw new Error("only a persisted intent without a submitted hash can be resumed");
    }
    const expected = intentFromPlan(plan, transaction.intent.createdAt);
    if (JSON.stringify(expected, (_key, value: unknown) => typeof value === "bigint" ? value.toString() : value) !==
        JSON.stringify(transaction.intent, (_key, value: unknown) => typeof value === "bigint" ? value.toString() : value)) {
      throw new Error("persisted intent differs from the proposed recovery plan");
    }
    return this.#preparePersistAndBroadcast(state, plan, true);
  }

  async #preparePersistAndBroadcast(
    state: CycleJournalState,
    plan: UnsignedTransactionPlan,
    intentAlreadyPersisted: boolean,
  ): Promise<Hex32> {
    const pendingNonce = await this.#backend.getPendingNonce(this.#policy.sender);
    if (pendingNonce !== plan.nonce) throw new Error(`pending nonce drift: expected ${plan.nonce}, received ${pendingNonce}`);
    await preflight(this.#backend, this.#policy, plan);
    let journal = state;
    if (!intentAlreadyPersisted) {
      journal = recordTransactionIntent(journal, intentFromPlan(plan, this.#clock()));
      await this.#store.save(journal);
    }

    // Preparation may sign in the external operations runtime, but cannot broadcast.
    const prepared = await this.#backend.prepareTransaction(plan);
    if (keccak256(prepared.rawTransaction) !== prepared.transactionHash) {
      throw new Error("prepared raw transaction keccak does not match its declared transaction hash");
    }
    journal = recordTransactionSubmitted(journal, plan.id, prepared.transactionHash, prepared.rawTransaction);
    // Exact signed bytes and hash are durable before the only permitted broadcast call.
    await this.#store.save(journal);
    journal = recordExactBroadcastAttempt(journal, plan.id);
    await this.#store.save(journal);
    const broadcastHash = await this.#backend.broadcastRawTransaction(prepared.rawTransaction);
    if (broadcastHash !== prepared.transactionHash) throw new Error("broadcast hash differs from persisted prepared transaction hash");
    return prepared.transactionHash;
  }

  async recover(transactionId: string): Promise<RecoveryDecision> {
    const state = await this.#store.load();
    if (state === null) throw new Error("cycle journal does not exist");
    const transaction = state.transactions.find((entry) => entry.intent.id === transactionId);
    if (transaction === undefined) throw new Error(`transaction ${transactionId} does not exist`);
    if (transaction.status === "intent") return determineRecovery(transaction, {status: "not-queried"});
    if (transaction.status === "submitted") {
      const observation = await this.#backend.getTransactionObservation(transaction.txHash);
      const decision = determineRecovery(transaction, observation);
      if (decision.action === "rebroadcast-exact") {
        const nonce = await this.#backend.getPendingNonce(transaction.intent.from);
        if (nonce !== transaction.intent.nonce) {
          return {action: "halt", reason: "nonce changed while prepared transaction hash is missing"};
        }
        if (transaction.intent.deadline !== undefined && await this.#backend.getCurrentTimestamp() >= transaction.intent.deadline) {
          return {action: "halt", reason: "persisted exact transaction is past its deadline"};
        }
        if (transaction.broadcastAttempts >= this.#policy.maxExactBroadcastAttempts) {
          return {action: "halt", reason: "bounded exact rebroadcast attempts are exhausted"};
        }
        if (transaction.intent.kind === "push-batch") {
          if (transaction.intent.batchId === undefined || this.#backend.readBatchExecution === undefined) {
            return {action: "halt", reason: "missing pushBatch hash requires its persisted batchId and replay lookup"};
          }
          const replay = await this.#backend.readBatchExecution(transaction.intent.to, transaction.intent.batchId);
          const canonical = await this.#backend.getCanonicalBlockHash(replay.blockNumber);
          if (canonical === null || canonical !== replay.blockHash) {
            return {action: "halt", reason: "batch replay lookup block is not canonical"};
          }
          if (replay.executed) {
            return {action: "done", reason: "persisted batchId is executed at a canonical finalized state"};
          }
        }
        const next = recordExactBroadcastAttempt(state, transactionId);
        await this.#store.save(next);
        const hash = await this.#backend.broadcastRawTransaction(transaction.rawTransaction);
        if (hash !== transaction.txHash) return {action: "halt", reason: "exact raw rebroadcast returned a different hash"};
        return {action: "wait", reason: "identical persisted raw transaction rebroadcast; wait for its receipt"};
      }
      if (decision.action !== "persist-finalized" || observation.status !== "finalized") return decision;
      const canonicalHash = await this.#backend.getCanonicalBlockHash(observation.receipt.blockNumber);
      if (canonicalHash === null || canonicalHash !== observation.receipt.blockHash) {
        return {action: "halt", reason: "receipt block is not canonical; possible reorg"};
      }
      const next = recordFinalizedReceipt(state, transactionId, observation.receipt);
      await this.#store.save(next);
      return observation.receipt.success
        ? {action: "done", reason: "canonical finalized receipt persisted"}
        : {action: "halt", reason: "canonical transaction receipt reverted"};
    }
    const canonicalHash = await this.#backend.getCanonicalBlockHash(transaction.receipt.blockNumber);
    if (canonicalHash === null) return {action: "halt", reason: "finalized receipt block is unavailable"};
    return determineRecovery(transaction, {status: "canonical-block", blockHash: canonicalHash});
  }
}

export function receiptObservation(receipt: TransactionReceiptRecord): ChainRecoveryObservation {
  return {status: "finalized", receipt};
}
