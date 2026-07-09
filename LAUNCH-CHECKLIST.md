# Launch-Checkliste — mETF

> Was ist fertig, was fehlt bis zum Mainnet. Stand: laufender Build-Loop, 09.07.2026.
> Legende: ✅ fertig · 🟡 teilweise · ⬜ offen · 👤 nur der Founder kann das

## Smart Contracts (Kern)

- ✅ METF-Token (Mint/Burn nur Vault, keine Owner-Rechte)
- ✅ BasketVault (In-Kind Mint/Redeem, Dead Shares, balanceOf-Delta, try/catch-Redeem + Claim-Registry, Quarantäne-Freeze, Redeem-Pause max 7d mit Auto-Ablauf, Überschuss-Refund)
- ✅ ZapRouter (Ein-Klick ETH↔Korb via Uniswap v2/v3, Router-Nullsaldo, deferredOwed)
- ✅ FeeHook (Block-Sniper-Decay 99%→1%, nur Käufe; Verkauf immer Basis; Circuit Breaker)
- ✅ GenesisEscrow (72h-Fenster, Rückzieh-Recht, Refund-Modus, TWAP-Tranchen, gleicher Kurs)
- ✅ TransferOwnership-Skript (Übergabe an Multisig)
- ✅ DeployTestnet-Skript (live auf 46630)

## Tests & Qualität

- ✅ 36 Tests (Unit + Integration), alle grün
- ✅ Invariant-/Fuzz-Tests: 128k Vault-Aktionen, 512 Router-Läufe — Kern-Invarianten halten
- ✅ Fork-Test gegen echte Chain (Zap-Roundtrip am echten CASHCAT-Pool, verlustfrei bis auf Pool-Fee)
- ⬜ 👤 **Externes Audit** (Pflicht vor Mainnet — Unterlagen in `docs/AUDIT-PREP.md` bereit)

## Scanner (Auswahl-Automatik)

- ✅ Layer 1 Discovery (GeckoTerminal + Blockscout, 380 Token/Lauf)
- ✅ Layer 2 Gates inkl. Honeypot-Verkaufssim (QuoterV2) + Halter-Konzentration (vs. totalSupply)
- ✅ Layer 3 Ranking + Momentum (aktiviert sich automatisch ab ~14 Tagen Preishistorie)
- ✅ Layer 4 Social (nur beratend)
- 🟡 Owner-Check als Flag (bindend wäre Founder-Entscheidung pro Coin)
- 🟡 Layer 5 24/7-Tripwires: Detection-Watchdog `scanner/watch.py` fertig (Honeypot/Liquidität/Preis → Quarantäne-Empfehlung, keine Schlüssel). Offen: als Dauerdienst deployen (👤).
- ✅ Fork-Honeypot: `contracts/test/HoneypotProbe.t.sol` (echter Kauf→Transfer→Verkauf auf Chain-Fork; entlastete ARROW als Quoter-Fehlalarm)
- ⬜ LP-NFT-Lock (braucht Locker-Registry für 4663 — noch nicht existent)

## Website

- ✅ Hero, Live-Split-Demo (echte DexScreener-Preise), Korb-Karten
- ✅ How-it-works, zwei getrennte Trust-Boxen, ehrliche Risiko-Zeile
- ✅ Proof-of-Backing-Panel (liest live den echten Vault)
- ✅ Not-an-ETF-Footer mit Joke-Rotation
- ⬜ 👤 Buy-Flow scharfschalten (erst nach Mainnet-Deploy + Audit)
- ⬜ 👤 Fiat-Onramp-Integration (Robinhood Connect — US-Frage klären, siehe §7)
- ⬜ 👤 Echte Domain + GitHub-Link (Repo öffentlich vor Mainnet)

## Betrieb & Governance

- ✅ Ops-Runbook (wöchentlich + Notfall + Health-Check)
- ⬜ 👤 Multisig aufsetzen (Safe o. ä.) + Timelock, dann Ownership übertragen

## Recht & Organisation (👤 nur Founder)

- ⬜ 👤 Juristische Person gründen (Verein/GmbH, Zug) — NICHT als Privatperson launchen
- ⬜ 👤 FINMA-Unterstellungsanfrage (präzisierte Frage in MASTERPLAN §7)
- ⬜ 👤 Name/Domain-Entscheidung mit Anwalt (kein „ETF" ohne OK)
- ⬜ 👤 Marketing Schweiz-fokussiert, EU-Geoblocking, US-Geofence
- ⬜ 👤 Handles/Domains sichern

## Launch-Sequenz (wenn obiges steht)

1. 👤 Audit bestehen, Findings einarbeiten
2. Mainnet-Deploy (Token, Vault, FeeHook via HookMiner, Router, GenesisEscrow)
3. Start-Pools der Korb-Coins prüfen/seeden, Routen im Router setzen
4. Ownership an Multisig übertragen (`TransferOwnership`)
5. 👤 Genesis-Fenster öffnen (72h), danach Tranchen ausführen
6. Website-Buy-Flow live schalten, NAV-Ticker/Vault-Report starten

## Kurzfassung

**Technik ist zu ~90 % fertig und getestet.** Was zwischen hier und Launch steht, ist
größtenteils **nicht mehr Code, sondern Mensch-Entscheidungen**: Audit, Entity, Anwalt/FINMA,
Multisig, Genesis-Startkapital für Pool-Seeding. Zeitfenster: Robinhood-Gas-Gratis endet ~29.09.2026.
