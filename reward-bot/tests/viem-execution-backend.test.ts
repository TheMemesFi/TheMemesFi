import assert from "node:assert/strict";
import test from "node:test";

import {getAddress} from "viem";

import {parseRuntimeConfig} from "../src/runtime-config.ts";
import {readRouteConfigFile} from "../src/route-config.ts";
import {
  ViemExecutionBackend,
  type JsonRpcRequester,
} from "../src/viem-execution-backend.ts";
import type {Address, Hex32} from "../src/types.ts";

const CONFIG = await readRouteConfigFile(new URL("../config/routes.mainnet.json", import.meta.url));
const PAYOUT = getAddress("0x3000000000000000000000000000000000000003") as Address;
const BATCH_ID = `0x${"55".repeat(32)}` as Hex32;
const BLOCK_HASH = `0x${"44".repeat(32)}` as Hex32;

test("viem backend binds batch replay lookup to a finalized canonical block", async () => {
  const calls: {method: string; params?: readonly unknown[]}[] = [];
  const rpc: JsonRpcRequester = {
    async request(input) {
      calls.push(input);
      if (input.method === "eth_blockNumber") return "0x64";
      if (input.method === "eth_getBlockByNumber") {
        return {number: "0x44", hash: BLOCK_HASH, timestamp: "0x1234"};
      }
      if (input.method === "eth_call") return `0x${"0".repeat(63)}1`;
      throw new Error(`unexpected method ${input.method}`);
    },
  };
  const runtime = parseRuntimeConfig({}, CONFIG, "/repo/thememes");
  const backend = new ViemExecutionBackend({rpc, config: runtime, signer: null});
  const result = await backend.readBatchExecution(PAYOUT, BATCH_ID);
  assert.deepEqual(result, {executed: true, blockNumber: 68n, blockHash: BLOCK_HASH});
  const call = calls.find((entry) => entry.method === "eth_call");
  assert.equal(call?.params?.[1], "0x44");
  await assert.rejects(
    backend.prepareTransaction({
      id: "dry",
      kind: "purchase",
      chainId: 4663n,
      cycleId: 1n,
      sequence: 0,
      from: getAddress("0x1000000000000000000000000000000000000001") as Address,
      to: CONFIG.fundingToken,
      nonce: 0n,
      value: 0n,
      data: "0x2e1a7d4d" as `0x${string}`,
      gasLimit: 100_000n,
      maxFeePerGas: 1n,
      maxPriorityFeePerGas: 0n,
    }),
    /disabled in dry-run/,
  );
});
