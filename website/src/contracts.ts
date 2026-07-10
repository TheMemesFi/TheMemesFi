import { keccak256, type Address, type Hex } from "viem";

import {
  INFRASTRUCTURE_KEYS,
  PROJECT_CONTRACT_KEYS,
  type DeploymentReceipt,
  type InfrastructureKey,
  type ProjectContractKey,
} from "./config";

export const GENESIS_LABELS = [
  "Configured",
  "Open",
  "Committed",
  "Executing",
  "LiquidityPending",
  "Finalized",
  "Refund",
  "Recovery",
] as const;

const GENESIS_DISTRIBUTABLE_SUPPLY = 1_000_000_000n * 10n ** 18n - 1_000_000n;
const ZERO_ADDRESS = "0x0000000000000000000000000000000000000000";

export type RuntimeCodeState = "verified" | "mismatch" | "unavailable";

export interface RuntimeCodeEvidence {
  status: RuntimeCodeState;
  expectedCodehash: Hex;
  actualCodehash: Hex | null;
}

export interface CodeStatus {
  project: Record<ProjectContractKey, RuntimeCodeEvidence>;
  infrastructure: Record<InfrastructureKey, RuntimeCodeEvidence>;
  verifiedCount: number;
  totalCount: 13;
}

export interface CapabilityStatus {
  enabled: boolean;
  blockers: readonly string[];
}

export interface ProjectCapabilities {
  core: CapabilityStatus;
  inKind: CapabilityStatus;
  zap: CapabilityStatus;
  poolBuy: CapabilityStatus;
  poolSell: CapabilityStatus;
  warnings: readonly string[];
}

export interface GenesisClaims {
  metf: bigint;
  refundEth: bigint;
  refundTokens: readonly [bigint | null, bigint | null, bigint | null, bigint | null, bigint | null];
  recoveryFee: bigint;
}

export function calculateGenesisClaims(input: {
  state: number;
  userCommittedETH: bigint;
  totalCommittedETH: bigint;
  metfClaimed: boolean;
  refundEthBalance: bigint;
  refundEthAvailableUnits: bigint;
  refundEthRemainingUnits: bigint;
  refundTokenPayouts: readonly [bigint | null, bigint | null, bigint | null, bigint | null, bigint | null];
  recoveryFeeBalance: bigint;
  recoveryFeeAvailableUnits: bigint;
  recoveryFeeRemainingUnits: bigint;
}): GenesisClaims {
  const metf = (input.state === 5 || input.state === 7) && !input.metfClaimed && input.totalCommittedETH !== 0n
    ? (GENESIS_DISTRIBUTABLE_SUPPLY * input.userCommittedETH) / input.totalCommittedETH
    : 0n;
  const refundEth = input.state === 6 && input.refundEthRemainingUnits !== 0n
    ? (input.refundEthBalance * input.refundEthAvailableUnits) / input.refundEthRemainingUnits
    : 0n;
  const recoveryFee = input.state === 7 && input.recoveryFeeRemainingUnits !== 0n
    ? (input.recoveryFeeBalance * input.recoveryFeeAvailableUnits) / input.recoveryFeeRemainingUnits
    : 0n;
  return {
    metf,
    refundEth,
    refundTokens: input.state === 6 ? input.refundTokenPayouts : [0n, 0n, 0n, 0n, 0n],
    recoveryFee,
  };
}

interface CodeClient {
  getBytecode(args: { address: Address }): Promise<Hex | undefined>;
}

interface ContractReadClient {
  readContract(args: {
    address: Address;
    abi: readonly unknown[];
    functionName: string;
    args?: readonly unknown[];
  }): Promise<unknown>;
}

export interface ProjectReadClient extends CodeClient, ContractReadClient {
  getBlockNumber(): Promise<bigint>;
  getBlock(args: { blockNumber: bigint }): Promise<{ timestamp: bigint }>;
}

export interface RedeemPreviewClient extends ContractReadClient {
  getBlockNumber(): Promise<bigint>;
  estimateContractGas(args: {
    account: Address;
    address: Address;
    abi: readonly unknown[];
    functionName: string;
    args: readonly unknown[];
  }): Promise<bigint>;
  getGasPrice(): Promise<bigint>;
}

export interface DeferredClaimPreviewClient extends ContractReadClient {}

export interface ProjectState {
  codeStatus: CodeStatus;
  capabilities: ProjectCapabilities;
  blockNumber: bigint;
  blockTimestamp: bigint;
  metfBalance: bigint | null;
  totalSupply: bigint | null;
  mintPaused: boolean | null;
  redeemPausedUntil: bigint | null;
  redeemPaused: boolean | null;
  routeHashVerified: boolean;
  routeBinding: {
    storedRouteHash: Hex | null;
    computedRouteHash: Hex | null;
    routesFinalized: boolean | null;
    setupAuthority: Address | null;
  };
  canonicalPoolVerified: boolean;
  basket: readonly {
    symbol: string;
    address: Address;
    decimals: number;
    freeBalance: bigint | null;
    accountedBalance: bigint | null;
    balanceQueryable: boolean | null;
    amountPerMetf: bigint | null;
    deferredUnits: bigint | null;
    totalDeferredUnits: bigint | null;
    quarantined: boolean | null;
  }[];
  genesis: {
    state: number | null;
    trustworthy: boolean;
    label: (typeof GENESIS_LABELS)[number] | "Unavailable";
    windowEnd: bigint | null;
    launchDeadline: bigint | null;
    remainingSeconds: bigint | null;
    totalExecutedETH: bigint | null;
    basketBudget: bigint | null;
    trancheNonce: bigint | null;
    userCommittedETH: bigint | null;
    metfClaimed: boolean | null;
    claims?: GenesisClaims;
  };
  totalProjectFeesReceived: bigint | null;
  prefundedSeedETH: bigint | null;
  lockedTokenId: bigint | null;
  approvals: {
    metfToZap: bigint;
    metfToPermit2: bigint;
    permit2ToUniversalRouter: bigint;
    permit2Expiration: number;
  };
}

const commonAbi = [
  { type: "function", name: "balanceOf", stateMutability: "view", inputs: [{ name: "account", type: "address" }], outputs: [{ type: "uint256" }] },
  { type: "function", name: "totalSupply", stateMutability: "view", inputs: [], outputs: [{ type: "uint256" }] },
  { type: "function", name: "allowance", stateMutability: "view", inputs: [{ type: "address" }, { type: "address" }], outputs: [{ type: "uint256" }] },
] as const;

const permit2Abi = [
  {
    type: "function",
    name: "allowance",
    stateMutability: "view",
    inputs: [{ type: "address" }, { type: "address" }, { type: "address" }],
    outputs: [{ type: "uint160" }, { type: "uint48" }, { type: "uint48" }],
  },
] as const;

const vaultAbi = [
  { type: "function", name: "basket", stateMutability: "view", inputs: [], outputs: [{ type: "address[5]" }] },
  { type: "function", name: "mintPaused", stateMutability: "view", inputs: [], outputs: [{ type: "bool" }] },
  { type: "function", name: "redeemPausedUntil", stateMutability: "view", inputs: [], outputs: [{ type: "uint64" }] },
  { type: "function", name: "quarantined", stateMutability: "view", inputs: [{ type: "address" }], outputs: [{ type: "bool" }] },
  { type: "function", name: "deferredUnits", stateMutability: "view", inputs: [{ type: "address" }, { type: "address" }], outputs: [{ type: "uint256" }] },
  {
    type: "function",
    name: "previewClaim",
    stateMutability: "view",
    inputs: [{ type: "address" }, { type: "address" }, { type: "uint256" }],
    outputs: [{ type: "bool" }, { type: "uint256" }, { type: "uint256" }, { type: "uint256" }],
  },
  {
    type: "function",
    name: "balanceStatus",
    stateMutability: "view",
    inputs: [{ type: "address" }],
    outputs: [{ type: "bool" }, { type: "uint256" }, { type: "uint256" }, { type: "uint256" }],
  },
  { type: "function", name: "previewRedeem", stateMutability: "view", inputs: [{ type: "uint256" }], outputs: [{ type: "uint256[5]" }] },
  {
    type: "function",
    name: "redeem",
    stateMutability: "nonpayable",
    inputs: [{ type: "uint256" }, { type: "uint256[5]" }, { type: "address" }, { type: "address" }],
    outputs: [{ type: "uint256[5]" }, { type: "uint256[5]" }],
  },
] as const;

const zapAbi = [
  { type: "function", name: "routeHash", stateMutability: "view", inputs: [], outputs: [{ type: "bytes32" }] },
  { type: "function", name: "computeRouteHash", stateMutability: "view", inputs: [], outputs: [{ type: "bytes32" }] },
  { type: "function", name: "routesFinalized", stateMutability: "view", inputs: [], outputs: [{ type: "bool" }] },
  { type: "function", name: "setupAuthority", stateMutability: "view", inputs: [], outputs: [{ type: "address" }] },
] as const;

const hookAbi = [
  { type: "function", name: "canonicalPoolId", stateMutability: "view", inputs: [], outputs: [{ type: "bytes32" }] },
] as const;

const genesisAbi = [
  { type: "function", name: "state", stateMutability: "view", inputs: [], outputs: [{ type: "uint8" }] },
  { type: "function", name: "windowEnd", stateMutability: "view", inputs: [], outputs: [{ type: "uint64" }] },
  { type: "function", name: "launchDeadline", stateMutability: "view", inputs: [], outputs: [{ type: "uint64" }] },
  { type: "function", name: "totalExecutedETH", stateMutability: "view", inputs: [], outputs: [{ type: "uint256" }] },
  { type: "function", name: "basketBudget", stateMutability: "view", inputs: [], outputs: [{ type: "uint256" }] },
  { type: "function", name: "trancheNonce", stateMutability: "view", inputs: [], outputs: [{ type: "uint256" }] },
  { type: "function", name: "userCommittedETH", stateMutability: "view", inputs: [{ type: "address" }], outputs: [{ type: "uint256" }] },
  { type: "function", name: "metfClaimed", stateMutability: "view", inputs: [{ type: "address" }], outputs: [{ type: "bool" }] },
  { type: "function", name: "totalCommittedETH", stateMutability: "view", inputs: [], outputs: [{ type: "uint256" }] },
  { type: "function", name: "trackedEthBalance", stateMutability: "view", inputs: [], outputs: [{ type: "uint256" }] },
  { type: "function", name: "refundRemainingUnits", stateMutability: "view", inputs: [{ type: "uint256" }], outputs: [{ type: "uint256" }] },
  { type: "function", name: "refundUnitsUsed", stateMutability: "view", inputs: [{ type: "address" }, { type: "uint256" }], outputs: [{ type: "uint256" }] },
  {
    type: "function",
    name: "previewRefundToken",
    stateMutability: "view",
    inputs: [{ type: "address" }, { type: "uint8" }, { type: "uint256" }],
    outputs: [{ type: "bool" }, { type: "uint256" }, { type: "uint256" }, { type: "uint256" }],
  },
  { type: "function", name: "recoveryFeeRemainingUnits", stateMutability: "view", inputs: [], outputs: [{ type: "uint256" }] },
  { type: "function", name: "recoveryFeeUnitsUsed", stateMutability: "view", inputs: [{ type: "address" }], outputs: [{ type: "uint256" }] },
] as const;

const counterAbi = [
  { type: "function", name: "totalProjectFeesReceived", stateMutability: "view", inputs: [], outputs: [{ type: "uint256" }] },
] as const;

const seedAbi = [
  { type: "function", name: "prefundedETH", stateMutability: "view", inputs: [], outputs: [{ type: "uint256" }] },
] as const;

const lockAbi = [
  { type: "function", name: "lockedTokenId", stateMutability: "view", inputs: [], outputs: [{ type: "uint256" }] },
] as const;

const lower = (value: string) => value.toLowerCase();

async function inspectRuntimeCode(
  client: CodeClient,
  address: Address,
  expectedCodehash: Hex,
): Promise<RuntimeCodeEvidence> {
  try {
    const runtime = await client.getBytecode({ address });
    if (!runtime || runtime === "0x") {
      return { status: "unavailable", expectedCodehash, actualCodehash: null };
    }
    const actualCodehash = keccak256(runtime);
    return {
      status: lower(actualCodehash) === lower(expectedCodehash) ? "verified" : "mismatch",
      expectedCodehash,
      actualCodehash,
    };
  } catch {
    return { status: "unavailable", expectedCodehash, actualCodehash: null };
  }
}

export async function readCodeStatus(client: CodeClient, receipt: DeploymentReceipt): Promise<CodeStatus> {
  const [projectEntries, infrastructureEntries] = await Promise.all([
    Promise.all(PROJECT_CONTRACT_KEYS.map(async (key) => [
      key,
      await inspectRuntimeCode(client, receipt.contracts[key].address, receipt.contracts[key].codehash),
    ] as const)),
    Promise.all(INFRASTRUCTURE_KEYS.map(async (key) => [
      key,
      await inspectRuntimeCode(client, receipt.infrastructure[key].address, receipt.infrastructure[key].codehash),
    ] as const)),
  ]);
  const project = Object.fromEntries(projectEntries) as Record<ProjectContractKey, RuntimeCodeEvidence>;
  const infrastructure = Object.fromEntries(infrastructureEntries) as Record<InfrastructureKey, RuntimeCodeEvidence>;
  const verifiedCount = [...Object.values(project), ...Object.values(infrastructure)]
    .filter((entry) => entry.status === "verified").length;
  return { project, infrastructure, verifiedCount, totalCount: 13 };
}

type RuntimeDependency =
  | { scope: "project"; key: ProjectContractKey; label: string }
  | { scope: "infrastructure"; key: InfrastructureKey; label: string };

const CORE_RUNTIME_DEPENDENCIES: readonly RuntimeDependency[] = [
  { scope: "project", key: "basketVault", label: "BasketVault" },
  { scope: "project", key: "metf", label: "mETF" },
  { scope: "project", key: "genesisEscrow", label: "GenesisEscrow" },
  { scope: "project", key: "liquidityLock", label: "LiquidityLock" },
  { scope: "project", key: "liquiditySeedEscrow", label: "LiquiditySeedEscrow" },
  { scope: "infrastructure", key: "positionManager", label: "Position Manager" },
];

const ZAP_RUNTIME_DEPENDENCIES: readonly RuntimeDependency[] = [
  { scope: "project", key: "zapRouter", label: "ZapRouter" },
  { scope: "project", key: "feeCollector", label: "FeeCollector" },
];

const POOL_SHARED_RUNTIME_DEPENDENCIES: readonly RuntimeDependency[] = [
  { scope: "project", key: "feeHook", label: "FeeHook" },
  { scope: "project", key: "feeCollector", label: "FeeCollector" },
  { scope: "infrastructure", key: "poolManager", label: "PoolManager" },
  { scope: "infrastructure", key: "universalRouter", label: "Universal Router" },
];

const POOL_SELL_ONLY_RUNTIME_DEPENDENCIES: readonly RuntimeDependency[] = [
  { scope: "project", key: "metf", label: "mETF" },
  { scope: "infrastructure", key: "permit2", label: "Permit2" },
];

function runtimeBlockers(codeStatus: CodeStatus, dependencies: readonly RuntimeDependency[]): string[] {
  return dependencies.flatMap((dependency) => {
    const evidence = dependency.scope === "project"
      ? codeStatus.project[dependency.key]
      : codeStatus.infrastructure[dependency.key];
    return evidence.status === "verified" ? [] : [`${dependency.label} runtime ${evidence.status}`];
  });
}

export function deriveProjectCapabilities(input: {
  codeStatus: CodeStatus;
  routeHashVerified: boolean;
  routeBindingAvailable: boolean;
  canonicalPoolVerified: boolean;
  canonicalPoolBindingAvailable: boolean;
  coreStateBlockers?: readonly string[];
  warnings?: readonly string[];
}): ProjectCapabilities {
  const coreBlockers = [
    ...runtimeBlockers(input.codeStatus, CORE_RUNTIME_DEPENDENCIES),
    ...(input.coreStateBlockers ?? []),
  ];
  const zapBlockers = [
    ...coreBlockers,
    ...runtimeBlockers(input.codeStatus, ZAP_RUNTIME_DEPENDENCIES),
  ];
  if (!input.routeHashVerified) {
    zapBlockers.push(input.routeBindingAvailable ? "Zap route binding mismatch" : "Zap route binding unavailable");
  }
  const poolBuyBlockers = [
    ...coreBlockers,
    ...runtimeBlockers(input.codeStatus, POOL_SHARED_RUNTIME_DEPENDENCIES),
  ];
  const poolSellBlockers = [
    ...runtimeBlockers(input.codeStatus, POOL_SHARED_RUNTIME_DEPENDENCIES),
    ...runtimeBlockers(input.codeStatus, POOL_SELL_ONLY_RUNTIME_DEPENDENCIES),
  ];
  if (!input.canonicalPoolVerified) {
    const blocker = input.canonicalPoolBindingAvailable
      ? "Canonical pool binding mismatch"
      : "Canonical pool binding unavailable";
    poolBuyBlockers.push(blocker);
    poolSellBlockers.push(blocker);
  }
  const warnings = [...(input.warnings ?? [])];
  const quoterStatus = input.codeStatus.infrastructure.quoter.status;
  if (quoterStatus !== "verified") {
    warnings.push(`Quoter runtime ${quoterStatus}; the UI uses receipt-bound quote-service evidence instead.`);
  }
  return {
    core: { enabled: coreBlockers.length === 0, blockers: coreBlockers },
    inKind: { enabled: coreBlockers.length === 0, blockers: coreBlockers },
    zap: { enabled: zapBlockers.length === 0, blockers: zapBlockers },
    poolBuy: { enabled: poolBuyBlockers.length === 0, blockers: poolBuyBlockers },
    poolSell: { enabled: poolSellBlockers.length === 0, blockers: poolSellBlockers },
    warnings: [...new Set(warnings)],
  };
}

export function isZapRouteBindingVerified(input: {
  storedRouteHash: Hex;
  computedRouteHash: Hex;
  receiptRouteHash: Hex;
  routesFinalized: boolean;
  setupAuthority: Address;
}): boolean {
  return input.routesFinalized &&
    lower(input.setupAuthority) === ZERO_ADDRESS &&
    lower(input.storedRouteHash) === lower(input.computedRouteHash) &&
    lower(input.storedRouteHash) === lower(input.receiptRouteHash);
}

async function read<T>(
  client: ContractReadClient,
  address: Address,
  abi: readonly unknown[],
  functionName: string,
  args?: readonly unknown[],
): Promise<T> {
  return (await client.readContract({ address, abi, functionName, args })) as T;
}

async function readGenesisClaims(
  client: ProjectReadClient,
  receipt: DeploymentReceipt,
  account: Address,
  state: number,
  userCommittedETH: bigint,
  metfClaimed: boolean,
): Promise<GenesisClaims> {
  const genesis = receipt.contracts.genesisEscrow.address;
  let totalCommittedETH = 0n;
  let refundEthBalance = 0n;
  let refundEthAvailableUnits = 0n;
  let refundEthRemainingUnits = 0n;
  let refundTokenPayouts: [bigint | null, bigint | null, bigint | null, bigint | null, bigint | null] = [0n, 0n, 0n, 0n, 0n];
  let recoveryFeeBalance = 0n;
  let recoveryFeeAvailableUnits = 0n;
  let recoveryFeeRemainingUnits = 0n;

  if (state === 5 || state === 7) {
    totalCommittedETH = await read<bigint>(client, genesis, genesisAbi, "totalCommittedETH");
  }
  if (state === 6) {
    const [trackedEthBalance, remaining, used] = await Promise.all([
      read<bigint>(client, genesis, genesisAbi, "trackedEthBalance"),
      read<bigint>(client, genesis, genesisAbi, "refundRemainingUnits", [0n]),
      read<bigint>(client, genesis, genesisAbi, "refundUnitsUsed", [account, 0n]),
    ]);
    refundEthBalance = trackedEthBalance;
    refundEthRemainingUnits = remaining;
    refundEthAvailableUnits = userCommittedETH > used ? userCommittedETH - used : 0n;
    refundTokenPayouts = await Promise.all(
      receipt.tokens.map(async (_, index) => {
        const assetIndex = BigInt(index + 1);
        try {
          const tokenUsed = await read<bigint>(client, genesis, genesisAbi, "refundUnitsUsed", [account, assetIndex]);
          const available = userCommittedETH > tokenUsed ? userCommittedETH - tokenUsed : 0n;
          if (available === 0n) return 0n;
          const preview = await read<readonly [boolean, bigint, bigint, bigint]>(
            client,
            genesis,
            genesisAbi,
            "previewRefundToken",
            [account, index, available],
          );
          return preview[0] ? preview[3] : null;
        } catch {
          return null;
        }
      }),
    ) as typeof refundTokenPayouts;
  }
  if (state === 7) {
    const [trackedEthBalance, remaining, used] = await Promise.all([
      read<bigint>(client, genesis, genesisAbi, "trackedEthBalance"),
      read<bigint>(client, genesis, genesisAbi, "recoveryFeeRemainingUnits"),
      read<bigint>(client, genesis, genesisAbi, "recoveryFeeUnitsUsed", [account]),
    ]);
    recoveryFeeBalance = trackedEthBalance;
    recoveryFeeRemainingUnits = remaining;
    recoveryFeeAvailableUnits = userCommittedETH > used ? userCommittedETH - used : 0n;
  }

  return calculateGenesisClaims({
    state,
    userCommittedETH,
    totalCommittedETH,
    metfClaimed,
    refundEthBalance,
    refundEthAvailableUnits,
    refundEthRemainingUnits,
    refundTokenPayouts,
    recoveryFeeBalance,
    recoveryFeeAvailableUnits,
    recoveryFeeRemainingUnits,
  });
}

export async function readProjectState(
  client: ProjectReadClient,
  receipt: DeploymentReceipt,
  account: Address,
): Promise<ProjectState> {
  const codeStatus = await readCodeStatus(client, receipt);
  const blockNumber = await client.getBlockNumber();
  const block = await client.getBlock({ blockNumber });

  const optionalRead = async <T>(factory: () => Promise<T>): Promise<T | null> => {
    try {
      return await factory();
    } catch {
      return null;
    }
  };

  const metfStatePromise = codeStatus.project.metf.status === "verified"
    ? optionalRead(async () => {
        const [metfBalance, totalSupply] = await Promise.all([
          read<bigint>(client, receipt.contracts.metf.address, commonAbi, "balanceOf", [account]),
          read<bigint>(client, receipt.contracts.metf.address, commonAbi, "totalSupply"),
        ]);
        return { metfBalance, totalSupply };
      })
    : Promise.resolve(null);
  const vaultStatePromise = codeStatus.project.basketVault.status === "verified"
    ? optionalRead(async () => {
        const [basket, mintPaused, redeemPausedUntil] = await Promise.all([
          read<readonly Address[]>(client, receipt.contracts.basketVault.address, vaultAbi, "basket"),
          read<boolean>(client, receipt.contracts.basketVault.address, vaultAbi, "mintPaused"),
          read<bigint>(client, receipt.contracts.basketVault.address, vaultAbi, "redeemPausedUntil"),
        ]);
        return { basket, mintPaused, redeemPausedUntil };
      })
    : Promise.resolve(null);
  const genesisStatePromise = codeStatus.project.genesisEscrow.status === "verified"
    ? optionalRead(async () => {
        const [
          state,
          windowEnd,
          launchDeadline,
          totalExecutedETH,
          basketBudget,
          trancheNonce,
          userCommittedETH,
          metfClaimed,
        ] = await Promise.all([
          read<number>(client, receipt.contracts.genesisEscrow.address, genesisAbi, "state"),
          read<bigint>(client, receipt.contracts.genesisEscrow.address, genesisAbi, "windowEnd"),
          read<bigint>(client, receipt.contracts.genesisEscrow.address, genesisAbi, "launchDeadline"),
          read<bigint>(client, receipt.contracts.genesisEscrow.address, genesisAbi, "totalExecutedETH"),
          read<bigint>(client, receipt.contracts.genesisEscrow.address, genesisAbi, "basketBudget"),
          read<bigint>(client, receipt.contracts.genesisEscrow.address, genesisAbi, "trancheNonce"),
          read<bigint>(client, receipt.contracts.genesisEscrow.address, genesisAbi, "userCommittedETH", [account]),
          read<boolean>(client, receipt.contracts.genesisEscrow.address, genesisAbi, "metfClaimed", [account]),
        ]);
        if (state < 0 || state >= GENESIS_LABELS.length) throw new Error("Unknown Genesis state");
        return {
          state,
          windowEnd,
          launchDeadline,
          totalExecutedETH,
          basketBudget,
          trancheNonce,
          userCommittedETH,
          metfClaimed,
        };
      })
    : Promise.resolve(null);

  const routeBindingPromise = codeStatus.project.zapRouter.status === "verified"
    ? optionalRead(async () => {
        const [storedRouteHash, computedRouteHash, routesFinalized, setupAuthority] = await Promise.all([
          read<Hex>(client, receipt.contracts.zapRouter.address, zapAbi, "routeHash"),
          read<Hex>(client, receipt.contracts.zapRouter.address, zapAbi, "computeRouteHash"),
          read<boolean>(client, receipt.contracts.zapRouter.address, zapAbi, "routesFinalized"),
          read<Address>(client, receipt.contracts.zapRouter.address, zapAbi, "setupAuthority"),
        ]);
        return { storedRouteHash, computedRouteHash, routesFinalized, setupAuthority };
      })
    : Promise.resolve(null);
  const canonicalPoolPromise = codeStatus.project.feeHook.status === "verified"
    ? optionalRead(() => read<Hex>(client, receipt.contracts.feeHook.address, hookAbi, "canonicalPoolId"))
    : Promise.resolve(null);
  const projectFeesPromise = codeStatus.project.feeCollector.status === "verified"
    ? optionalRead(() => read<bigint>(client, receipt.contracts.feeCollector.address, counterAbi, "totalProjectFeesReceived"))
    : Promise.resolve(null);
  const seedPromise = codeStatus.project.liquiditySeedEscrow.status === "verified"
    ? optionalRead(() => read<bigint>(client, receipt.contracts.liquiditySeedEscrow.address, seedAbi, "prefundedETH"))
    : Promise.resolve(null);
  const lockPromise = codeStatus.project.liquidityLock.status === "verified"
    ? optionalRead(() => read<bigint>(client, receipt.contracts.liquidityLock.address, lockAbi, "lockedTokenId"))
    : Promise.resolve(null);
  const metfToZapPromise = codeStatus.project.zapRouter.status === "verified" &&
      codeStatus.project.metf.status === "verified"
    ? optionalRead(() => read<bigint>(
        client,
        receipt.contracts.metf.address,
        commonAbi,
        "allowance",
        [account, receipt.contracts.zapRouter.address],
      ))
    : Promise.resolve(null);
  const metfToPermit2Promise = codeStatus.infrastructure.permit2.status === "verified" &&
      codeStatus.project.metf.status === "verified"
    ? optionalRead(() => read<bigint>(
        client,
        receipt.contracts.metf.address,
        commonAbi,
        "allowance",
        [account, receipt.infrastructure.permit2.address],
      ))
    : Promise.resolve(null);
  const permit2AllowancePromise = codeStatus.infrastructure.permit2.status === "verified" &&
      codeStatus.project.metf.status === "verified"
    ? optionalRead(() => read<readonly [bigint, number, number]>(
        client,
        receipt.infrastructure.permit2.address,
        permit2Abi,
        "allowance",
        [account, receipt.contracts.metf.address, receipt.infrastructure.universalRouter.address],
      ))
    : Promise.resolve(null);

  const [
    metfState,
    vaultState,
    genesisState,
    routeBinding,
    canonicalPoolId,
    totalProjectFeesReceived,
    prefundedSeedETH,
    lockedTokenId,
    metfToZap,
    metfToPermit2,
    permit2Allowance,
  ] = await Promise.all([
    metfStatePromise,
    vaultStatePromise,
    genesisStatePromise,
    routeBindingPromise,
    canonicalPoolPromise,
    projectFeesPromise,
    seedPromise,
    lockPromise,
    metfToZapPromise,
    metfToPermit2Promise,
    permit2AllowancePromise,
  ]);

  const routeHashVerified = routeBinding !== null && isZapRouteBindingVerified({
    ...routeBinding,
    receiptRouteHash: receipt.routeHash,
  });
  const canonicalPoolVerified = canonicalPoolId !== null &&
    lower(canonicalPoolId) === lower(receipt.canonicalPoolKey.poolId);
  const warnings: string[] = [];
  if (codeStatus.project.zapRouter.status === "verified" && routeBinding === null) {
    warnings.push("Zap route binding read unavailable");
  }
  if (codeStatus.project.feeHook.status === "verified" && canonicalPoolId === null) {
    warnings.push("Canonical pool binding read unavailable");
  }
  if (codeStatus.project.feeCollector.status === "verified" && totalProjectFeesReceived === null) {
    warnings.push("FeeCollector telemetry unavailable");
  }
  if (codeStatus.project.liquiditySeedEscrow.status === "verified" && prefundedSeedETH === null) {
    warnings.push("LiquiditySeedEscrow telemetry unavailable");
  }
  if (codeStatus.project.liquidityLock.status === "verified" && lockedTokenId === null) {
    warnings.push("LiquidityLock telemetry unavailable");
  }
  if (codeStatus.project.zapRouter.status === "verified" && codeStatus.project.metf.status === "verified" && metfToZap === null) {
    warnings.push("Zap allowance telemetry unavailable; an exact approval will be requested if selected");
  }
  if (codeStatus.infrastructure.permit2.status === "verified" && codeStatus.project.metf.status === "verified" && (metfToPermit2 === null || permit2Allowance === null)) {
    warnings.push("Permit2 allowance telemetry unavailable; exact approvals will be requested if selected");
  }

  const basketMatchesReceipt = vaultState !== null &&
    vaultState.basket.length === 5 &&
    vaultState.basket.every((token, index) => lower(token) === lower(receipt.tokens[index].address));
  const basketTelemetry = basketMatchesReceipt
    ? await optionalRead(() => Promise.all(receipt.tokens.map(async (token) => {
        const [quarantined, deferredUnits, balanceStatus] = await Promise.all([
          read<boolean>(client, receipt.contracts.basketVault.address, vaultAbi, "quarantined", [token.address]),
          read<bigint>(client, receipt.contracts.basketVault.address, vaultAbi, "deferredUnits", [account, token.address]),
          read<readonly [boolean, bigint, bigint, bigint]>(
            client,
            receipt.contracts.basketVault.address,
            vaultAbi,
            "balanceStatus",
            [token.address],
          ),
        ]);
        const [balanceQueryable, freeBalance, accountedBalance, totalDeferredUnits] = balanceStatus;
        const effectiveSupply = metfState ? metfState.totalSupply + totalDeferredUnits : null;
        return {
          ...token,
          freeBalance,
          accountedBalance,
          balanceQueryable,
          amountPerMetf: effectiveSupply === null || effectiveSupply === 0n
            ? null
            : (freeBalance * 10n ** 18n) / effectiveSupply,
          deferredUnits,
          totalDeferredUnits,
          quarantined,
        };
      })))
    : null;
  if (basketMatchesReceipt && basketTelemetry === null) warnings.push("BasketVault token telemetry unavailable");

  const basketState: ProjectState["basket"] = basketTelemetry ?? receipt.tokens.map((token) => ({
    ...token,
    freeBalance: null,
    accountedBalance: null,
    balanceQueryable: null,
    amountPerMetf: null,
    deferredUnits: null,
    totalDeferredUnits: null,
    quarantined: null,
  }));

  const claims = genesisState
    ? await optionalRead(() => readGenesisClaims(
        client,
        receipt,
        account,
        genesisState.state,
        genesisState.userCommittedETH,
        genesisState.metfClaimed,
      ))
    : null;
  if (genesisState && claims === null) warnings.push("Genesis claim telemetry unavailable");

  const coreStateBlockers: string[] = [];
  if (codeStatus.project.basketVault.status === "verified" && vaultState === null) {
    coreStateBlockers.push("BasketVault state unavailable");
  } else if (vaultState && !basketMatchesReceipt) {
    coreStateBlockers.push("BasketVault basket binding mismatch");
  }
  if (codeStatus.project.genesisEscrow.status === "verified" && genesisState === null) {
    coreStateBlockers.push("Genesis state unavailable");
  }

  let capabilities = deriveProjectCapabilities({
    codeStatus,
    routeHashVerified,
    routeBindingAvailable: routeBinding !== null,
    canonicalPoolVerified,
    canonicalPoolBindingAvailable: canonicalPoolId !== null,
    coreStateBlockers,
    warnings,
  });

  if (!capabilities.core.enabled && capabilities.poolSell.enabled) {
    warnings.push("Genesis/core verification degraded; verified pool sell remains available in exit-only mode");
    capabilities = deriveProjectCapabilities({
      codeStatus,
      routeHashVerified,
      routeBindingAvailable: routeBinding !== null,
      canonicalPoolVerified,
      canonicalPoolBindingAvailable: canonicalPoolId !== null,
      coreStateBlockers,
      warnings,
    });
  }

  const stateDeadline = genesisState?.state === 1
    ? genesisState.windowEnd
    : genesisState && genesisState.state >= 2 && genesisState.state <= 4
      ? genesisState.launchDeadline
      : null;
  return {
    codeStatus,
    capabilities,
    blockNumber,
    blockTimestamp: block.timestamp,
    metfBalance: metfState?.metfBalance ?? null,
    totalSupply: metfState?.totalSupply ?? null,
    mintPaused: vaultState?.mintPaused ?? null,
    redeemPausedUntil: vaultState?.redeemPausedUntil ?? null,
    redeemPaused: vaultState ? block.timestamp < vaultState.redeemPausedUntil : null,
    routeHashVerified,
    routeBinding: routeBinding ?? {
      storedRouteHash: null,
      computedRouteHash: null,
      routesFinalized: null,
      setupAuthority: null,
    },
    canonicalPoolVerified,
    basket: basketState,
    genesis: {
      state: genesisState?.state ?? null,
      trustworthy: genesisState !== null,
      label: genesisState ? GENESIS_LABELS[genesisState.state] : "Unavailable",
      windowEnd: genesisState?.windowEnd ?? null,
      launchDeadline: genesisState?.launchDeadline ?? null,
      remainingSeconds: stateDeadline === null ? null : stateDeadline > block.timestamp ? stateDeadline - block.timestamp : 0n,
      totalExecutedETH: genesisState?.totalExecutedETH ?? null,
      basketBudget: genesisState?.basketBudget ?? null,
      trancheNonce: genesisState?.trancheNonce ?? null,
      userCommittedETH: genesisState?.userCommittedETH ?? null,
      metfClaimed: genesisState?.metfClaimed ?? null,
      claims: claims ?? undefined,
    },
    totalProjectFeesReceived,
    prefundedSeedETH,
    lockedTokenId,
    approvals: {
      metfToZap: metfToZap ?? 0n,
      metfToPermit2: metfToPermit2 ?? 0n,
      permit2ToUniversalRouter: permit2Allowance?.[0] ?? 0n,
      permit2Expiration: permit2Allowance?.[1] ?? 0,
    },
  };
}

export async function readRedeemPreview(
  client: RedeemPreviewClient,
  receipt: DeploymentReceipt,
  shares: bigint,
  account: Address,
  nowMs = Date.now(),
) {
  const blockNumber = await client.getBlockNumber();
  const amounts = await read<readonly [bigint, bigint, bigint, bigint, bigint]>(
    client,
    receipt.contracts.basketVault.address,
    vaultAbi,
    "previewRedeem",
    [shares],
  );
  const minimumAmounts = [
    (amounts[0] * 97n) / 100n,
    (amounts[1] * 97n) / 100n,
    (amounts[2] * 97n) / 100n,
    (amounts[3] * 97n) / 100n,
    (amounts[4] * 97n) / 100n,
  ] as const;
  const [estimatedGas, gasPrice] = await Promise.all([
    client.estimateContractGas({
      account,
      address: receipt.contracts.basketVault.address,
      abi: vaultAbi,
      functionName: "redeem",
      args: [shares, minimumAmounts, account, account],
    }),
    client.getGasPrice(),
  ]);
  return {
    shares,
    amounts,
    minimumAmounts,
    quotedAtMs: nowMs,
    blockNumber,
    gasCost: estimatedGas * gasPrice,
  } as const;
}

export async function readDeferredClaimPreview(
  client: DeferredClaimPreviewClient,
  receipt: DeploymentReceipt,
  account: Address,
  token: Address,
  units: bigint,
) {
  const [queryable, quotedUnits, effectiveSupply, payout] = await read<
    readonly [boolean, bigint, bigint, bigint]
  >(
    client,
    receipt.contracts.basketVault.address,
    vaultAbi,
    "previewClaim",
    [account, token, units],
  );
  return { queryable, quotedUnits, effectiveSupply, payout } as const;
}
