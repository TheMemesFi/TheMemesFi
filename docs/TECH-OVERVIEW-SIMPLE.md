# The Meme Index — how it works (simple version)

> **OUTDATED DRAFT — DO NOT PUBLISH.** This file still contains rejected guarantees,
> obsolete fee/audit claims and an old contract status. The release gate will replace it
> with the receipt-backed Phase-0 explanation. Until then, `MASTERPLAN.md` and the
> approved Phase-0 specification are authoritative.

*One coin that holds all the top memecoins. Here's the whole tech in plain English.*

## The idea

Memecoins can 100x — but 99% of them die, and nobody knows which one wins.
So instead of gambling on one coin, you buy **one token that holds a basket of the top memecoins**. Like an index fund, but as a coin you can buy in 10 seconds.

## What happens when you buy (say $100)

1. You pay $100 in ETH.
2. A smart contract (the **Router**) instantly splits your money and buys **all the basket coins at once** — e.g. $30 CASHCAT, $25 PEPE, $25 SHIB, $20 others.
3. Those real coins go into the **Vault** — a transparent on-chain safe anyone can inspect, any time.
4. The Vault mints you fresh index tokens worth exactly what you put in.

Your wallet shows one token. But behind it sit **real coins that belong to you**. Think of it like a coat-check ticket: you hold the ticket, the cloakroom holds your coat — and everyone can see through the glass.

## Why the price is always "real"

The token's price = the value of the coins in the Vault. It can't fake-pump above that, and it can't panic-crash meaningfully below it — because anyone can always swap the token back for the actual coins inside. If the price ever drifts from the real value, bots instantly arbitrage it back. No trust needed, just math.

- Basket coins go up → your token goes up.
- Basket coins go down → your token goes down.
- That's it. No third case.

## How you get out

Two doors, open 24/7:
1. **Sell** the token on Uniswap like any coin.
2. **Redeem** it — burn your tokens and receive your share of the actual coins from the Vault.

Door 2 is the guarantee: even if nobody wants to buy your token, you can always take the real coins out yourself.

## Safety features (already built and tested in code)

- **Can't rug:** the token contract has no owner-mint, no blacklist, no hidden switches. Supply only changes when someone deposits or redeems.
- **Always 100% backed:** every token is backed by real coins in the Vault — verifiable on-chain at any moment.
- **One bad coin can't trap everyone:** if a basket coin gets frozen by its creator, redemptions still work for all other coins, and your share of the frozen one is saved as a claim you can collect later.
- **Quarantine:** if a basket coin starts looking like a scam, the system stops buying it — automatically.
- **Emergency brake:** a circuit breaker can pause everything if something is wrong.

## Honest fine print

- This protects you from **rug pulls**, not from **market crashes**. If all memecoins dump 80%, the basket dumps too. It's a rollercoaster with a seatbelt — not a savings account.
- Trading fees don't go to a manager — they slowly buy **more coins per token**, so the amount of crypto behind each token only grows over time.
- The code is unaudited so far; an external security audit happens before any real money launch.

## Where it runs

On **Robinhood Chain** — the new blockchain Robinhood launched in July 2026 (built on Arbitrum tech, secured by Ethereum), with Uniswap v4 live on it. It's brand new, which is the point: nobody has built an index token there yet.

## Status

Concept, legal research, selection strategy and stress tests: done.
First two smart contracts (token + vault): built, 8/8 security tests passing.
Next: the one-click buy router, then testnet, then audit, then launch.
