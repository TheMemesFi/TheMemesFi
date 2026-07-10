import type { Address, Hex } from "viem";

export const PROJECT_CONTRACT_KEYS = [
  "metf",
  "basketVault",
  "zapRouter",
  "feeCollector",
  "feeHook",
  "genesisEscrow",
  "liquiditySeedEscrow",
  "liquidityLock",
] as const;

export const INFRASTRUCTURE_KEYS = [
  "poolManager",
  "positionManager",
  "universalRouter",
  "quoter",
  "permit2",
] as const;

export const UNDERLYING_INFRASTRUCTURE_KEYS = [
  "weth",
  "v2Router",
  "v2Factory",
  "v3Router",
  "v3Factory",
  "v3QuoterV2",
] as const;

export const BASKET_SYMBOLS = ["CASHCAT", "DIH", "ARROW", "MARIAN", "4663"] as const;

export type ProjectContractKey = (typeof PROJECT_CONTRACT_KEYS)[number];
export type InfrastructureKey = (typeof INFRASTRUCTURE_KEYS)[number];
export type UnderlyingInfrastructureKey = (typeof UNDERLYING_INFRASTRUCTURE_KEYS)[number];
export type BasketSymbol = (typeof BASKET_SYMBOLS)[number];

export interface ContractReceipt {
  address: Address;
  codehash: Hex;
  deploymentTx: Hex;
  sourceVerificationUrl: string;
  sourceVerificationStatus: "verified";
}

export interface InfrastructureReceipt {
  address: Address;
  codehash: Hex;
}

export interface BasketTokenReceipt {
  index: number;
  symbol: BasketSymbol;
  address: Address;
  decimals: number;
  codehash: Hex;
}

export interface RouteReceipt {
  index: number;
  token: Address;
  venue: "v2" | "v3";
  router: Address;
  factory: Address;
  pool: Address;
  fee: number;
  poolCodehash: Hex;
}

export interface ArtifactReference {
  path: string;
  sha256: string;
}

export interface QuoteServiceReceipt {
  status: "verified-live";
  endpoint: string;
  serviceVersion: string;
  serviceArtifactSha256: string;
  serviceIdentitySha256: string;
  gasPolicy: QuoteGasPolicy;
}

export interface QuoteGasPolicy {
  poolRouterOverhead: number;
  zapInBase: number;
  zapOutBase: number;
  v2Leg: number;
}

export interface DeploymentReceipt {
  receiptType: "metf.phase0.public-deployment";
  schemaVersion: 1;
  status: "verified-live";
  chainId: 4663 | 46630;
  networkName: string;
  gitCommit: string;
  compiler: { version: "0.8.26"; evmVersion: "cancun" };
  deploymentBlock: { number: number; hash: Hex; timestamp: number };
  contracts: Record<ProjectContractKey, ContractReceipt>;
  tokens: readonly [BasketTokenReceipt, BasketTokenReceipt, BasketTokenReceipt, BasketTokenReceipt, BasketTokenReceipt];
  routes: readonly [RouteReceipt, RouteReceipt, RouteReceipt, RouteReceipt, RouteReceipt];
  routeHash: Hex;
  canonicalPoolKey: {
    currency0: Address;
    currency1: Address;
    fee: 3000;
    tickSpacing: 60;
    hooks: Address;
    poolId: Hex;
  };
  infrastructure: Record<InfrastructureKey, InfrastructureReceipt>;
  underlyingInfrastructure: Record<UnderlyingInfrastructureKey, InfrastructureReceipt>;
  quoteService: QuoteServiceReceipt;
  evidence: {
    deploymentReceipt: ArtifactReference;
    buildInfo: ArtifactReference;
    canonicalCheckpoint: ArtifactReference;
    sourceVerification: ArtifactReference;
    quoteService: ArtifactReference;
    launchAttestation: ArtifactReference;
  };
  explorerBaseUrl: string;
}

export type QuoteDeploymentCandidate = Omit<DeploymentReceipt, "receiptType" | "status" | "evidence"> & {
  receiptType: "metf.phase0.public-deployment-candidate";
  status: "launch-candidate";
  evidence: Omit<DeploymentReceipt["evidence"], "launchAttestation">;
};

const ADDRESS_PATTERN = /^0x[0-9a-fA-F]{40}$/;
const HASH_PATTERN = /^0x[0-9a-fA-F]{64}$/;
const SHA256_PATTERN = /^[0-9a-f]{64}$/;
const COMMIT_PATTERN = /^[0-9a-f]{40}$/;
const ZERO_ADDRESS = "0x0000000000000000000000000000000000000000";
const ZERO_HASH = `0x${"0".repeat(64)}`;
const ZERO_SHA256 = "0".repeat(64);
const MAINNET_V3_QUOTER_V2 = "0x33e885ed0ec9bf04ecfb19341582aadcb4c8a9e7";
const EXPLORER_BY_CHAIN = {
  4663: "https://robinhoodchain.blockscout.com",
  46630: "https://explorer.testnet.chain.robinhood.com",
} as const;
const TOP_LEVEL_KEYS = [
  "receiptType",
  "schemaVersion",
  "status",
  "chainId",
  "networkName",
  "gitCommit",
  "compiler",
  "deploymentBlock",
  "contracts",
  "tokens",
  "routes",
  "routeHash",
  "canonicalPoolKey",
  "infrastructure",
  "underlyingInfrastructure",
  "quoteService",
  "evidence",
  "explorerBaseUrl",
] as const;

function record(value: unknown, label: string): Record<string, unknown> {
  if (!value || typeof value !== "object" || Array.isArray(value)) throw new Error(`${label} must be an object`);
  return value as Record<string, unknown>;
}

function text(value: unknown, label: string): string {
  if (typeof value !== "string" || value.length === 0) throw new Error(`${label} must be a non-empty string`);
  return value;
}

function integer(value: unknown, label: string, minimum = 0): number {
  if (typeof value !== "number" || !Number.isSafeInteger(value) || value < minimum) {
    throw new Error(`${label} must be a safe integer of at least ${minimum}`);
  }
  return value;
}

function address(value: unknown, label: string, allowZero = false): Address {
  const candidate = text(value, label);
  if (!ADDRESS_PATTERN.test(candidate) || (!allowZero && candidate.toLowerCase() === ZERO_ADDRESS)) {
    throw new Error(`${label} must be a valid ${allowZero ? "" : "non-zero "}address`);
  }
  return candidate as Address;
}

function hash(value: unknown, label: string, allowZero = false): Hex {
  const candidate = text(value, label);
  if (!HASH_PATTERN.test(candidate) || (!allowZero && candidate.toLowerCase() === ZERO_HASH)) {
    throw new Error(`${label} must be a ${allowZero ? "" : "non-zero "}32-byte hash`);
  }
  return candidate as Hex;
}

function sha256(value: unknown, label: string): string {
  const candidate = text(value, label);
  if (!SHA256_PATTERN.test(candidate) || candidate === ZERO_SHA256) throw new Error(`${label} must be a non-zero SHA-256`);
  return candidate;
}

function commit(value: unknown, label: string): string {
  const candidate = text(value, label);
  if (!COMMIT_PATTERN.test(candidate)) throw new Error(`${label} must be a lower-case 40-character hash`);
  return candidate;
}

function assertExactKeys(input: Record<string, unknown>, keys: readonly string[], label: string): void {
  const present = Object.keys(input).sort();
  const expected = [...keys].sort();
  if (present.length !== expected.length || present.some((key, index) => key !== expected[index])) {
    throw new Error(`${label} must contain exactly ${keys.join(", ")}`);
  }
}

function parseHttpsUrl(value: unknown, label: string): URL {
  const candidate = text(value, label);
  let parsed: URL;
  try {
    parsed = new URL(candidate);
  } catch {
    throw new Error(`${label} must be a real HTTPS URL`);
  }
  const host = parsed.hostname.toLowerCase();
  if (
    parsed.protocol !== "https:"
    || !host
    || parsed.username
    || parsed.password
    || parsed.hash
    || ["localhost", "example.com", "example.org", "example.net"].includes(host)
    || [".invalid", ".example", ".test", ".localhost"].some((suffix) => host.endsWith(suffix))
  ) {
    throw new Error(`${label} must be a real HTTPS URL`);
  }
  return parsed;
}

function sourceVerificationUrl(value: unknown, label: string, explorerBaseUrl: string, contractAddress: Address): string {
  const parsed = parseHttpsUrl(value, label);
  const explorer = new URL(explorerBaseUrl);
  if (
    parsed.origin !== explorer.origin
    || parsed.pathname.replace(/\/$/, "").toLowerCase() !== `/address/${contractAddress}`.toLowerCase()
    || parsed.search !== "?tab=contract"
  ) {
    throw new Error(`${label} must be the canonical explorer contract-verification URL`);
  }
  return parsed.toString();
}

function quoteEndpoint(value: unknown, label: string): string {
  const parsed = parseHttpsUrl(value, label);
  if (parsed.toString() !== "https://thememeetf.com/api/quote") {
    throw new Error(`${label} must be the canonical same-origin https://thememeetf.com/api/quote URL`);
  }
  return parsed.toString();
}

function sameAddress(left: Address, right: Address): boolean {
  return left.toLowerCase() === right.toLowerCase();
}

function rejectNonLiveMarkers(value: unknown, label: string): void {
  if (Array.isArray(value)) {
    value.forEach((item, index) => rejectNonLiveMarkers(item, `${label}[${index}]`));
    return;
  }
  if (value && typeof value === "object") {
    Object.entries(value).forEach(([key, item]) => rejectNonLiveMarkers(item, `${label}.${key}`));
    return;
  }
  if (typeof value === "string" && ["pending", "placeholder", "fixture", "localhost", ".example"].some((marker) => value.toLowerCase().includes(marker))) {
    throw new Error(`${label} contains a non-live marker`);
  }
}

function artifact(value: unknown, label: string, prefix: string): ArtifactReference {
  const input = record(value, label);
  assertExactKeys(input, ["path", "sha256"], label);
  const path = text(input.path, `${label}.path`);
  if (!path.startsWith(prefix) || path.includes("\\") || path.includes("//") || path.split("/").some((part) => !part || part === "." || part === "..")) {
    throw new Error(`${label}.path must be a canonical release-evidence path`);
  }
  return { path, sha256: sha256(input.sha256, `${label}.sha256`) };
}

function infrastructureBinding(value: unknown, label: string): InfrastructureReceipt {
  const input = record(value, label);
  assertExactKeys(input, ["address", "codehash"], label);
  return {
    address: address(input.address, `${label}.address`),
    codehash: hash(input.codehash, `${label}.codehash`),
  };
}

function gasPolicy(value: unknown, label: string): QuoteGasPolicy {
  const input = record(value, label);
  const keys = ["poolRouterOverhead", "zapInBase", "zapOutBase", "v2Leg"] as const;
  assertExactKeys(input, keys, label);
  const result = {
    poolRouterOverhead: integer(input.poolRouterOverhead, `${label}.poolRouterOverhead`, 1),
    zapInBase: integer(input.zapInBase, `${label}.zapInBase`, 1),
    zapOutBase: integer(input.zapOutBase, `${label}.zapOutBase`, 1),
    v2Leg: integer(input.v2Leg, `${label}.v2Leg`, 1),
  };
  if (
    result.poolRouterOverhead !== 280_000
    || result.zapInBase !== 850_000
    || result.zapOutBase !== 1_300_000
    || result.v2Leg !== 180_000
  ) throw new Error(`${label} differs from the service artifact gas policy`);
  return result;
}

function parseDeploymentConfig(
  candidate: unknown,
  expected: "public" | "candidate",
): DeploymentReceipt | QuoteDeploymentCandidate {
  const input = record(candidate, "deployment receipt");
  assertExactKeys(input, TOP_LEVEL_KEYS, "deployment receipt");
  const expectedType = expected === "public"
    ? "metf.phase0.public-deployment"
    : "metf.phase0.public-deployment-candidate";
  const expectedStatus = expected === "public" ? "verified-live" : "launch-candidate";
  if (
    input.receiptType !== expectedType
    || input.schemaVersion !== 1
    || input.status !== expectedStatus
  ) {
    throw new Error("Unsupported public deployment receipt schema or status");
  }
  rejectNonLiveMarkers(input, "deployment receipt");

  const chainId = integer(input.chainId, "chainId");
  if (chainId !== 4663 && chainId !== 46630) throw new Error("Unexpected Robinhood Chain ID");
  const networkName = text(input.networkName, "networkName");
  const gitCommit = commit(input.gitCommit, "gitCommit");

  const explorer = parseHttpsUrl(input.explorerBaseUrl, "explorerBaseUrl").toString().replace(/\/$/, "");
  if (explorer !== EXPLORER_BY_CHAIN[chainId]) throw new Error("explorerBaseUrl is not canonical for this chain");

  const compilerInput = record(input.compiler, "compiler");
  assertExactKeys(compilerInput, ["version", "evmVersion"], "compiler");
  if (compilerInput.version !== "0.8.26" || compilerInput.evmVersion !== "cancun") {
    throw new Error("Deployment compiler must be Solidity 0.8.26 targeting Cancun");
  }

  const blockInput = record(input.deploymentBlock, "deploymentBlock");
  assertExactKeys(blockInput, ["number", "hash", "timestamp"], "deploymentBlock");
  const deploymentBlock = {
    number: integer(blockInput.number, "deploymentBlock.number", 1),
    hash: hash(blockInput.hash, "deploymentBlock.hash"),
    timestamp: integer(blockInput.timestamp, "deploymentBlock.timestamp", 1),
  };

  const contractsInput = record(input.contracts, "contracts");
  assertExactKeys(contractsInput, PROJECT_CONTRACT_KEYS, "contracts");
  const contracts = {} as Record<ProjectContractKey, ContractReceipt>;
  const contractAddresses = new Set<string>();
  for (const key of PROJECT_CONTRACT_KEYS) {
    const item = record(contractsInput[key], `contracts.${key}`);
    assertExactKeys(item, ["address", "codehash", "deploymentTx", "sourceVerificationUrl", "sourceVerificationStatus"], `contracts.${key}`);
    const contractAddress = address(item.address, `contracts.${key}.address`);
    if (contractAddresses.has(contractAddress.toLowerCase())) throw new Error("Project contract addresses must be unique");
    contractAddresses.add(contractAddress.toLowerCase());
    if (item.sourceVerificationStatus !== "verified") throw new Error(`contracts.${key} source must be verified`);
    contracts[key] = {
      address: contractAddress,
      codehash: hash(item.codehash, `contracts.${key}.codehash`),
      deploymentTx: hash(item.deploymentTx, `contracts.${key}.deploymentTx`),
      sourceVerificationUrl: sourceVerificationUrl(item.sourceVerificationUrl, `contracts.${key}.sourceVerificationUrl`, explorer, contractAddress),
      sourceVerificationStatus: "verified",
    };
  }

  if (!Array.isArray(input.tokens) || input.tokens.length !== BASKET_SYMBOLS.length) {
    throw new Error("Deployment receipt must contain exactly five basket tokens");
  }
  const tokenAddresses = new Set<string>();
  const tokens = input.tokens.map((value, index) => {
    const item = record(value, `tokens[${index}]`);
    assertExactKeys(item, ["index", "symbol", "address", "decimals", "codehash"], `tokens[${index}]`);
    if (item.index !== index || item.symbol !== BASKET_SYMBOLS[index]) {
      throw new Error("Basket order must be CASHCAT, DIH, ARROW, MARIAN, 4663");
    }
    const tokenAddress = address(item.address, `tokens[${index}].address`);
    if (tokenAddresses.has(tokenAddress.toLowerCase())) throw new Error("Basket token addresses must be unique");
    tokenAddresses.add(tokenAddress.toLowerCase());
    const decimals = integer(item.decimals, `tokens[${index}].decimals`);
    if (decimals > 36) throw new Error("Basket token decimals are out of range");
    return {
      index,
      symbol: BASKET_SYMBOLS[index],
      address: tokenAddress,
      decimals,
      codehash: hash(item.codehash, `tokens[${index}].codehash`),
    };
  }) as unknown as DeploymentReceipt["tokens"];

  const infrastructureInput = record(input.infrastructure, "infrastructure");
  assertExactKeys(infrastructureInput, INFRASTRUCTURE_KEYS, "infrastructure");
  const infrastructure = {} as Record<InfrastructureKey, InfrastructureReceipt>;
  for (const key of INFRASTRUCTURE_KEYS) infrastructure[key] = infrastructureBinding(infrastructureInput[key], `infrastructure.${key}`);

  const underlyingInput = record(input.underlyingInfrastructure, "underlyingInfrastructure");
  assertExactKeys(underlyingInput, UNDERLYING_INFRASTRUCTURE_KEYS, "underlyingInfrastructure");
  const underlyingInfrastructure = {} as Record<UnderlyingInfrastructureKey, InfrastructureReceipt>;
  const underlyingAddresses = new Set<string>();
  for (const key of UNDERLYING_INFRASTRUCTURE_KEYS) {
    const binding = infrastructureBinding(underlyingInput[key], `underlyingInfrastructure.${key}`);
    if (underlyingAddresses.has(binding.address.toLowerCase())) throw new Error("Underlying infrastructure addresses must be unique");
    underlyingAddresses.add(binding.address.toLowerCase());
    underlyingInfrastructure[key] = binding;
  }
  if (chainId === 4663 && underlyingInfrastructure.v3QuoterV2.address.toLowerCase() !== MAINNET_V3_QUOTER_V2) {
    throw new Error("Mainnet v3 QuoterV2 address is not canonical");
  }

  if (!Array.isArray(input.routes) || input.routes.length !== BASKET_SYMBOLS.length) {
    throw new Error("Deployment receipt must contain exactly five routes");
  }
  const poolAddresses = new Set<string>();
  const routes = input.routes.map((value, index) => {
    const item = record(value, `routes[${index}]`);
    assertExactKeys(item, ["index", "token", "venue", "router", "factory", "pool", "fee", "poolCodehash"], `routes[${index}]`);
    if (item.index !== index || (item.venue !== "v2" && item.venue !== "v3")) throw new Error("Route order or venue is invalid");
    const token = address(item.token, `routes[${index}].token`);
    const router = address(item.router, `routes[${index}].router`);
    const factory = address(item.factory, `routes[${index}].factory`);
    const pool = address(item.pool, `routes[${index}].pool`);
    const fee = integer(item.fee, `routes[${index}].fee`);
    const expectedRouter = underlyingInfrastructure[item.venue === "v2" ? "v2Router" : "v3Router"].address;
    const expectedFactory = underlyingInfrastructure[item.venue === "v2" ? "v2Factory" : "v3Factory"].address;
    if (
      !sameAddress(token, tokens[index].address)
      || !sameAddress(router, expectedRouter)
      || !sameAddress(factory, expectedFactory)
      || (item.venue === "v2" ? fee !== 0 : fee <= 0 || fee >= 1_000_000)
    ) {
      throw new Error(`routes[${index}] does not bind its token, venue and infrastructure`);
    }
    if (poolAddresses.has(pool.toLowerCase())) throw new Error("Route pools must be unique");
    poolAddresses.add(pool.toLowerCase());
    return {
      index,
      token,
      venue: item.venue,
      router,
      factory,
      pool,
      fee,
      poolCodehash: hash(item.poolCodehash, `routes[${index}].poolCodehash`),
    };
  }) as unknown as DeploymentReceipt["routes"];

  const poolInput = record(input.canonicalPoolKey, "canonicalPoolKey");
  assertExactKeys(poolInput, ["currency0", "currency1", "fee", "tickSpacing", "hooks", "poolId"], "canonicalPoolKey");
  const canonicalPoolKey = {
    currency0: address(poolInput.currency0, "canonicalPoolKey.currency0", true),
    currency1: address(poolInput.currency1, "canonicalPoolKey.currency1"),
    fee: integer(poolInput.fee, "canonicalPoolKey.fee"),
    tickSpacing: integer(poolInput.tickSpacing, "canonicalPoolKey.tickSpacing"),
    hooks: address(poolInput.hooks, "canonicalPoolKey.hooks"),
    poolId: hash(poolInput.poolId, "canonicalPoolKey.poolId"),
  };
  if (
    canonicalPoolKey.currency0.toLowerCase() !== ZERO_ADDRESS
    || !sameAddress(canonicalPoolKey.currency1, contracts.metf.address)
    || canonicalPoolKey.fee !== 3000
    || canonicalPoolKey.tickSpacing !== 60
    || !sameAddress(canonicalPoolKey.hooks, contracts.feeHook.address)
  ) {
    throw new Error("Canonical pool key does not bind native ETH, mETF, 0.30%, spacing 60 and FeeHook");
  }

  const quoteInput = record(input.quoteService, "quoteService");
  assertExactKeys(quoteInput, ["status", "endpoint", "serviceVersion", "serviceArtifactSha256", "serviceIdentitySha256", "gasPolicy"], "quoteService");
  if (quoteInput.status !== "verified-live") throw new Error("quoteService must be verified-live");
  const quoteService: QuoteServiceReceipt = {
    status: "verified-live",
    endpoint: quoteEndpoint(quoteInput.endpoint, "quoteService.endpoint"),
    serviceVersion: commit(quoteInput.serviceVersion, "quoteService.serviceVersion"),
    serviceArtifactSha256: sha256(quoteInput.serviceArtifactSha256, "quoteService.serviceArtifactSha256"),
    serviceIdentitySha256: sha256(quoteInput.serviceIdentitySha256, "quoteService.serviceIdentitySha256"),
    gasPolicy: gasPolicy(quoteInput.gasPolicy, "quoteService.gasPolicy"),
  };
  if (quoteService.serviceVersion !== gitCommit) throw new Error("Quote service version must bind the public receipt commit");

  const evidenceInput = record(input.evidence, "evidence");
  const evidenceKeys = expected === "public"
    ? ["deploymentReceipt", "buildInfo", "canonicalCheckpoint", "sourceVerification", "quoteService", "launchAttestation"] as const
    : ["deploymentReceipt", "buildInfo", "canonicalCheckpoint", "sourceVerification", "quoteService"] as const;
  assertExactKeys(evidenceInput, evidenceKeys, "evidence");
  const evidencePrefix = `release/evidence/${chainId}/${gitCommit}/`;
  const coreEvidence = {
    deploymentReceipt: artifact(evidenceInput.deploymentReceipt, "evidence.deploymentReceipt", evidencePrefix),
    buildInfo: artifact(evidenceInput.buildInfo, "evidence.buildInfo", evidencePrefix),
    canonicalCheckpoint: artifact(evidenceInput.canonicalCheckpoint, "evidence.canonicalCheckpoint", evidencePrefix),
    sourceVerification: artifact(evidenceInput.sourceVerification, "evidence.sourceVerification", evidencePrefix),
    quoteService: artifact(evidenceInput.quoteService, "evidence.quoteService", evidencePrefix),
  };
  const evidence = expected === "public"
    ? {
        ...coreEvidence,
        launchAttestation: artifact(evidenceInput.launchAttestation, "evidence.launchAttestation", evidencePrefix),
      }
    : coreEvidence;
  if (new Set(Object.values(evidence).map((item) => item.path)).size !== evidenceKeys.length) throw new Error("Evidence artifacts must be distinct");

  return {
    receiptType: expectedType,
    schemaVersion: 1,
    status: expectedStatus,
    chainId: chainId as 4663 | 46630,
    networkName,
    gitCommit,
    compiler: { version: "0.8.26", evmVersion: "cancun" },
    deploymentBlock,
    contracts,
    tokens,
    routes,
    routeHash: hash(input.routeHash, "routeHash"),
    canonicalPoolKey: canonicalPoolKey as DeploymentReceipt["canonicalPoolKey"],
    infrastructure,
    underlyingInfrastructure,
    quoteService,
    evidence,
    explorerBaseUrl: explorer,
  } as DeploymentReceipt | QuoteDeploymentCandidate;
}

export function parseDeploymentReceipt(candidate: unknown): DeploymentReceipt {
  return parseDeploymentConfig(candidate, "public") as DeploymentReceipt;
}

export function parseQuoteDeploymentCandidate(candidate: unknown): QuoteDeploymentCandidate {
  return parseDeploymentConfig(candidate, "candidate") as QuoteDeploymentCandidate;
}

export async function loadDeploymentReceipt(
  url: string,
  fetcher: typeof fetch = fetch,
): Promise<DeploymentReceipt> {
  const response = await fetcher(url, { cache: "no-store", headers: { accept: "application/json" } });
  if (!response.ok) throw new Error(`Deployment receipt unavailable (${response.status})`);
  return parseDeploymentReceipt(await response.json());
}
