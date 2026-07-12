import {isAbsolute, relative, resolve} from "node:path";
import {fileURLToPath} from "node:url";

import {
  decodeAbiParameters,
  decodeFunctionData,
  getAddress,
  isAddress,
  isHex,
  keccak256,
  parseAbi,
  zeroAddress,
  type Hex,
} from "viem";

import {
  deriveV4PoolId,
  ROBINHOOD_MAINNET_CHAIN_ID,
  readRouteConfigFile,
  type RewardRoute,
  type RouteConfig,
} from "./route-config.ts";
import type {Address, Hex32} from "./types.ts";
import type {SnapshotExclusionPolicy} from "./types.ts";

export const OFFICIAL_PUBLIC_MAINNET_RPC = "https://rpc.mainnet.chain.robinhood.com/";
export const LIVE_MAINNET_ACK = "ENABLE_THE_MEMES_REWARD_BOT_MAINNET_4663";
export const HOLDER_POLL_INTERVAL_MS = 3_000;
export const CYCLE_INTERVAL_MS = 30 * 60 * 1_000;

export const HARD_MAX_TRANSACTION_GAS = 5_000_000n;
export const HARD_MAX_FEE_PER_GAS_WEI = 100_000_000_000n;
export const HARD_MAX_PRIORITY_FEE_PER_GAS_WEI = 10_000_000_000n;
export const HARD_MAX_NATIVE_VALUE_WEI = 100_000_000_000_000_000n;

const APPROVE_ABI = parseAbi(["function approve(address spender, uint256 amount) returns (bool)"]);
const WETH_WITHDRAW_ABI = parseAbi(["function withdraw(uint256 amount)"]);
const V2_ROUTER_ABI = parseAbi([
  "function swapExactTokensForTokens(uint256 amountIn, uint256 amountOutMinimum, address[] path, address recipient, uint256 deadline) returns (uint256[] amounts)",
]);
const V3_EXACT_INPUT_SINGLE_ABI = parseAbi([
  "function exactInputSingle((address tokenIn, address tokenOut, uint24 fee, address recipient, uint256 amountIn, uint256 amountOutMinimum, uint160 sqrtPriceLimitX96) params) payable returns (uint256 amountOut)",
]);
const V3_MULTICALL_ABI = parseAbi([
  "function multicall(uint256 deadline, bytes[] data) payable returns (bytes[] results)",
]);
const V4_ROUTER_ABI = parseAbi([
  "function execute(bytes commands, bytes[] inputs, uint256 deadline) payable",
]);
const V4_INPUT_PARAMETERS = [
  {type: "bytes"},
  {type: "bytes[]"},
] as const;
const V4_SWAP_PARAMETERS = [{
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
}] as const;
const V4_SETTLE_PARAMETERS = [{type: "address"}, {type: "uint256"}] as const;
const V4_TAKE_PARAMETERS = [{type: "address"}, {type: "uint256"}] as const;
const PAYOUT_ABI = parseAbi([
  "function pushBatch(uint256 cycleId, address token, address[] recipients, uint256[] amounts) returns (bytes32 batchId)",
]);

type Environment = Readonly<Record<string, string | undefined>>;

export interface RuntimeCaps {
  readonly maximumNativeValueWei: bigint;
  readonly maximumGas: bigint;
  readonly maximumFeePerGasWei: bigint;
  readonly maximumPriorityFeePerGasWei: bigint;
  readonly maximumWethInputPerTransactionWei: bigint;
}

export interface RuntimeConfig {
  readonly mode: "dry-run" | "live";
  readonly chainId: typeof ROBINHOOD_MAINNET_CHAIN_ID;
  readonly routeConfig: RouteConfig;
  readonly repositoryRoot: string;
  readonly primaryRpcUrl: string;
  readonly secondaryRpcUrl: string | null;
  readonly operator: Address | null;
  readonly metfToken: Address | null;
  readonly metfCreationBlock: bigint | null;
  readonly batchPayout: Address | null;
  readonly batchPayoutCodeHash: Hex32 | null;
  readonly snapshotExclusions: SnapshotExclusionPolicy | null;
  readonly signerKeyFile: string | null;
  readonly alertWebhookUrl: string | null;
  readonly stateDirectory: string;
  readonly pollIntervalMs: typeof HOLDER_POLL_INTERVAL_MS;
  readonly cycleIntervalMs: typeof CYCLE_INTERVAL_MS;
  readonly caps: RuntimeCaps;
}

export interface RuntimeTransactionRequest {
  readonly chainId: number;
  readonly to: Address;
  readonly data: Hex;
  readonly value: bigint;
  readonly gas: bigint;
  readonly maxFeePerGas: bigint;
  readonly maxPriorityFeePerGas: bigint;
  readonly nonce: number;
}

export interface RuntimeCallAuthorization {
  /** Current wall-clock time used only to validate an encoded short deadline. */
  readonly nowSeconds: bigint;
  /** Exact remaining token amount from the frozen cycle manifest. */
  readonly maximumTokenAmount?: bigint;
  /** Exact admitted calldata hash. Mandatory for every signable transaction. */
  readonly expectedCalldataHash: Hex32;
}

function environmentContainsRawSignerSecret(environment: Environment): boolean {
  return Object.entries(environment).some(([key, value]) => {
    if (value === undefined || value === "") return false;
    return /(?:^|_)(?:PRIVATE_KEY|MNEMONIC|SEED_PHRASE)$/.test(key.toUpperCase());
  });
}

function parseAddress(value: string | undefined, label: string, required: boolean): Address | null {
  if (value === undefined || value === "") {
    if (required) throw new Error(`${label} is required in live mode`);
    return null;
  }
  if (!isAddress(value, {strict: true})) throw new Error(`${label} must be a checksummed EVM address`);
  const normalized = getAddress(value) as Address;
  if (normalized === zeroAddress) throw new Error(`${label} cannot be zero`);
  return normalized;
}

function parseAddressList(value: string | undefined, label: string, required: boolean): readonly Address[] {
  if (value === undefined || value === "") {
    if (required) throw new Error(`${label} is required in live mode`);
    return Object.freeze([]);
  }
  const result = value.split(",").map((entry, index) => {
    const candidate = entry.trim();
    const parsed = parseAddress(candidate, `${label}[${index}]`, true);
    if (parsed === null) throw new Error(`${label}[${index}] is required`);
    return parsed;
  });
  if (new Set(result).size !== result.length) throw new Error(`${label} must contain unique addresses`);
  return Object.freeze(result);
}

function parseHash(value: string | undefined, label: string, required: boolean): Hex32 | null {
  if (value === undefined || value === "") {
    if (required) throw new Error(`${label} is required in live mode`);
    return null;
  }
  if (!/^0x[0-9a-fA-F]{64}$/.test(value) || /^0x0{64}$/.test(value)) {
    throw new Error(`${label} must be a nonzero bytes32 value`);
  }
  return value.toLowerCase() as Hex32;
}

function parseUnsigned(value: string | undefined, label: string, fallback: bigint | null): bigint {
  if (value === undefined || value === "") {
    if (fallback === null) throw new Error(`${label} must be set explicitly in live mode`);
    return fallback;
  }
  if (!/^(?:0|[1-9][0-9]*)$/.test(value)) throw new Error(`${label} must be an unsigned decimal integer`);
  return BigInt(value);
}

function parseSafeNumber(value: string | undefined, label: string, required: boolean): bigint | null {
  if (value === undefined || value === "") {
    if (required) throw new Error(`${label} is required in live mode`);
    return null;
  }
  const parsed = parseUnsigned(value, label, null);
  if (parsed > BigInt(Number.MAX_SAFE_INTEGER)) throw new Error(`${label} exceeds the safe integer range`);
  return parsed;
}

function parseRpc(value: string, label: string, live: boolean): URL {
  let parsed: URL;
  try {
    parsed = new URL(value);
  } catch {
    throw new Error(`${label} must be a valid URL`);
  }
  const local = parsed.hostname === "localhost" || parsed.hostname === "127.0.0.1" || parsed.hostname === "::1";
  if (parsed.protocol !== "https:" && !(local && !live)) {
    throw new Error(`${label} must use HTTPS in live mode`);
  }
  if (parsed.hash !== "") throw new Error(`${label} cannot contain a URL fragment`);
  return parsed;
}

function parseAlertWebhook(value: string | undefined, live: boolean): string | null {
  if (value === undefined || value === "") {
    if (live) throw new Error("REWARD_BOT_ALERT_WEBHOOK_URL is required in live mode");
    return null;
  }
  let parsed: URL;
  try {
    parsed = new URL(value);
  } catch {
    throw new Error("REWARD_BOT_ALERT_WEBHOOK_URL must be a valid URL");
  }
  if (parsed.protocol !== "https:") {
    throw new Error("REWARD_BOT_ALERT_WEBHOOK_URL must use HTTPS");
  }
  if (parsed.username !== "" || parsed.password !== "") {
    throw new Error("REWARD_BOT_ALERT_WEBHOOK_URL cannot contain credentials");
  }
  if (parsed.hash !== "") {
    throw new Error("REWARD_BOT_ALERT_WEBHOOK_URL cannot contain a fragment");
  }
  return parsed.toString();
}

function isOfficialPublicRpc(url: URL): boolean {
  return url.hostname.toLowerCase() === "rpc.mainnet.chain.robinhood.com";
}

function requireLiveRpcPair(primary: URL, secondary: URL | null): asserts secondary is URL {
  if (isOfficialPublicRpc(primary)) {
    throw new Error("the official public Robinhood RPC is read-only/dry-run infrastructure, not a live signer RPC");
  }
  if (secondary === null) throw new Error("a second independent production RPC is required in live mode");
  if (isOfficialPublicRpc(secondary)) {
    throw new Error("the official public Robinhood RPC cannot be a live signer RPC");
  }
  if (primary.hostname.toLowerCase() === secondary.hostname.toLowerCase()) {
    throw new Error("live RPC endpoints must use independent provider hostnames");
  }
}

export function parseRuntimeConfig(
  environment: Environment,
  routeConfig: RouteConfig,
  repositoryRoot: string,
): RuntimeConfig {
  if (environmentContainsRawSignerSecret(environment)) {
    throw new Error("raw signer secrets are forbidden in environment variables");
  }

  const modeValue = environment.REWARD_BOT_MODE ?? "dry-run";
  if (modeValue !== "dry-run" && modeValue !== "live") {
    throw new Error("REWARD_BOT_MODE must be dry-run or live");
  }
  const live = modeValue === "live";
  const resolvedRepositoryRoot = resolve(repositoryRoot);
  if (routeConfig.chainId !== ROBINHOOD_MAINNET_CHAIN_ID) throw new Error("route config is not for Robinhood mainnet");

  const chainId = Number(parseUnsigned(
    environment.REWARD_BOT_CHAIN_ID,
    "REWARD_BOT_CHAIN_ID",
    BigInt(ROBINHOOD_MAINNET_CHAIN_ID),
  ));
  if (chainId !== ROBINHOOD_MAINNET_CHAIN_ID) {
    throw new Error(`runtime chain must be Robinhood mainnet ${ROBINHOOD_MAINNET_CHAIN_ID}`);
  }
  if (live && environment.REWARD_BOT_LIVE_ACK !== LIVE_MAINNET_ACK) {
    throw new Error(`live mode requires the exact REWARD_BOT_LIVE_ACK value ${LIVE_MAINNET_ACK}`);
  }

  const primary = parseRpc(environment.REWARD_BOT_PRIMARY_RPC_URL ?? OFFICIAL_PUBLIC_MAINNET_RPC, "primary RPC", live);
  const secondary = environment.REWARD_BOT_SECONDARY_RPC_URL === undefined
    ? null
    : parseRpc(environment.REWARD_BOT_SECONDARY_RPC_URL, "secondary RPC", live);
  if (live) requireLiveRpcPair(primary, secondary);

  const signerKeyFileValue = environment.REWARD_BOT_SIGNER_KEY_FILE;
  let signerKeyFile: string | null = null;
  if (live) {
    if (signerKeyFileValue === undefined || signerKeyFileValue === "") {
      throw new Error("REWARD_BOT_SIGNER_KEY_FILE is required in live mode");
    }
    if (!signerKeyFileValue.startsWith("/")) {
      throw new Error("REWARD_BOT_SIGNER_KEY_FILE must be an absolute path");
    }
    signerKeyFile = resolve(signerKeyFileValue);
  } else if (signerKeyFileValue !== undefined && signerKeyFileValue !== "") {
    throw new Error("dry-run mode must not receive a signer key file");
  }

  const stateDirectoryValue = environment.REWARD_BOT_STATE_DIRECTORY;
  if (live && (stateDirectoryValue === undefined || stateDirectoryValue === "")) {
    throw new Error("REWARD_BOT_STATE_DIRECTORY is required in live mode");
  }
  if (live && stateDirectoryValue !== undefined && !isAbsolute(stateDirectoryValue)) {
    throw new Error("REWARD_BOT_STATE_DIRECTORY must be an absolute path in live mode");
  }
  const stateDirectory = resolve(
    stateDirectoryValue === undefined || stateDirectoryValue === ""
      ? resolve(resolvedRepositoryRoot, "reward-bot/.state")
      : stateDirectoryValue,
  );
  const stateRelativeToRepository = relative(resolvedRepositoryRoot, stateDirectory);
  if (live && (stateRelativeToRepository === ""
    || (!stateRelativeToRepository.startsWith("..") && !isAbsolute(stateRelativeToRepository)))) {
    throw new Error("live state directory must be outside the repository");
  }

  const maximumNativeValueWei = parseUnsigned(
    environment.REWARD_BOT_MAX_NATIVE_VALUE_WEI,
    "REWARD_BOT_MAX_NATIVE_VALUE_WEI",
    live ? null : routeConfig.policy.maximumInputPerTokenWei,
  );
  const maximumGas = parseUnsigned(
    environment.REWARD_BOT_MAX_GAS,
    "REWARD_BOT_MAX_GAS",
    live ? null : 3_000_000n,
  );
  const maximumFeePerGasWei = parseUnsigned(
    environment.REWARD_BOT_MAX_FEE_PER_GAS_WEI,
    "REWARD_BOT_MAX_FEE_PER_GAS_WEI",
    live ? null : 50_000_000_000n,
  );
  const maximumPriorityFeePerGasWei = parseUnsigned(
    environment.REWARD_BOT_MAX_PRIORITY_FEE_PER_GAS_WEI,
    "REWARD_BOT_MAX_PRIORITY_FEE_PER_GAS_WEI",
    live ? null : 2_000_000_000n,
  );
  const maximumWethInputPerTransactionWei = parseUnsigned(
    environment.REWARD_BOT_MAX_WETH_INPUT_PER_TX_WEI,
    "REWARD_BOT_MAX_WETH_INPUT_PER_TX_WEI",
    live ? null : routeConfig.policy.maximumInputPerTokenWei,
  );

  if (maximumNativeValueWei === 0n || maximumNativeValueWei > HARD_MAX_NATIVE_VALUE_WEI) {
    throw new Error("maximum native transaction value must be positive and at most 0.1 ETH");
  }
  if (maximumGas === 0n || maximumGas > HARD_MAX_TRANSACTION_GAS) {
    throw new Error("maximum transaction gas must be positive and at most 5000000");
  }
  if (maximumFeePerGasWei === 0n || maximumFeePerGasWei > HARD_MAX_FEE_PER_GAS_WEI) {
    throw new Error("maximum fee per gas is outside the hard runtime cap");
  }
  if (maximumPriorityFeePerGasWei > maximumFeePerGasWei
    || maximumPriorityFeePerGasWei > HARD_MAX_PRIORITY_FEE_PER_GAS_WEI) {
    throw new Error("maximum priority fee per gas is outside the hard runtime cap");
  }
  if (maximumWethInputPerTransactionWei === 0n
    || maximumWethInputPerTransactionWei > routeConfig.policy.maximumInputPerTokenWei) {
    throw new Error("maximum WETH input exceeds the route policy");
  }

  const metfCreationBlock = parseSafeNumber(
    environment.REWARD_BOT_METF_CREATION_BLOCK,
    "REWARD_BOT_METF_CREATION_BLOCK",
    live,
  );
  if (metfCreationBlock !== null && metfCreationBlock === 0n) {
    throw new Error("REWARD_BOT_METF_CREATION_BLOCK must be positive");
  }

  const operator = parseAddress(environment.REWARD_BOT_OPERATOR_ADDRESS, "REWARD_BOT_OPERATOR_ADDRESS", live);
  const metfToken = parseAddress(environment.REWARD_BOT_METF_TOKEN, "REWARD_BOT_METF_TOKEN", live);
  const batchPayout = parseAddress(environment.REWARD_BOT_BATCH_PAYOUT, "REWARD_BOT_BATCH_PAYOUT", live);
  const poolAddresses = parseAddressList(
    environment.REWARD_BOT_METF_POOL_ADDRESSES,
    "REWARD_BOT_METF_POOL_ADDRESSES",
    live,
  );
  const defaultBurn = getAddress("0x000000000000000000000000000000000000dEaD") as Address;
  const additionalBurns = parseAddressList(
    environment.REWARD_BOT_ADDITIONAL_BURN_ADDRESSES,
    "REWARD_BOT_ADDITIONAL_BURN_ADDRESSES",
    false,
  );
  const burnAddresses = Object.freeze([defaultBurn, ...additionalBurns]);
  if (new Set(burnAddresses).size !== burnAddresses.length) {
    throw new Error("burn-address exclusions must be unique");
  }
  if (operator !== null && poolAddresses.includes(operator)) {
    throw new Error("operator address cannot be configured as an mETF pool");
  }
  if (batchPayout !== null && poolAddresses.includes(batchPayout)) {
    throw new Error("DirectBatchPayout address cannot be configured as an mETF pool");
  }
  if (metfToken !== null && poolAddresses.includes(metfToken)) {
    throw new Error("mETF token address cannot be configured as an mETF pool");
  }
  const snapshotExclusions = operator !== null && batchPayout !== null && poolAddresses.length > 0
    ? Object.freeze({
      operator,
      payout: batchPayout,
      burnAddresses,
      poolAddresses,
    })
    : null;

  return Object.freeze({
    mode: modeValue,
    chainId: ROBINHOOD_MAINNET_CHAIN_ID,
    routeConfig,
    repositoryRoot: resolvedRepositoryRoot,
    primaryRpcUrl: primary.toString(),
    secondaryRpcUrl: secondary?.toString() ?? null,
    operator,
    metfToken,
    metfCreationBlock,
    batchPayout,
    batchPayoutCodeHash: parseHash(
      environment.REWARD_BOT_BATCH_PAYOUT_CODE_HASH,
      "REWARD_BOT_BATCH_PAYOUT_CODE_HASH",
      live,
    ),
    snapshotExclusions,
    signerKeyFile,
    alertWebhookUrl: parseAlertWebhook(environment.REWARD_BOT_ALERT_WEBHOOK_URL, live),
    stateDirectory,
    pollIntervalMs: HOLDER_POLL_INTERVAL_MS,
    cycleIntervalMs: CYCLE_INTERVAL_MS,
    caps: Object.freeze({
      maximumNativeValueWei,
      maximumGas,
      maximumFeePerGasWei,
      maximumPriorityFeePerGasWei,
      maximumWethInputPerTransactionWei,
    }),
  });
}

export async function loadRuntimeConfig(environment: Environment = process.env): Promise<RuntimeConfig> {
  const routePath = environment.REWARD_BOT_ROUTE_CONFIG
    ?? fileURLToPath(new URL("../config/routes.mainnet.json", import.meta.url));
  const repositoryRoot = fileURLToPath(new URL("../..", import.meta.url));
  const routeConfig = await readRouteConfigFile(routePath);
  return parseRuntimeConfig(environment, routeConfig, repositoryRoot);
}

function ensureTransactionEnvelope(config: RuntimeConfig, request: RuntimeTransactionRequest): void {
  if (config.mode !== "live") throw new Error("transaction signing is disabled in dry-run mode");
  if (request.chainId !== ROBINHOOD_MAINNET_CHAIN_ID) throw new Error("transaction chain is not Robinhood mainnet");
  if (!Number.isSafeInteger(request.nonce) || request.nonce < 0) throw new Error("transaction nonce is invalid");
  if (!isAddress(request.to, {strict: true}) || !isHex(request.data) || request.data.length < 10) {
    throw new Error("transaction target or calldata is malformed");
  }
  if (request.value < 0n || request.value > config.caps.maximumNativeValueWei) {
    throw new Error("transaction native value exceeds its cap");
  }
  if (request.gas <= 0n || request.gas > config.caps.maximumGas) {
    throw new Error("transaction gas exceeds its cap");
  }
  if (request.maxFeePerGas <= 0n || request.maxFeePerGas > config.caps.maximumFeePerGasWei) {
    throw new Error("transaction max fee per gas exceeds its cap");
  }
  if (request.maxPriorityFeePerGas < 0n
    || request.maxPriorityFeePerGas > config.caps.maximumPriorityFeePerGasWei
    || request.maxPriorityFeePerGas > request.maxFeePerGas) {
    throw new Error("transaction priority fee exceeds its cap");
  }
}

function requireZeroValue(request: RuntimeTransactionRequest): void {
  if (request.value !== 0n) throw new Error("this allowlisted call cannot transfer native value");
}

function requireInputCap(config: RuntimeConfig, amount: bigint): void {
  if (amount <= 0n || amount > config.caps.maximumWethInputPerTransactionWei) {
    throw new Error("route input exceeds the per-transaction WETH cap");
  }
}

function requireExactAdmittedCalldata(request: RuntimeTransactionRequest, authorization: RuntimeCallAuthorization): void {
  if (keccak256(request.data).toLowerCase() !== authorization.expectedCalldataHash.toLowerCase()) {
    throw new Error("transaction calldata does not match the exact admitted intent");
  }
}

function requireDeadline(config: RuntimeConfig, deadline: bigint, nowSeconds: bigint): void {
  if (nowSeconds < 0n || deadline < nowSeconds) throw new Error("transaction deadline is stale");
  if (deadline - nowSeconds > BigInt(config.routeConfig.policy.transactionDeadlineSeconds)) {
    throw new Error("transaction deadline exceeds the route policy");
  }
}

function routeForToken(config: RuntimeConfig, token: string, venue: RewardRoute["venue"]): RewardRoute {
  const normalized = getAddress(token);
  const route = config.routeConfig.routes.find((candidate) => candidate.token === normalized && candidate.venue === venue);
  if (route === undefined) throw new Error("router calldata references a token outside the ten-token allowlist");
  return route;
}

function assertSortedUniqueRecipients(recipients: readonly Address[], amounts: readonly bigint[]): bigint {
  if (recipients.length === 0 || recipients.length > 32 || recipients.length !== amounts.length) {
    throw new Error("payout batch size is outside the bounded contract policy");
  }
  let previous = 0n;
  let total = 0n;
  for (let index = 0; index < recipients.length; index += 1) {
    const recipient = recipients[index]!;
    const numeric = BigInt(recipient);
    const amount = amounts[index]!;
    if (recipient === zeroAddress || (index !== 0 && numeric <= previous)) {
      throw new Error("payout recipients must be nonzero, unique and strictly sorted");
    }
    if (amount <= 0n) throw new Error("payout amounts must be positive");
    previous = numeric;
    total += amount;
  }
  return total;
}

/**
 * Final target/selector/cap boundary immediately before local signing.
 * Route admission, quoting and simulation remain separate mandatory gates.
 */
export function assertAuthorizedRuntimeTransaction(
  config: RuntimeConfig,
  request: RuntimeTransactionRequest,
  authorization: RuntimeCallAuthorization,
): void {
  ensureTransactionEnvelope(config, request);
  requireExactAdmittedCalldata(request, authorization);
  if (config.operator === null || config.batchPayout === null) {
    throw new Error("live operator and payout identities are not configured");
  }
  const target = getAddress(request.to) as Address;
  const weth = config.routeConfig.pinnedInfrastructure.weth.address;
  const v2Router = config.routeConfig.pinnedInfrastructure.v2Router.address;
  const v3Router = config.routeConfig.pinnedInfrastructure.v3Router.address;
  const v4Router = config.routeConfig.pinnedInfrastructure.v4UniversalRouter.address;

  if (target === weth) {
    requireZeroValue(request);
    try {
      const decoded = decodeFunctionData({abi: APPROVE_ABI, data: request.data});
      const [spender, amount] = decoded.args;
      const allowedSpenders = new Set([v2Router, v3Router]);
      if (!allowedSpenders.has(getAddress(spender) as Address)) throw new Error("WETH approval spender is not allowlisted");
      if (amount !== 0n) {
        if (authorization.maximumTokenAmount === undefined
          || authorization.maximumTokenAmount <= 0n
          || authorization.maximumTokenAmount > config.caps.maximumWethInputPerTransactionWei) {
          throw new Error("WETH approval requires the exact admitted route input");
        }
        if (amount !== authorization.maximumTokenAmount) {
          throw new Error("WETH approval must equal the exact admitted route input or zero reset");
        }
      }
      return;
    } catch (error) {
      if (error instanceof Error && /approval/.test(error.message)) throw error;
    }
    const decoded = decodeFunctionData({abi: WETH_WITHDRAW_ABI, data: request.data});
    const [amount] = decoded.args;
    requireInputCap(config, amount);
    if (authorization.maximumTokenAmount === undefined || amount !== authorization.maximumTokenAmount) {
      throw new Error("WETH withdrawal must equal the exact admitted native-route input");
    }
    return;
  }

  const rewardRoute = config.routeConfig.routes.find((route) => route.token === target);
  if (rewardRoute !== undefined) {
    requireZeroValue(request);
    const decoded = decodeFunctionData({abi: APPROVE_ABI, data: request.data});
    const [spender, amount] = decoded.args;
    if (getAddress(spender) !== config.batchPayout) throw new Error("reward-token approval spender must be DirectBatchPayout");
    if (amount !== 0n) {
      if (authorization.maximumTokenAmount === undefined || authorization.maximumTokenAmount <= 0n) {
        throw new Error("reward-token approval requires an exact frozen-manifest cap");
      }
      if (amount !== authorization.maximumTokenAmount) {
        throw new Error("reward-token approval must equal the exact frozen-manifest amount or zero reset");
      }
    }
    return;
  }

  if (target === v2Router) {
    const decoded = decodeFunctionData({abi: V2_ROUTER_ABI, data: request.data});
    requireZeroValue(request);
    const [amountIn, amountOutMinimum, path, recipient, deadline] = decoded.args;
    if (path.length !== 2 || getAddress(path[0]!) !== weth) throw new Error("v2 path must be exactly WETH to reward token");
    const route = routeForToken(config, path[1]!, "v2");
    if (route.venue !== "v2") throw new Error("v2 route mismatch");
    if (getAddress(recipient) !== config.operator) throw new Error("v2 recipient must be the operator");
    if (amountOutMinimum <= 0n) throw new Error("v2 minimum output must be positive");
    requireInputCap(config, amountIn);
    requireDeadline(config, deadline, authorization.nowSeconds);
    return;
  }

  if (target === v3Router) {
    requireZeroValue(request);
    const outer = decodeFunctionData({abi: V3_MULTICALL_ABI, data: request.data});
    const [deadline, calls] = outer.args;
    requireDeadline(config, deadline, authorization.nowSeconds);
    if (calls.length !== 1) throw new Error("v3 multicall must contain exactly one typed swap");
    const decoded = decodeFunctionData({abi: V3_EXACT_INPUT_SINGLE_ABI, data: calls[0]!});
    const [params] = decoded.args;
    if (getAddress(params.tokenIn) !== weth) throw new Error("v3 input token must be WETH");
    const route = routeForToken(config, params.tokenOut, "v3");
    if (route.venue !== "v3" || params.fee !== route.fee) throw new Error("v3 pool fee does not match the pinned route");
    if (getAddress(params.recipient) !== config.operator) throw new Error("v3 recipient must be the operator");
    if (params.amountOutMinimum <= 0n) throw new Error("v3 minimum output must be positive");
    if (params.sqrtPriceLimitX96 === 0n) throw new Error("v3 sqrtPriceLimitX96 must be a bounded nonzero limit");
    requireInputCap(config, params.amountIn);
    return;
  }

  if (target === v4Router) {
    const decoded = decodeFunctionData({abi: V4_ROUTER_ABI, data: request.data});
    const [commands, inputs, deadline] = decoded.args;
    requireDeadline(config, deadline, authorization.nowSeconds);
    if (commands.toLowerCase() !== "0x10" || inputs.length !== 1) {
      throw new Error("v4 router must contain exactly one V4_SWAP command");
    }
    requireInputCap(config, request.value);
    if (authorization.maximumTokenAmount === undefined || request.value !== authorization.maximumTokenAmount) {
      throw new Error("v4 native value must equal the exact admitted per-leg input");
    }
    const [actions, parameters] = decodeAbiParameters(V4_INPUT_PARAMETERS, inputs[0]!);
    if (actions.toLowerCase() !== "0x060c0f" || parameters.length !== 3) {
      throw new Error("v4 input must contain exactly SWAP_EXACT_IN_SINGLE, SETTLE_ALL and TAKE_ALL");
    }
    const [swap] = decodeAbiParameters(V4_SWAP_PARAMETERS, parameters[0]!);
    const [settleCurrency, settleAmount] = decodeAbiParameters(V4_SETTLE_PARAMETERS, parameters[1]!);
    const [takeCurrency, takeMinimum] = decodeAbiParameters(V4_TAKE_PARAMETERS, parameters[2]!);
    const route = config.routeConfig.routes.find((candidate) => candidate.venue === "v4");
    if (route === undefined || route.venue !== "v4") throw new Error("configured v4 route is unavailable");
    const poolKey = {
      currency0: getAddress(swap.poolKey.currency0) as Address,
      currency1: getAddress(swap.poolKey.currency1) as Address,
      fee: swap.poolKey.fee,
      tickSpacing: swap.poolKey.tickSpacing,
      hooks: getAddress(swap.poolKey.hooks) as Address,
    };
    if (deriveV4PoolId(poolKey) !== route.poolId
      || poolKey.currency0 !== route.currency0
      || poolKey.currency1 !== route.currency1
      || poolKey.fee !== route.fee
      || poolKey.tickSpacing !== route.tickSpacing
      || poolKey.hooks !== route.hooks) {
      throw new Error("v4 input PoolKey differs from the pinned route");
    }
    if (!swap.zeroForOne || swap.amountIn !== request.value || swap.amountOutMinimum <= 0n
      || swap.hookData !== "0x") {
      throw new Error("v4 swap direction, input, minimum output or hookData is invalid");
    }
    const expectedMinHopPriceX36 = swap.amountOutMinimum * 10n ** 36n / swap.amountIn;
    if (swap.minHopPriceX36 !== expectedMinHopPriceX36 || swap.minHopPriceX36 <= 0n) {
      throw new Error("v4 min-hop price does not match the admitted input and minimum output");
    }
    if (getAddress(settleCurrency) !== zeroAddress || settleAmount !== swap.amountIn) {
      throw new Error("v4 SETTLE_ALL must settle the exact native input");
    }
    if (getAddress(takeCurrency) !== route.token || takeMinimum !== swap.amountOutMinimum) {
      throw new Error("v4 TAKE_ALL must deliver the pinned reward token at the exact minimum");
    }
    return;
  }

  if (target === config.batchPayout) {
    requireZeroValue(request);
    const decoded = decodeFunctionData({abi: PAYOUT_ABI, data: request.data});
    const [cycleId, token, recipients, amounts] = decoded.args;
    if (cycleId <= 0n) throw new Error("payout cycle ID must be positive");
    routeForToken(config, token, config.routeConfig.routes.find((route) => route.token === getAddress(token))?.venue ?? "v2");
    const total = assertSortedUniqueRecipients(recipients as readonly Address[], amounts);
    if (authorization.maximumTokenAmount === undefined || authorization.maximumTokenAmount <= 0n) {
      throw new Error("payout requires an exact remaining frozen-manifest cap");
    }
    if (total > authorization.maximumTokenAmount) throw new Error("payout exceeds the remaining frozen-manifest cap");
    return;
  }

  throw new Error("transaction target is outside the runtime allowlist");
}
