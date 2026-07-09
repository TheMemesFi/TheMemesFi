# Website MVP

Statische Landing Page gemäss MASTERPLAN.md §9. Kein Build-Step, keine externen CDNs — alles lokal.

- `index.html` — Hero, Live-Split-Demo, Korb, How-it-works, Trust-Boxen, Footer (EN)
- `styles.css` — Dark Theme (#0d1321 / #182238, Akzente #5B8DEF / #2BB596 / #F0B429), responsive, ohne Frameworks
- `app.js` — Live-Preise via DexScreener (`api.dexscreener.com/latest/dex/tokens/<addr>`, CORS ok), Refresh alle 60 s, eingebaute Cache-Fallbacks (Snapshot 09.07.2026) falls der Feed nicht erreichbar ist

Lokal starten: `python3 -m http.server 8741` in diesem Ordner, dann http://localhost:8741

Noch offen (Phase 1 / vor Mainnet): Kauf-Flow (Launch-App), Coins-pro-Token-Zähler, GitHub-Link, evtl. CH-gerichtete Version (§7).
