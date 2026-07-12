# The Memes Direct Reward v1 — Monitoring- und Incident-Runbook

Stand: 12. Juli 2026
Status: technische Norm; kein laufender 24/7-Mainnet-Betrieb behauptet

Dieses Runbook gilt ausschließlich für den trusted Direct-Reward-Bot aus
[`ARCHITECTURE.md`](./ARCHITECTURE.md). NOXA-FeeRouter-, Merkle-, Root-, Claim-, Vault-,
Hook- und Managed-Cycle-Monitoring gehört zu verworfenen Vorgängermodellen und darf
keinen aktuellen Status erzeugen.

## Sicherheitsgrenze

- Monitoring besitzt keinen Key und keinen eigenen Broadcast-Pfad.
- `healthy` ist nur ein beobachteter technischer Zustand, kein Audit, keine
  Rewardgarantie und kein Legal-PASS.
- Unverfügbare, widersprüchliche oder nicht reproduzierbare Daten sind `unknown` oder
  `critical`, niemals stillschweigend grün.
- Automatisches Signing bleibt bis zum separaten Operations-, Security-, Legal- und
  Founder-PASS aus.
- Die Runtime emittiert redigierte `retrying`-, `failed`- und `recovered`-Events nach
  stdout und sendet sie in Live-Mode zusätzlich an einen verpflichtenden unabhängigen
  HTTPS-Webhook. Ein Startup-Probe läuft vor Scanner-/Runtime-Arbeit. Fehlgeschlagene
  Zustellung oder eine volle bounded Queue stoppt die
  Runtime. Der echte Endpoint oder ein privates URL-Token bleibt ausschließlich im
  Host-Secret-Store und nie in Repository, CI, Chat, Logs oder Evidence.

## Gebundene Produktionsidentität

Ein Lauf bindet mindestens:

- Chain `4663`, zwei unabhängige Produktions-RPCs und einen finalisierten Block;
- verifizierte mETF-Adresse, Creation-Block und kanonische mETF-Pools;
- veröffentlichte Operator-Wallet, WETH und deployed `DirectBatchPayout` samt Runtime-Hash;
- Hash der aktiven Konfiguration und genau zehn versionierte Reward-Routen;
- Holder-Checkpoint, offenen Cycle-State und Transaction-Journal;
- Gas-, Input-, Impact-, Slippage-, Deadline- und Zyklus-Caps.

Fehlt eine Identität oder weicht sie ab, bleibt Live-Mode fail-closed.

## Statusfamilien

| Familie | Kritische Abweichung |
| --- | --- |
| `chain` | falsche Chain, Finalitäts-/Blockhash-Drift oder RPC-Dissens |
| `scanner` | Cursorstillstand, Reorg ohne sauberen Rebuild, Supply-/Balance-Divergenz |
| `funding` | unbekannter WETH-Abfluss, Doppelzählung oder offene konkurrierende Reservierung |
| `gas` | Reserve unter 1,2× Schätzung oder geschätzte Kosten über 20 % des Zyklusbudgets |
| `route` | Codehash-, Factory-, Pool-, Fee-, Hook-, Quote-, Impact- oder Liquiditätsdrift |
| `purchase` | stale Plan, Simulation/Revert, ungeklärte Tx oder Output-Balance-Delta unplausibel |
| `snapshot` | Blockhash-, Ausschluss-, Holder- oder eligible-Supply-Abweichung |
| `payout` | Allowance-, Batch-ID-, Receipt-, Replay- oder Holder-Delta-Abweichung |
| `inventory` | Reward-Token-Bestand weicht von Output, offenem Plan und tokengebundenem Dust ab |
| `signer` | falscher Sender, Nonce-Lücke, unbekanntes Target/Calldata oder Key-Dateifehler |

## Normaler Betrieb

1. Der Holder-Loop prüft alle drei Sekunden ausschließlich neue finalisierte Blöcke.
2. Der Cycle-Loop prüft im 30-Minuten-Takt Funding und Gates. Unter Mindestbudget oder
   bei einem roten Gate wird nichts gekauft.
3. Vor jedem einzelnen Kauf werden Route, Quote, Caps und Simulation frisch geprüft.
4. Nach jedem Receipt wird nur der tatsächliche Operator-Balancezuwachs gebucht.
5. Payouts verwenden den eingefrorenen Snapshot, exakte Allowances und höchstens 32
   sortierte Empfänger je Token-Batch.
6. `COMPLETE` ist erst zulässig, wenn alle geplanten Batch-IDs onchain ausgeführt,
   alle Receipts kanonisch, alle Allowances null und alle Restbestände als Dust erklärt sind.

Ein geplanter Takt ist keine Lieferfrist. Ein offener oder pausierter Zyklus darf nie als
vollständig dargestellt werden.

## Automatische Stop-Bedingungen

Neue wirtschaftliche Calls stoppen bei:

- RPC-Dissens, Reorg oder nicht finalem Referenzblock;
- unbekannter WETH-/Reward-Token-Bewegung oder unbekannter Allowance;
- Codehash-/Pool-/Route-Drift oder CASHCAT-Referenzabweichung über dem Cap;
- Impact, Slippage, Input, Gas, Deadline oder Quote-Alter außerhalb der Caps;
- partiell gekauftem Zyklus, ungeklärter Nonce oder Pending-/Dropped-/Replaced-Tx;
- Snapshot-/Manifest-Hash-Drift oder widersprüchlicher Batch-Evidence;
- Key-, Signer-, Target-, Calldata- oder Runtime-Identitätsabweichung.

Der 3-Sekunden-Scanner darf bei einem pausierten Reward-Zyklus read-only weiterlaufen.

## Restart und Recovery

1. Bot stoppen; keine neue Nonce und keinen Ersatzcall erzeugen.
2. Letzten atomaren Cycle-State und Transaction-Journal verifizieren.
3. Für eine signierte ungeklärte Transaktion nur den exakt gespeicherten Raw-Bytestring
   erneut broadcasten oder seinen Receipt abfragen; niemals neu signieren oder blind ersetzen.
4. `executedBatch(batchId)` und kanonischen Receipt prüfen, bevor ein Payout fortgesetzt wird.
5. Bei Abbruch offene Token-Allowances explizit auf null setzen.
6. Erst nach zwei übereinstimmenden RPC-Reads, geklärter Nonce und menschlicher Prüfung fortsetzen.

## Incident-Ablauf

1. Wirtschaftliche Calls pausieren; Scannerzustand read-only sichern.
2. Config, finalisierten Block, Codehashes, Quotes, Simulationen, Raw-Tx-Hashes,
   Receipts, Balances, Allowances und Journale content-adressiert sichern.
3. Incident einer Statusfamilie zuordnen und betroffene Token/Zyklen benennen.
4. Bei Keyverdacht zuerst Host isolieren, dann Pending-Nonces klären und Allowances
   über eine getrennt geprüfte Founder-/Operator-Aktion widerrufen.
5. Keine Historie überschreiben und keinen neuen Zyklus zur kosmetischen Korrektur starten.
6. Recovery erst nach neuem unabhängigen Lauf und dokumentierter menschlicher Freigabe.

## Öffentliche Evidence

Ein technischer Status nennt Source-Commit, Config-Hash, Chain, Blocknummer/-hash,
Laufzeit, Ergebnis je Gate, offene Incidents und den Hash des vorherigen Eintrags.
Secrets, rohe Keys, lokale Benutzerpfade und Provider-Credentials sind verboten.

Die Marketing-Landingpage zeigt bewusst keine Live-Holder-, Funding-, Kauf-, Payout-
oder Admin-Daten. Monitoring und technische Evidence bleiben getrennte Release-Artefakte.
