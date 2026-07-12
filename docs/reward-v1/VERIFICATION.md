# The Memes Direct Reward v1 — Implementierungs- und Readiness-Plan

Stand: 12. Juli 2026
Design: [`ARCHITECTURE.md`](./ARCHITECTURE.md)

## Ziel und Grenze

Ziel ist ein manuell extern gestarteter mETF-Memecoin mit einem separaten trusted Bot,
der bestätigte WETH-Funds ab Mindestgröße über zehn gebundene DEX-Routen ausgibt und
die tatsächlich gekauften Reward-Tokens direkt proportional an einen finalisierten
mETF-Holder-Snapshot sendet.

Dieser Plan:

- baut keinen eigenen mETF-, Pool-, Hook- oder LP-Contract;
- integriert keine NOXA-Fee-Collection in den Bot;
- enthält kein Merkle, Root-Publishing oder Holder-Claim;
- enthält keine Dev-Revenue;
- autorisiert keinen Mainnet-Launch oder Mainnet-Broadcast durch Codex oder CI.

## Ehrlicher aktueller Stand

- Der Founder hat den Direct-Reward-Bot-Pivot freigegeben.
- Der lokale Bot-Gate umfasst aktuell Typecheck und 103 Tests für Indexer, Snapshots,
  Funding, typed Routen, Pro-rata-Plan, Signergrenze, Journale, Recovery und Runtime-
  Komposition. Ein grüner lokaler Test ist kein Live-Admission-PASS.
- `DirectBatchPayout` hat lokale Unit-, Fuzz-, Invariant-, adversariale Token- und
  700-Holder-/10-Token-/220-Batch-Tests. Der reproduzierbare Build ist vorbereitet;
  ein Mainnet-Deployment samt Runtime-Verifikation existiert nicht.
- Der opt-in Pinned-Fork-Test kann die zehn aktuell konfigurierten Kauf-/Push-/Sell-
  Pfade read-only gegen einen festen Robinhood-Mainnet-Block prüfen. Die zuletzt
  beobachtete 30-Sekunden-Live-Stabilität war wegen bewegter Routen fail-closed und
  ist deshalb ausdrücklich kein aktueller Kauf-PASS.
- Die statische Landingpage besitzt lokale Unit-, Build-, Browser- und Accessibility-
  Gates, darf aber keinen Bot- oder Launch-PASS vortäuschen.
- Eine kontrollierte integrierte Generalprobe vom Holder-Replay über zehn typed Käufe,
  Crash/Restart und 220 direkte Batches für 700 Holder ist reproduzierbar grün. Ein
  repository-only Clean-Clone-Bundle wurde in GitHub-Run `29200248557` zweimal
  byteidentisch erzeugt, veröffentlicht, erneut heruntergeladen und per Manifest
  verifiziert. Frische provider-, route-, deployment- und operationsgebundene Evidence
  steht weiter aus.
- Es existiert kein Mainnet-Launch-Candidate, Security-PASS oder Legal-PASS.

## Globale Arbeitsregeln

- Erst failing Test/Gate, dann kleinster Produktionsfix.
- Keine Seed Phrase, Private Keys oder echten Secrets in Source, Logs, Chat, CI oder Evidence.
- Dry-run ist Default; Live-Signing ist ein separates, explizites Operations-Gate.
- Keine Audit-, Sicherheits-, Best-Execution-, MEV-, Automatik-, Reward- oder
  Regulatorik-Behauptung ohne aktuelle Evidence.
- Read-only Mainnet-Checks sind zulässig; externe wirtschaftliche Aktionen bleiben aus.
- Historischer v4-/Managed-/NOXA-Merkle-Code kann keinen aktuellen PASS erzeugen.

## Task 1 — Historische Pfade fail-closed quarantänen

1. Release-Gates markieren eigenen Token, v4-Hook, LP, Vault, RewardBuyer, Managed
   Cycles, Checkpoint/Claim und Merkle-Push als historical/non-launchable.
2. Alte Website-, Keeper-, Monitor-, Testnet- und Receipt-Pfade können keinen aktuellen PASS erzeugen.
3. Aktive Package-/Deploy-/CI-Entrypoints zeigen nur `reward-bot`,
   `DirectBatchPayout` und die statische `website`.
4. Öffentliche Copy enthält keine alte Tax-, Backing-, NAV-, Claim- oder Merkle-Story.

**Gate:** Repository-Scan und Clean-Clone-Releasegraph enthalten keinen alten aktiven Pfad.

## Task 2 — Externe mETF-Launch-Admission

Vor jeder Reward-Live-Schaltung bindet read-only Evidence:

- Chain-ID `4663`, echte mETF-Adresse, Creation-Block und Runtime-Codehash;
- Name, Symbol, Decimals, Supply-/Mintrechte, Owner/Admin/Proxy/Upgrade/Pause/Blacklist/Tax;
- kanonische mETF-Pools, Pair-Assets, Fees, Restrictions und Handelbarkeit;
- externe Launch-Transaktion, Receipt, Events und tatsächliche Operator-/Funding-Adresse;
- Unterschiede zwischen Launch-UI, Dokumentation und Live Runtime.

Falls NOXA die Launchoberfläche ist, werden seine Launchfakten separat geprüft. Der Bot
darf trotzdem keine NOXA-Factory-, Locker-, FeeRouter- oder Collect-Abhängigkeit besitzen.

**Gate:** Keine geratene Adresse oder Fee. Der Bot startet nicht mit unbestätigter mETF-Identität.

## Task 3 — Konfiguration und Secret-Grenze

- Config-Schema verlangt alle Adressen, Blocks, Caps, Finalität, Exclusions und zehn Routen.
- `pollIntervalMs` ist exakt `3000`; `liveSigningEnabled` standardmäßig `false`.
- Mainnet-Live-Config scheitert bei Placeholder, Zero-Cap, unbekannter Route oder Testadresse.
- Ein neues Runtime-Ledger scheitert bei einer WETH-Baseline ungleich null; vorhandene
  Funds verlangen den wiederhergestellten auditierten Ledgerstand.
- Operator-Key wird ausschließlich aus lokalem OS-Keychain-/Secret-Manager geladen.
- Logs und Fehlermeldungen redigieren Secrets und rohe Signerinputs.
- Spending-, Gas-, Allowance- und Zielcontract-Caps sind technisch erzwungen.

**Gate:** Secret-Scan grün; Clean Clone läuft vollständig im Dry-run ohne Key.

## Task 4 — Drei-Sekunden-Holder-Indexer

Tests und Evidence für:

- Scan ab gebundenem Creation-Block;
- Poll alle 3 Sekunden, aber Verarbeitung nur neuer finalisierter Blöcke;
- deterministische Logsortierung und idempotente `(txHash, logIndex)`-Verarbeitung;
- Mint, Burn, Self-Transfer, Zero-Transfer, doppeltes Log und leere Bereiche;
- begrenzte RPC-Chunks und begrenzte Retry-/Backoff-Arbeit;
- keine rekursive Request-Verstärkung bei Rate-Limit/Timeout;
- persistenter Cursor mit Endblockhash;
- Reorg-Erkennung, Rollback und vollständiger Rebuild;
- mindestens 1.000 Holder und längere Transferhistorie;
- identisches Ergebnis bei inkrementellem Lauf und Clean Rebuild.

**Gate:** Zwei unabhängige Indexruns erzeugen am selben finalisierten Block dieselben Balances.

## Task 5 — Reproduzierbarer Snapshot

Der Snapshot-Builder muss:

1. Chain, Token, Blocknummer, Blockhash und Finalität binden;
2. alle Logkandidaten am pinned Block per `balanceOf` gegentesten;
3. versionierte Ausschlüsse anwenden;
4. Null, Burn, mETF-Pools, Operator und Batchcontract mindestens ausschließen;
5. eligible Supply exakt summieren;
6. kanonisch sortierte Holderdaten ohne lokale Pfade erzeugen;
7. RPC-Head-/Blockhash-Dissens fail-closed behandeln.

Pflichtfälle: ausgeschlossene Großholder, Holder mit null Balance, fehlerhaftes
historisches `balanceOf`, Supply-Divergenz, Reorg zwischen Planung und Freeze sowie
mindestens 700 berechtigte Holder.

**Gate:** Zwei getrennte Caches erzeugen byteidentischen Snapshot und Manifest-Hash.

## Task 6 — Funding-Ledger

Das Ledger beweist Wei-genau:

- bestätigte WETH-Zuflüsse zur Operator-Wallet;
- carried unspent WETH, offene Reservierungen und bestätigte Kaufinputs;
- native ETH ausschließlich als separates Gasbudget;
- unerklärte Abflüsse, Allowances und Restbestände;
- keine Ableitung aus Volumen, angenommener Fee oder UI-Schätzung.

Invariante:

```text
confirmedReceived + carriedIn
  = confirmedPurchaseInputs
  + reservedOpenInputs
  + currentAvailableWeth
  + documentedOutflows
  + carriedOut
```

**Gate:** Jeder Funding-Wei ist genau einmal klassifiziert; Dimensions- und Doppelzähltests grün.

## Task 7 — Zehn Token-Admissions

Für jede der zehn konfigurierten Adressen:

- Tokenname nur informativ, Adresse maßgeblich;
- Source-/Runtime-Codehash, Proxy/Admin/Owner, Mint/Pause/Blacklist/Tax/Rebase;
- Pair, WETH, Venue-Version, Factory, Router, Quoter, Pool, Fee und v4-Hook;
- Liquidität, finaler Poolstate und der für diese Route freigegebene Per-Leg-Input-Cap;
- Buy-, Transfer-, Sell- und `DirectBatchPayout`-Simulation;
- bekannte wirtschaftliche Verbindung zum Manager, soweit bekannt;
- frischer Evidence-Timestamp/-Block und Ablaufregel.

Ein Tokenwechsel erfolgt nur zwischen Zyklen über eine neue Configversion und dieselbe
vollständige Admission. Keine Community-Abstimmung ist Teil von v1.

**Gate:** Genau zehn eindeutige grüne Admissions; eine rote oder abgelaufene Admission stoppt den Zyklus.

## Task 8 — Typed v2-/v3-/v4-Route Engine

Zuerst Tests für:

- v2 feste `[WETH, token]`-Route, gebundene Factory/Router/Pair/Reserves;
- v3 `exactInputSingle`, gebundene Factory/Router/Quoter/Pool/Fee;
- v4 vollständiger `PoolKey`, gebundene Manager/Router/Quoter/StateView/Permit2/
  Hook und fester Actions-Template-Hash;
- Ablehnung freier Targets, Manager-Calldata, unbekannter Paths oder Empfänger;
- Quote für echten Input plus kleine Referenzquote und konservativen Impact;
- bei v3-Cross-Pool-Vergleichen fee-neutralisierte Preisabweichung, ohne den
  separaten Impact-Cap zu lockern;
- `amountOutMinimum`, harte Slippage, Deadline und Per-Leg-Input-Cap;
- Codehash-/Pool-/Fee-/Hook-/Chain-/Quote-Drift zwischen Plan und Simulation;
- Stale Quote, leere Liquidität, ungenügendes WETH, Gasdefizit und RPC-Dissens;
- exakt gleicher WETH-Input für zehn Käufe;
- echte Outputmessung nur über Operator-Balance-Delta nach finalem Receipt;
- partieller Kauf, Revert, Replacement, Dropped Tx und Neustart.

Negativtests beweisen, dass erwarteter Output, Eventwert oder `amountOutMinimum` nie als
gekaufter Bestand verbucht wird. Ein früherer erfolgreicher Kauf bleibt bei späterem
Tokenfehler zyklusgebunden und wird nicht auf neun Tokens umverteilt.

**Gate:** Alle drei Adapter auf pinned State simuliert; Cap-/Drift-/Failure-Matrix grün.

Zusätzlich muss vor einem Zyklus dasselbe vollständige Zehn-Routen-Ergebnis über zwei
unabhängige RPCs an zwei kanonischen Heads mit mindestens 30 Sekunden Abstand stabil
bleiben. Ein einzelner grüner Block genügt nicht.

## Task 9 — Pro-rata-Planer

Für jeden echten Tokenoutput:

```text
amount = floor(actualBought * holderBalance / eligibleSupply)
dust   = actualBought - sum(amounts)
```

Tests für:

- ausschließlich verlustfreie Integerrechnung;
- 1, 32, 33, 700, 1.000 und viele Holder;
- große uint-Werte, ungleichmäßige Balances und Nullentitlements;
- Summe niemals größer als echter Output;
- deterministische Token-/Holder-Sortierung;
- exakt gleiche Ergebnisse in zwei unabhängigen Runs;
- Dust gebunden, ausgewiesen, nur dem nächsten Zyklus desselben Tokens zurechenbar und
  nicht still als Revenue umklassifiziert;
- Tokenwechsel bewahrt entfernten Dust in einem bounded Registry-Eintrag, gibt dem
  Ersatz null Carry und stellt alten Dust nur bei Wiederaufnahme desselben Tokens wieder her;
- unerklärter Reward-Token-Zu- oder Abfluss stoppt Accounting und Payouts des Tokens;
- keine Manifeständerung nach erstem Approval.

**Gate:** Golden vectors und Property-Tests reproduzieren Entitlements, Dust und Batches bytegenau.

## Task 10 — `DirectBatchPayout`

Unit-, Fuzz- und Invarianttests für:

- immutable Contract ohne Proxy, Owner, Admin, Pause, Rescue oder Sweep;
- `MAX_RECIPIENTS == 32`;
- genau ein Token, 1–32 nonzero eindeutige Empfänger und gleiche Arraylängen;
- nonzero Beträge, sichere Summierung und exakte `transferFrom(msg.sender, holder, amount)`-Semantik;
- Replay-Key aus Chain, Contract, Sender, Cycle, Token, Recipients und Amounts;
- identischer Batch höchstens einmal;
- Reentrancy, false/no-return/revert/gasbomb Tokens und fehlende Allowance;
- Markierung und Transfers atomar bei Revert;
- kein beliebiger Call, Router, Approval oder Contract-Custody-Pfad;
- ein Fehler im aktuellen Batch verändert keine bereits finalisierten Batches.

Explizite Grenze im Testbericht: Ein trusted Sender kann einen anderen Batch signieren;
der Contract beweist weder Snapshot noch Entitlement.

**Gate:** Mindestens 10.000 Fuzz-Cases, stateful Invariants, bounded-gas Messung und interner Review grün.

## Task 11 — Approval und Payout-Executor

Der Executor:

- baut aus dem eingefrorenen Manifest deterministische Batches bis 32 Empfänger;
- genehmigt höchstens die exakte noch offene Zyklussumme je Token;
- simuliert Approval und jeden Batch am aktuellen State;
- persistiert Intent, Nonce, Tx-Hash, Receipt und Holder-/Allowance-Deltas;
- fragt ungeklärte Transaktionen nach Restart ab und sendet sie nicht blind neu;
- setzt Allowance nach Abbruch auf null;
- stoppt bei Chain-, Codehash-, Config-, Manifest-, Nonce- oder Balance-Drift;
- markiert nur final bestätigte Batches als geliefert.

Pflichtfälle: Crash vor Broadcast, nach Broadcast und vor Receiptpersistenz; Dropped/
replaced Tx; Reorg; Gas-Spike; Batchrevert; Tokenpause; Restallowance; manuell geänderte Nonce.

**Gate:** Jeder Crashpunkt ist fortsetzbar und erzeugt keine identische Doppelzahlung.

## Task 12 — Wertlose End-to-End-Generalprobe

Auf Robinhood Testnet `46630` oder einer kontrollierten wertlosen Umgebung:

- wertloser mETF-Mock mit mindestens 700 Holdern und realistischer Transferhistorie;
- zehn wertlose Reward-Mocks über v2-, v3- und v4-Testadapter beziehungsweise
  deterministische Venue-Harnesses;
- 3-Sekunden-Scan, finalisierter Snapshot und unabhängige Reproduktion;
- zehn gleiche Inputs und zehn receipt-/balance-delta-gebundene Outputs;
- Pro-rata-Manifest, exakte Allowances und maximal 32 Empfänger pro Batch;
- vollständige Zustellung, Dust, Restinventar und Allowance null;
- erzwungener Tokenfehler, Restart, Retry und Replayversuch;
- Gas- und Transaktionsanzahl bei 700 Holdern dokumentiert;
- kein echtes ETH, kein Mainnet-Token und kein erfundenes Live-Receipt.

**Gate:** Content-adressiertes Bundle ist aus Clean Clone reproduzierbar und alle On-chain-
Receipts sind frisch read-only verifiziert.

Der repository-only Teil ist für Commit `5b9d71921ed9ba60550e965cdc7fa60fd31ac5d4`
mit Bundle
`sha256:5cff1166515d4cb178f7b02e6598f1ca230f0a236edbfcfb587fcdd63ccf22a0`
belegt. Er enthält keine On-chain-Receipts; der provider- und live-gebundene Teil dieses
Gates bleibt deshalb offen.

Die kontrollierte lokale Botprobe belegt 700 Holder, zwei identische Transfer-Replays,
Pflichtausschlüsse, zehn typed v2-/v3-/v4-Pläne, receipt-/balance-delta-gebundene Outputs,
Crash/Restart, 220 Batches, 7.000 Transfers, Dust und Completion-Reload. Der separate
Foundry-Fork belegt die gepinnten realen Routen. Beides ersetzt weder frische Live-
Identitäten noch Deployment-, Provider- oder produktionsgebundene Zyklus-Evidence.

## Task 13 — Operations und Monitoring

- zwei unabhängige production-taugliche RPC-Pfade für kritische Reads;
- Healthcheck für Scannerhead, Funding, zehn Admissions, Gas, Nonces und Allowances;
- Alarm und automatischer Stop bei Drift, Capverletzung, unbekanntem Abfluss oder Pending-Tx;
- verpflichtender HTTPS-Alertwebhook ohne URL-Userinfo; Zustellfehler oder volle bounded
  Alertqueue stoppen die Runtime;
- expliziter Pause-/Resume-/Key-Rotation-/Allowance-Revoke-/Incident-Prozess;
- Spending-Cap pro Token und Zyklus technisch erzwungen;
- Live-Mode getrennt von CI und öffentlichem Builder;
- kein 3-Sekunden-, Kauf-, Payout- oder 24/7-Verfügbarkeitsversprechen.

**Gate:** Failure-Drills für RPC-Ausfall, Keyrotation, Gasdefizit, Reorg und Tokenpause grün.

## Task 14 — Statische Landingpage

- vor Launch genau ein Ziel: offizielles X;
- nach onchain verifizierter mETF-Identität genau ein weiteres Ziel: offizieller Coin-Link;
- keine Wallet, kein Claim, Swap, Redeem, NAV oder Dashboard;
- keine Live-Funding-, Holder-, Kauf-, Payout- oder Admin-Daten;
- kein GitHub-Link und keine weitere Navigation;
- statische Risk-/Legal- und No-Guarantee-Copy.

**Gate:** Build, E2E und Accessibility beweisen die exakte Link- und Funktionsgrenze.

## Task 15 — Release, Security, Legal und Founder-Handoff

- Clean Clone, gepinnte Dependencies und reproduzierbare Builds.
- Exakte Source-/Artifact-/Runtime-Verifikation für `DirectBatchPayout`.
- Finaler interner Review ohne offene Critical/High-Funde; kein externes Audit behauptet.
- Schweizer Counsel-/FINMA-Einordnung für Tokenname, custodial Operator, manager-
  selected Käufe, automatische Dritt-Token-Pushes und öffentliche Copy.
- Betreiber/Issuer, Zielregionen, Terms, Privacy und Risk Notice vollständig.
- Founder-Sheet für externen Tokenlaunch; Founder signiert den Launch selbst.
- Separates Operations-Sheet für Operator-Wallet, Caps, Allowances, Gas und lokalen Secret-Store.

Verboten: Dividende, Yield, passives Einkommen, Backing, NAV, garantierte Rewards,
vollautomatisch, trustless, audited, safe, Best Execution, MEV-sicher oder FINMA-
approved ohne Beleg.

**Gate:** Legal-PASS plus getrennte Founder-Launch- und Operator-Live-Freigabe.

## Definition von „fertig vorbereitet“

Fertig vorbereitet bedeutet: mETF-Identität ist belegbar, Scanner und Snapshots sind
reproduzierbar, zehn typed Routen sind fail-closed, echte Outputs werden korrekt direkt
geplant, Batchcontract und Restart-Executor sind geprüft, eine realistische wertlose
Generalprobe funktioniert und Security-/Operations-/Legal-/Founder-Gates sind grün.

Es bedeutet nicht: extern auditiert, trustless, automatisch garantiert, MEV-frei,
profitabel oder bereits auf Mainnet gestartet.
