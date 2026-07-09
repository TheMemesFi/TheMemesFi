# mETF Coin-Scanner

Off-chain automation of the five-layer criteria catalog from [`MASTERPLAN.md`](../MASTERPLAN.md) §5
("Etagen"). One file, no dependencies: macOS system `python3` (3.9+), stdlib only.

```
scanner/
├── scan.py                  # the scanner (all five layers)
├── reports/scan-<date>.json # full machine-readable result per run
├── reports/scan-<date>.md   # human report (TOP 5 + rejections per gate)
└── state/price-history.json # per-run price snapshots (for future momentum)
```

## How to run

```bash
cd scanner
python3 scan.py
```

- Takes ~3–5 minutes (deliberately slow: ≥ 1.25 s between API calls, ≥ 2.6 s against
  GeckoTerminal, automatic backoff on HTTP 429). No API keys needed.
- Writes `reports/scan-<ISO-date>.json` + `.md` and prints the markdown report to stdout.
  Progress/log lines go to stderr, so `python3 scan.py > report.md` works.
- Running twice on the same day overwrites that day's report (idempotent); every run
  appends a price snapshot to `state/price-history.json`.

## What is BINDING, what is ADVISORY, what is TODO

### Binding (a token is only a candidate if ALL of these pass)

| Layer | Check | Threshold (launch-calibrated) | Source |
|-------|-------|-------------------------------|--------|
| 1 | Discovery: every GeckoTerminal pool on network `robinhood` + top ERC-20s by holders from Blockscout, deduped by token address | — | GeckoTerminal, Blockscout |
| 2 | Aggregate DEX liquidity | ≥ $150k | GeckoTerminal `reserve_in_usd`, summed over the token's pools |
| 2 | FDV (fallback: market cap) | ≥ $1M | GeckoTerminal |
| 2 | Oldest pool age | ≥ 5 days | GeckoTerminal `pool_created_at` |
| 2 | 24h volume / liquidity | ≤ 25 | wash-trading plausibility filter |
| 2 | Holder count | ≥ 500 | Blockscout |
| 2 | Not an obvious infra/stock token | symbol denylist (WETH, USDG, USDE, USDC, USDT, DAI, WBTC, …) + name contains "Robinhood Token" (tokenized stocks) | metadata |
| 2 | Contract bytecode exists | `eth_getCode` non-empty | JSON-RPC (mainnet 4663) |
| 2 | **Honeypot sell-simulation** — QuoterV2 buy (WETH→token) then sell (token→WETH) at the working fee tier; sell-revert ⇒ reject, round-trip loss > 30% ⇒ reject | via `eth_call` to QuoterV2 `0x33e8…a9e7` | JSON-RPC |
| 2 | **Holder concentration** — largest single non-pool, non-contract EOA share, normalised against on-chain `totalSupply` | ≤ 35% | Blockscout holders + RPC `totalSupply` |
| 3 | Ranking of survivors: `score = 0.4·pct(liquidity) + 0.3·pct(holders) + 0.3·pct(volume_consistency)` with `volume_consistency = min(vol24h, 2·liquidity)` | percentiles within this run's survivor field | computed |

Thresholds live as constants at the top of `scan.py` (`GATE_*`). They are calibrated for
the young chain (July 2026) and should be tightened as the chain matures.

### Flag (shown prominently, requires manual review, does not auto-reject)

- **Ownership**: `owner()` / `getOwner()` via `eth_call`. Reverts or returns the zero
  address ⇒ "ownerless/renounced" (clean pass). Returns a real address ⇒ **⚠️ OWNED flag**
  — a non-renounced owner may be able to mint/pause/blacklist. Phase-0 rule: an OWNED
  token does not enter the basket without a founder-level review of what the owner can
  actually do (read the verified source on Blockscout).

### Advisory only (never enters the score — MASTERPLAN: cheap signals may brake, never accelerate)

- **Layer 4 socials**: DexScreener token profile (website / twitter / telegram) →
  `has_socials` true/false per survivor. A missing profile is a warning flag for the
  watchdog and a tiebreaker in the appeal window — never a scoring input, because social
  signals can be bought for dollars.
- **Basket diff**: the report compares the scanner TOP 5 against the current Phase-0
  basket. Phase 0 has NO rotation; the diff is information for the weekly report, basket
  changes are founder decisions.

### Implemented this iteration (real, running against the live chain)

- **Honeypot sell-simulation** (`honeypot_simulation`) — QuoterV2 round-trip over plain
  RPC. Verified: CASHCAT round-trip loss = 2.0% (exactly 2× the 1% pool fee ⇒ clean, no
  hidden tax). Catches the common transfer-gating / sell-disabled honeypots. **Documented
  limit**: does not catch tax logic that only triggers on real EOA state-changing transfers
  — a fork-based buy→approve→sell with a funded wallet remains the deeper follow-up.
- **Holder concentration** (`lp_lock_check`) — largest non-pool/non-contract EOA share vs.
  on-chain `totalSupply`, plus burned-supply share. Verified: CASHCAT top EOA = 2.0%,
  VIRTUAL = 1.1% (both clean). **Documented limit**: true v3/v4 LP-NFT-lock verification
  needs the position-NFT owner + a curated locker-contract registry for chain 4663 (none
  public yet); pool/locker holders are excluded heuristically (our pool list + Blockscout
  `is_contract`).

### TODO (documented stubs in `scan.py`, binding once implemented)

1. **Full honeypot fork-sim** — the deeper buy→approve→sell round-trip with a funded test
   wallet via `debug_traceCall` state overrides or a local Anvil fork of the 4663 RPC,
   catching transfer-tax logic the quoter path can't reach.
2. **LP-NFT-lock** — verify the v3/v4 position NFT is held by a burn address or a
   bytecode-verified locker; needs a curated locker-contract registry for chain 4663.
3. **Momentum** (Layer 3) — IMPLEMENTED: 3-week (14–35d window) winsorized log-return
   from `state/price-history.json`, folded into the score (0.35 weight) once every survivor
   has a lookback price; falls back to the no-momentum weighting until then. The catalog basis is Liu/Tsyvinski/Wu.
   Needs ≥ ~21 days of price history; **every run already persists all token prices to
   `state/price-history.json`**, so momentum becomes computable ~3 weeks after the first
   run. Until then the score deliberately has no momentum term (weights sum to 1.0).
4. **Holder-concentration cap** — top-holder share with contracts/lockers/pools excluded.
   Needs holder-list analysis via Blockscout.
5. **Layer 5 tripwires** — 24/7 monitoring (liquidity pulls, owner actions, price
   collapse ⇒ buy-freeze) is not a batch job; it belongs in a separate always-on watchdog
   process that reuses this file's gate functions.
6. **"Nativeness" check** — the gates are mechanical; bridged non-meme tokens (e.g.
   Virtuals Protocol) can pass them. Phase 0 is native-memes-only by founder decision;
   until a bridged-token detector exists, this is a manual review step.

## Known limitations (honest notes)

- **Small universe ⇒ noisy percentiles.** With ~9 survivors the Layer-3 score is coarse
  (MASTERPLAN: "Mini-Universum macht Perzentil-Ranking zu Rauschen"). Scores are only
  meaningful relative to a single run — do not compare score values across runs.
- **GeckoTerminal caps `/pools` at 10 pages (200 pools).** Today the chain has ~200
  indexed pools, so coverage is complete; when the chain outgrows this, switch discovery
  to `new_pools` + per-token pool endpoints or on-chain pool-created event scanning
  (the Layer-1 "lückenlos" requirement).
- **Liquidity figures are GeckoTerminal snapshots**, not the time-weighted TWAL the
  catalog ultimately wants. TWAL needs the same stored history as momentum.
- Pool **age ≠ token age** (a token can be older than its oldest indexed pool).

## Weekly ops (Phase 0)

1. **Monday (or any fixed weekday): `python3 scan.py`**, commit `reports/` + `state/`.
   Regular runs matter — they build the price history that unlocks momentum.
2. Read the **"Abgleich mit aktuellem Phase-0-Korb"** section:
   - All 5 basket coins still passing all gates? If one fails (e.g. liquidity collapsed,
     vol/liq exploded): that is a **tripwire event** → consider buy-freeze
     (quarantine = freeze only in Phase 0) and investigate same day.
   - New tokens in the mechanical TOP 5? Watchlist material for Phase 1 — not an
     automatic basket change.
3. Check the **flag section** (OWNED contracts, missing socials) for anything new.
4. Feed the numbers into the weekly "Vault-Report" (MASTERPLAN §9: holdings, counter,
   proof links).
5. Before ANY basket decision: manually cover the TODO checks (honeypot sim, LP lock,
   holder concentration) — the scanner explicitly does not decide these yet.

## Result of the first real run (2026-07-09)

9 of 380 discovered tokens passed all hard gates. Mechanical TOP 5:
CASHCAT, ARROW, VIRTUAL⚠️, DIH, JUGGERNAUT — vs. the founder-curated Phase-0 basket
(CASHCAT, DIH, ARROW, MARIAN, 4663). All 5 basket coins pass every gate; MARIAN (#6) and
4663 (#8) are outscored on liquidity/holders by VIRTUAL (bridged platform token, OWNED
flag, would fail a nativeness check) and JUGGERNAUT (native meme, clean profile —
legitimate Phase-1 watchlist candidate). Full details: `reports/scan-2026-07-09.md`.
