export type Address = `0x${string}`;
export type Hex32 = `0x${string}`;

export interface BlockRef {
  readonly number: bigint;
  readonly hash: Hex32;
}

export interface RawTransferLog {
  readonly address?: unknown;
  readonly blockNumber?: unknown;
  readonly blockHash?: unknown;
  readonly transactionHash?: unknown;
  readonly transactionIndex?: unknown;
  readonly logIndex?: unknown;
  readonly topics?: unknown;
  readonly data?: unknown;
  readonly removed?: unknown;
}

export interface ChainReader {
  getChainId(): Promise<bigint>;
  getHeadBlockNumber(): Promise<bigint>;
  getBlock(blockNumber: bigint): Promise<BlockRef | null>;
  getTransferLogs(token: Address, fromBlock: bigint, toBlock: bigint): Promise<readonly RawTransferLog[]>;
  getTotalSupply(token: Address, blockNumber: bigint): Promise<bigint>;
  getBalanceOf(token: Address, account: Address, blockNumber: bigint): Promise<bigint>;
}

export interface TransferRecord {
  readonly blockNumber: bigint;
  readonly blockHash: Hex32;
  readonly transactionHash: Hex32;
  readonly transactionIndex: bigint;
  readonly logIndex: bigint;
  readonly from: Address;
  readonly to: Address;
  readonly amount: bigint;
}

export interface HolderCursor {
  readonly number: bigint;
  readonly hash: Hex32;
}

export interface HolderState {
  readonly version: 1;
  readonly chainId: bigint;
  readonly token: Address;
  readonly creationBlock: bigint;
  readonly cursor: HolderCursor;
  readonly trackedSupply: bigint;
  readonly balances: ReadonlyMap<Address, bigint>;
  readonly snapshotReady?: boolean;
}

export interface HolderStateStore {
  load(): Promise<HolderState | null>;
  save(state: HolderState): Promise<void>;
}

export interface HolderIndexerConfig {
  readonly chainId: bigint;
  readonly token: string;
  readonly creationBlock: bigint;
  readonly confirmationDepth: bigint;
  readonly maxBlockRange: bigint;
  readonly maxLogRequestsPerSync: number;
  readonly maxLogsPerSync?: number;
}

export type SyncStatus =
  | "waiting-for-finalized-creation"
  | "initialized"
  | "advanced"
  | "unchanged"
  | "rebuilt-after-reorg";

export interface SyncResult {
  readonly status: SyncStatus;
  readonly state: HolderState | null;
  readonly fromBlock: bigint | null;
  readonly toBlock: bigint | null;
  readonly logRequestCount: number;
}

export interface HolderBalance {
  readonly account: Address;
  readonly balance: bigint;
}

export interface FrozenHolderSnapshot {
  readonly version: 1;
  readonly cycleId: string;
  readonly chainId: bigint;
  readonly token: Address;
  readonly blockNumber: bigint;
  readonly blockHash: Hex32;
  readonly totalSupply: bigint;
  readonly eligibleSupply: bigint;
  readonly exclusions: readonly Address[];
  readonly holders: readonly HolderBalance[];
}

export interface RewardOutput {
  readonly token: string;
  readonly actualOutput: bigint;
}

export interface SnapshotExclusionPolicy {
  readonly operator: string;
  readonly payout: string;
  readonly burnAddresses: readonly string[];
  readonly poolAddresses: readonly string[];
  readonly additionalAddresses?: readonly string[];
}

export interface HolderPayout {
  readonly holder: Address;
  readonly amount: bigint;
}

export interface TokenAllocation {
  readonly token: Address;
  readonly actualOutput: bigint;
  readonly distributed: bigint;
  readonly dust: bigint;
  readonly payouts: readonly HolderPayout[];
}

export interface RewardAllocationPlan {
  readonly version: 1;
  readonly cycleId: string;
  readonly chainId: bigint;
  readonly metfToken: Address;
  readonly snapshotBlock: bigint;
  readonly snapshotBlockHash: Hex32;
  readonly eligibleSupply: bigint;
  readonly holderCount: number;
  readonly tokens: readonly TokenAllocation[];
}
