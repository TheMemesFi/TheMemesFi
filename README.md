# mETF — Memecoin-Index auf der Robinhood Chain

**Ein handelbarer Anteil an fünf festgeschriebenen Memecoins der Robinhood Chain — mit offen prüfbarem Vault, zwei Exitwegen und ausdrücklich ohne Preis- oder Ausführungsgarantie.**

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
├── contracts/         ← Solidity-System und Foundry-Tests
└── website/           ← Wallet-App und Browser-Tests
```

## 🎯 Projekt-Status (Stand 10.07.2026)

- **Phase:** Die freigegebene Phase-0-Architektur wird gegen interne Security-, Release- und Browser-Gates fertiggestellt.
- **Deployment:** Das alte Teil-Deployment ist kein Release-Kandidat. Ein gültiges Deployment braucht alle acht Contracts und ein schema-validiertes Receipt.
- **Grenze:** Kein Mainnet-Broadcast, kein echtes Kapital und keine Founder-Signatur durch Codex.
- **Founder:** wohnt in der Schweiz → FINMA-Recht relevant (siehe Masterplan §7).

## ⚠️ Die drei Dinge, die jeder wissen muss, der hier arbeitet

1. **„ETF" im Namen ist ein dokumentiertes Rechtsrisiko.** Vor Mainnet bleiben FINMA-Unterstellungsanfrage und juristische Prüfung offene Founder-Gates.
2. **Phase 0 = fester Korb, keine Rotation.** Erst nicht mehr versprechen, als Phase 0 liefert.
3. **Das System ist extern unauditiert.** Der Founder hat keinen externen Audit eingeplant; deshalb sind Testnet, adversariale Tests, Source-Verifikation und der dauerhafte `UNAUDITED`-Hinweis harte Gates.

**Pflicht-Offenlegung:** extern unauditiert; keine Preis- oder Ausführungsgarantie;
Fremdtoken-, Liquiditäts-, Sequencer- und RPC-Risiko. Projektgebühren sind Entwickler-Umsatz,
kein Zuwachs für Holder. Genesis reserviert einmalig 1 % der Einzahlungen; verdient wird die
Gebühr nur bei `Finalized`, bei `Refund` oder `Recovery` geht sie anteilig an Teilnehmer zurück.

## 🔗 Wichtigste technische Fakten

- Chain: Robinhood Chain (Arbitrum-Orbit-L2), **Chain-ID 4663** (Mainnet), **46630** (Testnet)
- RPC: `https://rpc.mainnet.chain.robinhood.com` · Explorer: robinhoodchain.blockscout.com
- Uniswap v4 PoolManager: `0x8366a39cc670b4001a1121b8f6a443a643e40951`
- Templates: `uniswapfoundation/v4-template`, `OpenZeppelin/uniswap-hooks`, `reserve-protocol/reserve-index-dtf`
