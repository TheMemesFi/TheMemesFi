# The Memes Direct Reward Bot

Production-oriented Node 24 runtime for the trusted Direct Reward v1 model. It indexes
mETF holders, verifies ten fixed Robinhood-chain DEX routes, measures actual purchased
outputs and sends deterministic pro-rata rewards through `DirectBatchPayout`.

## Runtime behavior

- polls every three seconds, but reads only new finalized mETF blocks;
- stores a reorg-safe holder cursor and reconciles every snapshot balance at its exact block;
- checks a reward cycle every 30 minutes and waits below the configured WETH threshold;
- requires two independent production RPCs in live mode;
- quotes all ten routes twice over 30 seconds before opening a cycle and rechecks all
  ten immediately before every individual purchase request;
- binds one v2, eight v3 and one v4 route with codehash, pool, fee, hook, impact,
  slippage, reverse-route, deadline and input caps;
- uses actual final receipt-bound token balance deltas, never expected quote outputs;
- creates address-sorted pro-rata batches with at most 32 recipients;
- persists cycle state, signed raw transactions, nonces, hashes and canonical receipts
  before advancing; an unknown transaction is never blindly replaced;
- carries only token-specific integer dust into the next completed cycle;
- keeps dust from removed routes in a bounded private registry and restores it only if
  the identical token later returns;
- clears a remaining allowance after a safely classifiable failure; unresolved/reorged
  transactions stop for incident review;
- probes a required independent HTTPS alert webhook before runtime work, sends only
  redacted retry/failure/recovery events, and stops if delivery fails;
- keeps signing disabled unless every explicit live gate is present.

The operator, snapshot and token selection remain trusted. This is not a claim system,
not a backing or redemption mechanism, and not guaranteed automation.

## Verify

```sh
npm ci
npm run verify
npm audit --audit-level=high
```

The suite covers more than 1,000 indexed holders and one complete controlled 700-holder
rehearsal: two independent Transfer-history replays, a reconciled snapshot, ten typed
v2/v3/v4 purchases, a crash after five actual-delta recordings, restart, 220 batches,
7,000 transfers, exact dust and completion reload. It also covers dual-RPC disagreement,
30-second stability, exact calldata, two-cycle dust, allowance resets, raw-transaction
recovery, private atomic state and fail-closed alert delivery. The Foundry package
separately rehearses all ten real routes on a pinned local fork.

## Safe configuration

Copy `.env.example` only as a reference; the process does not automatically load an
`.env` file. Dry-run is the default. Starting even in dry-run requires the later
onchain-verified mETF address, creation block, canonical mETF pool exclusions, operator
address and deployed `DirectBatchPayout` runtime hash.

```sh
npm run audit   # one read-only scan/plan attempt; never signs
npm start       # continuous 3-second / 30-minute service
```

Live mode additionally requires:

- exact `REWARD_BOT_LIVE_ACK=ENABLE_THE_MEMES_REWARD_BOT_MAINNET_4663`;
- two independent non-public HTTPS RPC providers;
- explicit gas, fee, value and WETH caps;
- an absolute private state directory outside the repository;
- a dedicated HTTPS alert webhook without URL userinfo; failed delivery stops the runtime;
- an external 0600 single-link secret file whose derived address equals the configured
  operator.

The first live start requires the operator's WETH balance to be exactly zero on the
dual-RPC finalized baseline. If an existing runtime already controls funds, restore its
private audited ledger instead of creating a fresh state directory.

Never paste or commit a private key or seed phrase. The live secret file is a later
Operations handoff and is not used by CI, tests, the website or the read-only audit.
The complete host/start/recovery boundary is in [`OPERATIONS.md`](./OPERATIONS.md).

## Operational scale

For 700 eligible holders, ten tokens require 220 bounded payout transactions
(`10 × ceil(700 / 32)`) and 7,000 ERC-20 transfers. The runtime starts only when its
conservative gas reserve is at least 1.2× the bounded estimate and the required reserve
does not exceed 20% of the WETH cycle budget. A failed economic gate means “wait”, not
“send anyway”.
