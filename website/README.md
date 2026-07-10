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

The app loads `/deployments/46630.json` by default. A clean checkout intentionally does not contain a release receipt until the full Task-18 testnet rehearsal is complete, so the app must fail closed instead of showing fixture addresses. Override only the path with `VITE_METF_RECEIPT_URL`; the JSON must be a strict `metf.phase0.public-deployment` / `verified-live` receipt. The Task-10 deployment receipt is deliberately quote-pending and is never accepted as the public receipt.

The public receipt content-addresses the exact Task-10 receipt, solc build-info, canonical checkpoint, 8/8 source-verification evidence, live quote-service proof and successful launch-gate attestation. Blockscout binds the deployment block to a finalized `Confirmed on base` transaction; the matching Nitro events then bind the separately reconstructed assertion-end L2 header whose state root verifies all 29 runtime accounts plus the sealed Zap/Genesis storage graph. A merely finalized batch commitment marked `Sent to base` is rejected. The gate runs three random HTTPS challenges (Finalized buy, Recovery sell and degraded pool sell), each no more than 15 seconds old at completion, independently reconstructs every returned L2 blockheader and reruns the committed quote engine against that exact block through the independent RPC. Amounts, routes, market data, execution minima and consensus block-base-fee costs must match exactly. It also carries exactly five ordered tokens, five ordered v2/v3 routes, the v4 and underlying v2/v3 infrastructure codehashes, the fixed QuoterV2 binding and the quote gas policy. `python3 scripts/validate_public_deployment.py <receipt>` replays those bindings and the attested candidate-to-final transition offline. Each of the five UI infrastructure entries remains an exact `{ address, codehash }` object. The app records live runtime evidence for all eight project and five UI infrastructure contracts, then gates only the capability being used:

The release operator builds those live evidence sets without any wallet signing or broadcast. The only launch-authorizing entry point reruns the checkpoint builder, fetches the Ethereum/Sepolia confirmation receipt, executes three new random HTTPS challenges, immediately runs the final validator and writes one content-addressed gate attestation:

```bash
METF_ATTESTATION_RPC_URL=<independent read-only Robinhood RPC> \
METF_L1_RPC_URL=<read-only Ethereum-or-Sepolia RPC> \
python3 scripts/verify_public_launch.py \
  --receipt release/evidence/<chain>/<commit>/public-deployment-candidate.json \
  --deployment <task10-receipt> \
  --attestation-output release/evidence/<chain>/<commit>/public-launch-attestation.json \
  --final-receipt-output deployments/public/<chain>.json
```

RPC URLs stay in server-side environment variables and are never written into the receipt or browser bundle. The manual `Verify public launch` GitHub Actions workflow is the public CI path: it requires the protected `production` environment, runs the complete release gate first, checks that `github.sha` equals the candidate commit, signs both the attestation and generated final receipt with GitHub's Sigstore-backed artifact provenance, and immediately verifies bundle, repository, exact signer workflow and source/signer commit before upload. A candidate is rejected by the browser parser and can never masquerade as `verified-live`.

- In-kind core: BasketVault, mETF, GenesisEscrow, LiquidityLock, LiquiditySeedEscrow and PositionManager.
- Zap: in-kind core plus ZapRouter, FeeCollector and the finalized, authority-renounced route-hash binding. ZapRouter itself revalidates its immutable v2/v3 dependencies during execution.
- Canonical-pool buy: in-kind core plus FeeHook, FeeCollector, PoolManager, UniversalRouter and the canonical-pool binding. Native-ETH buys do not depend on Permit2.
- Canonical-pool sell: mETF, FeeHook, FeeCollector, PoolManager, UniversalRouter, Permit2 and the canonical-pool binding. This independent exit does not depend on BasketVault, GenesisEscrow, LiquiditySeedEscrow, LiquidityLock, PositionManager or ZapRouter.

Quoter is verification telemetry because this UI never calls it directly. Its mismatch cannot disable in-kind, Zap or pool execution. Every wallet submission re-reads the selected capability before constructing execution or approval transactions.

Quotes come only from the `/api/quote` HTTPS endpoint and exact service version, artifact hash and deterministically derived service-identity hash bound into that public receipt. The separate quote-evidence file has its own content hash, so no artifact is required to contain its own hash. The API accepts only same-origin POSTs, a small closed JSON body and the receipt-bound chain, route hash, pool ID and service identity. The server-only engine pins one block, verifies every runtime codehash, quotes all five underlying routes, sizes Zap-in against the current Vault proportions and returns 503 on any partial result. It never accepts an RPC, route or target from the request.

In normal, verified `Finalized` state, buy and sell require complete, unsplit canonical-pool and Zap quotes for the same chain, route hash, pool ID, input, block number, non-zero block hash and timestamp. Zap-in also discloses the five expected token refunds left after proportional minting. In `Recovery`, sell permits exactly one complete Zap-out quote because no launch pool was finalized; buy remains disabled and the missing pool is labeled explicitly rather than fabricated. If Genesis/core verification degrades while the deployed pool path remains independently verified, the app enters an explicit exit-only mode and accepts exactly one fresh pool-sell quote; it requires neither Zap evidence nor basket/NAV market telemetry. Market evidence, when present, must state whether executable ETH exit includes the project fee. Quotes are stale after 15 seconds or 200 blocks. The service never supplies trusted pool calldata: the app locally encodes the exact receipt-bound v4 PoolKey and exact-input actions. Sell approvals use exact amounts and the same selected-capability gate; after any ERC-20/Permit2 approval, the app requires a fresh quote and confirmation before execution. In-kind redeem is quoted directly from `BasketVault.previewRedeem`, applies a floor-rounded 3% haircut to each independent contract minimum, includes an RPC gas estimate and has no ETH-quote dependency.

Writes are also bound to Genesis state: buys and canonical-pool sells require `Finalized`; in-kind redeem and Zap-out additionally remain available in `Recovery`. A Vault mint pause blocks Zap-in but never blocks buying existing mETF through the canonical pool.

Visual references and implementation constraints are recorded in `DESIGN-SPEC.md`; the PNGs under `design/` are design references and are never shipped as UI.

## Vercel deployment

Import the GitHub repository with `website` as the Vercel project root. The
versioned `vercel.json` pins the Vite build and security headers. Keep the
domain registered at Cloudflare and connect it to the Vercel project only after
the production receipt URL and quote-service origin are final.

The quote function remains unavailable until Vercel has both server-only
variables below. During the protected gate, the JSON is the strict non-public
`launch-candidate`; after the gate it may be replaced by the exact generated
final receipt. The browser accepts only that final receipt; no individual
address or hash can be overridden.

```text
METF_PUBLIC_DEPLOYMENT_JSON=<private launch-candidate or generated final receipt>
METF_QUOTE_RPC_URL=<trusted HTTPS Robinhood RPC>
```

Missing, malformed or receipt-drifted configuration deliberately leaves
`/api/quote` at HTTP 503. The Vercel-provided `VERCEL_GIT_COMMIT_SHA` must also
equal the receipt's service version; it is never replaced by a user-authored
value. Neither server variable is exposed through Vite.

Before public launch, add one Vercel Firewall rule for path `/api/quote` and
method `POST`: fixed window, 60 seconds, limit 20, key `ip`, action `deny`.
Export the active rule into the release evidence. This is a launch gate because
one quote deliberately performs several pinned RPC reads.

Search indexing is intentionally disabled before the legal and Founder launch
gates are complete. Removing both the HTML robots directive and
`public/robots.txt` is an explicit launch step, not a build-time default.
