import {assertHex32, compareAddress, normalizeAddress, ZERO_ADDRESS} from "./hex.ts";
import type {Address, Hex32} from "./types.ts";

const UINT256_MAX = (1n << 256n) - 1n;

export interface FundingObservation {
  readonly blockNumber: bigint;
  readonly blockHash: Hex32;
  readonly balance: bigint;
}

export interface CycleFundingReservation {
  readonly cycleId: bigint;
  readonly tokens: readonly Address[];
  readonly perLegInput: bigint;
  readonly totalReserved: bigint;
  readonly remainingReserved: bigint;
  readonly confirmedTokens: readonly Address[];
}

export interface FundingLedgerState {
  readonly version: 1;
  readonly chainId: bigint;
  readonly fundingToken: Address;
  readonly operator: Address;
  readonly observation: FundingObservation;
  readonly carriedIn: bigint;
  readonly confirmedReceived: bigint;
  readonly confirmedPurchaseInputs: bigint;
  readonly documentedOutflows: bigint;
  readonly availableWeth: bigint;
  readonly reservations: readonly CycleFundingReservation[];
  readonly lastClosedCycleId: bigint | null;
}

export type AuthorizedFundingDebit =
  | {
    readonly kind: "purchase";
    readonly cycleId: bigint;
    readonly token: string;
    readonly amount: bigint;
  }
  | {
    readonly kind: "documented-outflow";
    readonly reference: string;
    readonly amount: bigint;
  };

export interface FundingReservationInput {
  readonly cycleId: bigint;
  readonly tokens: readonly string[];
  readonly minCycleWeth: bigint;
  readonly maxCycleWeth: bigint;
  readonly maxPerLegWeth: bigint;
}

export interface CycleGasPolicy {
  /** Ten reward-token approvals for DirectBatchPayout. */
  readonly approvalGasLimit: bigint;
  /** One cap per route including every WETH reset/approval, unwrap and swap request for that leg. */
  readonly buyGasLimits: readonly bigint[];
  readonly payoutBatchGasLimit: bigint;
  readonly maxFeePerGas: bigint;
  readonly safetyBps: number;
  readonly maxCycleCostBps: number;
}

export interface CycleGasGate {
  readonly passed: boolean;
  readonly cycleWeth: bigint;
  readonly batchCount: number;
  readonly boundedGasUnits: bigint;
  readonly estimatedGasCost: bigint;
  readonly requiredNativeReserve: bigint;
  readonly maxEconomicGasCost: bigint;
  readonly reasons: readonly string[];
}

function assertUint256(value: bigint, label: string): void {
  if (value < 0n || value > UINT256_MAX) throw new Error(`${label} must be uint256`);
}

function normalizeObservation(observation: FundingObservation, label: string): FundingObservation {
  assertUint256(observation.blockNumber, `${label}.blockNumber`);
  assertUint256(observation.balance, `${label}.balance`);
  return Object.freeze({
    blockNumber: observation.blockNumber,
    blockHash: assertHex32(observation.blockHash, `${label}.blockHash`),
    balance: observation.balance,
  });
}

function cloneReservation(reservation: CycleFundingReservation): CycleFundingReservation {
  return Object.freeze({
    ...reservation,
    tokens: Object.freeze([...reservation.tokens]),
    confirmedTokens: Object.freeze([...reservation.confirmedTokens]),
  });
}

function freezeState(state: FundingLedgerState): FundingLedgerState {
  return Object.freeze({
    ...state,
    observation: Object.freeze({...state.observation}),
    reservations: Object.freeze(state.reservations.map(cloneReservation)),
  });
}

function reservedTotal(state: FundingLedgerState): bigint {
  return state.reservations.reduce((total, reservation) => total + reservation.remainingReserved, 0n);
}

function assertReconciled(state: FundingLedgerState): void {
  const accountedWalletBalance = state.availableWeth + reservedTotal(state);
  if (accountedWalletBalance !== state.observation.balance) {
    throw new Error(
      `funding ledger does not reconcile: observed ${state.observation.balance}, accounted ${accountedWalletBalance}`,
    );
  }
  if (state.carriedIn + state.confirmedReceived !==
      state.confirmedPurchaseInputs + state.documentedOutflows + state.observation.balance) {
    throw new Error("funding ledger conservation invariant failed");
  }
}

/** Revalidates a deserialized ledger before any runtime decision is made. */
export function validateFundingLedgerState(input: FundingLedgerState): FundingLedgerState {
  if (input.version !== 1) throw new Error("funding ledger version is invalid");
  assertUint256(input.chainId, "chainId");
  if (input.chainId === 0n) throw new Error("chainId must be positive");
  const fundingToken = normalizeAddress(input.fundingToken, "fundingToken");
  const operator = normalizeAddress(input.operator, "operator");
  if (fundingToken === ZERO_ADDRESS || operator === ZERO_ADDRESS) {
    throw new Error("funding token and operator must be nonzero");
  }
  const observation = normalizeObservation(input.observation, "observation");
  for (const [label, value] of [
    ["carriedIn", input.carriedIn],
    ["confirmedReceived", input.confirmedReceived],
    ["confirmedPurchaseInputs", input.confirmedPurchaseInputs],
    ["documentedOutflows", input.documentedOutflows],
    ["availableWeth", input.availableWeth],
  ] as const) assertUint256(value, label);
  if (!Array.isArray(input.reservations) || input.reservations.length > 1) {
    throw new Error("funding ledger permits at most one active reservation");
  }
  const reservations = input.reservations.map((raw, index) => {
    assertUint256(raw.cycleId, `reservations[${index}].cycleId`);
    assertUint256(raw.perLegInput, `reservations[${index}].perLegInput`);
    assertUint256(raw.totalReserved, `reservations[${index}].totalReserved`);
    assertUint256(raw.remainingReserved, `reservations[${index}].remainingReserved`);
    if (raw.cycleId === 0n || raw.perLegInput === 0n || raw.totalReserved !== raw.perLegInput * 10n) {
      throw new Error("funding reservation domain or equal-leg total is invalid");
    }
    const tokens = raw.tokens.map((value: Address, tokenIndex: number) =>
      normalizeAddress(value, `reservations[${index}].tokens[${tokenIndex}]`)).sort(compareAddress);
    const confirmedTokens = raw.confirmedTokens.map((value: Address, tokenIndex: number) =>
      normalizeAddress(value, `reservations[${index}].confirmedTokens[${tokenIndex}]`)).sort(compareAddress);
    if (tokens.length !== 10 || new Set(tokens).size !== 10 || new Set(confirmedTokens).size !== confirmedTokens.length) {
      throw new Error("funding reservation must bind ten unique tokens and unique confirmations");
    }
    if (confirmedTokens.some((token: Address) => !tokens.includes(token))) {
      throw new Error("funding reservation confirms an unknown token");
    }
    if (raw.remainingReserved !== raw.totalReserved - BigInt(confirmedTokens.length) * raw.perLegInput) {
      throw new Error("funding reservation remaining amount does not match confirmed purchases");
    }
    return cloneReservation({...raw, tokens, confirmedTokens});
  });
  if (input.lastClosedCycleId !== null) {
    assertUint256(input.lastClosedCycleId, "lastClosedCycleId");
    if (input.lastClosedCycleId === 0n) throw new Error("lastClosedCycleId must be positive or null");
  }
  const state = freezeState({
    ...input,
    fundingToken,
    operator,
    observation,
    reservations,
  });
  assertReconciled(state);
  return state;
}

export function createFundingLedger(input: {
  readonly chainId: bigint;
  readonly fundingToken: string;
  readonly operator: string;
  readonly baseline: FundingObservation;
  readonly carriedIn: bigint;
}): FundingLedgerState {
  assertUint256(input.chainId, "chainId");
  if (input.chainId === 0n) throw new Error("chainId must be positive");
  assertUint256(input.carriedIn, "carriedIn");
  const baseline = normalizeObservation(input.baseline, "baseline");
  if (input.carriedIn !== baseline.balance) {
    throw new Error("carriedIn must explicitly equal the pinned baseline WETH balance");
  }
  const fundingToken = normalizeAddress(input.fundingToken, "fundingToken");
  const operator = normalizeAddress(input.operator, "operator");
  if (fundingToken === ZERO_ADDRESS || operator === ZERO_ADDRESS) throw new Error("funding token and operator must be nonzero");
  const state = freezeState({
    version: 1,
    chainId: input.chainId,
    fundingToken,
    operator,
    observation: baseline,
    carriedIn: input.carriedIn,
    confirmedReceived: 0n,
    confirmedPurchaseInputs: 0n,
    documentedOutflows: 0n,
    availableWeth: baseline.balance,
    reservations: [],
    lastClosedCycleId: null,
  });
  assertReconciled(state);
  return state;
}

export function assertFundingAnchor(state: FundingLedgerState, canonicalHash: unknown): void {
  const hash = assertHex32(canonicalHash, "canonical funding anchor hash");
  if (hash !== state.observation.blockHash) {
    throw new Error(`funding observation reorg detected at block ${state.observation.blockNumber}`);
  }
}

export function reserveCycleFunding(
  state: FundingLedgerState,
  input: FundingReservationInput,
): {readonly state: FundingLedgerState; readonly reservation: CycleFundingReservation} {
  assertReconciled(state);
  assertUint256(input.cycleId, "cycleId");
  if (input.cycleId === 0n) throw new Error("cycleId must be greater than zero");
  if (state.reservations.length !== 0) throw new Error("v1 permits only one active cycle funding reservation");
  if (state.lastClosedCycleId !== null && input.cycleId <= state.lastClosedCycleId) {
    throw new Error("cycleId must advance beyond the last closed cycle");
  }
  if (state.reservations.some((entry) => entry.cycleId >= input.cycleId)) {
    throw new Error("cycleId must advance beyond every active cycle");
  }
  if (state.reservations.some((entry) => entry.cycleId === input.cycleId)) {
    throw new Error(`cycle ${input.cycleId} already has a funding reservation`);
  }
  for (const [label, value] of [
    ["minCycleWeth", input.minCycleWeth],
    ["maxCycleWeth", input.maxCycleWeth],
    ["maxPerLegWeth", input.maxPerLegWeth],
  ] as const) {
    assertUint256(value, label);
    if (value === 0n) throw new Error(`${label} must be positive`);
  }
  if (input.maxCycleWeth < input.minCycleWeth) throw new Error("maxCycleWeth cannot be below minCycleWeth");
  if (state.availableWeth < input.minCycleWeth) throw new Error("available WETH is below the cycle minimum");
  if (input.tokens.length !== 10) throw new Error("exactly ten reward tokens are required for a funding reservation");
  const tokens = input.tokens.map((value, index) => normalizeAddress(value, `tokens[${index}]`)).sort(compareAddress);
  for (let index = 0; index < tokens.length; index += 1) {
    if (tokens[index] === ZERO_ADDRESS) throw new Error("reward token cannot be zero");
    if (index > 0 && tokens[index - 1] === tokens[index]) throw new Error(`duplicate reward token ${tokens[index]}`);
  }

  const cap = input.maxPerLegWeth * 10n;
  if (cap > UINT256_MAX) throw new Error("ten-leg input cap overflows uint256");
  const candidate = [state.availableWeth, input.maxCycleWeth, cap].reduce((minimum, value) => value < minimum ? value : minimum);
  const perLegInput = candidate / 10n;
  const totalReserved = perLegInput * 10n;
  if (totalReserved < input.minCycleWeth || perLegInput === 0n) {
    throw new Error("capped equal-leg cycle budget is below the cycle minimum");
  }
  const reservation = cloneReservation({
    cycleId: input.cycleId,
    tokens,
    perLegInput,
    totalReserved,
    remainingReserved: totalReserved,
    confirmedTokens: [],
  });
  const next = freezeState({
    ...state,
    availableWeth: state.availableWeth - totalReserved,
    reservations: [...state.reservations, reservation].sort((left, right) => left.cycleId < right.cycleId ? -1 : 1),
  });
  assertReconciled(next);
  return Object.freeze({state: next, reservation});
}

export function closeCycleReservation(state: FundingLedgerState, cycleId: bigint): FundingLedgerState {
  assertReconciled(state);
  assertUint256(cycleId, "cycleId");
  if (cycleId === 0n) throw new Error("cycleId must be greater than zero");
  const reservation = state.reservations.find((entry) => entry.cycleId === cycleId);
  if (reservation === undefined) throw new Error(`cycle ${cycleId} has no active reservation`);
  if (reservation.remainingReserved !== 0n || reservation.confirmedTokens.length !== 10) {
    throw new Error("cycle reservation can close only after all ten exact purchase debits are confirmed");
  }
  const next = freezeState({
    ...state,
    reservations: state.reservations.filter((entry) => entry.cycleId !== cycleId),
    lastClosedCycleId: cycleId,
  });
  assertReconciled(next);
  return next;
}

export function abortCycleReservationBeforePurchase(state: FundingLedgerState, cycleId: bigint): FundingLedgerState {
  assertReconciled(state);
  assertUint256(cycleId, "cycleId");
  if (cycleId === 0n) throw new Error("cycleId must be greater than zero");
  const reservation = state.reservations.find((entry) => entry.cycleId === cycleId);
  if (reservation === undefined) throw new Error(`cycle ${cycleId} has no active reservation`);
  if (reservation.confirmedTokens.length !== 0 || reservation.remainingReserved !== reservation.totalReserved) {
    throw new Error("a partial cycle reservation cannot be released or redistributed");
  }
  const next = freezeState({
    ...state,
    availableWeth: state.availableWeth + reservation.totalReserved,
    reservations: state.reservations.filter((entry) => entry.cycleId !== cycleId),
    lastClosedCycleId: cycleId,
  });
  assertReconciled(next);
  return next;
}

function ceilDiv(value: bigint, divisor: bigint): bigint {
  return value === 0n ? 0n : (value + divisor - 1n) / divisor;
}

export function evaluateCycleGasGate(input: {
  readonly cycleWeth: bigint;
  readonly nativeGasBalance: bigint;
  readonly nonzeroPayoutCounts: readonly number[];
  readonly policy: CycleGasPolicy;
}): CycleGasGate {
  assertUint256(input.cycleWeth, "cycleWeth");
  assertUint256(input.nativeGasBalance, "nativeGasBalance");
  if (input.cycleWeth === 0n) throw new Error("cycleWeth must be positive");
  if (input.nonzeroPayoutCounts.length !== 10) throw new Error("gas gate requires ten payout-count bounds");
  if (input.policy.buyGasLimits.length !== 10) throw new Error("gas gate requires ten buy gas caps");
  if (!Number.isSafeInteger(input.policy.safetyBps) || input.policy.safetyBps < 10_000 || input.policy.safetyBps > 20_000) {
    throw new Error("gas safetyBps must be between 10000 and 20000");
  }
  if (!Number.isSafeInteger(input.policy.maxCycleCostBps) || input.policy.maxCycleCostBps < 1 || input.policy.maxCycleCostBps > 2_000) {
    throw new Error("maxCycleCostBps must be between 1 and 2000");
  }
  for (const [label, value] of [
    ["approvalGasLimit", input.policy.approvalGasLimit],
    ["payoutBatchGasLimit", input.policy.payoutBatchGasLimit],
    ["maxFeePerGas", input.policy.maxFeePerGas],
  ] as const) {
    assertUint256(value, label);
    if (value === 0n) throw new Error(`${label} must be positive`);
  }
  let batchCount = 0;
  for (const [index, count] of input.nonzeroPayoutCounts.entries()) {
    if (!Number.isSafeInteger(count) || count < 0 || count > 10_000_000) throw new Error(`nonzeroPayoutCounts[${index}] is invalid`);
    batchCount += Math.ceil(count / 32);
  }
  let buyGas = 0n;
  for (const [index, gas] of input.policy.buyGasLimits.entries()) {
    assertUint256(gas, `buyGasLimits[${index}]`);
    if (gas === 0n) throw new Error(`buyGasLimits[${index}] must be positive`);
    buyGas += gas;
  }
  const boundedGasUnits = input.policy.approvalGasLimit * 10n + buyGas + input.policy.payoutBatchGasLimit * BigInt(batchCount);
  assertUint256(boundedGasUnits, "boundedGasUnits");
  const estimatedGasCost = boundedGasUnits * input.policy.maxFeePerGas;
  assertUint256(estimatedGasCost, "estimatedGasCost");
  const requiredNativeReserve = ceilDiv(estimatedGasCost * BigInt(input.policy.safetyBps), 10_000n);
  const maxEconomicGasCost = input.cycleWeth * BigInt(input.policy.maxCycleCostBps) / 10_000n;
  const reasons: string[] = [];
  if (input.nativeGasBalance < requiredNativeReserve) {
    reasons.push(`native gas reserve is below the ${input.policy.safetyBps} bps safety-adjusted bounded estimate`);
  }
  if (requiredNativeReserve > maxEconomicGasCost) {
    reasons.push(`bounded gas cost exceeds the configured ${input.policy.maxCycleCostBps} bps of the WETH cycle budget`);
  }
  return Object.freeze({
    passed: reasons.length === 0,
    cycleWeth: input.cycleWeth,
    batchCount,
    boundedGasUnits,
    estimatedGasCost,
    requiredNativeReserve,
    maxEconomicGasCost,
    reasons: Object.freeze(reasons),
  });
}

export function assertCycleGasGate(gate: CycleGasGate): void {
  if (!gate.passed) throw new Error(`cycle gas gate failed: ${gate.reasons.join("; ")}`);
}

export function observeFundingBalance(
  state: FundingLedgerState,
  rawObservation: FundingObservation,
  debit?: AuthorizedFundingDebit,
): FundingLedgerState {
  assertReconciled(state);
  const observation = normalizeObservation(rawObservation, "observation");
  if (observation.blockNumber <= state.observation.blockNumber) {
    throw new Error("funding observations must advance to a newer finalized block");
  }

  let authorizedDebit = 0n;
  let availableWeth = state.availableWeth;
  let confirmedPurchaseInputs = state.confirmedPurchaseInputs;
  let documentedOutflows = state.documentedOutflows;
  let reservations = [...state.reservations];

  if (debit !== undefined) {
    assertUint256(debit.amount, "authorized debit amount");
    if (debit.amount === 0n) throw new Error("authorized debit amount must be positive");
    authorizedDebit = debit.amount;
    if (debit.kind === "purchase") {
      assertUint256(debit.cycleId, "purchase cycleId");
      const token = normalizeAddress(debit.token, "purchase token");
      const reservationIndex = reservations.findIndex((entry) => entry.cycleId === debit.cycleId);
      if (reservationIndex < 0) throw new Error(`cycle ${debit.cycleId} has no funding reservation`);
      const reservation = reservations[reservationIndex]!;
      if (!reservation.tokens.includes(token)) throw new Error(`${token} is not reserved for cycle ${debit.cycleId}`);
      if (reservation.confirmedTokens.includes(token)) throw new Error(`purchase for ${token} is already confirmed`);
      if (debit.amount !== reservation.perLegInput) throw new Error("purchase debit must equal the reserved per-leg input");
      if (reservation.remainingReserved < debit.amount) throw new Error("purchase debit exceeds remaining cycle reservation");
      reservations[reservationIndex] = cloneReservation({
        ...reservation,
        remainingReserved: reservation.remainingReserved - debit.amount,
        confirmedTokens: [...reservation.confirmedTokens, token].sort(compareAddress),
      });
      confirmedPurchaseInputs += debit.amount;
    } else {
      if (!/^[a-zA-Z0-9][a-zA-Z0-9._:-]{0,127}$/.test(debit.reference)) {
        throw new Error("documented outflow reference is invalid");
      }
      if (debit.amount > availableWeth) throw new Error("documented outflow exceeds unreserved available WETH");
      availableWeth -= debit.amount;
      documentedOutflows += debit.amount;
    }
  }

  const externalDelta = observation.balance + authorizedDebit - state.observation.balance;
  if (externalDelta < 0n) {
    throw new Error(`unexplained WETH debit of ${-externalDelta} wei`);
  }
  availableWeth += externalDelta;
  const next = freezeState({
    ...state,
    observation,
    confirmedReceived: state.confirmedReceived + externalDelta,
    confirmedPurchaseInputs,
    documentedOutflows,
    availableWeth,
    reservations,
  });
  assertReconciled(next);
  return next;
}
