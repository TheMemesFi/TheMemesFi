import { describe, expect, it } from "vitest";
import { encodeAbiParameters, keccak256, toFunctionSelector, type Address, type Hex, type PublicClient } from "viem";

import type { QuoteEngineDeployment } from "../server/quote-engine";
import { ViemQuoteSourceFactory, type RuntimeBinding, type ViemQuoteSourceConfig } from "../server/viem-quote-source";

const address = (digit: string) => `0x${digit.repeat(40)}` as Address;
const hash = (digit: string) => `0x${digit.repeat(64)}` as Hex;
const runtime = "0x6000" as Hex;
const runtimeHash = keccak256(runtime);

const tokens = [address("1"), address("2"), address("3"), address("4"), address("5")] as const;
const deployment: QuoteEngineDeployment = {
  chainId: 4663,
  routeHash: hash("a"),
  poolId: hash("b"),
  metf: address("6"),
  vault: address("7"),
  zapRouter: address("8"),
  feeCollector: `0x${"16".repeat(20)}`,
  feeHook: address("9"),
  poolManager: `0x${"17".repeat(20)}`,
  v4Quoter: address("a"),
  weth: address("b"),
  tokens,
  routes: tokens.map((token, index) => ({
    index,
    token,
    venue: index === 2 ? "v2" : "v3",
    router: index === 2 ? address("c") : address("d"),
    factory: index === 2 ? address("e") : address("f"),
    pool: `0x${String(index + 1).repeat(40)}` as Address,
    fee: index === 2 ? 0 : 10_000,
    poolCodehash: runtimeHash,
  })) as unknown as QuoteEngineDeployment["routes"],
};

function bindings(): RuntimeBinding[] {
  const values = [
    deployment.metf,
    deployment.vault,
    deployment.zapRouter,
    deployment.feeCollector,
    deployment.feeHook,
    deployment.poolManager,
    deployment.v4Quoter,
    deployment.weth,
    ...deployment.tokens,
    ...deployment.routes.flatMap((route) => [route.router, route.factory, route.pool]),
  ];
  return [...new Set(values.map((value) => value.toLowerCase()))].map((value, index) => ({
    label: `runtime-${index}`,
    address: value as Address,
    codehash: runtimeHash,
  }));
}

function config(overrides: Partial<ViemQuoteSourceConfig> = {}): ViemQuoteSourceConfig {
  return {
    rpcUrl: "https://rpc.example.test",
    v3Quoter: { label: "v3-quoter", address: address("0"), codehash: runtimeHash },
    runtimeBindings: bindings(),
    ...overrides,
  };
}

function client(input: {
  chainId?: number;
  code?: Hex;
  changingHead?: boolean;
  requests?: Array<{ method: string; params: readonly unknown[] }>;
  routeHash?: Hex;
} = {}): PublicClient {
  let blockRead = 0;
  return {
    getChainId: async () => input.chainId ?? 4663,
    getGasPrice: async () => 7n,
    request: async (request: { method: string; params: readonly unknown[] }) => {
      input.requests?.push(request);
      if (request.method === "eth_getCode") return input.code ?? runtime;
      if (request.method === "eth_call") {
        const transaction = request.params[0] as { to: Address; data: Hex };
        const selector = transaction.data.slice(0, 10) as Hex;
        if (transaction.to.toLowerCase() === deployment.feeHook.toLowerCase()) {
          if (selector === toFunctionSelector("canonicalPoolId()")) {
            return encodeAbiParameters([{ type: "bytes32" }], [deployment.poolId]);
          }
          const addressBySelector = new Map([
            [toFunctionSelector("metfCurrency()"), deployment.metf],
            [toFunctionSelector("feeCollector()"), deployment.feeCollector],
            [toFunctionSelector("poolManager()"), deployment.poolManager],
          ]);
          const value = addressBySelector.get(selector);
          if (value) return encodeAbiParameters([{ type: "address" }], [value]);
        }
        if (transaction.to.toLowerCase() === deployment.vault.toLowerCase() && selector === toFunctionSelector("basket()")) {
          return encodeAbiParameters([{ type: "address[5]" }], [deployment.tokens]);
        }
        if (transaction.to.toLowerCase() === deployment.zapRouter.toLowerCase()) {
          if (selector === toFunctionSelector("routeHash()")) {
            return encodeAbiParameters([{ type: "bytes32" }], [input.routeHash ?? deployment.routeHash]);
          }
          const v2 = deployment.routes.find((route) => route.venue === "v2")!;
          const v3 = deployment.routes.find((route) => route.venue === "v3")!;
          const addressBySelector = new Map([
            [toFunctionSelector("vault()"), deployment.vault],
            [toFunctionSelector("metf()"), deployment.metf],
            [toFunctionSelector("feeCollector()"), deployment.feeCollector],
            [toFunctionSelector("weth()"), deployment.weth],
            [toFunctionSelector("v2Router()"), v2.router],
            [toFunctionSelector("v2Factory()"), v2.factory],
            [toFunctionSelector("v3Router()"), v3.router],
            [toFunctionSelector("v3Factory()"), v3.factory],
          ]);
          const value = addressBySelector.get(selector);
          if (value) return encodeAbiParameters([{ type: "address" }], [value]);
          if (selector === toFunctionSelector("routes(uint256)")) {
            const index = Number(BigInt(`0x${transaction.data.slice(-64)}`));
            const route = deployment.routes[index];
            return encodeAbiParameters(
              [{ type: "uint8" }, { type: "address" }, { type: "uint24" }, { type: "bytes32" }],
              [route.venue === "v2" ? 1 : 2, route.pool, route.fee, route.poolCodehash],
            );
          }
        }
      }
      throw new Error(`unexpected RPC method ${request.method}`);
    },
    getBlock: async () => {
      blockRead += 1;
      const number = input.changingHead ? BigInt(blockRead) : 42n;
      return {
        number,
        hash: input.changingHead ? hash(String((blockRead % 8) + 1)) : hash("f"),
        timestamp: 1_700_000_000n,
        baseFeePerGas: 7n,
      };
    },
  } as unknown as PublicClient;
}

describe("Viem pinned quote source", () => {
  it("pins one stable block and verifies every runtime binding", async () => {
    const requests: Array<{ method: string; params: readonly unknown[] }> = [];
    const source = await new ViemQuoteSourceFactory(config(), client({ requests })).open(deployment, "pool-only");
    expect(source.blockNumber).toBe(42n);
    expect(source.blockHash).toBe(hash("f"));
    expect(source.gasPrice).toBe(7n);
    expect(source.timestampMs).toBe(1_700_000_000_000);
    expect(requests.length).toBeGreaterThan(0);
    expect(requests.every((request) => {
      const selector = request.params[1] as { blockHash?: string; requireCanonical?: boolean };
      return selector.blockHash === hash("f") && selector.requireCanonical === true;
    })).toBe(true);
    const codeTargets = requests
      .filter((request) => request.method === "eth_getCode")
      .map((request) => String(request.params[0]).toLowerCase());
    expect(codeTargets).toHaveLength(5);
    expect(codeTargets).not.toContain(deployment.vault.toLowerCase());
    expect(codeTargets).not.toContain(deployment.zapRouter.toLowerCase());
  });

  it("rejects a wrong chain and a changed runtime", async () => {
    await expect(new ViemQuoteSourceFactory(config(), client({ chainId: 46630 })).open(deployment, "pool-only")).rejects.toThrow(
      "chain does not match",
    );
    await expect(new ViemQuoteSourceFactory(config(), client({ code: "0x6001" })).open(deployment, "pool-only")).rejects.toThrow(
      "runtime codehash changed",
    );
  });

  it("rejects incomplete runtime evidence before contacting the RPC", async () => {
    const incomplete = bindings().slice(1);
    await expect(new ViemQuoteSourceFactory(config({ runtimeBindings: incomplete }), client()).open(deployment, "pool-only")).rejects.toThrow(
      "Runtime codehash binding is missing",
    );
  });

  it("binds the full live Vault/Zap graph and rejects route-hash drift", async () => {
    await expect(new ViemQuoteSourceFactory(config(), client()).open(deployment, "full")).resolves.toMatchObject({
      blockHash: hash("f"),
    });
    await expect(new ViemQuoteSourceFactory(config(), client({ routeHash: hash("1") })).open(deployment, "full")).rejects.toThrow(
      "Zap route hash differs",
    );
  });

  it("rejects non-HTTPS RPC configuration and a moving head", async () => {
    await expect(new ViemQuoteSourceFactory(config({ rpcUrl: "http://rpc.example.test" }), client()).open(deployment, "pool-only")).rejects.toThrow(
      "must use HTTPS",
    );
    await expect(new ViemQuoteSourceFactory(config(), client({ changingHead: true })).open(deployment, "pool-only")).rejects.toThrow(
      "head changed during pinning",
    );
  });

  it("replays attestation quotes only at the exact independent block and base fee", async () => {
    const source = await new ViemQuoteSourceFactory(config({
      attestationPin: {
        blockNumber: 42n,
        blockHash: hash("f"),
        timestampMs: 1_700_000_000_000,
      },
    }), client()).open(deployment, "pool-only");
    expect(source).toMatchObject({
      blockNumber: 42n,
      blockHash: hash("f"),
      timestampMs: 1_700_000_000_000,
      gasPrice: 7n,
    });

    await expect(new ViemQuoteSourceFactory(config({
      attestationPin: {
        blockNumber: 42n,
        blockHash: hash("e"),
        timestampMs: 1_700_000_000_000,
      },
    }), client()).open(deployment, "pool-only")).rejects.toThrow("Attestation pin differs");
  });
});
