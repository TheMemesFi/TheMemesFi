import { describe, expect, it } from "vitest";

import { parseDeploymentReceipt } from "../src/config";

const address = (digit: string) => `0x${digit.repeat(40)}`;
const hash = (digit: string) => `0x${digit.repeat(64)}`;

function validReceipt(): unknown {
  const contract = (digit: string) => ({
    address: address(digit),
    codehash: hash(digit),
    deploymentTx: hash(digit),
    sourceVerificationUrl: `https://explorer.test/address/${address(digit)}?tab=contract`,
  });
  const infrastructureContract = (addressValue: string, digit: string) => ({
    address: addressValue,
    codehash: hash(digit),
  });

  return {
    receiptType: "metf.phase0.deployment",
    schemaVersion: 1,
    chainId: 46630,
    networkName: "Robinhood Chain Testnet",
    gitCommit: "a".repeat(40),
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
    tokens: [
      { symbol: "CASHCAT", address: address("9"), decimals: 18 },
      { symbol: "DIH", address: address("a"), decimals: 18 },
      { symbol: "ARROW", address: address("b"), decimals: 18 },
      { symbol: "MARIAN", address: address("c"), decimals: 18 },
      { symbol: "4663", address: address("d"), decimals: 18 },
    ],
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
      poolManager: infrastructureContract(address("e"), "1"),
      positionManager: infrastructureContract(address("f"), "2"),
      universalRouter: infrastructureContract(`0x${"01".repeat(20)}`, "3"),
      quoter: infrastructureContract(`0x${"02".repeat(20)}`, "4"),
      permit2: infrastructureContract(`0x${"03".repeat(20)}`, "5"),
    },
    quoteService: { endpoint: "https://quotes.metf.example/v1/quote" },
    explorerBaseUrl: "https://explorer.test",
  };
}

describe("parseDeploymentReceipt", () => {
  it("accepts a complete exact Phase-0 receipt", () => {
    const receipt = parseDeploymentReceipt(validReceipt());
    expect(receipt.chainId).toBe(46630);
    expect(Object.keys(receipt.contracts)).toHaveLength(8);
    expect(Object.keys(receipt.infrastructure)).toEqual([
      "poolManager",
      "positionManager",
      "universalRouter",
      "quoter",
      "permit2",
    ]);
    expect(receipt.infrastructure.universalRouter.codehash).toBe(hash("3"));
    expect(receipt.tokens.map((token) => token.symbol)).toEqual(["CASHCAT", "DIH", "ARROW", "MARIAN", "4663"]);
  });

  it("rejects a receipt missing any project contract", () => {
    const candidate = validReceipt() as { contracts: Record<string, unknown> };
    delete candidate.contracts.feeHook;
    expect(() => parseDeploymentReceipt(candidate)).toThrow(/eight project contracts/i);
  });

  it("rejects a reordered or substitute basket", () => {
    const candidate = validReceipt() as { tokens: Array<{ symbol: string }> };
    [candidate.tokens[0], candidate.tokens[1]] = [candidate.tokens[1], candidate.tokens[0]];
    expect(() => parseDeploymentReceipt(candidate)).toThrow(/basket order/i);
  });

  it("rejects canonical pool fields that do not bind the deployed mETF and hook", () => {
    const candidate = validReceipt() as { canonicalPoolKey: { hooks: string } };
    candidate.canonicalPoolKey.hooks = address("9");
    expect(() => parseDeploymentReceipt(candidate)).toThrow(/canonical pool/i);
  });

  it("rejects malformed addresses and non-HTTPS evidence URLs", () => {
    const candidate = validReceipt() as { explorerBaseUrl: string; contracts: { metf: { address: string } } };
    candidate.contracts.metf.address = "0x1234";
    candidate.explorerBaseUrl = "http://explorer.test";
    expect(() => parseDeploymentReceipt(candidate)).toThrow();
  });

  it("rejects naked, incomplete or extended infrastructure entries", () => {
    const naked = validReceipt() as { infrastructure: Record<string, unknown> };
    naked.infrastructure.permit2 = address("e");
    expect(() => parseDeploymentReceipt(naked)).toThrow(/infrastructure\.permit2/i);

    const missingHash = validReceipt() as { infrastructure: { quoter: Record<string, unknown> } };
    delete missingHash.infrastructure.quoter.codehash;
    expect(() => parseDeploymentReceipt(missingHash)).toThrow(/infrastructure\.quoter.*codehash/i);

    const extraField = validReceipt() as { infrastructure: { universalRouter: Record<string, unknown> } };
    extraField.infrastructure.universalRouter.owner = address("8");
    expect(() => parseDeploymentReceipt(extraField)).toThrow(/exactly address and codehash/i);

    const extraEntry = validReceipt() as { infrastructure: Record<string, unknown> };
    extraEntry.infrastructure.untrustedRouter = { address: address("8"), codehash: hash("8") };
    expect(() => parseDeploymentReceipt(extraEntry)).toThrow(/exactly five infrastructure contracts/i);
  });

  it("rejects zero or duplicate infrastructure evidence", () => {
    const duplicate = validReceipt() as {
      infrastructure: { poolManager: { address: string }; positionManager: { address: string } };
    };
    duplicate.infrastructure.positionManager.address = duplicate.infrastructure.poolManager.address;
    expect(() => parseDeploymentReceipt(duplicate)).toThrow(/infrastructure addresses must be unique/i);

    const zeroHash = validReceipt() as { infrastructure: { permit2: { codehash: string } } };
    zeroHash.infrastructure.permit2.codehash = hash("0");
    expect(() => parseDeploymentReceipt(zeroHash)).toThrow(/non-zero codehash/i);
  });
});
