import assert from "node:assert/strict";
import {test} from "node:test";

import {JsonRpcChainReader} from "../src/index.ts";
import {TOKEN, address, word} from "./helpers.ts";

test("balanceOf is pinned to the exact snapshot block and canonically encoded", async () => {
  const originalFetch = globalThis.fetch;
  const requests: {method: string; params: readonly unknown[]}[] = [];
  globalThis.fetch = (async (_input: string | URL | Request, init?: RequestInit) => {
    const body = JSON.parse(String(init?.body)) as {
      id: number;
      method: string;
      params: readonly unknown[];
    };
    requests.push(body);
    return new Response(JSON.stringify({jsonrpc: "2.0", id: body.id, result: word(42n)}), {
      status: 200,
      headers: {"content-type": "application/json"},
    });
  }) as typeof fetch;
  try {
    const account = address(123);
    const balance = await new JsonRpcChainReader("https://rpc.example.test").getBalanceOf(TOKEN, account, 456n);
    assert.equal(balance, 42n);
    const request = requests[0];
    assert(request !== undefined);
    assert.equal(request.method, "eth_call");
    assert.deepEqual(request.params, [{
      to: TOKEN,
      data: `0x70a08231${"0".repeat(24)}${account.slice(2)}`,
    }, "0x1c8"]);
  } finally {
    globalThis.fetch = originalFetch;
  }
});
