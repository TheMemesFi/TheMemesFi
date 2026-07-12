import {compareAddress, normalizeAddress, ZERO_ADDRESS} from "./hex.ts";
import type {
  Address,
  ChainReader,
  FrozenHolderSnapshot,
  HolderBalance,
  HolderState,
  RewardAllocationPlan,
  RewardOutput,
  SnapshotExclusionPolicy,
  TokenAllocation,
} from "./types.ts";

function freezeList<T extends object>(values: readonly T[]): readonly Readonly<T>[] {
  for (const value of values) Object.freeze(value);
  return Object.freeze([...values]);
}

export function freezeHolderSnapshotUnchecked(
  cycleId: string,
  state: HolderState,
  exclusions: readonly string[],
): FrozenHolderSnapshot {
  if (!/^[a-zA-Z0-9][a-zA-Z0-9._:-]{0,127}$/.test(cycleId)) throw new Error("cycleId is invalid");
  const exclusionSet = new Set<Address>([ZERO_ADDRESS]);
  for (let index = 0; index < exclusions.length; index += 1) {
    exclusionSet.add(normalizeAddress(exclusions[index], `exclusions[${index}]`));
  }
  const normalizedExclusions = [...exclusionSet].sort(compareAddress);
  const holders: HolderBalance[] = [];
  let eligibleSupply = 0n;
  for (const [account, balance] of state.balances) {
    if (balance <= 0n) throw new Error("snapshot source has a nonpositive holder balance");
    if (exclusionSet.has(account)) continue;
    holders.push({account, balance});
    eligibleSupply += balance;
  }
  holders.sort((left, right) => compareAddress(left.account, right.account));
  if (eligibleSupply === 0n) throw new Error("snapshot has no eligible supply");
  if (holders.length === 0) throw new Error("snapshot has no eligible holders");
  const snapshot: FrozenHolderSnapshot = {
    version: 1,
    cycleId,
    chainId: state.chainId,
    token: state.token,
    blockNumber: state.cursor.number,
    blockHash: state.cursor.hash,
    totalSupply: state.trackedSupply,
    eligibleSupply,
    exclusions: Object.freeze(normalizedExclusions),
    holders: freezeList(holders) as readonly HolderBalance[],
  };
  return Object.freeze(snapshot);
}

export async function reconcileAndFreezeHolderSnapshot(
  cycleId: string,
  state: HolderState,
  exclusionPolicy: SnapshotExclusionPolicy,
  reader: ChainReader,
  balanceConcurrency = 8,
): Promise<FrozenHolderSnapshot> {
  if (!state.snapshotReady) {
    throw new Error("holder index is still catching up and cannot produce a reward snapshot");
  }
  const validatedExclusions = validateExclusionPolicy(exclusionPolicy);
  if (!Number.isSafeInteger(balanceConcurrency) || balanceConcurrency < 1 || balanceConcurrency > 32) {
    throw new Error("balanceConcurrency must be an integer between 1 and 32");
  }
  const before = await reader.getBlock(state.cursor.number);
  if (before === null || before.number !== state.cursor.number || before.hash !== state.cursor.hash) {
    throw new Error("snapshot cursor block hash does not match the live chain before balance reconciliation");
  }
  const candidates = [...state.balances.entries()].sort(([left], [right]) => compareAddress(left, right));
  let nextIndex = 0;
  let mismatch: Error | null = null;
  const workers = Array.from({length: Math.min(balanceConcurrency, Math.max(candidates.length, 1))}, async () => {
    while (mismatch === null) {
      const index = nextIndex;
      nextIndex += 1;
      const candidate = candidates[index];
      if (candidate === undefined) return;
      const [account, expected] = candidate;
      const actual = await reader.getBalanceOf(state.token, account, state.cursor.number);
      if (actual < 0n) {
        mismatch = new Error(`negative onchain balance returned for ${account}`);
        return;
      }
      if (actual !== expected) {
        mismatch = new Error(`onchain balance mismatch for ${account}: expected ${expected}, received ${actual}`);
        return;
      }
    }
  });
  await Promise.all(workers);
  if (mismatch !== null) throw mismatch;
  const totalSupply = await reader.getTotalSupply(state.token, state.cursor.number);
  if (totalSupply !== state.trackedSupply) {
    throw new Error(`snapshot totalSupply mismatch: expected ${state.trackedSupply}, received ${totalSupply}`);
  }
  const after = await reader.getBlock(state.cursor.number);
  if (after === null || after.number !== state.cursor.number || after.hash !== state.cursor.hash || after.hash !== before.hash) {
    throw new Error("snapshot cursor block hash changed during balance reconciliation");
  }
  return freezeHolderSnapshotUnchecked(cycleId, state, validatedExclusions);
}

function validateExclusionPolicy(policy: SnapshotExclusionPolicy): readonly Address[] {
  if (typeof policy !== "object" || policy === null) throw new Error("snapshot exclusion policy is required");
  if (!Array.isArray(policy.burnAddresses) || policy.burnAddresses.length === 0) {
    throw new Error("at least one explicit burn-address exclusion is required");
  }
  if (!Array.isArray(policy.poolAddresses) || policy.poolAddresses.length === 0) {
    throw new Error("at least one explicit pool-address exclusion is required");
  }
  if (policy.additionalAddresses !== undefined && !Array.isArray(policy.additionalAddresses)) {
    throw new Error("additionalAddresses must be an array when provided");
  }
  const required: {label: string; value: string}[] = [
    {label: "operator", value: policy.operator},
    {label: "payout", value: policy.payout},
    ...policy.burnAddresses.map((value, index) => ({label: `burnAddresses[${index}]`, value})),
    ...policy.poolAddresses.map((value, index) => ({label: `poolAddresses[${index}]`, value})),
    ...(policy.additionalAddresses ?? []).map((value, index) => ({label: `additionalAddresses[${index}]`, value})),
  ];
  const normalized = required.map(({label, value}) => {
    const address = normalizeAddress(value, label);
    if (address === ZERO_ADDRESS) throw new Error(`${label} must be a nonzero explicit exclusion`);
    return address;
  });
  return normalized;
}

export function allocateActualOutputs(
  snapshot: FrozenHolderSnapshot,
  outputs: readonly RewardOutput[],
): RewardAllocationPlan {
  if (outputs.length !== 10) throw new Error("exactly ten reward-token outputs are required");
  if (snapshot.eligibleSupply <= 0n) throw new Error("eligible supply must be positive");
  const normalized = outputs.map((output, index) => {
    const token = normalizeAddress(output.token, `outputs[${index}].token`);
    if (token === ZERO_ADDRESS) throw new Error("reward token cannot be the zero address");
    if (output.actualOutput < 0n) throw new Error("actual reward output cannot be negative");
    return {token, actualOutput: output.actualOutput};
  }).sort((left, right) => compareAddress(left.token, right.token));
  for (let index = 1; index < normalized.length; index += 1) {
    if (normalized[index - 1]!.token === normalized[index]!.token) {
      throw new Error(`duplicate reward token ${normalized[index]!.token}`);
    }
  }

  const tokens: TokenAllocation[] = normalized.map((output) => {
    let distributed = 0n;
    const payouts = snapshot.holders.flatMap((holder) => {
      const amount = output.actualOutput * holder.balance / snapshot.eligibleSupply;
      if (amount === 0n) return [];
      distributed += amount;
      return [{holder: holder.account, amount}];
    });
    const allocation: TokenAllocation = {
      token: output.token,
      actualOutput: output.actualOutput,
      distributed,
      dust: output.actualOutput - distributed,
      payouts: freezeList(payouts) as TokenAllocation["payouts"],
    };
    return Object.freeze(allocation);
  });

  const plan: RewardAllocationPlan = {
    version: 1,
    cycleId: snapshot.cycleId,
    chainId: snapshot.chainId,
    metfToken: snapshot.token,
    snapshotBlock: snapshot.blockNumber,
    snapshotBlockHash: snapshot.blockHash,
    eligibleSupply: snapshot.eligibleSupply,
    holderCount: snapshot.holders.length,
    tokens: Object.freeze(tokens),
  };
  return Object.freeze(plan);
}
