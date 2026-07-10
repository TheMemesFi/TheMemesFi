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

export const BASKET_SYMBOLS = ["CASHCAT", "DIH", "ARROW", "MARIAN", "4663"] as const;

export type ProjectContractKey = (typeof PROJECT_CONTRACT_KEYS)[number];
export type InfrastructureKey = (typeof INFRASTRUCTURE_KEYS)[number];
export type BasketSymbol = (typeof BASKET_SYMBOLS)[number];

export interface ContractReceipt {
  address: Address;
  codehash: Hex;
  deploymentTx: Hex;
  sourceVerificationUrl: string;
}

export interface InfrastructureReceipt {
  address: Address;
  codehash: Hex;
}

export interface DeploymentReceipt {
  receiptType: "metf.phase0.deployment";
  schemaVersion: 1;
  chainId: 4663 | 46630;
  networkName: string;
  gitCommit: string;
  compiler: { version: "0.8.26"; evmVersion: "cancun" };
  deploymentBlock: { number: number; hash: Hex; timestamp: number };
  contracts: Record<ProjectContractKey, ContractReceipt>;
  tokens: readonly { symbol: BasketSymbol; address: Address; decimals: number }[];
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
  quoteService: { endpoint: string };
  explorerBaseUrl: string;
}

const ADDRESS_PATTERN = /^0x[0-9a-fA-F]{40}$/;
const HASH_PATTERN = /^0x[0-9a-fA-F]{64}$/;
const COMMIT_PATTERN = /^[0-9a-f]{40}$/;
const ZERO_ADDRESS = "0x0000000000000000000000000000000000000000";
const ZERO_HASH = `0x${"0".repeat(64)}`;

function record(value: unknown, label: string): Record<string, unknown> {
  if (!value || typeof value !== "object" || Array.isArray(value)) throw new Error(`${label} must be an object`);
  return value as Record<string, unknown>;
}

function text(value: unknown, label: string): string {
  if (typeof value !== "string" || value.length === 0) throw new Error(`${label} must be a non-empty string`);
  return value;
}

function integer(value: unknown, label: string): number {
  if (typeof value !== "number" || !Number.isSafeInteger(value) || value < 0) {
    throw new Error(`${label} must be a non-negative safe integer`);
  }
  return value;
}

function address(value: unknown, label: string, allowZero = false): Address {
  const candidate = text(value, label);
  if (!ADDRESS_PATTERN.test(candidate) || (!allowZero && candidate.toLowerCase() === ZERO_ADDRESS)) {
    throw new Error(`${label} must be a valid non-zero address`);
  }
  return candidate as Address;
}

function hash(value: unknown, label: string): Hex {
  const candidate = text(value, label);
  if (!HASH_PATTERN.test(candidate)) throw new Error(`${label} must be a 32-byte hash`);
  return candidate as Hex;
}

function nonZeroHash(value: unknown, label: string): Hex {
  const candidate = hash(value, label);
  if (candidate.toLowerCase() === ZERO_HASH) throw new Error(`${label} must be a non-zero codehash`);
  return candidate;
}

function hasExactKeys(input: Record<string, unknown>, keys: readonly string[]): boolean {
  const present = Object.keys(input).sort();
  const expected = [...keys].sort();
  return present.length === expected.length && present.every((key, index) => key === expected[index]);
}

function httpsUrl(value: unknown, label: string): string {
  const candidate = text(value, label);
  let parsed: URL;
  try {
    parsed = new URL(candidate);
  } catch {
    throw new Error(`${label} must be an HTTPS URL`);
  }
  if (parsed.protocol !== "https:") throw new Error(`${label} must be an HTTPS URL`);
  return parsed.toString().replace(/\/$/, "");
}

function sameAddress(left: Address, right: Address): boolean {
  return left.toLowerCase() === right.toLowerCase();
}

export function parseDeploymentReceipt(candidate: unknown): DeploymentReceipt {
  const input = record(candidate, "deployment receipt");
  if (input.receiptType !== "metf.phase0.deployment" || input.schemaVersion !== 1) {
    throw new Error("Unsupported deployment receipt schema");
  }

  const chainId = integer(input.chainId, "chainId");
  if (chainId !== 4663 && chainId !== 46630) throw new Error("Unexpected Robinhood Chain ID");
  const networkName = text(input.networkName, "networkName");
  const gitCommit = text(input.gitCommit, "gitCommit");
  if (!COMMIT_PATTERN.test(gitCommit)) throw new Error("gitCommit must be a lower-case 40-character hash");

  const compilerInput = record(input.compiler, "compiler");
  if (compilerInput.version !== "0.8.26" || compilerInput.evmVersion !== "cancun") {
    throw new Error("Deployment compiler must be Solidity 0.8.26 targeting Cancun");
  }

  const blockInput = record(input.deploymentBlock, "deploymentBlock");
  const deploymentBlock = {
    number: integer(blockInput.number, "deploymentBlock.number"),
    hash: hash(blockInput.hash, "deploymentBlock.hash"),
    timestamp: integer(blockInput.timestamp, "deploymentBlock.timestamp"),
  };

  const contractsInput = record(input.contracts, "contracts");
  if (!hasExactKeys(contractsInput, PROJECT_CONTRACT_KEYS)) {
    throw new Error("Deployment receipt must contain exactly eight project contracts");
  }

  const contracts = {} as Record<ProjectContractKey, ContractReceipt>;
  const usedAddresses = new Set<string>();
  for (const key of PROJECT_CONTRACT_KEYS) {
    const item = record(contractsInput[key], `contracts.${key}`);
    const contractAddress = address(item.address, `contracts.${key}.address`);
    const normalized = contractAddress.toLowerCase();
    if (usedAddresses.has(normalized)) throw new Error("Project contract addresses must be unique");
    usedAddresses.add(normalized);
    contracts[key] = {
      address: contractAddress,
      codehash: hash(item.codehash, `contracts.${key}.codehash`),
      deploymentTx: hash(item.deploymentTx, `contracts.${key}.deploymentTx`),
      sourceVerificationUrl: httpsUrl(item.sourceVerificationUrl, `contracts.${key}.sourceVerificationUrl`),
    };
  }

  if (!Array.isArray(input.tokens) || input.tokens.length !== BASKET_SYMBOLS.length) {
    throw new Error("Deployment receipt must contain exactly five basket tokens");
  }
  const tokenAddresses = new Set<string>();
  const tokens = input.tokens.map((value, index) => {
    const item = record(value, `tokens[${index}]`);
    if (item.symbol !== BASKET_SYMBOLS[index]) throw new Error("Basket order must be CASHCAT, DIH, ARROW, MARIAN, 4663");
    const tokenAddress = address(item.address, `tokens[${index}].address`);
    const normalized = tokenAddress.toLowerCase();
    if (tokenAddresses.has(normalized)) throw new Error("Basket token addresses must be unique");
    tokenAddresses.add(normalized);
    const decimals = integer(item.decimals, `tokens[${index}].decimals`);
    if (decimals > 36) throw new Error("Basket token decimals are out of range");
    return { symbol: BASKET_SYMBOLS[index], address: tokenAddress, decimals };
  });

  const poolInput = record(input.canonicalPoolKey, "canonicalPoolKey");
  const canonicalPoolKey = {
    currency0: address(poolInput.currency0, "canonicalPoolKey.currency0", true),
    currency1: address(poolInput.currency1, "canonicalPoolKey.currency1"),
    fee: integer(poolInput.fee, "canonicalPoolKey.fee"),
    tickSpacing: integer(poolInput.tickSpacing, "canonicalPoolKey.tickSpacing"),
    hooks: address(poolInput.hooks, "canonicalPoolKey.hooks"),
    poolId: hash(poolInput.poolId, "canonicalPoolKey.poolId"),
  };
  if (
    canonicalPoolKey.currency0.toLowerCase() !== ZERO_ADDRESS ||
    !sameAddress(canonicalPoolKey.currency1, contracts.metf.address) ||
    canonicalPoolKey.fee !== 3000 ||
    canonicalPoolKey.tickSpacing !== 60 ||
    !sameAddress(canonicalPoolKey.hooks, contracts.feeHook.address)
  ) {
    throw new Error("Canonical pool key does not bind native ETH, mETF, 0.30%, spacing 60 and FeeHook");
  }

  const infrastructureInput = record(input.infrastructure, "infrastructure");
  if (!hasExactKeys(infrastructureInput, INFRASTRUCTURE_KEYS)) {
    throw new Error("Deployment receipt must contain exactly five infrastructure contracts");
  }
  const infrastructure = {} as Record<InfrastructureKey, InfrastructureReceipt>;
  const infrastructureAddresses = new Set<string>();
  for (const key of INFRASTRUCTURE_KEYS) {
    const item = record(infrastructureInput[key], `infrastructure.${key}`);
    if (!hasExactKeys(item, ["address", "codehash"])) {
      throw new Error(`infrastructure.${key} must contain exactly address and codehash`);
    }
    const infrastructureAddress = address(item.address, `infrastructure.${key}.address`);
    const normalized = infrastructureAddress.toLowerCase();
    if (infrastructureAddresses.has(normalized)) throw new Error("Infrastructure addresses must be unique");
    infrastructureAddresses.add(normalized);
    infrastructure[key] = {
      address: infrastructureAddress,
      codehash: nonZeroHash(item.codehash, `infrastructure.${key}.codehash`),
    };
  }

  const quoteServiceInput = record(input.quoteService, "quoteService");
  return {
    receiptType: "metf.phase0.deployment",
    schemaVersion: 1,
    chainId: chainId as 4663 | 46630,
    networkName,
    gitCommit,
    compiler: { version: "0.8.26", evmVersion: "cancun" },
    deploymentBlock,
    contracts,
    tokens,
    routeHash: hash(input.routeHash, "routeHash"),
    canonicalPoolKey: canonicalPoolKey as DeploymentReceipt["canonicalPoolKey"],
    infrastructure,
    quoteService: { endpoint: httpsUrl(quoteServiceInput.endpoint, "quoteService.endpoint") },
    explorerBaseUrl: httpsUrl(input.explorerBaseUrl, "explorerBaseUrl"),
  };
}

export async function loadDeploymentReceipt(
  url: string,
  fetcher: typeof fetch = fetch,
): Promise<DeploymentReceipt> {
  const response = await fetcher(url, { cache: "no-store", headers: { accept: "application/json" } });
  if (!response.ok) throw new Error(`Deployment receipt unavailable (${response.status})`);
  return parseDeploymentReceipt(await response.json());
}
