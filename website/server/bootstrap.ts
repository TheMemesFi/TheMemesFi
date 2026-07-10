import { sha256, stringToBytes, type Address, type Hex } from "viem";

import {
  parseDeploymentReceipt,
  parseQuoteDeploymentCandidate,
  type DeploymentReceipt,
  type QuoteDeploymentCandidate,
} from "../src/config";
import {
  DEFAULT_GAS_POLICY,
  DeterministicQuoteEngine,
  type QuoteEngineDeployment,
  type QuoteServiceIdentity,
} from "./quote-engine";
import { ViemQuoteSourceFactory, type RuntimeBinding } from "./viem-quote-source";

interface EnvironmentLike {
  METF_PUBLIC_DEPLOYMENT_JSON?: string;
  METF_QUOTE_RPC_URL?: string;
  VERCEL_GIT_COMMIT_SHA?: string;
}

export interface ProductionQuoteRuntime {
  engine: DeterministicQuoteEngine;
  handlerConfig: {
    origin: string;
    chainId: 4663 | 46630;
    routeHash: Hex;
    poolId: Hex;
    serviceVersion: string;
    serviceIdentitySha256: string;
    serviceArtifactSha256: string;
  };
}

function assert(condition: unknown, message: string): asserts condition {
  if (!condition) throw new Error(message);
}

type QuoteRuntimeReceipt = DeploymentReceipt | QuoteDeploymentCandidate;

function runtimeBindings(receipt: QuoteRuntimeReceipt): RuntimeBinding[] {
  const bindings: RuntimeBinding[] = [];
  const add = (label: string, address: Address, codehash: Hex) => bindings.push({ label, address, codehash });
  for (const [name, binding] of Object.entries(receipt.contracts)) {
    add(`contracts.${name}`, binding.address, binding.codehash);
  }
  receipt.tokens.forEach((token, index) => add(`tokens[${index}]`, token.address, token.codehash));
  for (const [name, binding] of Object.entries(receipt.infrastructure)) {
    add(`infrastructure.${name}`, binding.address, binding.codehash);
  }
  for (const [name, binding] of Object.entries(receipt.underlyingInfrastructure)) {
    add(`underlyingInfrastructure.${name}`, binding.address, binding.codehash);
  }
  receipt.routes.forEach((route, index) => add(`routes[${index}].pool`, route.pool, route.poolCodehash));
  return bindings;
}

function engineDeployment(receipt: QuoteRuntimeReceipt): QuoteEngineDeployment {
  return {
    chainId: receipt.chainId,
    routeHash: receipt.routeHash,
    poolId: receipt.canonicalPoolKey.poolId,
    metf: receipt.contracts.metf.address,
    vault: receipt.contracts.basketVault.address,
    zapRouter: receipt.contracts.zapRouter.address,
    feeCollector: receipt.contracts.feeCollector.address,
    feeHook: receipt.contracts.feeHook.address,
    poolManager: receipt.infrastructure.poolManager.address,
    v4Quoter: receipt.infrastructure.quoter.address,
    weth: receipt.underlyingInfrastructure.weth.address,
    tokens: receipt.tokens.map((token) => token.address) as unknown as QuoteEngineDeployment["tokens"],
    routes: receipt.routes.map((route) => ({ ...route })) as unknown as QuoteEngineDeployment["routes"],
  };
}

function serviceIdentity(receipt: QuoteRuntimeReceipt): QuoteServiceIdentity {
  return {
    serviceVersion: receipt.quoteService.serviceVersion,
    serviceIdentitySha256: receipt.quoteService.serviceIdentitySha256,
    serviceArtifactSha256: receipt.quoteService.serviceArtifactSha256,
  };
}

function canonicalJson(value: unknown): string {
  if (value === null || typeof value !== "object") return JSON.stringify(value);
  if (Array.isArray(value)) return `[${value.map(canonicalJson).join(",")}]`;
  const record = value as Record<string, unknown>;
  return `{${Object.keys(record).sort().map((key) => `${JSON.stringify(key)}:${canonicalJson(record[key])}`).join(",")}}`;
}

export function deriveServiceIdentitySha256(receipt: QuoteRuntimeReceipt): string {
  const payload = {
    format: "metf.quote-service-identity-v1",
    chainId: receipt.chainId,
    gitCommit: receipt.gitCommit,
    deploymentReceiptSha256: receipt.evidence.deploymentReceipt.sha256,
    buildInfoSha256: receipt.evidence.buildInfo.sha256,
    canonicalCheckpointSha256: receipt.evidence.canonicalCheckpoint.sha256,
    sourceVerificationSha256: receipt.evidence.sourceVerification.sha256,
    endpoint: receipt.quoteService.endpoint,
    serviceVersion: receipt.quoteService.serviceVersion,
    serviceArtifactSha256: receipt.quoteService.serviceArtifactSha256,
    routeHash: receipt.routeHash,
    poolId: receipt.canonicalPoolKey.poolId,
    underlyingInfrastructure: receipt.underlyingInfrastructure,
    gasPolicy: receipt.quoteService.gasPolicy,
  };
  return sha256(stringToBytes(canonicalJson(payload))).slice(2);
}

export function createAttestationQuoteEngine(
  receipt: QuoteDeploymentCandidate,
  rpcUrl: string,
  pin: { blockNumber: bigint; blockHash: Hex; timestampMs: number },
): DeterministicQuoteEngine {
  validateGasPolicy(receipt);
  assert(
    deriveServiceIdentitySha256(receipt) === receipt.quoteService.serviceIdentitySha256,
    "Candidate quote service identity is not derived from its immutable inputs",
  );
  const source = new ViemQuoteSourceFactory({
    rpcUrl,
    v3Quoter: {
      label: "underlyingInfrastructure.v3QuoterV2",
      ...receipt.underlyingInfrastructure.v3QuoterV2,
    },
    runtimeBindings: runtimeBindings(receipt),
    attestationPin: pin,
  });
  return new DeterministicQuoteEngine(
    engineDeployment(receipt),
    serviceIdentity(receipt),
    source,
    {
      deadlineMs: 15_000,
      // The gate independently reconstructed this exact historical header.
      // Replay age is therefore measured at the pinned block, not wall-clock.
      nowMs: () => pin.timestampMs,
    },
  );
}

function validateGasPolicy(receipt: QuoteRuntimeReceipt): void {
  const configured = receipt.quoteService.gasPolicy;
  assert(BigInt(configured.poolRouterOverhead) === DEFAULT_GAS_POLICY.poolRouterOverhead, "Public receipt pool gas policy does not match the service artifact");
  assert(BigInt(configured.zapInBase) === DEFAULT_GAS_POLICY.zapInBase, "Public receipt Zap-in gas policy does not match the service artifact");
  assert(BigInt(configured.zapOutBase) === DEFAULT_GAS_POLICY.zapOutBase, "Public receipt Zap-out gas policy does not match the service artifact");
  assert(BigInt(configured.v2Leg) === DEFAULT_GAS_POLICY.v2Leg, "Public receipt v2 gas policy does not match the service artifact");
}

export function createProductionQuoteRuntime(environment: EnvironmentLike): ProductionQuoteRuntime | null {
  const rawReceipt = environment.METF_PUBLIC_DEPLOYMENT_JSON;
  const rpcUrl = environment.METF_QUOTE_RPC_URL;
  if (!rawReceipt || !rpcUrl) return null;
  try {
    const raw = JSON.parse(rawReceipt) as { receiptType?: unknown };
    const receipt = raw.receiptType === "metf.phase0.public-deployment-candidate"
      ? parseQuoteDeploymentCandidate(raw)
      : parseDeploymentReceipt(raw);
    validateGasPolicy(receipt);
    assert(
      deriveServiceIdentitySha256(receipt) === receipt.quoteService.serviceIdentitySha256,
      "Public receipt quote service identity is not derived from its immutable inputs",
    );
    assert(
      environment.VERCEL_GIT_COMMIT_SHA === receipt.quoteService.serviceVersion,
      "Vercel build commit differs from the quote service version",
    );
    const endpoint = new URL(receipt.quoteService.endpoint);
    const deployment = engineDeployment(receipt);
    const identity = serviceIdentity(receipt);
    const v3Quoter = receipt.underlyingInfrastructure.v3QuoterV2;
    const source = new ViemQuoteSourceFactory({
      rpcUrl,
      v3Quoter: { label: "underlyingInfrastructure.v3QuoterV2", ...v3Quoter },
      runtimeBindings: runtimeBindings(receipt),
    });
    return {
      engine: new DeterministicQuoteEngine(deployment, identity, source),
      handlerConfig: {
        origin: endpoint.origin,
        chainId: receipt.chainId,
        routeHash: receipt.routeHash,
        poolId: receipt.canonicalPoolKey.poolId,
        serviceVersion: identity.serviceVersion,
        serviceIdentitySha256: identity.serviceIdentitySha256,
        serviceArtifactSha256: identity.serviceArtifactSha256,
      },
    };
  } catch {
    return null;
  }
}

export function productionEnvironment(): EnvironmentLike {
  return (globalThis as typeof globalThis & {
    process?: { env?: EnvironmentLike };
  }).process?.env ?? {};
}
