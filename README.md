# The Memes — The Memes ETF (`mETF`)

**Geplant ist ein manuell extern gestarteter Memecoin mit einem separaten Direct-
Reward-Bot. Der Bot kann tatsächlich empfangene WETH-Funds auf zehn Memecoins verteilen
und die gekauften Tokens proportional direkt an mETF-Holder senden.**

„The Memes ETF“ ist nur der Tokenname, **kein regulierter ETF**. mETF ist nicht gedeckt,
hat keinen NAV und kann nicht gegen WETH oder Reward-Tokens eingelöst werden.

## Das Modell

```text
manual external mETF launch
            │
            └── Transfer logs
                    │ scan new finalized blocks every 3 seconds
                    ▼
              frozen holder snapshot

actual WETH received by trusted operator wallet
                    │ minimum threshold
                    ▼
          10 equal typed v2/v3/v4 buys
                    │ actual token balance deltas
                    ▼
              direct pro-rata plan
                    │ batches of max. 32 recipients
                    ▼
          immutable DirectBatchPayout
                    ▼
                mETF holders
```

Die drei Sekunden sind nur der Poll-Takt für neue finalisierte Blöcke. Sie sind keine
Kauf- oder Auszahlungsgarantie. Käufe starten erst ab einem Mindestbudget und nur wenn
alle zehn Routen ihre frischen Sicherheitsgrenzen auf zwei unabhängigen RPCs bestehen
und sich über mindestens 30 Sekunden stabil reproduzieren lassen.

## Was wir nicht bauen

- keinen eigenen mETF-Contract, Pool, Hook, LP-Bootstrap oder LP-Lock;
- keine Transfer-Tax und keine Dev-/Founder-Revenue;
- keinen Vault, NAV, Redeem oder eigenen Kaufrouter;
- keine NOXA-FeeRouter-/Collect-Abhängigkeit im Bot;
- keinen Merkle-Tree, Root-Publisher oder Holder-Claim;
- keine Wallet- oder Adminfunktion auf der Marketingwebsite.

Aktuell ist ein manueller Launch über NOXA Fun geplant, aber die Botlogik hängt nicht
von NOXA ab. Falls der Launchpool eine 1-%-Fee hat, ist das eine LP-Fee und nicht
automatisch unser Reward-Budget. Nur ein echter bestätigter WETH-Zufluss der Operator-
Wallet zählt.

Die früheren v4-Hook-/Managed-Cycle-/Checkpoint-/Claim-/NOXA-Merkle-Contracts samt
alten Keeper-, Monitor-, Testnet- und Release-Pfaden sind historische Evidence und
**nicht launchfähig**.

## Wie Rewards funktionieren sollen

- Ein Manager bindet genau zehn Reward-Token-Adressen und deren typed DEX-Routen.
- Der Bot prüft vor jedem Kauf Token-/Pool-/Router-Codehash, Pair, Fee, Liquidität,
  Quote, Price Impact, Slippage, Deadline, Input-Cap und Simulation.
- Das WETH-Zyklusbudget wird in zehn gleiche Inputs geteilt.
- Nur echte Token-Balance-Deltas nach finalen Kaufreceipts werden verteilt.
- Ein finalisierter mETF-Snapshot bestimmt die Holdergewichtung.
- Pro Token gilt
  `floor(actualBought * holderBalance / eligibleSupply)`.
- Rundungsdust bleibt beim Operator, wird separat ausgewiesen und darf nur dem nächsten
  Zyklus desselben Reward-Tokens zugerechnet werden; unbekannte Tokenbewegungen stoppen.
- Wird ein Reward-Token ersetzt, bleibt sein Dust bounded im privaten Ledger gebunden;
  der Ersatz startet mit null Carry und eine spätere Rückkehr übernimmt nur den eigenen Dust.
- Der kleine unveränderliche `DirectBatchPayout` zieht per `transferFrom` direkt aus
  der Operator-Wallet zum Holder, höchstens 32 Empfänger pro Token-Batch.
- Holder müssen nichts anklicken. Es gibt keinen Claim-Button.
- Der Bot journalisiert Nonces und Receipts und sendet eine ungeklärte Transaktion nach
  einem Neustart nicht blind erneut.
- Ein neues Runtime-Ledger akzeptiert nur eine WETH-Baseline von null. Bereits
  vorhandene Funds verlangen den wiederhergestellten, geprüften Ledgerstand.

Das ist nicht trustless: Der Operator kontrolliert Funding, Tokenwahl, Snapshot,
Käufe, Approvals und Versand. Der Batchcontract blockiert den identischen Batch-Replay,
beweist aber nicht, dass der Snapshot oder die Beträge ehrlich sind.

## Kauf- und Tokenrisiko

Der aktuelle Kandidatensatz nutzt eine v2-, acht v3- und eine v4-Route. Sichtbare
Liquidität oder ein Scannerlabel ist kein Sicherheitsbeleg. Jede Route wird frisch
gequotet und muss dieselben harten Impact-, Slippage- und Per-Leg-Input-Caps bestehen.
Eine spätere versionierte Admission darf den Cap einer Route weiter absenken. Bei
Drift stoppt der Bot.

Die aktuelle Index-v4-Route ist besonders teuer: zusätzlich zur 1-%-LP-Fee erhebt ihr
gebundener Hook 3 % auf Kauf und Verkauf; die gepinnte Probe verlor im Roundtrip rund
7,81 %. Das ist offengelegt und gecappt, aber kein Qualitätsmerkmal.

Diese Caps garantieren keine Best Execution, keinen MEV-Schutz und keinen Gewinn.
Fremde Tokens können manipuliert, pausiert, besteuert, illiquide, untransferierbar oder
wertlos werden. Tax-, Rebase-, Blacklist- und ungewöhnliche Transfer-Tokens werden für
einen grünen Zyklus abgelehnt.

## Ehrlicher Status

Der Direct-Reward-Pivot ist founder-freigegeben. Lokal bestehen derzeit 103 Bot-Tests,
30 hermetische Contract-Tests plus ein opt-in Pinned-Fork-Test sowie 5 Website-Unit-
und 12 Browser-/Accessibility-Tests. Die kontrollierte Bot-Generalprobe umfasst 700
Holder, zwei identische Replays, zehn typed Käufe, Crash/Restart, 220 bounded Batches
und 7.000 Transfers. Ein SHA-256-adressiertes repository-only Clean-Clone-Bundle wird
in CI doppelt erzeugt, veröffentlicht und nach Download verifiziert. Live-Identitäten,
Deployment-/Runtime-Evidence, aktuelle Route-Stabilität, echte Operations, Security
und Schweizer Legal-Gates fehlen weiterhin.
Es gibt keinen gültigen Mainnet-Launch-Candidate und keine garantierte Reward-Automation.

`thememes.finance` bleibt bewusst extrem simpel: vor Launch führt ausschließlich ein
Link zum offiziellen X-Auftritt; nach onchain verifiziertem Launch darf genau der
offizielle Coin-Link hinzukommen. Keine Wallet, kein Claim, Dashboard, Live-Rewards,
Admin-Oberfläche, GitHub-Link oder weitere Navigation. Technische Evidence und
Monitoring laufen getrennt von der Landingpage.

Normative Dokumente:

- [`MASTERPLAN.md`](./MASTERPLAN.md)
- [`docs/reward-v1/ARCHITECTURE.md`](./docs/reward-v1/ARCHITECTURE.md)
- [`docs/reward-v1/VERIFICATION.md`](./docs/reward-v1/VERIFICATION.md)
- [`LAUNCH-CHECKLIST.md`](./LAUNCH-CHECKLIST.md)
- [`README.md`](./README.md)
- [`AGENTS.md`](./AGENTS.md)

Präzedenz: Masterplan für Produktwahrheit, Architektur für Technik, Verifikation für
Gates und Checkliste für Evidence-Status; README und AGENTS sind daraus abgeleitet.

## Risiko und Recht

**EXTERNALLY UNAUDITED — TOTAL LOSS POSSIBLE.** Operator-, Wallet-, Snapshot-, RPC-,
DEX-, Router-, Quoter-, Pool-, MEV-, Slippage-, Liquiditäts-, Reward-Token-, Gas-,
Chain- und Rechtsrisiken bleiben. Rewards können null, klein, verspätet, fehlerhaft,
unzustellbar oder wertlos sein.

Der Founder sitzt in der Schweiz. Betreiber-/Issuer-Identität, projektgenaue Counsel-/
FINMA-Einordnung, Zieljurisdiktionen, Terms, Privacy und Risk Notice sind vor dem
Mainnet-Launch harte Gates.

Öffentlich sagen wir **Rewards**, niemals Dividende, Yield oder passives Einkommen.
Nichts in diesem Repository ist Finanz-, Rechts- oder Steuerberatung.

## Sicherheit

- Robinhood Mainnet: Chain-ID `4663`
- Robinhood Testnet: Chain-ID `46630`, ausschließlich Faucet-ETH und wertlose Mocks
- Dry-run ist Default; kein Mainnet-Broadcast aus Codex oder CI
- keine Seed Phrase oder Private Keys in Issues, PRs, Dateien, Browserformularen oder Chats
- Live-Operator-Key ausschließlich im lokalen OS-Keychain-/Secret-Manager
- Mainnet-Live-Signing erst nach separatem Security-, Operations-, Legal- und Founder-PASS
