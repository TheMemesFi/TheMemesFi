# Contributing to The Memes Direct Reward v1

The Memes is experimental, externally unaudited software for Robinhood Chain.
Contributions are welcome when they preserve the explicit trust and release boundaries
in `MASTERPLAN.md` and `docs/reward-v1/ARCHITECTURE.md`.

## Start here

Clone the repository and initialize only the pinned dependency used by the active
batch helper:

```sh
git clone https://github.com/thememeetf/TheMemesFi.git
cd TheMemesFi
git submodule update --init -- contracts/lib/forge-std
```

The active implementation has three deliberately separate parts:

- `contracts/direct-rewards` — the immutable, non-custodial 32-recipient batch helper;
- `reward-bot` — holder index, typed route checks, direct pro-rata planning and
  restart-safe execution;
- `website` — the static public landing page.

Run the relevant local gates before opening a pull request:

```sh
cd contracts/direct-rewards && forge fmt --check && forge lint && forge build && forge test
cd ../../reward-bot && npm ci && npm run verify && npm audit --audit-level=high
cd ../website && npm ci && npm test && npm run build && npm run test:e2e
```

## Pull requests

- Keep one pull request focused on one auditable change.
- Update the Masterplan and architecture first when product behavior changes.
- Add a failing regression test before fixing a security or accounting defect.
- Document every new role, custody boundary, external call and failure mode.
- Never commit private keys, seed phrases, wallet exports, RPC credentials or deployment secrets.
- Never add a CI path that signs, broadcasts, deploys or moves real assets.
- Do not describe mETF as backed, redeemable, a regulated ETF, audited, safe or guaranteed.
- Preserve exact token-specific dust accounting; dust is never operator revenue and
  can only be carried into the next completed cycle for the same token.
- Preserve the required redacted HTTPS alert path; live operation must stop when the
  alert channel is unavailable or its bounded queue fills.

Security vulnerabilities must be reported privately through the
[security policy](.github/SECURITY.md), not through a public issue.
