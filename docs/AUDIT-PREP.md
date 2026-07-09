# Audit-Vorbereitung — mETF Phase 0

> Für Audit-Anbieter: Scope, Invarianten, bekannte Risiken, Testabdeckung.
> Stand 09.07.2026. Kontakt: Founder (Schweiz). Zielchain: Robinhood Chain (4663).

## Scope (5 Contracts, ~700 Zeilen Solidity 0.8.26)

| Contract | LOC ca. | Kritikalität | Kern-Frage ans Audit |
|----------|---------|--------------|----------------------|
| `METF.sol` | 40 | mittel | Ist Mint/Burn wirklich nur durch den unveränderlichen Vault möglich? |
| `BasketVault.sol` | 250 | **höchste** | Share-Mathematik (Inflation, Rundung, Refund), try/catch-Redeem + Claim-Registry, Reentrancy |
| `ZapRouter.sol` | 250 | hoch | Kein Verwahr-Zustand zwischen Txs; deferredOwed-Buchführung; Approval-Hygiene |
| `GenesisEscrow.sol` | 150 | hoch | Refund-Modi (Min-Ziel, Stillstand), Tranchen-Disziplin, Doppel-Claim |
| `FeeHook.sol` | 100 | mittel | Fee-Override korrekt; Breaker; keine Delta-/Custody-Pfade |

Abhängigkeiten: OpenZeppelin (ERC20, SafeERC20, ReentrancyGuard, Ownable), OpenZeppelin uniswap-hooks (BaseHook), Uniswap v4-core (nur Typen/Libraries), SwapRouter02/V2Router (extern, nicht im Scope).

## Invarianten (was NIE verletzt sein darf)

1. **Konservierung:** Für jeden Coin: `balanceOf(vault) == Summe aller anteiligen Ansprüche + reserved[token]`. Kein Pfad außer `redeem`/`claim` transferiert Coins aus dem Vault.
2. **Kein Custody-Hebel:** Es existiert keine Funktion, die Owner/Deployer Coins oder ETH aus Vault, Router oder Escrow entnehmen lässt. (Bewusst: kein `sweep`, kein `rescue`.)
3. **Ausstiegs-Garantie:** `redeem` ist maximal `MAX_REDEEM_PAUSE = 7 Tage` pausierbar, danach automatisch frei; Quarantäne blockiert nur `mint`.
4. **Share-Fairness:** Erster Mint referenzlos (Dead Shares 1e3 an 0xdead + Virtual-Start), Folge-Mints strikt proportional (min-Ratio), Überschuss wird refundiert — kein Pfad verwässert Bestandshalter.
5. **Router-Nullsaldo:** Nach jedem `zapIn`/`zapOut` hält der Router weder ETH noch Basket-Coins (außer via `deferredOwed` verbuchte Bestände).
6. **Escrow:** `totalExecuted <= totalDeposited`; im Refund-Modus keine Tranchen; ETH-Auszahlungen nur an Einzahler gemäß `deposits`.
7. **Hook:** `_beforeSwap` gibt ausschließlich `ZERO_DELTA` zurück (keine Custom-Accounting-Pfade); Verkäufe zahlen nie mehr als `BASE_FEE`.

## Bekannte Design-Entscheidungen (kein Bug, bitte nicht als Finding)

- Quarantäne/Pausen/Routen sind Owner-Funktionen (Launch: Multisig; Fahrplan: Timelock → Abgabe). Negativ-Rechte only.
- `redeem` mit `minAmounts`-Nullen via ZapRouter ist gewollt (globaler `minEthOut` schützt).
- Vault absorbiert beim Bootstrap-Mint den vollen Korb (definiert Startverhältnis).
- FeeHook nimmt selbst keine Fees (LP-Fee-Modell); NAV-Logik bewusst auf v2 verschoben.
- `deferredOwed` im Router ist first-come bei Teilbeständen (akzeptiert; Claims sind pro Nutzer verbucht).

## Bekannte offene Punkte (bitte prüfen)

1. Rundung in `mint` (min-Ratio × Supply) und `redeem` (free × shares / supply) über heterogene Decimals — Dust-Akkumulation im Vault ist akzeptiert, aber darf nie negativ für Redeemer sein.
2. Fee-on-Transfer-Coins: Einzug via balanceOf-Delta gedeckt; Redeem-Auszahlung an Nutzer NICHT (Nutzer erhält netto weniger — akzeptiert? bitte bewerten).
3. `GenesisEscrow.executeTranche` ist permissionless mit Caller-Splits: Schadenspotenzial pro Tranche = Slippage einer 20 %-Tranche bei bösem `minShares=0`-Call — bitte Ökonomie bewerten (Gegenmaßnahme wäre Governance-gesetzte Mindest-Splits).
4. Reentrancy-Oberfläche durch beliebige ERC-20 (Korb ist permissionless erweiterbar in Phase 1) — Guards gesetzt, bitte Call-Graph prüfen.
5. FeeHook `firstSwapBlock`-Start beim ersten Swap: kann ein Angreifer den Timer mit einem Micro-Swap in einem leeren Pool starten, bevor Liquidität da ist? (Betrieblich: Seed-Liquidität + erster Swap in einer Tx — bitte verifizieren.)

## Testabdeckung (Stand heute)

- 29 Unit-/Integrationstests (Foundry), inkl. Angriffsszenarien: First-Depositor, Fee-on-Transfer (Einzug), eingefrorener Konstituent (Mint/Redeem/Claim), Pausen-Semantik, Tranchen-Limits, Doppel-Claim, Sniper-/Decay-/Breaker-Verhalten gegen echten v4 PoolManager.
- 1 Fork-Test gegen Robinhood-Mainnet-Zustand: Zap-Roundtrip am echten CASHCAT-v3-Pool (Verlust exakt = 2×1 % Pool-Fee).
- Empfohlen fürs Audit zusätzlich: Invariant-/Fuzz-Tests auf Invariante 1, 4, 5.

## Deployment-Kontext

Testnet 46630 live (Adressen: `docs/DEPLOYMENTS.md`). Mainnet erst nach Audit. Genesis via Escrow (72h, Caps), Start-Korb 5 native Coins gleichgewichtet, Vault-Cap anfangs ~$200k (Pool-Tiefen-Regel).
