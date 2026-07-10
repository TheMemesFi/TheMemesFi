# Robinhood-Testnet-Generalprobe (Chain 46630)

Diese Vorbereitung sendet **keine Transaktion**. Der Runner macht nur
Read-only-Prüfungen und erzeugt einen maschinenlesbaren, zweigeteilten Plan.
Mainnet 4663 ist im Code hart gesperrt.

## Dedizierte Testnet-Adresse

`0x6D1bBdF7A16f474946E47Af7554e78AFbAB3A6C2`

Nur **einen Faucet-Claim mit exakt 0,01 Test-ETH** an diese Adresse senden. Keine
Mainnet-ETH und niemals privaten Schlüssel, Passwort oder Seed-Phrase senden. Der
Runner akzeptiert ausschließlich eine lokale verschlüsselte Web3-v3-Walletdatei
mit Modus `0600`, die exakt zu dieser öffentlichen Adresse gehört. Der Dateipfad
wird nur per CLI übergeben und nie in Plan oder Logs gespeichert.

## Warum es zwei strikt getrennte Spuren gibt

Der unveränderte Produktionscontract setzt in `GenesisEscrow`:

```solidity
minRaise = Math.max(1 ether, requiredRaise);
```

Darum ist ein kompletter Produktions-Lifecycle mit 0,01 Test-ETH mathematisch
unmöglich. Der Plan behauptet das auch nicht:

1. **Lane A — `exact-production-bytecode`:** deployt den exakten Acht-Contract-
   Produktionsgraph, prüft Runtime-Codehashes, Sources, alle Verknüpfungen und die
   endgültige Löschung der Setup-Rechte. Die Genesis-Ausführung bleibt ehrlich als
   `lifecycleCapitalBlocked: true` markiert. Die bereits vorhandene lokale
   Produktions-Generalprobe bleibt `script/RehearseGenesis.s.sol`.
2. **Lane B — `testnet-harness-only`:** nutzt sieben unveränderte
   Produktionscontracts und einen deutlich markierten `GenesisEscrowLowRaiseHarness`.
   Dessen einzige semantische Änderung ist `minRaise = requiredRaise`. Nur diese
   Spur führt auf Testnet zehn Tranchen, Seed, LP-Lock, Claims, Zap-Kauf/-Verkauf
   und In-kind-Redeem vollständig aus. Sie ist **kein Produktions-Bytecode-Beweis**.

Der Harness wird deterministisch direkt aus `src/GenesisEscrow.sol` erzeugt. Der
Generator `script/task18/generate_low_raise_harness.py --check` beweist, dass die
committete Datei nicht abweicht. Genau eine semantische Zeile ist verändert;
Source-Hash und Abweichung stehen im Plan. Der Harness kann deshalb nicht still
als Produktionscode ausgegeben werden.

## Exakte Ein-Claim-Rechnung

| Bestandteil | Obergrenze |
|---|---:|
| Harness-Genesis | 0,006 ETH |
| Zehn Tranchen | je 0,000594 ETH |
| Fünf Legs je Tranche | je 0,0001188 ETH |
| Founder-Testseed | 5 Wei Korb + 1 Wei LP = 6 Wei |
| Zap-Roundtrip | 500 Wei, aus Genesis-Fee recycelbar und trotzdem nochmals als Reserve gerechnet |
| Gas-Obergrenze | 100.000.000 Gas |
| Live-Gaspreis-Basis am 10.07.2026 | 10.000.000 Wei/Gas |
| Gas mit 2,5× Sicherheitsfaktor | 0,0025 ETH |
| Gesamte Ausführungsobergrenze | **0,008500000000000506 ETH** |
| Harte Plan-Grenze | **maximal 0,009 ETH** |
| Ein Faucet-Claim | **0,01 Test-ETH** |
| Reserve nach Obergrenze | **0,001499999999999494 ETH** |

Die Vertragsformel ist exakt:

`alignUp(ceil(0,000594 × 1000 / 99), 500 Wei) = 0,006 ETH`.

Bei 0,006 ETH werden 1 % beziehungsweise 0,00006 ETH reserviert. Der Korb erhält
0,00594 ETH; geteilt durch zehn sind das genau 0,000594 ETH je Tranche und geteilt
durch fünf genau 0,0001188 ETH je Leg. Alle Werte sind ungleich null und erfüllen
die 500-/5-Wei-Teilbarkeiten des Contracts.

Der Runner berechnet die Gasposition bei jedem Lauf neu aus dem höheren Wert von
`eth_gasPrice` und `baseFeePerGas`. Sobald die Gesamtobergrenze 0,009 ETH
überschreitet, bleibt der Plan blockiert. Es wird dann nicht schöngerechnet.

## Read-only-Plan erzeugen

Aus `contracts/`:

```bash
python3 script/testnet_rehearsal_runner.py \
  --chain-id 46630 \
  --deployer 0x6D1bBdF7A16f474946E47Af7554e78AFbAB3A6C2 \
  --keystore /ABSOLUTER/PFAD/ZUR/VERSCHLUESSELTEN-WALLETDATEI \
  --output /tmp/metf-46630-plan.json
```

## Lokale Dual-Lane-Generalprobe

Dieser Lauf nutzt kein RPC, keine Wallet und keinen Broadcast. Er erzeugt Lane A
mit dem exakten Produktionsgraph und Lane B mit dem ausdrücklich nicht für
Produktion zugelassenen Harness:

```bash
python3 script/task18/generate_low_raise_harness.py --check
python3 script/task18/run_dual_lane_simulation.py \
  --receipt /tmp/metf-task18-dual-lane-simulation.json
```

Der Simulator liegt absichtlich unter `task18-tools/` und wird deshalb nicht bei
jedem normalen Foundry-Test kompiliert. Nur der obige Task-18-Lauf baut ihn
explizit. Das Receipt belegt beide Acht-Contract-Graphen, Setup-Löschung,
Codehashes, 24 exakte Graph-Calldata-Envelopes je Lane und den vollständigen
37-Schritt-Harness-Lifecycle. Es autorisiert keinen öffentlichen Broadcast.

Der Runner prüft:

- Chain-ID exakt 46630, Balance, Pending-Nonce, Block und Gaspreis;
- Code und Verknüpfung von PoolManager, PositionManager und Permit2;
- Blockscout-API und Solidity-Source-Verifier;
- die dedizierte öffentliche Adresse und sichere lokale Walletdatei;
- 29 gemeinsam genutzte kontrollierte Infrastruktur-Transaktionen;
- je 24 vollständig isolierte Graph-Transaktionen für Lane A und Lane B,
  einschließlich eigener Validation-Libraries pro Spur;
- 37 Harness-Lifecycle-Schritte mit zwei V2- und drei V3-Routen;
- alle acht Adressen und Runtime-Codehashes je Spur, einschließlich des als
  Nonce-1-Kindcontract abgeleiteten `LiquidityLock`;
- exakte Sender, Nonces, Werte, Call-Ziele, Calldata-Hashes und Gaswerte aus einem
  separaten vollständigen 114-Transaktions-Plan-Receipt;
- strikte Trennung der Produktions- und Harness-Evidence.

Das lokale Dual-Lane-Receipt ist technische Lifecycle-Evidence, aber erfindet
keine 114 öffentlichen Transaktionshüllen. Ohne das separate vollständige
Plan-Receipt bleibt der Runner daher ehrlich auf `BLOCKED_SIMULATION`.
Ohne genau einen Faucet-Claim bleibt er `BLOCKED_FUNDS`. Das Schema liegt in
`contracts/script/testnet-rehearsal-plan.schema.json`.

Auf dem öffentlichen Testnet dauert der vollständige Harness-Lifecycle mindestens
ungefähr **74 Stunden**: 72 Stunden Genesis-Fenster plus die vorgeschriebenen
Checkpoint-, Cooldown- und Zwei-Stunden-Ausführungsabstände. Ein lokaler Simulations-
Receipt darf Zeit vorspulen; die öffentliche Chain nicht.

## Broadcast-Sperre

Ein gespeicherter Plan enthält immer `broadcastAuthorized: false`. Selbst der
CLI-Schalter `--broadcast` verlangt Chain 46630, exakt die dedizierte Wallet,
ausreichendes Faucet-Guthaben, jede PASS-Simulation und die exakte Phrase

`BROADCAST ROBINHOOD TESTNET 46630 0x6D1bBdF7A16f474946E47Af7554e78AFbAB3A6C2`.

Der aktuelle Runner enthält absichtlich **keinen Sender/Executor** und blockiert
deshalb auch nach allen Prüfungen. Ein tatsächlicher Testnet-Broadcast bleibt ein
getrennter, erneut geprüfter Schritt. Mainnet bleibt vollständig ausgeschlossen.
