# Meme ETF (mETF) — simple technical overview

> Phase 0 is fixed, non-upgradeable and externally unaudited. This page explains the design;
> it is not a promise of price, liquidity, profit or safety.

## What mETF is

mETF is one transferable token linked to a vault holding five fixed Robinhood Chain memecoins.
The five token addresses are written into the contracts at deployment. Phase 0 cannot rotate,
replace or rebalance them.

The launch buys roughly equal ETH amounts of the five coins. After that, values drift naturally:
if one coin rises faster, it can become most of the basket. “20% each forever” is false.

## Two markets, one token

There are two ways to enter or exit:

1. Trade mETF against ETH in the canonical Uniswap-v4 pool.
2. Use the official Zap, which buys or sells the five underlying coins and mints or burns mETF.

Users can also mint or redeem directly with the five coins. Transfers, direct Vault actions and
unofficial markets can bypass the project fee.

The vault and the liquidity pool are not the same thing:

- The **Vault** holds the five basket coins and defines the proportional on-chain claim.
- The **mETF/ETH pool** is only the secondary market. A DEX screen labelled “liquidity” shows
  this trading pool, not the value of the basket.

## Fees

- Official ETH Zap in: 1% of gross ETH.
- Official ETH Zap out: 1% of gross ETH proceeds.
- Canonical mETF/ETH pool: 1% project fee on the native-ETH side in either direction.
- Canonical pool LP fee: fixed 0.30%.
- Genesis reserves 1% of participant ETH exactly once. It is earned only after `Finalized`;
  `Refund` or `Recovery` returns it pro rata, and Genesis basket execution adds no second Zap fee.

The project fee goes to an immutable fee recipient. It does not add more basket coins per mETF,
deepen the LP or protect the price. The Hook guardian can only lower the project fee; it can never
raise it again.

## What backs a token

Each live mETF unit owns the same proportional share of the Vault as each open deferred claim unit
for the relevant coin. Minting measures the actual token amount received; it does not trust the
requested amount. Redeeming burns mETF and tries to transfer all five proportional legs.

If one foreign token cannot be queried or transferred, the other healthy legs can still pay. The
failed leg becomes proportional claim units. The holder can later claim any partial number of those
units. The eventual token amount can rise or fall with rebases, donations, losses and the live Vault
balance; it is not a fixed dollar debt.

## Price is not NAV

The market price and an indicative basket value are two different numbers. Arbitrage may bring them
closer, but gas, project and LP fees, five underlying pool depths, slippage, pauses, sequencer health
and trader demand determine the gap. There is no guaranteed price floor, discount limit or deadline
for convergence. A large exit can move the basket markets and receive much less than a spot quote.

## Launch and permanent liquidity

Genesis accepts ETH for 72 hours and allows withdrawals during that window. A fresh signed capacity
receipt limits the raise. Net ETH is executed through ten delayed, committed tranches. If the launch
succeeds, the Vault bootstraps once and a separate Founder seed budget buys an additional proportional
basket plus ETH for a full-range mETF/ETH position.

That PositionManager NFT is transferred to a non-upgradeable LiquidityLock with no withdrawal,
approval, collect, rescue or arbitrary-call path. The locked LP cannot be removed, but permanent LP
does not guarantee a price, trading volume or useful depth.

## Limited emergency controls

The Vault guardian can pause new minting, quarantine a fixed basket token, and pause redemption for
at most 24 hours. After a redeem pause ends, another one is impossible for at least seven days.
Renouncing the guardian clears restrictions permanently. These controls cannot move Vault assets,
change the basket, mint mETF for the guardian or upgrade the system.

## Main risks

- Any of the five foreign memecoins can fail, freeze, rug, rebase or lose nearly all value.
- Smart-contract bugs can exist; the code has no external audit.
- Underlying and mETF/ETH liquidity can disappear or become extremely expensive to trade.
- Robinhood Chain, its sequencer, RPC providers, explorers and wallets can fail or show stale data.
- Guardian and operational signing keys are single-key risks until their rights are renounced.
- mETF can lose all value.

The release is accepted only for a specific content-addressed commit after its full clean-clone,
testnet, scanner, capacity, browser and internal security evidence is green. Mainnet still requires
a separate Founder review and signature.
