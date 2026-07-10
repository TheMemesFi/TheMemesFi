# Design-Panel: Angriff & Upgrades aus 4 Perspektiven

> **HISTORISCHE ROHRECHERCHE (09.07.2026).** Enthält auch später verworfene Designs und ist keine aktuelle Produkt-, Rechts-, Korb- oder Launch-Anweisung. Verbindlich ist nur `MASTERPLAN.md`.

> Roh-Recherche aus der Session vom 09.07.2026 (Workflow `wuimgvfr0`). Destillat steht im MASTERPLAN.md.


--- Eintrag 1 ---
**perspective:** attacker

#### ideas

--- Eintrag 1 ---
**title:** First-depositor inflation + re-initialization every time supply hits zero
**kind:** gap
**impact:** critical
**effort:** small
**description:** An in-kind basket vault still computes shares from vault balances, so the classic ERC-4626 inflation attack applies. The first minter mints 1 wei of shares, then directly transfers (donates) a large amount of the underlying coins to the BasketVault address, inflating price-per-share so that the next honest depositor's pro-rata deposit rounds down to 0 shares and their tokens are absorbed as NAV the attacker owns. Because redeem is permissionless, totalSupply can also be driven back to 0 after launch, re-opening the same attack on every 're-initialization.' Fix: on the first mint, mint and permanently lock a minimum number of dead shares to address(0) (or have the protocol seed a locked initial deposit at deploy), use OpenZeppelin virtual-shares/decimals-offset accounting, enforce a minimum first-mint size, and never allow totalSupply to reach 0 again once seeded.

--- Eintrag 2 ---
**title:** One blacklisted/frozen/paused constituent bricks ALL in-kind redemptions (whole-vault DoS)
**kind:** gap
**impact:** critical
**effort:** medium
**description:** In-kind redeem transfers all 8 coins pro-rata in a single transaction, so if any one constituent can freeze the vault — a USDC-style blacklist of the vault address, a pausable/owner-gated memecoin, or a coin whose LP/contract gets disabled — every redeem() reverts on that one transfer and the entire basket becomes non-redeemable. This directly destroys the '100% backed, always exit' guarantee: holders are trapped even though 7 of 8 assets are fine, and it can be triggered maliciously by whoever controls a constituent token. Fix: make redemption resilient to a broken leg — support an emergency/partial-redeem mode that pays out the still-transferable assets pro-rata and either escrows a claim on the frozen asset or socializes its loss, use try/catch per transfer so one failure cannot block the others, and give the multisig a fast path to write a broken constituent's weight to 0 and eject it from the redemption set.

--- Eintrag 3 ---
**title:** Trojan-coin governance: whale votes its own memecoin in, then dumps it on the vault via the rebalance auction
**kind:** gap
**impact:** critical
**effort:** large
**description:** The most dangerous adverse-selection vector: an actor who controls (or is the dominant LP of) memecoin X acquires mETF voting power, votes X into the basket at up to the 20% weight cap, and the Dutch-auction rebalance then buys X with vault assets — providing the whale guaranteed exit liquidity at an inflated price before they dump the rest or pull LP, leaving the vault holding a ~20% rug. The candidate criteria are gameable: $250k liquidity can be wash-traded to clear the bar, and 'LP locked' does not prevent a mint/blacklist/upgrade rug of the token itself, nor stop the whale from controlling the very pool the auction fills against. Fix: require sustained time-weighted average liquidity (not a spot snapshot) across the full min-age window, require multiple independent LPs, mandate that candidate tokens be immutable/ownership-renounced/non-upgradeable (verified at candidacy), ramp new-coin weight from a low cap (e.g., 5%) rather than allowing 20% immediately, and keep the multisig veto explicitly as the backstop for conflict-of-interest proposals that on-chain criteria cannot detect.

--- Eintrag 4 ---
**title:** Cheap governance capture: flash-loan / same-block voting and low-market-cap 51% takeover
**kind:** gap
**impact:** high
**effort:** medium
**description:** If voting power is counted by mETF balance at vote time or at the proposal-creation block, an attacker can flash-loan or momentarily buy a large mETF position, cast the deciding vote, and unwind in the same block — passing a malicious coin-in/coin-out or capturing the veto. This is especially acute on an 8-day-old chain where mETF's market cap is tiny early, making an honest 51% stake cheap to accumulate outright. The 48h timelock only delays execution; it does not prevent a flash-driven proposal from passing. Fix: derive voting power from time-weighted balances or a vote-escrow lock (ve-style) so power requires holding across the voting window, take the snapshot at a past block and require the balance be maintained, add a meaningful quorum, and rely on timelock + strictly-negative multisig veto to catch anything that still slips through.

--- Eintrag 5 ---
**title:** Sandwich/MEV on the zap's 8 thin-pool legs (and sequencer front-running)
**kind:** gap
**impact:** high
**effort:** medium
**description:** The ZapRouter buys 8 memecoins atomically in one flash-accounting unlock, but a $250k-liquidity pool is trivially moved; a searcher (or the single centralized sequencer on an Arbitrum-stack L2) can front-run each of the 8 legs, let the zap buy at inflated prices, and back-run — the user's ETH is silently taxed on every leg. The backing invariant still holds, but the buyer overpays versus NAV, breaking the 'feels like buying a normal coin' promise. A related variant: because shares are computed from post-swap vault ratios, an attacker can pre-manipulate one thin constituent pool so the zap spends disproportionate ETH on the pumped leg and mints mispriced shares. Fix: enforce per-leg minAmountOut plus an overall minSharesOut/maxETHIn bound, cap zap size relative to each pool's liquidity (or split across blocks), add a TWAP/price-impact sanity check per leg, and do not assume a private mempool exists on this chain — design the router to be safe under a hostile sequencer.

--- Eintrag 6 ---
**title:** NAV peg breaks because the sniper tax / dynamic hook fees kill arbitrage
**kind:** gap
**impact:** high
**effort:** medium
**description:** Two prices coexist — the mETF/ETH pool price and true NAV (via zap mint/redeem) — and arbitrageurs are what keep them pegged. But the ETFFeeHook's 99%-decaying sniper tax and high dynamic fees are levied exactly on the swaps arbers need, so during the tax window (and whenever dynamic fees spike) the correcting arb is taxed to death and the pool can trade at a large, persistent premium or discount to backing. Users buying from the pool then overpay versus what they could mint for, and the sniper tax effectively extracts value from ordinary early buyers, not just bots. Fix: ensure the NAV-restoring arb routes through the fee-free primary mint/redeem path rather than the taxed pool, strictly time-box the sniper tax to the first minutes at launch only, consider a fee rebate/exemption for whitelisted keeper/arb addresses, and monitor pool-vs-NAV spread as a health metric.

--- Eintrag 7 ---
**title:** Dutch-auction rebalance: toxic single-bidder fills, no-bidder griefing, and front-running the known trade
**kind:** gap
**impact:** high
**effort:** medium
**description:** An oracle-free Dutch auction that sells constituent A and buys B is only as safe as its price bounds. A sole bidder can wait out the descending price and fill at a value that dumps A cheap / buys B expensive (toxic fill), draining NAV to the bidder; conversely a thin memecoin auction may get no bidders at all, leaving the vault stuck mid-rebalance. Because the pending rebalance is public, MEV actors also front-run it — moving A and B on the open market first, then letting the vault fill at the worsened price. In-kind redeemers can further game timing: redeem just before an auction to capture full value of the coin about to be sold cheap. Fix: bound auction prices to a recent pool TWAP with hard sanity caps and a reserve/floor, split large lots into multiple smaller fills to require competition, add keeper/bidder incentives, keep the <=20% per-round cap, and pause mint/redeem (or clearly redeem against current holdings) while an auction is live to remove the timing arb.

--- Eintrag 8 ---
**title:** Mint/redeem rounding, dust, and low-decimal zero-deposit dilution across 8 assets
**kind:** gap
**impact:** medium
**effort:** small
**description:** With integer math over 8 heterogeneous tokens, a small mint's pro-rata requirement for a low-decimal or very-high-unit-price constituent can round down to 0, letting an attacker mint shares while depositing effectively nothing of that leg — diluting existing holders. Symmetrically, if mint rounds shares up or deposits down, value leaks to the minter; if redeem rounds in the wrong direction, dust accumulates or is over-paid. Repeated tiny mints/redeems can also be used to grind out rounding advantage. Fix: always round in the vault's favor (mint: round required deposits up and shares down; redeem: round payouts down), revert any mint where a required per-asset deposit rounds to 0, enforce a minimum mint/redeem size, and require every constituent to have sufficient decimals before admission.

--- Eintrag 9 ---
**title:** Dead/rugged constituent halts primary issuance and can't be ejected fast enough
**kind:** gap
**impact:** high
**effort:** medium
**description:** If one coin goes to ~0 or loses all liquidity, NAV only drops ~1/8, but the secondary effects are worse: the zap can no longer buy that leg, so the 8-leg mint reverts and primary issuance halts entirely — which kills the arbitrage that holds the pool peg. Governance is throttled to 1-out per round + 48h timelock + a Dutch auction, far too slow to eject a coin that rugs in a single block, so the vault sits holding the corpse while arbers front-run the eventually-known removal auction. If the dead coin is also freeze-capable, this compounds into the redemption-DoS above. Fix: add a permissionless or multisig fast-eject that sets a constituent's weight to 0 when its pool liquidity or price impact crosses a threshold, let the zap skip zero-weight/dead legs, and decouple mint so it can issue against the current live basket rather than requiring all 8 coins.

--- Eintrag 10 ---
**title:** Fee-on-transfer, rebasing, and upgradeable/mintable tokens silently break backing
**kind:** gap
**impact:** high
**effort:** medium
**description:** The in-kind share math assumes a transfer of amount d credits exactly d, and that vault balances change only via mint/redeem/auction — memecoins routinely violate this. A fee-on-transfer token credits less than deposited, so shares are over-minted and the vault becomes under-backed (diluting everyone); a rebasing or airdropping token silently shifts weights and can be negatively rebased to drain backing; an upgradeable or owner-mintable token lets its controller print supply and crush the price of a 20% leg at will. Fix: measure actual received amounts via balanceOf deltas (not the requested amount) for every deposit/withdraw, reject fee-on-transfer and rebasing tokens at candidacy, and require constituents to be immutable, non-upgradeable, and ownership-renounced with no mint/pause/blacklist authority — verified from bytecode before a coin can be voted in.

--- Eintrag 11 ---
**title:** Robinhood-chain reality: too few qualifying coins, forced concentration, and sequencer downtime
**kind:** gap
**impact:** high
**effort:** medium
**description:** On an 8-day-old chain where CASHCAT (~$100M) is essentially the only large memecoin, a $250k-liquidity bar yields maybe one solid coin plus several marginal ones that barely clear it — so the '8-coin basket' is really 1 real asset + 7 thin, easily-manipulated tokens, giving concentration risk and cheap price/liquidity gaming for both vote criteria and zap sandwiching. A single operator-run sequencer can reorder or censor transactions (risk-free MEV on zaps and auctions, and the ability to stall redemptions), and Uniswap v4 plus its hook periphery are unbattle-tested on a chain this young. Sequencer downtime is an under-modeled failure: if the chain halts, redemptions freeze (exit risk), Dutch auctions can't complete, and 48h timelock/veto windows can elapse with no ability to act. Fix: size the basket to the number of coins that genuinely and durably qualify (dynamic N rather than a fixed 8), impose weight caps so no marginal coin exceeds a low share, design MEV-resistant zaps that don't rely on a trusted mempool, and make timelock/veto/auction timers pause-aware so downtime can't run the clock out.

--- Eintrag 12 ---
**title:** Hook buyback/bid-wall is front-runnable and cross-pool callbacks risk reentrancy/overpay
**kind:** gap
**impact:** medium
**effort:** medium
**description:** A Flaunch-style bid-wall or buyback funded by captured fees executes at predictable on-chain prices, so searchers front-run the treasury's buy pressure (buy ahead of the wall, sell into it) and can walk a static bid-wall down — the treasury becomes free liquidity to trade against and consistently overpays, especially since buying mETF at pool price may mean buying at a premium to NAV. Additionally, if the hook triggers swaps synchronously inside beforeSwap/afterSwap during the same flash-accounting unlock the zap uses to touch multiple pools, cross-pool accounting or reentrancy bugs can surface. Fix: execute buybacks through the NAV-peg mint/redeem route rather than blind pool buys, obscure/randomize or commit-reveal the buyback timing and cap bid-wall size per interval, and keep hook callbacks strictly non-reentrant — queue buyback actions for a separate transaction instead of firing swaps inside a swap callback.

--- Eintrag 2 ---
**perspective:** mechanism

#### ideas

--- Eintrag 1 ---
**title:** State-dependent fee routing: buy back below NAV, compound above (self-closing discount machine)
**kind:** upgrade
**description:** Route ALL captured fees (hook fees, mint/redeem fees) through one switch keyed on pool price vs on-chain NAV. When mETF trades below NAV, fees buy mETF from the pool and immediately burn-and-redeem it — internalized closed-end-fund discount arbitrage: every 1 ETH spent retires more than 1 ETH of claims, so NAV/token rises AND the discount closes; when at/above NAV, fees instead buy the pro-rata basket and deposit into the vault WITHOUT minting — the 'accumulating ETF' growth mechanic. That growth mechanic is sound: it is a non-dilutive donation, so NAV per mETF monotonically rises in coin terms (caveat: coin terms is not dollar terms — avoid 'number only goes up' marketing, the basket can still go to zero). This strictly dominates both a naive always-on buyback (value-destructive above NAV versus compounding) and Prism-style cash distribution. Legal flag: accumulation into NAV is materially safer than distributing fees to holders — cash distributions read as dividends from others' efforts, the strongest fact for a collective-investment/managed-fund characterization; keep the routing fully rules-based with zero treasury discretion.
**impact:** critical
**effort:** medium

--- Eintrag 2 ---
**title:** NAV-anchored asymmetric dynamic fees — the AMM that knows its own NAV
**kind:** upgrade
**description:** ETFFeeHook can compute NAV per mETF on-chain (vault balances x constituent v4 pool prices), so make fees directional: base fee for swaps pushing pool price toward NAV, escalating fee (base + k * deviation) for swaps pushing away — the peg stops depending on arbitrageurs showing up (there is no searcher ecosystem on an 8-day-old chain) and becomes a built-in restoring force that also compensates the hook-owned LP for adverse selection. Critical hardening: constituent spot prices on thin new pools are trivially manipulable — compute NAV from per-pool geometric-mean TWAPs stored as hook observations, cache NAV once per block, and cap per-block NAV drift, otherwise an attacker pumps one constituent to skew the fee asymmetry and trades against it. Keep the neutral band generous (~±1%) so ordinary flow never notices; only depeg-pushing flow pays. No memecoin or index product on any chain currently does this — it is the cleanest differentiator on the list relative to build cost.
**impact:** high
**effort:** medium

--- Eintrag 3 ---
**title:** Internalize the arbitrage: mint/redeem window inside the swap path (hard NAV peg)
**kind:** upgrade
**description:** The ZapRouter already does 9-pool flash accounting in one unlock — move that capability into the hook. Using beforeSwap with custom accounting: when a buy would push price above NAV + band, the hook mints fresh mETF at NAV via the zap path and fills the buyer at NAV + spread, so the premium that would leak to external arbs accrues to the vault; symmetric with redemption on sells below NAV - band. Effect: effectively infinite depth at NAV ± (zap slippage + spread) — mETF's book depth becomes the SUM of all 8 constituent pools' liquidity, which is exactly what a liquidity-poor new chain needs, and every 'arb profit' becomes holder yield feeding the flywheel in idea 1. This is the single biggest available differentiator but also the highest-complexity item (cross-pool reentrancy in one unlock, gas ceiling, needs constituent-liquidity circuit breakers), so gate behind band-size and per-block volume caps and ship as v1.5, with idea 2's soft fees as the v1 fallback.
**impact:** critical
**effort:** large

--- Eintrag 4 ---
**title:** Protocol-owned liquidity: hook-owned mETF/ETH position with fee recycling (Prism pattern, different fee sink)
**kind:** upgrade
**description:** Adopt Prism's proven structure — the hook owns the canonical LP position — but note mETF is a much better candidate for it than a normal memecoin: mint/redeem pins price to NAV, so the hook can safely run a concentrated position around NAV plus a full-range backstop with bounded IL (the pair behaves like basket/ETH, not like an unanchored coin). Seed at genesis (founder ETH -> zap-mint mETF -> pair both sides into the hook), then route a fixed slice (~30%) of captured fees into deepening the position so liquidity compounds with volume — no mercenary-LP emissions needed on a chain that has no LP mercenaries anyway. Deliberately diverge from Prism on the sink: do NOT distribute LP fees pro-rata to holders (legal flag in ideas 1 and 11); recycle into POL depth and NAV accumulation instead. POL also means the founder is never dependent on third-party LPs who could pull liquidity during the first volatility event.
**impact:** high
**effort:** medium

--- Eintrag 5 ---
**title:** Cold start via a Genesis Deposit window, not a Doppler auction
**kind:** upgrade
**description:** Doppler-style bonding-curve auctions solve price discovery for tokens with premined supply and unknown value — mETF has neither problem: it is mintable at NAV from day one, so an auction adds nothing. Instead run a 48-72h Genesis window: users deposit ETH, deposits are pooled and executed as one TWAP-chunked zap across the 8 constituent pools (early depositors don't eat sequential slippage on thin pools), and everyone receives mETF at the same realized NAV — fair-launch optics with zero sniping surface, and the sniper-tax hook covers the pool side. Sweeten with a genesis perk that costs nothing (lifetime mint-fee waiver or fee-rebate boost) rather than token emissions. The founder's POL seed (idea 4) executes inside the same batch, and the aggregate genesis size is itself the launch marketing on a chain hungry for narratives.
**impact:** high
**effort:** small

--- Eintrag 6 ---
**title:** Rebalance auctions beyond Reserve Folio: dual-sided, basket-priced, bounty-filled, rug-aware
**kind:** upgrade
**description:** Keep Folio's oracle-free exponential-decay skeleton but upgrade four ways. (a) Dual-sided fills: the filler delivers the incoming token and takes the outgoing token in one atomic leg — no ETH intermediation, roughly halving round-trip slippage on thin memecoin pairs. (b) Quote the decay in token-per-token (basket-relative) terms, not ETH, so ETH volatility during the 48h timelock cannot strand the clearing price outside the bounds. (c) Partial fills with per-fill size caps and re-anchoring, so a filler cannot manipulate one thin constituent pool immediately before self-filling the whole auction. (d) A small filler bounty from the fee pot for prompt fills — Robinhood Chain has no searcher ecosystem yet and you must pay to bootstrap one — plus a mid-auction circuit breaker that pauses if the incoming coin's pool liquidity drops below the candidate threshold (rug-during-timelock protection). This also lets you drop Folio's trusted AUCTION_LAUNCHER role entirely, which is both more trustless and better for the legal posture.
**impact:** high
**effort:** medium

--- Eintrag 7 ---
**title:** Mint/redeem fee accruing to holders, with anti-churn decay and flash-mint
**kind:** upgrade
**description:** Charge ~10-30bps on mint and redeem, retained in the vault so it accrues to remaining holders (Yearn-style). Beyond locking in baseline yield from AUM churn, this kills a real attack: single-block mint-before-pump / redeem-after-pump sandwiches that skim NAV from existing holders — a fee larger than typical one-block NAV moves makes the sandwich unprofitable. Optionally decay the redeem fee with holding time (e.g. 50bps -> 10bps over 7 days) to price out fast churn without taxing believers. Add ERC-3156 flash-mint of mETF at a small fee: arbitrageurs can close pool-vs-NAV gaps with zero capital (flash-mint -> sell above NAV -> zap-mint the repayment), which tightens the peg on a capital-poor chain and creates a third fee stream; this is the cheap complement to idea 3 if the full in-hook arb window is deferred.
**impact:** medium
**effort:** small

--- Eintrag 8 ---
**title:** Streaming entry: keeper-cranked DCA zaps with internal crossing
**kind:** upgrade
**description:** Let users deposit ETH into a DCA vault that zap-mints in N slices over hours or days (keeper paid from a cut of the mint fee), converting whale entries that would blow through thin constituent pools into gentle flow. The upgrade over plain TWAMM: batched cranks first net opposing DCA-in and DCA-out orders against each other at NAV before touching any pool — internalized crossing that costs users zero slippage and earns the vault a spread. It is also on-brand product: 'recurring buy of the whole meme market' is exactly the Robinhood-culture primitive, and aggregated flow is a moat competitors without a NAV anchor cannot copy. Build after core launch — ZapRouter already does the hard execution part.
**impact:** medium
**effort:** medium

--- Eintrag 9 ---
**title:** Rules-based rug quarantine that replaces (and sunsets) the multisig veto
**kind:** upgrade
**description:** Memecoins die between governance rounds, so add automatic criteria-based quarantine: if a constituent's pool liquidity falls below a floor, its LP lock expires, or price collapses more than X% versus its trailing on-chain TWAP, anyone can permissionlessly trigger quarantine — the coin's weight freezes, mints stop requiring it (new entrants mint against the remaining 7 and are not forced to buy a rugging coin), redemptions still deliver it pro-rata (in-kind exit, no socialized loss, no oracle needed), and the next governance round must formally eject or reinstate. This is strictly better than the multisig veto mechanically (24/7, no human latency during the exact events that matter) and legally: a permissionless rules-based circuit breaker is the opposite of discretionary management, whereas a founder multisig that can override holder votes is the single strongest fact FOR the managed-fund characterization. Give the veto a hard sunset (e.g. 6 months) and advertise the sunset date.
**impact:** high
**effort:** medium

--- Eintrag 10 ---
**title:** Any-token entry and single-constituent mint/redeem
**kind:** upgrade
**description:** Extend ZapRouter to accept any token with a v4 ETH pool — CASHCAT in, routed to ETH, then the 8-way zap, all in the same flash-accounting unlock — and accept constituents directly with only the overweight portion sold, so a holder of 3 of the 8 coins pays slippage on far less notional. This matters commercially because the wealth on this chain is denominated in CASHCAT, not ETH: 'swap your CASHCAT for the whole meme market' is the actual sales pitch, and CASHCAT holders are the distribution channel. Expose the reverse (redeem to any single token) for one-click exit. Cheap to build — one extra hop in existing infrastructure — and it widens the mint funnel that feeds every other flywheel.
**impact:** medium
**effort:** small

--- Eintrag 11 ---
**title:** Mechanics-as-legal-strategy: pay voters, never distribute cash, sunset all discretion
**kind:** upgrade
**description:** Encode the legal defense in the mechanism rather than the docs, since the analysis mostly turns on discretion and holder passivity. (a) Investment-club arguments typically require active participation by ALL members, and passive holders weaken it — so pay a rebate (reduced trading/mint fees, not cash) to addresses that voted in the last round, manufacturing the participation facts on-chain. (b) Never distribute fees as ETH/cash to holders — Prism-style distribution reads as a dividend from the efforts of others, the strongest Howey/CISA fact against you; accumulate into NAV instead (idea 1). (c) No management fee, performance fee, or founder fee-switch in the vault in v1 — any founder take converts 'club' into 'fund with a manager'; if monetization is needed, charge at the ZapRouter/frontend layer, which is a software service, not the fund. (d) Replace human discretion with the rules-based quarantine (idea 9), sunset the multisig, and prominently document that permissionless in-kind redemption is always available — the same structural feature real ETFs lean on. Not legal advice: have Swiss counsel specifically assess CISA collective-investment exposure, since even non-discretionary pooled vehicles can be caught there.
**impact:** high
**effort:** small

--- Eintrag 3 ---
**perspective:** meme

#### ideas

--- Eintrag 1 ---
**title:** The Relegation Battle: governance as a live spectator sport
**kind:** upgrade
**description:** Reframe the monthly vote-out as a televised event, not a governance form. Each round, the two lowest-conviction coins (by a rolling on-chain approval vote) enter a 72h head-to-head 'relegation match': a single Vote contract emits VoteCast events with side/weight, and a public page renders a live tug-of-war bar, whale-vote alerts, and a countdown. The losing coin is scheduled for the Dutch-auction exit already in your design, so no new execution machinery is needed — only a match-scheduler contract that picks the bottom two from the approval snapshot and a frontend/indexer (Ponder or a subgraph) for the live tally. Add a 'match thread' bot that posts every vote swing >1% to X/Telegram. This converts eight passive holdings into eight communities with existential stakes, which is the actual growth loop: every candidate coin's community shills mETF for you.
**impact:** critical
**effort:** medium

--- Eintrag 2 ---
**title:** Campaign Trail: permissionless bribe escrow for inclusion votes
**kind:** upgrade
**description:** Formalize what Curve wars proved: communities will pay to win votes, and the payments are content. Ship a Votium-style IncentiveEscrow contract where anyone can deposit any token earmarked for 'voters who vote COIN-X in' (or 'keep COIN-Y aboard'); after the vote settles, deposits stream pro-rata to the winning side's voters via a merkle claim, and refund if the side loses. This is ~300 lines plus a claim UI, and it gives every memecoin treasury on Robinhood Chain a direct reason to buy and lock mETF for voting power. Surface total 'war chests' per candidate on the Relegation Battle page — 'CASHCAT community has posted $40k to stay aboard' is a headline that writes itself. It also strengthens the investment-club argument: members are demonstrably self-managing with economic skin in the game.
**impact:** critical
**effort:** medium

--- Eintrag 3 ---
**title:** Seasons with on-chain commemorative artifacts
**kind:** upgrade
**description:** Add a season epoch to the governance contract: each season is a fixed roster (e.g. 8 weeks), one relegation match at the end, and a season number that every other artifact reads. At season close, a finalizeSeason() call snapshots the roster, each coin's performance vs. NAV, and the relegation result into an immutable on-chain struct, then opens a free commemorative mint ('Season 1: Genesis Ark') whose SVG is generated from that struct — final standings table rendered on-chain, Prism-style. Seasons give the token a content calendar (draft week, mid-season stats, relegation week) instead of a single launch spike, and 'Season 2 starts Monday' is a natural re-engagement hook for lapsed holders. Implementation is one epoch state machine plus an SVG renderer contract; no changes to vault mechanics.
**impact:** high
**effort:** medium

--- Eintrag 4 ---
**title:** Ark Boarding Pass: DN404 dynamic on-chain ticket that mirrors the live basket
**kind:** upgrade
**description:** Adopt the Prism pattern directly: make mETF a DN404 (or keep ERC-20 and add a companion ERC-721 minted at threshold balances, which is simpler and doesn't touch vault code). Holding >= X mETF mints a 'Boarding Pass' whose tokenURI is fully on-chain SVG that reads BasketVault live: eight cabin icons sized by current weight, current season number, your rank stamp, and a red 'NOT AN ETF' rubber stamp across the corner. Because the art reads vault state at render time, every rebalance visibly changes everyone's pass — evicted coins appear as a torn-off stub — making the NFT a living record people screenshot after every relegation. Build: one renderer contract with per-coin glyphs stored as compressed SVG paths, one threshold-mint contract; ~2-3 weeks of Solidity and art. This is the collectible surface that gives mETF an identity beyond 'index'.
**impact:** high
**effort:** large

--- Eintrag 5 ---
**title:** Crew Ranks: tenure-weighted holder tiers that double as the legal 'club' story
**kind:** upgrade
**description:** Define ranks from balance x holding-time (Stowaway, Deckhand, First Mate, Captain, Admiral), computed on-chain from a checkpointed balance history (OpenZeppelin ERC20Votes checkpoints give you this nearly free). Ranks stamp onto the Boarding Pass art, gate Discord/Telegram roles via Guild.xyz, and — the important part — grant a capped vote multiplier (e.g. 1.0x to 1.5x) for tenure, which rewards diamond hands over mercenary voters and materially supports the Swiss investment-club framing: long-standing members demonstrably steering the portfolio. Selling below a tier threshold visibly demotes your pass, which is loss-aversion working for you. Build cost is small: one view function over existing checkpoints, rank layer in the SVG renderer, Guild integration is config not code.
**impact:** high
**effort:** small

--- Eintrag 6 ---
**title:** Walk the Plank: the eviction ceremony as a public ritual
**kind:** upgrade
**description:** When a coin loses relegation, don't quietly Dutch-auction it — ritualize it. The exit auction gets a countdown page ('CASHCAT walks the plank in 06:12:44'), a bot narrates each auction fill live, and on final settlement the contract does two theatrical things: burns a token amount of the evicted coin equal to 0.1% of what was sold (send to 0xdead, purely symbolic, costs basis points), and opens a free 'Tombstone' NFT mint for everyone who voted in that round — on-chain SVG gravestone with the coin's logo, dates aboard, and final weight. Losers' communities will campaign for resurrection next season, which is a returning-villain storyline you get for free. Everything hangs off events the auction contract already emits; the additions are the burn line, the tombstone renderer, and the bot.
**impact:** high
**effort:** medium

--- Eintrag 7 ---
**title:** Inclusion Day: turn the timelock into an S&P-inclusion meme
**kind:** upgrade
**description:** Your 48h timelock plus public Dutch auction means every inclusion buy is pre-announced — most protocols treat that as MEV risk, but for an index it's the S&P-inclusion effect and you should market it as such. Ship an 'Inclusion Day' countdown bot: the moment a vote passes, it posts 'the mETF bid for $NEWCOIN arrives in 48:00:00' with the auction size, then live-posts the auction execution. The incoming coin's community gets a one-time 'Welcomed Aboard' commemorative mint and their logo appears on all Boarding Passes at next render. Traders front-running the inclusion bid create volume and attention on the target coin, whose community credits mETF for the pump — that reputation is what makes future communities campaign to get in. Build: an indexer watching the timelock queue plus the existing bot infra; near-zero contract work.
**impact:** high
**effort:** small

--- Eintrag 8 ---
**title:** NAV Ticker bot with receipts: 'always 100% backed' as a broadcast channel
**kind:** upgrade
**description:** Run a public bot (X + Telegram + a /nav Discord command) posting NAV per mETF, market price, premium/discount, and the full eight-coin manifest every 4 hours and on any >5% move — every post ends with a block-explorer link to the vault's balances as the receipt. Add a permanent premium/discount readout: when mETF trades >2% over NAV the bot posts 'arbers, do your thing (mint is permissionless)', teaching the market your peg mechanism while generating content. Expose the same data as a public JSON endpoint so DexScreener token info, third-party bots, and the CoinGecko listing can cite backing. This is a weekend of work (viem indexer + cron + bot APIs) and it manufactures the core trust asset — nobody on an 8-day-old chain trusts anything, so proof-of-backing on a loop is both marketing and moat.
**impact:** high
**effort:** small

--- Eintrag 9 ---
**title:** Genesis Boarding: 72-hour fair-launch deposit auction, no presale, everyone pays the same price
**kind:** upgrade
**description:** Launch with a single BoardingAuction contract: for 72 hours anyone deposits ETH (per-wallet soft cap for optics, e.g. 2 ETH, sybil-aware not sybil-proof), and at close the ZapRouter executes one batch across all eight v4 pools, mints the entire genesis supply, and distributes mETF pro-rata to depositors — one clearing price for founder, whale, and retail alike. Deposits are withdrawable until the final hour, so the visible 'total ETH boarding the ark' number becomes a live drama in itself. Every genesis depositor mints a numbered 'Genesis Boarding Pass' (permanent trait on their DN404 art), and the founder's allocation comes through the same auction, publicly. This is the 'people's index' claim made mechanically true rather than asserted, it produces a dated Moment for the chain's history books, and it reuses your existing zap path — the new code is a deposit escrow and a distribution merkle.
**impact:** critical
**effort:** medium

--- Eintrag 10 ---
**title:** Sniper Wall of Shame: publish the fee hook's kills
**kind:** upgrade
**description:** The Zora-style 99%-decay sniper tax already captures fees in ETFFeeHook — turn its victims into content. Index the hook's swap events during the decay window, and publish a permanent 'Wall of Shame' leaderboard: address, timestamp, ETH paid in tax, with the top sniper earning a mocking soulbound 'Harpooned' NFT airdrop. Have the buyback bot post each capture in real time during launch hour: 'a sniper just donated 3.1 ETH to the bid wall, thank you for your service'. This flips launch-sniping from a threat into launch-day entertainment and advertises that the tax funds the floor — snipers literally build the bid wall. Zero new contract work; it's an indexer, a static page, and one ERC-721 with a fixed image.
**impact:** medium
**effort:** small

--- Eintrag 11 ---
**title:** Compliance cosplay: make 'NOT AN ETF' the brand system, and de-risk the name with a backronym
**kind:** upgrade
**description:** Build the disclaimer into the product as a running gag: a public disclaimer() view function on the token contract returning a rotating string ('This is not an ETF. This is eight dogs in a trenchcoat.'), a fake-prospectus landing page typeset like an SEC filing with absurd risk factors ('Risk Factor 7: dogs'), the red NOT-AN-ETF stamp on every NFT and OG image, and merch-ready 'past performance is guaranteed to be irrelevant' lines in every bot post. On the name: keep the ticker mETF but make the official ERC-20 name a backronym that never expands to 'exchange-traded fund' — e.g. 'mETF: my Eight Token Frens' — set in the contract's name() at deploy, with docs and legal materials only ever using the backronym while the community is left to make the obvious joke themselves. That preserves 100% of the meme (the wink is funnier than the word), removes the regulated term from every official artifact a Swiss lawyer or app store reviewer will read, and costs one string constant plus a copywriting pass.
**impact:** high
**effort:** small

--- Eintrag 12 ---
**title:** First-index-on-Robinhood-Chain land grab: own the category on aggregators
**kind:** upgrade
**description:** An 8-day-old chain has no index products and probably no aggregator category — claim both before anyone else exists. Immediately: buy DexScreener Enhanced Token Info for mETF and the canonical pool, submit to CoinGecko/CMC citing the NAV API endpoint as proof of backing, and formally propose a 'Robinhood Chain Ecosystem' category to CoinGecko (categories need constituent lists — volunteer the research, and mETF ships as the category's de facto beta). Wrap the whole thing in the retail-revolution narrative the chain hands you for free: 'the people's index on the people's chain', GME-lore art in the Genesis Pass, launch-week copy about retail owning the basket instead of paying a manager 0.95%. Pitch the 'first index fund on Robinhood's chain (that is legally not an index fund)' story to crypto media in launch week — the contradiction is the headline. This is entirely ops and copy: forms, one API endpoint you already built for the ticker bot, and outreach.
**impact:** medium
**effort:** small

--- Eintrag 4 ---
**perspective:** hooks

#### ideas

--- Eintrag 1 ---
**title:** NAV-aware asymmetric dynamic fees (soft-peg engine)
**kind:** upgrade
**description:** Initialize the canonical mETF/ETH pool with LPFeeLibrary.DYNAMIC_FEE_FLAG (0x800000) and have ETFFeeHook's beforeSwap return a per-swap fee override (uint24 | OVERRIDE_FEE_FLAG, 0x400000) instead of a static fee. The hook computes NAV-per-mETF from BasketVault holdings, compares it to the pool's current tick, and charges a higher fee on the side pushing price away from NAV (e.g. base 30bps scaling to 300bps as deviation grows) and a discounted fee (e.g. 5bps) on the side closing the gap. This converts every arbitrageur into a peg-keeper who pays LPs less to fix the peg than to break it, and it composes cleanly with the existing sniper-decay logic in the same beforeSwap. Implement on OpenZeppelin uniswap-hooks BaseOverrideFee/BaseDynamicFee so the fee-override plumbing is audited code; the only novel surface is the NAV-vs-tick curve. This is the single highest leverage-per-line-of-code hook feature and is safe enough for v1.5 — but only once the NAV input is manipulation-resistant (see the NAV-oracle gap).
**impact:** high
**effort:** medium

--- Eintrag 2 ---
**title:** NAV-priced async mint/redeem inside the swap path (infinite depth at NAV)
**kind:** upgrade
**description:** Use beforeSwapReturnDelta (OpenZeppelin BaseAsyncSwap / BaseCustomAccounting scaffolding) so that when a buy would push price above NAV + band, the hook absorbs the swap instead of routing it through LP depth: it take()s the trader's ETH, mints fresh mETF at NAV via the vault path, and returns a BeforeSwapDelta that settles the trader in full while leaving the AMM curve untouched; sells symmetrically burn-and-redeem at NAV - band. The pool then quotes effectively infinite depth at NAV — no other mETF pool anyone spins up can replicate this, making it the product's structural moat, and it means whales enter/exit without cratering LPs. This is Bunni-exploit-class territory (custom accounting + rounding + vault interaction is exactly what drained Bunni ~$8.4M despite audits), so ship it v2/v3 only, with: exact-input-only support, all rounding in the vault's favor, per-block and per-tx notional caps, a deviation band wide enough that the 8-leg basket acquisition cost (slippage on thin constituent pools) is always covered, and invariant fuzzing that mint-then-redeem can never be profitable net of fees. The 8-leg buy can execute inside the same unlock via flash accounting, or asynchronously with the hook warehousing ETH and hedging via the POL position.
**impact:** critical
**effort:** large

--- Eintrag 3 ---
**title:** No manipulation-resistant NAV source — the 'no oracle' claim breaks the moment any hook reads NAV
**kind:** gap
**description:** The current design says 'no oracle', but NAV-aware fees, NAV-centered POL, and NAV mint/redeem all require pricing 8 constituent memecoins, and on an 8-day-old chain those pools ($250k min liquidity) are trivially manipulable within one transaction — an attacker flash-pumps a constituent, inflates 'NAV', then mints/redeems or flips the fee asymmetry against the vault. Fix: build an internal truncated-oracle observation per constituent pool (Uniswap's truncated geomean oracle hook pattern: record price once per block in afterSwap/afterInitialize on each constituent pool via a lightweight observer hook, cap per-block tick movement, use a short geomean window), and additionally cap the rate of change of computed NAV per block. Same-block spot must never feed NAV. This is a prerequisite gate: idea 1 is unsafe without it and idea 2 is a guaranteed drain without it. Note it requires either deploying an observer hook on each constituent pool (only possible for pools you create) or storing last-block-end prices yourself by reading constituent pool state at the top of each block — plan for constituents whose canonical pools you don't control.
**impact:** critical
**effort:** medium

--- Eintrag 4 ---
**title:** Hook-owned POL as a two-sided NAV wall (Flaunch bid-wall generalized)
**kind:** upgrade
**description:** Route captured fees (sniper tax, dynamic-fee protocol cut, zap fees) into a hook-owned concentrated LP position centered on NAV — a bid wall below NAV and an ask wall above, i.e. Flaunch's one-sided bid wall upgraded into a symmetric NAV-pegged market-making position, in the spirit of Prism's hook-owned position. Recenter lazily in afterSwap only when price drifts more than a tick threshold from the position center (not every swap — recentering is a modifyLiquidity + potential internal swap, so gate it to keep per-swap gas overhead near zero on the common path). This deepens the book exactly where the token should trade, earns the protocol the spread of every NAV oscillation, and in v2 becomes the inventory buffer that lets async NAV mint/redeem settle instantly. Fees the POL position earns compound into more POL — a flywheel no ERC-20 memecoin ETF without hooks can copy.
**impact:** high
**effort:** medium

--- Eintrag 5 ---
**title:** Sniper-tax calibration for ~250ms blocks plus JIT-LP launch guard
**kind:** upgrade
**description:** Zora-style 99%-to-base decay parameterized in 'seconds' is wrong on an Arbitrum-stack L2 with ~250ms blocks — snipers land in the first 2-4 blocks, so calibrate the decay in blocks since first swap (not pool initialization, or bots wait out the timer before liquidity arrives), e.g. exponential decay over ~200-400 blocks (50-100s), buys only, floor at base fee. Route the tax to the POL bid wall rather than to LPs so sniping literally funds the floor under later buyers. Close the side door: snipers who can't buy will JIT-LP the launch instead to farm the 99% fees — add OpenZeppelin's LiquidityPenaltyHook pattern (afterAddLiquidity/afterRemoveLiquidity with a withhold-fees-if-removed-within-N-blocks penalty, penalty donated to remaining LPs) during the launch window. All of this is beforeSwap fee-override plus audited OZ components, so it belongs in v1.
**impact:** medium
**effort:** small

--- Eintrag 6 ---
**title:** Per-block anti-sandwich price bands (truncated-oracle-style)
**kind:** upgrade
**description:** Retail entering a memecoin ETF via a one-click zap is prime sandwich food; add OpenZeppelin's AntiSandwichHook mechanic to the canonical pool: the hook checkpoints pool state at the first swap of each block and enforces that buys within the block execute no better than the block-start price, which makes the atomic backrun leg of a sandwich unprofitable. Alternatively (cheaper) enforce a max tick displacement per block and revert swaps beyond it. Decide where the captured 'would-have-been-better execution' delta goes — donate it to LPs or sweep it to the POL wall; OZ's implementation leaves this as the integration point. Note the trade-off: it worsens execution for benign large buyers inside a volatile block, so pair it with the NAV mint/redeem path (idea 2) which gives large flow a better venue anyway. Small effort because the hard code is already written and audited.
**impact:** medium
**effort:** small

--- Eintrag 7 ---
**title:** donate() basket income to canonical-pool LPs, with JIT-donation defense
**kind:** upgrade
**description:** The vault sits on 8 memecoins that throw off income (reflection/tax tokens, airdrops to holders, LP-locked reward streams) plus zap-router fees — periodically convert to ETH/mETF and stream to in-range LPs of the canonical pool via PoolManager.donate(), making LPing mETF/ETH structurally yield-bearing without token emissions; this is the Prism idea (LP fees to holders) inverted (basket yield to LPs) and is a real differentiator for bootstrapping depth on a brand-new chain. Two sharp edges: donate() pays only the liquidity in range at the moment of donation, so predictable large donations get JIT-sniped — donate in small amounts on unpredictable ticks (e.g. triggered pseudo-randomly from afterSwap once a threshold accrues) or trickle via many tiny donations; and donations move nothing to out-of-range LPs, so document that the yield accrues to active liquidity by design. Cheap to build: an accrual accumulator plus a donate call inside an existing unlock.
**impact:** medium
**effort:** small

--- Eintrag 8 ---
**title:** Zora-style multi-hop fee conversion in a single unlock
**kind:** upgrade
**description:** Fees will accrue in awkward denominations — mETF, ETH, and dust in 8 constituent tokens from zap rounding and rebalances. Copy Zora's hook pattern: inside one PoolManager unlock, swap all accrued fee balances hop-by-hop across the constituents' v4 pools into ETH (flash accounting nets everything to one settlement, no intermediate transfers), then split the ETH between mETF buyback (burn or POL wall) and the LP donate stream. Because all 8 constituent pools live on the same v4 PoolManager singleton on Robinhood Chain, an 8-leg conversion is one transaction with a handful of token transfers total — this is the concrete gas payoff of v4 vs a v2/v3-router design. Trigger it permissionlessly with a small caller reward so keepers run it, rather than trusting a bot. Fits v1.5 alongside fee capture.
**impact:** medium
**effort:** medium

--- Eintrag 9 ---
**title:** 8-leg zap: slippage atomicity, ratio tolerance, and non-v4 constituents
**kind:** gap
**description:** Gas is the non-problem (8 v4 swaps in one unlock plus vault deposit is roughly 1.5-2M gas — cents on an Arbitrum-stack L2); the real gaps are execution semantics. First, exact pro-rata deposits force exact-output swaps on 8 thin pools, and one leg blowing its slippage limit reverts the whole zap — give the vault a deposit tolerance band (accept ±X% off target weights, mint against the worst-ratio leg, refund or credit dust) so zaps use exact-input swaps and degrade gracefully. Second, per-leg slippage on $250k pools compounds: a $10k zap moves each leg meaningfully, so the frontend must quote true all-in NAV impact, and the ZapRouter needs a global minSharesOut, not just per-leg limits. Third, governance can vote in a coin whose liquidity lives on some non-v4 venue or a different fee tier — make 'canonical v4 pool with $250k+ liquidity ON v4 specifically' an explicit candidate criterion, or the zap and the future async mint path both break. Zap exits have the same issues mirrored, plus the risk that a constituent turns out to have transfer taxes or blocklists — screen for token behavior (fee-on-transfer, pausable, blacklistable) in candidate criteria.
**impact:** high
**effort:** medium

--- Eintrag 10 ---
**title:** Hookless vampire pools bypass every hook feature — make NAV depth the moat, not the tax
**kind:** gap
**description:** mETF is a permissionless ERC-20, so day one someone deploys a hookless mETF/ETH pool (or a pool on another DEX) where snipers dodge the launch tax, sandwich bots dodge the bands, and volume dodges your fee capture — Zora and Flaunch tolerate this because their hooked pool is where the mint liquidity lives, and you must engineer the same gravity. Concretely: seed 100% of POL only in the canonical pool, point the ZapRouter and all frontend flow at it, route buyback/donate yield only to its LPs, and — decisively — the NAV-priced mint/redeem (idea 2) exists only there, so the canonical pool is always the deepest and best-priced venue and vampire pools become its satellites, arbed back to it. Accept that the sniper tax only governs your pool's launch window: mitigate by not pre-announcing the exact pool-creation block and seeding initial liquidity in the same transaction as pool initialization. Document this threat model now; it changes which features are 'security' (none — they're all economics) vs 'moat'.
**impact:** high
**effort:** small

--- Eintrag 11 ---
**title:** Rebalance telegraphing: 48h timelock + Dutch auction on an illiquid chain is a front-running gift
**kind:** gap
**description:** A 48h timelock publicly announces 'the vault will buy coin X and sell coin Y', and on a chain this young the incoming memecoin's $250k pool will be pre-pumped by front-runners who then sell into the vault's auction — the vault systematically buys tops and sells bottoms. Reserve's Folio Dutch auctions work because mainnet has deep arb capital competing to fill them; Robinhood Chain has neither the arbitrageurs nor the depth yet, so auctions may clear far off fair value or not at all. Mitigations: randomize the execution start within a window after the timelock expires; run the auction as a series of small chunked lots over hours (TWAP-like) rather than one clearing event, with each lot's limit price bounded by the constituent pool's truncated-oracle price from idea 3; cap rebalance size per round (the existing 20% cap helps); and let the hook's POL/fee income absorb part of the rebalance internally (sell the outgoing coin gradually via the multi-hop fee-conversion path). Also define the failure mode: if an auction doesn't fill within its window, weights stay stale rather than force-clearing — encode that explicitly.
**impact:** high
**effort:** medium

--- Eintrag 12 ---
**title:** v1/v2/v3 sequencing with an in-hook circuit breaker (hooks are immutable per pool)
**kind:** gap
**description:** A pool's hook address is fixed forever at initialization, so you cannot patch ETFFeeHook by redeploying — any 'upgrade' means a new pool and a liquidity migration, and any bug is permanent unless the hook itself contains a degrade path. Build a guardian-controlled circuit breaker into the hook from day one: a flag (behind the existing multisig, later governance) that collapses behavior to 'static base fee, no return-deltas, no custom accounting, pure pass-through', so a discovered exploit in the fancy logic can be neutralized without killing the pool. Then sequence by audit-risk budget: v1 = fee-override-only surface (sniper decay, fee capture to bid wall, anti-sandwich via OZ AntiSandwichHook, launch JIT-LP guard) — no return-delta permissions at all, which keeps the auditable novel code under ~500 lines on OZ bases; v2 = NAV-aware fees + POL NAV wall + donate stream + multi-hop conversion (adds the internal NAV oracle, still no custom swap accounting); v3 = async NAV mint/redeem, gated on a full audit plus invariant-fuzzing campaign, because Bunni proves audited custom-accounting hooks still die to one rounding edge. Critically, request only the hook-permission flags each version needs — since permissions are encoded in the deployed hook address, v1 literally cannot have a return-delta bug if the address doesn't carry those flag bits; mine the v1 address without them.
**impact:** critical
**effort:** small
