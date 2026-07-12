import {
  TRANSFER_TOPIC,
  ZERO_ADDRESS,
  addressFromTopic,
  assertHex32,
  normalizeAddress,
  parseQuantity,
  parseWord,
} from "./hex.ts";
import type {
  Address,
  BlockRef,
  ChainReader,
  HolderIndexerConfig,
  HolderState,
  HolderStateStore,
  RawTransferLog,
  SyncResult,
  TransferRecord,
} from "./types.ts";

export class LogRangeTooLargeError extends Error {
  constructor(message = "eth_getLogs range is too large") {
    super(message);
    this.name = "LogRangeTooLargeError";
  }
}

export class UnstableChainViewError extends Error {
  constructor(message: string) {
    super(message);
    this.name = "UnstableChainViewError";
  }
}

interface ValidatedConfig extends Omit<HolderIndexerConfig, "token" | "maxLogsPerSync"> {
  readonly token: Address;
  readonly maxLogsPerSync: number;
}

interface RequestBudget {
  used: number;
  readonly maximum: number;
  logs: number;
  readonly maximumLogs: number;
}

function validateConfig(config: HolderIndexerConfig): ValidatedConfig {
  if (config.chainId <= 0n) throw new Error("chainId must be positive");
  if (config.creationBlock < 0n) throw new Error("creationBlock cannot be negative");
  if (config.confirmationDepth < 1n) throw new Error("confirmationDepth must be at least one block");
  if (config.maxBlockRange < 1n || config.maxBlockRange > 100_000n) {
    throw new Error("maxBlockRange must be between 1 and 100000");
  }
  if (!Number.isSafeInteger(config.maxLogRequestsPerSync) || config.maxLogRequestsPerSync < 1) {
    throw new Error("maxLogRequestsPerSync must be a positive safe integer");
  }
  const maxLogsPerSync = config.maxLogsPerSync ?? 50_000;
  if (!Number.isSafeInteger(maxLogsPerSync) || maxLogsPerSync < 1 || maxLogsPerSync > 1_000_000) {
    throw new Error("maxLogsPerSync must be an integer between 1 and 1000000");
  }
  const token = normalizeAddress(config.token, "token");
  if (token === ZERO_ADDRESS) throw new Error("token cannot be the zero address");
  return {...config, token, maxLogsPerSync};
}

function requireArray(value: unknown, label: string): readonly unknown[] {
  if (!Array.isArray(value)) throw new Error(`${label} must be an array`);
  return value;
}

function decodeTransferLog(
  raw: RawTransferLog,
  token: Address,
  fromBlock: bigint,
  toBlock: bigint,
  target: BlockRef,
): TransferRecord {
  if (raw.removed !== false) throw new Error("Transfer log must explicitly report removed=false");
  if (normalizeAddress(raw.address, "log.address") !== token) throw new Error("Transfer log belongs to the wrong token");
  const blockNumber = parseQuantity(raw.blockNumber, "log.blockNumber");
  if (blockNumber < fromBlock || blockNumber > toBlock) throw new Error("Transfer log is outside the requested range");
  const blockHash = assertHex32(raw.blockHash, "log.blockHash");
  if (blockNumber === target.number && blockHash !== target.hash) {
    throw new UnstableChainViewError("target-block Transfer log has a different block hash");
  }
  const topics = requireArray(raw.topics, "log.topics");
  if (topics.length !== 3) throw new Error("Transfer log must have exactly three topics");
  if (assertHex32(topics[0], "log.topics[0]") !== TRANSFER_TOPIC) throw new Error("unexpected event topic");
  return {
    blockNumber,
    blockHash,
    transactionHash: assertHex32(raw.transactionHash, "log.transactionHash"),
    transactionIndex: parseQuantity(raw.transactionIndex, "log.transactionIndex"),
    logIndex: parseQuantity(raw.logIndex, "log.logIndex"),
    from: addressFromTopic(topics[1], "log.topics[1]"),
    to: addressFromTopic(topics[2], "log.topics[2]"),
    amount: parseWord(raw.data, "log.data"),
  };
}

function compareTransfers(left: TransferRecord, right: TransferRecord): number {
  if (left.blockNumber !== right.blockNumber) return left.blockNumber < right.blockNumber ? -1 : 1;
  if (left.transactionIndex !== right.transactionIndex) return left.transactionIndex < right.transactionIndex ? -1 : 1;
  if (left.logIndex !== right.logIndex) return left.logIndex < right.logIndex ? -1 : 1;
  return left.transactionHash < right.transactionHash ? -1 : left.transactionHash > right.transactionHash ? 1 : 0;
}

function validateOrderAndUniqueness(records: TransferRecord[]): TransferRecord[] {
  records.sort(compareTransfers);
  const events = new Map<string, TransferRecord>();
  const blockHashes = new Map<bigint, string>();
  const deduplicated: TransferRecord[] = [];
  for (const record of records) {
    const knownHash = blockHashes.get(record.blockNumber);
    if (knownHash !== undefined && knownHash !== record.blockHash) {
      throw new UnstableChainViewError(`Transfer logs disagree on block ${record.blockNumber}`);
    }
    blockHashes.set(record.blockNumber, record.blockHash);
    const eventId = `${record.transactionHash}:${record.logIndex}`;
    const previous = events.get(eventId);
    if (previous !== undefined) {
      const identical = previous.blockNumber === record.blockNumber
        && previous.blockHash === record.blockHash
        && previous.transactionHash === record.transactionHash
        && previous.transactionIndex === record.transactionIndex
        && previous.logIndex === record.logIndex
        && previous.from === record.from
        && previous.to === record.to
        && previous.amount === record.amount;
      if (identical) continue;
      throw new Error(`conflicting duplicate Transfer log ${eventId}`);
    }
    events.set(eventId, record);
    deduplicated.push(record);
  }
  return deduplicated;
}

function changeBalance(balances: Map<Address, bigint>, account: Address, delta: bigint): void {
  const current = balances.get(account) ?? 0n;
  const next = current + delta;
  if (next < 0n) throw new Error(`Transfer history underflows balance for ${account}`);
  if (next === 0n) balances.delete(account);
  else balances.set(account, next);
}

function applyTransfers(base: HolderState | null, records: readonly TransferRecord[]): {
  balances: Map<Address, bigint>;
  trackedSupply: bigint;
} {
  const balances = new Map(base?.balances ?? []);
  let trackedSupply = base?.trackedSupply ?? 0n;
  for (const record of records) {
    if (record.amount === 0n) continue;
    if (record.from === ZERO_ADDRESS && record.to === ZERO_ADDRESS) {
      throw new Error("nonzero Transfer from zero address to zero address is invalid");
    }
    if (record.from === record.to) {
      if (record.from !== ZERO_ADDRESS && (balances.get(record.from) ?? 0n) < record.amount) {
        throw new Error(`self-Transfer underflows balance for ${record.from}`);
      }
      continue;
    }
    if (record.from === ZERO_ADDRESS) trackedSupply += record.amount;
    else changeBalance(balances, record.from, -record.amount);

    if (record.to === ZERO_ADDRESS) {
      if (trackedSupply < record.amount) throw new Error("burn underflows tracked supply");
      trackedSupply -= record.amount;
    } else {
      changeBalance(balances, record.to, record.amount);
    }
  }
  return {balances, trackedSupply};
}

function sumBalances(balances: ReadonlyMap<Address, bigint>): bigint {
  let total = 0n;
  for (const balance of balances.values()) {
    if (balance <= 0n) throw new Error("holder state contains a nonpositive balance");
    total += balance;
  }
  return total;
}

function isRangeTooLarge(error: unknown): boolean {
  if (error instanceof LogRangeTooLargeError) return true;
  if (typeof error === "object" && error !== null && "kind" in error) {
    return (error as {kind?: unknown}).kind === "range-too-large";
  }
  return false;
}

export class HolderIndexer {
  readonly #config: ValidatedConfig;
  readonly #reader: ChainReader;
  readonly #store: HolderStateStore;

  constructor(config: HolderIndexerConfig, reader: ChainReader, store: HolderStateStore) {
    this.#config = validateConfig(config);
    this.#reader = reader;
    this.#store = store;
  }

  async syncOnce(): Promise<SyncResult> {
    const actualChainId = await this.#reader.getChainId();
    if (actualChainId !== this.#config.chainId) {
      throw new Error(`RPC chain ${actualChainId} does not match configured chain ${this.#config.chainId}`);
    }
    const head = await this.#reader.getHeadBlockNumber();
    if (head < this.#config.confirmationDepth) {
      return this.#waitingResult();
    }
    const targetNumber = head - this.#config.confirmationDepth;
    if (targetNumber < this.#config.creationBlock) return this.#waitingResult();
    const target = await this.#requiredBlock(targetNumber, "finalized target");
    const persisted = await this.#store.load();
    this.#validatePersistedIdentity(persisted);

    if (persisted === null) {
      const stepTarget = await this.#boundedStepTarget(this.#config.creationBlock, target);
      return this.#replayAndPersist(
        null,
        this.#config.creationBlock,
        stepTarget,
        "initialized",
        stepTarget.number === target.number,
      );
    }

    const cursorBlock = await this.#reader.getBlock(persisted.cursor.number);
    const reorg = cursorBlock === null
      || cursorBlock.hash !== persisted.cursor.hash
      || persisted.cursor.number > target.number;
    if (reorg) {
      const stepTarget = await this.#boundedStepTarget(this.#config.creationBlock, target);
      return this.#replayAndPersist(
        null,
        this.#config.creationBlock,
        stepTarget,
        "rebuilt-after-reorg",
        stepTarget.number === target.number,
      );
    }

    if (persisted.cursor.number === target.number) {
      if (target.hash !== persisted.cursor.hash) {
        const stepTarget = await this.#boundedStepTarget(this.#config.creationBlock, target);
        return this.#replayAndPersist(
          null,
          this.#config.creationBlock,
          stepTarget,
          "rebuilt-after-reorg",
          stepTarget.number === target.number,
        );
      }
      await this.#reconcileSupply(persisted, target.number);
      if (!persisted.snapshotReady) {
        const readyState: HolderState = {...persisted, snapshotReady: true};
        await this.#store.save(readyState);
        return {
          status: "unchanged",
          state: readyState,
          fromBlock: null,
          toBlock: target.number,
          logRequestCount: 0,
        };
      }
      return {
        status: "unchanged",
        state: persisted,
        fromBlock: null,
        toBlock: target.number,
        logRequestCount: 0,
      };
    }

    const fromBlock = persisted.cursor.number + 1n;
    const stepTarget = await this.#boundedStepTarget(fromBlock, target);
    return this.#replayAndPersist(
      persisted,
      fromBlock,
      stepTarget,
      "advanced",
      stepTarget.number === target.number,
    );
  }

  #waitingResult(): SyncResult {
    return {
      status: "waiting-for-finalized-creation",
      state: null,
      fromBlock: null,
      toBlock: null,
      logRequestCount: 0,
    };
  }

  #validatePersistedIdentity(state: HolderState | null): void {
    if (state === null) return;
    if (state.version !== 1) throw new Error("unsupported persisted state version");
    if (state.chainId !== this.#config.chainId) throw new Error("persisted state chainId does not match config");
    if (state.token !== this.#config.token) throw new Error("persisted state token does not match config");
    if (state.creationBlock !== this.#config.creationBlock) {
      throw new Error("persisted state creationBlock does not match config");
    }
    if (state.cursor.number < state.creationBlock) throw new Error("persisted cursor predates token creation");
    if (sumBalances(state.balances) !== state.trackedSupply) {
      throw new Error("persisted holder balances do not reconcile with tracked supply");
    }
  }

  async #requiredBlock(number: bigint, label: string): Promise<BlockRef> {
    const block = await this.#reader.getBlock(number);
    if (block === null) throw new Error(`${label} block ${number} is unavailable`);
    if (block.number !== number) throw new Error(`RPC returned the wrong ${label} block`);
    return {number, hash: assertHex32(block.hash, `${label}.hash`)};
  }

  async #boundedStepTarget(fromBlock: bigint, finalizedTarget: BlockRef): Promise<BlockRef> {
    const maximum = fromBlock + this.#config.maxBlockRange - 1n;
    if (finalizedTarget.number <= maximum) return finalizedTarget;
    return this.#requiredBlock(maximum, "bounded replay target");
  }

  async #replayAndPersist(
    base: HolderState | null,
    fromBlock: bigint,
    target: BlockRef,
    status: "initialized" | "advanced" | "rebuilt-after-reorg",
    snapshotReady: boolean,
  ): Promise<SyncResult> {
    const budget: RequestBudget = {
      used: 0,
      maximum: this.#config.maxLogRequestsPerSync,
      logs: 0,
      maximumLogs: this.#config.maxLogsPerSync,
    };
    const records = await this.#readAdaptive(fromBlock, target.number, target, budget);
    const deduplicated = validateOrderAndUniqueness(records);
    await this.#verifyCanonicalLogBlocks(deduplicated, target);
    const applied = applyTransfers(base, deduplicated);
    const state: HolderState = {
      version: 1,
      chainId: this.#config.chainId,
      token: this.#config.token,
      creationBlock: this.#config.creationBlock,
      cursor: {number: target.number, hash: target.hash},
      trackedSupply: applied.trackedSupply,
      balances: applied.balances,
      snapshotReady,
    };
    await this.#reconcileSupply(state, target.number);
    const targetAfter = await this.#requiredBlock(target.number, "post-replay target");
    if (targetAfter.hash !== target.hash) {
      throw new UnstableChainViewError("finalized target changed while Transfer history was replayed");
    }
    await this.#store.save(state);
    return {
      status,
      state,
      fromBlock,
      toBlock: target.number,
      logRequestCount: budget.used,
    };
  }

  async #verifyCanonicalLogBlocks(records: readonly TransferRecord[], target: BlockRef): Promise<void> {
    const expected = new Map<bigint, string>();
    for (const record of records) expected.set(record.blockNumber, record.blockHash);
    expected.delete(target.number);
    const blocks = [...expected.entries()];
    let nextIndex = 0;
    const workers = Array.from({length: Math.min(8, blocks.length)}, async () => {
      while (true) {
        const index = nextIndex;
        nextIndex += 1;
        const candidate = blocks[index];
        if (candidate === undefined) return;
        const [blockNumber, expectedHash] = candidate;
        const canonical = await this.#requiredBlock(blockNumber, "Transfer log");
        if (canonical.hash !== expectedHash) {
          throw new UnstableChainViewError(`Transfer log block ${blockNumber} is not canonical`);
        }
      }
    });
    await Promise.all(workers);
  }

  async #readAdaptive(
    fromBlock: bigint,
    toBlock: bigint,
    target: BlockRef,
    budget: RequestBudget,
  ): Promise<TransferRecord[]> {
    if (budget.used >= budget.maximum) throw new Error("bounded eth_getLogs request budget exhausted");
    budget.used += 1;
    let rawLogs: readonly RawTransferLog[];
    try {
      rawLogs = await this.#reader.getTransferLogs(this.#config.token, fromBlock, toBlock);
    } catch (error) {
      if (!isRangeTooLarge(error) || fromBlock === toBlock) throw error;
      const midpoint = fromBlock + (toBlock - fromBlock) / 2n;
      return [
        ...await this.#readAdaptive(fromBlock, midpoint, target, budget),
        ...await this.#readAdaptive(midpoint + 1n, toBlock, target, budget),
      ];
    }
    if (!Array.isArray(rawLogs)) throw new Error("eth_getLogs returned a non-array result");
    if (budget.logs + rawLogs.length > budget.maximumLogs) {
      throw new Error(`bounded Transfer-log cap ${budget.maximumLogs} exceeded`);
    }
    budget.logs += rawLogs.length;
    return rawLogs.map((raw) => decodeTransferLog(raw, this.#config.token, fromBlock, toBlock, target));
  }

  async #reconcileSupply(state: HolderState, blockNumber: bigint): Promise<void> {
    const summed = sumBalances(state.balances);
    if (summed !== state.trackedSupply) throw new Error("holder balances do not reconcile with tracked supply");
    const onchain = await this.#reader.getTotalSupply(this.#config.token, blockNumber);
    if (onchain < 0n) throw new Error("onchain totalSupply cannot be negative");
    if (onchain !== state.trackedSupply) {
      throw new Error(`onchain totalSupply ${onchain} does not reconcile with Transfer history ${state.trackedSupply}`);
    }
  }
}
