# mETF — Memecoin-Index auf der Robinhood Chain

**Ein Coin, den man wie jeden Memecoin kauft — dahinter ein echter, vollständig hinterlegter Korb der besten Memecoins der Robinhood Chain.**

Dies ist der zentrale Projekt-Ordner. **Alles** zum Projekt liegt hier. Jedes KI-Tool (Claude Code, Codex, Cursor) findet den vollen Kontext automatisch über seine jeweilige Kontext-Datei — alle zeigen auf denselben Masterplan.

---

## 👉 Wo fange ich an?

**Lies zuerst [`MASTERPLAN.md`](./MASTERPLAN.md)** — das ist die einzige Quelle der Wahrheit. Konzept, Technik, Recht, Auswahl-Strategie, Launch-Mechanik, offene Entscheidungen. Alles andere ist Zuarbeit dazu.

## 📁 Ordner-Struktur

```
meme-etf/
├── README.md          ← du bist hier (Einstieg für Menschen + KI)
├── MASTERPLAN.md      ← DIE BIBEL. Immer zuerst lesen.
├── CLAUDE.md          ← Kontext für Claude Code (zeigt auf Masterplan)
├── AGENTS.md          ← Kontext für Codex / OpenAI-Agenten
├── .cursorrules       ← Kontext für Cursor
├── docs/              ← vertiefende Dokumente (Architektur, Recht, Glossar)
├── research/          ← Roh-Recherchen (7 Workflows, verifiziert, mit Quellen)
├── contracts/         ← Solidity-Code (Foundry) — noch leer, kommt als Nächstes
└── website/           ← Frontend — noch leer
```

## 🎯 Projekt-Status (Stand 09.07.2026)

- **Phase:** Planung abgeschlossen, Masterplan v1.1 (14 Fehler nach Review korrigiert).
- **Nächster Schritt:** Foundry-Grundgerüst in `contracts/`, Deploy aufs Robinhood-Testnet (Chain-ID 46630).
- **Zeitkritisch:** Robinhood-Gas-Gratis-Fenster endet ~29.09.2026 → Launch-Ziel davor.
- **Founder:** wohnt in der Schweiz → FINMA-Recht relevant (siehe Masterplan §7).

## ⚠️ Die drei Dinge, die jeder wissen muss, der hier arbeitet

1. **Nicht „ETF" im offiziellen Namen** ohne Anwalts-OK — rechtlich heikel (Schweiz + EU). Details im Masterplan §7/§8.
2. **Phase 0 = fester Korb, keine Rotation.** Erst nicht mehr versprechen, als Phase 0 liefert.
3. **Echtes Kundengeld → Audit vor Mainnet ist Pflicht.** Circuit Breaker + Virtual Shares + Escrow sind nicht optional.

## 🔗 Wichtigste technische Fakten

- Chain: Robinhood Chain (Arbitrum-Orbit-L2), **Chain-ID 4663** (Mainnet), **46630** (Testnet)
- RPC: `https://rpc.mainnet.chain.robinhood.com` · Explorer: robinhoodchain.blockscout.com
- Uniswap v4 PoolManager: `0x8366a39cc670b4001a1121b8f6a443a643e40951`
- Templates: `uniswapfoundation/v4-template`, `OpenZeppelin/uniswap-hooks`, `reserve-protocol/reserve-index-dtf`
