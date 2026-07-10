import { describe, expect, it } from "vitest";

import { parseQuoteDeploymentCandidate } from "../src/config";
import { createProductionQuoteRuntime, deriveServiceIdentitySha256 } from "../server/bootstrap";

const address = (digit: string) => `0x${digit.repeat(40)}`;
const hash = (digit: string) => `0x${digit.repeat(64)}`;
const sha = (digit: string) => digit.repeat(64);
const commit = "a".repeat(40);
const explorer = "https://explorer.testnet.chain.robinhood.com";
const evidencePrefix = `release/evidence/46630/${commit}`;

function receipt(): Record<string, unknown> {
  const contract = (digit: string) => ({
    address: address(digit),
    codehash: hash(digit),
    deploymentTx: hash(digit),
    sourceVerificationUrl: `${explorer}/address/${address(digit)}?tab=contract`,
    sourceVerificationStatus: "verified",
  });
  const binding = (value: string, digit: string) => ({ address: value, codehash: hash(digit) });
  const underlying = {
    weth: binding(`0x${"10".repeat(20)}`, "1"),
    v2Router: binding(`0x${"11".repeat(20)}`, "2"),
    v2Factory: binding(`0x${"12".repeat(20)}`, "3"),
    v3Router: binding(`0x${"13".repeat(20)}`, "4"),
    v3Factory: binding(`0x${"14".repeat(20)}`, "5"),
    v3QuoterV2: binding(`0x${"15".repeat(20)}`, "6"),
  };
  const symbols = ["CASHCAT", "DIH", "ARROW", "MARIAN", "4663"];
  const tokens = symbols.map((symbol, index) => ({
    index,
    symbol,
    address: address((index + 9).toString(16)),
    decimals: 18,
    codehash: hash((index + 9).toString(16)),
  }));
  const routes = tokens.map((token, index) => {
    const venue = index % 2 === 0 ? "v2" : "v3";
    return {
      index,
      token: token.address,
      venue,
      router: venue === "v2" ? underlying.v2Router.address : underlying.v3Router.address,
      factory: venue === "v2" ? underlying.v2Factory.address : underlying.v3Factory.address,
      pool: `0x${(20 + index).toString(16).padStart(40, "0")}`,
      fee: venue === "v2" ? 0 : 3000,
      poolCodehash: `0x${(20 + index).toString(16).padStart(64, "0")}`,
    };
  });
  return {
    receiptType: "metf.phase0.public-deployment-candidate",
    schemaVersion: 1,
    status: "launch-candidate",
    chainId: 46630,
    networkName: "Robinhood Chain Testnet",
    gitCommit: commit,
    compiler: { version: "0.8.26", evmVersion: "cancun" },
    deploymentBlock: { number: 12345, hash: hash("b"), timestamp: 1_800_000_000 },
    contracts: {
      metf: contract("1"),
      basketVault: contract("2"),
      zapRouter: contract("3"),
      feeCollector: contract("4"),
      feeHook: contract("5"),
      genesisEscrow: contract("6"),
      liquiditySeedEscrow: contract("7"),
      liquidityLock: contract("8"),
    },
    tokens,
    routes,
    routeHash: hash("e"),
    canonicalPoolKey: {
      currency0: address("0"),
      currency1: address("1"),
      fee: 3000,
      tickSpacing: 60,
      hooks: address("5"),
      poolId: hash("f"),
    },
    infrastructure: {
      poolManager: binding(`0x${"01".repeat(20)}`, "1"),
      positionManager: binding(`0x${"02".repeat(20)}`, "2"),
      universalRouter: binding(`0x${"03".repeat(20)}`, "3"),
      quoter: binding(`0x${"04".repeat(20)}`, "4"),
      permit2: binding(`0x${"05".repeat(20)}`, "5"),
    },
    underlyingInfrastructure: underlying,
    quoteService: {
      status: "verified-live",
      endpoint: "https://thememeetf.com/api/quote",
      serviceVersion: commit,
      serviceArtifactSha256: sha("b"),
      serviceIdentitySha256: sha("c"),
      gasPolicy: { poolRouterOverhead: 280_000, zapInBase: 850_000, zapOutBase: 1_300_000, v2Leg: 180_000 },
    },
    evidence: {
      deploymentReceipt: { path: `${evidencePrefix}/deployment.json`, sha256: sha("d") },
      buildInfo: { path: `${evidencePrefix}/build-info.json`, sha256: sha("e") },
      canonicalCheckpoint: { path: `${evidencePrefix}/canonical-checkpoint.json`, sha256: sha("1") },
      sourceVerification: { path: `${evidencePrefix}/source-verification.json`, sha256: sha("f") },
      quoteService: { path: `${evidencePrefix}/quote-service.json`, sha256: sha("c") },
    },
    explorerBaseUrl: explorer,
  };
}

function derivedReceipt(): Record<string, unknown> {
  const value = receipt() as { quoteService: { serviceIdentitySha256: string } };
  value.quoteService.serviceIdentitySha256 = deriveServiceIdentitySha256(parseQuoteDeploymentCandidate(value));
  return value;
}

describe("production quote bootstrap", () => {
  it("constructs the real engine only from one complete public receipt and a server-only RPC", () => {
    expect(deriveServiceIdentitySha256(parseQuoteDeploymentCandidate(derivedReceipt()))).toBe(
      "a9737c726fd350ec36903225f3bfc51dfda71f9146bd51aeb7176b0c4c09308b",
    );
    const runtime = createProductionQuoteRuntime({
      METF_PUBLIC_DEPLOYMENT_JSON: JSON.stringify(derivedReceipt()),
      METF_QUOTE_RPC_URL: "https://rpc.testnet.chain.robinhood.com",
      VERCEL_GIT_COMMIT_SHA: commit,
    });
    expect(runtime).not.toBeNull();
    expect(runtime?.handlerConfig).toMatchObject({
      origin: "https://thememeetf.com",
      chainId: 46630,
      serviceVersion: commit,
      serviceIdentitySha256: deriveServiceIdentitySha256(parseQuoteDeploymentCandidate(derivedReceipt())),
      serviceArtifactSha256: sha("b"),
    });
  });

  it("stays unavailable for missing, malformed or gas-policy-drifted configuration", () => {
    expect(createProductionQuoteRuntime({})).toBeNull();
    expect(createProductionQuoteRuntime({
      METF_PUBLIC_DEPLOYMENT_JSON: "{}",
      METF_QUOTE_RPC_URL: "https://rpc.testnet.chain.robinhood.com",
    })).toBeNull();
    const drifted = derivedReceipt() as { quoteService: { gasPolicy: { v2Leg: number } } };
    drifted.quoteService.gasPolicy.v2Leg += 1;
    expect(createProductionQuoteRuntime({
      METF_PUBLIC_DEPLOYMENT_JSON: JSON.stringify(drifted),
      METF_QUOTE_RPC_URL: "https://rpc.testnet.chain.robinhood.com",
    })).toBeNull();
    expect(createProductionQuoteRuntime({
      METF_PUBLIC_DEPLOYMENT_JSON: JSON.stringify(derivedReceipt()),
      METF_QUOTE_RPC_URL: "https://rpc.testnet.chain.robinhood.com",
      VERCEL_GIT_COMMIT_SHA: "b".repeat(40),
    })).toBeNull();
  });
});
