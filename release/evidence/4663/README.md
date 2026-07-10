# Robinhood Chain route evidence

Status: **route roundtrips passed; full launch admission is still pending**.

`config/chains/4663.json` is deliberately a **pre-deployment route-candidate
manifest**, not yet a scanner-ready admission input. The canonical `routeHash`
is domain-bound to the deployed ZapRouter and the complete Task-10 contract
graph. Task 10 must derive that hash from the real deployment and generate the
scanner input; a placeholder hash would be false evidence.

The five Phase-0 token and route facts were read at block `5782662`
(`0xefb5235a3755699a919912888cf1541461fe131079ccdbc722e9bb5ac3cbdf52`,
2026-07-10T04:12:42Z). The block hash was read again after all calls and matched
block `5782663.parentHash`.

Every token, router, factory and pool had non-empty bytecode. Factory lookups,
pool `token0/token1`, pool factory and v3 fee `10000` matched the exact routes in
[`config/chains/4663.json`](../../../config/chains/4663.json). Robinhood's v4
addresses also match the [official Uniswap deployment table](https://developers.uniswap.org/docs/protocols/v4/deployments).

## Automated local-fork roundtrips

Each check used a fresh Anvil fork at the pinned block. Address A bought with
`0.01 ETH`, transferred the complete token output to address B, and B approved
the fixed router and sold to WETH. No Mainnet transaction or real asset moved.

| Token | Venue | WETH out | Loss |
|---|---:|---:|---:|
| CASHCAT | v3 1% | 0.009801000231403938 | 198 bps |
| DIH | v3 1% | 0.009801007940741889 | 198 bps |
| ARROW | v2 0.3% | 0.009940097924776841 | 59 bps |
| MARIAN | v3 1% | 0.009801017384338699 | 198 bps |
| 4663 | v3 1% | 0.009801024453589118 | 198 bps |

The five named tests in `contracts/test/fork/BasketRoutesFork.t.sol` passed with
zero failures and zero skips. They also verify the chain ID, pinned block hash,
token metadata and supply, every documented token/pool/infrastructure codehash,
router/factory/pool reciprocity, fee tier, exact second-address transfer, sell
output and native unwrap.

This proves that each exact route transferred and sold on this snapshot; it does
**not** prove LP lock, holder concentration, code immutability, future liquidity,
or the other mandatory admission gates. This evidence therefore remains
non-launchable until the fail-closed admission receipt passes independently.
