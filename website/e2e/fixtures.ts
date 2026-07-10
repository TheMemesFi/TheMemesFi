import AxeBuilder from "@axe-core/playwright";
import { expect, test as base, type Page } from "@playwright/test";
import {
  encodeAbiParameters,
  encodeFunctionData,
  keccak256,
  maxUint256,
  toFunctionSelector,
  type Address,
  type Hex,
} from "viem";

const BLOCK_NUMBER = 12_345n;
const BLOCK_TIMESTAMP = 1_800_000_000n;
const RUNTIME_BYTECODE = "0x6000" as Hex;
const MISMATCH_BYTECODE = "0x6001" as Hex;
const RUNTIME_CODEHASH = keccak256(RUNTIME_BYTECODE);
const ZERO_ADDRESS = "0x0000000000000000000000000000000000000000" as Address;
const ZERO_HASH = `0x${"0".repeat(64)}` as Hex;
const BLOCK_HASH = `0x${"b".repeat(64)}` as Hex;
const ROUTE_HASH = `0x${"e".repeat(64)}` as Hex;
const POOL_ID = `0x${"f".repeat(64)}` as Hex;
const ACCOUNT = "0x0000000000000000000000000000000000000013" as Address;
const MAX_UINT160 = 2n ** 160n - 1n;
const MAX_UINT48 = 2n ** 48n - 1n;
const PARTIAL_CLAIM_UNITS = 4n * 10n ** 17n;
const PARTIAL_CLAIM_PAYOUT = 8n * 10n ** 17n;
const PARTIAL_CLAIM_MIN_NET = PARTIAL_CLAIM_PAYOUT * 97n / 100n;
const PUBLIC_COMMIT = "a".repeat(40);
const QUOTE_EVIDENCE_SHA = "c".repeat(64);
const QUOTE_ARTIFACT_SHA = "d".repeat(64);
const EXPLORER = "https://explorer.testnet.chain.robinhood.com";

const address = (value: number) => `0x${value.toString(16).padStart(40, "0")}` as Address;
const hash = (digit: string) => `0x${digit.repeat(64)}` as Hex;

export const CONTRACTS = {
  metf: address(1),
  basketVault: address(2),
  zapRouter: address(3),
  feeCollector: address(4),
  feeHook: address(5),
  genesisEscrow: address(6),
  liquiditySeedEscrow: address(7),
  liquidityLock: address(8),
} as const;

export const TOKENS = [address(9), address(10), address(11), address(12), address(13)] as const;

export const INFRASTRUCTURE = {
  poolManager: address(14),
  positionManager: address(15),
  universalRouter: address(16),
  quoter: address(17),
  permit2: address(18),
} as const;

const PROJECT_KEYS = Object.keys(CONTRACTS) as Array<keyof typeof CONTRACTS>;
const INFRASTRUCTURE_KEYS = Object.keys(INFRASTRUCTURE) as Array<keyof typeof INFRASTRUCTURE>;
const SYMBOLS = ["CASHCAT", "DIH", "ARROW", "MARIAN", "4663"] as const;
const GENESIS_LABELS = ["Configured", "Open", "Committed", "Executing", "LiquidityPending", "Finalized", "Refund", "Recovery"] as const;

export interface Scenario {
  connected?: boolean;
  chainId?: number;
  genesisState?: number;
  quoteMode?: "fresh" | "stale" | "missing";
  winner?: "pool" | "zap";
  mintPaused?: boolean;
  redeemPaused?: boolean;
  quarantinedIndex?: number;
  deferredIndex?: number;
  deferredChangesBeforeConfirm?: boolean;
  runtimeMismatch?: keyof typeof CONTRACTS;
}

interface CallFixture {
  responses: Record<string, Hex>;
  dynamic: {
    metfToZapKey: string;
    metfToPermit2Key: string;
    permit2Key: string;
    uintZero: Hex;
    uintApproved: Hex;
    permit2Zero: Hex;
    permit2Approved: Hex;
    deferredKey?: string;
    deferredInitial: Hex;
    deferredRemaining: Hex;
    claimPreviewKey?: string;
    claimPreviewResponse?: Hex;
    claimTransactionData?: Hex;
  };
}

interface ProviderTelemetry {
  requests: Array<{ method: string; params: unknown }>;
  unexpected: string[];
  sentTransactions: Array<{ to?: Address; data?: Hex; value?: Hex }>;
  rpcFailure: boolean;
}

interface BrowserFixture {
  account: Address;
  targetChainId: number;
  initialChainId: number;
  connected: boolean;
  deferredChangesBeforeConfirm: boolean;
  blockNumber: Hex;
  block: Record<string, unknown>;
  runtimeBytecode: Hex;
  mismatchBytecode: Hex;
  mismatchAddress?: Address;
  callResponses: Record<string, Hex>;
  dynamic: CallFixture["dynamic"];
  addresses: {
    metf: Address;
    zap: Address;
    permit2: Address;
    basketVault: Address;
  };
  selectors: {
    erc20Approve: Hex;
    permit2Approve: Hex;
    deferredClaim: Hex;
  };
}

type AbiInput = { type: string; name?: string; components?: readonly AbiInput[] };

function functionAbi(name: string, inputs: readonly AbiInput[], outputs: readonly AbiInput[]) {
  return [{ type: "function", name, stateMutability: "view", inputs, outputs }] as const;
}

function encodeResult(outputs: readonly AbiInput[], result: unknown): Hex {
  const values = outputs.length === 1 ? [result] : result as readonly unknown[];
  return encodeAbiParameters(outputs as never, values as never);
}

function callKey(to: Address, data: Hex) {
  return `${to.toLowerCase()}|${data.toLowerCase()}`;
}

function registerCall(
  responses: Record<string, Hex>,
  to: Address,
  name: string,
  inputs: readonly AbiInput[],
  args: readonly unknown[],
  outputs: readonly AbiInput[],
  result: unknown,
) {
  const abi = functionAbi(name, inputs, outputs);
  const data = encodeFunctionData({ abi: abi as never, functionName: name as never, args: args as never });
  const key = callKey(to, data);
  responses[key] = encodeResult(outputs, result);
  return key;
}

function makeReceipt() {
  const contract = (key: keyof typeof CONTRACTS, index: number) => ({
    address: CONTRACTS[key],
    codehash: RUNTIME_CODEHASH,
    deploymentTx: hash(((index + 1) % 10).toString()),
    sourceVerificationUrl: `${EXPLORER}/address/${CONTRACTS[key]}?tab=contract`,
    sourceVerificationStatus: "verified",
  });
  const underlying = {
    weth: { address: address(19), codehash: RUNTIME_CODEHASH },
    v2Router: { address: address(20), codehash: RUNTIME_CODEHASH },
    v2Factory: { address: address(21), codehash: RUNTIME_CODEHASH },
    v3Router: { address: address(22), codehash: RUNTIME_CODEHASH },
    v3Factory: { address: address(23), codehash: RUNTIME_CODEHASH },
    v3QuoterV2: { address: address(24), codehash: RUNTIME_CODEHASH },
  };
  const tokens = SYMBOLS.map((symbol, index) => ({
    index,
    symbol,
    address: TOKENS[index],
    decimals: 18,
    codehash: RUNTIME_CODEHASH,
  }));
  const routes = tokens.map((token, index) => {
    const venue = index % 2 === 0 ? "v2" : "v3";
    return {
      index,
      token: token.address,
      venue,
      router: venue === "v2" ? underlying.v2Router.address : underlying.v3Router.address,
      factory: venue === "v2" ? underlying.v2Factory.address : underlying.v3Factory.address,
      pool: address(25 + index),
      fee: venue === "v2" ? 0 : 3000,
      poolCodehash: RUNTIME_CODEHASH,
    };
  });
  const evidencePrefix = `release/evidence/46630/${PUBLIC_COMMIT}`;
  return {
    receiptType: "metf.phase0.public-deployment",
    schemaVersion: 1,
    status: "verified-live",
    chainId: 46630,
    networkName: "Robinhood Chain Testnet",
    gitCommit: PUBLIC_COMMIT,
    compiler: { version: "0.8.26", evmVersion: "cancun" },
    deploymentBlock: { number: Number(BLOCK_NUMBER), hash: BLOCK_HASH, timestamp: Number(BLOCK_TIMESTAMP) },
    contracts: Object.fromEntries(PROJECT_KEYS.map((key, index) => [key, contract(key, index)])),
    tokens,
    routes,
    routeHash: ROUTE_HASH,
    canonicalPoolKey: {
      currency0: ZERO_ADDRESS,
      currency1: CONTRACTS.metf,
      fee: 3000,
      tickSpacing: 60,
      hooks: CONTRACTS.feeHook,
      poolId: POOL_ID,
    },
    infrastructure: Object.fromEntries(INFRASTRUCTURE_KEYS.map((key) => [key, {
      address: INFRASTRUCTURE[key],
      codehash: RUNTIME_CODEHASH,
    }])),
    underlyingInfrastructure: underlying,
    quoteService: {
      status: "verified-live",
      endpoint: "https://thememeetf.com/api/quote",
      serviceVersion: PUBLIC_COMMIT,
      serviceArtifactSha256: QUOTE_ARTIFACT_SHA,
      serviceIdentitySha256: QUOTE_EVIDENCE_SHA,
      gasPolicy: { poolRouterOverhead: 280_000, zapInBase: 850_000, zapOutBase: 1_300_000, v2Leg: 180_000 },
    },
    evidence: {
      deploymentReceipt: { path: `${evidencePrefix}/deployment.json`, sha256: "1".repeat(64) },
      buildInfo: { path: `${evidencePrefix}/build-info.json`, sha256: "2".repeat(64) },
      canonicalCheckpoint: { path: `${evidencePrefix}/canonical-checkpoint.json`, sha256: "4".repeat(64) },
      sourceVerification: { path: `${evidencePrefix}/source-verification.json`, sha256: "3".repeat(64) },
      quoteService: { path: `${evidencePrefix}/quote-service.json`, sha256: QUOTE_EVIDENCE_SHA },
      launchAttestation: { path: `${evidencePrefix}/public-launch-attestation.json`, sha256: "5".repeat(64) },
    },
    explorerBaseUrl: EXPLORER,
  };
}

function makeCallFixture(scenario: Scenario): CallFixture {
  const responses: Record<string, Hex> = {};
  const noInputs: readonly AbiInput[] = [];
  const uintOutput = [{ type: "uint256" }] as const;
  const boolOutput = [{ type: "bool" }] as const;
  const addressOutput = [{ type: "address" }] as const;
  const bytes32Output = [{ type: "bytes32" }] as const;
  const userCommitment = 1n * 10n ** 18n;
  let deferredKey: string | undefined;
  let claimPreviewKey: string | undefined;
  let claimPreviewResponse: Hex | undefined;
  let claimTransactionData: Hex | undefined;

  registerCall(responses, CONTRACTS.metf, "balanceOf", [{ type: "address" }], [ACCOUNT], uintOutput, 25n * 10n ** 18n);
  registerCall(responses, CONTRACTS.metf, "totalSupply", noInputs, [], uintOutput, 1_000n * 10n ** 18n);

  const metfToZapKey = registerCall(
    responses,
    CONTRACTS.metf,
    "allowance",
    [{ type: "address" }, { type: "address" }],
    [ACCOUNT, CONTRACTS.zapRouter],
    uintOutput,
    0n,
  );
  const metfToPermit2Key = registerCall(
    responses,
    CONTRACTS.metf,
    "allowance",
    [{ type: "address" }, { type: "address" }],
    [ACCOUNT, INFRASTRUCTURE.permit2],
    uintOutput,
    0n,
  );
  const permit2Outputs = [{ type: "uint160" }, { type: "uint48" }, { type: "uint48" }] as const;
  const permit2Key = registerCall(
    responses,
    INFRASTRUCTURE.permit2,
    "allowance",
    [{ type: "address" }, { type: "address" }, { type: "address" }],
    [ACCOUNT, CONTRACTS.metf, INFRASTRUCTURE.universalRouter],
    permit2Outputs,
    [0n, 0n, 0n],
  );

  registerCall(responses, CONTRACTS.basketVault, "basket", noInputs, [], [{ type: "address[5]" }], TOKENS);
  registerCall(responses, CONTRACTS.basketVault, "mintPaused", noInputs, [], boolOutput, scenario.mintPaused ?? false);
  registerCall(
    responses,
    CONTRACTS.basketVault,
    "redeemPausedUntil",
    noInputs,
    [],
    [{ type: "uint64" }],
    scenario.redeemPaused ? BLOCK_TIMESTAMP + 3_600n : 0n,
  );

  TOKENS.forEach((token, index) => {
    const deferred = scenario.deferredIndex === index ? 1n * 10n ** 18n : 0n;
    registerCall(responses, CONTRACTS.basketVault, "quarantined", [{ type: "address" }], [token], boolOutput, scenario.quarantinedIndex === index);
    const currentDeferredKey = registerCall(
      responses,
      CONTRACTS.basketVault,
      "deferredUnits",
      [{ type: "address" }, { type: "address" }],
      [ACCOUNT, token],
      uintOutput,
      deferred,
    );
    if (scenario.deferredIndex === index) {
      deferredKey = currentDeferredKey;
      claimPreviewKey = registerCall(
        responses,
        CONTRACTS.basketVault,
        "previewClaim",
        [{ type: "address" }, { type: "address" }, { type: "uint256" }],
        [ACCOUNT, token, PARTIAL_CLAIM_UNITS],
        [{ type: "bool" }, { type: "uint256" }, { type: "uint256" }, { type: "uint256" }],
        [true, PARTIAL_CLAIM_UNITS, 1_000n * 10n ** 18n, PARTIAL_CLAIM_PAYOUT],
      );
      claimPreviewResponse = responses[claimPreviewKey];
      claimTransactionData = encodeFunctionData({
        abi: [{
          type: "function",
          name: "claim",
          stateMutability: "nonpayable",
          inputs: [
            { name: "token", type: "address" },
            { name: "units", type: "uint256" },
            { name: "receiver", type: "address" },
            { name: "minNetAmount", type: "uint256" },
          ],
          outputs: [
            { name: "debit", type: "uint256" },
            { name: "credit", type: "uint256" },
          ],
        }] as const,
        functionName: "claim",
        args: [token, PARTIAL_CLAIM_UNITS, ACCOUNT, PARTIAL_CLAIM_MIN_NET],
      });
    }
    registerCall(
      responses,
      CONTRACTS.basketVault,
      "balanceStatus",
      [{ type: "address" }],
      [token],
      [{ type: "bool" }, { type: "uint256" }, { type: "uint256" }, { type: "uint256" }],
      [true, BigInt(index + 1) * 1_000n * 10n ** 18n, BigInt(index + 1) * 1_000n * 10n ** 18n, deferred],
    );
  });
  registerCall(
    responses,
    CONTRACTS.basketVault,
    "previewRedeem",
    [{ type: "uint256" }],
    [1n * 10n ** 18n],
    [{ type: "uint256[5]" }],
    [1n, 2n, 3n, 4n, 5n].map((value) => value * 10n ** 18n),
  );

  registerCall(responses, CONTRACTS.zapRouter, "routeHash", noInputs, [], bytes32Output, ROUTE_HASH);
  registerCall(responses, CONTRACTS.zapRouter, "computeRouteHash", noInputs, [], bytes32Output, ROUTE_HASH);
  registerCall(responses, CONTRACTS.zapRouter, "routesFinalized", noInputs, [], boolOutput, true);
  registerCall(responses, CONTRACTS.zapRouter, "setupAuthority", noInputs, [], addressOutput, ZERO_ADDRESS);
  registerCall(responses, CONTRACTS.feeHook, "canonicalPoolId", noInputs, [], bytes32Output, POOL_ID);
  registerCall(responses, CONTRACTS.feeCollector, "totalProjectFeesReceived", noInputs, [], uintOutput, 42n * 10n ** 18n);
  registerCall(responses, CONTRACTS.liquiditySeedEscrow, "prefundedETH", noInputs, [], uintOutput, 20n * 10n ** 18n);
  registerCall(responses, CONTRACTS.liquidityLock, "lockedTokenId", noInputs, [], uintOutput, 1n);

  const state = scenario.genesisState ?? 5;
  registerCall(responses, CONTRACTS.genesisEscrow, "state", noInputs, [], [{ type: "uint8" }], state);
  registerCall(responses, CONTRACTS.genesisEscrow, "windowEnd", noInputs, [], [{ type: "uint64" }], BLOCK_TIMESTAMP + 3_600n);
  registerCall(responses, CONTRACTS.genesisEscrow, "launchDeadline", noInputs, [], [{ type: "uint64" }], BLOCK_TIMESTAMP + 7_200n);
  registerCall(responses, CONTRACTS.genesisEscrow, "totalExecutedETH", noInputs, [], uintOutput, 5n * 10n ** 18n);
  registerCall(responses, CONTRACTS.genesisEscrow, "basketBudget", noInputs, [], uintOutput, 10n * 10n ** 18n);
  registerCall(responses, CONTRACTS.genesisEscrow, "trancheNonce", noInputs, [], uintOutput, 3n);
  registerCall(responses, CONTRACTS.genesisEscrow, "userCommittedETH", [{ type: "address" }], [ACCOUNT], uintOutput, userCommitment);
  registerCall(responses, CONTRACTS.genesisEscrow, "metfClaimed", [{ type: "address" }], [ACCOUNT], boolOutput, false);
  registerCall(responses, CONTRACTS.genesisEscrow, "totalCommittedETH", noInputs, [], uintOutput, 10n * 10n ** 18n);
  registerCall(responses, CONTRACTS.genesisEscrow, "trackedEthBalance", noInputs, [], uintOutput, 5n * 10n ** 18n);
  registerCall(responses, CONTRACTS.genesisEscrow, "refundRemainingUnits", [{ type: "uint256" }], [0n], uintOutput, 10n * 10n ** 18n);
  registerCall(responses, CONTRACTS.genesisEscrow, "refundUnitsUsed", [{ type: "address" }, { type: "uint256" }], [ACCOUNT, 0n], uintOutput, 0n);
  TOKENS.forEach((_, index) => {
    const assetIndex = BigInt(index + 1);
    registerCall(responses, CONTRACTS.genesisEscrow, "refundUnitsUsed", [{ type: "address" }, { type: "uint256" }], [ACCOUNT, assetIndex], uintOutput, 0n);
    const output = BigInt(index + 1) * 10n ** 18n;
    registerCall(
      responses,
      CONTRACTS.genesisEscrow,
      "previewRefundToken",
      [{ type: "address" }, { type: "uint8" }, { type: "uint256" }],
      [ACCOUNT, index, userCommitment],
      [{ type: "bool" }, { type: "uint256" }, { type: "uint256" }, { type: "uint256" }],
      [true, output, output, output],
    );
  });
  registerCall(responses, CONTRACTS.genesisEscrow, "recoveryFeeRemainingUnits", noInputs, [], uintOutput, 10n * 10n ** 18n);
  registerCall(responses, CONTRACTS.genesisEscrow, "recoveryFeeUnitsUsed", [{ type: "address" }], [ACCOUNT], uintOutput, 0n);

  return {
    responses,
    dynamic: {
      metfToZapKey,
      metfToPermit2Key,
      permit2Key,
      uintZero: encodeResult(uintOutput, 0n),
      uintApproved: encodeResult(uintOutput, maxUint256),
      permit2Zero: encodeResult(permit2Outputs, [0n, 0n, 0n]),
      permit2Approved: encodeResult(permit2Outputs, [MAX_UINT160, MAX_UINT48, 0n]),
      deferredKey,
      deferredInitial: encodeResult(uintOutput, 1n * 10n ** 18n),
      deferredRemaining: encodeResult(uintOutput, 6n * 10n ** 17n),
      claimPreviewKey,
      claimPreviewResponse,
      claimTransactionData,
    },
  };
}

function makeBrowserFixture(scenario: Scenario): BrowserFixture {
  const calls = makeCallFixture(scenario);
  return {
    account: ACCOUNT,
    targetChainId: 46630,
    initialChainId: scenario.chainId ?? 46630,
    connected: scenario.connected ?? true,
    deferredChangesBeforeConfirm: scenario.deferredChangesBeforeConfirm ?? false,
    blockNumber: `0x${BLOCK_NUMBER.toString(16)}` as Hex,
    runtimeBytecode: RUNTIME_BYTECODE,
    mismatchBytecode: MISMATCH_BYTECODE,
    mismatchAddress: scenario.runtimeMismatch ? CONTRACTS[scenario.runtimeMismatch] : undefined,
    callResponses: calls.responses,
    dynamic: calls.dynamic,
    addresses: {
      metf: CONTRACTS.metf,
      zap: CONTRACTS.zapRouter,
      permit2: INFRASTRUCTURE.permit2,
      basketVault: CONTRACTS.basketVault,
    },
    selectors: {
      erc20Approve: toFunctionSelector("approve(address,uint256)"),
      permit2Approve: toFunctionSelector("approve(address,address,uint160,uint48)"),
      deferredClaim: toFunctionSelector("claim(address,uint256,address,uint256)"),
    },
    block: {
      number: `0x${BLOCK_NUMBER.toString(16)}`,
      hash: BLOCK_HASH,
      parentHash: `0x${"a".repeat(64)}`,
      nonce: "0x0000000000000000",
      sha3Uncles: ZERO_HASH,
      logsBloom: `0x${"0".repeat(512)}`,
      transactionsRoot: hash("1"),
      stateRoot: hash("2"),
      receiptsRoot: hash("3"),
      miner: ZERO_ADDRESS,
      difficulty: "0x0",
      totalDifficulty: "0x0",
      extraData: "0x",
      size: "0x1",
      gasLimit: "0x1c9c380",
      gasUsed: "0x5208",
      timestamp: `0x${BLOCK_TIMESTAMP.toString(16)}`,
      transactions: [],
      uncles: [],
      mixHash: hash("4"),
      baseFeePerGas: "0x1",
    },
  };
}

function marketSnapshot() {
  return {
    indicativeNav: (1n * 10n ** 18n).toString(),
    executableEthExit: (95n * 10n ** 16n).toString(),
    executableEthExitIncludesProjectFee: true,
    poolMarketPrice: (1n * 10n ** 18n).toString(),
    premiumDiscountBps: 0,
    basket: SYMBOLS.map((symbol) => ({
      symbol,
      amountPerMetf: (1n * 10n ** 18n).toString(),
      startWeightBps: 2000,
      currentWeightBps: 2000,
    })),
  };
}

function costs(route: "pool" | "zap") {
  const projectFee = 10n ** 15n;
  const lpFee = route === "pool" ? 3n * 10n ** 14n : 0n;
  const underlyingFees = route === "zap" ? 5n * 10n ** 14n : 0n;
  const priceImpact = 2n * 10n ** 14n;
  const gas = 1n * 10n ** 14n;
  return {
    projectFee: projectFee.toString(),
    lpFee: lpFee.toString(),
    underlyingFees: underlyingFees.toString(),
    priceImpact: priceImpact.toString(),
    gas: gas.toString(),
    total: (projectFee + lpFee + underlyingFees + priceImpact + gas).toString(),
  };
}

function quoteBundle(body: Record<string, unknown>, scenario: Scenario) {
  const action = body.action as "buy" | "sellToETH";
  const amountIn = BigInt(body.amountIn as string);
  const degraded = body.degradedPoolExit === true;
  const recovery = body.genesisState === 7;
  const winner = scenario.winner ?? "pool";
  const quotedAtMs = Date.now() - (scenario.quoteMode === "stale" ? 16_000 : 0);
  const poolExpected = action === "buy"
    ? (winner === "pool" ? 2_000n : 1_900n) * 10n ** 15n
    : (winner === "pool" ? 900n : 850n) * 10n ** 15n;
  const zapExpected = action === "buy"
    ? (winner === "zap" ? 2_000n : 1_900n) * 10n ** 15n
    : (winner === "zap" ? 900n : 850n) * 10n ** 15n;
  const route = (name: "pool" | "zap") => {
    const expectedOutput = name === "pool" ? poolExpected : zapExpected;
    const minimumOutput = expectedOutput * 97n / 100n;
    let execution: Record<string, unknown>;
    if (name === "pool") {
      execution = {
        kind: "pool",
        amountIn: amountIn.toString(),
        amountOutMinimum: minimumOutput.toString(),
        value: action === "buy" ? amountIn.toString() : "0",
      };
    } else if (action === "buy") {
      const projectFee = amountIn * 100n / 10_000n;
      const split = (amountIn - projectFee) / 5n;
      execution = {
        kind: "zapIn",
        ethSplits: Array(5).fill(split.toString()),
        minTokenOut: ["100", "100", "100", "100", "100"],
        expectedTokenRefunds: ["0", "0", "0", "0", "0"],
        minShares: minimumOutput.toString(),
        value: amountIn.toString(),
      };
    } else {
      execution = {
        kind: "zapOut",
        shares: amountIn.toString(),
        minEthPerLeg: ["100", "100", "100", "100", "100"],
        minTotalEth: minimumOutput.toString(),
      };
    }
    return {
      route: name,
      complete: true,
      expectedOutput: expectedOutput.toString(),
      minimumOutput: minimumOutput.toString(),
      costs: costs(name),
      failureBehavior: name === "pool" ? "The canonical pool swap reverts at its minimum." : "Any failed five-leg Zap execution reverts atomically.",
      execution,
    };
  };
  const routes = degraded ? [route("pool")] : recovery ? [route("zap")] : [route("pool"), route("zap")];
  return {
    schemaVersion: 1,
    chainId: 46630,
    serviceVersion: body.serviceVersion,
    serviceIdentitySha256: body.serviceIdentitySha256,
    serviceArtifactSha256: body.serviceArtifactSha256,
    action,
    amountIn: amountIn.toString(),
    ...(degraded ? {} : { routeHash: ROUTE_HASH }),
    poolId: POOL_ID,
    quotedAtMs,
    blockNumber: BLOCK_NUMBER.toString(),
    blockHash: BLOCK_HASH,
    routes: scenario.quoteMode === "missing" ? [] : routes,
    market: degraded || recovery ? null : marketSnapshot(),
  };
}

export interface ScenarioHandle {
  quoteRequests: Array<Record<string, unknown>>;
  telemetry(): Promise<ProviderTelemetry>;
  setRpcFailure(value: boolean): Promise<void>;
}

export async function getBlockingAccessibilityViolations(page: Page) {
  return (await new AxeBuilder({ page })
    .withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa"])
    .analyze()).violations.filter((violation) => violation.impact === "critical" || violation.impact === "serious");
}

export async function expectNoBlockingAccessibilityViolations(page: Page) {
  const violations = await getBlockingAccessibilityViolations(page);
  expect(violations, "serious or critical WCAG violations").toEqual([]);
}

export async function installScenario(page: Page, scenario: Scenario = {}): Promise<ScenarioHandle> {
  const receipt = makeReceipt();
  const fixture = makeBrowserFixture(scenario);
  const quoteRequests: Array<Record<string, unknown>> = [];

  await page.route("**/deployments/46630.json", async (route) => {
    await route.fulfill({ json: receipt });
  });
  await page.route("https://thememeetf.com/api/quote", async (route) => {
    if (route.request().method() === "OPTIONS") {
      await route.fulfill({ status: 204, headers: { "access-control-allow-origin": "*", "access-control-allow-headers": "*" } });
      return;
    }
    const body = route.request().postDataJSON() as Record<string, unknown>;
    quoteRequests.push(body);
    await route.fulfill({
      json: quoteBundle(body, scenario),
      headers: { "access-control-allow-origin": "*", "content-type": "application/json" },
    });
  });

  await page.addInitScript((input: BrowserFixture) => {
    const lower = (value: string | undefined) => value?.toLowerCase();
    const state = {
      connected: input.connected,
      chainId: input.initialChainId,
      rpcFailure: false,
      metfToZapApproved: false,
      metfToPermit2Approved: false,
      permit2Approved: false,
      deferredClaimed: false,
      deferredReadCount: 0,
      txNonce: 0,
      transactions: [] as Array<{ to?: Address; data?: Hex; value?: Hex }>,
      requests: [] as Array<{ method: string; params: unknown }>,
      unexpected: [] as string[],
    };
    const listeners = new Map<string, Set<(...args: unknown[]) => void>>();
    const emit = (event: string, value: unknown) => listeners.get(event)?.forEach((listener) => listener(value));
    const failIfOffline = (method: string) => {
      if (state.rpcFailure && ["eth_blockNumber", "eth_getCode", "eth_getBlockByNumber", "eth_call"].includes(method)) {
        throw new Error("Deterministic wallet RPC outage");
      }
    };
    const transactionReceipt = (transactionHash: Hex, transaction: { to?: Address }) => ({
      transactionHash,
      transactionIndex: "0x0",
      blockHash: input.block.hash,
      blockNumber: input.block.number,
      from: input.account,
      to: transaction.to ?? null,
      cumulativeGasUsed: "0x5208",
      gasUsed: "0x5208",
      contractAddress: null,
      logs: [],
      logsBloom: `0x${"0".repeat(512)}`,
      status: "0x1",
      effectiveGasPrice: "0x1",
      type: "0x2",
    });
    const hashes = new Map<Hex, { to?: Address; data?: Hex; value?: Hex }>();

    const provider = {
      async request({ method, params = [] }: { method: string; params?: readonly unknown[] | object }) {
        state.requests.push({ method, params });
        failIfOffline(method);
        const list = Array.isArray(params) ? params : [];
        if (method === "eth_accounts") return state.connected ? [input.account] : [];
        if (method === "eth_requestAccounts") {
          state.connected = true;
          emit("accountsChanged", [input.account]);
          return [input.account];
        }
        if (method === "eth_chainId") return `0x${state.chainId.toString(16)}`;
        if (method === "eth_blockNumber") return input.blockNumber;
        if (method === "wallet_switchEthereumChain") {
          const requested = list[0] as { chainId?: string } | undefined;
          state.chainId = Number.parseInt(requested?.chainId ?? `0x${input.targetChainId.toString(16)}`, 16);
          emit("chainChanged", `0x${state.chainId.toString(16)}`);
          return null;
        }
        if (method === "eth_getCode") {
          const target = lower(list[0] as string);
          return target === lower(input.mismatchAddress) ? input.mismatchBytecode : input.runtimeBytecode;
        }
        if (method === "eth_getBlockByNumber") return input.block;
        if (method === "eth_call") {
          const call = list[0] as { to?: Address; data?: Hex };
          const key = `${lower(call.to)}|${lower(call.data)}`;
          if (key === input.dynamic.metfToZapKey) return state.metfToZapApproved ? input.dynamic.uintApproved : input.dynamic.uintZero;
          if (key === input.dynamic.metfToPermit2Key) return state.metfToPermit2Approved ? input.dynamic.uintApproved : input.dynamic.uintZero;
          if (key === input.dynamic.permit2Key) return state.permit2Approved ? input.dynamic.permit2Approved : input.dynamic.permit2Zero;
          if (input.dynamic.deferredKey && key === input.dynamic.deferredKey) {
            state.deferredReadCount += 1;
            if (input.deferredChangesBeforeConfirm && state.deferredReadCount >= 3) {
              return input.dynamic.deferredRemaining;
            }
            return state.deferredClaimed ? input.dynamic.deferredRemaining : input.dynamic.deferredInitial;
          }
          if (input.dynamic.claimPreviewKey && key === input.dynamic.claimPreviewKey && input.dynamic.claimPreviewResponse) {
            return input.dynamic.claimPreviewResponse;
          }
          const response = input.callResponses[key];
          if (response) return response;
          state.unexpected.push(`eth_call ${key}`);
          throw new Error(`Unexpected deterministic eth_call ${key}`);
        }
        if (method === "eth_estimateGas") return "0x30d40";
        if (method === "eth_gasPrice") return "0x3b9aca00";
        if (method === "eth_sendTransaction") {
          const transaction = list[0] as { to?: Address; data?: Hex; value?: Hex };
          state.transactions.push(transaction);
          const to = lower(transaction.to);
          const data = lower(transaction.data) ?? "0x";
          if (to === lower(input.addresses.metf) && data.startsWith(lower(input.selectors.erc20Approve) ?? "")) {
            const spender = `0x${data.slice(34, 74)}`;
            if (spender === lower(input.addresses.zap)) state.metfToZapApproved = true;
            if (spender === lower(input.addresses.permit2)) state.metfToPermit2Approved = true;
          }
          if (to === lower(input.addresses.permit2) && data.startsWith(lower(input.selectors.permit2Approve) ?? "")) {
            state.permit2Approved = true;
          }
          if (
            to === lower(input.addresses.basketVault)
            && input.dynamic.claimTransactionData
            && data === lower(input.dynamic.claimTransactionData)
          ) {
            state.deferredClaimed = true;
          }
          state.txNonce += 1;
          const transactionHash = `0x${state.txNonce.toString(16).padStart(64, "0")}` as Hex;
          hashes.set(transactionHash, transaction);
          return transactionHash;
        }
        if (method === "eth_getTransactionReceipt") {
          const transactionHash = list[0] as Hex;
          const transaction = hashes.get(transactionHash);
          return transaction ? transactionReceipt(transactionHash, transaction) : null;
        }
        if (method === "eth_getTransactionByHash") {
          const transactionHash = list[0] as Hex;
          const transaction = hashes.get(transactionHash);
          return transaction ? {
            hash: transactionHash,
            blockHash: input.block.hash,
            blockNumber: input.block.number,
            transactionIndex: "0x0",
            from: input.account,
            to: transaction.to ?? null,
            gas: "0x5208",
            gasPrice: "0x1",
            input: transaction.data ?? "0x",
            nonce: "0x0",
            value: transaction.value ?? "0x0",
            type: "0x2",
            chainId: `0x${input.targetChainId.toString(16)}`,
            maxFeePerGas: "0x1",
            maxPriorityFeePerGas: "0x1",
            v: "0x0",
            r: "0x0",
            s: "0x0",
          } : null;
        }
        state.unexpected.push(method);
        throw new Error(`Unexpected deterministic RPC method ${method}`);
      },
      on(event: string, listener: (...args: unknown[]) => void) {
        const bucket = listeners.get(event) ?? new Set();
        bucket.add(listener);
        listeners.set(event, bucket);
      },
      removeListener(event: string, listener: (...args: unknown[]) => void) {
        listeners.get(event)?.delete(listener);
      },
    };
    Object.defineProperty(window, "ethereum", { configurable: true, value: provider });
    Object.defineProperty(window, "__METF_E2E__", {
      configurable: true,
      value: {
        setRpcFailure(value: boolean) {
          state.rpcFailure = value;
          emit("chainChanged", `0x${state.chainId.toString(16)}`);
        },
        telemetry() {
          return {
            requests: [...state.requests],
            unexpected: [...state.unexpected],
            sentTransactions: [...state.transactions],
            rpcFailure: state.rpcFailure,
          };
        },
      },
    });
  }, fixture);

  await page.goto("/");
  await expect(page.getByText("Receipt valid", { exact: true })).toBeAttached();
  const connected = scenario.connected ?? true;
  const chainId = scenario.chainId ?? 46630;
  if (connected && chainId === 46630) {
    await expect(page.locator(".genesis-heading > span")).toHaveText(
      scenario.runtimeMismatch === "genesisEscrow" ? "Unavailable" : GENESIS_LABELS[scenario.genesisState ?? 5],
    );
  }

  return {
    quoteRequests,
    telemetry: () => page.evaluate(() => (window as unknown as { __METF_E2E__: { telemetry(): ProviderTelemetry } }).__METF_E2E__.telemetry()),
    setRpcFailure: (value) => page.evaluate((next) => (window as unknown as { __METF_E2E__: { setRpcFailure(value: boolean): void } }).__METF_E2E__.setRpcFailure(next), value),
  };
}

const test = base.extend<{ qualityGate: void }>({
  qualityGate: [async ({ page }, use) => {
    const consoleErrors: string[] = [];
    const pageErrors: string[] = [];
    const failedRequests: string[] = [];
    const failedResponses: string[] = [];
    page.on("console", (message) => {
      if (message.type() === "error") consoleErrors.push(message.text());
    });
    page.on("pageerror", (error) => pageErrors.push(error.message));
    page.on("requestfailed", (request) => {
      const failure = request.failure()?.errorText ?? "unknown";
      const strictModeAbort = failure.includes("ERR_ABORTED") && (
        request.url().includes("/deployments/46630.json") || request.url().includes("thememeetf.com/api/quote")
      );
      if (!strictModeAbort) failedRequests.push(`${request.method()} ${request.url()} ${failure}`);
    });
    page.on("response", (response) => {
      if (response.status() >= 400) failedResponses.push(`${response.status()} ${response.url()}`);
    });

    await use();

    if (page.url().startsWith("http://127.0.0.1:4173")) {
      await expectNoBlockingAccessibilityViolations(page);
      const layout = await page.evaluate(() => ({
        viewport: window.innerWidth,
        document: document.documentElement.scrollWidth,
        bodyText: document.body.innerText.trim().length,
        overlay: Boolean(document.querySelector(".vite-error-overlay, #webpack-dev-server-client-overlay")),
        unexpectedRpc: (window as unknown as { __METF_E2E__?: { telemetry(): ProviderTelemetry } }).__METF_E2E__?.telemetry().unexpected ?? [],
      }));
      expect(consoleErrors, "unexpected console.error output").toEqual([]);
      expect(pageErrors, "uncaught errors or unhandled rejections").toEqual([]);
      expect(failedRequests, "failed browser resources").toEqual([]);
      expect(failedResponses, "HTTP error resources").toEqual([]);
      expect(layout.bodyText, "page must render meaningful content").toBeGreaterThan(0);
      expect(layout.overlay, "Vite error overlay").toBe(false);
      expect(layout.document, "page-level horizontal overflow").toBeLessThanOrEqual(layout.viewport);
      expect(layout.unexpectedRpc, "unhandled deterministic RPC methods/calls").toEqual([]);
    }
  }, { auto: true }],
});

export { expect, test };
