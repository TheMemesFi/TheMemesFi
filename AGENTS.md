# Kontext für KI-Agenten (Codex u. a.) — Projekt mETF

Du arbeitest am Projekt **mETF**: ein Memecoin-Index-Token auf der Robinhood Chain.

## Pflichtlektüre, in dieser Reihenfolge
1. **[`MASTERPLAN.md`](./MASTERPLAN.md)** — die einzige Quelle der Wahrheit. IMMER zuerst und vollständig lesen. Enthält Konzept, Architektur (§4), Auswahl-Strategie (§5), Recht (§7), Launch-Mechanik (§3), offene Entscheidungen (§10), nächste Schritte (§11) und das Fehler-Changelog (§13).
2. [`README.md`](./README.md) — Ordner-Überblick.
3. `research/` — die verifizierten Roh-Recherchen mit Quellen, falls du Belege brauchst.

## Über den Founder (Hazar)
- Krypto-affin, aber **kein Programmierer**. Erkläre einfach, nutze Analogien, halte dich kurz. Deutsch.
- Wohnt in der **Schweiz** → FINMA-Recht, nicht BaFin. Siehe Masterplan §7.

## Harte Regeln für diese Codebase
- **Phase 0 = fester Korb, KEINE Rotation, KEINE NAV-abhängige Fee-Logik.** Eine schlaue Auswahl-/Fee-Automatik wäre eine separate Phase-1/v2-Entscheidung nach Phase-0-Evidence und neuem Security-Review. Grund: Rechtsverteidigung („keine Verwaltung") + Bunni-Exploit-Klasse. Nicht vorziehen.
- **Sicherheit ist nicht optional:** Virtual Shares gegen First-Depositor-Angriff, `balanceOf`-Delta-Messung gegen Fee-on-Transfer, try/catch-Redeem mit Claim-Registry, Circuit Breaker im Hook ab Tag 1 (Hooks sind pro Pool unveränderlich!), GenesisEscrow im internen Security-Scope. Kein externes Audit behaupten.
- **Nichts überversprechen im Code/Kommentar/UI:** kein „nie unter Korbwert", keine „Deckung >100 %". Preis ist an NAV *in einem Kostenband* gekoppelt.
- Zielchain: Robinhood Chain (4663 Mainnet / 46630 Testnet). Erst immer aufs Testnet.
- Stack: Foundry + Solidity ^0.8.26. Uniswap v4 (`v4-template`, `OpenZeppelin/uniswap-hooks`). PoolManager 4663: `0x8366a39cc670b4001a1121b8f6a443a643e40951`.

## Arbeitsweise
- Nach substanziellen Änderungen den Masterplan aktualisieren, wenn sich Entscheidungen ändern.
- Vor „hart oder teuer rückgängig zu machen" (Deploy, Mainnet, echtes Geld) rückfragen.
- Es gibt ein persistentes Gedächtnis; das Projekt ist dort vermerkt.
