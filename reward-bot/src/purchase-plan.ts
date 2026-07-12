import {
  encodeAbiParameters,
  encodeFunctionData,
  getAddress,
  keccak256,
  stringToHex,
  zeroAddress,
  type Hex,
} from "viem";

import type {Address, Hex32} from "./types.ts";
import {ROBINHOOD_MAINNET_CHAIN_ID, ROUTE_COUNT, type RewardRoute, type RouteConfig, type V4Route} from "./route-config.ts";
import type {RouteAdmission, RouteQuoteBundle, V3RouteAdmission, V4RouteAdmission} from "./route-guard.ts";

const BPS = 10_000n;
const UINT128_MAX = (1n << 128n) - 1n;
const UINT256_MAX = (1n << 256n) - 1n;
const V4_SWAP_COMMAND: Hex = "0x10";
const V4_ACTIONS: Hex = "0x060c0f";

const ERC20_APPROVE_ABI = [{
  type: "function",
  name: "approve",
  stateMutability: "nonpayable",
  inputs: [{name: "spender", type: "address"}, {name: "amount", type: "uint256"}],
  outputs: [{name: "", type: "bool"}],
}] as const;

const WETH_WITHDRAW_ABI = [{
  type: "function",
  name: "withdraw",
  stateMutability: "nonpayable",
  inputs: [{name: "wad", type: "uint256"}],
  outputs: [],
}] as const;

const V2_SWAP_ABI = [{
  type: "function",
  name: "swapExactTokensForTokens",
  stateMutability: "nonpayable",
  inputs: [
    {name: "amountIn", type: "uint256"},
    {name: "amountOutMin", type: "uint256"},
    {name: "path", type: "address[]"},
    {name: "to", type: "address"},
    {name: "deadline", type: "uint256"},
  ],
  outputs: [{name: "amounts", type: "uint256[]"}],
}] as const;

const V3_SWAP_ABI = [{
  type: "function",
  name: "exactInputSingle",
  stateMutability: "payable",
  inputs: [{
    name: "params",
    type: "tuple",
    components: [
      {name: "tokenIn", type: "address"},
      {name: "tokenOut", type: "address"},
      {name: "fee", type: "uint24"},
      {name: "recipient", type: "address"},
      {name: "amountIn", type: "uint256"},
      {name: "amountOutMinimum", type: "uint256"},
      {name: "sqrtPriceLimitX96", type: "uint160"},
    ],
  }],
  outputs: [{name: "amountOut", type: "uint256"}],
}] as const;

const V3_MULTICALL_ABI = [{
  type: "function",
  name: "multicall",
  stateMutability: "payable",
  inputs: [{name: "deadline", type: "uint256"}, {name: "data", type: "bytes[]"}],
  outputs: [{name: "results", type: "bytes[]"}],
}] as const;

const UNIVERSAL_ROUTER_ABI = [{
  type: "function",
  name: "execute",
  stateMutability: "payable",
  inputs: [
    {name: "commands", type: "bytes"},
    {name: "inputs", type: "bytes[]"},
    {name: "deadline", type: "uint256"},
  ],
  outputs: [],
}] as const;

export type PurchaseRequestKind =
  | "reset-weth-allowance"
  | "approve-weth-exact"
  | "v2-swap-exact-tokens-for-tokens"
  | "v3-exact-input-single"
  | "unwrap-weth"
  | "v4-exact-input-single";

export interface UnsignedPurchaseRequest {
  readonly schema: "thememes.direct-reward-purchase-request.v1";
  readonly sequence: number;
  readonly nonce: bigint;
  readonly kind: PurchaseRequestKind;
  readonly slot: number;
  readonly venue: "v2" | "v3" | "v4";
  readonly token: Address;
  readonly amountIn: bigint;
  readonly amountOutMinimum: bigint;
  readonly allowanceAmount: bigint | null;
  readonly from: Address;
  readonly to: Address;
  readonly value: bigint;
  readonly data: Hex;
  readonly quoteBlockNumber: bigint;
  readonly quoteBlockHash: Hex32;
  readonly deadline: bigint;
  readonly requestHash: Hex32;
}

export interface PurchasePlan {
  readonly schema: "thememes.direct-reward-purchase-plan.v1";
  readonly chainId: typeof ROBINHOOD_MAINNET_CHAIN_ID;
  readonly operator: Address;
  readonly cycleWeth: bigint;
  readonly perLegInput: bigint;
  readonly unallocatedWeth: bigint;
  readonly quoteBlockNumber: bigint;
  readonly quoteBlockHash: Hex32;
  readonly validThroughBlock: bigint;
  readonly deadline: bigint;
  readonly requests: readonly UnsignedPurchaseRequest[];
  readonly planHash: Hex32;
}

interface DraftRequest {
  readonly kind: PurchaseRequestKind;
  readonly slot: number;
  readonly venue: "v2" | "v3" | "v4";
  readonly token: Address;
  readonly amountIn: bigint;
  readonly amountOutMinimum: bigint;
  readonly allowanceAmount: bigint | null;
  readonly to: Address;
  readonly value: bigint;
  readonly data: Hex;
}

function sameAddress(a: Address, b: Address): boolean {
  return a.toLowerCase() === b.toLowerCase();
}

function sameHash(a: Hex32, b: Hex32): boolean {
  return a.toLowerCase() === b.toLowerCase();
}

function expectedMinimum(expectedAmountOut: bigint, slippageBps: number): bigint {
  return expectedAmountOut * (BPS - BigInt(slippageBps)) / BPS;
}

function assertAdmission(config: RouteConfig, route: RewardRoute, admission: RouteAdmission, amountIn: bigint): void {
  if (
    admission.slot !== route.slot
    || admission.venue !== route.venue
    || !sameAddress(admission.token, route.token)
    || admission.amountIn !== amountIn
  ) {
    throw new Error(`route admission ${route.slot} does not match its configured route`);
  }
  if (
    admission.expectedAmountOut <= 0n
    || admission.amountOutMinimum <= 0n
    || admission.amountOutMinimum !== expectedMinimum(admission.expectedAmountOut, config.policy.maximumSlippageBps)
  ) {
    throw new Error(`route admission ${route.slot} has an invalid minimum output`);
  }
  if (admission.impactBps < 0 || admission.impactBps > config.policy.maximumPriceImpactBps) {
    throw new Error(`route admission ${route.slot} exceeds the impact cap`);
  }
  if (
    admission.reverseAmountOut <= 0n
    || admission.roundTripLossBps < 0
    || admission.roundTripLossBps > admission.maximumRoundTripLossBps
  ) {
    throw new Error(`route admission ${route.slot} failed the reverse-route gate`);
  }
  if (route.venue === "v2") {
    if (admission.venue !== "v2" || !sameAddress(admission.pool, route.pool)) {
      throw new Error(`route admission ${route.slot} has the wrong v2 pair`);
    }
    return;
  }
  if (route.venue === "v3") {
    if (admission.venue !== "v3" || !sameAddress(admission.pool, route.pool)) {
      throw new Error(`route admission ${route.slot} has the wrong v3 pool`);
    }
    if (admission.sqrtPriceLimitX96 <= 0n || admission.sqrtPriceLimitX96 === admission.sqrtPriceX96) {
      throw new Error(`route admission ${route.slot} has no effective v3 sqrt-price limit`);
    }
    if (
      route.maximumReferenceDeviationBps !== null
      && (admission.referenceDeviationBps === null
        || admission.referenceDeviationBps > route.maximumReferenceDeviationBps)
    ) {
      throw new Error(`route admission ${route.slot} failed its reference-pool gate`);
    }
    return;
  }
  if (admission.venue !== "v4" || !sameHash(admission.poolId, route.poolId)) {
    throw new Error(`route admission ${route.slot} has the wrong v4 PoolKey`);
  }
}

function approveData(spender: Address, amount: bigint): Hex {
  return encodeFunctionData({abi: ERC20_APPROVE_ABI, functionName: "approve", args: [spender, amount]});
}

function v2SwapData(
  config: RouteConfig,
  route: RewardRoute & {readonly venue: "v2"},
  admission: RouteAdmission & {readonly venue: "v2"},
  operator: Address,
  deadline: bigint,
): Hex {
  return encodeFunctionData({
    abi: V2_SWAP_ABI,
    functionName: "swapExactTokensForTokens",
    args: [admission.amountIn, admission.amountOutMinimum, [config.fundingToken, route.token], operator, deadline],
  });
}

function v3SwapData(
  config: RouteConfig,
  route: RewardRoute & {readonly venue: "v3"},
  admission: V3RouteAdmission,
  operator: Address,
  deadline: bigint,
): Hex {
  const exactInputSingle = encodeFunctionData({
    abi: V3_SWAP_ABI,
    functionName: "exactInputSingle",
    args: [{
      tokenIn: config.fundingToken,
      tokenOut: route.token,
      fee: route.fee,
      recipient: operator,
      amountIn: admission.amountIn,
      amountOutMinimum: admission.amountOutMinimum,
      sqrtPriceLimitX96: admission.sqrtPriceLimitX96,
    }],
  });
  return encodeFunctionData({
    abi: V3_MULTICALL_ABI,
    functionName: "multicall",
    args: [deadline, [exactInputSingle]],
  });
}

function v4SwapData(route: V4Route, admission: V4RouteAdmission, deadline: bigint): Hex {
  if (admission.amountIn > UINT128_MAX || admission.amountOutMinimum > UINT128_MAX) {
    throw new Error(`route admission ${route.slot} exceeds v4 uint128 bounds`);
  }
  const poolKey = {
    currency0: route.currency0,
    currency1: route.currency1,
    fee: route.fee,
    tickSpacing: route.tickSpacing,
    hooks: route.hooks,
  };
  const minHopPriceX36 = admission.amountOutMinimum * 10n ** 36n / admission.amountIn;
  const swapParams = encodeAbiParameters(
    [{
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
    }],
    [{poolKey, zeroForOne: true, amountIn: admission.amountIn, amountOutMinimum: admission.amountOutMinimum, minHopPriceX36, hookData: "0x"}],
  );
  const settleAll = encodeAbiParameters(
    [{type: "address"}, {type: "uint256"}],
    [zeroAddress, admission.amountIn],
  );
  const takeAll = encodeAbiParameters(
    [{type: "address"}, {type: "uint256"}],
    [route.token, admission.amountOutMinimum],
  );
  const v4Input = encodeAbiParameters(
    [{type: "bytes"}, {type: "bytes[]"}],
    [V4_ACTIONS, [swapParams, settleAll, takeAll]],
  );
  return encodeFunctionData({
    abi: UNIVERSAL_ROUTER_ABI,
    functionName: "execute",
    args: [V4_SWAP_COMMAND, [v4Input], deadline],
  });
}

function draftRequests(
  config: RouteConfig,
  operator: Address,
  deadline: bigint,
  quotes: RouteQuoteBundle,
): DraftRequest[] {
  const requests: DraftRequest[] = [];
  for (let slot = 0; slot < ROUTE_COUNT; slot += 1) {
    const route = config.routes[slot]!;
    const admission = quotes.admissions[slot]!;
    if (route.venue === "v2" || route.venue === "v3") {
      const router = route.venue === "v2"
        ? config.pinnedInfrastructure.v2Router.address
        : config.pinnedInfrastructure.v3Router.address;
      const common = {
        slot,
        venue: route.venue,
        token: route.token,
        amountIn: admission.amountIn,
        amountOutMinimum: admission.amountOutMinimum,
      } as const;
      requests.push({
        ...common,
        kind: "reset-weth-allowance",
        allowanceAmount: 0n,
        to: config.fundingToken,
        value: 0n,
        data: approveData(router, 0n),
      });
      requests.push({
        ...common,
        kind: "approve-weth-exact",
        allowanceAmount: admission.amountIn,
        to: config.fundingToken,
        value: 0n,
        data: approveData(router, admission.amountIn),
      });
      if (route.venue === "v2") {
        if (admission.venue !== "v2") throw new Error(`route admission ${slot} venue changed during planning`);
        requests.push({
          ...common,
          kind: "v2-swap-exact-tokens-for-tokens",
          allowanceAmount: null,
          to: router,
          value: 0n,
          data: v2SwapData(config, route, admission, operator, deadline),
        });
      } else {
        if (admission.venue !== "v3") throw new Error(`route admission ${slot} venue changed during planning`);
        requests.push({
          ...common,
          kind: "v3-exact-input-single",
          allowanceAmount: null,
          to: router,
          value: 0n,
          data: v3SwapData(config, route, admission, operator, deadline),
        });
      }
      requests.push({
        ...common,
        kind: "reset-weth-allowance",
        allowanceAmount: 0n,
        to: config.fundingToken,
        value: 0n,
        data: approveData(router, 0n),
      });
      continue;
    }

    if (admission.venue !== "v4") throw new Error(`route admission ${slot} venue changed during planning`);
    requests.push({
      kind: "unwrap-weth",
      slot,
      venue: route.venue,
      token: route.token,
      amountIn: admission.amountIn,
      amountOutMinimum: admission.amountOutMinimum,
      allowanceAmount: null,
      to: config.fundingToken,
      value: 0n,
      data: encodeFunctionData({abi: WETH_WITHDRAW_ABI, functionName: "withdraw", args: [admission.amountIn]}),
    });
    requests.push({
      kind: "v4-exact-input-single",
      slot,
      venue: route.venue,
      token: route.token,
      amountIn: admission.amountIn,
      amountOutMinimum: admission.amountOutMinimum,
      allowanceAmount: null,
      to: config.pinnedInfrastructure.v4UniversalRouter.address,
      value: admission.amountIn,
      data: v4SwapData(route, admission, deadline),
    });
  }
  return requests;
}

function requestHash(
  request: Omit<UnsignedPurchaseRequest, "requestHash">,
): Hex32 {
  return keccak256(encodeAbiParameters(
    [
      {type: "bytes32"},
      {type: "uint256"},
      {type: "uint256"},
      {type: "uint8"},
      {type: "address"},
      {type: "address"},
      {type: "address"},
      {type: "uint256"},
      {type: "uint256"},
      {type: "uint256"},
      {type: "bytes32"},
      {type: "bytes32"},
    ],
    [
      keccak256(stringToHex(request.kind)),
      BigInt(request.sequence),
      request.nonce,
      request.slot,
      request.token,
      request.from,
      request.to,
      request.value,
      request.amountIn,
      request.amountOutMinimum,
      request.quoteBlockHash,
      keccak256(request.data),
    ],
  )) as Hex32;
}

export function buildPurchasePlan(input: {
  readonly config: RouteConfig;
  readonly operator: Address;
  readonly cycleWeth: bigint;
  readonly baseNonce: bigint;
  readonly currentHeadBlock: bigint;
  readonly currentTimestamp: bigint;
  readonly quotes: RouteQuoteBundle;
}): PurchasePlan {
  const {config, quotes} = input;
  const operator = getAddress(input.operator) as Address;
  if (operator === zeroAddress) throw new Error("operator cannot be zero");
  if (config.chainId !== ROBINHOOD_MAINNET_CHAIN_ID || quotes.chainId !== ROBINHOOD_MAINNET_CHAIN_ID) {
    throw new Error("purchase plan must target Robinhood Mainnet 4663");
  }
  if (input.cycleWeth < config.policy.minimumCycleWethWei) throw new Error("cycle WETH is below the minimum threshold");
  if (input.cycleWeth <= 0n || input.cycleWeth > UINT256_MAX) throw new Error("cycle WETH is outside uint256 bounds");
  const perLegInput = input.cycleWeth / BigInt(ROUTE_COUNT);
  const unallocatedWeth = input.cycleWeth - perLegInput * BigInt(ROUTE_COUNT);
  if (perLegInput <= 0n || perLegInput > config.policy.maximumInputPerTokenWei) {
    throw new Error("equal per-leg WETH input exceeds the 0.1 WETH cap");
  }
  if (quotes.amountInPerRoute !== perLegInput) throw new Error("route quotes were not built for the equal per-leg input");
  if (quotes.admissions.length !== ROUTE_COUNT || config.routes.length !== ROUTE_COUNT) {
    throw new Error("no purchase plan exists unless all ten routes passed");
  }
  if (
    input.currentHeadBlock < quotes.quoteBlock.number
    || input.currentHeadBlock > quotes.validThroughBlock
    || quotes.validThroughBlock !== quotes.quoteBlock.number + BigInt(config.policy.maximumQuoteAgeBlocks)
  ) {
    throw new Error("route quotes are stale or from a future block");
  }
  if (
    input.currentTimestamp < quotes.quoteBlock.timestamp
    || input.currentTimestamp > quotes.deadline
    || quotes.deadline !== quotes.quoteBlock.timestamp + BigInt(config.policy.transactionDeadlineSeconds)
  ) {
    throw new Error("route quote deadline has expired or is invalid");
  }
  if (input.baseNonce < 0n || input.baseNonce > UINT256_MAX) throw new Error("base nonce is outside uint256 bounds");
  for (let slot = 0; slot < ROUTE_COUNT; slot += 1) {
    assertAdmission(config, config.routes[slot]!, quotes.admissions[slot]!, perLegInput);
  }

  const drafts = draftRequests(config, operator, quotes.deadline, quotes);
  const swapCount = drafts.filter((request) => request.kind === "v2-swap-exact-tokens-for-tokens"
    || request.kind === "v3-exact-input-single"
    || request.kind === "v4-exact-input-single").length;
  if (swapCount !== ROUTE_COUNT) throw new Error("purchase plan must contain exactly ten typed swaps");
  if (input.baseNonce + BigInt(drafts.length) - 1n > UINT256_MAX) throw new Error("purchase request nonce range exceeds uint256");
  const requests = drafts.map((draft, sequence): UnsignedPurchaseRequest => {
    const core = {
      schema: "thememes.direct-reward-purchase-request.v1" as const,
      sequence,
      nonce: input.baseNonce + BigInt(sequence),
      ...draft,
      from: operator,
      quoteBlockNumber: quotes.quoteBlock.number,
      quoteBlockHash: quotes.quoteBlock.hash,
      deadline: quotes.deadline,
    };
    return {...core, requestHash: requestHash(core)};
  });
  const planHash = keccak256(encodeAbiParameters(
    [
      {type: "uint256"},
      {type: "address"},
      {type: "uint256"},
      {type: "uint256"},
      {type: "bytes32"},
      {type: "uint256"},
      {type: "bytes32[]"},
    ],
    [
      BigInt(config.chainId),
      operator,
      input.cycleWeth,
      quotes.quoteBlock.number,
      quotes.quoteBlock.hash,
      quotes.deadline,
      requests.map((request) => request.requestHash),
    ],
  )) as Hex32;
  return {
    schema: "thememes.direct-reward-purchase-plan.v1",
    chainId: ROBINHOOD_MAINNET_CHAIN_ID,
    operator,
    cycleWeth: input.cycleWeth,
    perLegInput,
    unallocatedWeth,
    quoteBlockNumber: quotes.quoteBlock.number,
    quoteBlockHash: quotes.quoteBlock.hash,
    validThroughBlock: quotes.validThroughBlock,
    deadline: quotes.deadline,
    requests,
    planHash,
  };
}
