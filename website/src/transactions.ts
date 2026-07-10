import { encodeAbiParameters, encodeFunctionData, maxUint256, type Address, type Hex } from "viem";

import type { DeploymentReceipt } from "./config";
import type { ProjectCapabilities } from "./contracts";
import type { SelectedQuote, TradeAction } from "./quotes";

export interface TransactionPlan {
  label: string;
  kind: "approval" | "execution";
  account: Address;
  chainId: number;
  to: Address;
  data: Hex;
  value: bigint;
}

export interface ApprovalSnapshot {
  metfToZap: bigint;
  metfToPermit2: bigint;
  permit2ToUniversalRouter: bigint;
  permit2Expiration: number;
}

const MAX_UINT128 = 2n ** 128n - 1n;
const MAX_UINT160 = 2n ** 160n - 1n;
const MAX_UINT48 = 2 ** 48 - 1;

const zapAbi = [
  {
    type: "function",
    name: "zapIn",
    stateMutability: "payable",
    inputs: [
      { name: "ethSplits", type: "uint256[5]" },
      { name: "minTokenOut", type: "uint256[5]" },
      { name: "minShares", type: "uint256" },
      { name: "receiver", type: "address" },
    ],
    outputs: [{ name: "shares", type: "uint256" }],
  },
  {
    type: "function",
    name: "zapOut",
    stateMutability: "nonpayable",
    inputs: [
      { name: "shares", type: "uint256" },
      { name: "minEthPerLeg", type: "uint256[5]" },
      { name: "minTotalEth", type: "uint256" },
      { name: "receiver", type: "address" },
    ],
    outputs: [{ name: "ethOut", type: "uint256" }],
  },
] as const;

const vaultAbi = [
  {
    type: "function",
    name: "redeem",
    stateMutability: "nonpayable",
    inputs: [
      { name: "shares", type: "uint256" },
      { name: "minAmounts", type: "uint256[5]" },
      { name: "assetReceiver", type: "address" },
      { name: "claimOwner", type: "address" },
    ],
    outputs: [
      { name: "paid", type: "uint256[5]" },
      { name: "deferredUnitsAdded", type: "uint256[5]" },
    ],
  },
  {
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
  },
] as const;

const erc20Abi = [
  {
    type: "function",
    name: "approve",
    stateMutability: "nonpayable",
    inputs: [{ name: "spender", type: "address" }, { name: "amount", type: "uint256" }],
    outputs: [{ type: "bool" }],
  },
] as const;

const permit2Abi = [
  {
    type: "function",
    name: "approve",
    stateMutability: "nonpayable",
    inputs: [
      { name: "token", type: "address" },
      { name: "spender", type: "address" },
      { name: "amount", type: "uint160" },
      { name: "expiration", type: "uint48" },
    ],
    outputs: [],
  },
] as const;

const universalRouterAbi = [
  {
    type: "function",
    name: "execute",
    stateMutability: "payable",
    inputs: [
      { name: "commands", type: "bytes" },
      { name: "inputs", type: "bytes[]" },
      { name: "deadline", type: "uint256" },
    ],
    outputs: [],
  },
] as const;

const exactInputSingleAbi = [
  {
    type: "tuple",
    components: [
      {
        name: "poolKey",
        type: "tuple",
        components: [
          { name: "currency0", type: "address" },
          { name: "currency1", type: "address" },
          { name: "fee", type: "uint24" },
          { name: "tickSpacing", type: "int24" },
          { name: "hooks", type: "address" },
        ],
      },
      { name: "zeroForOne", type: "bool" },
      { name: "amountIn", type: "uint128" },
      { name: "amountOutMinimum", type: "uint128" },
      { name: "minHopPriceX36", type: "uint256" },
      { name: "hookData", type: "bytes" },
    ],
  },
] as const;

function planBase(input: { label: string; kind: TransactionPlan["kind"]; account: Address; receipt: DeploymentReceipt; to: Address; data: Hex; value?: bigint }): TransactionPlan {
  return {
    label: input.label,
    kind: input.kind,
    account: input.account,
    chainId: input.receipt.chainId,
    to: input.to,
    data: input.data,
    value: input.value ?? 0n,
  };
}

function encodeCanonicalPoolSwap(
  receipt: DeploymentReceipt,
  action: Exclude<TradeAction, "redeemInKind">,
  amountIn: bigint,
  amountOutMinimum: bigint,
  quotedAtMs: number,
): Hex {
  if (amountIn === 0n || amountIn > MAX_UINT128 || amountOutMinimum > MAX_UINT128) {
    throw new Error("Canonical pool amount is outside uint128 bounds");
  }
  const inputCurrency = action === "buy" ? receipt.canonicalPoolKey.currency0 : receipt.canonicalPoolKey.currency1;
  const outputCurrency = action === "buy" ? receipt.canonicalPoolKey.currency1 : receipt.canonicalPoolKey.currency0;
  const swap = encodeAbiParameters(exactInputSingleAbi, [{
    poolKey: {
      currency0: receipt.canonicalPoolKey.currency0,
      currency1: receipt.canonicalPoolKey.currency1,
      fee: receipt.canonicalPoolKey.fee,
      tickSpacing: receipt.canonicalPoolKey.tickSpacing,
      hooks: receipt.canonicalPoolKey.hooks,
    },
    zeroForOne: action === "buy",
    amountIn,
    amountOutMinimum,
    minHopPriceX36: 0n,
    hookData: "0x",
  }]);
  const settleAll = encodeAbiParameters(
    [{ type: "address" }, { type: "uint256" }],
    [inputCurrency, maxUint256],
  );
  const takeAll = encodeAbiParameters(
    [{ type: "address" }, { type: "uint256" }],
    [outputCurrency, amountOutMinimum],
  );
  const v4Plan = encodeAbiParameters(
    [{ type: "bytes" }, { type: "bytes[]" }],
    ["0x060c0f", [swap, settleAll, takeAll]],
  );
  const deadline = BigInt(Math.floor(quotedAtMs / 1_000) + 120);
  return encodeFunctionData({
    abi: universalRouterAbi,
    functionName: "execute",
    args: ["0x10", [v4Plan], deadline],
  });
}

export function buildTransactionPlan(input: {
  action: TradeAction;
  account: Address;
  receipt: DeploymentReceipt;
  quote: SelectedQuote;
}): TransactionPlan {
  const { action, account, receipt, quote } = input;
  const execution = quote.execution;

  if (execution.kind === "pool") {
    if (action === "redeemInKind") throw new Error("In-kind redeem cannot use the pool route");
    if (execution.amountOutMinimum !== quote.minimumOutput) throw new Error("Pool minimum does not match quote disclosure");
    if ((action === "buy" && execution.value !== execution.amountIn) || (action === "sellToETH" && execution.value !== 0n)) {
      throw new Error("Pool value does not match the action input");
    }
    return planBase({
      label: "Swap through canonical v4 pool",
      kind: "execution",
      account,
      receipt,
      to: receipt.infrastructure.universalRouter.address,
      value: execution.value,
      data: encodeCanonicalPoolSwap(receipt, action, execution.amountIn, execution.amountOutMinimum, quote.quotedAtMs),
    });
  }

  if (execution.kind === "zapIn") {
    if (action !== "buy") throw new Error("Zap-in is only valid for buy");
    const fee = (execution.value * 100n) / 10_000n;
    const splitTotal = execution.ethSplits.reduce((sum, amount) => sum + amount, 0n);
    if (splitTotal !== execution.value - fee) throw new Error("Zap ETH splits must total exactly 99 percent after fee rounding");
    if (execution.minShares !== quote.minimumOutput) throw new Error("Zap-in minimum does not match quote disclosure");
    return planBase({
      label: "Buy through five-leg Zap",
      kind: "execution",
      account,
      receipt,
      to: receipt.contracts.zapRouter.address,
      value: execution.value,
      data: encodeFunctionData({
        abi: zapAbi,
        functionName: "zapIn",
        args: [execution.ethSplits, execution.minTokenOut, execution.minShares, account],
      }),
    });
  }

  if (execution.kind === "zapOut") {
    if (action !== "sellToETH") throw new Error("Zap-out is only valid for sell to ETH");
    if (execution.minTotalEth !== quote.minimumOutput) throw new Error("Zap-out minimum does not match quote disclosure");
    return planBase({
      label: "Sell through five-leg Zap",
      kind: "execution",
      account,
      receipt,
      to: receipt.contracts.zapRouter.address,
      data: encodeFunctionData({
        abi: zapAbi,
        functionName: "zapOut",
        args: [execution.shares, execution.minEthPerLeg, execution.minTotalEth, account],
      }),
    });
  }

  if (action !== "redeemInKind") throw new Error("In-kind execution is only valid for redeem in kind");
  if (execution.shares === 0n) throw new Error("Redeem shares must be positive");
  return planBase({
    label: "Redeem five constituents in kind",
    kind: "execution",
    account,
    receipt,
    to: receipt.contracts.basketVault.address,
    data: encodeFunctionData({
      abi: vaultAbi,
      functionName: "redeem",
      args: [execution.shares, execution.minimumAmounts, account, account],
    }),
  });
}

function erc20ApprovalPlan(input: {
  label: string;
  account: Address;
  receipt: DeploymentReceipt;
  spender: Address;
  amount: bigint;
}): TransactionPlan {
  return planBase({
    label: input.label,
    kind: "approval",
    account: input.account,
    receipt: input.receipt,
    to: input.receipt.contracts.metf.address,
    data: encodeFunctionData({ abi: erc20Abi, functionName: "approve", args: [input.spender, input.amount] }),
  });
}

export function buildDeferredClaimPlan(input: {
  account: Address;
  receipt: DeploymentReceipt;
  token: Address;
  availableUnits: bigint;
  units: bigint;
  minNetAmount: bigint;
}): TransactionPlan {
  const token = input.receipt.tokens.find(
    (candidate) => candidate.address.toLowerCase() === input.token.toLowerCase(),
  );
  if (!token) throw new Error("Deferred claim token is outside the immutable basket");
  if (input.units <= 0n || input.units > input.availableUnits) {
    throw new Error("Claim units exceed the available deferred units");
  }
  if (input.minNetAmount <= 0n) throw new Error("Deferred claim minimum payout must be positive");
  return planBase({
    label: `Claim ${token.symbol} deferred units`,
    kind: "execution",
    account: input.account,
    receipt: input.receipt,
    to: input.receipt.contracts.basketVault.address,
    data: encodeFunctionData({
      abi: vaultAbi,
      functionName: "claim",
      args: [token.address, input.units, input.account, input.minNetAmount],
    }),
  });
}

export function buildTransactionSequence(input: {
  action: TradeAction;
  account: Address;
  receipt: DeploymentReceipt;
  quote: SelectedQuote;
  approvals: ApprovalSnapshot;
  capabilities: ProjectCapabilities;
  nowSeconds: number;
}): readonly TransactionPlan[] {
  const requiredCapability = input.quote.execution.kind === "pool"
    ? input.action === "buy"
      ? input.capabilities.poolBuy
      : input.capabilities.poolSell
    : input.quote.execution.kind === "redeemInKind"
      ? input.capabilities.inKind
      : input.capabilities.zap;
  if (!requiredCapability.enabled) {
    throw new Error(requiredCapability.blockers[0] ?? "Selected route capability is unavailable");
  }
  const execution = buildTransactionPlan(input);
  const quoteExecution = input.quote.execution;
  if (input.action !== "sellToETH") return [execution];

  if (quoteExecution.kind === "zapOut") {
    if (input.approvals.metfToZap >= quoteExecution.shares) return [execution];
    return [
      erc20ApprovalPlan({
        label: "Approve mETF for ZapRouter",
        account: input.account,
        receipt: input.receipt,
        spender: input.receipt.contracts.zapRouter.address,
        amount: quoteExecution.shares,
      }),
      execution,
    ];
  }

  if (quoteExecution.kind !== "pool") return [execution];
  if (quoteExecution.amountIn > MAX_UINT160) throw new Error("Permit2 amount exceeds uint160");
  const plans: TransactionPlan[] = [];
  if (input.approvals.metfToPermit2 < quoteExecution.amountIn) {
    plans.push(erc20ApprovalPlan({
      label: "Approve mETF for Permit2",
      account: input.account,
      receipt: input.receipt,
      spender: input.receipt.infrastructure.permit2.address,
      amount: quoteExecution.amountIn,
    }));
  }
  const minimumExpiration = input.nowSeconds + 120;
  if (
    input.approvals.permit2ToUniversalRouter < quoteExecution.amountIn ||
    input.approvals.permit2Expiration < minimumExpiration
  ) {
    const expiration = Math.min(input.nowSeconds + 600, MAX_UINT48);
    plans.push(planBase({
      label: "Approve Universal Router in Permit2",
      kind: "approval",
      account: input.account,
      receipt: input.receipt,
      to: input.receipt.infrastructure.permit2.address,
      data: encodeFunctionData({
        abi: permit2Abi,
        functionName: "approve",
        args: [input.receipt.contracts.metf.address, input.receipt.infrastructure.universalRouter.address, quoteExecution.amountIn, expiration],
      }),
    }));
  }
  plans.push(execution);
  return plans;
}
