import {createHash, randomUUID} from "node:crypto";
import {chmod, mkdir, open, readFile, rename, stat, unlink} from "node:fs/promises";
import {basename, dirname, join} from "node:path";

import {validateFundingLedgerState, type FundingLedgerState} from "./funding-ledger.ts";
import {assertHex32, compareAddress, normalizeAddress, ZERO_ADDRESS} from "./hex.ts";
import type {Address, Hex32} from "./types.ts";

const UINT256_MAX = (1n << 256n) - 1n;
export const MAX_TRACKED_REWARD_DUST_TOKENS = 256;

export interface RuntimeRewardDust {
  readonly token: Address;
  readonly amount: bigint;
}

export interface RuntimeLedgerState {
  readonly version: 1;
  readonly activeCycleId: bigint | null;
  readonly lastCompletedCycleId: bigint | null;
  readonly rewardDust: readonly RuntimeRewardDust[];
  readonly funding: FundingLedgerState;
}

export interface StoredRuntimeLedger {
  readonly contentHash: Hex32;
  readonly state: RuntimeLedgerState;
}

type Canonical = null | boolean | number | string | Canonical[] | {[key: string]: Canonical};

function canonicalize(value: unknown): Canonical {
  if (value === null || typeof value === "boolean" || typeof value === "string") return value;
  if (typeof value === "number") {
    if (!Number.isSafeInteger(value)) throw new Error("runtime ledger contains a non-integer number");
    return value;
  }
  if (typeof value === "bigint") {
    if (value < 0n || value > UINT256_MAX) throw new Error("runtime ledger bigint is outside uint256");
    return {$uint256: value.toString()};
  }
  if (Array.isArray(value)) return value.map(canonicalize);
  if (typeof value === "object" && value !== null) {
    const result: {[key: string]: Canonical} = {};
    for (const key of Object.keys(value as Record<string, unknown>).sort()) {
      const child = (value as Record<string, unknown>)[key];
      if (child !== undefined) result[key] = canonicalize(child);
    }
    return result;
  }
  throw new Error("runtime ledger contains an unsupported value");
}

function revive(value: unknown): unknown {
  if (Array.isArray(value)) return value.map(revive);
  if (typeof value !== "object" || value === null) return value;
  const entries = Object.entries(value as Record<string, unknown>);
  if (entries.length === 1 && entries[0]![0] === "$uint256") {
    const decimal = entries[0]![1];
    if (typeof decimal !== "string" || !/^(?:0|[1-9][0-9]*)$/.test(decimal)) {
      throw new Error("runtime ledger contains an invalid uint256 marker");
    }
    const parsed = BigInt(decimal);
    if (parsed > UINT256_MAX) throw new Error("runtime ledger uint256 marker overflows");
    return parsed;
  }
  return Object.fromEntries(entries.map(([key, child]) => [key, revive(child)]));
}

function sha256(payload: string): Hex32 {
  return `0x${createHash("sha256").update(payload).digest("hex")}` as Hex32;
}

function validateRewardDustEntries(input: readonly RuntimeRewardDust[]): readonly RuntimeRewardDust[] {
  if (!Array.isArray(input) || input.length > MAX_TRACKED_REWARD_DUST_TOKENS) {
    throw new Error(`runtime reward dust must contain at most ${MAX_TRACKED_REWARD_DUST_TOKENS} tokens`);
  }
  const rewardDust = input.map((entry, index): RuntimeRewardDust => {
    const token = normalizeAddress(entry.token, `rewardDust[${index}].token`);
    if (token === ZERO_ADDRESS) throw new Error("reward dust token cannot be zero");
    if (entry.amount <= 0n || entry.amount > UINT256_MAX) throw new Error("tracked reward dust must be positive uint256");
    return Object.freeze({token, amount: entry.amount});
  }).sort((left, right) => compareAddress(left.token, right.token));
  if (new Set(rewardDust.map((entry) => entry.token)).size !== rewardDust.length) {
    throw new Error("runtime reward dust contains a duplicate token");
  }
  return Object.freeze(rewardDust);
}

export function validateRuntimeLedgerState(input: RuntimeLedgerState): RuntimeLedgerState {
  if (input.version !== 1) throw new Error("runtime ledger version is invalid");
  const funding = validateFundingLedgerState(input.funding);
  for (const [label, value] of [
    ["activeCycleId", input.activeCycleId],
    ["lastCompletedCycleId", input.lastCompletedCycleId],
  ] as const) {
    if (value !== null && (value <= 0n || value > UINT256_MAX)) throw new Error(`${label} must be positive or null`);
  }
  if (input.activeCycleId !== null && input.lastCompletedCycleId !== null
    && input.activeCycleId <= input.lastCompletedCycleId) {
    throw new Error("active cycle must advance beyond the last completed cycle");
  }
  if (input.lastCompletedCycleId !== null && funding.lastClosedCycleId !== null
    && input.lastCompletedCycleId > funding.lastClosedCycleId) {
    throw new Error("completed payout cycle cannot exceed the last closed funding cycle");
  }
  if (funding.reservations.length === 1 && input.activeCycleId !== funding.reservations[0]!.cycleId) {
    throw new Error("active funding reservation must belong to the active cycle");
  }
  const rewardDust = validateRewardDustEntries(input.rewardDust);
  return Object.freeze({
    version: 1,
    activeCycleId: input.activeCycleId,
    lastCompletedCycleId: input.lastCompletedCycleId,
    rewardDust: Object.freeze(rewardDust),
    funding,
  });
}

export function mergeRuntimeRewardDust(
  existing: readonly RuntimeRewardDust[],
  completedCycle: readonly {readonly token: string; readonly amount: bigint}[],
): readonly RuntimeRewardDust[] {
  if (completedCycle.length !== 10) throw new Error("completed-cycle dust must bind exactly ten reward tokens");
  const current = new Map<Address, bigint>(
    validateRewardDustEntries(existing).map((entry) => [entry.token, entry.amount]),
  );
  const seen = new Set<Address>();
  for (const [index, entry] of completedCycle.entries()) {
    const token = normalizeAddress(entry.token, `completedCycle[${index}].token`);
    if (token === ZERO_ADDRESS || seen.has(token)) throw new Error("completed-cycle dust tokens must be unique and nonzero");
    if (entry.amount < 0n || entry.amount > UINT256_MAX) throw new Error("completed-cycle dust must be uint256");
    seen.add(token);
    if (entry.amount === 0n) current.delete(token);
    else current.set(token, entry.amount);
  }
  if (current.size > MAX_TRACKED_REWARD_DUST_TOKENS) {
    throw new Error(`reward dust registry exceeds ${MAX_TRACKED_REWARD_DUST_TOKENS} tracked tokens`);
  }
  return Object.freeze([...current.entries()]
    .map(([token, amount]) => Object.freeze({token, amount}))
    .sort((left, right) => compareAddress(left.token, right.token)));
}

export function rewardCarryForTokens(
  rewardDust: readonly RuntimeRewardDust[],
  tokens: readonly string[],
): readonly RuntimeRewardDust[] {
  if (tokens.length !== 10) throw new Error("reward carry requires exactly ten active tokens");
  const validated = new Map(validateRewardDustEntries(rewardDust).map((entry) => [entry.token, entry.amount]));
  const seen = new Set<Address>();
  return Object.freeze(tokens.map((value, index) => {
    const token = normalizeAddress(value, `tokens[${index}]`);
    if (token === ZERO_ADDRESS || seen.has(token)) throw new Error("active reward tokens must be unique and nonzero");
    seen.add(token);
    return Object.freeze({token, amount: validated.get(token) ?? 0n});
  }));
}

async function writeAtomicPrivate(path: string, body: string): Promise<void> {
  const directory = dirname(path);
  await mkdir(directory, {recursive: true, mode: 0o700});
  await chmod(directory, 0o700);
  const temporary = join(directory, `.${basename(path)}.${process.pid}.${randomUUID()}.tmp`);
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
    await rename(temporary, path);
    created = false;
    await chmod(path, 0o600);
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

export class AtomicRuntimeLedgerStore {
  readonly #path: string;
  readonly #historyDirectory: string;

  constructor(path: string, historyDirectory = join(dirname(path), "ledger-history")) {
    if (path.trim() === "" || historyDirectory.trim() === "") throw new Error("runtime ledger paths cannot be empty");
    this.#path = path;
    this.#historyDirectory = historyDirectory;
  }

  async load(): Promise<StoredRuntimeLedger | null> {
    let body: string;
    try {
      const metadata = await stat(this.#path);
      if (!metadata.isFile() || (metadata.mode & 0o077) !== 0) {
        throw new Error("runtime ledger must be a private regular file");
      }
      body = await readFile(this.#path, "utf8");
    } catch (error) {
      if ((error as NodeJS.ErrnoException).code === "ENOENT") return null;
      throw error;
    }
    const envelope = JSON.parse(body) as {schema?: unknown; contentHash?: unknown; payload?: unknown};
    if (envelope.schema !== "thememes.runtime-ledger.v1") throw new Error("runtime ledger schema is invalid");
    const contentHash = assertHex32(envelope.contentHash, "runtime ledger contentHash");
    const payload = JSON.stringify(envelope.payload);
    if (sha256(payload) !== contentHash) throw new Error("runtime ledger content hash mismatch");
    const state = validateRuntimeLedgerState(revive(envelope.payload) as RuntimeLedgerState);
    if (JSON.stringify(canonicalize(state)) !== payload) throw new Error("runtime ledger payload is not canonical");
    return Object.freeze({contentHash, state});
  }

  async save(input: RuntimeLedgerState): Promise<Hex32> {
    const state = validateRuntimeLedgerState(input);
    const payload = JSON.stringify(canonicalize(state));
    const contentHash = sha256(payload);
    const body = `${JSON.stringify({
      schema: "thememes.runtime-ledger.v1",
      contentHash,
      payload: JSON.parse(payload) as unknown,
    }, null, 2)}\n`;

    await mkdir(this.#historyDirectory, {recursive: true, mode: 0o700});
    await chmod(this.#historyDirectory, 0o700);
    const historyPath = join(this.#historyDirectory, `${contentHash.slice(2)}.json`);
    try {
      const handle = await open(historyPath, "wx", 0o600);
      try {
        await handle.writeFile(body, "utf8");
        await handle.sync();
      } finally {
        await handle.close();
      }
    } catch (error) {
      if ((error as NodeJS.ErrnoException).code !== "EEXIST") throw error;
      if (await readFile(historyPath, "utf8") !== body) throw new Error("runtime ledger history hash collision");
    }
    await writeAtomicPrivate(this.#path, body);
    return contentHash;
  }
}
