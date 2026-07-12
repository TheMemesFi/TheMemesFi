import {randomUUID} from "node:crypto";
import {chmod, mkdir, open, readFile, rename, stat, unlink} from "node:fs/promises";
import {basename, dirname, join} from "node:path";

import {assertHex32, normalizeAddress} from "./hex.ts";
import type {Address, Hex32} from "./types.ts";

const UINT256_MAX = (1n << 256n) - 1n;

export type JournalTransactionKind = "purchase" | "approve" | "push-batch" | "reset-allowance";

export interface TransactionIntent {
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
  readonly maxFeePerGas?: bigint;
  readonly maxPriorityFeePerGas?: bigint;
  readonly quoteBlockHash?: Hex32;
  readonly deadline?: bigint;
  readonly batchId?: Hex32;
  readonly createdAt: string;
}

export interface TransactionReceiptRecord {
  readonly transactionHash: Hex32;
  readonly blockNumber: bigint;
  readonly blockHash: Hex32;
  readonly success: boolean;
  readonly gasUsed: bigint;
}

export type JournalTransaction =
  | {readonly status: "intent"; readonly intent: TransactionIntent}
  | {
    readonly status: "submitted";
    readonly intent: TransactionIntent;
    readonly txHash: Hex32;
    readonly rawTransaction: `0x${string}`;
    readonly broadcastAttempts: number;
  }
  | {
    readonly status: "finalized";
    readonly intent: TransactionIntent;
    readonly txHash: Hex32;
    readonly rawTransaction: `0x${string}`;
    readonly broadcastAttempts: number;
    readonly receipt: TransactionReceiptRecord;
  };

export interface CycleJournalState {
  readonly version: 1;
  readonly chainId: bigint;
  readonly cycleId: bigint;
  readonly transactions: readonly JournalTransaction[];
}

export interface CycleJournalStore {
  load(): Promise<CycleJournalState | null>;
  save(state: CycleJournalState): Promise<void>;
}

export type ChainRecoveryObservation =
  | {readonly status: "not-queried"}
  | {readonly status: "not-found"}
  | {readonly status: "pending"}
  | {readonly status: "finalized"; readonly receipt: TransactionReceiptRecord}
  | {readonly status: "canonical-block"; readonly blockHash: Hex32};

export interface RecoveryDecision {
  readonly action: "submit-after-revalidation" | "rebroadcast-exact" | "wait" | "persist-finalized" | "done" | "halt";
  readonly reason: string;
}

function assertUint256(value: bigint, label: string): void {
  if (value < 0n || value > UINT256_MAX) throw new Error(`${label} must be uint256`);
}

function parseDecimal(value: unknown, label: string): bigint {
  if (typeof value !== "string" || !/^(?:0|[1-9][0-9]*)$/.test(value)) {
    throw new Error(`${label} must be a canonical unsigned decimal string`);
  }
  const parsed = BigInt(value);
  assertUint256(parsed, label);
  return parsed;
}

function normalizeData(value: unknown, label: string): `0x${string}` {
  if (typeof value !== "string" || !/^0x(?:[0-9a-fA-F]{2})*$/.test(value)) {
    throw new Error(`${label} must be even-length hex calldata`);
  }
  return value.toLowerCase() as `0x${string}`;
}

function normalizeIntent(raw: TransactionIntent): TransactionIntent {
  if (!/^[a-zA-Z0-9][a-zA-Z0-9._:-]{0,127}$/.test(raw.id)) throw new Error("transaction intent id is invalid");
  if (!["purchase", "approve", "push-batch", "reset-allowance"].includes(raw.kind)) {
    throw new Error("transaction intent kind is invalid");
  }
  assertUint256(raw.chainId, "intent.chainId");
  if (raw.chainId === 0n) throw new Error("intent.chainId must be positive");
  assertUint256(raw.cycleId, "intent.cycleId");
  if (!Number.isSafeInteger(raw.sequence) || raw.sequence < 0) throw new Error("intent.sequence must be a nonnegative integer");
  assertUint256(raw.nonce, "intent.nonce");
  assertUint256(raw.value, "intent.value");
  assertUint256(raw.gasLimit, "intent.gasLimit");
  if (raw.gasLimit === 0n) throw new Error("intent.gasLimit must be positive");
  if (Number.isNaN(Date.parse(raw.createdAt))) throw new Error("intent.createdAt must be an ISO timestamp");
  if (raw.maxFeePerGas !== undefined) assertUint256(raw.maxFeePerGas, "intent.maxFeePerGas");
  if (raw.maxPriorityFeePerGas !== undefined) {
    assertUint256(raw.maxPriorityFeePerGas, "intent.maxPriorityFeePerGas");
    if (raw.maxFeePerGas === undefined || raw.maxPriorityFeePerGas > raw.maxFeePerGas) {
      throw new Error("intent maxPriorityFeePerGas requires and cannot exceed maxFeePerGas");
    }
  }
  if (raw.deadline !== undefined) assertUint256(raw.deadline, "intent.deadline");
  return Object.freeze({
    ...raw,
    from: normalizeAddress(raw.from, "intent.from"),
    to: normalizeAddress(raw.to, "intent.to"),
    data: normalizeData(raw.data, "intent.data"),
    ...(raw.quoteBlockHash === undefined ? {} : {quoteBlockHash: assertHex32(raw.quoteBlockHash, "intent.quoteBlockHash")}),
    ...(raw.batchId === undefined ? {} : {batchId: assertHex32(raw.batchId, "intent.batchId")}),
  });
}

function normalizeReceipt(raw: TransactionReceiptRecord): TransactionReceiptRecord {
  assertUint256(raw.blockNumber, "receipt.blockNumber");
  assertUint256(raw.gasUsed, "receipt.gasUsed");
  if (typeof raw.success !== "boolean") throw new Error("receipt.success must be boolean");
  return Object.freeze({
    transactionHash: assertHex32(raw.transactionHash, "receipt.transactionHash"),
    blockNumber: raw.blockNumber,
    blockHash: assertHex32(raw.blockHash, "receipt.blockHash"),
    success: raw.success,
    gasUsed: raw.gasUsed,
  });
}

function freezeTransaction(transaction: JournalTransaction): JournalTransaction {
  const intent = normalizeIntent(transaction.intent);
  if (transaction.status === "intent") return Object.freeze({status: "intent", intent});
  const txHash = assertHex32(transaction.txHash, "transaction hash");
  const rawTransaction = normalizeData(transaction.rawTransaction, "raw signed transaction");
  if (!Number.isSafeInteger(transaction.broadcastAttempts) || transaction.broadcastAttempts < 0) {
    throw new Error("broadcastAttempts must be a nonnegative integer");
  }
  if (transaction.status === "submitted") {
    return Object.freeze({status: "submitted", intent, txHash, rawTransaction, broadcastAttempts: transaction.broadcastAttempts});
  }
  const receipt = normalizeReceipt(transaction.receipt);
  if (receipt.transactionHash !== txHash) throw new Error("finalized receipt hash does not match submitted transaction hash");
  return Object.freeze({status: "finalized", intent, txHash, rawTransaction, broadcastAttempts: transaction.broadcastAttempts, receipt});
}

function freezeState(state: CycleJournalState): CycleJournalState {
  assertUint256(state.chainId, "journal.chainId");
  if (state.chainId === 0n) throw new Error("journal.chainId must be positive");
  assertUint256(state.cycleId, "journal.cycleId");
  if (state.cycleId === 0n) throw new Error("journal.cycleId must be greater than zero");
  const transactions = state.transactions.map(freezeTransaction);
  for (let index = 0; index < transactions.length; index += 1) {
    const current = transactions[index]!;
    if (current.intent.chainId !== state.chainId || current.intent.cycleId !== state.cycleId) {
      throw new Error("journal transaction domain does not match journal domain");
    }
    if (transactions.findIndex((entry) => entry.intent.id === current.intent.id) !== index) {
      throw new Error(`duplicate journal transaction id ${current.intent.id}`);
    }
  }
  return Object.freeze({...state, transactions: Object.freeze(transactions)});
}

export function createCycleJournal(chainId: bigint, cycleId: bigint): CycleJournalState {
  if (cycleId === 0n) throw new Error("cycleId must be greater than zero");
  return freezeState({version: 1, chainId, cycleId, transactions: []});
}

export function recordTransactionIntent(
  state: CycleJournalState,
  rawIntent: TransactionIntent,
): CycleJournalState {
  const intent = normalizeIntent(rawIntent);
  if (intent.chainId !== state.chainId || intent.cycleId !== state.cycleId) {
    throw new Error("transaction intent domain does not match journal domain");
  }
  if (state.transactions.some((entry) => entry.intent.id === intent.id)) {
    throw new Error(`transaction ${intent.id} already exists in journal`);
  }
  if (state.transactions.some((entry) => entry.status !== "finalized")) {
    throw new Error("journal already has an unresolved transaction");
  }
  if (state.transactions.some((entry) => entry.intent.nonce === intent.nonce)) {
    throw new Error(`nonce ${intent.nonce} already exists in journal`);
  }
  return freezeState({...state, transactions: [...state.transactions, {status: "intent", intent}]});
}

export function recordTransactionSubmitted(
  state: CycleJournalState,
  transactionId: string,
  rawTxHash: unknown,
  rawTransactionInput: unknown,
): CycleJournalState {
  const txHash = assertHex32(rawTxHash, "submitted transaction hash");
  const rawTransaction = normalizeData(rawTransactionInput, "raw signed transaction");
  if (rawTransaction === "0x") throw new Error("raw signed transaction cannot be empty");
  const index = state.transactions.findIndex((entry) => entry.intent.id === transactionId);
  if (index < 0) throw new Error(`transaction ${transactionId} does not exist`);
  const current = state.transactions[index]!;
  if (current.status !== "intent") throw new Error(`transaction ${transactionId} cannot be submitted from ${current.status}`);
  if (state.transactions.some((entry, candidate) => candidate !== index && entry.status !== "intent" && entry.txHash === txHash)) {
    throw new Error(`transaction hash ${txHash} already exists in journal`);
  }
  const transactions = [...state.transactions];
  transactions[index] = {status: "submitted", intent: current.intent, txHash, rawTransaction, broadcastAttempts: 0};
  return freezeState({...state, transactions});
}

export function recordExactBroadcastAttempt(state: CycleJournalState, transactionId: string): CycleJournalState {
  const index = state.transactions.findIndex((entry) => entry.intent.id === transactionId);
  if (index < 0) throw new Error(`transaction ${transactionId} does not exist`);
  const current = state.transactions[index]!;
  if (current.status !== "submitted") throw new Error("only a submitted prepared transaction can be broadcast");
  const transactions = [...state.transactions];
  transactions[index] = {...current, broadcastAttempts: current.broadcastAttempts + 1};
  return freezeState({...state, transactions});
}

export function recordFinalizedReceipt(
  state: CycleJournalState,
  transactionId: string,
  rawReceipt: TransactionReceiptRecord,
): CycleJournalState {
  const receipt = normalizeReceipt(rawReceipt);
  const index = state.transactions.findIndex((entry) => entry.intent.id === transactionId);
  if (index < 0) throw new Error(`transaction ${transactionId} does not exist`);
  const current = state.transactions[index]!;
  if (current.status !== "submitted") throw new Error(`transaction ${transactionId} must be submitted before finalization`);
  if (receipt.transactionHash !== current.txHash) throw new Error("receipt hash does not match submitted transaction hash");
  const transactions = [...state.transactions];
  transactions[index] = {
    status: "finalized",
    intent: current.intent,
    txHash: current.txHash,
    rawTransaction: current.rawTransaction,
    broadcastAttempts: current.broadcastAttempts,
    receipt,
  };
  return freezeState({...state, transactions});
}

export function determineRecovery(
  transaction: JournalTransaction,
  observation: ChainRecoveryObservation,
): RecoveryDecision {
  if (transaction.status === "intent") {
    return observation.status === "not-queried"
      ? {action: "submit-after-revalidation", reason: "intent was persisted before any prepared hash or broadcast"}
      : {action: "halt", reason: "an intent without a submitted hash must not be inferred from chain state"};
  }
  if (transaction.status === "submitted") {
    if (observation.status === "pending") return {action: "wait", reason: "submitted transaction is still pending"};
    if (observation.status === "not-found") {
      return {
        action: "rebroadcast-exact",
        reason: "submitted hash is not found; only the persisted identical raw transaction may be rebroadcast",
      };
    }
    if (observation.status === "finalized") {
      if (observation.receipt.transactionHash !== transaction.txHash) {
        return {action: "halt", reason: "queried receipt hash differs from the submitted hash"};
      }
      return {action: "persist-finalized", reason: "receipt must be canonicalized and persisted"};
    }
    return {action: "wait", reason: "submitted hash must be queried before any further action"};
  }
  if (observation.status !== "canonical-block") {
    return {action: "halt", reason: "finalized receipt requires a canonical block-hash check after restart"};
  }
  if (observation.blockHash !== transaction.receipt.blockHash) {
    return {action: "halt", reason: "finalized receipt reorg detected; automatic resubmission is forbidden"};
  }
  return {action: "done", reason: "finalized receipt remains canonical"};
}

interface PersistedIntent {
  readonly id: string;
  readonly kind: JournalTransactionKind;
  readonly chainId: string;
  readonly cycleId: string;
  readonly sequence: number;
  readonly from: string;
  readonly to: string;
  readonly nonce: string;
  readonly value: string;
  readonly data: string;
  readonly gasLimit: string;
  readonly maxFeePerGas?: string;
  readonly maxPriorityFeePerGas?: string;
  readonly quoteBlockHash?: string;
  readonly deadline?: string;
  readonly batchId?: string;
  readonly createdAt: string;
}

function serializeIntent(intent: TransactionIntent): PersistedIntent {
  return {
    id: intent.id,
    kind: intent.kind,
    chainId: intent.chainId.toString(),
    cycleId: intent.cycleId.toString(),
    sequence: intent.sequence,
    from: intent.from,
    to: intent.to,
    nonce: intent.nonce.toString(),
    value: intent.value.toString(),
    data: intent.data,
    gasLimit: intent.gasLimit.toString(),
    createdAt: intent.createdAt,
    ...(intent.maxFeePerGas === undefined ? {} : {maxFeePerGas: intent.maxFeePerGas.toString()}),
    ...(intent.maxPriorityFeePerGas === undefined ? {} : {maxPriorityFeePerGas: intent.maxPriorityFeePerGas.toString()}),
    ...(intent.quoteBlockHash === undefined ? {} : {quoteBlockHash: intent.quoteBlockHash}),
    ...(intent.deadline === undefined ? {} : {deadline: intent.deadline.toString()}),
    ...(intent.batchId === undefined ? {} : {batchId: intent.batchId}),
  };
}

function serializeReceipt(receipt: TransactionReceiptRecord) {
  return {
    ...receipt,
    blockNumber: receipt.blockNumber.toString(),
    gasUsed: receipt.gasUsed.toString(),
  };
}

function serialize(state: CycleJournalState): string {
  return `${JSON.stringify({
    version: 1,
    chainId: state.chainId.toString(),
    cycleId: state.cycleId.toString(),
    transactions: state.transactions.map((entry) => entry.status === "intent"
      ? {status: entry.status, intent: serializeIntent(entry.intent)}
      : entry.status === "submitted"
        ? {
          status: entry.status,
          intent: serializeIntent(entry.intent),
          txHash: entry.txHash,
          rawTransaction: entry.rawTransaction,
          broadcastAttempts: entry.broadcastAttempts,
        }
        : {
          status: entry.status,
          intent: serializeIntent(entry.intent),
          txHash: entry.txHash,
          rawTransaction: entry.rawTransaction,
          broadcastAttempts: entry.broadcastAttempts,
          receipt: serializeReceipt(entry.receipt),
        }),
  }, null, 2)}\n`;
}

function parseIntent(value: unknown, label: string): TransactionIntent {
  if (typeof value !== "object" || value === null) throw new Error(`${label} must be an object`);
  const raw = value as Partial<PersistedIntent>;
  if (typeof raw.id !== "string" || typeof raw.kind !== "string" || typeof raw.sequence !== "number" ||
      typeof raw.from !== "string" || typeof raw.to !== "string" || typeof raw.data !== "string" ||
      typeof raw.createdAt !== "string") throw new Error(`${label} is incomplete`);
  return normalizeIntent({
    id: raw.id,
    kind: raw.kind as JournalTransactionKind,
    chainId: parseDecimal(raw.chainId, `${label}.chainId`),
    cycleId: parseDecimal(raw.cycleId, `${label}.cycleId`),
    sequence: raw.sequence,
    from: raw.from as Address,
    to: raw.to as Address,
    nonce: parseDecimal(raw.nonce, `${label}.nonce`),
    value: parseDecimal(raw.value, `${label}.value`),
    data: raw.data as `0x${string}`,
    gasLimit: parseDecimal(raw.gasLimit, `${label}.gasLimit`),
    ...(raw.maxFeePerGas === undefined ? {} : {maxFeePerGas: parseDecimal(raw.maxFeePerGas, `${label}.maxFeePerGas`)}),
    ...(raw.maxPriorityFeePerGas === undefined ? {} : {
      maxPriorityFeePerGas: parseDecimal(raw.maxPriorityFeePerGas, `${label}.maxPriorityFeePerGas`),
    }),
    ...(raw.quoteBlockHash === undefined ? {} : {quoteBlockHash: assertHex32(raw.quoteBlockHash, `${label}.quoteBlockHash`)}),
    ...(raw.deadline === undefined ? {} : {deadline: parseDecimal(raw.deadline, `${label}.deadline`)}),
    ...(raw.batchId === undefined ? {} : {batchId: assertHex32(raw.batchId, `${label}.batchId`)}),
    createdAt: raw.createdAt,
  });
}

function parseReceipt(value: unknown, label: string): TransactionReceiptRecord {
  if (typeof value !== "object" || value === null) throw new Error(`${label} must be an object`);
  const raw = value as Record<string, unknown>;
  if (typeof raw.success !== "boolean") throw new Error(`${label}.success must be boolean`);
  return normalizeReceipt({
    transactionHash: assertHex32(raw.transactionHash, `${label}.transactionHash`),
    blockNumber: parseDecimal(raw.blockNumber, `${label}.blockNumber`),
    blockHash: assertHex32(raw.blockHash, `${label}.blockHash`),
    success: raw.success,
    gasUsed: parseDecimal(raw.gasUsed, `${label}.gasUsed`),
  });
}

function parse(value: unknown): CycleJournalState {
  if (typeof value !== "object" || value === null) throw new Error("cycle journal must be an object");
  const raw = value as Record<string, unknown>;
  if (raw.version !== 1) throw new Error("unsupported cycle journal version");
  if (!Array.isArray(raw.transactions)) throw new Error("cycle journal transactions must be an array");
  const transactions = raw.transactions.map((value, index): JournalTransaction => {
    if (typeof value !== "object" || value === null) throw new Error(`transactions[${index}] must be an object`);
    const entry = value as Record<string, unknown>;
    const intent = parseIntent(entry.intent, `transactions[${index}].intent`);
    if (entry.status === "intent") return {status: "intent", intent};
    const txHash = assertHex32(entry.txHash, `transactions[${index}].txHash`);
    const rawTransaction = normalizeData(entry.rawTransaction, `transactions[${index}].rawTransaction`);
    if (!Number.isSafeInteger(entry.broadcastAttempts) || (entry.broadcastAttempts as number) < 0) {
      throw new Error(`transactions[${index}].broadcastAttempts is invalid`);
    }
    const broadcastAttempts = entry.broadcastAttempts as number;
    if (entry.status === "submitted") return {status: "submitted", intent, txHash, rawTransaction, broadcastAttempts};
    if (entry.status === "finalized") {
      return {
        status: "finalized", intent, txHash, rawTransaction, broadcastAttempts,
        receipt: parseReceipt(entry.receipt, `transactions[${index}].receipt`),
      };
    }
    throw new Error(`transactions[${index}].status is invalid`);
  });
  return freezeState({
    version: 1,
    chainId: parseDecimal(raw.chainId, "journal.chainId"),
    cycleId: parseDecimal(raw.cycleId, "journal.cycleId"),
    transactions,
  });
}

export class AtomicCycleJournalStore implements CycleJournalStore {
  readonly #path: string;

  constructor(path: string) {
    if (path.trim() === "") throw new Error("journal path cannot be empty");
    this.#path = path;
  }

  async load(): Promise<CycleJournalState | null> {
    let body: string;
    try {
      const metadata = await stat(this.#path);
      if ((metadata.mode & 0o077) !== 0) throw new Error("cycle journal permissions must deny group and other access");
      body = await readFile(this.#path, "utf8");
    } catch (error) {
      if ((error as NodeJS.ErrnoException).code === "ENOENT") return null;
      throw error;
    }
    try {
      return parse(JSON.parse(body) as unknown);
    } catch (error) {
      if (error instanceof Error && error.message.includes("permissions")) throw error;
      throw new Error("cycle journal is invalid", {cause: error});
    }
  }

  async save(state: CycleJournalState): Promise<void> {
    const validated = freezeState(state);
    const directory = dirname(this.#path);
    await mkdir(directory, {recursive: true, mode: 0o700});
    await chmod(directory, 0o700);
    const temporary = join(directory, `.${basename(this.#path)}.${process.pid}.${randomUUID()}.tmp`);
    let created = false;
    try {
      const handle = await open(temporary, "wx", 0o600);
      created = true;
      try {
        await handle.writeFile(serialize(validated), "utf8");
        await handle.sync();
      } finally {
        await handle.close();
      }
      await rename(temporary, this.#path);
      created = false;
      await chmod(this.#path, 0o600);
      const directoryHandle = await open(directory, "r");
      try {
        await directoryHandle.sync();
      } finally {
        await directoryHandle.close();
      }
    } finally {
      if (created) await unlink(temporary).catch(() => undefined);
    }
  }
}

export class MemoryCycleJournalStore implements CycleJournalStore {
  #state: CycleJournalState | null = null;

  async load(): Promise<CycleJournalState | null> {
    return this.#state === null ? null : freezeState(this.#state);
  }

  async save(state: CycleJournalState): Promise<void> {
    this.#state = freezeState(state);
  }
}
