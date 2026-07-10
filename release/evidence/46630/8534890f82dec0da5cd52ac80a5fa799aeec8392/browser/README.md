# mETF wallet browser evidence

Source commit: `8534890f82dec0da5cd52ac80a5fa799aeec8392`

Result: **50/50 passed** — 25 deterministic wallet/product flows on both the
1440 × 1100 desktop project and the 390 × 844 mobile project.

The matrix covers wallet connection, wrong chain, RPC outage, quote freshness,
both Pool/Zap buy winners, both Pool/Zap sell winners, approvals and mandatory
requote, in-kind redemption, every Genesis state, Refund, Recovery, pause,
quarantine, deferred claims and the degraded independent pool exit. Every case
also gates console/page/resource/HTTP failures, horizontal overflow and Axe
`serious`/`critical` findings. No real wallet, RPC or chain transaction is used.

Contents:

- `playwright-report/index.html` — complete Playwright HTML report with its
  content-addressed screenshot attachments.
- `test-results/` — the 50 per-case screenshots.

Reproduce from the repository root:

```bash
cd website
npm ci
METF_E2E_EVIDENCE_DIR=../release/evidence/46630/8534890f82dec0da5cd52ac80a5fa799aeec8392/browser npm run test:e2e
```

The evidence run used local Node 24.14.0/npm 11.9.0 and emitted the expected
engine warning because the release boundary pins Node 24.18.0/npm 11.16.0. The
exact pinned-toolchain rerun remains part of the clean-clone release gate.
