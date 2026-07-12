import {compareAddress, normalizeAddress, ZERO_ADDRESS} from "./hex.ts";
import {encodeAbiParameters, keccak256} from "viem";
import type {Address, Hex32, RewardAllocationPlan} from "./types.ts";

export const MAX_BATCH_RECIPIENTS = 32;
const UINT256_MAX = (1n << 256n) - 1n;
const APPROVE_SELECTOR = "095ea7b3";
const PUSH_BATCH_SELECTOR = "04837eb3";

export interface EncodedCall {
  readonly to: Address;
  readonly value: 0n;
  readonly data: `0x${string}`;
  readonly selector: `0x${string}`;
  readonly functionName: "approve" | "pushBatch";
}

export interface BatchReplayCheck {
  readonly payoutContract: Address;
  readonly sender: Address;
  readonly cycleId: bigint;
  readonly token: Address;
  readonly recipients: readonly Address[];
  readonly amounts: readonly bigint[];
}

export interface DirectPayoutBatch {
  readonly token: Address;
  readonly batchIndex: number;
  readonly recipients: readonly Address[];
  readonly amounts: readonly bigint[];
  readonly totalAmount: bigint;
  readonly batchId: Hex32;
  readonly pushCall: EncodedCall;
  readonly replay: BatchReplayCheck;
}

export function computeDirectBatchId(input: BatchReplayCheck & {readonly chainId: bigint}): Hex32 {
  assertUint256(input.chainId, "chainId");
  if (input.chainId === 0n) throw new Error("chainId must be greater than zero");
  return keccak256(encodeAbiParameters(
    [
      {type: "uint256"},
      {type: "address"},
      {type: "address"},
      {type: "uint256"},
      {type: "address"},
      {type: "address[]"},
      {type: "uint256[]"},
    ],
    [
      input.chainId,
      input.payoutContract,
      input.sender,
      input.cycleId,
      input.token,
      [...input.recipients],
      [...input.amounts],
    ],
  )) as Hex32;
}

export interface DirectTokenBatchPlan {
  readonly token: Address;
  readonly actualOutput: bigint;
  readonly approvalAmount: bigint;
  readonly dust: bigint;
  readonly approvalCall: EncodedCall;
  readonly batches: readonly DirectPayoutBatch[];
  readonly resetAllowanceCall: EncodedCall;
}

export interface DirectBatchPlan {
  readonly version: 1;
  readonly chainId: bigint;
  readonly cycleId: bigint;
  readonly manifestCycleLabel: string;
  readonly operator: Address;
  readonly payoutContract: Address;
  readonly snapshotBlock: bigint;
  readonly snapshotBlockHash: `0x${string}`;
  readonly holderCount: number;
  readonly tokens: readonly DirectTokenBatchPlan[];
  readonly totalBatchCount: number;
}

function assertUint256(value: bigint, label: string): void {
  if (value < 0n || value > UINT256_MAX) throw new Error(`${label} must be uint256`);
}

function word(value: bigint, label: string): string {
  assertUint256(value, label);
  return value.toString(16).padStart(64, "0");
}

function addressWord(value: Address): string {
  return value.slice(2).padStart(64, "0");
}

export function encodeApprove(spenderInput: string, amount: bigint): `0x${string}` {
  const spender = normalizeAddress(spenderInput, "approval spender");
  if (spender === ZERO_ADDRESS) throw new Error("approval spender cannot be zero");
  return `0x${APPROVE_SELECTOR}${addressWord(spender)}${word(amount, "approval amount")}`;
}

export function encodePushBatch(
  cycleId: bigint,
  tokenInput: string,
  recipientsInput: readonly string[],
  amounts: readonly bigint[],
): `0x${string}` {
  assertUint256(cycleId, "cycleId");
  const token = normalizeAddress(tokenInput, "batch token");
  if (token === ZERO_ADDRESS) throw new Error("batch token cannot be zero");
  if (recipientsInput.length === 0 || recipientsInput.length > MAX_BATCH_RECIPIENTS) {
    throw new Error(`batch must contain 1..${MAX_BATCH_RECIPIENTS} recipients`);
  }
  if (recipientsInput.length !== amounts.length) throw new Error("batch recipients and amounts length mismatch");
  const recipients = recipientsInput.map((entry, index) => normalizeAddress(entry, `recipients[${index}]`));
  for (let index = 0; index < recipients.length; index += 1) {
    if (recipients[index] === ZERO_ADDRESS) throw new Error(`recipients[${index}] cannot be zero`);
    if (index > 0 && compareAddress(recipients[index - 1]!, recipients[index]!) >= 0) {
      throw new Error("batch recipients must be strictly address-sorted and unique");
    }
    assertUint256(amounts[index]!, `amounts[${index}]`);
    if (amounts[index] === 0n) throw new Error(`amounts[${index}] must be positive`);
  }
  const recipientsOffset = 4n * 32n;
  const amountsOffset = recipientsOffset + BigInt(1 + recipients.length) * 32n;
  const encodedRecipients = `${word(BigInt(recipients.length), "recipient count")}${recipients.map(addressWord).join("")}`;
  const encodedAmounts = `${word(BigInt(amounts.length), "amount count")}${amounts.map((amount, index) => word(amount, `amounts[${index}]`)).join("")}`;
  return `0x${PUSH_BATCH_SELECTOR}${word(cycleId, "cycleId")}${addressWord(token)}${word(recipientsOffset, "recipients offset")}${word(amountsOffset, "amounts offset")}${encodedRecipients}${encodedAmounts}`;
}

function encodedCall(
  to: Address,
  data: `0x${string}`,
  functionName: EncodedCall["functionName"],
): EncodedCall {
  return Object.freeze({to, value: 0n, data, selector: data.slice(0, 10) as `0x${string}`, functionName});
}

export function buildDirectBatchPlan(input: {
  readonly cycleId: bigint;
  readonly operator: string;
  readonly payoutContract: string;
  readonly allocation: RewardAllocationPlan;
}): DirectBatchPlan {
  assertUint256(input.cycleId, "cycleId");
  if (input.cycleId === 0n) throw new Error("cycleId must be greater than zero");
  if (input.allocation.cycleId !== `cycle-${input.cycleId}`) {
    throw new Error(`allocation cycle label must equal cycle-${input.cycleId}`);
  }
  const operator = normalizeAddress(input.operator, "operator");
  const payoutContract = normalizeAddress(input.payoutContract, "payoutContract");
  if (operator === ZERO_ADDRESS || payoutContract === ZERO_ADDRESS) throw new Error("operator and payout contract must be nonzero");
  if (input.allocation.tokens.length !== 10) throw new Error("direct payout plan requires exactly ten token allocations");

  let previousToken: Address | null = null;
  let totalBatchCount = 0;
  const tokens = input.allocation.tokens.map((rawToken, tokenIndex): DirectTokenBatchPlan => {
    const token = normalizeAddress(rawToken.token, `allocation.tokens[${tokenIndex}].token`);
    if (token === ZERO_ADDRESS) throw new Error("reward token cannot be zero");
    if (previousToken !== null && compareAddress(previousToken, token) >= 0) {
      throw new Error("token allocations must be strictly address-sorted and unique");
    }
    previousToken = token;
    assertUint256(rawToken.actualOutput, "actual output");
    assertUint256(rawToken.distributed, "distributed output");
    assertUint256(rawToken.dust, "dust");
    if (rawToken.distributed + rawToken.dust !== rawToken.actualOutput) {
      throw new Error(`allocation for ${token} does not reconcile actual output`);
    }
    let previousHolder: Address | null = null;
    let payoutTotal = 0n;
    const payouts = rawToken.payouts.map((entry, payoutIndex) => {
      const holder = normalizeAddress(entry.holder, `payouts[${payoutIndex}].holder`);
      if (holder === ZERO_ADDRESS) throw new Error("payout holder cannot be zero");
      if (previousHolder !== null && compareAddress(previousHolder, holder) >= 0) {
        throw new Error("payouts must be strictly address-sorted and unique");
      }
      previousHolder = holder;
      assertUint256(entry.amount, `payouts[${payoutIndex}].amount`);
      if (entry.amount === 0n) throw new Error("payout amount must be positive");
      payoutTotal += entry.amount;
      assertUint256(payoutTotal, "payout total");
      return Object.freeze({holder, amount: entry.amount});
    });
    if (payoutTotal !== rawToken.distributed) throw new Error(`payout sum for ${token} does not match distributed output`);
    if (payoutTotal === 0n) throw new Error(`token ${token} has no distributable output`);

    const batches: DirectPayoutBatch[] = [];
    for (let offset = 0; offset < payouts.length; offset += MAX_BATCH_RECIPIENTS) {
      const chunk = payouts.slice(offset, offset + MAX_BATCH_RECIPIENTS);
      const recipients = Object.freeze(chunk.map((entry) => entry.holder));
      const amounts = Object.freeze(chunk.map((entry) => entry.amount));
      const totalAmount = amounts.reduce((sum, amount) => sum + amount, 0n);
      const pushCall = encodedCall(
        payoutContract,
        encodePushBatch(input.cycleId, token, recipients, amounts),
        "pushBatch",
      );
      const replay: BatchReplayCheck = Object.freeze({
        payoutContract,
        sender: operator,
        cycleId: input.cycleId,
        token,
        recipients,
        amounts,
      });
      const batchId = computeDirectBatchId({...replay, chainId: input.allocation.chainId});
      batches.push(Object.freeze({token, batchIndex: batches.length, recipients, amounts, totalAmount, batchId, pushCall, replay}));
    }
    totalBatchCount += batches.length;
    return Object.freeze({
      token,
      actualOutput: rawToken.actualOutput,
      approvalAmount: payoutTotal,
      dust: rawToken.dust,
      approvalCall: encodedCall(token, encodeApprove(payoutContract, payoutTotal), "approve"),
      batches: Object.freeze(batches),
      resetAllowanceCall: encodedCall(token, encodeApprove(payoutContract, 0n), "approve"),
    });
  });

  return Object.freeze({
    version: 1,
    chainId: input.allocation.chainId,
    cycleId: input.cycleId,
    manifestCycleLabel: input.allocation.cycleId,
    operator,
    payoutContract,
    snapshotBlock: input.allocation.snapshotBlock,
    snapshotBlockHash: input.allocation.snapshotBlockHash,
    holderCount: input.allocation.holderCount,
    tokens: Object.freeze(tokens),
    totalBatchCount,
  });
}
