# Launch checklist — The Memes Direct Reward v1

Operative Kurzfassung von [`MASTERPLAN.md`](./MASTERPLAN.md). Ein Haken ist nur mit
aktuellem, content-adressiertem Beleg gültig. Diese Liste autorisiert keine Mainnet-Aktion.

**Evidence-Split:** `[x]` bedeutet ausschließlich, dass der deterministische Repository-
oder lokale Testgate belegt ist. Ungeprüfte Live-Identitäten, aktuelle Route-Stabilität,
Deployment, echte Operations, Legal und Founder-Signaturen bleiben separat `[ ]`.

Lokaler Stand vom 12. Juli 2026: Bot-Typecheck plus 103 Tests; 30 hermetische Contract-
Tests, 10.000-run Fuzz und 256×128 Invariants; kontrollierter E2E mit 700 Holdern,
zehn typed Käufen, Crash/Restart, 220 Batches und 7.000 Transfers; reproduzierbare
Creation-/Runtime-Hashes; gepinnter read-only Zehn-Routen-Fork grün. Das ist eine
lokale Generalprobe, aber kein Deployment-, Provider-, Legal- oder Mainnet-PASS.
Der GitHub-Clean-Clone-Gate ist für Commit `5b9d71921ed9ba60550e965cdc7fa60fd31ac5d4`
in [Run 29200248557](https://github.com/TheMemesFi/TheMemesFi/actions/runs/29200248557)
vollständig grün. Das dort erzeugte, erneut heruntergeladene Offline-Bundle ist
`sha256:5cff1166515d4cb178f7b02e6598f1ca230f0a236edbfcfb587fcdd63ccf22a0`.

## Produkt-Pivot

- [x] Tokenname **The Memes ETF**, Ticker **mETF**; kein regulierter ETF.
- [x] Manueller externer Tokenlaunch; kein eigener Token-/Pool-/Hook-/LP-Stack.
- [x] Trusted Operator-Bot statt NOXA-FeeRouter-/Merkle-/Claim-Architektur.
- [x] Keine Dev-Revenue; Round-Funding wird in zehn gleiche WETH-Inputs geteilt.
- [x] Tatsächlich gekaufte Outputs werden pro rata direkt an Snapshot-Holder gepusht.
- [x] `DirectBatchPayout` ist non-custodial, immutable und auf 32 Empfänger begrenzt.
- [x] Keine Claim-UX und keine garantierte Reward-Automation.
- [x] Alte v4-/Managed-/Checkpoint-/Claim-/Merkle-Pfade sind historical/non-launchable.

## Externer mETF-Launch

- [ ] Exakte Launchoberfläche und URL live verifiziert.
- [ ] Founder-Sheet bindet Chain `4663`, Zielcontract, Calldata, Wert, Gas und alle Parameter.
- [ ] Founder signiert die Launch-Transaktion selbst; kein Codex-/CI-Broadcast.
- [ ] mETF-Adresse, Creation-Block, Name, Symbol, Decimals und Supply onchain bestätigt.
- [ ] Mint-/Owner-/Admin-/Proxy-/Upgrade-/Pause-/Blacklist-/Tax-Rechte dokumentiert.
- [ ] Kanonische Pools, Pair-Assets, Fees, Restrictions und Handelbarkeit bestätigt.
- [ ] Operator-/Funding-Wallet öffentlich festgelegt.
- [x] Bot enthält keine NOXA-Factory-/Locker-/FeeRouter-/Collect-Abhängigkeit.

## Konfiguration und Secrets

- [ ] Production-Config enthält keine Placeholder oder Testadressen.
- [ ] `pollIntervalMs = 3000`, Finalität und Creation-Block fest gebunden.
- [ ] WETH, Mindest-/Maximalbudget, Gasreserve und Zyklus-Cap fest gebunden.
- [x] Harte Impact-, Slippage-, Deadline- und Per-Leg-Input-Caps werden auf jede Route angewandt.
- [x] Live-Signing default-off; Dry-run funktioniert ohne Key.
- [ ] Operator-Key nur im lokalen OS-Keychain-/Secret-Manager.
- [x] Keine Seed Phrase oder echten Private Keys in Source, CI, Website, Chat, Logs oder Evidence.
- [x] Signer darf nur gebundene Router, Token-Approvals und `DirectBatchPayout` aufrufen.

## Drei-Sekunden-Holder-Scanner

- [x] Scanner verarbeitet nur neue finalisierte Blöcke.
- [x] Cursor, Blockhash und Logs atomar restart-sicher persistiert.
- [x] Mint, Burn, Self-/Zero-Transfer, Duplikat und leere Range getestet.
- [x] Result-Range-Limits bounded; Rate-Limit/Timeout erzeugt keine Request-Explosion.
- [x] Reorg erkannt, zurückgerollt und reproduzierbar neu aufgebaut.
- [x] Full Rebuild ab Creation-Block stimmt mit inkrementellem State überein.
- [x] Mindestens 1.000 Holder im Last-/Performance-Test.
- [x] Zwei unabhängige Runs erzeugen identische Balances am selben Block.

## Snapshot

- [x] Finalisierter Block, Blockhash, Chain und mETF gebunden.
- [x] Alle Kandidaten per historischem `balanceOf` gegengeprüft.
- [x] Null, Burn, mETF-Pools, Operator und Batchcontract ausgeschlossen.
- [x] Eligible Balances und eligible Supply exakt summiert.
- [x] Mindestens 700 berechtigte Holder getestet.
- [x] Zwei getrennte Caches erzeugen byteidentischen Snapshot.
- [x] Manifest enthält keine Secrets, privaten Daten oder lokalen Benutzerpfade.

## Funding-Ledger

- [x] Nur echte bestätigte WETH-Deltas der Operator-Wallet zählen; ein neues Ledger
  verlangt zusätzlich eine dual bestätigte Null-Baseline.
- [x] Natives ETH ist ausschließlich separates Gasbudget.
- [x] Kein `volume × fee`, UI-Schätzwert oder unbestätigter Transfer als Funding.
- [x] Offene Reservierungen, Kaufinputs, Rest-WETH und Abflüsse doppelfrei bilanziert.
- [x] Mindest-/Maximalbudget sowie 1,2×-/20-%-Gasgate werden technisch erzwungen.
- [x] Keine Dev-/Founder-/Revenue-Abzweigung.

## Zehn Reward-Tokens und Routen

- [x] Genau die zehn versionierten Adressen; keine Duplikate.
- [ ] Je Token Source/Codehash, Proxy/Admin/Owner, Mint/Pause/Blacklist/Tax/Rebase geprüft.
- [x] WETH-Pair, Venue, Factory, Router, Quoter, Pool, Fee und v4-Hook im gepinnten
  read-only Fork geprüft.
- [x] Buy-, Transfer-, Sell- und Batch-Push-Pfade im gepinnten read-only Fork bestanden.
- [ ] Liquidität und für jede Route zugelassener Per-Leg-Input frisch geprüft.
- [x] Freie Manager-Calldata und unbekannte Multihop-Routen technisch unmöglich.
- [x] V2-Adapter für HOODRAT geprüft.
- [x] V4-`PoolKey` und Hook für Index vollständig geprüft.
- [x] Acht V3-Routen mit exakter Pool-Fee geprüft.
- [ ] Wirtschaftliche Manager-Verbindungen offengelegt, soweit bekannt.

## Sichere Käufe

- [x] Codehash-/Pool-/Chain-Recheck ist unmittelbar vor jedem Kauf technisch erzwungen.
- [x] Echte Inputquote, Referenzquote, fee-neutraler v3-Cross-Pool-Vergleich und
  separater Price-Impact-Cap sind implementiert und getestet.
- [x] `amountOutMinimum`, Slippage und kurze Deadline gesetzt.
- [x] Simulation bindet echten Sender, Empfänger, Input und aktuellen State.
- [x] Zehn gleiche WETH-Inputs; nicht teilbarer Wei-Rest transparent.
- [x] Jeder Output nur per finalem Receipt plus Operator-Balance-Delta gemessen.
- [x] Stale Quote, Drift, harter Impact, geringe Liquidität und Gasdefizit stoppen fail-closed.
- [x] Partial Buy bleibt zyklusgebunden und wird nicht auf weniger Tokens umverteilt.
- [x] Keine Best-Execution-, MEV-frei- oder No-Impact-Garantie behauptet.

## Pro-rata-Plan

- [x] `floor(actualBought * holderBalance / eligibleSupply)` als einzige Formel.
- [x] Integer-, Overflow-, Nullamount- und Extremverteilungstests grün.
- [x] Summe je Token niemals größer als tatsächlicher Output.
- [x] Deterministische Sortierung und höchstens 32 Empfänger pro Batch.
- [x] Dust exakt ausgewiesen, zyklusgebunden, nur dem nächsten Zyklus desselben Tokens
  zurechenbar und nicht als Revenue behandelt.
- [x] Tokenwechsel quarantänisiert entfernten Dust bounded, gibt Ersatz-Tokens null Carry
  und stellt Dust nur beim identischen späteren Token wieder her.
- [x] Unerklärter Reward-Token-Zu- oder Abfluss pausiert Accounting und Payouts des Tokens.
- [x] Manifest nach erstem Approval unveränderlich.
- [x] Zwei unabhängige Runs erzeugen identische Amounts und Batches.

## `DirectBatchPayout`

- [x] Kein Proxy, Owner, Admin, Upgrade, Pause, Rescue oder Sweep.
- [x] Kein beliebiger Call, Router, Approval oder Contract-Custody-Pfad.
- [x] `MAX_RECIPIENTS == 32`; Array- und Adressvalidierung fail-closed.
- [x] Transfers nur `transferFrom(msg.sender, holder, amount)`.
- [x] Replay-Key bindet Chain, Contract, Sender, Cycle, Token, Recipients und Amounts.
- [x] Identischer Batch kann nicht zweimal ausgeführt werden.
- [x] Reentrancy-, false/no-return/revert/gasbomb- und Allowance-Tests grün.
- [x] Unit, 10.000-run Fuzz, stateful Invariants und bounded-gas Tests grün.
- [ ] Source, Artifact und Runtime-Codehash exakt verifiziert.
- [x] Lokaler interner Contract-Review hat keine offenen Critical/High-Funde.

## Payout-Executor

- [x] Exakte noch offene Zyklus-Allowance je Token, nie unbegrenzt.
- [x] Approval und jeder Batch vor Broadcast simuliert.
- [x] Intent, Nonce, Tx-Hash, Receipt, Allowance- und Holder-Deltas journalisiert.
- [x] Restart fragt Pending-Tx ab und sendet nicht blind neu.
- [x] Pending/not-found Tx, Receipt-Reorg, Gas-Cap, Tokenrevert und identisches Raw-
  Transaction-Recovery fail-closed getestet.
- [ ] Provider-gemeldete Replacement-Tx und ein vollständiger Live-Tokenpause-Drill.
- [x] Nur final bestätigte Batches als zugestellt markiert.
- [x] Allowance nach Abschluss verbraucht und nach sicher klassifizierbarem Abbruch auf null gesetzt.

## Wertlose Generalprobe

- [x] Lokale Contract-Generalprobe nutzt ausschließlich eine kontrollierte Umgebung und wertlose Mocks.
- [x] Kontrollierte mETF-Transferhistorie mit 700 berechtigten Holdern.
- [x] Zehn typed v2-/v3-/v4-Kaufpfade plus gepinnter realer Zehn-Routen-Fork.
- [x] Scanner, finalisierter Snapshot und zwei byteidentische Replays bestanden.
- [x] Zehn gleiche Inputs, receipt-/balance-delta-gebundene Outputs und kompletter
  Pro-rata-Plan bestanden.
- [x] Alle 32er-Batches, Dust, Restinventar und Allowances in der 700-Holder-Contractprobe bilanziert.
- [x] Erzwungener Tokenfehler, Crash, Restart, Retry und Replayversuch bestanden.
- [x] Gas und Transaktionsanzahl bei 700 Holdern dokumentiert: 220 Batches, 7.000 Transfers.
- [x] GitHub-Clean-Clone-CI prüft den aktiven Direct-Reward-Graph, reproduzierbaren
  Bytecode, Browser/Accessibility und einen abschließend unveränderten Checkout.
- [x] Content-adressiertes repository-only Clean-Clone-Bundle zweimal byteidentisch
  erzeugt, veröffentlicht und nach Download verifiziert; kein Mainnet-Receipt enthalten
  oder behauptet.

## Operations und Monitoring

- [ ] Zwei unabhängige production-taugliche RPC-Pfade für kritische Reads.
- [ ] Alerts für Scannerstillstand, Reorg, Funding-/Gas-/Allowance-/Nonce-Abweichung.
- [x] Redigierte Runtime-Fehler werden in Live-Mode an einen verpflichtenden unabhängigen
  HTTPS-Webhook gesendet; Zustellfehler oder volle Queue stoppen fail-closed.
- [x] Token-/Pool-/Router-/Codehash-/Quote-/Impact-/Liquiditätsdrift erreicht den
  gemeinsamen fail-closed Runtime-Fehler- und Alertpfad.
- [x] Jeder Zyklus stoppt fail-closed bei Capverletzung, unbekanntem Abfluss oder ungeklärter Transaktion.
- [ ] Pause, Resume, Keyrotation, Allowance-Revoke und Incident-Handoff getestet.
- [ ] Separate Operations-Freigabe vor `liveSigningEnabled = true`.
- [x] Keine feste Kauf-, Payout-, 3-Sekunden- oder 24/7-Garantie.

## Website

- [x] Vor Launch ist X das einzige Ziel.
- [x] Offizieller Coin-Link erst nach onchain verifizierter mETF-Identität.
- [x] Keine Wallet, Claim, Swap, Redeem, NAV oder Dashboard.
- [x] Keine Live-Funding-, Holder-, Kauf-, Payout- oder Admin-Daten.
- [x] Kein GitHub-Link und keine weitere Navigation.
- [x] Statische Risk-/Legal- und No-Guarantee-Copy vorhanden.

## Legal und Public Copy

- [ ] Schweizer Counsel-/FINMA-Einordnung für Tokenname, custodial Operator,
  manager-selected Käufe und automatische Dritt-Token-Pushes.
- [ ] Betreiber/Issuer, Zielregionen, Terms, Privacy und Risk Notice vollständig.
- [x] Copy sagt: kein regulierter ETF, kein Backing, NAV, Redeem oder Vermögensanspruch.
- [ ] Copy nennt Operator-, Wallet-, Snapshot-, DEX-, RPC-, Token- und Totalverlustrisiko.
- [x] Copy nennt extern unauditiert.
- [x] Keine Dividende, Yield, passives Einkommen, garantierte Rewards, vollautomatisch,
  trustless, audited, safe, Best Execution, MEV-sicher oder FINMA-approved ohne Beleg.

Bis alle erforderlichen Punkte belegt sind, existiert **kein Launch-Candidate**. Ein
extern erzeugter Token allein bedeutet nicht, dass der Reward-Bot fertig oder sicher ist.
