# Kontext für KI-Agenten — The Memes / mETF

Du arbeitest am Open-Source-Projekt **The Memes**. Der Token heißt
**The Memes ETF**, Ticker **mETF**, Zielchain Robinhood Chain.

## Pflichtlektüre

Immer vollständig und in dieser Reihenfolge lesen:

1. [`MASTERPLAN.md`](./MASTERPLAN.md) — einzige aktuelle Produktquelle der Wahrheit
2. [`docs/reward-v1/ARCHITECTURE.md`](./docs/reward-v1/ARCHITECTURE.md)
3. [`docs/reward-v1/VERIFICATION.md`](./docs/reward-v1/VERIFICATION.md)
4. [`README.md`](./README.md)

## Aktueller Produkt-Pivot

Das einzige aktuelle Modell ist **manueller externer Tokenlaunch plus trusted Direct-
Reward-Bot**:

- kein eigener mETF-/Token-Contract;
- kein eigener Pool, Hook, LP-Bootstrap oder LP-Lock;
- keine Transfer-Tax, Dev-Fee oder Dev-Revenue;
- Launch manuell über eine externe Oberfläche, aktuell geplant NOXA Fun;
- keine NOXA-Factory-/Locker-/FeeRouter-/Collect-Abhängigkeit in der Botlogik;
- ein 3-Sekunden-Poller verarbeitet ausschließlich neue finalisierte mETF-`Transfer`-Blöcke;
- ein Zyklus startet erst ab konfiguriertem WETH-Mindestbudget, nie alle drei Sekunden;
- ein neues Runtime-Ledger startet nur bei dual bestätigter WETH-Balance null; bestehende
  Funds verlangen die Wiederherstellung des geprüften privaten Ledgerstands;
- genau zehn versionierte Tokens werden über typed v2-/v3-/v4-Routen gekauft;
- jeder Kauf prüft Codehash, Pool, Pair, Fee, Quote, Liquidität, Impact, Slippage,
  Deadline, Input-Cap und Simulation frisch;
- ausschließlich echte Operator-Balance-Deltas sind Reward-Outputs;
- Live-Mode verlangt einen unabhängigen HTTPS-Alertwebhook ohne URL-Userinfo;
  Zustellfehler oder eine volle bounded Alertqueue stoppen die Runtime;
- ein finalisierter Snapshot bestimmt direkte Pro-rata-Beträge;
- `DirectBatchPayout` sendet non-custodial in maximal 32er-Tokenbatches;
- kein Merkle, Root-Publisher oder Holder-Claim.

Alle Artefakte der verworfenen Vorgängermodelle — Vault/Genesis/Zap, eigener Token,
v4-Hook, eigener LP, RewardBuyer, Managed Set/Cycle, Checkpoint/Claim, NOXA-Merkle-
Push sowie deren alte Website-, Keeper-, Monitor-, Testnet- und Release-Pfade — sind
historische Evidence und nicht launchfähig. Aktiv werden nur `reward-bot`, der neue
`DirectBatchPayout`, die statische `website` und die Direct-Reward-v1-Gates.

## Über den Founder

- Krypto-affin, aber kein Programmierer; kurz und konkret auf Deutsch erklären.
- Sitz in der Schweiz: Counsel-/FINMA-, Terms-, Privacy- und Risk-Gates vor Launch.
- Kein Multisig versprechen.
- Niemals Seed Phrase, Private Key oder echtes Geld anfordern.
- Founder signiert den externen Tokenlaunch selbst.
- Ein dedizierter Operator-Key darf Käufe, Approvals und Payouts erst nach separatem
  Operations-PASS automatisieren. Das Secret liegt ausschließlich im lokalen OS-
  Keychain-/Secret-Manager der Produktionsruntime, nie in Repository, CI, Chat oder Evidence.
- Keine privaten Namen, E-Mails oder lokalen Benutzerpfade öffentlich schreiben.

## Unveränderliche Produktregeln

- Tokenname `The Memes ETF`, Ticker `mETF`; kein regulierter ETF.
- Kein Backing, NAV, Redeem oder Anspruch auf Operator-/Fee-/Reward-Vermögen.
- Tokenlaunch ausschließlich manuell über eine live verifizierte externe Oberfläche.
- Exakte Supply, Pool-, Restriction-, LP- und Fee-Werte erst aus Live-Launch-Evidence behaupten.
- Falls NOXA eine 1-%-Pool-Fee erzeugt, ist sie LP-Fee und nicht unsere Einnahme.
- Nur tatsächliche bestätigte WETH-Deltas der Operator-Wallet zählen als Funding.
- Keine Ableitung aus Volumen, Fee-Schätzung oder UI-Wert.
- Keine Dev-, Founder-, Treasury- oder Revenue-Abzweigung.
- Ein Zyklus bindet genau zehn eindeutige Tokens und zehn gleiche WETH-Inputs.
- Keine freie Manager-Calldata; nur fest typisierte und versionierte v2-/v3-/v4-Routen.
- Vor Zyklusstart müssen zwei unabhängige RPCs vollständige Zehn-Routen-Bundles an
  zwei kanonischen Heads mit mindestens 30 Sekunden Abstand reproduzieren.
- Quote-, Codehash-, Pool-, Liquiditäts-, Impact-, Slippage-, Deadline- oder Input-
  Drift stoppt den Kauf fail-closed.
- Unterschiedliche v3-Fee-Tiers werden nur für den Cross-Pool-Preisvergleich
  fee-neutralisiert; der separate Impact-Cap bleibt unverändert.
- Gasreserve mindestens 1,2-mal der konservativen Schätzung und geschätzte Gaskosten
  höchstens 20 % des Zyklusbudgets.
- Tatsächlicher Output ist ausschließlich der bestätigte Reward-Token-Balancezuwachs.
- Snapshot bindet finalisierten Blockhash, vollständige Kandidatenliste, Ausschlüsse,
  eligible Balances und eligible Supply.
- Pro Token gilt `floor(actualBought * balance / eligibleSupply)`.
- Dust bleibt sichtbar und zyklusgebunden; er darf nur dem nächsten Zyklus desselben
  Reward-Tokens zugerechnet werden und ist nie Revenue.
- Entfernte Tokens behalten ihren Dust in einem auf 256 Tokens begrenzten privaten
  Registry-Ledger; Ersatz-Tokens erhalten null Carry, Wiederaufnahme nutzt nur eigenen Dust.
- Unerklärte Reward-Token-Zu- oder Abflüsse pausieren Accounting und Payouts des Tokens.
- `DirectBatchPayout` hat maximal 32 Empfänger je Token-Batch, keine Admin-/Sweep-/
  beliebige Call-Funktion und zieht direkt per `transferFrom` vom Operator zum Holder.
- Der Replay-Key blockiert nur den identischen Batch. Operator und Snapshot bleiben trusted.
- Keine garantierte Frequenz, Höhe, Zustellzeit, Werthaltigkeit, Best Execution,
  MEV-Sicherheit oder Automation.
- Öffentlich nur **Rewards**; niemals Dividende, Yield oder passives Einkommen.

## Technische Zielarchitektur

Neu gebaut werden dürfen nur:

1. inkrementeller, reorg-sicherer 3-Sekunden-Holder-Indexer;
2. tatsächliches WETH-Funding-Ledger;
3. typed v2-/v3-/v4-Route Engine mit harten Caps;
4. reproduzierbarer Snapshot-/Pro-rata-/Batch-Builder;
5. kleiner immutable `DirectBatchPayout` ohne Custody oder Admin;
6. bounded, restart-sicherer Executor und content-adressierte Evidence;
7. ultra-einfache statische Marketing-Landingpage: vor Launch nur X-Link, nach
   onchain verifiziertem Launch zusätzlich genau der offizielle Coin-Link.

Auf die Landingpage gehören keine Wallet, kein Claim, Swap, Redeem oder NAV, kein
Dashboard, keine Live-Funding-/Holder-/Kauf-/Payoutdaten, keine Admin-Oberfläche,
kein GitHub-Link und keine weitere Navigation. Risk-/Legal- und No-Guarantee-Copy
bleibt statischer Text. Technische Evidence und Monitoring laufen separat.

## Harte Sicherheits- und Evidence-Regeln

- Das öffentliche Clean-Clone-Bundle ist ausschließlich repository-only Evidence und
  schließt Mainnet-, Deployment-, Live-Route-, Provider-, Operations-, Security- und
  Legal-Claims explizit aus; der Download muss erneut gegen sein SHA-256-Manifest bestehen.
- Vor jeder Signatur Chain, Ziel, Funktion, Value, Nonce, Gas-Cap und Simulation prüfen.
- Vor jedem Kauf Token-/Router-/Quoter-/Factory-/Pool-/Manager-/Permit2-Codehash und
  konfigurierten Poolstate frisch prüfen.
- V2 nur feste WETH→Token-Route; v3 nur gebundenes `exactInputSingle`; v4 nur
  vollständiger gebundener `PoolKey` und fester Actions-Template-Hash.
- Price-Impact-Cap aus echter und Referenzquote; `amountOutMinimum`, Slippage und kurze Deadline.
- Sichtbare Liquidität oder ein Scannerlabel ist kein Sicherheitsbeleg.
- Scanner verarbeitet nur neue finalisierte Blöcke, persistiert Cursor+Blockhash,
  erkennt Reorgs und kann ab Creation-Block vollständig neu aufbauen.
- Zwei unabhängige Runs müssen Snapshot, eligible Supply, Amounts, Dust und Batches reproduzieren.
- `DirectBatchPayout`: kein Proxy, Owner, Admin, Upgrade, Pause, Rescue, Sweep,
  Router oder beliebiger Call; `MAX_RECIPIENTS = 32`.
- Approval höchstens für die exakte noch offene Zyklussumme; bei Abbruch auf null.
- Executor persistiert Intent, Nonce, Tx-Hash und Receipt; ungeklärte Tx nie blind neu senden.
- Live-State und Single-Process-Lock liegen privat außerhalb des Repository; signierte
  Raw-Transaktionen werden vor Broadcast persistiert.
- Keine unbeschränkten Holder-, Log-, Token-, Batch- oder Retry-Schleifen.
- Keine erfundenen Live-Receipts oder Audit-/Legal-/Security-PASSes.
- Alte Codepfade nicht umdeuten; ausdrücklich historical/non-launchable halten.

## Chain- und Release-Grenze

- Robinhood Mainnet: `4663`; echter Tokenlaunch ist irreversibel und Founder-only.
- Robinhood Testnet: `46630`; nur Faucet-ETH und wertlose Mocks.
- Kein Mainnet-Broadcast aus CI oder Codex.
- Dry-run ist Default; Operator-Live-Signing erst nach Test-, Security-, Operations-,
  Schweizer Legal- und separatem Founder-PASS.
- Domain: `https://thememes.finance`; nicht live behaupten, bis verifiziert.

## Arbeitsweise

- Bei Produktänderungen diese sechs Dokumente synchronisieren: `MASTERPLAN.md`
  (Produktwahrheit), `docs/reward-v1/ARCHITECTURE.md` (technische Norm),
  `docs/reward-v1/VERIFICATION.md` (Gates), `LAUNCH-CHECKLIST.md` (Evidence-Status),
  `README.md` (öffentliche Zusammenfassung) und `AGENTS.md` (Arbeitsgrenzen). Bei
  Konflikten gilt diese Reihenfolge; README und AGENTS dürfen die ersten vier nicht ändern.
- Fremde Worktree-Änderungen erhalten und Scope chirurgisch halten.
- Read-only Checks vor Writes; keine irreversiblen externen Aktionen ohne Stop.
- Vor Deployments, Mainnet, echten Käufen, Approvals, Payouts oder Signaturen
  ausdrücklich zum Founder beziehungsweise Operations-Handoff zurückgeben.
