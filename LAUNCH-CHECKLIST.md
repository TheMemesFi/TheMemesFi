# Launch-Checkliste — mETF Phase 0

> Verbindlich sind `MASTERPLAN.md`, die freigegebene Phase-0-Spezifikation und das
> Release-Manifest des konkreten Commits. Ein grüner lokaler Test ist kein Mainnet-Freigabeschein.

## 1. Unveränderliches Produkt

- [x] Fünf beim Deployment festgeschriebene Robinhood-Chain-Token; keine Rotation und kein Rebalancing.
- [x] Acht nicht upgradebare Contracts: METF, BasketVault, ZapRouter, FeeCollector, FeeHook,
  GenesisEscrow, LiquiditySeedEscrow und LiquidityLock.
- [x] 1 % Projektgebühr auf dem offiziellen ETH-Zap und im kanonischen mETF/ETH-v4-Pool.
  Genesis reserviert zusätzlich einmalig 1 %: nur `Finalized` verdient sie; `Refund`/`Recovery`
  gibt sie anteilig zurück und der Genesis-Basket-Entry berechnet keine zweite Zap-Gebühr.
  Transfers, direkte Vault-Mint/Redeem-Vorgänge und fremde Märkte können Handelsgebühren umgehen.
- [x] Statische 0,30 % LP-Fee im kanonischen Pool; keine Sniper-, NAV- oder dynamische Fee-Logik.
- [x] Der Vault ist der Korb. Die angezeigte DEX-Liquidität ist nur der mETF/ETH-Handelspool.

## 2. Harte technische Gates

- [x] Deterministischer Acht-Contract-Deploygraph, Setup-Erasure und Source-A-Rekonstruktion.
- [x] Unit-, adversariale Fuzz-, Invariant-, reale-v4- und blockgepinnte Route-Tests.
- [x] Genesis: Einzahlung, Rückzug, zehn Tranchen, Bootstrap, Seed, NFT-Lock und Finalisierung.
- [x] Website: typisierte Wallet-Flows und Desktop-/Mobile-Browsermatrix.
- [ ] Admission-Receipt: alle verwendeten Chainwerte kryptografisch an Header/State gebunden;
  nicht beweisbare Gates bleiben `UNKNOWN` und `launchable=false`.
- [ ] Frischer interner Deep-Security-Scan des endgültigen Commits ohne offene Critical/High-Funde.
- [ ] `./scripts/verify-release.sh` im Arbeitscheckout und in einem frischen rekursiven Clone grün.
- [ ] Release-Manifest enthält Source-Commit A, den vollständigen Tree, Toolchain-/Dependency-Commits
  und sämtliche Evidence im separaten Archive-Commit B; A→B ändert nachweislich keine Nicht-Evidence-Datei.
- [ ] Annotierter kryptografisch signierter Release-Tag zeigt direkt auf A; Repository ist kanonisch
  `https://github.com/thememeetf/meme-etf`.

## 3. Korb und Kapital

- [ ] Founder bestätigt genau die fünf endgültigen Adressen nach aktuellem Admission-Receipt.
- [ ] 24h-Liquiditäts-/Kapazitätsbeleg ist vollständig, frisch und maximal eine Stunde alt.
- [ ] Genesis-Cap respektiert pro Coin `Vault-Dollarbestand <= nachgewiesene TWAL / 4`.
- [ ] Founder-Budget ist getrennt ausgewiesen: zusätzlicher proportionaler Korb, LP-ETH und Gasreserve.
- [ ] Budget wird vor jeder passenden **Phasen-Autorisierung** neu berechnet; kein Capacity-Receipt
  wird über sein exaktes Ein-Stunden-Fenster wiederverwendet.
- [ ] Vor `COMMIT` gilt zusätzlich: `basketBudget = totalCommittedETH - exakte
  1-%-Genesis-Reserve` ist durch 50 teilbar; andernfalls darf der auf fünf Wei
  ausgerichtete 10-Tranchen-Plan nicht starten.
- [ ] Keine Aussage verspricht einen Preisboden, eine feste NAV-Spanne oder einen verlustfreien Exit.

## 4. Testnet-Generalprobe

- [ ] Lokale vollständige Lifecycle-Generalprobe erzeugt ein fail-closed PASS-Receipt.
- [ ] RPC 46630, Explorer/Verifier und verwendete Infrastruktur sind am selben Snapshot geprüft.
- [ ] Testnet-Deployment verwendet nur einen lokalen Testschlüssel und wertloses Faucet-ETH.
- [ ] Alle acht Quellen, Constructor-Argumente und Runtime-Codehashes sind verifiziert.
- [ ] Zehn echte Testnet-Tranchen sowie Seed → v4-Position → permanenter NFT-Lock → Finalized sind belegt.
- [ ] Testnet-only Mocks sind in jeder Datei und jedem Receipt ausdrücklich so markiert.

## 5. Betrieb und Offenlegung

- [ ] Watchdog-Heartbeat, Incident-Erkennung und manuelle Auflösung wurden auf dem finalen Graph getestet.
- [ ] Website und Dokumente nennen: unauditiert, fremde Token, Smart-Contract-, Liquiditäts-,
  Sequencer-, RPC-, Slippage- und Totalverlustrisiko.
- [ ] Guardian-Rechte sind korrekt dokumentiert: Mint-Pause, Freeze-only-Quarantäne,
  Redeem-Pause maximal 24 Stunden mit anschließend sieben Tagen offen, Fee nur senkbar, Renounce.
- [ ] Kein Dokument behauptet Multisig, Timelock, Owner-Entnahme, Rotation, Sniper-Tax oder Audit-Siegel.
- [ ] Deployment-Receipt und öffentliche Source-Links sind in Website und `docs/DEPLOYMENTS.md` eingebunden.
- [ ] Das `verified-live` Public-Receipt bindet Quote-Service-Artefakt, Gas-Policy, Quoter,
  alle fünf Routen und Runtime-Codehashes. Der content-adressierte Canonical-Checkpoint bindet
  Blockscouts `Confirmed on base` samt finalisierter Confirmation-Transaktion, den rekonstruierten
  Header, 29 Account-MPT-Proofs und
  den versiegelten Zap-/Genesis-Speichergraph; drei höchstens 15 Sekunden frische HTTPS-Challenges
  belegen Finalized-Buy, Recovery-Sell und Degraded-Sell, deren Blockheader ein unabhängiger
  Attestierungs-RPC rekonstruiert; dieselbe commitgebundene Quote-Engine muss dort alle Outputs
  exakt reproduzieren. Vorher existiert nur ein nicht öffentlich konsumierbarer
  `launch-candidate`; erst die gebundene Launch-Attestierung erzeugt `verified-live`.
- [ ] Der manuelle, geschützte GitHub-Workflow `Verify public launch` läuft auf exakt dem
  Candidate-Commit, führt zuerst das vollständige Release-Gate aus, ruft dann Builder, L1-Receipt,
  drei frische Probes, unabhängige L2-Headerprüfung und finalen Validator in einem Lauf auf und
  signiert Attestierung sowie finalen Beleg per Sigstore und verifiziert Bundle, Repository,
  exakten Signer-Workflow und Commit vor dem Upload. Der Offline-Validator allein
  ist kein Launch-Gate.
- [ ] Vercel Firewall begrenzt `POST /api/quote` auf 20 Anfragen pro 60 Sekunden und IP
  (`fixed_window`, danach `deny`/HTTP 429); der aktive Security-Export ist Launch-Evidence.

## 6. Founder-only vor Mainnet

- [ ] Dauerhaftes Founder-Manifest v2 bindet Source A, Evidence B, signierten Tag, Deployment-Intent,
  alle sieben Rollen, `FeeBeneficiary.feeRecipient`, Domain/Monitoring/Distribution und Risikoakzeptanz;
  es enthält bewusst keine Live-Capacity, Launch-Zeit oder Nonce.
- [ ] Alle sieben Rollen stimmen bytegenau mit dem content-adressierten Deployment-Receipt überein;
  Fee-Begünstigter und unveränderlicher `feeRecipient` sind identisch.
- [ ] `DEPLOYMENT` D01–D24 besitzt einen maximal einstündigen Plan mit frischem Predeploy-Reserve-Beleg;
  D01 ist nicht von einem noch unmöglichen Post-Deployment-Capacity-Receipt abhängig.
- [ ] Nach D24 existieren getrennte, maximal einstündige Pläne für `OPEN`, das frisch über das
  72h-Fensterende gespannte `COMMIT`, `TRANCHE_01` bis `TRANCHE_10` und `SEED`; jede Phase bindet
  frische passende Receipts.
- [ ] Post-D24-Pläne binden sowohl den dauerhaften Intent-Receipt-Hash als auch den davon verschiedenen
  Live-Deployment-Receipt-Hash aus Admission/Capacity.
- [ ] Founder prüft pro Plan Wallet-Adressen, Rollen, Korb, Cap, Budget sowie die exakte Reihenfolge,
  Chain, Signer, Nonce, Zieladresse, Wert, Calldata-Hash, Evidence-Hashes und den vollständigen Plan-Digest.
- [ ] Jede Planzeile entspricht zusätzlich exakt der unabhängig gebundenen 24+26-Gas-/Lifecycle-
  Evidence; unbekannte dynamische Calldata blockiert, und `COMMIT` enthält L03S/L03E/L03.
- [ ] Schweizer Rechtsberatung klärt Produktname, Kommunikation, Vertrieb und regulatorische Einordnung.
- [ ] Domain/Repository/Monitoring sind öffentlich erreichbar und zeigen exakt Source A, Evidence B
  und denselben Deployment-Graph.
- [ ] Founder liest und bestätigt `docs/MAINNET-SIGNING-RUNBOOK.md` Transaktion für Transaktion.
- [ ] Erst danach signiert der Founder selbst. Keine Mainnet-Transaktion und kein echtes Geld werden
  durch den automatischen Build-/Testprozess ausgelöst.

## Release-Regel

Launchfähig ist ausschließlich ein konkreter Commit, dessen vollständiges Release-Paket alle Gates
belegt. Prozentangaben wie „90 % fertig“ sind nicht zulässig: Ein einziges rotes Pflicht-Gate stoppt den Launch.
