import {
  createPublicClient,
  decodeFunctionResult,
  encodeFunctionData,
  http,
  keccak256,
  type Abi,
  type Address,
  type Hex,
  type PublicClient,
} from "viem";

import type {
  CanonicalUnderlyingRoute,
  MintPreview,
  MintState,
  PinnedQuoteSource,
  ProtocolQuote,
  QuoteEngineDeployment,
  QuoteRuntimeScope,
  QuoteSourceFactory,
} from "./quote-engine";

const ZERO_ADDRESS = "0x0000000000000000000000000000000000000000" as Address;
const MAX_UINT128 = (1n << 128n) - 1n;

export interface RuntimeBinding {
  label: string;
  address: Address;
  codehash: Hex;
}

export interface ViemQuoteSourceConfig {
  rpcUrl: string;
  v3Quoter: RuntimeBinding;
  runtimeBindings: readonly RuntimeBinding[];
  timeoutMs?: number;
  attestationPin?: {
    blockNumber: bigint;
    blockHash: Hex;
    timestampMs: number;
  };
}

const erc20Abi = [
  {
    type: "function",
    name: "balanceOf",
    stateMutability: "view",
    inputs: [{ name: "account", type: "address" }],
    outputs: [{ name: "", type: "uint256" }],
  },
  {
    type: "function",
    name: "totalSupply",
    stateMutability: "view",
    inputs: [],
    outputs: [{ name: "", type: "uint256" }],
  },
] as const satisfies Abi;

const vaultAbi = [
  {
    type: "function",
    name: "totalDeferredUnits",
    stateMutability: "view",
    inputs: [{ name: "token", type: "address" }],
    outputs: [{ name: "", type: "uint256" }],
  },
  {
    type: "function",
    name: "previewMint",
    stateMutability: "view",
    inputs: [{ name: "received", type: "uint256[5]" }],
    outputs: [
      { name: "shares", type: "uint256" },
      { name: "usedAmounts", type: "uint256[5]" },
    ],
  },
  {
    type: "function",
    name: "previewRedeem",
    stateMutability: "view",
    inputs: [{ name: "shares", type: "uint256" }],
    outputs: [{ name: "amounts", type: "uint256[5]" }],
  },
] as const satisfies Abi;

const feeHookAbi = [
  {
    type: "function",
    name: "projectFeeBps",
    stateMutability: "view",
    inputs: [],
    outputs: [{ name: "", type: "uint16" }],
  },
  {
    type: "function",
    name: "canonicalPoolId",
    stateMutability: "view",
    inputs: [],
    outputs: [{ name: "", type: "bytes32" }],
  },
  {
    type: "function",
    name: "metfCurrency",
    stateMutability: "view",
    inputs: [],
    outputs: [{ name: "", type: "address" }],
  },
  {
    type: "function",
    name: "feeCollector",
    stateMutability: "view",
    inputs: [],
    outputs: [{ name: "", type: "address" }],
  },
  {
    type: "function",
    name: "poolManager",
    stateMutability: "view",
    inputs: [],
    outputs: [{ name: "", type: "address" }],
  },
] as const satisfies Abi;

const vaultGraphAbi = [
  {
    type: "function",
    name: "basket",
    stateMutability: "view",
    inputs: [],
    outputs: [{ name: "", type: "address[5]" }],
  },
] as const satisfies Abi;

const zapGraphAbi = [
  ...(["vault", "metf", "feeCollector", "weth", "v2Router", "v2Factory", "v3Router", "v3Factory"] as const).map((name) => ({
    type: "function" as const,
    name,
    stateMutability: "view" as const,
    inputs: [] as const,
    outputs: [{ name: "", type: "address" }] as const,
  })),
  {
    type: "function",
    name: "routeHash",
    stateMutability: "view",
    inputs: [],
    outputs: [{ name: "", type: "bytes32" }],
  },
  {
    type: "function",
    name: "routes",
    stateMutability: "view",
    inputs: [{ name: "index", type: "uint256" }],
    outputs: [
      { name: "venue", type: "uint8" },
      { name: "pool", type: "address" },
      { name: "fee", type: "uint24" },
      { name: "poolCodehash", type: "bytes32" },
    ],
  },
] as const satisfies Abi;

const v2RouterAbi = [
  {
    type: "function",
    name: "getAmountsOut",
    stateMutability: "view",
    inputs: [
      { name: "amountIn", type: "uint256" },
      { name: "path", type: "address[]" },
    ],
    outputs: [{ name: "amounts", type: "uint256[]" }],
  },
  {
    type: "function",
    name: "getAmountsIn",
    stateMutability: "view",
    inputs: [
      { name: "amountOut", type: "uint256" },
      { name: "path", type: "address[]" },
    ],
    outputs: [{ name: "amounts", type: "uint256[]" }],
  },
] as const satisfies Abi;

const v3QuoterAbi = [
  {
    type: "function",
    name: "quoteExactInputSingle",
    stateMutability: "nonpayable",
    inputs: [{
      name: "params",
      type: "tuple",
      components: [
        { name: "tokenIn", type: "address" },
        { name: "tokenOut", type: "address" },
        { name: "amountIn", type: "uint256" },
        { name: "fee", type: "uint24" },
        { name: "sqrtPriceLimitX96", type: "uint160" },
      ],
    }],
    outputs: [
      { name: "amountOut", type: "uint256" },
      { name: "sqrtPriceX96After", type: "uint160" },
      { name: "initializedTicksCrossed", type: "uint32" },
      { name: "gasEstimate", type: "uint256" },
    ],
  },
  {
    type: "function",
    name: "quoteExactOutputSingle",
    stateMutability: "nonpayable",
    inputs: [{
      name: "params",
      type: "tuple",
      components: [
        { name: "tokenIn", type: "address" },
        { name: "tokenOut", type: "address" },
        { name: "amount", type: "uint256" },
        { name: "fee", type: "uint24" },
        { name: "sqrtPriceLimitX96", type: "uint160" },
      ],
    }],
    outputs: [
      { name: "amountIn", type: "uint256" },
      { name: "sqrtPriceX96After", type: "uint160" },
      { name: "initializedTicksCrossed", type: "uint32" },
      { name: "gasEstimate", type: "uint256" },
    ],
  },
] as const satisfies Abi;

const v4QuoterAbi = [
  {
    type: "function",
    name: "quoteExactInputSingle",
    stateMutability: "nonpayable",
    inputs: [{
      name: "params",
      type: "tuple",
      components: [
        {
          name: "poolKey",
          type: "tuple",
          components: [
            { name: "currency0", type: "address" },
            { name: "currency1", type: "address" },
            { name: "fee", type: "uint24" },
            { name: "tickSpacing", type: "int24" },
            { name: "hooks", type: "address" },
          ],
        },
        { name: "zeroForOne", type: "bool" },
        { name: "exactAmount", type: "uint128" },
        { name: "hookData", type: "bytes" },
      ],
    }],
    outputs: [
      { name: "amountOut", type: "uint256" },
      { name: "gasEstimate", type: "uint256" },
    ],
  },
] as const satisfies Abi;

function assert(condition: unknown, message: string): asserts condition {
  if (!condition) throw new Error(message);
}

function normalized(address: Address): string {
  return address.toLowerCase();
}

function validateServerConfig(config: ViemQuoteSourceConfig, deployment: QuoteEngineDeployment): void {
  let parsed: URL;
  try {
    parsed = new URL(config.rpcUrl);
  } catch {
    throw new Error("Quote RPC URL is invalid");
  }
  assert(parsed.protocol === "https:", "Quote RPC URL must use HTTPS");
  assert(/^0x[0-9a-fA-F]{40}$/.test(config.v3Quoter.address), "v3 Quoter address is invalid");
  assert(/^0x[0-9a-fA-F]{64}$/.test(config.v3Quoter.codehash), "v3 Quoter codehash is invalid");

  const covered = new Set(config.runtimeBindings.map((binding) => normalized(binding.address)));
  covered.add(normalized(config.v3Quoter.address));
  const required = [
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
  for (const address of required) {
    assert(covered.has(normalized(address)), `Runtime codehash binding is missing for ${address}`);
  }
  for (const binding of [...config.runtimeBindings, config.v3Quoter]) {
    assert(binding.label.length > 0, "Runtime binding label is empty");
    assert(/^0x[0-9a-fA-F]{64}$/.test(binding.codehash), `${binding.label} codehash is invalid`);
  }
}

function runtimeAddressesForScope(
  deployment: QuoteEngineDeployment,
  scope: QuoteRuntimeScope,
  v3Quoter: Address,
): Set<string> {
  const pool = [
    deployment.metf,
    deployment.feeHook,
    deployment.feeCollector,
    deployment.poolManager,
    deployment.v4Quoter,
  ];
  const zap = [
    deployment.metf,
    deployment.vault,
    deployment.zapRouter,
    deployment.feeCollector,
    deployment.weth,
    v3Quoter,
    ...deployment.tokens,
    ...deployment.routes.flatMap((route) => [route.router, route.factory, route.pool]),
  ];
  const addresses = scope === "pool-only" ? pool : scope === "zap-only" ? zap : [...pool, ...zap];
  return new Set(addresses.map(normalized));
}

async function callAtBlock(
  client: PublicClient,
  address: Address,
  abi: Abi,
  functionName: string,
  args: readonly unknown[],
  blockHash: Hex,
): Promise<unknown> {
  const data = encodeFunctionData({ abi, functionName, args } as never);
  const raw = await (client as unknown as {
    request(input: { method: string; params: readonly unknown[] }): Promise<unknown>;
  }).request({
    method: "eth_call",
    params: [{ to: address, data }, { blockHash, requireCanonical: true }],
  });
  assert(typeof raw === "string" && /^0x(?:[0-9a-fA-F]{2})+$/.test(raw), `${functionName} returned no data`);
  return decodeFunctionResult({ abi, functionName, data: raw as Hex } as never);
}

async function codeAtBlockHash(client: PublicClient, address: Address, blockHash: Hex): Promise<Hex> {
  const raw = await (client as unknown as {
    request(input: { method: string; params: readonly unknown[] }): Promise<unknown>;
  }).request({
    method: "eth_getCode",
    params: [address, { blockHash, requireCanonical: true }],
  });
  assert(typeof raw === "string" && /^0x(?:[0-9a-fA-F]{2})*$/.test(raw), "eth_getCode returned malformed data");
  return raw as Hex;
}

function sameAddress(left: string, right: string): boolean {
  return left.toLowerCase() === right.toLowerCase();
}

async function verifyGraphAtBlockHash(
  client: PublicClient,
  deployment: QuoteEngineDeployment,
  scope: QuoteRuntimeScope,
  blockHash: Hex,
): Promise<void> {
  if (scope === "pool-only" || scope === "full") {
    const [poolId, metf, feeCollector, poolManager] = await Promise.all([
      callAtBlock(client, deployment.feeHook, feeHookAbi, "canonicalPoolId", [], blockHash) as Promise<Hex>,
      callAtBlock(client, deployment.feeHook, feeHookAbi, "metfCurrency", [], blockHash) as Promise<Address>,
      callAtBlock(client, deployment.feeHook, feeHookAbi, "feeCollector", [], blockHash) as Promise<Address>,
      callAtBlock(client, deployment.feeHook, feeHookAbi, "poolManager", [], blockHash) as Promise<Address>,
    ]);
    assert(poolId.toLowerCase() === deployment.poolId.toLowerCase(), "FeeHook canonical pool ID differs from the public receipt");
    assert(sameAddress(metf, deployment.metf), "FeeHook mETF differs from the public receipt");
    assert(sameAddress(feeCollector, deployment.feeCollector), "FeeHook fee collector differs from the public receipt");
    assert(sameAddress(poolManager, deployment.poolManager), "FeeHook PoolManager differs from the public receipt");
  }

  if (scope === "zap-only" || scope === "full") {
    const [basket, routeHash, vault, metf, feeCollector, weth, v2Router, v2Factory, v3Router, v3Factory] = await Promise.all([
      callAtBlock(client, deployment.vault, vaultGraphAbi, "basket", [], blockHash) as Promise<readonly Address[]>,
      callAtBlock(client, deployment.zapRouter, zapGraphAbi, "routeHash", [], blockHash) as Promise<Hex>,
      callAtBlock(client, deployment.zapRouter, zapGraphAbi, "vault", [], blockHash) as Promise<Address>,
      callAtBlock(client, deployment.zapRouter, zapGraphAbi, "metf", [], blockHash) as Promise<Address>,
      callAtBlock(client, deployment.zapRouter, zapGraphAbi, "feeCollector", [], blockHash) as Promise<Address>,
      callAtBlock(client, deployment.zapRouter, zapGraphAbi, "weth", [], blockHash) as Promise<Address>,
      callAtBlock(client, deployment.zapRouter, zapGraphAbi, "v2Router", [], blockHash) as Promise<Address>,
      callAtBlock(client, deployment.zapRouter, zapGraphAbi, "v2Factory", [], blockHash) as Promise<Address>,
      callAtBlock(client, deployment.zapRouter, zapGraphAbi, "v3Router", [], blockHash) as Promise<Address>,
      callAtBlock(client, deployment.zapRouter, zapGraphAbi, "v3Factory", [], blockHash) as Promise<Address>,
    ]);
    assert(basket.length === 5 && basket.every((token, index) => sameAddress(token, deployment.tokens[index])), "Vault basket differs from the public receipt");
    assert(routeHash.toLowerCase() === deployment.routeHash.toLowerCase(), "Zap route hash differs from the public receipt");
    assert(sameAddress(vault, deployment.vault), "Zap Vault differs from the public receipt");
    assert(sameAddress(metf, deployment.metf), "Zap mETF differs from the public receipt");
    assert(sameAddress(feeCollector, deployment.feeCollector), "Zap fee collector differs from the public receipt");
    assert(sameAddress(weth, deployment.weth), "Zap WETH differs from the public receipt");
    const expectedV2 = deployment.routes.find((route) => route.venue === "v2");
    const expectedV3 = deployment.routes.find((route) => route.venue === "v3");
    if (expectedV2) {
      assert(sameAddress(v2Router, expectedV2.router) && sameAddress(v2Factory, expectedV2.factory), "Zap v2 infrastructure differs from the public receipt");
    }
    if (expectedV3) {
      assert(sameAddress(v3Router, expectedV3.router) && sameAddress(v3Factory, expectedV3.factory), "Zap v3 infrastructure differs from the public receipt");
    }
    const observedRoutes = await Promise.all(deployment.routes.map((_, index) => callAtBlock(
      client,
      deployment.zapRouter,
      zapGraphAbi,
      "routes",
      [BigInt(index)],
      blockHash,
    ) as Promise<readonly [number | bigint, Address, number | bigint, Hex]>));
    observedRoutes.forEach((route, index) => {
      const expected = deployment.routes[index];
      const venue = expected.venue === "v2" ? 1 : 2;
      assert(
        Number(route[0]) === venue
          && sameAddress(route[1], expected.pool)
          && Number(route[2]) === expected.fee
          && route[3].toLowerCase() === expected.poolCodehash.toLowerCase(),
        `Zap route ${index} differs from the public receipt`,
      );
    });
  }
}

class ViemPinnedQuoteSource implements PinnedQuoteSource {
  constructor(
    private readonly client: PublicClient,
    private readonly deployment: QuoteEngineDeployment,
    private readonly config: ViemQuoteSourceConfig,
    readonly blockNumber: bigint,
    readonly blockHash: Hex,
    readonly timestampMs: number,
    readonly gasPrice: bigint,
  ) {}

  async projectFeeBps(): Promise<bigint> {
    return await callAtBlock(
      this.client,
      this.deployment.feeHook,
      feeHookAbi,
      "projectFeeBps",
      [],
      this.blockHash,
    ) as bigint;
  }

  async quoteV4ExactInput(amountIn: bigint, zeroForOne: boolean): Promise<ProtocolQuote> {
    assert(amountIn > 0n && amountIn <= MAX_UINT128, "v4 exact input exceeds uint128");
    const result = await callAtBlock(
      this.client,
      this.deployment.v4Quoter,
      v4QuoterAbi,
      "quoteExactInputSingle",
      [{
        poolKey: {
          currency0: ZERO_ADDRESS,
          currency1: this.deployment.metf,
          fee: 3_000,
          tickSpacing: 60,
          hooks: this.deployment.feeHook,
        },
        zeroForOne,
        exactAmount: amountIn,
        hookData: "0x",
      }],
      this.blockHash,
    ) as readonly [bigint, bigint];
    return { amount: result[0], gasEstimate: result[1] };
  }

  async quoteUnderlyingExactInput(
    route: CanonicalUnderlyingRoute,
    amountIn: bigint,
    direction: "buy" | "sell",
  ): Promise<ProtocolQuote> {
    assert(amountIn > 0n, "Underlying exact input must be positive");
    const tokenIn = direction === "buy" ? this.deployment.weth : route.token;
    const tokenOut = direction === "buy" ? route.token : this.deployment.weth;
    if (route.venue === "v2") {
      const amounts = await callAtBlock(
        this.client,
        route.router,
        v2RouterAbi,
        "getAmountsOut",
        [amountIn, [tokenIn, tokenOut]],
        this.blockHash,
      ) as readonly bigint[];
      assert(amounts.length === 2 && amounts[0] === amountIn, "v2 exact-input quote shape mismatch");
      return { amount: amounts[1], gasEstimate: 0n };
    }
    const result = await callAtBlock(
      this.client,
      this.config.v3Quoter.address,
      v3QuoterAbi,
      "quoteExactInputSingle",
      [{ tokenIn, tokenOut, amountIn, fee: route.fee, sqrtPriceLimitX96: 0n }],
      this.blockHash,
    ) as readonly [bigint, bigint, number, bigint];
    return { amount: result[0], gasEstimate: result[3] };
  }

  async quoteUnderlyingExactOutput(route: CanonicalUnderlyingRoute, amountOut: bigint): Promise<ProtocolQuote> {
    assert(amountOut > 0n, "Underlying exact output must be positive");
    if (route.venue === "v2") {
      const amounts = await callAtBlock(
        this.client,
        route.router,
        v2RouterAbi,
        "getAmountsIn",
        [amountOut, [this.deployment.weth, route.token]],
        this.blockHash,
      ) as readonly bigint[];
      assert(amounts.length === 2 && amounts[1] === amountOut, "v2 exact-output quote shape mismatch");
      return { amount: amounts[0], gasEstimate: 0n };
    }
    const result = await callAtBlock(
      this.client,
      this.config.v3Quoter.address,
      v3QuoterAbi,
      "quoteExactOutputSingle",
      [{
        tokenIn: this.deployment.weth,
        tokenOut: route.token,
        amount: amountOut,
        fee: route.fee,
        sqrtPriceLimitX96: 0n,
      }],
      this.blockHash,
    ) as readonly [bigint, bigint, number, bigint];
    return { amount: result[0], gasEstimate: result[3] };
  }

  async mintState(): Promise<MintState> {
    const [balances, totalSupply, deferred] = await Promise.all([
      Promise.all(this.deployment.tokens.map((token) => callAtBlock(
        this.client,
        token,
        erc20Abi,
        "balanceOf",
        [this.deployment.vault],
        this.blockHash,
      ) as Promise<bigint>)),
      callAtBlock(this.client, this.deployment.metf, erc20Abi, "totalSupply", [], this.blockHash) as Promise<bigint>,
      Promise.all(this.deployment.tokens.map((token) => callAtBlock(
        this.client,
        this.deployment.vault,
        vaultAbi,
        "totalDeferredUnits",
        [token],
        this.blockHash,
      ) as Promise<bigint>)),
    ]);
    const effectiveSupplies = deferred.map((units) => totalSupply + units) as
      [bigint, bigint, bigint, bigint, bigint];
    return {
      balances: balances as [bigint, bigint, bigint, bigint, bigint],
      effectiveSupplies,
    };
  }

  async previewMint(received: readonly [bigint, bigint, bigint, bigint, bigint]): Promise<MintPreview> {
    const result = await callAtBlock(
      this.client,
      this.deployment.vault,
      vaultAbi,
      "previewMint",
      [received],
      this.blockHash,
    ) as readonly [bigint, readonly [bigint, bigint, bigint, bigint, bigint]];
    return { shares: result[0], usedAmounts: result[1] };
  }

  async previewRedeem(shares: bigint): Promise<readonly [bigint, bigint, bigint, bigint, bigint]> {
    return await callAtBlock(
      this.client,
      this.deployment.vault,
      vaultAbi,
      "previewRedeem",
      [shares],
      this.blockHash,
    ) as readonly [bigint, bigint, bigint, bigint, bigint];
  }
}

export class ViemQuoteSourceFactory implements QuoteSourceFactory {
  private readonly injectedClient?: PublicClient;

  constructor(private readonly config: ViemQuoteSourceConfig, client?: PublicClient) {
    this.injectedClient = client;
  }

  private client(signal?: AbortSignal): PublicClient {
    return this.injectedClient ?? createPublicClient({
      transport: http(this.config.rpcUrl, {
        batch: true,
        fetchOptions: signal ? { signal } : undefined,
        timeout: this.config.timeoutMs ?? 2_000,
        retryCount: 0,
      }),
    });
  }

  private async verifiedSource(
    client: PublicClient,
    deployment: QuoteEngineDeployment,
    scope: QuoteRuntimeScope,
    blockNumber: bigint,
    blockHash: Hex,
    timestampMs: number,
    gasPrice: bigint,
  ): Promise<PinnedQuoteSource> {
    const bindings = [...this.config.runtimeBindings, this.config.v3Quoter];
    const requiredAtRuntime = runtimeAddressesForScope(deployment, scope, this.config.v3Quoter.address);
    const unique = new Map<string, RuntimeBinding>();
    for (const binding of bindings) {
      const key = normalized(binding.address);
      if (!requiredAtRuntime.has(key)) continue;
      const previous = unique.get(key);
      if (previous) {
        assert(previous.codehash.toLowerCase() === binding.codehash.toLowerCase(), `Conflicting codehashes for ${binding.address}`);
      } else {
        unique.set(key, binding);
      }
    }
    assert(unique.size === requiredAtRuntime.size, "Pinned runtime scope is missing a codehash binding");
    await Promise.all([...unique.values()].map(async (binding) => {
      const code = await codeAtBlockHash(client, binding.address, blockHash);
      assert(code && code !== "0x", `${binding.label} has no runtime at the pinned quote block`);
      assert(keccak256(code).toLowerCase() === binding.codehash.toLowerCase(), `${binding.label} runtime codehash changed`);
    }));
    await verifyGraphAtBlockHash(client, deployment, scope, blockHash);
    return new ViemPinnedQuoteSource(
      client,
      deployment,
      this.config,
      blockNumber,
      blockHash,
      timestampMs,
      gasPrice,
    );
  }

  async open(
    deployment: QuoteEngineDeployment,
    scope: QuoteRuntimeScope,
    signal?: AbortSignal,
  ): Promise<PinnedQuoteSource> {
    validateServerConfig(this.config, deployment);
    const client = this.client(signal);
    const chainId = await client.getChainId();
    assert(chainId === deployment.chainId, "Quote RPC chain does not match the deployment receipt");

    const pin = this.config.attestationPin;
    if (pin) {
      assert(pin.blockNumber > 0n, "Attestation pin must use a positive block");
      assert(Number.isSafeInteger(pin.timestampMs) && pin.timestampMs > 0, "Attestation pin timestamp is invalid");
      const block = await client.getBlock({ blockHash: pin.blockHash });
      assert(
        block.hash?.toLowerCase() === pin.blockHash.toLowerCase()
          && block.number === pin.blockNumber
          && Number(block.timestamp * 1_000n) === pin.timestampMs,
        "Attestation pin differs from the independent quote block",
      );
      assert(block.baseFeePerGas && block.baseFeePerGas > 0n, "Attestation block lacks a positive base fee");
      return await this.verifiedSource(
        client,
        deployment,
        scope,
        pin.blockNumber,
        pin.blockHash,
        pin.timestampMs,
        block.baseFeePerGas,
      );
    }

    for (let attempt = 0; attempt < 3; attempt += 1) {
      const before = await client.getBlock({ blockTag: "latest" });
      assert(before.hash, "Quote RPC returned a block without a hash");
      const after = await client.getBlock({ blockTag: "latest" });
      if (after.number !== before.number || after.hash !== before.hash) continue;
      assert(before.baseFeePerGas && before.baseFeePerGas > 0n, "Pinned quote block lacks a positive base fee");

      const timestampMs = Number(before.timestamp * 1_000n);
      assert(Number.isSafeInteger(timestampMs), "Pinned block timestamp is outside the safe integer range");
      return await this.verifiedSource(
        client,
        deployment,
        scope,
        before.number,
        before.hash,
        timestampMs,
        before.baseFeePerGas,
      );
    }
    throw new Error("Quote RPC head changed during pinning; retry the request");
  }
}
