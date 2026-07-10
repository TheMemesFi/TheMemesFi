# mETF wallet design inventory

Approved visual references:

- Desktop primary screen: `design/metf-wallet-desktop.png` (1505 × 1045).
- Mobile responsive screen: `design/metf-wallet-mobile.png` (852 × 1846).

These images define the product shell and density. All wallet controls and text remain code-native; the images are references only and are never rendered as UI.

## Visual system

- Canvas: near-black navy `#020a13`; raised regions `#07121f`; control fill `#101a27`.
- Borders: thin slate `#283748`; separators `#344150`; no glow, shadow-heavy cards or decorative gradients.
- Text: primary warm white `#f3f1ed`, secondary `#9699a0`, disabled `#6f737a`.
- Accents: route/selection lime `#d7ed48`; risk/action coral `#ff674c`; muted success `#a8c74a`.
- Corners: restrained 6–8 px radii. Panels are squared work surfaces, not floating cards.
- Typography: system sans for product text, `ui-monospace` for addresses, hashes and numeric evidence. Chrome labels are 12–14 px; primary controls 15–18 px; section titles 16–20 px.
- Spacing: 4/8/12/16/20/24/32 px scale. Desktop has a 72 px header and a 60/40 transaction-to-status grid. Mobile collapses to one bordered surface, transaction first and portfolio second.
- Motion: only brief state transitions and quote-loading feedback; disabled when `prefers-reduced-motion` is set.

## Approved copy and hierarchy

Header: `mETF`, `UNAUDITED`, chain/wallet state, `Connect wallet`.

Primary tabs in this order: `Buy`, `Sell to ETH`, `Redeem in kind`. The active tab has a lime underline. Buy and sell show complete, unsplit `Canonical v4 pool` and `Zap` route rows. Redeem-in-kind is its own emergency exit and never waits for ETH quotes.

Cost labels: `Project fee`, `LP fee`, `Underlying fees`, `Price impact`, `Gas`, `Total cost`. Output labels change with the selected action. In-kind output shows expected and 3%-haircut minimum quantities independently for every constituent. A blocking CTA and one terse quote-state line finish the transaction surface.

Portfolio/status: `Portfolio & NAV`, mETF balance, indicative NAV, executable ETH exit, pool market price, premium/discount, five drifted basket exposures in the immutable order CASHCAT, DIH, ARROW, MARIAN, 4663, deferred claims, mint pause, redeem pause and quarantine.

Genesis: one eight-state rail in this exact order: Configured, Open, Committed, Executing, LiquidityPending, Finalized, Refund, Recovery. It shows the actual state without relabeling.

Verification: one disclosure row titled `Verify contracts & addresses`, then eight project contracts, five codehash-bound infrastructure contracts, five constituent tokens, route hash, canonical pool key, receipt provenance and explorer/source links when and only when a schema-valid deployment receipt supplies them.

Permanent bottom risk band (exact public copy):

`UNAUDITED · Foreign-token, liquidity, sequencer and RPC risk · No guaranteed price floor · Project fees are developer revenue, not holder accrual.`

Genesis reserves 1% of participant ETH exactly once. It is earned only after `Finalized`;
`Refund` or `Recovery` returns it pro rata, and Genesis basket execution adds no second Zap fee.

The expanded risk copy also states: in-kind redeem guarantees quantity claims rather than ETH value; early exits can receive better underlying execution than later exits; arbitrage can reflexively move NAV and pool price; an untransferable constituent can create a deferred claim; an untradeable constituent can block ETH Zap-out; Phase 0 never rebalances; and the single-key Guardian remains a risk.

## Component and state inventory

- `AppShell`: header, main workspace, Genesis rail, verification disclosure, sticky risk band.
- `WalletControl`: disconnected, wrong chain, connected and RPC unavailable states.
- `TradePanel`: three tabs, amount input, two-route comparison, cost breakdown, quote evidence and confirmation dialog.
- `RouteRow`: selected, available, stale and unavailable variants.
- `PortfolioPanel`: on-chain values only; unknown values render an em dash and never a fixture. A non-queryable foreign-token balance is explicitly labeled accounting telemetry rather than live balance.
- `BasketExposure`: start weight plus drifted live weight and measured amount per mETF.
- `GenesisRail`: eight states and state-specific user claim/action details.
- `VerificationPanel`: validated receipt values with source links; invalid/missing receipts block all writes.
- `RiskBand` and expanded risk disclosure: permanent and not dismissible.

## Required interaction rules

- Wallet connect requests the injected EIP-1193 provider. Wrong-chain state offers a Robinhood Testnet switch. RPC failure remains distinct from disconnect.
- Quotes are fresh only while age is at most 15 seconds and at most 200 blocks; either boundary being exceeded makes them stale.
- In verified Genesis `Finalized`, buy and sell select the higher complete net output between pool and Zap; no split routing. In `Recovery`, sell accepts exactly one complete Zap-out route and visibly marks the unfinalized launch pool unavailable. If Genesis/core verification is degraded but the deployed pool exit remains independently verified, an explicit exit-only warning accompanies exactly one pool-sell route; Zap and basket/NAV evidence are not fabricated. Missing, extra, stale or wrong-action exception routes remain unavailable.
- Canonical-pool calldata is encoded locally from the receipt-bound PoolKey. A quote service cannot choose the target or commands. Exact-amount ERC-20/Permit2 approvals are separate steps, and execution always requires a newly reviewed fresh quote after approvals.
- Redeem-in-kind depends on vault/account state, not ETH route quotes.
- Buy and canonical-pool sell writes require Genesis `Finalized`; in-kind and Zap-out also remain available in `Recovery`. The gate is independent from quote availability.
- Clicking a write CTA first opens an UNAUDITED confirmation with route, expected/minimum output, every cost class, quote block/time and failure behavior. The app calls the injected provider only after explicit confirmation.
- Runtime verification is direction-specific: in-kind uses the BasketVault commitment graph; Zap adds ZapRouter/FeeCollector/route binding; pool buy adds its shared pool dependencies but not Permit2; pool sell uses only mETF plus the independent pool/Permit2 path and never depends on the Vault/Genesis/Seed/Lock/PositionManager/Zap graph. Quoter is a warning because the UI does not call it directly. The exact selected capability is revalidated before executions and approvals.
- Without a schema-valid receipt, connected account, correct chain, healthy RPC, selected capability and fresh required data, transaction controls stay disabled.

## Responsive/container rules

- At 900 px and above: transaction and portfolio panels share a 60/40 grid; Genesis and verification span both columns.
- Below 900 px: one column with header chain state below the brand/control row; portfolio follows transaction inside the same visual frame.
- Below 560 px: route rows become compact two-column grids, addresses truncate in the middle, and all eight Genesis states remain visible in a legible 4 × 2 rail without hidden horizontal content. The risk band grows vertically without covering content.
- No raster concept image, generic placeholder, invented marketing hero, extra nav, decorative pill set or unapproved card grid is part of the implementation.
