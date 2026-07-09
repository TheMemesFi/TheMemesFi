# Contracts (Foundry)

Solidity-Code für mETF. Zielchain: Robinhood Chain (Testnet 46630 / Mainnet 4663).

> ⚠️ **UNGEPRÜFTER WORK-IN-PROGRESS.** Nicht auf Mainnet, nicht mit echtem Geld, bis ein externes Audit vorliegt. Siehe [`../MASTERPLAN.md`](../MASTERPLAN.md) §4, §11.

## Was schon steht (Phase 0)

| Datei | Status | Zweck |
|-------|--------|-------|
| `src/METF.sol` | ✅ + Tests | Der Index-Token. Mint/Burn nur durch den Vault, sonst bewusst leer. |
| `src/BasketVault.sol` | ✅ + Tests | Der Tresor. Fester Korb, In-Kind Mint/Redeem, Virtual/Dead Shares, balanceOf-Delta, try/catch-Redeem mit Claim-Registry, Quarantäne-Freeze, Circuit Breaker. |
| `src/ZapRouter.sol` | ⏳ TODO | „Mit ETH in einem Klick" über Uniswap v4 (braucht v4-periphery). |
| `src/FeeHook.sol` | ⏳ TODO | v4-Hook: Block-Sniper-Decay + fester Fee-Sink + Circuit Breaker. KEINE NAV-Logik in v1. |
| `src/GenesisEscrow.sol` | ⏳ TODO | 72h-Einzahlfenster mit Rückzieh-/Refund-Pfad. |

## Befehle

```bash
export PATH="$HOME/.foundry/bin:$PATH"   # falls forge nicht im PATH ist
forge build          # kompilieren
forge test -vv       # Tests (aktuell 8, alle grün)
```

## Setup nach frischem `git clone`

`lib/` ist per `.gitignore` ausgeschlossen (Standard). Abhängigkeiten neu holen:

```bash
git clone --depth 1 https://github.com/OpenZeppelin/openzeppelin-contracts lib/openzeppelin-contracts
git clone --depth 1 https://github.com/vectorized/solady           lib/solady
git clone --depth 1 https://github.com/foundry-rs/forge-std        lib/forge-std
```

(Wenn du den Ordner nur **kopierst** statt klonst, ist `lib/` schon da — nichts zu tun.)

## Nächster Schritt

`ZapRouter.sol` gegen den v4 PoolManager `0x8366a39cc670b4001a1121b8f6a443a643e40951`, dann Fork-Tests gegen Mainnet-Pools und Deploy aufs Testnet (46630).
