# mETF Contracts

Foundry-/Solidity-Code für den unveränderlichen Phase-0-Graph auf Robinhood Chain
(Testnet 46630, später Mainnet 4663). Der Code ist öffentlich prüfbar, aber **extern unauditiert**.

## Produktionsgraph

| Contract | Aufgabe |
|---|---|
| `METF` | ERC-20; Mint/Burn ausschließlich durch den unveränderlichen BasketVault. |
| `BasketVault` | Hält den festen Fünferkorb; proportionale Mint-/In-kind-Redeem-Logik, Virtual Shares und anteilige Deferred Claims. |
| `ZapRouter` | Optionaler ETH-Ein-/Ausstieg über fünf festgeschriebene v2/v3-Routen; 1 % Projektgebühr je Zap-Richtung. |
| `FeeCollector` | Empfängt gemessene Zap-/Pool-Gebühren sowie die erst bei erfolgreichem Genesis-`Finalized` verdiente Gebühr und kann sie nur an den unveränderlichen Empfänger weiterleiten. |
| `FeeHook` | Exakt-input Hook für den kanonischen mETF/ETH-v4-Pool; 1 % Projektgebühr plus statische 0,30 % LP-Fee. |
| `GenesisEscrow` | 72h-Einzahlungsfenster, Rückzüge, frische Capacity-Receipts, zehn Kauftranchen und einmalig 1 % reservierte Genesis-Gebühr. Nur `Finalized` verdient sie; `Refund`/`Recovery` gibt sie anteilig zurück, ohne zweite Zap-Gebühr. |
| `LiquiditySeedEscrow` | Verbraucht ausschließlich vorfinanziertes Founder-Seedbudget und initialisiert atomar die kanonische v4-Position. |
| `LiquidityLock` | Hält genau das PositionManager-NFT und überschüssige gedeckte Seed-mETF dauerhaft; kein Entnahmepfad. |

Keine Proxies, keine Rotation, kein Rebalancing, keine NAV-/Sniper-Fee und kein Adminpfad zu
Vault- oder Nutzervermögen. Guardian-Rechte sind ausschließlich begrenzte Negativrechte.

## Reproduzierbare Grenze

- Solidity `0.8.26`, EVM `cancun`, Optimizer 200 Runs.
- Foundry, Python, Node und npm sind im Root-Release-Manifest exakt gepinnt.
- Dependencies sind Gitlinks/Submodules mit festgeschriebenen Commits; keine manuellen Shallow-Clones.
- Produktions-Create-Bytecode wird separat ohne IR gebaut und vom Deployment-Orchestrator geladen.
- Der Deployment-Receipt bindet Source-Tree, Compiler, Dependencies, Constructor-Argumente,
  CREATE/CREATE2-Graph, Runtime-Codehashes, Rollen, Routen und Setup-Erasure.

## Einziger Release-Einstieg

Vom Repository-Root:

```bash
./scripts/verify-release.sh
```

Der Befehl ist absichtlich fail-closed. Er muss auch in einem frischen rekursiven Clone des
exakten Commits grün sein. Einzelne `forge test`-Ergebnisse ersetzen dieses Gate nicht.

Für fokussierte Entwicklung stehen Profile in `foundry.toml`; die vollständige Befehls- und
Evidence-Liste lebt in `docs/superpowers/plans/2026-07-09-metf-phase0-launch-readiness.md`.

## Deployment-Grenze

- `DeploySystem.s.sol` baut und versiegelt den deterministischen Graph.
- `DeployTestnet.s.sol` ist ohne das separat freigegebene Task-18-Broadcast-Gate nur Dry-Run.
- Mainnet benötigt das finale content-addressed Release-Paket und eine separate Founder-Signatur.
- Niemals Private Keys in Befehle, Dateien, Logs oder Chat kopieren. Dieses Repository enthält
  absichtlich keinen automatischen Mainnet-Broadcast-Pfad.

Verbindliche Produktregeln: [`../MASTERPLAN.md`](../MASTERPLAN.md). Öffentliche Adressen dürfen
nur aus dem verifizierten Deployment-Receipt des jeweiligen Release-Commits übernommen werden.
