# Interner Security-Scope — mETF Phase 0

> mETF startet nach Founder-Entscheidung **ohne externes Audit**. Dieses Dokument ist deshalb
> kein Audit-Siegel und keine Aussage über Fehlerfreiheit. Es definiert den zwingenden internen
> Review-Scope des finalen Release-Commits.

## Scope

| Bereich | Sicherheitskern |
|---|---|
| `METF` | Nur der unveränderliche Vault darf minten/burnen; keine Blacklist- oder Owner-Sonderrechte. |
| `BasketVault` | Virtual Shares, gemessene Token-Deltas, proportionale Mint-/Redeem-Mathematik, Deferred-Unit-Claims, Reentrancy und begrenzte Guardian-Rechte. |
| `ZapRouter` | Fünf finalisierte Routen, exakt eine Projektgebühr, Inventar-/Allowance-Hygiene, partielle Sell-Fehler und Claim-Buchhaltung. |
| `FeeCollector` | Drei endgültige Quellen, genaue Gebührenzählung, Flush nur an den unveränderlichen Empfänger. |
| `FeeHook` | Ein kanonischer Pool-Key, Exact-Input-only, v4-Deltagleichungen, partielle Fills, native Gebührenabrechnung und nur monotone Fee-Reduktion. |
| `GenesisEscrow` | Frische EIP-712-Capacity-Receipts, 72h-Fenster, Rückzüge, TWAP, zehn Commit/Reveal-Tranchen, Refund/Recovery und faire Claims. |
| `LiquiditySeedEscrow` | Festes Founder-Budget, gemessene Seed-Käufe, proportionaler Vault-Mint, konservativer Startpreis und atomare Finalisierung. |
| `LiquidityLock` | Akzeptiert genau das erwartete PositionManager-NFT; kein Transfer-, Approval-, Collect-, Rescue- oder beliebiger Call-Pfad. |
| Deployment/Scanner | Standard-Bytecode, CREATE/CREATE2-Graph, Setup-Erasure, Header-/State-Proofs, Source-A-Rebuild, Admission und Capacity-Evidence. |
| Website/Operations | Receipt-gebundene Adressen, fail-closed Wallet-Writes, richtige Gebühren-/Risikocopy, Browserflows, Watchdog und Incident-Lifecycle. |

## Zwingende Invarianten

1. Pro Coin basieren Eigentumsanteile auf `mETF totalSupply + offene Deferred Units`; keine Donation,
   Rebase oder Rundung darf eine Anspruchsgruppe still bevorzugen.
2. Jeder Tokenzugang/-abgang wird als tatsächliches `balanceOf`-Delta gemessen. Fee-on-transfer,
   Sender-Surcharge, kaputte Rückgabewerte und unqueryable Balances dürfen keinen Phantomwert erzeugen.
3. Ein fehlerhaftes Redeem-Bein blockiert die vier gesunden Beine nicht; sein Claim bleibt anteilig
   und muss in frei wählbaren Teil-Units fortsetzbar sein.
4. Router und Escrows können keine nicht verbuchten Nutzerbestände als Gebühren, Refund oder Seed ausgeben.
5. Projektgebühr wird pro offiziellem Pfad exakt einmal gezählt; Transfers, direkte Vault-Aktionen und
   fremde Märkte sind nicht fälschlich als gebührenpflichtig dargestellt.
6. Genesis kann nur mit frischem, korrekt signiertem, graph-/route-/seedgebundenem Capacity-Receipt öffnen
   und committen; objektive Kapazitätsfehler dürfen keine ungültige Signatur legitimieren.
7. Der letzte Genesis-Tranche, Vault-Bootstrap, v4-Seed, NFT-Lock und `Finalized` sind atomar bzw. sauber
   recoverbar; in `Finalized` existiert kein Founder-Rückholpfad.
8. Kein Setup-, Guardian-, Keeper-, Founder- oder Fee-Empfänger-Pfad kann Korb/Vault/Lock upgraden,
   austauschen, sweepen oder frei aufrufen.
9. Jede launchrelevante Off-chain-Zahl ist content-addressed, block-/zeitgebunden und fail-closed.
   Nicht beweisbar bedeutet `UNKNOWN`, nie `PASS`.
10. Öffentliche Copy verspricht keinen Preisboden, keinen verlustfreien Exit, keine permanente
    20-%-Gewichtung, keine Vollständigkeit eines internen Reviews und kein Audit-Siegel.

## Pflichtangriffe

- First-depositor/Donation/Rounding, heterogene Decimals, Rebase und Supply-Drift.
- Fee-on-transfer, Sender-Surcharge, Transfer-Cap, no-return/false-return/revert, Balance-Gasbomb und Callback-Reentrancy.
- Cross-user Deferred-/Refund-Claims, Teilclaims, Dust, Nullfortschritt und sibling-balance mutation.
- Zap-Inventory-Donation, partielle Käufe/Verkäufe, stale Approvals, WETH-/ETH-Deltas und rejectende Empfänger.
- Hook-Forgery, falscher Pool-Key, Exact-Output, Price-Limit-Partial-Fill, falsche Deltas und FeeCollector-Manipulation.
- Receipt-Replay, falsche Chain/Graph/Route/Seed/Signer/Nonce/Zeit, gefälschte RPC-Header/State-Proofs und stale Build-Artefakte.
- Genesis-Griefing über Tranche-Größe, Reveal-Fenster, Cooldown, TWAP-Endpunkte, fehlerhaften Bootstrap und NFT-Custody.
- Dirty-worktree, manipulierte Submodule/Compiler, ungetrackte Evidence, Clean-Clone-Abweichung und verbotene Marketingaussagen.

## Freigaberegel

Der finale interne Review muss exakt den Release-Commit und dessen vollständigen rekursiven Source-Tree
prüfen. Alle Critical-/High-Funde werden vor einem neuen Release-Candidate behoben und mit Regressionstest
erneut geprüft. Ein grünes Gate reduziert Risiko; es beweist keine Sicherheit. Bekannte Restrisiken –
insbesondere fremde Memecoins, Liquidität, Smart Contracts, Robinhood-Sequencer/RPC und Single-Key-Guardian –
bleiben in Website und Founder-Handoff sichtbar.
