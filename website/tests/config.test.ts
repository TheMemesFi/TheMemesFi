import { describe, expect, it } from "vitest";

import { parseDeploymentReceipt, parseQuoteDeploymentCandidate } from "../src/config";

const address = (digit: string) => `0x${digit.repeat(40)}`;
const hash = (digit: string) => `0x${digit.repeat(64)}`;
const sha = (digit: string) => digit.repeat(64);
const commit = "a".repeat(40);
const explorer = "https://explorer.testnet.chain.robinhood.com";
const evidencePrefix = `release/evidence/46630/${commit}`;

function validReceipt(): Record<string, unknown> {
  const contract = (digit: string) => ({
    address: address(digit),
    codehash: hash(digit),
    deploymentTx: hash(digit),
    sourceVerificationUrl: `${explorer}/address/${address(digit)}?tab=contract`,
    sourceVerificationStatus: "verified",
  });
  const infrastructureContract = (addressValue: string, digit: string) => ({
    address: addressValue,
    codehash: hash(digit),
  });
  const underlying = {
    weth: infrastructureContract(`0x${"10".repeat(20)}`, "1"),
    v2Router: infrastructureContract(`0x${"11".repeat(20)}`, "2"),
    v2Factory: infrastructureContract(`0x${"12".repeat(20)}`, "3"),
    v3Router: infrastructureContract(`0x${"13".repeat(20)}`, "4"),
    v3Factory: infrastructureContract(`0x${"14".repeat(20)}`, "5"),
    v3QuoterV2: infrastructureContract(`0x${"15".repeat(20)}`, "6"),
  };
  const tokens = [
    { index: 0, symbol: "CASHCAT", address: address("9"), decimals: 18, codehash: hash("9") },
    { index: 1, symbol: "DIH", address: address("a"), decimals: 18, codehash: hash("a") },
    { index: 2, symbol: "ARROW", address: address("b"), decimals: 18, codehash: hash("b") },
    { index: 3, symbol: "MARIAN", address: address("c"), decimals: 18, codehash: hash("c") },
    { index: 4, symbol: "4663", address: address("d"), decimals: 18, codehash: hash("d") },
  ];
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
    receiptType: "metf.phase0.public-deployment",
    schemaVersion: 1,
    status: "verified-live",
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
      poolManager: infrastructureContract(`0x${"01".repeat(20)}`, "1"),
      positionManager: infrastructureContract(`0x${"02".repeat(20)}`, "2"),
      universalRouter: infrastructureContract(`0x${"03".repeat(20)}`, "3"),
      quoter: infrastructureContract(`0x${"04".repeat(20)}`, "4"),
      permit2: infrastructureContract(`0x${"05".repeat(20)}`, "5"),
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
      quoteService: { path: `${evidencePrefix}/quote-service.json`, sha256: sha("9") },
      launchAttestation: { path: `${evidencePrefix}/public-launch-attestation.json`, sha256: sha("8") },
    },
    explorerBaseUrl: explorer,
  };
}

describe("parseDeploymentReceipt", () => {
  it("accepts only a complete verified-live public receipt", () => {
    const receipt = parseDeploymentReceipt(validReceipt());
    expect(receipt.receiptType).toBe("metf.phase0.public-deployment");
    expect(receipt.status).toBe("verified-live");
    expect(Object.keys(receipt.contracts)).toHaveLength(8);
    expect(receipt.tokens.map((token) => token.symbol)).toEqual(["CASHCAT", "DIH", "ARROW", "MARIAN", "4663"]);
    expect(receipt.routes.map((route) => route.index)).toEqual([0, 1, 2, 3, 4]);
    expect(receipt.quoteService.serviceVersion).toBe(commit);
  });

  it("rejects the old Task-10 receipt type and every pending marker", () => {
    const old = validReceipt();
    old.receiptType = "metf.phase0.deployment";
    expect(() => parseDeploymentReceipt(old)).toThrow(/public deployment receipt/i);

    const pending = validReceipt() as { networkName: string };
    pending.networkName = "pending test deployment";
    expect(() => parseDeploymentReceipt(pending)).toThrow(/non-live marker/i);
  });

  it("keeps launch candidates private while allowing the server-only parser", () => {
    const candidate = validReceipt() as {
      receiptType: string;
      status: string;
      evidence: Record<string, unknown>;
    };
    candidate.receiptType = "metf.phase0.public-deployment-candidate";
    candidate.status = "launch-candidate";
    delete candidate.evidence.launchAttestation;
    expect(() => parseDeploymentReceipt(candidate)).toThrow(/public deployment receipt/i);
    expect(parseQuoteDeploymentCandidate(candidate).status).toBe("launch-candidate");
  });

  it("rejects missing or extra graph fields", () => {
    const missing = validReceipt() as { contracts: Record<string, unknown> };
    delete missing.contracts.feeHook;
    expect(() => parseDeploymentReceipt(missing)).toThrow(/contracts must contain exactly/i);

    const extra = validReceipt() as Record<string, unknown>;
    extra.untrustedOverride = true;
    expect(() => parseDeploymentReceipt(extra)).toThrow(/deployment receipt must contain exactly/i);
  });

  it("rejects reordered tokens and routes not bound to their exact token", () => {
    const reordered = validReceipt() as { tokens: Array<Record<string, unknown>> };
    [reordered.tokens[0], reordered.tokens[1]] = [reordered.tokens[1], reordered.tokens[0]];
    expect(() => parseDeploymentReceipt(reordered)).toThrow(/basket order/i);

    const wrongRoute = validReceipt() as { routes: Array<{ token: string }> };
    wrongRoute.routes[2].token = address("9");
    expect(() => parseDeploymentReceipt(wrongRoute)).toThrow(/bind its token/i);
  });

  it("rejects canonical pool or underlying route infrastructure drift", () => {
    const pool = validReceipt() as { canonicalPoolKey: { hooks: string } };
    pool.canonicalPoolKey.hooks = address("9");
    expect(() => parseDeploymentReceipt(pool)).toThrow(/canonical pool/i);

    const underlying = validReceipt() as { underlyingInfrastructure: { v2Router: { address: string } } };
    underlying.underlyingInfrastructure.v2Router.address = `0x${"99".repeat(20)}`;
    expect(() => parseDeploymentReceipt(underlying)).toThrow(/routes\[0\].*infrastructure/i);
  });

  it("rejects fake URLs, unverified sources and non-content-addressed evidence", () => {
    const fakeEndpoint = validReceipt() as { quoteService: { endpoint: string } };
    fakeEndpoint.quoteService.endpoint = "https://quotes.example/api/quote";
    expect(() => parseDeploymentReceipt(fakeEndpoint)).toThrow(/non-live marker|real HTTPS/i);

    const source = validReceipt() as { contracts: { metf: { sourceVerificationStatus: string } } };
    source.contracts.metf.sourceVerificationStatus = "unknown";
    expect(() => parseDeploymentReceipt(source)).toThrow(/source must be verified/i);

    const evidence = validReceipt() as { evidence: { buildInfo: { path: string } } };
    evidence.evidence.buildInfo.path = "../build-info.json";
    expect(() => parseDeploymentReceipt(evidence)).toThrow(/release-evidence path/i);
  });

  it("rejects quote service version or malformed identity", () => {
    const version = validReceipt() as { quoteService: { serviceVersion: string } };
    version.quoteService.serviceVersion = "b".repeat(40);
    expect(() => parseDeploymentReceipt(version)).toThrow(/bind the public receipt commit/i);

    const proof = validReceipt() as { quoteService: { serviceIdentitySha256: string } };
    proof.quoteService.serviceIdentitySha256 = "0".repeat(64);
    expect(() => parseDeploymentReceipt(proof)).toThrow(/non-zero SHA-256/i);

    const gas = validReceipt() as { quoteService: { gasPolicy: { v2Leg: number } } };
    gas.quoteService.gasPolicy.v2Leg = 0;
    expect(() => parseDeploymentReceipt(gas)).toThrow(/at least 1/i);
  });
});
