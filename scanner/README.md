# mETF Discovery- und Admission-Scanner

Off-chain automation of the five-layer criteria catalog from [`MASTERPLAN.md`](../MASTERPLAN.md) §5
("Etagen"). Python 3.9+, ausschließlich Standardbibliothek.

> **Launch-Regel:** `discovery` ist immer unverbindlich. Nur `admission` erzeugt einen
> Deployment-gebundenen Receipt. Fehlende kryptografische Beweise bleiben immer
> `UNKNOWN`: insbesondere dürfen archivierte `ownerOf`-/`positions`-/`balanceOf`-/
> `slot0`-Calls weder LP-Lock noch TWAL auf `PASS` setzen. Der aktuelle 24h-TWAL-Pfad
> besitzt noch keinen stateRoot-gebundenen, protokollakkumulierten Vollbeweis. Daher
> ist noch kein Receipt `launchable`.

```
scanner/
├── scan.py                  # expliziter Dispatcher: admission oder discovery
├── metf/                    # fail-closed Admission-Core + RPC-/Receipt-Belege
├── watch.py                 # Layer-5 watchdog (24/7 tripwire monitoring, detection-only)
├── reports/scan-<date>.json # full machine-readable result per run
├── reports/scan-<date>.md   # human report (TOP 5 + rejections per gate)
└── state/price-history.json # per-run price snapshots (for future momentum)
```

## How to run

Unverbindliche Discovery:

```bash
python3 scanner/scan.py discovery
```

Deployment-gebundene Admission (erst nach Task10-Deployment-Receipt):

```bash
python3 scanner/scan.py admission --chain 4663 --block 12345678 \
  --tokens config/admission-4663.json --out scanner/evidence/run-001
```

- Takes ~3–5 minutes (deliberately slow: ≥ 1.25 s between API calls, ≥ 2.6 s against
  GeckoTerminal, automatic backoff on HTTP 429). No API keys needed.
- Writes `reports/scan-<ISO-date>.json` + `.md` and prints the markdown report to stdout.
  Progress/log lines go to stderr, so `python3 scan.py > report.md` works.
- Running twice on the same day overwrites that day's report (idempotent); every run
  appends a price snapshot to `state/price-history.json`.

## Was ist bindend?

Nur der explizite Admission-Pfad ist bindend. Er prüft content-addressed Task10-/Task11-
Artefakte, Git-Provenance, blockgepinnte RPC-Antworten und berechnet Gate-Status aus den
archivierten Rohbelegen neu. Ein fehlendes oder `UNKNOWN` Gate blockiert den Launch.
Jeder Snapshot- und Bestätigungsblock wird aus dem vollständigen Nitro/Ethereum-Header
neu gehasht. Erst danach bindet der Scanner `stateRoot`, `mixHash` und Robinhood Nitros
`l1BlockNumber` (Bytes 8–15 des `mixHash`) an den beworbenen Block-Hash.

Die folgenden Abschnitte beschreiben den älteren Discovery-Report und sind **nicht bindend**.

### NOXA-Verträge ohne Explorer-Source

Für NOXA-Token und den gemeinsamen Robinhood-LP-Locker akzeptiert Admission keinen
Explorer-Namen als Beweis. Der Scanner archiviert stattdessen den exakten
stateRoot-gebundenen Runtime-Code, das SHA-256-gepinnte NOXA-Frontend-ABI und zwei
content-addressed Semantik-Receipts. Der konvergente EVM-Fixpoint muss jeden
Dispatcher-Einstieg, jeden `SSTORE` und jeden externen Call erfassen. Token dürfen nur
die drei ERC-20-Schreiber besitzen; der Locker darf weder NFT-Transfer noch
Liquiditätsabbau, Proxy, `delegatecall`, `create` oder `selfdestruct` erreichen. Jede
Abweichung wird `UNKNOWN`/`FAIL`, niemals stillschweigend `PASS`.

### Legacy-Discovery-Filter (NON-BINDING)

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
| 2 | **Honeypot sell-simulation** — QuoterV2 buy then sell at the working fee tier; **sell-revert ⇒ hard reject**. High round-trip loss ⇒ **FLAG only** (candidate-only fork follow-up; kein Admission-Beweis) | `eth_call` to QuoterV2 + `contracts/test/fork/Task12CandidatesFork.t.sol` | JSON-RPC / fork |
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

### TODO im Legacy-Discovery-Pfad

1. **LP-NFT-lock** — verify the v3/v4 position NFT is held by a burn address or a
   bytecode-verified locker; needs a curated locker-contract registry for chain 4663
   (none public yet — the one remaining check blocked on external infrastructure).
2. **"Nativeness" check** — PARTIAL: a curated denylist (`NON_NATIVE_ADDRS` /
   `NON_NATIVE_SYMBOLS`, e.g. VIRTUAL, PEPE, DOGE) now flags known bridged/multichain
   tokens and removes them from the basket TOP-5 recommendation (Phase 0 = native-only).
   Full bridge-provenance detection (creator = bridge/gateway contract) still needs a
   curated bridge-contract registry for chain 4663 — same gap as LP-NFT-lock.

Note: **momentum (Layer 3)**, **holder concentration (Layer 2)**, **Layer 5 tripwires**
(`watch.py`), der **candidate-only Fork-Test**
(`contracts/test/fork/Task12CandidatesFork.t.sol`) und eine **partial nativeness check**
existieren in Discovery/Watchdog. Das ist kein Launch-Beleg. Admission bleibt blockiert,
solange LP-Custody/-Bewertung und 24h-TWAL nicht vollständig stateRoot-/protokollgebunden
reproduziert werden können.

## Known limitations (honest notes)

- **Small universe ⇒ noisy percentiles.** With ~9 survivors the Layer-3 score is coarse
  (MASTERPLAN: "Mini-Universum macht Perzentil-Ranking zu Rauschen"). Scores are only
  meaningful relative to a single run — do not compare score values across runs.
- **GeckoTerminal caps `/pools` at 10 pages (200 pools).** Today the chain has ~200
  indexed pools, so coverage is complete; when the chain outgrows this, switch discovery
  to `new_pools` + per-token pool endpoints or on-chain pool-created event scanning
  (the Layer-1 "lückenlos" requirement).
- **Liquidity figures are GeckoTerminal snapshots**, nicht der bindende TWAL. Sparse
  RPC-Samples zählen ausdrücklich nicht als 24h-Beweis; Admission benötigt vollständige,
  stateRoot-gebundene Protokollakkumulatoren oder einen äquivalenten kryptografischen Replay.
- Am gepinnten Block `5,932,200` beweist der v3-Oracle-Ring selbst die Blockade:
  CASHCAT deckt `32,724 s`, DIH `959 s`, MARIAN `144 s`, 4663 `30 s` und die
  kanonische USDG/WETH-Referenz `11,780 s` ab — jeweils weniger als `86,400 s`.
  `increaseObservationCardinalityNext` ist read-only als permissionless simulierbar,
  erzeugt aber keine rückwirkende Historie; bis zu echter 24h-Abdeckung bleibt TWAL
  `UNKNOWN`.
- Pool **age ≠ token age** (a token can be older than its oldest indexed pool).

## Weekly ops (Phase 0)

1. **Monday (or any fixed weekday): `python3 scanner/scan.py discovery`**, commit `reports/` + `state/`.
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
5. Vor einem Launch muss ein Admission-Receipt alle Pflicht-Gates mit Scanner-eigenen,
   reproduzierbaren Belegen bestehen. Manuelle oder selbst geschriebene PASS-Angaben zählen nicht.

## Result of the first real run (2026-07-09)

9 of 380 discovered tokens passed all hard gates. Mechanical TOP 5:
CASHCAT, ARROW, VIRTUAL⚠️, DIH, JUGGERNAUT — vs. the founder-curated Phase-0 basket
(CASHCAT, DIH, ARROW, MARIAN, 4663). All 5 basket coins pass every gate; MARIAN (#6) and
4663 (#8) are outscored on liquidity/holders by VIRTUAL (bridged platform token, OWNED
flag, would fail a nativeness check) and JUGGERNAUT (native meme, clean profile —
legitimate Phase-1 watchlist candidate). Full details: `reports/scan-2026-07-09.md`.
Diese Aussage gilt ausschließlich für den unverbindlichen Legacy-Discovery-Report.
