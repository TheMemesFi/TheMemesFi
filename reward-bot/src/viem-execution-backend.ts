import {
  createPublicClient,
  decodeFunctionData,
  defineChain,
  encodeFunctionData,
  getAddress,
  http,
  keccak256,
  parseAbi,
  type Hex,
  type PublicClient,
} from "viem";

import {computeDirectBatchId, type BatchReplayCheck} from "./batch-plan.ts";
import type {
  ChainRecoveryObservation,
  TransactionReceiptRecord,
} from "./cycle-journal.ts";
import type {
  LiveExecutionBackend,
  PreparedTransaction,
  TransactionSimulation,
  UnsignedTransactionPlan,
} from "./executor.ts";
import {assertHex32, normalizeAddress, parseQuantity, parseWord, toQuantity} from "./hex.ts";
import type {GuardedLocalSigner, RawTransactionBroadcaster} from "./local-signer.ts";
import {
  type RuntimeCallAuthorization,
  type RuntimeConfig,
  type RuntimeTransactionRequest,
} from "./runtime-config.ts";
import type {Address, BlockRef, Hex32} from "./types.ts";

const APPROVE_ABI = parseAbi(["function approve(address spender, uint256 amount) returns (bool)"]);
const ALLOWANCE_ABI = parseAbi(["function allowance(address owner, address spender) view returns (uint256)"]);
const BALANCE_OF_ABI = parseAbi(["function balanceOf(address account) view returns (uint256)"]);
const WITHDRAW_ABI = parseAbi(["function withdraw(uint256 amount)"]);
const EXECUTED_BATCH_ABI = parseAbi(["function executedBatch(bytes32 batchId) view returns (bool)"]);

const ROBINHOOD_MAINNET = defineChain({
  id: 4663,
  name: "Robinhood Chain",
  nativeCurrency: {name: "Ether", symbol: "ETH", decimals: 18},
  rpcUrls: {default: {http: ["https://rpc.mainnet.chain.robinhood.com/"]}},
});

export interface JsonRpcRequester {
  request(input: {readonly method: string; readonly params?: readonly unknown[]}): Promise<unknown>;
}

export interface SuggestedFees {
  readonly maxFeePerGas: bigint;
  readonly maxPriorityFeePerGas: bigint;
}

export interface RuntimeReadBackend {
  getChainId(): Promise<bigint>;
  getHeadBlockNumber(): Promise<bigint>;
  getBlock(blockNumber: bigint): Promise<(BlockRef & {readonly timestamp: bigint}) | null>;
  getTokenBalance(token: Address, account: Address, blockNumber?: bigint): Promise<bigint>;
  getNativeBalance(account: Address, blockNumber?: bigint): Promise<bigint>;
  getAllowance(token: Address, owner: Address, spender: Address, blockNumber?: bigint): Promise<bigint>;
  getCodeHash(target: Address, blockNumber: bigint): Promise<Hex32>;
  getSuggestedFees(): Promise<SuggestedFees>;
}

export interface ViemExecutionBackendOptions {
  readonly rpc: JsonRpcRequester;
  readonly config: RuntimeConfig;
  readonly signer: GuardedLocalSigner | null;
}

interface RpcReceipt {
  readonly transactionHash?: unknown;
  readonly blockNumber?: unknown;
  readonly blockHash?: unknown;
  readonly status?: unknown;
  readonly gasUsed?: unknown;
}

function rpcTransaction(plan: UnsignedTransactionPlan): Record<string, string> {
  return {
    from: plan.from,
    to: plan.to,
    data: plan.data,
    value: toQuantity(plan.value),
    gas: toQuantity(plan.gasLimit),
    maxFeePerGas: toQuantity(plan.maxFeePerGas),
    maxPriorityFeePerGas: toQuantity(plan.maxPriorityFeePerGas),
    nonce: toQuantity(plan.nonce),
    type: "0x2",
  };
}

function errorMessage(error: unknown): string {
  if (!(error instanceof Error)) return "unknown RPC simulation failure";
  return error.message
    .replace(/0x[0-9a-fA-F]{64}/g, "[REDACTED_HEX32]")
    .slice(0, 500);
}

function blockTag(blockNumber?: bigint): string {
  return blockNumber === undefined ? "latest" : toQuantity(blockNumber);
}

function decodeUintResult(value: unknown, label: string): bigint {
  if (typeof value !== "string") throw new Error(`${label} returned a non-hex value`);
  return parseWord(value, label);
}

function parseReceipt(value: unknown): TransactionReceiptRecord {
  if (typeof value !== "object" || value === null) throw new Error("transaction receipt is malformed");
  const receipt = value as RpcReceipt;
  const status = parseQuantity(receipt.status, "receipt.status");
  if (status !== 0n && status !== 1n) throw new Error("transaction receipt has an unknown status");
  return Object.freeze({
    transactionHash: assertHex32(receipt.transactionHash, "receipt.transactionHash"),
    blockNumber: parseQuantity(receipt.blockNumber, "receipt.blockNumber"),
    blockHash: assertHex32(receipt.blockHash, "receipt.blockHash"),
    success: status === 1n,
    gasUsed: parseQuantity(receipt.gasUsed, "receipt.gasUsed"),
  });
}

function exactAuthorization(plan: UnsignedTransactionPlan): RuntimeCallAuthorization {
  let maximumTokenAmount: bigint | undefined;
  if (plan.replay !== undefined) {
    maximumTokenAmount = plan.replay.amounts.reduce((total, amount) => total + amount, 0n);
  } else if (plan.value > 0n) {
    maximumTokenAmount = plan.value;
  } else {
    try {
      const decoded = decodeFunctionData({abi: APPROVE_ABI, data: plan.data});
      const amount = decoded.args[1];
      if (amount > 0n) maximumTokenAmount = amount;
    } catch {
      try {
        const decoded = decodeFunctionData({abi: WITHDRAW_ABI, data: plan.data});
        const amount = decoded.args[0];
        if (amount > 0n) maximumTokenAmount = amount;
      } catch {
        // Typed swaps do not require an extra amount field at the signer boundary.
      }
    }
  }
  return {
    nowSeconds: BigInt(Math.floor(Date.now() / 1_000)),
    expectedCalldataHash: keccak256(plan.data) as Hex32,
    ...(maximumTokenAmount === undefined ? {} : {maximumTokenAmount}),
  };
}

export function createRobinhoodPublicClient(rpcUrl: string): PublicClient {
  return createPublicClient({
    chain: ROBINHOOD_MAINNET,
    transport: http(rpcUrl, {retryCount: 0, timeout: 15_000}),
  });
}

export function requesterFromPublicClient(client: PublicClient): JsonRpcRequester {
  const request = client.request as unknown as (
    input: {readonly method: string; readonly params?: readonly unknown[]},
  ) => Promise<unknown>;
  return Object.freeze({request});
}

/**
 * Viem-backed read/simulation/broadcast boundary. It never constructs arbitrary
 * calldata: callers supply a frozen typed plan and the guarded signer revalidates it.
 */
export class ViemExecutionBackend implements LiveExecutionBackend, RuntimeReadBackend, RawTransactionBroadcaster {
  readonly #rpc: JsonRpcRequester;
  readonly #config: RuntimeConfig;
  readonly #signer: GuardedLocalSigner | null;

  constructor(options: ViemExecutionBackendOptions) {
    this.#rpc = options.rpc;
    this.#config = options.config;
    this.#signer = options.signer;
  }

  async getChainId(): Promise<bigint> {
    return parseQuantity(await this.#rpc.request({method: "eth_chainId", params: []}), "eth_chainId");
  }

  async getHeadBlockNumber(): Promise<bigint> {
    return parseQuantity(await this.#rpc.request({method: "eth_blockNumber", params: []}), "eth_blockNumber");
  }

  async getBlock(blockNumber: bigint): Promise<(BlockRef & {readonly timestamp: bigint}) | null> {
    const value = await this.#rpc.request({method: "eth_getBlockByNumber", params: [toQuantity(blockNumber), false]});
    if (value === null) return null;
    if (typeof value !== "object") throw new Error("eth_getBlockByNumber returned a malformed block");
    const raw = value as {number?: unknown; hash?: unknown; timestamp?: unknown};
    const number = parseQuantity(raw.number, "block.number");
    if (number !== blockNumber) throw new Error("RPC returned the wrong block number");
    return Object.freeze({
      number,
      hash: assertHex32(raw.hash, "block.hash"),
      timestamp: parseQuantity(raw.timestamp, "block.timestamp"),
    });
  }

  async getTokenBalance(token: Address, account: Address, blockNumber?: bigint): Promise<bigint> {
    const data = encodeFunctionData({abi: BALANCE_OF_ABI, functionName: "balanceOf", args: [account]});
    const result = await this.#rpc.request({
      method: "eth_call",
      params: [{to: normalizeAddress(token), data}, blockTag(blockNumber)],
    });
    return decodeUintResult(result, "balanceOf");
  }

  async getNativeBalance(account: Address, blockNumber?: bigint): Promise<bigint> {
    return parseQuantity(await this.#rpc.request({
      method: "eth_getBalance",
      params: [normalizeAddress(account), blockTag(blockNumber)],
    }), "eth_getBalance");
  }

  async getAllowance(
    token: Address,
    owner: Address,
    spender: Address,
    blockNumber?: bigint,
  ): Promise<bigint> {
    const data = encodeFunctionData({abi: ALLOWANCE_ABI, functionName: "allowance", args: [owner, spender]});
    const result = await this.#rpc.request({
      method: "eth_call",
      params: [{to: normalizeAddress(token), data}, blockTag(blockNumber)],
    });
    return decodeUintResult(result, "allowance");
  }

  async getCodeHash(target: Address, blockNumber: bigint): Promise<Hex32> {
    const code = await this.#rpc.request({
      method: "eth_getCode",
      params: [normalizeAddress(target), toQuantity(blockNumber)],
    });
    if (typeof code !== "string" || !/^0x(?:[0-9a-fA-F]{2})+$/.test(code)) {
      throw new Error(`no valid runtime code at ${target}`);
    }
    return keccak256(code as Hex) as Hex32;
  }

  async getSuggestedFees(): Promise<SuggestedFees> {
    const [gasPriceRaw, priorityRaw] = await Promise.all([
      this.#rpc.request({method: "eth_gasPrice", params: []}),
      this.#rpc.request({method: "eth_maxPriorityFeePerGas", params: []}),
    ]);
    const gasPrice = parseQuantity(gasPriceRaw, "eth_gasPrice");
    const priority = parseQuantity(priorityRaw, "eth_maxPriorityFeePerGas");
    return Object.freeze({maxFeePerGas: gasPrice * 2n + priority, maxPriorityFeePerGas: priority});
  }

  async simulate(plan: UnsignedTransactionPlan): Promise<TransactionSimulation> {
    try {
      const transaction = rpcTransaction(plan);
      const [, gasUsedRaw] = await Promise.all([
        this.#rpc.request({method: "eth_call", params: [transaction, "latest"]}),
        this.#rpc.request({method: "eth_estimateGas", params: [transaction, "latest"]}),
      ]);
      return Object.freeze({success: true, gasUsed: parseQuantity(gasUsedRaw, "eth_estimateGas")});
    } catch (error) {
      return Object.freeze({success: false, gasUsed: 0n, reason: errorMessage(error)});
    }
  }

  async isBatchExecuted(check: BatchReplayCheck): Promise<boolean> {
    const batchId = computeDirectBatchId({...check, chainId: BigInt(this.#config.chainId)});
    const data = encodeFunctionData({abi: EXECUTED_BATCH_ABI, functionName: "executedBatch", args: [batchId]});
    const result = await this.#rpc.request({
      method: "eth_call",
      params: [{to: check.payoutContract, data}, "latest"],
    });
    return decodeUintResult(result, "executedBatch") !== 0n;
  }

  async readBatchExecution(payoutContract: Address, batchId: Hex32): Promise<{
    readonly executed: boolean;
    readonly blockNumber: bigint;
    readonly blockHash: Hex32;
  }> {
    const head = await this.getHeadBlockNumber();
    const confirmations = BigInt(this.#config.routeConfig.policy.finalityBlocks);
    if (head < confirmations) throw new Error("chain head is below the configured finality depth");
    const blockNumber = head - confirmations;
    const block = await this.getBlock(blockNumber);
    if (block === null) throw new Error("finalized batch-replay block is unavailable");
    const data = encodeFunctionData({abi: EXECUTED_BATCH_ABI, functionName: "executedBatch", args: [batchId]});
    const result = await this.#rpc.request({
      method: "eth_call",
      params: [{to: normalizeAddress(payoutContract), data}, blockTag(blockNumber)],
    });
    return Object.freeze({
      executed: decodeUintResult(result, "executedBatch") !== 0n,
      blockNumber,
      blockHash: block.hash,
    });
  }

  async getPendingNonce(account: Address): Promise<bigint> {
    return parseQuantity(await this.#rpc.request({
      method: "eth_getTransactionCount",
      params: [normalizeAddress(account), "pending"],
    }), "eth_getTransactionCount");
  }

  async prepareTransaction(plan: UnsignedTransactionPlan): Promise<PreparedTransaction> {
    if (this.#config.mode !== "live" || this.#signer === null) {
      throw new Error("live transaction preparation is disabled in dry-run mode");
    }
    if (plan.nonce > BigInt(Number.MAX_SAFE_INTEGER)) throw new Error("transaction nonce exceeds the safe runtime range");
    const request: RuntimeTransactionRequest = {
      chainId: this.#config.chainId,
      to: plan.to,
      data: plan.data,
      value: plan.value,
      gas: plan.gasLimit,
      maxFeePerGas: plan.maxFeePerGas,
      maxPriorityFeePerGas: plan.maxPriorityFeePerGas,
      nonce: Number(plan.nonce),
    };
    const signed = await this.#signer.signAuthorizedTransaction(
      this.#config,
      request,
      exactAuthorization(plan),
    );
    return Object.freeze({transactionHash: signed.transactionHash, rawTransaction: signed.serializedTransaction});
  }

  async broadcastRawTransaction(rawTransaction: `0x${string}`): Promise<Hex32> {
    return this.sendRawTransaction(rawTransaction);
  }

  async sendRawTransaction(serializedTransaction: Hex): Promise<Hex32> {
    const result = await this.#rpc.request({
      method: "eth_sendRawTransaction",
      params: [serializedTransaction],
    });
    return assertHex32(result, "eth_sendRawTransaction");
  }

  async getTransactionObservation(transactionHash: Hex32): Promise<ChainRecoveryObservation> {
    const receiptRaw = await this.#rpc.request({
      method: "eth_getTransactionReceipt",
      params: [transactionHash],
    });
    if (receiptRaw === null) {
      const transaction = await this.#rpc.request({
        method: "eth_getTransactionByHash",
        params: [transactionHash],
      });
      return transaction === null ? {status: "not-found"} : {status: "pending"};
    }
    const receipt = parseReceipt(receiptRaw);
    const head = await this.getHeadBlockNumber();
    const confirmations = BigInt(this.#config.routeConfig.policy.finalityBlocks);
    if (head < receipt.blockNumber + confirmations) return {status: "pending"};
    return {status: "finalized", receipt};
  }

  async getCanonicalBlockHash(blockNumber: bigint): Promise<Hex32 | null> {
    return (await this.getBlock(blockNumber))?.hash ?? null;
  }

  async getCurrentTimestamp(): Promise<bigint> {
    const head = await this.getHeadBlockNumber();
    const block = await this.getBlock(head);
    if (block === null) throw new Error("latest block is unavailable");
    return block.timestamp;
  }
}
