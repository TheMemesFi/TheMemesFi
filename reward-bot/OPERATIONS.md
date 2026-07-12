# Direct Reward bot operations handoff

This runbook prepares an operator-controlled deployment. It does not authorize the
mETF launch, a contract deployment, live signing, a purchase, an approval or a payout.

## Runtime boundary

The static website may run on Vercel. The reward bot may not: its three-second scanner,
private state and transaction recovery require one always-on host with durable storage.
The host/provider choice is a later Operations gate.

Live mode needs all of these at the same time:

- verified mETF address, creation block and every canonical mETF pool;
- manually deployed and dual-RPC-verified `DirectBatchPayout` address/runtime hash;
- published dedicated operator address;
- two independent production HTTPS RPC providers;
- explicit gas, fee, native-value and WETH caps;
- an absolute private state directory outside the repository;
- a dedicated independent HTTPS alert webhook without URL userinfo; live mode refuses to start without it
  and stops if delivery fails or its bounded queue fills;
- an external secret-manager-mounted key file owned by the runtime user, mode `0600`,
  one link, no newline, and deriving exactly the configured operator address;
- completed Security, Operations, Swiss Legal and Founder approvals.

Never paste the key into chat, an issue, an environment variable, a shell command,
`.env`, CI, Vercel, logs or an evidence bundle.

## Safe first start

1. Start from the exact reviewed commit and locked dependencies.
2. Confirm both RPCs return Chain ID `4663` and the same finalized state.
3. Confirm the dedicated operator has **zero WETH**. A new ledger refuses any nonzero
   WETH baseline; an existing funded runtime must restore its audited private state.
4. Keep `REWARD_BOT_MODE=dry-run` and run `npm run audit`.
5. Review the snapshot, all ten route results, gas economics and every configured cap.
6. Run `npm start` in dry-run and verify the single-process lock plus redacted logs.
7. Configure `REWARD_BOT_ALERT_WEBHOOK_URL` for the separate alert channel. Startup
   sends a bounded probe before scanner/runtime work; never print or commit a private
   webhook token.
8. Only after the separate approvals, mount the operator secret, set the exact live
   acknowledgement and start the same reviewed build in live mode.

The process must be running before the first WETH funding can become eligible. Do not
delete or replace the private state directory to make an accounting error disappear.

## Restart and backup

- Never run two instances against one operator or state directory.
- Back up the entire private state directory atomically, including ledger history,
  cycle state, transaction journals and the runtime lock incident records.
- If a transaction is unresolved, keep the service stopped until its exact hash,
  nonce and canonical receipt are known. Only the persisted identical raw transaction
  may be rebroadcast within the bounded retry policy.
- A key rotation starts with a stop, pending-nonce review and allowance-zero checks.
- The secret file and provider credentials are not part of a state backup.

## Token-set changes

Change the ten-route config only between completed cycles and review it as a new
version. Removed-token dust stays in the bounded private dust registry and must still
equal the operator balance. Replacement tokens start with zero carry. Reintroducing an
old token restores only its own tracked dust.

## Stop conditions

Stop economic calls on any RPC disagreement, reorg, source/admission expiry, codehash
or pool drift, route instability, simulation failure, impact/slippage/input/gas breach,
unknown balance or allowance movement, nonce ambiguity, unresolved transaction, or
snapshot/inventory mismatch. Follow
[`../docs/reward-v1/MONITORING-RUNBOOK.md`](../docs/reward-v1/MONITORING-RUNBOOK.md)
before resuming.
