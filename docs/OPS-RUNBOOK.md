# Ops-Runbook — mETF Betrieb

> **GESPERRTER ALTENTWURF:** Dieses Dokument beschreibt noch die verworfene
> Multisig-/Owner-/Rotationsarchitektur und enthält nicht die finalen Contract-ABIs.
> Keine darin gezeigte Transaktion ausführen. Es wird erst nach dem vollständigen
> deterministischen Testnet-Deployment durch das receipt-gebundene Phase-0-Runbook
> ersetzt. Verbindlich sind bis dahin ausschließlich `MASTERPLAN.md` und die freigegebene
> Phase-0-Spezifikation.

> Was nach dem Launch wöchentlich und im Notfall zu tun ist. Für den Founder / das Ops-Team.
> Grundsatz: Das Protokoll läuft ohne Betreiber. Ops ist **Überwachung + Negativ-Eingriffe**,
> nie Geldbewegung. Es gibt keine Funktion, die Nutzergeld entnimmt — auch nicht für uns.

## 0. Rollen & Schlüssel

| Rolle | Wer | Kann |
|-------|-----|------|
| Owner (Launch) | **Multisig** (mind. 2-von-3) | Quarantäne, Mint-Pause, Redeem-Pause (max 7d), Routen setzen, FeeHook-Breaker |
| Owner (später) | **Timelock** vor Multisig | dasselbe, aber 48h vorangekündigt |
| Owner (Endziel) | Governance / verbrannt | Abgabe der Restrechte |
| Deployer-EOA | Einzelschlüssel | NUR bis Ownership-Transfer; danach entwertet |

**Owner-Rechte sind ausschließlich Negativ-Rechte.** Kein Mint über den Vault hinaus, kein
Blacklist, kein Geldzugriff, kein Contract-Upgrade (Contracts sind unveränderlich).

Ownership-Übergabe direkt nach Launch:
```bash
MULTISIG=0x<safe> VAULT=0x<vault> ROUTER=0x<router> FEEHOOK=0x<hook> \
forge script script/TransferOwnership.s.sol --tc TransferOwnership \
  --rpc-url robinhood_mainnet --private-key $DEPLOYER_KEY --broadcast
```
Das Skript prüft, dass der Transfer wirksam wurde. Danach den Deployer-Schlüssel als
entwertet behandeln (nichts mehr besitzt er).

## 1. Wöchentlicher Ablauf (Phase 1+, sobald Rotation aktiv)

> Phase 0 hat KEINE Rotation — dann ist der wöchentliche Teil nur „Scan lesen + Health-Check".

1. **Scanner laufen lassen** (Freitag):
   ```bash
   cd scanner && python3 scan.py
   ```
   Liest `reports/scan-<datum>.md`. Prüfen:
   - Bestehen alle 5 aktuellen Korb-Coins weiterhin die Gates? (Abschnitt „Abgleich")
   - Neue Flags (Honeypot, Konzentration, Owner nicht renounced)?
   - Gibt es einen Herausforderer, der ein Mitglied klar schlägt?
2. **Rotations-Entscheidung** trifft der ALGORITHMUS, nicht der Mensch. Ops verifiziert nur,
   dass die On-Chain-Ausführung dem Scanner-Ergebnis entspricht, und beobachtet das
   48h-Einspruchsfenster. Kein diskretionäres Eingreifen — sonst „Verwaltung" (Rechtsrisiko §7).
3. **Health-Check** (jederzeit, siehe Abschnitt 3).
4. **NAV-Ticker / Vault-Report** posten (Transparenz): Bestände + Coins-pro-Token + Explorer-Link.

## 2. Notfall-Playbook

| Symptom | Sofortmaßnahme | Befehl / Aktion |
|---------|----------------|-----------------|
| Ein Korb-Coin wird gerugged (Liquidität weg, Insider-Dump) | Coin quarantänen (stoppt nur Käufe, Redeem liefert ihn weiter) | Multisig ruft `vault.setQuarantine(token, true)` |
| Verdacht auf Contract-Exploit (Vault/Router) | Mint pausieren; NUR bei aktivem Exploit Redeem für max 7d pausieren | `vault.setMintPaused(true)` bzw. `vault.pauseRedeem(<=7d)` |
| Verdacht auf FeeHook-Fehler | Hook-Breaker → statische Basisgebühr | `feeHook.setBreaker(true)` |
| Sniper-/Sandwich-Welle beim Launch | nichts — FeeHook-Decay ist Absicht; beobachten | — |
| Falsch-Quarantäne (Coin war doch ok) | Quarantäne lösen | `vault.setQuarantine(token, false)` |

**Wichtig — was NICHT geht (by design):**
- Redeem länger als 7 Tage blockieren → unmöglich, läuft automatisch ab.
- Nutzergeld „retten"/verschieben → keine solche Funktion existiert.
- Contracts patchen → unveränderlich; ein Fix heißt neue Version + freiwilliger Umzug.

## 3. Health-Check (jederzeit ausführbar)

```bash
# Ersetze Adressen aus docs/DEPLOYMENTS.md
export RPC=https://rpc.mainnet.chain.robinhood.com
cast call $VAULT 'tokenCount()(uint256)' --rpc-url $RPC          # == 5?
cast call $METF  'totalSupply()(uint256)' --rpc-url $RPC          # plausibel?
cast call $VAULT 'mintPaused()(bool)' --rpc-url $RPC              # false im Normalbetrieb
cast call $VAULT 'redeemPausedUntil()(uint64)' --rpc-url $RPC     # 0 oder vergangen
# Deckung stichprobenartig: Vault-Bestand jedes Coins > 0
for T in $CASHCAT $DIH $ARROW $MARIAN $CHAIN; do
  cast call $T 'balanceOf(address)(uint256)' $VAULT --rpc-url $RPC
done
```
Automatisierbar als Cron, der bei Abweichung (Pause aktiv, Bestand 0, Supply-Sprung) alarmiert.

## 4. Grenzen dieses Runbooks

- Layer-5-Tripwires (24/7 automatische Quarantäne) sind im MASTERPLAN §5 als Off-Chain-Dienst
  vorgesehen, aber noch nicht implementiert — bis dahin ist der Health-Check + manuelle
  Quarantäne die Absicherung.
- Multisig-Setup (Safe o. ä.) und Timelock-Deployment sind vor Mainnet zu erledigen (nicht
  Teil dieses Repos; Standard-Tooling).
- Alles hier setzt voraus, dass der Ownership-Transfer nach Launch ausgeführt wurde.
