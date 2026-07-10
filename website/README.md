# mETF wallet

Typed React/Vite wallet for the Phase-0 mETF deployment. It uses the injected EIP-1193 wallet directly through viem and intentionally contains no fallback deployment, quote, NAV or balance values.

## Local checks

Requires exactly Node 24.18.0 and npm 11.16.0, as pinned in `package.json`.

```bash
npm ci
npm test
npm run build
npm run dev
```

The app loads `/deployments/46630.json` by default. Override only the path with `VITE_METF_RECEIPT_URL`; the JSON must pass the strict `metf.phase0.deployment` schema in `src/config.ts`. Each of the five infrastructure entries is an exact `{ address, codehash }` object. The app records live runtime evidence for all eight project and five infrastructure contracts, then gates only the capability being used:

- In-kind core: BasketVault, mETF, GenesisEscrow, LiquidityLock, LiquiditySeedEscrow and PositionManager.
- Zap: in-kind core plus ZapRouter, FeeCollector and the finalized, authority-renounced route-hash binding. ZapRouter itself revalidates its immutable v2/v3 dependencies during execution.
- Canonical-pool buy: in-kind core plus FeeHook, FeeCollector, PoolManager, UniversalRouter and the canonical-pool binding. Native-ETH buys do not depend on Permit2.
- Canonical-pool sell: mETF, FeeHook, FeeCollector, PoolManager, UniversalRouter, Permit2 and the canonical-pool binding. This independent exit does not depend on BasketVault, GenesisEscrow, LiquiditySeedEscrow, LiquidityLock, PositionManager or ZapRouter.

Quoter is verification telemetry because this UI never calls it directly. Its mismatch cannot disable in-kind, Zap or pool execution. Every wallet submission re-reads the selected capability before constructing execution or approval transactions.

Quotes come only from the HTTPS endpoint bound into that deployment receipt. In normal, verified `Finalized` state, buy and sell require complete, unsplit canonical-pool and Zap quotes for the same chain, route hash, pool ID, input, block and timestamp. In `Recovery`, sell permits exactly one complete Zap-out quote because no launch pool was finalized; buy remains disabled and the missing pool is labeled explicitly rather than fabricated. If Genesis/core verification degrades while the deployed pool path remains independently verified, the app enters an explicit exit-only mode and accepts exactly one fresh pool-sell quote; it requires neither Zap evidence nor basket/NAV market telemetry. Market evidence, when present, must state whether executable ETH exit includes the project fee. Quotes are stale after 15 seconds or 200 blocks. The service never supplies trusted pool calldata: the app locally encodes the exact receipt-bound v4 PoolKey and exact-input actions. Sell approvals use exact amounts and the same selected-capability gate; after any ERC-20/Permit2 approval, the app requires a fresh quote and confirmation before execution. In-kind redeem is quoted directly from `BasketVault.previewRedeem`, applies a floor-rounded 3% haircut to each independent contract minimum, includes an RPC gas estimate and has no ETH-quote dependency.

Writes are also bound to Genesis state: buys and canonical-pool sells require `Finalized`; in-kind redeem and Zap-out additionally remain available in `Recovery`. A Vault mint pause blocks Zap-in but never blocks buying existing mETF through the canonical pool.

Visual references and implementation constraints are recorded in `DESIGN-SPEC.md`; the PNGs under `design/` are design references and are never shipped as UI.
