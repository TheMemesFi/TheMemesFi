import assert from "node:assert/strict";
import test from "node:test";

import {
  encodeAbiParameters,
  encodeFunctionData,
  getAddress,
  keccak256,
  parseAbi,
  zeroAddress,
  type Hex,
} from "viem";

import {
  CYCLE_INTERVAL_MS,
  HOLDER_POLL_INTERVAL_MS,
  LIVE_MAINNET_ACK,
  OFFICIAL_PUBLIC_MAINNET_RPC,
  assertAuthorizedRuntimeTransaction,
  parseRuntimeConfig,
  type RuntimeConfig,
  type RuntimeTransactionRequest,
} from "../src/runtime-config.ts";
import {readRouteConfigFile} from "../src/route-config.ts";
import type {Address, Hex32} from "../src/types.ts";

const APPROVE_ABI = parseAbi(["function approve(address spender, uint256 amount) returns (bool)"]);
const V2_ABI = parseAbi([
  "function swapExactTokensForTokens(uint256 amountIn, uint256 amountOutMinimum, address[] path, address recipient, uint256 deadline) returns (uint256[] amounts)",
]);
const V2_ETH_ABI = parseAbi([
  "function swapExactETHForTokens(uint256 amountOutMinimum, address[] path, address recipient, uint256 deadline) payable returns (uint256[] amounts)",
]);
const V3_INNER_ABI = parseAbi([
  "function exactInputSingle((address tokenIn, address tokenOut, uint24 fee, address recipient, uint256 amountIn, uint256 amountOutMinimum, uint160 sqrtPriceLimitX96) params) payable returns (uint256 amountOut)",
]);
const V3_OUTER_ABI = parseAbi(["function multicall(uint256 deadline, bytes[] data) payable returns (bytes[] results)"]);
const V4_ABI = parseAbi(["function execute(bytes commands, bytes[] inputs, uint256 deadline) payable"]);
const PAYOUT_ABI = parseAbi([
  "function pushBatch(uint256 cycleId, address token, address[] recipients, uint256[] amounts) returns (bytes32 batchId)",
]);

const OPERATOR = getAddress("0x1000000000000000000000000000000000000001") as Address;
const METF = getAddress("0x2000000000000000000000000000000000000002") as Address;
const PAYOUT = getAddress("0x3000000000000000000000000000000000000003") as Address;
const OUTSIDER = getAddress("0x4000000000000000000000000000000000000004") as Address;
const METF_POOL = getAddress("0x5000000000000000000000000000000000000005") as Address;
const CODE_HASH = `0x${"12".repeat(32)}` as Hex32;

const routeConfig = await readRouteConfigFile(new URL("../config/routes.mainnet.json", import.meta.url));

function liveEnvironment(overrides: Record<string, string | undefined> = {}): Record<string, string | undefined> {
  return {
    REWARD_BOT_MODE: "live",
    REWARD_BOT_CHAIN_ID: "4663",
    REWARD_BOT_LIVE_ACK: LIVE_MAINNET_ACK,
    REWARD_BOT_PRIMARY_RPC_URL: "https://provider-one.example/rpc",
    REWARD_BOT_SECONDARY_RPC_URL: "https://provider-two.example/rpc",
    REWARD_BOT_OPERATOR_ADDRESS: OPERATOR,
    REWARD_BOT_METF_TOKEN: METF,
    REWARD_BOT_METF_CREATION_BLOCK: "100",
    REWARD_BOT_BATCH_PAYOUT: PAYOUT,
    REWARD_BOT_BATCH_PAYOUT_CODE_HASH: CODE_HASH,
    REWARD_BOT_METF_POOL_ADDRESSES: METF_POOL,
    REWARD_BOT_SIGNER_KEY_FILE: "/var/run/secrets/thememes-operator.key",
    REWARD_BOT_STATE_DIRECTORY: "/var/lib/thememes/reward-bot-state",
    REWARD_BOT_ALERT_WEBHOOK_URL: "https://alerts.example/hooks/thememes-runtime",
    REWARD_BOT_MAX_NATIVE_VALUE_WEI: "10000000000000000",
    REWARD_BOT_MAX_WETH_INPUT_PER_TX_WEI: "10000000000000000",
    REWARD_BOT_MAX_GAS: "3000000",
    REWARD_BOT_MAX_FEE_PER_GAS_WEI: "50000000000",
    REWARD_BOT_MAX_PRIORITY_FEE_PER_GAS_WEI: "2000000000",
    ...overrides,
  };
}

function request(to: Address, data: Hex, overrides: Partial<RuntimeTransactionRequest> = {}): RuntimeTransactionRequest {
  return {
    chainId: 4663,
    to,
    data,
    value: 0n,
    gas: 500_000n,
    maxFeePerGas: 10_000_000_000n,
    maxPriorityFeePerGas: 1_000_000_000n,
    nonce: 7,
    ...overrides,
  };
}

function liveConfig(overrides: Record<string, string | undefined> = {}): RuntimeConfig {
  return parseRuntimeConfig(liveEnvironment(overrides), routeConfig, "/repo/thememes");
}

function v4ExecutionData(overrides: {actions?: Hex; currency1?: Address} = {}): Hex {
  const route = routeConfig.routes.find((candidate) => candidate.venue === "v4");
  if (route === undefined || route.venue !== "v4") throw new Error("missing v4 fixture route");
  const amountIn = 1_000n;
  const amountOutMinimum = 5n;
  const swap = encodeAbiParameters([{
    type: "tuple",
    components: [
      {
        name: "poolKey",
        type: "tuple",
        components: [
          {name: "currency0", type: "address"},
          {name: "currency1", type: "address"},
          {name: "fee", type: "uint24"},
          {name: "tickSpacing", type: "int24"},
          {name: "hooks", type: "address"},
        ],
      },
      {name: "zeroForOne", type: "bool"},
      {name: "amountIn", type: "uint128"},
      {name: "amountOutMinimum", type: "uint128"},
      {name: "minHopPriceX36", type: "uint256"},
      {name: "hookData", type: "bytes"},
    ],
  }], [{
    poolKey: {
      currency0: route.currency0,
      currency1: overrides.currency1 ?? route.currency1,
      fee: route.fee,
      tickSpacing: route.tickSpacing,
      hooks: route.hooks,
    },
    zeroForOne: true,
    amountIn,
    amountOutMinimum,
    minHopPriceX36: amountOutMinimum * 10n ** 36n / amountIn,
    hookData: "0x",
  }]);
  const settle = encodeAbiParameters(
    [{type: "address"}, {type: "uint256"}],
    [zeroAddress, amountIn],
  );
  const take = encodeAbiParameters(
    [{type: "address"}, {type: "uint256"}],
    [route.token, amountOutMinimum],
  );
  const input = encodeAbiParameters(
    [{type: "bytes"}, {type: "bytes[]"}],
    [overrides.actions ?? "0x060c0f", [swap, settle, take]],
  );
  return encodeFunctionData({
    abi: V4_ABI,
    functionName: "execute",
    args: ["0x10", [input], 1_060n],
  });
}

test("dry-run is keyless by default and keeps the exact production schedules", () => {
  const config = parseRuntimeConfig({}, routeConfig, "/repo/thememes");
  assert.equal(config.mode, "dry-run");
  assert.equal(config.primaryRpcUrl, OFFICIAL_PUBLIC_MAINNET_RPC);
  assert.equal(config.signerKeyFile, null);
  assert.equal(config.operator, null);
  assert.equal(config.pollIntervalMs, HOLDER_POLL_INTERVAL_MS);
  assert.equal(config.cycleIntervalMs, CYCLE_INTERVAL_MS);
});

test("raw signer material in an environment variable is rejected without echoing it", () => {
  const secret = `0x${"ab".repeat(32)}`;
  assert.throws(
    () => parseRuntimeConfig({REWARD_BOT_PRIVATE_KEY: secret}, routeConfig, "/repo/thememes"),
    (error: unknown) => {
      assert(error instanceof Error);
      assert.match(error.message, /forbidden/);
      assert.equal(error.message.includes(secret), false);
      return true;
    },
  );
});

test("live mode requires exact acknowledgement, explicit caps and independent non-public RPCs", () => {
  const config = liveConfig();
  assert.equal(config.mode, "live");
  assert.equal(config.chainId, 4663);
  assert.equal(config.operator, OPERATOR);
  assert.equal(config.stateDirectory, "/var/lib/thememes/reward-bot-state");

  assert.throws(() => liveConfig({REWARD_BOT_LIVE_ACK: "yes"}), /exact REWARD_BOT_LIVE_ACK/);
  assert.throws(() => liveConfig({REWARD_BOT_STATE_DIRECTORY: undefined}), /STATE_DIRECTORY is required/);
  assert.throws(() => liveConfig({REWARD_BOT_STATE_DIRECTORY: "relative/state"}), /absolute path/);
  assert.throws(() => liveConfig({REWARD_BOT_STATE_DIRECTORY: "/repo/thememes/state"}), /outside the repository/);
  assert.throws(
    () => liveConfig({REWARD_BOT_PRIMARY_RPC_URL: OFFICIAL_PUBLIC_MAINNET_RPC}),
    /public Robinhood RPC/,
  );
  assert.throws(
    () => liveConfig({REWARD_BOT_SECONDARY_RPC_URL: "https://provider-one.example/other"}),
    /independent provider hostnames/,
  );
  assert.throws(() => liveConfig({REWARD_BOT_MAX_GAS: undefined}), /must be set explicitly/);
  assert.throws(
    () => liveConfig({REWARD_BOT_ALERT_WEBHOOK_URL: undefined}),
    /ALERT_WEBHOOK_URL is required/,
  );
});

test("live snapshot exclusions require unique pools separate from operator and payout", () => {
  const config = liveConfig();
  assert.deepEqual(config.snapshotExclusions?.poolAddresses, [METF_POOL]);
  assert.equal(config.snapshotExclusions?.burnAddresses.length, 1);
  assert.throws(() => liveConfig({REWARD_BOT_METF_POOL_ADDRESSES: undefined}), /required in live mode/);
  assert.throws(
    () => liveConfig({REWARD_BOT_METF_POOL_ADDRESSES: `${METF_POOL},${METF_POOL}`}),
    /unique/,
  );
  assert.throws(() => liveConfig({REWARD_BOT_METF_POOL_ADDRESSES: OPERATOR}), /operator address/);
});

test("live alert delivery is bound to an HTTPS webhook without URL userinfo", () => {
  const config = liveConfig();
  assert.equal(config.alertWebhookUrl, "https://alerts.example/hooks/thememes-runtime");
  assert.throws(
    () => liveConfig({REWARD_BOT_ALERT_WEBHOOK_URL: "http://alerts.example/hook"}),
    /must use HTTPS/,
  );
  assert.throws(
    () => liveConfig({REWARD_BOT_ALERT_WEBHOOK_URL: "https://user:secret@alerts.example/hook"}),
    /credentials/,
  );
  assert.throws(
    () => liveConfig({REWARD_BOT_ALERT_WEBHOOK_URL: "https://alerts.example/hook#secret"}),
    /fragment/,
  );
});

test("transaction boundary allows only exact token approvals and payout calls within manifest caps", () => {
  const config = liveConfig();
  const rewardToken = routeConfig.routes[0]!.token;
  const approval = encodeFunctionData({abi: APPROVE_ABI, functionName: "approve", args: [PAYOUT, 500n]});
  assert.doesNotThrow(() => assertAuthorizedRuntimeTransaction(
    config,
    request(rewardToken, approval),
    {nowSeconds: 1_000n, maximumTokenAmount: 500n, expectedCalldataHash: keccak256(approval)},
  ));
  assert.throws(() => assertAuthorizedRuntimeTransaction(
    config,
    request(rewardToken, approval),
    {nowSeconds: 1_000n, maximumTokenAmount: 499n, expectedCalldataHash: keccak256(approval)},
  ), /must equal/);

  const payout = encodeFunctionData({
    abi: PAYOUT_ABI,
    functionName: "pushBatch",
    args: [1n, rewardToken, [OPERATOR, METF], [200n, 300n]],
  });
  assert.doesNotThrow(() => assertAuthorizedRuntimeTransaction(
    config,
    request(PAYOUT, payout),
    {nowSeconds: 1_000n, maximumTokenAmount: 500n, expectedCalldataHash: keccak256(payout)},
  ));
  assert.throws(() => assertAuthorizedRuntimeTransaction(
    config,
    request(OUTSIDER, payout),
    {nowSeconds: 1_000n, maximumTokenAmount: 500n, expectedCalldataHash: keccak256(payout)},
  ), /outside the runtime allowlist/);

  const undersizedApproval = encodeFunctionData({abi: APPROVE_ABI, functionName: "approve", args: [PAYOUT, 499n]});
  assert.throws(() => assertAuthorizedRuntimeTransaction(
    config,
    request(rewardToken, undersizedApproval),
    {nowSeconds: 1_000n, maximumTokenAmount: 500n, expectedCalldataHash: keccak256(undersizedApproval)},
  ), /must equal/);
  const reset = encodeFunctionData({abi: APPROVE_ABI, functionName: "approve", args: [PAYOUT, 0n]});
  assert.doesNotThrow(() => assertAuthorizedRuntimeTransaction(
    config,
    request(rewardToken, reset),
    {nowSeconds: 1_000n, expectedCalldataHash: keccak256(reset)},
  ));
});

test("WETH approval is exact, resettable, and never grants the v4 router an allowance", () => {
  const config = liveConfig();
  const v3Router = routeConfig.pinnedInfrastructure.v3Router.address;
  const exact = encodeFunctionData({abi: APPROVE_ABI, functionName: "approve", args: [v3Router, 1_000n]});
  assert.doesNotThrow(() => assertAuthorizedRuntimeTransaction(
    config,
    request(routeConfig.fundingToken, exact),
    {nowSeconds: 1_000n, maximumTokenAmount: 1_000n, expectedCalldataHash: keccak256(exact)},
  ));
  const undersized = encodeFunctionData({abi: APPROVE_ABI, functionName: "approve", args: [v3Router, 999n]});
  assert.throws(() => assertAuthorizedRuntimeTransaction(
    config,
    request(routeConfig.fundingToken, undersized),
    {nowSeconds: 1_000n, maximumTokenAmount: 1_000n, expectedCalldataHash: keccak256(undersized)},
  ), /must equal/);
  const reset = encodeFunctionData({abi: APPROVE_ABI, functionName: "approve", args: [v3Router, 0n]});
  assert.doesNotThrow(() => assertAuthorizedRuntimeTransaction(
    config,
    request(routeConfig.fundingToken, reset),
    {nowSeconds: 1_000n, expectedCalldataHash: keccak256(reset)},
  ));
  const v4Approval = encodeFunctionData({
    abi: APPROVE_ABI,
    functionName: "approve",
    args: [routeConfig.pinnedInfrastructure.v4UniversalRouter.address, 1_000n],
  });
  assert.throws(() => assertAuthorizedRuntimeTransaction(
    config,
    request(routeConfig.fundingToken, v4Approval),
    {nowSeconds: 1_000n, maximumTokenAmount: 1_000n, expectedCalldataHash: keccak256(v4Approval)},
  ), /not allowlisted/);
});

test("typed v2 and deadline checks bind WETH, token, recipient and per-leg input", () => {
  const config = liveConfig();
  const route = routeConfig.routes.find((candidate) => candidate.venue === "v2")!;
  const data = encodeFunctionData({
    abi: V2_ABI,
    functionName: "swapExactTokensForTokens",
    args: [1_000n, 1n, [routeConfig.fundingToken, route.token], OPERATOR, 1_060n],
  });
  assert.doesNotThrow(() => assertAuthorizedRuntimeTransaction(
    config,
    request(routeConfig.pinnedInfrastructure.v2Router.address, data),
    {nowSeconds: 1_000n, expectedCalldataHash: keccak256(data)},
  ));
  const wrongRecipient = encodeFunctionData({
    abi: V2_ABI,
    functionName: "swapExactTokensForTokens",
    args: [1_000n, 1n, [routeConfig.fundingToken, route.token], OUTSIDER, 1_060n],
  });
  assert.throws(() => assertAuthorizedRuntimeTransaction(
    config,
    request(routeConfig.pinnedInfrastructure.v2Router.address, wrongRecipient),
    {nowSeconds: 1_000n, expectedCalldataHash: keccak256(wrongRecipient)},
  ), /recipient/);
  const nativeSwap = encodeFunctionData({
    abi: V2_ETH_ABI,
    functionName: "swapExactETHForTokens",
    args: [1n, [routeConfig.fundingToken, route.token], OPERATOR, 1_060n],
  });
  assert.throws(() => assertAuthorizedRuntimeTransaction(
    config,
    request(routeConfig.pinnedInfrastructure.v2Router.address, nativeSwap, {value: 1_000n}),
    {nowSeconds: 1_000n, expectedCalldataHash: keccak256(nativeSwap)},
  ));
  const alteredMinimum = encodeFunctionData({
    abi: V2_ABI,
    functionName: "swapExactTokensForTokens",
    args: [1_000n, 2n, [routeConfig.fundingToken, route.token], OPERATOR, 1_060n],
  });
  assert.throws(() => assertAuthorizedRuntimeTransaction(
    config,
    request(routeConfig.pinnedInfrastructure.v2Router.address, alteredMinimum),
    {nowSeconds: 1_000n, expectedCalldataHash: keccak256(data)},
  ), /exact admitted intent/);
});

test("v3 is restricted to one deadline-bound exactInputSingle for a pinned route", () => {
  const config = liveConfig();
  const route = routeConfig.routes.find((candidate) => candidate.venue === "v3")!;
  if (route.venue !== "v3") throw new Error("fixture route is not v3");
  const inner = encodeFunctionData({
    abi: V3_INNER_ABI,
    functionName: "exactInputSingle",
    args: [{
      tokenIn: routeConfig.fundingToken,
      tokenOut: route.token,
      fee: route.fee,
      recipient: OPERATOR,
      amountIn: 1_000n,
      amountOutMinimum: 1n,
      sqrtPriceLimitX96: 1n,
    }],
  });
  const outer = encodeFunctionData({abi: V3_OUTER_ABI, functionName: "multicall", args: [1_060n, [inner]]});
  assert.doesNotThrow(() => assertAuthorizedRuntimeTransaction(
    config,
    request(routeConfig.pinnedInfrastructure.v3Router.address, outer),
    {nowSeconds: 1_000n, expectedCalldataHash: keccak256(outer)},
  ));
  const unboundedInner = encodeFunctionData({
    abi: V3_INNER_ABI,
    functionName: "exactInputSingle",
    args: [{
      tokenIn: routeConfig.fundingToken,
      tokenOut: route.token,
      fee: route.fee,
      recipient: OPERATOR,
      amountIn: 1_000n,
      amountOutMinimum: 1n,
      sqrtPriceLimitX96: 0n,
    }],
  });
  const unboundedOuter = encodeFunctionData({
    abi: V3_OUTER_ABI,
    functionName: "multicall",
    args: [1_060n, [unboundedInner]],
  });
  assert.throws(() => assertAuthorizedRuntimeTransaction(
    config,
    request(routeConfig.pinnedInfrastructure.v3Router.address, unboundedOuter),
    {nowSeconds: 1_000n, expectedCalldataHash: keccak256(unboundedOuter)},
  ), /sqrtPriceLimitX96/);
});

test("v4 requires the single V4_SWAP command and exact separately admitted calldata hash", () => {
  const config = liveConfig();
  const data = v4ExecutionData();
  const tx = request(routeConfig.pinnedInfrastructure.v4UniversalRouter.address, data, {value: 1_000n});
  assert.doesNotThrow(() => assertAuthorizedRuntimeTransaction(
    config,
    tx,
    {nowSeconds: 1_000n, maximumTokenAmount: 1_000n, expectedCalldataHash: keccak256(data)},
  ));
  assert.throws(() => assertAuthorizedRuntimeTransaction(
    config,
    tx,
    {nowSeconds: 1_000n, maximumTokenAmount: 1_000n, expectedCalldataHash: CODE_HASH},
  ), /exact admitted intent/);

  const arbitraryActions = v4ExecutionData({actions: "0x060c0e"});
  assert.throws(() => assertAuthorizedRuntimeTransaction(
    config,
    request(routeConfig.pinnedInfrastructure.v4UniversalRouter.address, arbitraryActions, {value: 1_000n}),
    {nowSeconds: 1_000n, maximumTokenAmount: 1_000n, expectedCalldataHash: keccak256(arbitraryActions)},
  ), /SWAP_EXACT_IN_SINGLE/);

  const wrongPool = v4ExecutionData({currency1: OUTSIDER});
  assert.throws(() => assertAuthorizedRuntimeTransaction(
    config,
    request(routeConfig.pinnedInfrastructure.v4UniversalRouter.address, wrongPool, {value: 1_000n}),
    {nowSeconds: 1_000n, maximumTokenAmount: 1_000n, expectedCalldataHash: keccak256(wrongPool)},
  ), /PoolKey/);
});

test("envelope gas, fee, value and chain caps fail before signing", () => {
  const config = liveConfig();
  const approval = encodeFunctionData({
    abi: APPROVE_ABI,
    functionName: "approve",
    args: [routeConfig.pinnedInfrastructure.v3Router.address, 0n],
  });
  const base = request(routeConfig.fundingToken, approval);
  assert.throws(() => assertAuthorizedRuntimeTransaction(
    config,
    {...base, gas: config.caps.maximumGas + 1n},
    {nowSeconds: 1_000n, expectedCalldataHash: keccak256(approval)},
  ), /gas exceeds/);
  assert.throws(() => assertAuthorizedRuntimeTransaction(
    config,
    {...base, chainId: 1},
    {nowSeconds: 1_000n, expectedCalldataHash: keccak256(approval)},
  ), /not Robinhood mainnet/);
});
