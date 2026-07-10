# mETF — Masterplan v2.0 (Stand: 10. Juli 2026, Founder-freigegeben)

> Vollständige Dokumentation des Projekts: On-Chain-Memecoin-Index auf der Robinhood Chain.
> v2.0: Das verbindliche Phase-0-Launch-Design wurde vom Founder ausdrücklich freigegeben. Die vollständige technische Spezifikation ist Bestandteil dieses Masterplans: [`docs/superpowers/specs/2026-07-09-metf-phase0-launch-design.md`](./docs/superpowers/specs/2026-07-09-metf-phase0-launch-design.md). Bei einem Widerspruch zu älteren, historisch erhaltenen Abschnitten gilt ausschließlich diese freigegebene Spezifikation.

## 0. Verbindlicher Founder-Beschluss für Phase 0

- Name und Ticker: **Meme ETF (`mETF`)**.
- Chain: Robinhood Chain, erst Testnet 46630; Mainnet 4663 ausschließlich nach separater Founder-Prüfung und Founder-Signatur.
- Korb: exakt fünf beim Deployment festgeschriebene Tokenadressen für CASHCAT, DIH, ARROW, MARIAN und 4663; ungefähr 5 × 20 % beim Genesis-Kauf, danach kein Rebalancing und keine Rotation.
- Produkt: proportionaler variabler Supply mit In-kind-Mint/Redeem, offiziellem ETH-Zap und separatem kanonischem mETF/native-ETH-Uniswap-v4-Pool.
- Umsatz: 1 % Projektgebühr auf dem offiziellen ETH-Zap und dem kanonischen Pool; zusätzlich reserviert Genesis einmalig 1 % der Einzahlungen. Die Genesis-Gebühr wird nur bei erfolgreichem `Finalized`-Launch verdient, bei `Refund`/`Recovery` anteilig zurückgegeben und durch den gebührenfreien Genesis-Basket-Entry nicht doppelt erhoben. Normale mETF-Transfers und direkte In-kind-Wege sind steuerfrei. Gebühren fließen an einen unveränderlichen FeeCollector-Empfänger und nicht in den Vault.
- Hook: statische 0,30-%-LP-Fee, Exact-Input-only und irreversibel nur senkbare Projektgebühr; keine Sniper-Steuer und keine NAV-Logik.
- Vertrauen: keine Proxies, keine Custody-Adminfunktion, kein Multisig, kein externer Audit-Claim. Ein einzelner Guardian besitzt nur eng begrenzte Pause-, Quarantäne-, Fee-Senkungs- und Renounce-Rechte.
- Launch: 72-Stunden-Genesis, blockgepinnte TWAP-Referenzen, EIP-712-Capacity-Receipt, 5–10-%-Tranchen, echter Refund/Recovery-Pfad, exakt 1 Milliarde gedeckte Genesis-mETF und atomarer Full-Range-LP-NFT-Lock.
- Veröffentlichung: MIT, gepinnte Abhängigkeiten, Clean-Clone-Verifikation, öffentliche CI, vollständige Testnet-Generalprobe, Source-Verifikation, Admission-Receipts, Monitoring und Launch-Evidence.
- Harte Grenze: Codex sendet keine Mainnet-Transaktion und setzt kein echtes Geld ein. Diese Schritte bleiben eine getrennte Founder-Entscheidung.

### 0.1 Eingefrorene reproduzierbare Release-Grenze

- `dependencies.lock.json` ist die maschinenlesbare Quelle für die sieben Foundry-Submodule `forge-std`, `openzeppelin-contracts`, `solady`, `v4-core`, `v4-periphery`, `solmate` und `uniswap-hooks`; zulässig sind ausschließlich die dort eingetragenen 40-stelligen Commits und saubere Checkouts.
- Die Contract-Toolchain ist Foundry/cast 1.7.1 am Commit `4072e48705af9d93e3c0f6e29e93b5e9a40caed8`, Solidity 0.8.26 und EVM Cancun. Die öffentliche CI pinnt zusätzlich Python 3.13.12, Node.js 24.18.0 und npm 11.16.0; der Dependency-Validator bleibt mit Python 3.9.6 kompatibel.
- Einziger lokaler und öffentlicher CI-Einstiegspunkt ist `./scripts/verify-release.sh`. Die CI checkt Submodule rekursiv aus und ruft nach dem Toolchain-Setup ausschließlich diesen Befehl auf.

---

## 1. Das Konzept in einem Satz

**Ein handelbarer Anteil an einem festen Fünferkorb von Robinhood-Chain-Memecoins — on-chain proportional einlösbar, mit transparenten Ausnahme-, Claim- und Pausepfaden statt einer Wert- oder Ausführungsgarantie.**

Pitch: *„Keine Ahnung, welches Meme explodiert? Musst du auch nicht. Kauf einfach alle."*
Prinzip: supersimpel vorne, komplex hinten.
⚠️ **Ehrlichkeits-Korrektur (Review):** Phase 0 ist ein **kuratierter, technisch unveränderlicher Startkorb ohne Rotation**. Eine spätere Rotation wäre ein separates Phase-1-System mit freiwilliger Migration; sie kann in den Phase-0-Contracts niemals „eingeschaltet" werden und wird im Launch nicht versprochen.

---

## 2. Kernmechanik (korrigierte Fassung)

### Kaufen (Beispiel 100 €)
Käufer zahlt 100 € in ETH → der offizielle Zap-Router führt fünf vorab quotierte, festgeschriebene v2-/v3-Routen atomar aus → Coins in den Vault → Vault mintet mETF **im Verhältnis dessen, was nach Kosten wirklich ankommt**. Die fünf ETH-Splits stammen aus dem aktuellen proportionalen Quote; `minOut` ist nur die Slippage-Grenze. Die 1-%-Projektgebühr und alle externen Kosten werden vorher getrennt und als Gesamtkosten gezeigt.

### Garderoben-Marke
mETF = Anteilsschein am Vault. Zwei Türen raus: (1) auf Uniswap verkaufen, (2) einlösen gegen die echten Coins (Router verkauft sie optional direkt zu ETH).

### Preis-Kopplung — präzise statt absolut (Review-Fix)
- Marktpreis und Korbwert sind **zwei Zahlen, die durch Arbitrage in einem Band gekoppelt sind**. Bandbreite = Kosten eines Einlöse-Roundtrips (Gas + Fees + Verkaufs-Slippage in den Meme-Pools).
- Im Normalbetrieb **kann** Arbitrage die Differenz verkleinern; es gibt aber weder ein zugesichertes Prozentband noch eine zugesicherte Dauer bis zur Annäherung. Gas, Projekt-/LP-Gebühren, Route, Korb-Pooltiefe, Verkaufsdruck und Betriebszustände bestimmen das reale Band.
- Korrekte Aussage: **„Arbitrage kann Marktpreis und einlösbaren Gegenwert annähern, garantiert aber weder einen Preisboden noch eine fristgerechte oder vollständige Annäherung."** Der Marktpreis kann auch länger und deutlich unter einem indikativen NAV handeln. Absolute Preisboden-, Abschlags- oder Einheitswert-Versprechen sind als Marketing verboten.
- Ausnahmefälle existieren (Review): Quarantäne-Freeze, eingefrorener Einzel-Coin (try/catch-Redeem), Circuit Breaker, Sequencer-Ausfall. Wird ein Coin übersprungen, erhält der Redeemer **anteilsbasierte Claim-Units** für genau diesen Coin, keine stillschweigende Enteignung und keinen veralteten fixen Coin-Betrag. Pro Coin gilt dauerhaft `Eigentums-Units = umlaufende mETF + offene Claim-Units`; Rebase, Donation, Gewinn und Verlust treffen beide Gruppen proportional, bis Coins den Vault tatsächlich verlassen.

### Exit-Liquidität
Kommt aus den Pools der Korb-Coins. Regel (Einheiten-Fix): **Dollar-Bestand des Vaults in Coin i ≤ TWAL_i / 4** (Absolut-Cap, keine „Gewichts"-Regel). Konsequenz: Die Vault-Größe ist durch die Pool-Tiefen gedeckelt — **vor dem Genesis-Ziel prüfen:** ein 500k-$-Vault braucht ≥ 500k $ zeitgewichtete Tiefe in JEDEM Korb-Pool. Vollausstieg einer Cap-großen Position kostet zweistellige Prozent-Slippage — ehrlich kommunizieren.

### Preis-Motoren (korrigiert)
1. **Meme-Markt steigt** (Hauptmotor, Beta).
2. Zuflüsse pumpen die Korb-Coins — **aber: transienter Mark-to-Market-Effekt, der bei Abflüssen symmetrisch zurückdreht**; kein dauerhafter Wertmotor und durch unsere eigenen Kaufgrößen-Caps gedämpft. Nicht als „Motor" bewerben.
3. **Rotation** (erst ab Phase 1): hält Gewinner, wirft Verlierer.
4. **Keine Fee-Akkretion in Phase 0:** Projektgebühren gehen an den unveränderlichen Fee-Empfänger und erhöhen weder Vault-Coins pro mETF noch LP-Tiefe. Rendite kommt ausschließlich aus dem driftenden Korb; Gebühren sind Kosten, kein Schutzmechanismus.

### 100x-These (korrigiert)
Der gesamte bestätigte Phase-0-Korb ist Robinhood-Chain-nativ. „100x" bleibt trotzdem keine Produktprognose: Der Korb folgt den fünf einzelnen Coins mit driftenden Wertgewichten, Gebühren und realer Exit-Slippage. Korrekte Formulierung: *„mETF bündelt die native Meme-Beta der fünf festen Start-Coins; jeder Coin kann trotzdem auf null fallen."*

### Ehrlichkeits-Regeln (erweitert)
- „On-chain proportional einlösbar" beschreibt die programmierte Vault-Mechanik, keine Wert- oder Ausführungsgarantie. Das System startet ausdrücklich **ohne externes Audit**; Smart-Contract-, Token-, Sequencer-, Liquiditäts- und Marktrisiko bleiben sichtbar. Nie mit Marktrisiko vermischen. *„Achterbahn mit Sicherheitsgurt — kein Sparkonto."*
- Diversifikations-Claim nur als **Rug-Diversifikation**.
- Alle Kosten als eine Zahl; Kaufgrößen-Caps solange Pools dünn.

---

## 3. Launch-Mechanik (nach Review überarbeitet)

- **Kein gewählter Startpreis** — Preis = NAV ab Start. Stückpreis-Kosmetik frei (z. B. 0,001 $/mETF).
- **Genesis-Fenster (72 h) mit Fixes:**
  - Einzahlungen in einen **öffentlichen, source-verifizierten, aber extern unauditierten Escrow-Contract** mit internen adversarialen/invarianten Gates, Rückzieh-Recht bis Schluss, Abbruch-/Refund-Pfad bei Unterzeichnung und hartem Cap passend zur Pool-Tiefen-Rechnung (s. §2).
  - **Ausführung NICHT als ein Block-Zap** (Selbst-Aufblähung des Start-NAV + Front-Running!), sondern **TWAP-gestückelt über Stunden mit randomisierten Tranchen**. Start-NAV wird zu **Ausführungspreisen** gemarkt, nie zu Post-Trade-Spots. „Start-Market-Cap = eingesammeltes ETH minus Ausführungskosten" — ehrlich ausweisen.
  - „Alle zum selben Kurs" gilt für den (kosteninklusiven) Durchschnittskurs der Ausführung.
- Der kanonische mETF/native-ETH-Pool akzeptiert nur Exact-Input, verwendet 0,30 % statische LP-Fee und startet mit 1 % Hook-Projektgebühr. Keine Sniper-/Decay-Tax; der Guardian kann die Projektgebühr ausschließlich irreversibel senken, bis auf 0 %.
- Founder-Kapital wird ausschließlich für den proportionalen Seed-Mint, die native ETH-Seite der Full-Range-v4-Position und Gas benötigt. Die konkrete Mindesthöhe folgt aus dem frischen Kapazitäts-Receipt; Vault-Backing und Pool-ETH werden niemals doppelt gezählt.
- Der `LiquiditySeedEscrow` schreibt vorab nur Systemgraph, zusätzlichen Korb-ETH und maximales LP-ETH fest. Beim Ausführen leitet er Mindestmengen, gedeckte Seed-mETF, konservativen Startpreis und Full-Range-Liquidität atomar aus den tatsächlich gemessenen Genesis-/Seed-Beständen ab; positive Donations werden für den Startpreis gedeckelt, negative Abweichungen nicht versteckt. LP-NFT und ungenutzte Seed-mETF bleiben dauerhaft im Lock. In `Finalized` gibt es keinen Founder-Rückholpfad; nur ein fehlgeschlagener Launch in `Refund`/`Recovery` gibt getrenntes, nachweislich ungenutztes Seed-ETH zurück.

---

## 4. Tech-Stack & Architektur

### Robinhood Chain (verifiziert, u. a. per RPC-Probe)
- Arbitrum-Orbit-L2, Chain-ID **4663** (Testnet 46630), ~100 ms Blöcke, Gas ETH, Mainnet seit 01.07.2026, permissionless.
- RPC `https://rpc.mainnet.chain.robinhood.com` · Explorer robinhoodchain.blockscout.com
- Uniswap v2/v3/v4 + UniswapX live; **v4 PoolManager `0x8366a39cc670b4001a1121b8f6a443a643e40951`** (on-chain verifiziert). Chainlink CCIP + Data Streams live. Lighter: KEINE Meme-Perps.
- ⚠️ Chain ≠ Robinhood-Broker-App. Zugang: Robinhood Wallet (Onramp „Connect" effektiv US) oder externe Wallets. Kein direkter CEX-Withdrawal.
- ⏰ Gas-Sponsoring (Robinhood Wallet) endet ~29.09.2026.
- **Noch live zu verifizieren:** Robinhood Connect als Ziel-Chain-Onramp für dApps. Basket-Assets werden in Phase 0 nicht gebridgt.

### Contracts v1 (acht feste Deployments, keine Proxies)
1. **mETF Token** — ERC-20, Mint/Burn nur Vault.
2. **BasketVault** — In-Kind-Mint/Redeem; Virtual Shares + tote Start-Shares; balanceOf-Delta-Messung; Quarantäne = **nur Kauf-Freeze** (kein Auto-Verkauf); try/catch-Redeem **mit pro Coin anteilsbasierter Claim-Unit-Registry für übersprungene Coins**. Es gibt keine nominal reservierten Senior-Claims: Ein fehlgeschlagenes Leg wandelt die verbrannten mETF-Units 1:1 in Claim-Units dieses Coins um; Claim-Auszahlung und spätere Mints verwenden denselben per-Coin Nenner. Claim-Units sind in frei wählbaren Teilmengen einlösbar, damit permanente Anti-Whale-/Max-Transfer-Limits eines fremden Coins keinen großen Anspruch dauerhaft sperren.
3. **ZapRouter** — fünf einmalig domain-/codehash-gebundene v2/v3-Routen; explizite proportionale ETH-Splits; exakt eine 1-%-Gebühr; fünfteilige Balance-Integritätschecks; isolierte Zap-Out-Legs; direkte Coin-Rückgabe oder anteilige, teilbare Inventory-Units mit `minNet`. Keine Adminroute und kein Sweep fremder Bestände.
4. **FeeCollector** — unveränderlicher Empfängerpfad für Projektgebühren aus offiziellen Zap-/Pool-Trades und für die erst bei `Finalized` verdiente einmalige Genesis-Gebühr; keine Vault-Verbindung und kein austauschbarer Begünstigter.
5. **FeeHook v1 — OHNE NAV-Logik:** nur kanonischer native-ETH/mETF-Key, 0,30 % statische LP-Fee, Exact-Input-only und 1 % ETH-seitige Projektgebühr direkt an den FeeCollector. Keine Sniper-, Decay-, Buyback- oder Basket-Logik. Circuit Breaker kann die Gebühr nur irreversibel senken.
6. **GenesisEscrow** — geschlossene State Machine mit Refund/Recovery, TWAP-/Capacity-Receipts und ohne Custody-Ausweg; vollständiger interner Security-Scope.
7. **LiquiditySeedEscrow** — hält nur getracktes Founder-ETH, leitet Seed-/Preis-/LP-Werte atomar aus Live-Beständen ab und kann einen erfolgreichen Launch nicht rückabwickeln.
8. **LiquidityLock** — wird vom SeedEscrow erzeugt und hält das kanonische PositionManager-NFT plus überschüssige gedeckte Seed-mETF permanent ohne Transfer-/Withdraw-Pfad.
- Templates: v4-template (HookMiner), OpenZeppelin uniswap-hooks, reserve-index-dtf als Referenz.

---

## 5. Auswahl-Strategie (gestufter Rollout; Härtetest-Ergebnisse)

### Härtetest v1.0 (bestanden hat das Konzept NICHT ungepatcht):
Clustering = billigster Angriffspunkt (30×-Kosten-Claim ZURÜCKGEZOGEN); Geduld-Attacke via Ramp-in-Nachkäufe; Falsch-Quarantänen (4x-Pump sieht aus wie Manipulation; Dezimal-/Sortier-Bugs; Multi-Pool-Fragmentierung); Mini-Universum macht Perzentil-Ranking zu Rauschen; A-Zirkularität; MEV auf angekündigte Rebalances.

### Rollout
- **Phase 0 (Launch): fester Korb, keine Rotation. FOUNDER-ENTSCHEIDUNGEN (09.07.2026): NUR native Robinhood-Chain-Coins + GLEICHGEWICHTUNG (5 × 20 %).** Kandidaten nach Multi-Quellen-Sweep (Blockscout-Holder + GeckoTerminal-Pools + DexScreener, 09.07.): **CASHCAT** (10,7k Holder, $6,7M Pool), **DIH/Dog In Hood** (3,7k Holder, $248K), **ARROW** (3,4k Holder, $309K — ⚠️ FDV/Pool 69×, streng prüfen), **MARIAN/Lady Marian** (ältester Coin ~23d, sauberstes Profil, $235K), **4663** (Kultur-Pick, $168K). Ersatzbank: HOODRAT, HODL, ROBINFUN, RobinWifHat, STONKS. Vor Launch pro Coin: Bytecode-/Owner-Check, LP-Lock, Honeypot-Sim, Top-Holder-Konzentration — Gates entscheiden am Launch-Tag, Liste ist Momentaufnahme. **Konsequenz Gleichgewichtung:** Vault-Kapazität = 5 × kleinster Pool/4 ≈ $210K Start-Deckel (wächst mit den Pools mit; Genesis-Cap entsprechend setzen). Vorteile nativ-only: 100x-These pur, kein Bridging/Seeding. Preis: Rug-Fläche bei jungen Micro-Caps (tägliche Checks, Kauf-Freeze). Bridged Majors → spätere Version per freiwilligem Umzug. Quarantäne Phase 0 = Freeze only.
- **Phase 1 (ab ~12+ echten Kandidaten):** Wochen-Rotation mit Patches: absolute Dollar-Schwellen, monatelanger Ramp-in, Persistenz-Fenster für Quarantäne, gestückelte + randomisierte Auktionen (mit definiertem No-Clear-Fallback und spezifiziertem Decay-k), Margin-Test auch für leere Slots, Aggregat-Liquidität über alle Pools, Dezimal-/token0-Normalisierung, Sequencer-Gap-Pause.
- **Phase 2:** Vollautomatik.
- Überlebende Bausteine: Bytecode-Whitelist, tägliche Honeypot-Simulation, LP-Lock-Check, In-Kind-Redeem, TWAP-verankerte Auktionen, Hysterese/Turnover-Cap, **AI nur negativ** (blocken/verzögern), 48h-Einspruchsfenster.
- **Finaler Kriterien-Katalog (Founder-ergänzt 09.07., inkl. Social): 5 Etagen.** (1) Discovery: Pool-Event-Scan, lückenlos. (2) Sicherheits-Gates, binär, alle Pflicht: Code eingefroren, Honeypot-Sim täglich, LP-Lock mit Mindestwert, Mindest-Pool-Tiefe über Tage, Mindestalter (chain-kalibriert), tägliche Handels-Kontinuität, Halter-Klumpen-Deckel (Contracts/Locker/Pools rausgerechnet), Volumen/Liquiditäts-Plausibilität. (3) Ranking nur über teure Signale: TWAL, 3-Wochen-Momentum (TWAP), bereinigtes Stetigkeits-Volumen, Holder-Wachstum (klein, mit $-Hürde). (4) **Social/Soft-Signale (Twitter/Telegram-Aktivität, DexScreener-Profil, Website, Dev-Aktivität): NIEMALS bindend — nur Veto-Flaggen für den Watchdog, Tiebreaker bei On-Chain-Gleichstand, Info im Einspruchsfenster.** Grundsatz: Billige Signale dürfen bremsen, nie beschleunigen (nicht nachrechenbar + für Dollars fälschbar → dürfen keine Aufnahme kaufen können). (5) 24/7-Tripwires → Kauf-Freeze. Damit ist „Wie finden wir die Coins" final spezifiziert; der Off-Chain-Scanner implementiert Etagen 1–3+5 bindend, Etage 4 beratend.
- Momentum-Wissenschaft: 3-Wochen-Lookback (Liu/Tsyvinski/Wu) — aber erst ab ausreichender Preishistorie zählen (Neulinge saturieren sonst am Cap).

---

## 6. Multi-Chain (nicht Teil von Phase 0)

Phase 0 verwendet ausschließlich die fünf festgeschriebenen Robinhood-Chain-Token und keine Bridge-Abhängigkeit. Bridge-, Schwester-Vault- oder andere Multi-Chain-Modelle wären getrennte spätere Produkte mit freiwilliger Migration. **Niemals:** stille Asset-Migration, Doppel-Wraps, custodial Index-Token oder Perps im Phase-0-Vault.

---

## 7. Recht (Schweiz) — mit Review-Verschärfung

- Basis wie gehabt: FINMA/KAG statt BaFin/MiCA; „ETF"-Bezeichnungsrisiko (Art. 12/149 KAG, Busse bis 500k; unbewilligte Kollektivanlage Art. 148 bis 3 Jahre); ETP-Praxis der Schweizer Anbieter; Playbook: juristische Person (Zug), **FINMA-Unterstellungsanfrage vor Mainnet** (Median 25 Tage, niedrig vierstellig), Disclaimer, kein deutschsprachiges EU-Marketing, US-Geofence, keine Cash-Ausschüttungen, kein Management-Fee.
- **⚠️ Review-Fund (kritisch): Unsere „KEINE Verwaltung"-These kollidiert mit Phase-0-Features.** NAV-abhängiger Fee-Schalter, Buyback&Burn und freie Quarantäne-Entnahmen wären aktive Eingriffe. Konsequenz umgesetzt: v1-Hook ohne NAV-Logik, Gebühren vollständig an den unveränderlichen Empfänger, Quarantäne = Mint-Freeze only, kein Asset-Wechsel. **Explizite Anwaltsfrage:** „Fester unveränderlicher Korb, proportionaler In-kind-Redeem, feste Transaktionsgebühr an einen externen Empfänger und Freeze-only-Quarantäne — Kollektivanlage ja/nein?"
- **Review-Fund: Funnel-Widerspruch.** Robinhood Connect ist effektiv US — aber US wird geo-fenced; deutschsprachige Site kollidiert mit EU-Regel. Auflösung: Primär-Funnel = wallet-agnostisches LI.FI-Widget („ETH von jeder Chain") + Karten-Onramp für Nicht-US/Nicht-EU; Website englisch, CH-Version klar CH-gerichtet; Connect-Integration erst nach geklärter US-Frage.
- **Review-Fund: Backtest-Werbung.** Jeder veröffentlichte Backtest = **„simulierte, hypothetische Performance"-Label**, Methodik vorab registrieren (Commit-Hash), Veröffentlichung unabhängig vom Ergebnis — sonst Performance-Werbung + Survivorship-Optik.

## 8. Name & Konkurrenz (unverändert)

Generischer „erster Meme-ETF"-Claim tot (MEMEETF seit 2023, METF-Leiche auf Solana, MEMEX −99 %, MEME.ssi, BDTF). Offen: „erster Index auf Robinhood Chain" / „erster v4-Hook-Index". Freie Namen (geprüft 09.07.): MEMEARK, KORB, BASKET CASE. „ETF" im Namen = dokumentiertes Risiko; Backronym-Kompromiss möglich. Handles sofort sichern.

## 9. Website & Produkt (korrigiert)

- Above the fold: Headline ehrlich zur Phase (*„Fünf feste Memecoins der Robinhood Chain. Ein Token."*), **Live-Split-Demo**, Korb-Leiste, gemessene aktuelle Coin-Mengen pro mETF ohne positiven Performance-Claim, On-Chain-Verify-Link, ein Kauf-Button und Ehrlichkeitszeile zu Volatilität, extern unauditiertem Smart-Contract-Code, fremden Tokens, Liquidität und Sequencer-Risiko.
- „Sunday Cut"-Content erst ab Phase 1 (vorher gibt es keine Rotation zu senden); Phase 0: wöchentlicher „Vault-Report" (Bestände, Zähler, Beweislinks).
- Funnel gemäß §7-Auflösung. Backtest gemäß §7-Regeln; **zusätzlich (Review): der Backtest muss AUCH den Phase-0-Startkorb testen, nicht nur die Rotation** — sonst testen wir ein Produkt, das wir nicht ausliefern.

## 10. Offene Entscheidungen (aktualisiert)

1. Rechtliche Freigabe des bestätigten Namens **Meme ETF (mETF)** in der Schweiz.
2. Verein/GmbH.
3. Launch-Day-Gates und unveränderliche Adressen für den bestätigten Fünferkorb CASHCAT, DIH, ARROW, MARIAN und 4663.
4. Genesis-Parameter und Founder-Seedbudget aus frischem Kapazitäts-Receipt.
5. Externe Auditierung ist auf Founder-Wunsch nicht eingeplant; deshalb sind Testnet, Invariants, adversariale Tests, öffentliche Source-Verifikation und klarer Unaudited-Hinweis harte Launch-Gates.
6. **US-Frage:** Connect-Funnel vs. Geofence.

## 11. Nächste Schritte

1. Die acht Contract-Bausteine inklusive geschlossener Genesis-State-Machine und atomarem Seed-/Full-Range-v4-/Permanent-Lock-Pfad sind implementiert. Seed-Mathematik läuft über sieben Properties mit je 10.000 Fuzz-Runs; echter BasketVault/METF- und upstream-v4-PositionManager-Pfad sind grün. In `Finalized` existiert ausdrücklich kein Founder-Recovery-Pfad.
2. Die fünf festen Mainnet-Routen sind an Block 5.782.662 mit Token-/Pool-/Infrastruktur-Codehashes und 5/5 vollständigen Buy-Transfer-Sell-Roundtrips bewiesen. Sie bleiben bis zum echten Deployment nur Kandidaten; der domain-gebundene `routeHash` entsteht erst mit Task 10.
3. Der deterministische Acht-Contract-Deploygraph samt drei gelinkten Validation-Libraries, Setup-Erasure und Source-A-rekonstruiertem Deployment-Receipt ist implementiert. Eine echte lokale Robinhood-Anvil-Generalprobe führt alle 24 Transaktionen aus und exportiert rohe RPC-Belege; sie ist ausdrücklich nur `local-anvil-rehearsal`. Remote-RPC-Archive bleiben `untrusted-rpc-archive`. Der Public-Checkpoint-Builder bindet den Deployment-Block über Blockscouts finalisierte `Confirmed on base`-Transaktion; deren erfolgreiche Ethereum-/Sepolia-Receipt und die Nitro-Ereignisse `SendRootUpdated`/`AssertionConfirmed` bestimmen anschließend den exakten Assertion-End-L2-Header. Gegen dessen `stateRoot` werden 29 Account-Proofs (8 Projekt-Contracts, 5 Korbtoken, 5 v4-Infra, 6 Underlying-Infra, 5 Routenpools) und die vollständigen ZapRouter-/GenesisEscrow-Speichergraphen geprüft. Ein bloß finalisiertes Batch-Commitment (`Sent to base`) reicht nicht. Vor dem Launch existiert nur ein `launch-candidate`, den der Browser ablehnt. Der einzige Weg zu `verified-live` ist der geschützte manuelle CI-Workflow: vollständiges Release-Gate, derselbe Commit, Builder/L1-Receipt, drei bei Abschluss höchstens 15 Sekunden frische zufällige HTTPS-Probes, unabhängige Rekonstruktion jedes Quote-Blockheaders und exakte Wiederholung aller Quote-Outputs mit der commitgebundenen Engine am selben Block, finaler Validator sowie Sigstore-Signatur und direkte Verifikation von Bundle, Repository, exaktem Workflow und Commit für Attestierung und finalen Beleg. Als Nächstes folgen Scanner-Live-Collectors sowie stateful Kapazitäts-/Founder-Budget-Rechnung. Der fail-closed Scanner-Trust-Core bleibt bewusst nicht launchfähig, bis Clean-Source-Rebuild, MPT-/State-Root-Verifikation und alle sieben Live-Collector-Gates real belegt sind.
4. Die typed Wallet-App ist unabhängig freigegeben: 117 reguläre Unit-/Komponenten-/Serverfälle plus ein ausschließlich im geschützten Launch-Gate aktivierter Live-Recompute-Fall sowie 52/52 Browserfälle (26 Flows jeweils Desktop/Mobil) beweisen receipt-/codehashgebundene Daten, lokale v4-Calldata, beide Pool-/Zap-Kauf- und Verkaufspfade, Requote nach Approvals, In-kind-Redeem, Deferred-Claim-Review samt Race-Abbruch, alle Genesis-/Fehlerzustände sowie Accessibility und Konsolen-Sauberkeit. Das Clean-Clone-Release-Gate folgt getrennt.
5. Danach: Clean-Clone-Gesamtgate, frische vollständige Robinhood-Testnet-Generalprobe, Source-Verifikation, interne Mehrfachprüfung und Founder-Handoff. Mainnet, echtes Geld, DNS und Founder-Signaturen bleiben gestoppt.
6. Außerhalb der technischen Umsetzung offen: FINMA-Voranfrage, Entity/Handles, Zielregionen und abschließende Founder-Risikoentscheidung.

## 12. Schlüssel-Links

Wie v1.0 (Chain-Docs, v4-Deployments, Templates, Prism-Repo, FINMA/ESMA-Guidelines). Rohdaten der 8 Recherche-Workflows im Session-Temp-Verzeichnis (flüchtig — Wesentliches steht hier).

## 13. Review-Changelog (09.07.2026)

4 Prüfer (Mathe/Konsistenz/Technik/Versprechen) + Schiedsrichter; Technik-Prüfer wegen API-Abbruchs ausgefallen (separat nachholbar). 29 Funde → **14 bestätigt** (Duplikate verworfen):

**Kritisch, korrigiert:** (1) Absolutes Korbwert-Preisversprechen → Arbitrage-Erklärung ohne Prozentband, Zeitversprechen oder Preisboden + Ausnahmefälle + Claim-Registry; (2) Genesis-Block-Zap bläht Start-NAV + front-runnbar → TWAP-Ausführung, Marking zu Ausführungspreisen, Escrow; (3) TWAL-Regel Einheitenfehler + fehlender Genesis-Gegen-Check → Absolut-Cap + Pool-Tiefen-Rechnung; (4) Marketing verspricht Rotation, Phase 0 hat keine → Phasen-ehrliche Copy; (5) uneingeschränktes Einlöseversprechen vs. Quarantäne/try-catch → Semantik definiert; (6) Rechtsthese „keine Verwaltung" vs. Fee-Schalter/Buybacks → v1 ohne NAV-Logik, Freeze-only, präzisierte Anwaltsfrage.
**Major, korrigiert:** (7) „Deckung >100 %" inkohärent → Akkretions-Zähler; (8) 100x-These nur für nativen Anteil; (9) Phase-0-Korb verletzt eigene Liquiditätsregel → Seeding/kleinerer Korb, DOGE-Doppelwrap raus; (10) „Oracle-frei" vs. NAV-FeeHook in v1 → NAV-Logik nach v2; (11) Connect-Funnel vs. US-Geofence → Funnel neu; (12) Backtest testet falsches Produkt / Werbe-Label fehlt → beides gefixt.
**Minor, korrigiert:** (13) „exakt 100 €" vs. Kostenregel; (14) Genesis-Verwahrung ungeregelt → Escrow im vollständigen internen Security-Scope. Dazu: Preis-Motor 2 als transient markiert; Smart-Contract-Risiko-Vorbehalt ergänzt.
