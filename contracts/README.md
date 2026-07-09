# Contracts (Foundry)

Solidity-Code für mETF. Zielchain: Robinhood Chain (Testnet 46630 / Mainnet 4663).

> ⚠️ **UNGEPRÜFTER WORK-IN-PROGRESS.** Nicht auf Mainnet, nicht mit echtem Geld, bis ein externes Audit vorliegt. Siehe [`../MASTERPLAN.md`](../MASTERPLAN.md) §4, §11.

## Was schon steht (Phase 0)

| Datei | Status | Zweck |
|-------|--------|-------|
| `src/METF.sol` | ✅ + Tests | Der Index-Token. Mint/Burn nur durch den Vault, sonst bewusst leer. |
| `src/BasketVault.sol` | ✅ + Tests | Der Tresor. Fester Korb, In-Kind Mint/Redeem, Virtual/Dead Shares, balanceOf-Delta, try/catch-Redeem mit Claim-Registry, Quarantäne-Freeze, Circuit Breaker. |
| `src/ZapRouter.sol` | ✅ + Tests + **Fork-Test gegen echte Chain** | Ein-Klick-Kauf/-Verkauf über Uniswap v2/v3 (SwapRouter02 + V2Router). Router verwahrt nie Nutzergelder; eingefrorene Beine → collectDeferred. |
| `src/FeeHook.sol` | ✅ + Tests (gegen echten v4 PoolManager) | Sniper-Schutz: 99%→1% Fee-Decay über 600 Blöcke, nur auf Käufe; Verkauf immer Basisgebühr; Circuit Breaker. Keine NAV-Logik in v1. |
| `src/GenesisEscrow.sol` | ✅ + Tests | 72h-Fenster: Rückzieh-Recht, Min-Ziel/Stillstand → Refund-Modus, TWAP-Tranchen (max 20 %, Cooldown), permissionless, gleicher Kurs für alle. |

## Befehle

```bash
export PATH="$HOME/.foundry/bin:$PATH"   # falls forge nicht im PATH ist
forge build          # kompilieren
forge test -vv       # Unit-Tests (23, alle grün)
RUN_FORK=true forge test --match-contract ForkTest -vv   # Fork-Test gegen echte Chain (1, grün: Roundtrip 0.1 ETH -> mETF -> 0.098 ETH am echten CASHCAT-Pool)
```

## Setup nach frischem `git clone`

`lib/` ist per `.gitignore` ausgeschlossen (Standard). Abhängigkeiten neu holen:

```bash
git clone --depth 1 https://github.com/OpenZeppelin/openzeppelin-contracts lib/openzeppelin-contracts
git clone --depth 1 https://github.com/vectorized/solady           lib/solady
git clone --depth 1 https://github.com/foundry-rs/forge-std        lib/forge-std
```

(Wenn du den Ordner nur **kopierst** statt klonst, ist `lib/` schon da — nichts zu tun.)

## Wichtige Adressen (Robinhood Chain, verifiziert 09.07.2026)

- SwapRouter02 (v3): `0xCaf681a66D020601342297493863E78C959E5cb2`
- V2Router02: `0x89e5DB8B5aA49aA85AC63f691524311AEB649eba`
- UniversalRouter: `0x8876789976decbfcbbbe364623c63652db8c0904` · QuoterV2: `0x33e885ed0ec9bf04ecfb19341582aadcb4c8a9e7`
- WETH9: `0x0Bd7D308f8E1639FAb988df18A8011f41EAcAD73` · v4 PoolManager: `0x8366a39cc670b4001a1121b8f6a443a643e40951`
- CASHCAT: `0x020bfC650A365f8BB26819deAAbF3E21291018b4` (v3, 1%-Pool)

Hinweis: Die Meme-Pools der Chain sind v3/v2 — v4 nutzen wir nur für unseren eigenen mETF/ETH-Pool (FeeHook).

## Testnet-Deploy (ein manueller Schritt nötig)

Alle 5 Contracts fertig, Deploy-Skript liegt bereit (`script/DeployTestnet.s.sol`). Es fehlt nur Test-ETH (Faucet hat Bot-Schutz):

1. Faucet besuchen: https://faucet.testnet.chain.robinhood.com
2. Test-ETH an die Deploy-Adresse schicken: `0xd47aF0111dc7e3ECAa1Ecdb30382E0b03CF57Dd9`
   (Schlüssel liegt in `../.secrets/` — NUR fürs Testnet benutzen, nie echtes Geld!)
3. Dann deployen:
```bash
export PATH="$HOME/.foundry/bin:$PATH"
cd contracts
forge script script/DeployTestnet.s.sol --rpc-url robinhood_testnet \
  --private-key $(cat ../.secrets/testnet-key.txt) --broadcast
```

## Danach

Scanner-Service (Kriterien-Automatik off-chain), Website-MVP, Audit-Vorbereitung.
