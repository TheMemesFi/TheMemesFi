# Direct Reward v1 — ten-token route snapshot

Status: 12 July 2026, Robinhood Chain mainnet `4663`, read-only evidence only.
Pinned block: `7,862,227`, hash
`0x5492cf874c4be2785fbf8c651b50a4120c430f753eea4359f63f793a112c0387`.

No transaction was signed or sent. This snapshot binds the initial machine-readable
route candidates in `reward-bot/config/routes.mainnet.json`; it is not a permanent
admission. The bot must repeat codehash, pool, quote, impact and simulation checks
immediately before every purchase.

## Direct routes observed at the pinned block

| Token | Address | Typed route | Pool / pool ID | Quote for `0.01` ETH/WETH | Impact vs `0.001` |
|---|---|---|---|---:|---:|
| CASHCAT | `0x020bfC650A365f8BB26819deAAbF3E21291018b4` | v3 0.3% | `0xd42A491087a15E5afd51FEb3606066Cc152d2b09` | `97.5603348` | `0.12 bp` |
| WALLET | `0x0339f5459FC690aC85F1782e15782A151b4A9E1b` | v3 1% | `0x9501a20bedb8bea0798fe5d4c411f5e270965d49` | `2,203.5871` | `0.91 bp` |
| HOODRAT | `0x8e62F281f282686fCa6dCB39288069a93fC23F1c` | v2 0.3% | `0x451c0da3b774045a822a129eedcc5c667dcbfdd8` | `1,624.9981` | `0.90 bp` |
| MARIAN | `0x01637b14B7378B99dE75A64d50656d98488D9a4d` | v3 1% | `0xfe331fd29b54bce09d52988fa691e3b18b0a4081` | `4,202.8299` | `1.14 bp` |
| Index | `0x56910D4409F3a0C78C64DD8D0545FF0705389870` | v4 1% + hook | `0x00dd2df2f17d431cf3a0938f06c9cf9abc5e9643b6cc466ca3f71f3af246edf3` | `7,365.6324` | `1.61 bp` |
| GME | `0x7e86381A763F0Ecca2bDF27C54eAC403ddD48123` | v3 1% | `0x90c8c09dd4a6bf3b0a2dcf179c72a2c8c6e09fee` | `8,849.9342` | `2.02 bp` |
| TENDIES | `0x45242320DBB855EeA8Fd36804C6487E10E97FCF9` | v3 1% | `0x237609918f330add285b8bc5f8f2922283d1c4c5` | `6,528.7589` | `1.16 bp` |
| 530A | `0x6E47d95928CB39b5E51bE425Aab2A5190418E943` | v3 1% | `0xe39078fc024188927e10b26d91e4720a600fba85` | `5,918.1072` | `1.00 bp` |
| worth | `0xfB1bcB6817F7b8fA86896D3253b16aEB7Bd6A5A8` | v3 1% | `0x191ae9cde295b1a568164a078bcd8ce8d338fe6d` | `18,755.4346` | `3.15 bp` |
| JUGGERNAUT | `0xD7321801CAae694090694Ff55A9323139F043B88` | v3 1% | `0x588b0785f50063260003b7790c42f1ef74902746` | `2,048.4312` | `0.31 bp` |

At the same state, `0.1` ETH/WETH per leg remained below `0.35%` pure price impact
for every route. This is only the initial absolute cap, never a promise that the same
input remains safe later.

## CASHCAT cross-pool guard

The current best-output CASHCAT route is the v3 0.3% pool above. Its observation
history was not yet sufficient for a 30-minute TWAP. The deeper v3 1% pool
`0xa70fc67c9f69da90b63a0e4c05d229954574e313` did have usable 30-minute history.
The active route config therefore binds the 0.3% pool for execution and the 1% pool as
an independent direct-price reference. A drift between them beyond the configured cap
stops the purchase.

Because the two pools charge different deterministic LP fees, the comparison removes
each fee tier before comparing their implied direct price. Comparing raw outputs would
incorrectly count the fixed 0.3%-versus-1% fee difference as market drift. At block
`7,900,847`, raw `0.001 WETH` quotes differed by `152 bp`; after fee normalization the
pool-price deviation was inside the `100 bp` cap. The 1% execution-impact cap remains
separate and unchanged.

## Latest read-only stability observation

A later two-sample run over blocks `7,901,892` and `7,902,215` observed 32 seconds of
chain time. Both complete ten-route single-block admissions passed, but the combined
stability gate correctly returned no purchase plan: WALLET moved `255 bp` and 530A
`155 bp`, above the `100 bp` stability cap. CASHCAT moved `68 bp` and its fee-neutral
reference deviation was `75 bp`; its pure `0.001 WETH` impact was `1 bp`.

This is expected fail-closed behavior, not a permanent token rejection. A live cycle
requires a later pair of complete stable observations. No transaction was signed or sent.

## Index v4 boundary

The exact PoolKey reconstructed from Initialize transaction
`0xe432714651c7f3e09371b5a843b18172f21810c96ba3b767f16e01f35a784152` is:

```text
currency0: 0x0000000000000000000000000000000000000000 (native ETH)
currency1: 0x56910d4409f3a0c78c64dd8d0545ff0705389870
fee:       10000
spacing:   200
hooks:     0x2cd91bd228ff4c537031d6b8204782090c84c0cc
poolId:    0x00dd2df2f17d431cf3a0938f06c9cf9abc5e9643b6cc466ca3f71f3af246edf3
```

The verified hook runtime and source impose an additional immutable 3% native-ETH fee
on both buys and sells. This is separate from price impact and the 1% LP fee. The bot
must unwrap the exact WETH input, use only the bound v4 native route and disclose/model
the hook fee. The observed `0.01` ETH round-trip loss was about `7.81%`; this token is
economically expensive even when its pool is liquid.

## Token and oracle caveats

- MARIAN was source-verified, owner-renounced and showed no mint, pause, blacklist or tax path.
- HOODRAT was source-verified and owner-renounced; current and maximum tax read zero,
  although its limited tax-wallet role remains part of the risk review.
- Index is a plain fixed-supply token. Its owner can alter only the project's own holder
  registry; the 3% economic charge lives in the v4 hook.
- CASHCAT, WALLET, GME, TENDIES, 530A, worth and JUGGERNAUT used direct, non-proxy
  NOXA runtimes with no observed mint/pause/blacklist/tax/admin surface and expired
  launch restrictions, but their full source was not published.
- All ten reported 18 decimals, one-billion supply, no proxy and empty standard upgrade slots.
- A 30-minute v3 observation succeeded only for CASHCAT's 1% reference pool, GME,
  TENDIES, worth and JUGGERNAUT at the pinned block. WALLET, MARIAN, 530A and the
  CASHCAT 0.3% execution pool lacked sufficient history. HOODRAT needs an explicit v2
  cumulative-price window; v4 Index has no v3-style oracle.

Fresh quote ladders, short deadlines and minimum outputs cap an accepted execution;
they do not prove an unverified token safe and cannot guarantee immunity from MEV or
same-block price manipulation.

## Primary infrastructure sources

- [Official Uniswap v2 deployments](https://developers.uniswap.org/docs/protocols/v2/deployments)
- [Official Uniswap v3 Robinhood deployment](https://developers.uniswap.org/docs/protocols/v3/deployments/v3-robinhood-chain-deployments)
- [Official Uniswap v4 deployments](https://developers.uniswap.org/docs/protocols/v4/deployments)
- [Robinhood Chain connection details](https://docs.robinhood.com/chain/connecting/)
- [Robinhood Chain canonical token contracts](https://docs.robinhood.com/chain/contracts/)
