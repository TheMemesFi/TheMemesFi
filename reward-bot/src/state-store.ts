import {randomUUID} from "node:crypto";
import {mkdir, open, readFile, rename, unlink} from "node:fs/promises";
import {basename, dirname, join} from "node:path";

import {assertHex32, compareAddress, normalizeAddress} from "./hex.ts";
import type {Address, HolderState, HolderStateStore} from "./types.ts";

interface PersistedHolderState {
  readonly version: 1;
  readonly chainId: string;
  readonly token: string;
  readonly creationBlock: string;
  readonly cursor: {
    readonly number: string;
    readonly hash: string;
  };
  readonly trackedSupply: string;
  readonly snapshotReady: boolean;
  readonly balances: readonly {
    readonly account: string;
    readonly balance: string;
  }[];
}

function parseDecimal(value: unknown, label: string): bigint {
  if (typeof value !== "string" || !/^(?:0|[1-9][0-9]*)$/.test(value)) {
    throw new Error(`${label} must be a canonical unsigned decimal string`);
  }
  return BigInt(value);
}

function parsePersisted(value: unknown): HolderState {
  if (typeof value !== "object" || value === null) throw new Error("holder state must be an object");
  const raw = value as Partial<PersistedHolderState>;
  if (raw.version !== 1) throw new Error("unsupported holder state version");
  if (typeof raw.cursor !== "object" || raw.cursor === null) throw new Error("holder state cursor is missing");
  if (!Array.isArray(raw.balances)) throw new Error("holder state balances must be an array");

  const chainId = parseDecimal(raw.chainId, "state.chainId");
  const creationBlock = parseDecimal(raw.creationBlock, "state.creationBlock");
  const cursorNumber = parseDecimal(raw.cursor.number, "state.cursor.number");
  const trackedSupply = parseDecimal(raw.trackedSupply, "state.trackedSupply");
  if (typeof raw.snapshotReady !== "boolean") throw new Error("state.snapshotReady must be boolean");
  if (chainId === 0n) throw new Error("state.chainId must be positive");
  if (cursorNumber < creationBlock) throw new Error("state cursor predates creation block");

  const balances = new Map<Address, bigint>();
  let previous: Address | null = null;
  let summed = 0n;
  for (let index = 0; index < raw.balances.length; index += 1) {
    const entry = raw.balances[index];
    if (typeof entry !== "object" || entry === null) throw new Error(`state.balances[${index}] must be an object`);
    const account = normalizeAddress(entry.account, `state.balances[${index}].account`);
    const balance = parseDecimal(entry.balance, `state.balances[${index}].balance`);
    if (balance === 0n) throw new Error("persisted zero balances are forbidden");
    if (previous !== null && compareAddress(previous, account) >= 0) {
      throw new Error("persisted balances must be strictly address-sorted and unique");
    }
    previous = account;
    balances.set(account, balance);
    summed += balance;
  }
  if (summed !== trackedSupply) throw new Error("persisted balances do not reconcile with tracked supply");

  return {
    version: 1,
    chainId,
    token: normalizeAddress(raw.token, "state.token"),
    creationBlock,
    cursor: {
      number: cursorNumber,
      hash: assertHex32(raw.cursor.hash, "state.cursor.hash"),
    },
    trackedSupply,
    balances,
    snapshotReady: raw.snapshotReady,
  };
}

function serialize(state: HolderState): string {
  if (typeof state.snapshotReady !== "boolean") {
    throw new Error("state.snapshotReady must be explicit before persistence");
  }
  const balances = [...state.balances.entries()]
    .filter(([, balance]) => balance > 0n)
    .sort(([left], [right]) => compareAddress(left, right))
    .map(([account, balance]) => ({account, balance: balance.toString()}));
  const persisted: PersistedHolderState = {
    version: 1,
    chainId: state.chainId.toString(),
    token: state.token,
    creationBlock: state.creationBlock.toString(),
    cursor: {number: state.cursor.number.toString(), hash: state.cursor.hash},
    trackedSupply: state.trackedSupply.toString(),
    snapshotReady: state.snapshotReady,
    balances,
  };
  return `${JSON.stringify(persisted, null, 2)}\n`;
}

export class AtomicFileStateStore implements HolderStateStore {
  readonly #path: string;

  constructor(path: string) {
    if (path.trim() === "") throw new Error("state path cannot be empty");
    this.#path = path;
  }

  async load(): Promise<HolderState | null> {
    let body: string;
    try {
      body = await readFile(this.#path, "utf8");
    } catch (error) {
      if ((error as NodeJS.ErrnoException).code === "ENOENT") return null;
      throw error;
    }
    let parsed: unknown;
    try {
      parsed = JSON.parse(body) as unknown;
    } catch (error) {
      throw new Error("holder state is not valid JSON", {cause: error});
    }
    return parsePersisted(parsed);
  }

  async save(state: HolderState): Promise<void> {
    const directory = dirname(this.#path);
    await mkdir(directory, {recursive: true, mode: 0o700});
    const temporary = join(directory, `.${basename(this.#path)}.${process.pid}.${randomUUID()}.tmp`);
    let created = false;
    try {
      const handle = await open(temporary, "wx", 0o600);
      created = true;
      try {
        await handle.writeFile(serialize(state), "utf8");
        await handle.sync();
      } finally {
        await handle.close();
      }
      await rename(temporary, this.#path);
      created = false;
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

export class MemoryStateStore implements HolderStateStore {
  #state: HolderState | null = null;

  async load(): Promise<HolderState | null> {
    return this.#state === null ? null : cloneHolderState(this.#state);
  }

  async save(state: HolderState): Promise<void> {
    this.#state = cloneHolderState(state);
  }
}

export function cloneHolderState(state: HolderState): HolderState {
  return {
    ...state,
    cursor: {...state.cursor},
    balances: new Map(state.balances),
  };
}
