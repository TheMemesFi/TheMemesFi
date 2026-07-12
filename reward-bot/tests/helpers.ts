import {LogRangeTooLargeError, TRANSFER_TOPIC, ZERO_ADDRESS, toQuantity} from "../src/index.ts";
import type {Address, BlockRef, ChainReader, Hex32, RawTransferLog} from "../src/index.ts";

export function address(index: number): Address {
  return `0x${index.toString(16).padStart(40, "0")}` as Address;
}

export function hash(index: number | bigint, branch = 0): Hex32 {
  const value = BigInt(index) * 10_000n + BigInt(branch);
  return `0x${value.toString(16).padStart(64, "0")}` as Hex32;
}

export function addressTopic(account: Address): Hex32 {
  return `0x${"0".repeat(24)}${account.slice(2)}` as Hex32;
}

export function word(value: bigint): Hex32 {
  return `0x${value.toString(16).padStart(64, "0")}` as Hex32;
}

export interface TransferInput {
  readonly token: Address;
  readonly blockNumber: bigint;
  readonly blockHash: Hex32;
  readonly transactionIndex: bigint;
  readonly logIndex?: bigint;
  readonly from: Address;
  readonly to: Address;
  readonly amount: bigint;
  readonly transactionHash?: Hex32;
}

export function transfer(input: TransferInput): RawTransferLog {
  return {
    address: input.token,
    blockNumber: toQuantity(input.blockNumber),
    blockHash: input.blockHash,
    transactionHash: input.transactionHash ?? hash(input.blockNumber * 100_000n + input.transactionIndex),
    transactionIndex: toQuantity(input.transactionIndex),
    logIndex: toQuantity(input.logIndex ?? 0n),
    topics: [TRANSFER_TOPIC, addressTopic(input.from), addressTopic(input.to)],
    data: word(input.amount),
    removed: false,
  };
}

function quantity(value: unknown): bigint {
  if (typeof value !== "string") throw new Error("test log quantity is not a string");
  return BigInt(value);
}

function logAddress(value: unknown): Address {
  if (typeof value !== "string") throw new Error("test log topic is not a string");
  return `0x${value.slice(-40)}` as Address;
}

export class FakeChainReader implements ChainReader {
  readonly chainId: bigint;
  head: bigint;
  readonly blocks = new Map<bigint, Hex32>();
  logs: RawTransferLog[] = [];
  maximumLogSpan: bigint | null = null;
  getLogsError: Error | null = null;
  totalSupplyOverride: bigint | null = null;
  readonly balanceOverrides = new Map<Address, bigint>();
  balanceReadDelayMs = 0;
  activeBalanceReads = 0;
  maximumActiveBalanceReads = 0;
  blockReadCount = 0;
  blockReadOverride: ((blockNumber: bigint, call: number) => BlockRef | null | undefined) | null = null;
  transformLogs: (logs: readonly RawTransferLog[]) => readonly RawTransferLog[] = (logs) => logs;
  logRequests: {fromBlock: bigint; toBlock: bigint}[] = [];

  constructor(head: bigint, chainId = 4663n) {
    this.head = head;
    this.chainId = chainId;
    for (let block = 0n; block <= head + 20n; block += 1n) this.blocks.set(block, hash(block));
  }

  getChainId(): Promise<bigint> {
    return Promise.resolve(this.chainId);
  }

  getHeadBlockNumber(): Promise<bigint> {
    return Promise.resolve(this.head);
  }

  getBlock(blockNumber: bigint): Promise<BlockRef | null> {
    this.blockReadCount += 1;
    const overridden = this.blockReadOverride?.(blockNumber, this.blockReadCount);
    if (overridden !== undefined) return Promise.resolve(overridden);
    const blockHash = this.blocks.get(blockNumber);
    return Promise.resolve(blockHash === undefined ? null : {number: blockNumber, hash: blockHash});
  }

  getTransferLogs(_token: Address, fromBlock: bigint, toBlock: bigint): Promise<readonly RawTransferLog[]> {
    this.logRequests.push({fromBlock, toBlock});
    if (this.getLogsError !== null) throw this.getLogsError;
    if (this.maximumLogSpan !== null && toBlock - fromBlock + 1n > this.maximumLogSpan) {
      throw new LogRangeTooLargeError();
    }
    const selected = this.logs.filter((entry) => {
      const block = quantity(entry.blockNumber);
      return block >= fromBlock && block <= toBlock;
    });
    return Promise.resolve(this.transformLogs(selected));
  }

  getTotalSupply(_token: Address, blockNumber: bigint): Promise<bigint> {
    if (this.totalSupplyOverride !== null) return Promise.resolve(this.totalSupplyOverride);
    let supply = 0n;
    for (const entry of this.logs) {
      if (quantity(entry.blockNumber) > blockNumber) continue;
      const topics = entry.topics;
      if (!Array.isArray(topics) || topics.length < 3) continue;
      const from = logAddress(topics[1]);
      const to = logAddress(topics[2]);
      const amount = quantity(entry.data);
      if (from === ZERO_ADDRESS) supply += amount;
      if (to === ZERO_ADDRESS) supply -= amount;
    }
    return Promise.resolve(supply);
  }

  async getBalanceOf(_token: Address, account: Address, blockNumber: bigint): Promise<bigint> {
    this.activeBalanceReads += 1;
    this.maximumActiveBalanceReads = Math.max(this.maximumActiveBalanceReads, this.activeBalanceReads);
    try {
      if (this.balanceReadDelayMs > 0) {
        await new Promise((resolve) => setTimeout(resolve, this.balanceReadDelayMs));
      }
      const overridden = this.balanceOverrides.get(account);
      if (overridden !== undefined) return overridden;
      let balance = 0n;
      for (const entry of this.logs) {
        if (quantity(entry.blockNumber) > blockNumber) continue;
        const topics = entry.topics;
        if (!Array.isArray(topics) || topics.length < 3) continue;
        const from = logAddress(topics[1]);
        const to = logAddress(topics[2]);
        const amount = quantity(entry.data);
        if (from === account && from !== to) balance -= amount;
        if (to === account && from !== to) balance += amount;
      }
      return balance;
    } finally {
      this.activeBalanceReads -= 1;
    }
  }
}

export const TOKEN = address(90_000);

export function indexerConfig(overrides: Partial<{
  chainId: bigint;
  token: Address;
  creationBlock: bigint;
  confirmationDepth: bigint;
  maxBlockRange: bigint;
  maxLogRequestsPerSync: number;
  maxLogsPerSync: number;
}> = {}) {
  return {
    chainId: overrides.chainId ?? 4663n,
    token: overrides.token ?? TOKEN,
    creationBlock: overrides.creationBlock ?? 1n,
    confirmationDepth: overrides.confirmationDepth ?? 2n,
    maxBlockRange: overrides.maxBlockRange ?? 5n,
    maxLogRequestsPerSync: overrides.maxLogRequestsPerSync ?? 1_024,
    maxLogsPerSync: overrides.maxLogsPerSync ?? 50_000,
  };
}
