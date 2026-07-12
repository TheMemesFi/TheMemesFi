import {assertHex32, normalizeAddress, parseQuantity, parseWord, toQuantity, TRANSFER_TOPIC} from "./hex.ts";
import {LogRangeTooLargeError} from "./holder-indexer.ts";
import type {Address, BlockRef, ChainReader, RawTransferLog} from "./types.ts";

interface JsonRpcResponse {
  readonly jsonrpc?: unknown;
  readonly id?: unknown;
  readonly result?: unknown;
  readonly error?: {
    readonly code?: unknown;
    readonly message?: unknown;
    readonly data?: unknown;
  };
}

export class JsonRpcRequestError extends Error {
  readonly code: number | null;

  constructor(message: string, code: number | null) {
    super(message);
    this.name = "JsonRpcRequestError";
    this.code = code;
  }
}

function looksLikeRangeLimit(code: number | null, message: string): boolean {
  if (/(?:rate limit|too many requests|http 429|quota|throttl|timeout|timed out|unauthorized|forbidden)/i.test(message)) {
    return false;
  }
  return code === -32005
    || /(?:query returned more than|too many (?:logs|results)|response (?:size|too large)|block range|range .*limit|exceeds? .*(?:result|response|block).*max|http 413)/i.test(message);
}

export class JsonRpcChainReader implements ChainReader {
  readonly #url: string;
  readonly #timeoutMs: number;
  #id = 0;

  constructor(url: string, timeoutMs = 15_000) {
    const parsed = new URL(url);
    if (parsed.protocol !== "https:" && parsed.hostname !== "127.0.0.1" && parsed.hostname !== "localhost") {
      throw new Error("RPC URL must use HTTPS except for localhost");
    }
    if (!Number.isSafeInteger(timeoutMs) || timeoutMs < 1) throw new Error("RPC timeout must be positive");
    this.#url = parsed.toString();
    this.#timeoutMs = timeoutMs;
  }

  async getChainId(): Promise<bigint> {
    return parseQuantity(await this.#request("eth_chainId", []), "eth_chainId");
  }

  async getHeadBlockNumber(): Promise<bigint> {
    return parseQuantity(await this.#request("eth_blockNumber", []), "eth_blockNumber");
  }

  async getBlock(blockNumber: bigint): Promise<BlockRef | null> {
    const result = await this.#request("eth_getBlockByNumber", [toQuantity(blockNumber), false]);
    if (result === null) return null;
    if (typeof result !== "object") throw new Error("eth_getBlockByNumber returned a non-object");
    const block = result as {number?: unknown; hash?: unknown};
    const actualNumber = parseQuantity(block.number, "block.number");
    if (actualNumber !== blockNumber) throw new Error("RPC returned the wrong block number");
    return {number: actualNumber, hash: assertHex32(block.hash, "block.hash")};
  }

  async getTransferLogs(token: Address, fromBlock: bigint, toBlock: bigint): Promise<readonly RawTransferLog[]> {
    let result: unknown;
    try {
      result = await this.#request("eth_getLogs", [{
        address: normalizeAddress(token),
        fromBlock: toQuantity(fromBlock),
        toBlock: toQuantity(toBlock),
        topics: [TRANSFER_TOPIC],
      }]);
    } catch (error) {
      if (error instanceof JsonRpcRequestError && looksLikeRangeLimit(error.code, error.message)) {
        throw new LogRangeTooLargeError(error.message);
      }
      throw error;
    }
    if (!Array.isArray(result)) throw new Error("eth_getLogs returned a non-array");
    return result as readonly RawTransferLog[];
  }

  async getTotalSupply(token: Address, blockNumber: bigint): Promise<bigint> {
    const result = await this.#request("eth_call", [{
      to: normalizeAddress(token),
      data: "0x18160ddd",
    }, toQuantity(blockNumber)]);
    return parseWord(result, "totalSupply result");
  }

  async getBalanceOf(token: Address, account: Address, blockNumber: bigint): Promise<bigint> {
    const normalizedAccount = normalizeAddress(account);
    const result = await this.#request("eth_call", [{
      to: normalizeAddress(token),
      data: `0x70a08231${"0".repeat(24)}${normalizedAccount.slice(2)}`,
    }, toQuantity(blockNumber)]);
    return parseWord(result, `balanceOf(${normalizedAccount}) result`);
  }

  async #request(method: string, params: readonly unknown[]): Promise<unknown> {
    const id = ++this.#id;
    const response = await fetch(this.#url, {
      method: "POST",
      headers: {"content-type": "application/json"},
      body: JSON.stringify({jsonrpc: "2.0", id, method, params}),
      signal: AbortSignal.timeout(this.#timeoutMs),
    });
    if (!response.ok) throw new JsonRpcRequestError(`RPC HTTP ${response.status}`, response.status);
    const body = await response.json() as JsonRpcResponse;
    if (body.jsonrpc !== "2.0" || body.id !== id) throw new Error("malformed or mismatched JSON-RPC response");
    if (body.error !== undefined) {
      const code = typeof body.error.code === "number" ? body.error.code : null;
      const message = typeof body.error.message === "string" ? body.error.message : "unknown JSON-RPC error";
      throw new JsonRpcRequestError(`RPC ${method} failed: ${message}`, code);
    }
    if (!("result" in body)) throw new Error("JSON-RPC response has no result");
    return body.result;
  }
}
