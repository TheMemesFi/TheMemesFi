# Deployments

> **Nicht release-gültig:** Die unten stehenden Adressen gehören zu einem historischen
> Teil-Deployment vom 09.07.2026. Es enthält nicht das freigegebene Acht-Contract-System
> und darf weder von Wallet, Scanner noch Launch-Runbook als aktuelle Konfiguration
> verwendet werden. Gültig sind künftig ausschließlich schema-validierte Receipts unter
> `deployments/<chainId>/` mit Codehash-, Rollen-, Routen- und Source-Verifikationsbelegen.

## Historisches Robinhood-Testnet-Teil-Deployment (Chain-ID 46630) — 09.07.2026

Explorer: https://explorer.testnet.chain.robinhood.com

| Contract | Adresse |
|----------|---------|
| **METF Token (mETF)** | `0xd891a93ad59acab24e650ac50b9884308448e9be` |
| **BasketVault** | `0x9f3b1db7e04f44a2f39688e51bf20e0ce23c5746` |
| Test-CASHCAT | `0xdcdcce13055783dfe98c988af069b7899912102d` |
| Test-DIH | `0xbaa08c22dfa0ab688a7cc249c5f0f7bdc05fbf10` |
| Test-ARROW | `0x50176d7eea998cbe4a6076bd7481afbca8639f64` |
| Test-MARIAN | `0x4bdf717324de53debf318208eeba2a528aa63d4f` |
| Test-4663 | `0x95da84227ef8e08715095a4a38cb44bf115a3d15` |

Zustand nach Deploy (on-chain verifiziert): Korb = 5 Coins gleichgewichtet (je 1.000 Stück),
totalSupply = 1 mETF (Bootstrap), Deployer-Wallet = Owner (nur Quarantäne/Pausen — kein Geldzugriff).

Deploy-Wallet (NUR Testnet): `0xd47aF0111dc7e3ECAa1Ecdb30382E0b03CF57Dd9`

Fehlend sind unter anderem die freigegebenen Versionen von ZapRouter, FeeHook,
FeeCollector, GenesisEscrow, LiquiditySeedEscrow und LiquidityLock. Auch Token und Vault
stammen aus einer überholten Architektur. Dieses Deployment ist daher nur historische
Dokumentation. Es existiert derzeit kein freigegebener Mainnet- oder vollständiger
Testnet-Release.
