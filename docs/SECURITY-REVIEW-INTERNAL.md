# Interne Security-Review — mETF (vor externem Audit)

> Durchgeführt am 09.07.2026 durch eine adversariale Multi-Agent-Prüfung (6 Prüfer je
> Schwachstellenklasse + Verifikations-Richter). **Ersetzt KEIN externes Audit** — die
> Prüfer haben denselben Ursprung wie der Code. Diese Funde gehören zwingend zum externen
> Auditor weitergereicht.

## Ergebnis: 10 bestätigte Funde, alle behoben + Regressionstests

| # | Schwere | Contract | Fund | Fix | Test |
|---|---------|----------|------|-----|------|
| 1 | HIGH | ZapRouter | `collectDeferred` überzieht den aggregierten Vault-Claim; zapIn/zapOut kehren volle Balances aus → Cross-User-Diebstahl aufgeschobener Coins | `deferredInventory`-Reserve; pro Nutzer nur `owed`; Sweeps schließen Reserve aus | `test_CrossUserDeferred_NoTheft` |
| 2 | HIGH | ZapRouter/Genesis | zapIn kehrt volle ETH-Balance aus → 1-Wei-Spende blockiert Genesis-Ausführung (Launch-DoS) | Voll-Balance-ETH-Refund entfernt (Swaps verbrauchen exakt ethSplits) | via Genesis-Suite |
| 3 | HIGH | BasketVault | `pauseRedeem` verkettbar → Betreiber konnte Ausstieg dauerhaft sperren (bricht Kernversprechen) | Nicht verlängerbar + garantiertes 7d-offenes-Fenster zwischen Pausen | `test_RedeemPause_NotChainable` |
| 4 | HIGH | GenesisEscrow | Permissionloses `executeTranche` mit Caller-Slippage → MEV-Self-Sandwich des Publikums-ETH | Operator-gated + Min-Tranche 2 % | `test_ExecuteTranche_OnlyOperator` |
| 5 | HIGH | BasketVault | Ungated Bootstrap-Mint → First-Depositor-/Inflation-Angriff im Zeitfenster vor Launch | Bootstrap (supply==0) nur Owner | `test_BootstrapOnlyOwner` |
| 6 | HIGH | FeeHook | Sniper-Decay-Timer vorab durch Micro-Swap startbar → Schutz neutralisiert | Owner-`arm()` setzt launchBlock; vorher keine Tax | `test_NotArmed_NoSniperTax_ThenArmOnce` |
| 7 | MEDIUM | FeeHook | Kein Zwang zum Dynamic-Fee-Pool → Fee-Override still wirkungslos | `beforeInitialize` verlangt DYNAMIC_FEE_FLAG | `test_StaticFeePool_Rejected` |
| 8 | MEDIUM | GenesisEscrow | Vault-Refunds (nicht-bindende Beine) im Escrow gestrandet | `rescueStrayToken` (mETF+ETH ausgeschlossen) | — |
| 9 | MEDIUM | GenesisEscrow | Dust-Tranchen-Grief des geteilten Cooldowns | via Operator-Gate + Min-Tranche | via Genesis-Suite |
| 10 | MEDIUM | BasketVault | `redeem` fing USDT-Style (kein Rückgabewert) nicht → immer Aufschub | try/catch → Low-Level-Call | `test_Redeem_NoReturnValueToken` |

## Als „refuted/duplicate" verworfen (nicht ausnutzbar / gleicher Ursprung)
Read-only-Reentrancy (nonReentrant + kein Oracle-Konsument in Scope), Follow-up-Mint-Sub-Unit-Dust (unrentabel), diverse Duplikate der obigen Ursprünge.

## Teststand
43 Unit-/Integrationstests + 1 Fork-Test gegen die echte Robinhood Chain + Invariant-Fuzz
(128k Vault-Aktionen). Alle grün nach den Fixes.

## An den externen Auditor
Diese interne Review ist ein Vorfilter, kein Ersatz. Bitte unabhängig prüfen — besonders:
die neue `deferredInventory`-Buchführung, die `pauseRedeem`-Cooldown-Logik, das
Operator-Vertrauensmodell des Escrows (Refund-Fallback), und den HookMiner-Deploy-Ablauf.
