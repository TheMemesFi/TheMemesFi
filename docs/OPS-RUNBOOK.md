# Ops-Runbook — mETF Phase 0

> Dieses Runbook gilt erst zusammen mit dem verifizierten Deployment-Receipt des konkreten
> Release-Commits. Adressen niemals aus Chat, Screenshots oder alten Dokumenten übernehmen.

Phase 0 verwaltet keinen Korb: keine Rotation, kein Rebalancing und keine Entnahme von Vault-
oder Nutzervermögen. Ops beobachtet und kann nur die begrenzten Guardian-Negativrechte ausüben.

## Rollen

| Rolle | Dauerhafte Möglichkeiten |
|---|---|
| Vault-Guardian | Mint pausieren/öffnen, einen festen Korb-Coin quarantänen/freigeben, Redeem höchstens 24 h pausieren, früh öffnen, alle Guardian-Rechte endgültig abgeben. |
| Hook-Guardian | Projektgebühr des kanonischen Pools nur senken; Rechte endgültig abgeben. Null Prozent ist terminal. |
| Fee-Empfänger | Empfängt ausschließlich `FeeCollector.flush()`; kann keine Assets aus Vault, Router, Genesis oder Lock ziehen. |
| Keeper | Führt nur bereits committed Genesis-Tranchen innerhalb der festen Grenzen aus. |
| Opener/Capacity-Signer/Founder | Nur Launch-Sequenz; kein späterer Korb- oder Nutzerasset-Zugriff. |

Es gibt keinen Owner, kein Multisig-/Timelock-Versprechen, keinen Upgradepfad und keine
`transferOwnership`-Sequenz. Eine Änderung dieser Rollen erfordert einen neuen Contractgraph.

## Täglicher Read-only-Check

1. Exakten Release-Commit und Deployment-Receipt laden; Receipt- und Runtime-Codehashes verifizieren.
2. Watchdog-Heartbeat, letzten erfolgreichen Scan, offene Incidents und RPC-/Sequencer-Status prüfen.
3. On-chain prüfen:
   - `BasketVault.mintPaused()` und `manualMintPaused()`;
   - alle fünf `quarantined(token)`;
   - `redeemPausedUntil()` und `nextRedeemPauseAllowedAt()`;
   - `FeeHook.projectFeeBps()` und beide Guardian-Adressen;
   - `GenesisEscrow.state()`, offene Deferred Claims und Refund/Recovery-Ansprüche;
   - `FeeCollector.recordedUnflushedFees()` gegen den tatsächlichen ETH-Bestand;
   - `LiquidityLock.lockedTokenId()` gegen `PositionManager.ownerOf(tokenId)`;
   - fünf reale Vault-Bestände, `accountedBalance(token)`, mETF-Supply und Deferred Units.
4. DEX- und Vault-Zahlen getrennt melden: mETF/ETH-LP-Liquidität ist nicht der Korbwert.
5. Beobachtungen mit Blocknummer, Blockhash, UTC-Zeit und Receipt-Hash archivieren.

Read-only-Kommandos dürfen nur Adressen aus dem Receipt verwenden. Der vollständige automatisierte
Pfad ist der versionierte Watchdog; spontane Shell-Schleifen sind kein Release-Beleg.

## Incident-Entscheidung

| Beobachtung | Zulässige Sofortmaßnahme | Grenze |
|---|---|---|
| Korb-Coin oder seine Liquidität wirkt kompromittiert | Coin im Vault quarantänen; dadurch stoppt neues Minting. | Coin bleibt Teil des unveränderlichen Korbs. Redeem/Claims werden nicht umgedeutet. |
| Verdacht auf aktiven Vault-/Router-Exploit | Mint pausieren; nur bei begründetem aktivem Risiko Redeem pausieren. | Redeem-Pause maximal 24 h; danach mindestens 7 Tage keine neue Pause. |
| Hook-Gebührenpfad wirkt fehlerhaft | Projektgebühr irreversibel auf einen niedrigeren Wert, notfalls 0, senken. | Nie erhöhen oder wiederherstellen; LP-Fee bleibt 0,30 %. |
| RPC/Sequencer/Indexer gestört | Website auf blockierenden Degraded-State stellen, keine neuen Writes empfehlen. | Kein lokaler Cache darf als aktuelle Chain-Wahrheit erscheinen. |
| Nur Preis-/Liquiditätsvolatilität | Warnung und Slippage/Cap neu bewerten. | Kein Guardian-Pfad garantiert oder stützt den Marktpreis. |

Vor jedem Guardian-Write müssen vier Dinge schriftlich vorliegen: Incident-ID und Evidenz,
exakte Chain/Contract/Function/Argumente, erwarteter Zustandswechsel und klare Abbruchbedingung.
Keine Raw-Private-Keys in CLI, Repository, CI oder Logs. Nach Ausführung Receipt und neuen Zustand
am selben bestätigten Block archivieren.

## Deferred Claims

- Ein fehlgeschlagenes Redeem-Bein erzeugt anteilige Claim-Units, keinen fixen alten Coinbetrag.
- Der Nutzer darf Teilmengen claimen; offene Units teilen Rebase, Donation, Verlust und Erholung proportional.
- Ops führt Claims nicht für Nutzer aus und ersetzt keine ausgefallenen fremden Token.
- Ein offener Claim ist weder garantierter Dollarwert noch Garantie späterer Übertragbarkeit.

## Fee-Betrieb

- Offizieller ETH-Zap: 1 % bei Ein- und Ausstieg.
- Kanonischer mETF/ETH-Pool: 1 % auf die native ETH-Seite je Richtung; dazu 0,30 % statische LP-Fee.
- Genesis: einmalig 1 % der Teilnehmer-Einzahlungen reserviert; erst `Finalized` verdient und
  überweist die Gebühr. `Refund`/`Recovery` gibt sie anteilig zurück; der Genesis-Basket-Entry
  berechnet keine zweite Zap-Gebühr.
- Direkte Vault-Aktionen, Transfers und fremde Pools können die Projektgebühr umgehen.
- `FeeCollector.flush()` überweist nur an den unveränderlichen Empfänger. Vor/nach dem Flush müssen
  gemessener Bestand, aufgezeichnete Gebühren, Transferbetrag und kumulierter Zähler übereinstimmen.

## Unmögliche oder verbotene Maßnahmen

- Korb austauschen, Gewichte zurücksetzen oder rebalancen.
- Vault-/Lock-Assets retten, sweepen oder als LP-Kapital umwidmen.
- Projektgebühr erhöhen, dynamische NAV-/Sniper-Tax aktivieren oder Nutzer blacklisten.
- Einen alten Incident ohne neue On-chain-Evidenz als gelöst markieren.
- Mainnet-Writes aus einem automatischen Health-Check senden.

Das Founder-Signing-Verfahren steht separat in `docs/MAINNET-SIGNING-RUNBOOK.md`; bis dieses
content-addressed vorliegt und Task 20 grün ist, bleibt jeder Mainnet-Write gesperrt.
