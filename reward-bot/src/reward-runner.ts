import {createHash, randomUUID} from "node:crypto";
import {chmod, mkdir, open, readFile, rename, stat, unlink} from "node:fs/promises";
import {basename, dirname, join} from "node:path";

import {buildDirectBatchPlan} from "./batch-plan.ts";
import type {DirectBatchPlan} from "./batch-plan.ts";
import {assertCycleGasGate} from "./funding-ledger.ts";
import type {CycleGasGate} from "./funding-ledger.ts";
import {assertHex32, compareAddress, normalizeAddress, ZERO_ADDRESS} from "./hex.ts";
import {allocateActualOutputs} from "./snapshot.ts";
import type {Address, FrozenHolderSnapshot, Hex32, RewardOutput} from "./types.ts";

const UINT256_MAX = (1n << 256n) - 1n;

export interface PurchaseRequestBinding {
  readonly sequence: number;
  readonly slot: number;
  readonly token: string;
  readonly amountIn: bigint;
  readonly nonce: bigint;
  readonly kind: string;
  readonly to: string;
  readonly value: bigint;
  readonly data: `0x${string}`;
  readonly quoteBlockHash: Hex32;
  readonly deadline: bigint;
}

export interface BoundPurchasePlan {
  readonly perLegInput: bigint;
  readonly requests: readonly PurchaseRequestBinding[];
}

export interface PendingPurchase {
  readonly status: "pending";
  readonly slot: number;
  readonly token: Address;
  readonly amountIn: bigint;
  readonly carriedDust: bigint;
  readonly request: PurchaseRequestBinding;
}

export interface RefreshedPurchase {
  readonly status: "refreshed";
  readonly slot: number;
  readonly token: Address;
  readonly amountIn: bigint;
  readonly carriedDust: bigint;
  readonly request: PurchaseRequestBinding;
  readonly refreshedAtBlock: bigint;
  readonly refreshedAtBlockHash: Hex32;
}

export interface FinalizedPurchase {
  readonly status: "finalized";
  readonly slot: number;
  readonly token: Address;
  readonly amountIn: bigint;
  readonly carriedDust: bigint;
  readonly request: PurchaseRequestBinding;
  readonly transactionHash: Hex32;
  readonly receiptBlockNumber: bigint;
  readonly receiptBlockHash: Hex32;
  readonly balanceBefore: bigint;
  readonly balanceAfter: bigint;
  readonly actualOutput: bigint;
  readonly payoutInventory: bigint;
}

export type CyclePurchase = PendingPurchase | RefreshedPurchase | FinalizedPurchase;
export type RewardCycleStatus = "buying" | "purchased" | "payout-planned" | "complete";

export interface RewardCarry {
  readonly token: Address;
  readonly amount: bigint;
}

export interface PayoutCompletionEvidence {
  readonly observedBalances: readonly {readonly token: string; readonly balance: bigint}[];
  readonly allowances: readonly {readonly token: string; readonly allowance: bigint}[];
  readonly batches: readonly {
    readonly batchId: Hex32;
    readonly executedOnchain: boolean;
    readonly canonicalFinalizedJournalReceipt: boolean;
  }[];
}

export interface RewardCycleState {
  readonly version: 1;
  readonly chainId: bigint;
  readonly cycleId: bigint;
  readonly status: RewardCycleStatus;
  readonly operator: Address;
  readonly payoutContract: Address;
  readonly perLegInput: bigint;
  readonly totalPurchaseInput: bigint;
  readonly preflightQuoteBlockHash: Hex32;
  readonly gasGate: CycleGasGate;
  readonly snapshot: FrozenHolderSnapshot;
  readonly purchases: readonly CyclePurchase[];
  readonly payoutPlan?: DirectBatchPlan;
  readonly carryOut?: readonly RewardCarry[];
  readonly completionEvidence?: PayoutCompletionEvidence;
}

export interface PurchaseFinalization {
  readonly token: string;
  readonly transactionHash: Hex32;
  readonly receiptBlockNumber: bigint;
  readonly receiptBlockHash: Hex32;
  readonly canonicalBlockHash: Hex32;
  readonly receiptSuccess?: boolean;
  readonly balanceBefore: bigint;
  readonly balanceAfter: bigint;
}

function assertUint256(value: bigint, label: string): void {
  if (value < 0n || value > UINT256_MAX) throw new Error(`${label} must be uint256`);
}

function isPurchaseKind(kind: string): boolean {
  return kind === "v2" || kind === "v3" || kind === "v4" ||
    kind === "swap-v2" || kind === "swap-v3" || kind === "swap-v4" ||
    kind === "v2-swap-exact-tokens-for-tokens" || kind === "v3-exact-input-single" ||
    kind === "v4-exact-input-single";
}

function normalizeRequest(raw: PurchaseRequestBinding, index: number): PurchaseRequestBinding {
  if (!Number.isSafeInteger(raw.sequence) || raw.sequence < 0) throw new Error(`requests[${index}].sequence is invalid`);
  if (!Number.isSafeInteger(raw.slot) || raw.slot < 0 || raw.slot > 9) throw new Error(`requests[${index}].slot must be 0..9`);
  assertUint256(raw.amountIn, `requests[${index}].amountIn`);
  if (raw.amountIn === 0n) throw new Error("purchase input must be positive");
  assertUint256(raw.nonce, `requests[${index}].nonce`);
  assertUint256(raw.value, `requests[${index}].value`);
  assertUint256(raw.deadline, `requests[${index}].deadline`);
  if (!/^0x(?:[0-9a-fA-F]{2})+$/.test(raw.data)) throw new Error(`requests[${index}].data must be nonempty even-length hex`);
  return Object.freeze({
    ...raw,
    token: normalizeAddress(raw.token, `requests[${index}].token`),
    to: normalizeAddress(raw.to, `requests[${index}].to`),
    data: raw.data.toLowerCase() as `0x${string}`,
    quoteBlockHash: assertHex32(raw.quoteBlockHash, `requests[${index}].quoteBlockHash`),
  });
}

function freezePurchase(purchase: CyclePurchase): CyclePurchase {
  return purchase.status === "pending"
    ? Object.freeze({...purchase, request: Object.freeze({...purchase.request})})
    : Object.freeze({...purchase, request: Object.freeze({...purchase.request})});
}

function freezeCycle(state: RewardCycleState): RewardCycleState {
  const completionEvidence = state.completionEvidence === undefined ? undefined : Object.freeze({
    observedBalances: Object.freeze(state.completionEvidence.observedBalances.map((entry) => Object.freeze({...entry}))),
    allowances: Object.freeze(state.completionEvidence.allowances.map((entry) => Object.freeze({...entry}))),
    batches: Object.freeze(state.completionEvidence.batches.map((entry) => Object.freeze({...entry}))),
  });
  return Object.freeze({
    ...state,
    purchases: Object.freeze(state.purchases.map(freezePurchase)),
    ...(completionEvidence === undefined ? {} : {completionEvidence}),
  });
}

export function createRewardCycle(input: {
  readonly cycleId: bigint;
  readonly snapshot: FrozenHolderSnapshot;
  readonly purchasePlan: BoundPurchasePlan;
  readonly payoutContract: string;
  readonly operator: string;
  readonly carriedDust: readonly {readonly token: string; readonly amount: bigint}[];
  readonly gasGate: CycleGasGate;
}): RewardCycleState {
  assertUint256(input.cycleId, "cycleId");
  if (input.cycleId === 0n) throw new Error("cycleId must be greater than zero");
  if (input.snapshot.cycleId !== `cycle-${input.cycleId}`) {
    throw new Error(`snapshot cycle label must equal cycle-${input.cycleId}`);
  }
  assertCycleGasGate(input.gasGate);
  assertUint256(input.purchasePlan.perLegInput, "perLegInput");
  if (input.purchasePlan.perLegInput === 0n) throw new Error("perLegInput must be positive");
  if (!Object.isFrozen(input.snapshot) || !Object.isFrozen(input.snapshot.holders)) {
    throw new Error("reward cycle requires an already frozen holder snapshot");
  }
  if (input.snapshot.eligibleSupply <= 0n || input.snapshot.holders.length === 0) {
    throw new Error("frozen holder snapshot has no eligible supply");
  }
  const operator = normalizeAddress(input.operator, "operator");
  const payoutContract = normalizeAddress(input.payoutContract, "payoutContract");
  if (operator === ZERO_ADDRESS || payoutContract === ZERO_ADDRESS) throw new Error("operator and payout contract must be nonzero");

  const swapRequests = input.purchasePlan.requests
    .filter((request) => isPurchaseKind(request.kind))
    .map(normalizeRequest)
    .sort((left, right) => left.sequence - right.sequence);
  if (swapRequests.length !== 10) throw new Error("purchase plan must contain exactly ten typed swap requests");
  const preflightQuoteBlockHash = swapRequests[0]!.quoteBlockHash;
  if (swapRequests.some((request) => request.quoteBlockHash !== preflightQuoteBlockHash)) {
    throw new Error("the all-ten preflight must bind every swap to one quote block hash");
  }
  if (input.carriedDust.length !== 10) throw new Error("carried dust ledger must bind exactly ten reward tokens");
  const carryByToken = new Map<Address, bigint>();
  for (const [index, entry] of input.carriedDust.entries()) {
    const token = normalizeAddress(entry.token, `carriedDust[${index}].token`);
    assertUint256(entry.amount, `carriedDust[${index}].amount`);
    if (carryByToken.has(token)) throw new Error(`duplicate carried dust token ${token}`);
    carryByToken.set(token, entry.amount);
  }
  const seenSequences = new Set<number>();
  const seenSlots = new Set<number>();
  const seenTokens = new Set<Address>();
  const purchases: PendingPurchase[] = swapRequests.map((request) => {
    const token = normalizeAddress(request.token, "purchase token");
    if (token === ZERO_ADDRESS) throw new Error("purchase token cannot be zero");
    if (request.amountIn !== input.purchasePlan.perLegInput) throw new Error("all ten purchase requests must use the same per-leg input");
    if (seenSequences.has(request.sequence)) throw new Error(`duplicate purchase sequence ${request.sequence}`);
    if (seenSlots.has(request.slot)) throw new Error(`duplicate purchase slot ${request.slot}`);
    if (seenTokens.has(token)) throw new Error(`duplicate purchase token ${token}`);
    seenSequences.add(request.sequence);
    seenSlots.add(request.slot);
    seenTokens.add(token);
    const carriedDust = carryByToken.get(token);
    if (carriedDust === undefined) throw new Error(`carried dust ledger is missing ${token}`);
    return Object.freeze({status: "pending", slot: request.slot, token, amountIn: request.amountIn, carriedDust, request});
  });
  if (carryByToken.size !== seenTokens.size) throw new Error("carried dust ledger contains an unknown reward token");
  if ([...seenSlots].sort((a, b) => a - b).some((slot, index) => slot !== index)) {
    throw new Error("purchase slots must cover exactly 0..9");
  }
  const totalPurchaseInput = input.purchasePlan.perLegInput * 10n;
  assertUint256(totalPurchaseInput, "totalPurchaseInput");
  if (input.gasGate.cycleWeth !== totalPurchaseInput) throw new Error("gas gate is not bound to this cycle budget");
  return freezeCycle({
    version: 1,
    chainId: input.snapshot.chainId,
    cycleId: input.cycleId,
    status: "buying",
    operator,
    payoutContract,
    perLegInput: input.purchasePlan.perLegInput,
    totalPurchaseInput,
    preflightQuoteBlockHash,
    gasGate: input.gasGate,
    snapshot: input.snapshot,
    purchases,
  });
}

export function refreshPurchaseForExecution(
  state: RewardCycleState,
  input: {
    readonly request: PurchaseRequestBinding;
    readonly refreshedAtBlock: bigint;
    readonly refreshedAtBlockHash: Hex32;
    readonly canonicalBlockHash: Hex32;
    readonly simulationSucceeded: boolean;
  },
): RewardCycleState {
  if (state.status !== "buying") throw new Error(`cannot refresh a purchase while cycle status is ${state.status}`);
  const request = normalizeRequest(input.request, 0);
  if (!isPurchaseKind(request.kind)) throw new Error("refreshed request must be a typed swap");
  const token = normalizeAddress(request.token, "refreshed purchase token");
  const index = state.purchases.findIndex((entry) => entry.token === token);
  if (index < 0) throw new Error("refreshed token is not part of this cycle");
  const current = state.purchases[index]!;
  if (current.status === "finalized") throw new Error(`purchase for ${token} is already finalized`);
  if (request.slot !== current.slot || request.amountIn !== current.amountIn) {
    throw new Error("refreshed purchase changed its bound slot or per-leg input");
  }
  if (!input.simulationSucceeded) throw new Error("fresh exact-route simulation failed; partial cycle stays paused");
  assertUint256(input.refreshedAtBlock, "refreshedAtBlock");
  const refreshedAtBlockHash = assertHex32(input.refreshedAtBlockHash, "refreshedAtBlockHash");
  if (refreshedAtBlockHash !== assertHex32(input.canonicalBlockHash, "canonicalBlockHash")) {
    throw new Error("fresh purchase quote block reorg detected");
  }
  const purchases = [...state.purchases];
  purchases[index] = Object.freeze({
    status: "refreshed",
    slot: current.slot,
    token,
    amountIn: current.amountIn,
    carriedDust: current.carriedDust,
    request,
    refreshedAtBlock: input.refreshedAtBlock,
    refreshedAtBlockHash,
  });
  return freezeCycle({...state, purchases});
}

export function assertFrozenSnapshot(state: RewardCycleState, candidate: FrozenHolderSnapshot): void {
  const frozen = state.snapshot;
  if (candidate.chainId !== frozen.chainId || candidate.token !== frozen.token ||
      candidate.blockNumber !== frozen.blockNumber || candidate.blockHash !== frozen.blockHash ||
      candidate.eligibleSupply !== frozen.eligibleSupply || candidate.holders.length !== frozen.holders.length) {
    throw new Error("candidate differs from the cycle's frozen snapshot");
  }
  for (let index = 0; index < frozen.holders.length; index += 1) {
    const left = frozen.holders[index]!;
    const right = candidate.holders[index]!;
    if (left.account !== right.account || left.balance !== right.balance) {
      throw new Error("candidate differs from the cycle's frozen snapshot");
    }
  }
}

export function recordPurchaseFinalization(
  state: RewardCycleState,
  raw: PurchaseFinalization,
): RewardCycleState {
  if (state.status !== "buying") throw new Error(`cannot record a purchase while cycle status is ${state.status}`);
  const token = normalizeAddress(raw.token, "purchase token");
  const index = state.purchases.findIndex((entry) => entry.token === token);
  if (index < 0) throw new Error(`${token} is not one of the cycle's ten reward tokens`);
  const current = state.purchases[index]!;
  if (current.status === "finalized") throw new Error(`purchase for ${token} is already finalized`);
  if (current.status !== "refreshed") throw new Error(`purchase for ${token} requires a fresh quote and simulation immediately before execution`);
  if (raw.receiptSuccess === false) throw new Error(`purchase for ${token} has a reverted receipt`);
  const transactionHash = assertHex32(raw.transactionHash, "purchase transactionHash");
  const receiptBlockHash = assertHex32(raw.receiptBlockHash, "purchase receiptBlockHash");
  const canonicalBlockHash = assertHex32(raw.canonicalBlockHash, "purchase canonicalBlockHash");
  if (receiptBlockHash !== canonicalBlockHash) throw new Error("purchase receipt reorg detected");
  assertUint256(raw.receiptBlockNumber, "purchase receiptBlockNumber");
  assertUint256(raw.balanceBefore, "purchase balanceBefore");
  assertUint256(raw.balanceAfter, "purchase balanceAfter");
  if (raw.balanceAfter <= raw.balanceBefore) throw new Error("purchase must produce a positive actual balance delta");
  if (raw.balanceBefore !== current.carriedDust) {
    throw new Error(`purchase balanceBefore does not equal cycle-bound carried dust for ${token}`);
  }
  if (state.purchases.some((entry) => entry.status === "finalized" && entry.transactionHash === transactionHash)) {
    throw new Error("purchase transaction hash is already bound to another token");
  }
  const actualOutput = raw.balanceAfter - raw.balanceBefore;
  const payoutInventory = current.carriedDust + actualOutput;
  const finalized: FinalizedPurchase = Object.freeze({
    ...current,
    status: "finalized",
    transactionHash,
    receiptBlockNumber: raw.receiptBlockNumber,
    receiptBlockHash,
    balanceBefore: raw.balanceBefore,
    balanceAfter: raw.balanceAfter,
    actualOutput,
    payoutInventory,
  });
  const purchases = [...state.purchases];
  purchases[index] = finalized;
  const status: RewardCycleStatus = purchases.every((entry) => entry.status === "finalized") ? "purchased" : "buying";
  return freezeCycle({...state, status, purchases});
}

export function assertRewardInventory(state: RewardCycleState, tokenInput: string, observedBalance: bigint): void {
  assertUint256(observedBalance, "observed reward-token balance");
  const token = normalizeAddress(tokenInput, "reward token");
  const purchase = state.purchases.find((entry) => entry.token === token);
  if (purchase === undefined) throw new Error(`${token} is not a cycle reward token`);
  if (purchase.status !== "finalized") throw new Error(`${token} purchase is not finalized`);
  if (observedBalance !== purchase.balanceAfter) {
    const direction = observedBalance > purchase.balanceAfter ? "inflow" : "outflow";
    throw new Error(`unexplained reward-token balance ${direction} for ${token}`);
  }
}

export function planRewardPayout(state: RewardCycleState): RewardCycleState {
  if (state.status === "payout-planned") return state;
  if (state.status !== "purchased" || !state.purchases.every((entry): entry is FinalizedPurchase => entry.status === "finalized")) {
    throw new Error("all ten purchases need canonical final receipts and actual balance deltas before payout planning");
  }
  const outputs: RewardOutput[] = state.purchases
    .map((entry) => ({token: entry.token, actualOutput: entry.payoutInventory}))
    .sort((left, right) => compareAddress(left.token as Address, right.token as Address));
  const allocation = allocateActualOutputs(state.snapshot, outputs);
  const payoutPlan = buildDirectBatchPlan({
    cycleId: state.cycleId,
    operator: state.operator,
    payoutContract: state.payoutContract,
    allocation,
  });
  return freezeCycle({...state, status: "payout-planned", payoutPlan});
}

export function finalizeRewardPayout(
  state: RewardCycleState,
  evidence: PayoutCompletionEvidence,
): RewardCycleState {
  if (state.status !== "payout-planned" || state.payoutPlan === undefined) {
    throw new Error("payout must be planned before carry-out can be finalized");
  }
  if (evidence.observedBalances.length !== 10) throw new Error("post-payout inventory must bind exactly ten reward tokens");
  const observed = new Map<Address, bigint>();
  for (const [index, entry] of evidence.observedBalances.entries()) {
    const token = normalizeAddress(entry.token, `observedBalances[${index}].token`);
    assertUint256(entry.balance, `observedBalances[${index}].balance`);
    if (observed.has(token)) throw new Error(`duplicate post-payout token ${token}`);
    observed.set(token, entry.balance);
  }
  if (evidence.allowances.length !== 10) throw new Error("completion evidence must bind ten payout allowances");
  const allowanceByToken = new Map<Address, bigint>();
  for (const [index, entry] of evidence.allowances.entries()) {
    const token = normalizeAddress(entry.token, `allowances[${index}].token`);
    assertUint256(entry.allowance, `allowances[${index}].allowance`);
    if (allowanceByToken.has(token)) throw new Error(`duplicate completion allowance token ${token}`);
    allowanceByToken.set(token, entry.allowance);
  }
  const plannedBatchIds = new Set(state.payoutPlan.tokens.flatMap((token) => token.batches.map((batch) => batch.batchId)));
  if (evidence.batches.length !== plannedBatchIds.size) throw new Error("completion evidence does not cover every planned batch");
  const evidencedBatchIds = new Set<Hex32>();
  for (const [index, batch] of evidence.batches.entries()) {
    const batchId = assertHex32(batch.batchId, `batches[${index}].batchId`);
    if (!plannedBatchIds.has(batchId) || evidencedBatchIds.has(batchId)) {
      throw new Error("completion evidence contains an unknown or duplicate batch id");
    }
    if (!batch.executedOnchain || !batch.canonicalFinalizedJournalReceipt) {
      throw new Error(`batch ${batchId} lacks onchain replay state or canonical finalized journal evidence`);
    }
    evidencedBatchIds.add(batchId);
  }
  const carryOut = state.payoutPlan.tokens.map((tokenPlan): RewardCarry => {
    const balance = observed.get(tokenPlan.token);
    if (balance === undefined || balance !== tokenPlan.dust) {
      throw new Error(`post-payout balance for ${tokenPlan.token} does not equal its cycle dust`);
    }
    if (allowanceByToken.get(tokenPlan.token) !== 0n) {
      throw new Error(`post-payout allowance for ${tokenPlan.token} is not zero`);
    }
    return Object.freeze({token: tokenPlan.token, amount: tokenPlan.dust});
  });
  if (observed.size !== carryOut.length || allowanceByToken.size !== carryOut.length) {
    throw new Error("post-payout inventory or allowances contain an unknown token");
  }
  const completionEvidence: PayoutCompletionEvidence = Object.freeze({
    observedBalances: Object.freeze(evidence.observedBalances.map((entry) => Object.freeze({
      token: normalizeAddress(entry.token), balance: entry.balance,
    }))),
    allowances: Object.freeze(evidence.allowances.map((entry) => Object.freeze({
      token: normalizeAddress(entry.token), allowance: entry.allowance,
    }))),
    batches: Object.freeze(evidence.batches.map((entry) => Object.freeze({
      batchId: assertHex32(entry.batchId, "completion batchId"),
      executedOnchain: entry.executedOnchain,
      canonicalFinalizedJournalReceipt: entry.canonicalFinalizedJournalReceipt,
    }))),
  });
  return freezeCycle({...state, status: "complete", carryOut: Object.freeze(carryOut), completionEvidence});
}

export function nextCycleCarry(state: RewardCycleState): readonly RewardCarry[] {
  if (state.status !== "complete" || state.carryOut === undefined) {
    throw new Error("next-cycle dust is available only after exact post-payout inventory confirmation");
  }
  return state.carryOut;
}

type CanonicalJsonValue = null | boolean | number | string | CanonicalJsonValue[] | {[key: string]: CanonicalJsonValue};

function canonicalize(value: unknown): CanonicalJsonValue {
  if (value === null || typeof value === "boolean" || typeof value === "string") return value;
  if (typeof value === "number") {
    if (!Number.isSafeInteger(value)) throw new Error("cycle state contains a non-integer number");
    return value;
  }
  if (typeof value === "bigint") {
    assertUint256(value, "persisted uint256");
    return {$uint256: value.toString()};
  }
  if (Array.isArray(value)) return value.map(canonicalize);
  if (typeof value === "object" && value !== null) {
    const output: {[key: string]: CanonicalJsonValue} = {};
    for (const key of Object.keys(value as Record<string, unknown>).sort()) {
      const child = (value as Record<string, unknown>)[key];
      if (child !== undefined) output[key] = canonicalize(child);
    }
    return output;
  }
  throw new Error("cycle state contains an unsupported value");
}

function reviveCanonical(value: unknown): unknown {
  if (Array.isArray(value)) return value.map(reviveCanonical);
  if (typeof value !== "object" || value === null) return value;
  const entries = Object.entries(value as Record<string, unknown>);
  if (entries.length === 1 && entries[0]![0] === "$uint256") {
    const decimal = entries[0]![1];
    if (typeof decimal !== "string" || !/^(?:0|[1-9][0-9]*)$/.test(decimal)) {
      throw new Error("invalid persisted uint256 marker");
    }
    const parsed = BigInt(decimal);
    assertUint256(parsed, "persisted uint256");
    return parsed;
  }
  const output: Record<string, unknown> = {};
  for (const [key, child] of entries) output[key] = reviveCanonical(child);
  return output;
}

function canonicalPayload(value: unknown): string {
  return JSON.stringify(canonicalize(value));
}

function sha256(value: string): Hex32 {
  return `0x${createHash("sha256").update(value).digest("hex")}` as Hex32;
}

function object(value: unknown, label: string): Record<string, unknown> {
  if (typeof value !== "object" || value === null || Array.isArray(value)) throw new Error(`${label} must be an object`);
  return value as Record<string, unknown>;
}

function uint(value: unknown, label: string): bigint {
  if (typeof value !== "bigint") throw new Error(`${label} must be a persisted uint256`);
  assertUint256(value, label);
  return value;
}

function integer(value: unknown, label: string): number {
  if (!Number.isSafeInteger(value) || (value as number) < 0) throw new Error(`${label} must be a nonnegative integer`);
  return value as number;
}

function parseSnapshot(value: unknown): FrozenHolderSnapshot {
  const raw = object(value, "snapshot");
  if (raw.version !== 1 || typeof raw.cycleId !== "string") throw new Error("snapshot version or cycleId is invalid");
  if (!Array.isArray(raw.exclusions) || !Array.isArray(raw.holders)) throw new Error("snapshot arrays are missing");
  const exclusions = raw.exclusions.map((entry, index) => normalizeAddress(entry, `snapshot.exclusions[${index}]`));
  if (exclusions.some((entry, index) => index > 0 && compareAddress(exclusions[index - 1]!, entry) >= 0)) {
    throw new Error("snapshot exclusions are not canonical");
  }
  let previous: Address | null = null;
  let eligibleSupply = 0n;
  const holders = raw.holders.map((entry, index) => {
    const holder = object(entry, `snapshot.holders[${index}]`);
    const account = normalizeAddress(holder.account, `snapshot.holders[${index}].account`);
    const balance = uint(holder.balance, `snapshot.holders[${index}].balance`);
    if (balance === 0n || (previous !== null && compareAddress(previous, account) >= 0)) {
      throw new Error("snapshot holders must be positive, strictly address-sorted and unique");
    }
    previous = account;
    eligibleSupply += balance;
    return Object.freeze({account, balance});
  });
  const persistedEligibleSupply = uint(raw.eligibleSupply, "snapshot.eligibleSupply");
  if (holders.length === 0 || eligibleSupply !== persistedEligibleSupply) throw new Error("snapshot eligible supply does not reconcile");
  const snapshot: FrozenHolderSnapshot = {
    version: 1,
    cycleId: raw.cycleId,
    chainId: uint(raw.chainId, "snapshot.chainId"),
    token: normalizeAddress(raw.token, "snapshot.token"),
    blockNumber: uint(raw.blockNumber, "snapshot.blockNumber"),
    blockHash: assertHex32(raw.blockHash, "snapshot.blockHash"),
    totalSupply: uint(raw.totalSupply, "snapshot.totalSupply"),
    eligibleSupply,
    exclusions: Object.freeze(exclusions),
    holders: Object.freeze(holders),
  };
  if (snapshot.totalSupply < snapshot.eligibleSupply) throw new Error("snapshot eligible supply exceeds total supply");
  return Object.freeze(snapshot);
}

function parseGasGate(value: unknown): CycleGasGate {
  const raw = object(value, "gasGate");
  if (typeof raw.passed !== "boolean" || !Array.isArray(raw.reasons) ||
      !raw.reasons.every((entry) => typeof entry === "string")) throw new Error("gasGate fields are invalid");
  const gate: CycleGasGate = Object.freeze({
    passed: raw.passed,
    cycleWeth: uint(raw.cycleWeth, "gasGate.cycleWeth"),
    batchCount: integer(raw.batchCount, "gasGate.batchCount"),
    boundedGasUnits: uint(raw.boundedGasUnits, "gasGate.boundedGasUnits"),
    estimatedGasCost: uint(raw.estimatedGasCost, "gasGate.estimatedGasCost"),
    requiredNativeReserve: uint(raw.requiredNativeReserve, "gasGate.requiredNativeReserve"),
    maxEconomicGasCost: uint(raw.maxEconomicGasCost, "gasGate.maxEconomicGasCost"),
    reasons: Object.freeze(raw.reasons as string[]),
  });
  assertCycleGasGate(gate);
  return gate;
}

function parsePurchase(value: unknown, index: number): CyclePurchase {
  const raw = object(value, `purchases[${index}]`);
  const status = raw.status;
  const token = normalizeAddress(raw.token, `purchases[${index}].token`);
  const slot = integer(raw.slot, `purchases[${index}].slot`);
  const amountIn = uint(raw.amountIn, `purchases[${index}].amountIn`);
  const carriedDust = uint(raw.carriedDust, `purchases[${index}].carriedDust`);
  const request = normalizeRequest(raw.request as PurchaseRequestBinding, index);
  if (request.token !== token || request.slot !== slot || request.amountIn !== amountIn) {
    throw new Error("persisted purchase request binding does not reconcile");
  }
  if (status === "pending") return Object.freeze({status, token, slot, amountIn, carriedDust, request});
  if (status === "refreshed") {
    return Object.freeze({
      status, token, slot, amountIn, carriedDust, request,
      refreshedAtBlock: uint(raw.refreshedAtBlock, `purchases[${index}].refreshedAtBlock`),
      refreshedAtBlockHash: assertHex32(raw.refreshedAtBlockHash, `purchases[${index}].refreshedAtBlockHash`),
    });
  }
  if (status !== "finalized") throw new Error(`purchases[${index}].status is invalid`);
  const balanceBefore = uint(raw.balanceBefore, `purchases[${index}].balanceBefore`);
  const balanceAfter = uint(raw.balanceAfter, `purchases[${index}].balanceAfter`);
  if (balanceBefore !== carriedDust || balanceAfter <= balanceBefore) throw new Error("persisted purchase inventory is unexplained");
  const actualOutput = balanceAfter - balanceBefore;
  const payoutInventory = carriedDust + actualOutput;
  if (uint(raw.actualOutput, `purchases[${index}].actualOutput`) !== actualOutput ||
      uint(raw.payoutInventory, `purchases[${index}].payoutInventory`) !== payoutInventory) {
    throw new Error("persisted purchase output does not reconcile with balance delta and carry");
  }
  return Object.freeze({
    status, token, slot, amountIn, carriedDust, request,
    transactionHash: assertHex32(raw.transactionHash, `purchases[${index}].transactionHash`),
    receiptBlockNumber: uint(raw.receiptBlockNumber, `purchases[${index}].receiptBlockNumber`),
    receiptBlockHash: assertHex32(raw.receiptBlockHash, `purchases[${index}].receiptBlockHash`),
    balanceBefore, balanceAfter, actualOutput, payoutInventory,
  });
}

function validateLoadedCycle(value: unknown): RewardCycleState {
  const raw = object(value, "cycle state");
  if (raw.version !== 1 || !["buying", "purchased", "payout-planned", "complete"].includes(raw.status as string)) {
    throw new Error("cycle state version or status is invalid");
  }
  const cycleId = uint(raw.cycleId, "cycleId");
  if (cycleId === 0n) throw new Error("cycleId must be greater than zero");
  const snapshot = parseSnapshot(raw.snapshot);
  if (snapshot.cycleId !== `cycle-${cycleId}`) throw new Error("snapshot cycle label does not match numeric cycleId");
  if (!Array.isArray(raw.purchases) || raw.purchases.length !== 10) throw new Error("cycle state must contain ten purchases");
  const purchases = raw.purchases.map(parsePurchase).sort((left, right) => left.request.sequence - right.request.sequence);
  if (new Set(purchases.map((entry) => entry.token)).size !== 10 || new Set(purchases.map((entry) => entry.slot)).size !== 10) {
    throw new Error("persisted purchases must bind ten unique tokens and slots");
  }
  const perLegInput = uint(raw.perLegInput, "perLegInput");
  if (perLegInput === 0n || purchases.some((entry) => entry.amountIn !== perLegInput)) throw new Error("persisted per-leg inputs differ");
  const totalPurchaseInput = uint(raw.totalPurchaseInput, "totalPurchaseInput");
  if (totalPurchaseInput !== perLegInput * 10n) throw new Error("persisted total purchase input does not reconcile");
  const status = raw.status as RewardCycleStatus;
  const finalizedCount = purchases.filter((entry) => entry.status === "finalized").length;
  if ((status === "buying" && finalizedCount === 10) || (status !== "buying" && finalizedCount !== 10)) {
    throw new Error("cycle status does not reconcile with purchase finalizations");
  }
  const base = freezeCycle({
    version: 1,
    chainId: uint(raw.chainId, "chainId"),
    cycleId,
    status: status === "buying" ? "buying" : "purchased",
    operator: normalizeAddress(raw.operator, "operator"),
    payoutContract: normalizeAddress(raw.payoutContract, "payoutContract"),
    perLegInput,
    totalPurchaseInput,
    preflightQuoteBlockHash: assertHex32(raw.preflightQuoteBlockHash, "preflightQuoteBlockHash"),
    gasGate: parseGasGate(raw.gasGate),
    snapshot,
    purchases,
  });
  if (base.chainId !== snapshot.chainId || base.gasGate.cycleWeth !== totalPurchaseInput) {
    throw new Error("persisted cycle domain or gas budget does not reconcile");
  }
  if (status === "buying" || status === "purchased") {
    if (raw.payoutPlan !== undefined || raw.carryOut !== undefined || raw.completionEvidence !== undefined) {
      throw new Error("premature payout plan, carry or completion evidence in persisted cycle");
    }
    return base;
  }
  const planned = planRewardPayout({...base, status: "purchased"});
  if (raw.payoutPlan === undefined || canonicalPayload(planned.payoutPlan) !==
      JSON.stringify(canonicalize(raw.payoutPlan))) {
    throw new Error("persisted payout plan differs from deterministic recomputation");
  }
  if (status === "payout-planned") {
    if (raw.carryOut !== undefined || raw.completionEvidence !== undefined) {
      throw new Error("carryOut or completion evidence cannot exist before payout completion");
    }
    return planned;
  }
  if (!Array.isArray(raw.carryOut) || raw.carryOut.length !== 10) throw new Error("complete cycle requires ten carry-out entries");
  const carryOut = raw.carryOut.map((entry, index) => {
    const carry = object(entry, `carryOut[${index}]`);
    return Object.freeze({token: normalizeAddress(carry.token, `carryOut[${index}].token`), amount: uint(carry.amount, `carryOut[${index}].amount`)});
  }).sort((left, right) => compareAddress(left.token, right.token));
  const expected = planned.payoutPlan!.tokens.map((entry) => ({token: entry.token, amount: entry.dust}));
  if (JSON.stringify(canonicalize(carryOut)) !== JSON.stringify(canonicalize(expected))) {
    throw new Error("persisted carry-out differs from deterministic cycle dust");
  }
  const completionRaw = object(raw.completionEvidence, "completionEvidence");
  if (!Array.isArray(completionRaw.observedBalances) || !Array.isArray(completionRaw.allowances) ||
      !Array.isArray(completionRaw.batches)) throw new Error("completionEvidence arrays are missing");
  const completionEvidence: PayoutCompletionEvidence = {
    observedBalances: completionRaw.observedBalances.map((entry, index) => {
      const item = object(entry, `completionEvidence.observedBalances[${index}]`);
      return {token: normalizeAddress(item.token), balance: uint(item.balance, `completionEvidence.observedBalances[${index}].balance`)};
    }),
    allowances: completionRaw.allowances.map((entry, index) => {
      const item = object(entry, `completionEvidence.allowances[${index}]`);
      return {token: normalizeAddress(item.token), allowance: uint(item.allowance, `completionEvidence.allowances[${index}].allowance`)};
    }),
    batches: completionRaw.batches.map((entry, index) => {
      const item = object(entry, `completionEvidence.batches[${index}]`);
      if (typeof item.executedOnchain !== "boolean" || typeof item.canonicalFinalizedJournalReceipt !== "boolean") {
        throw new Error("completion batch booleans are invalid");
      }
      return {
        batchId: assertHex32(item.batchId, `completionEvidence.batches[${index}].batchId`),
        executedOnchain: item.executedOnchain,
        canonicalFinalizedJournalReceipt: item.canonicalFinalizedJournalReceipt,
      };
    }),
  };
  const completed = finalizeRewardPayout(planned, completionEvidence);
  if (JSON.stringify(canonicalize(completed.carryOut)) !== JSON.stringify(canonicalize(carryOut))) {
    throw new Error("persisted carry-out differs from validated completion evidence");
  }
  return completed;
}

export interface StoredRewardCycle {
  readonly contentHash: Hex32;
  readonly state: RewardCycleState;
}

export class AtomicRewardCycleStateStore {
  readonly #path: string;

  constructor(path: string) {
    if (path.trim() === "") throw new Error("cycle state path cannot be empty");
    this.#path = path;
  }

  async load(): Promise<StoredRewardCycle | null> {
    let body: string;
    try {
      const metadata = await stat(this.#path);
      if ((metadata.mode & 0o077) !== 0) throw new Error("cycle state permissions must deny group and other access");
      body = await readFile(this.#path, "utf8");
    } catch (error) {
      if ((error as NodeJS.ErrnoException).code === "ENOENT") return null;
      throw error;
    }
    let envelope: Record<string, unknown>;
    try {
      envelope = object(JSON.parse(body) as unknown, "cycle state envelope");
    } catch (error) {
      throw new Error("cycle state file is invalid JSON", {cause: error});
    }
    if (envelope.schema !== "thememes.reward-cycle-state.v1") throw new Error("cycle state envelope schema is invalid");
    const contentHash = assertHex32(envelope.contentHash, "cycle state contentHash");
    const payload = JSON.stringify(envelope.payload);
    if (sha256(payload) !== contentHash) throw new Error("cycle state content hash mismatch");
    const state = validateLoadedCycle(reviveCanonical(envelope.payload));
    if (canonicalPayload(state) !== payload) throw new Error("cycle state payload is not canonical or byte-reproducible");
    return Object.freeze({contentHash, state});
  }

  async save(state: RewardCycleState): Promise<Hex32> {
    const validated = validateLoadedCycle(reviveCanonical(canonicalize(state)));
    const payload = canonicalPayload(validated);
    const contentHash = sha256(payload);
    const body = `${JSON.stringify({
      schema: "thememes.reward-cycle-state.v1",
      contentHash,
      payload: JSON.parse(payload) as unknown,
    }, null, 2)}\n`;
    const directory = dirname(this.#path);
    await mkdir(directory, {recursive: true, mode: 0o700});
    await chmod(directory, 0o700);
    const temporary = join(directory, `.${basename(this.#path)}.${process.pid}.${randomUUID()}.tmp`);
    let created = false;
    try {
      const handle = await open(temporary, "wx", 0o600);
      created = true;
      try {
        await handle.writeFile(body, "utf8");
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
    return contentHash;
  }
}
