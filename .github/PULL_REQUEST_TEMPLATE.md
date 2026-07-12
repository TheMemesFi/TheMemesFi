## What changed

Describe the smallest user-visible or protocol-visible change.

## Why

Explain the problem and the chosen trust or security tradeoff.

## Verification

- [ ] Contract tests pass
- [ ] Reward-bot tests pass when affected
- [ ] Website tests and build pass when affected
- [ ] No secret, private key or real-funds workflow was added
- [ ] No CI or Codex path can sign, broadcast, deploy or move real assets
- [ ] Public copy remains explicit that mETF is externally unaudited, not backed and not a regulated ETF
- [ ] Token-specific dust stays accounted and can only carry into the next completed
      cycle for the same token
- [ ] Live runtime changes preserve the required redacted HTTPS alert path and stop
      fail-closed when alert delivery is unavailable

## Security impact

List changed fee paths, custody, permissions, external calls and failure modes.
Write `None` only when none of those surfaces changed.
