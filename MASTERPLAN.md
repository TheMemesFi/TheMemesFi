# The Memes / The Memes ETF — Masterplan v5

Stand: 12. Juli 2026 · Founder-freigegebener Direct-Reward-Bot-Pivot

> **Einzige aktuelle Produktquelle der Wahrheit.** Die technische Norm steht in
> [`docs/reward-v1/ARCHITECTURE.md`](./docs/reward-v1/ARCHITECTURE.md). Bei einer
> Produktänderung werden die sechs normativen Dokumente gemeinsam aktualisiert.

## 0. Ehrlicher Status

- **Brand:** The Memes
- **Token:** The Memes ETF (`mETF`); der Name bezeichnet keinen regulierten ETF
- **Chain:** Robinhood Chain Mainnet, Chain-ID `4663`
- **Geplante Domain:** `https://thememes.finance`; nicht als live bestätigt
- **Launch:** manuell über eine externe Launch-Oberfläche; aktuell ist NOXA Fun geplant
- **Reward-Modell:** ein trusted Operator-Bot kauft genau zehn Tokens und sendet die
  tatsächlich gekauften Mengen anteilig direkt an mETF-Holder
- **Aktiver Engineering-Scope:** `reward-bot`, ein kleiner unveränderlicher
  `DirectBatchPayout` und die statische `website`; alle drei bestehen ihre lokalen Gates
- **Lokale Evidence:** 103 Bot-Tests einschließlich einer vollständigen kontrollierten
  700-Holder-Generalprobe; 30 hermetische Contract-Tests plus ein opt-in Pinned-Fork-
  Test; zehn Tokens, 220 Batches und 7.000 Transfers; 5 Website-Unit- sowie 12 Browser-/
  Accessibility-Tests
- **Clean-Clone-Evidence:** GitHub-Run `29200248557` erzeugte das erneut heruntergeladene
  und verifizierte repository-only Bundle
  `sha256:5cff1166515d4cb178f7b02e6598f1ca230f0a236edbfcfb587fcdd63ccf22a0`;
  es enthält ausdrücklich keine Live-, Deployment-, Security- oder Legal-Behauptung
- **Deployment:** kein mETF-, Bot- oder Payout-Mainnet-Release-Candidate
- **Security:** bekannte Contract-Funde sind behoben und kein lokaler Critical/High-Fund
  ist offen; extern unauditiert, finale Live-Config-/Operations-Prüfung offen
- **Legal:** Schweizer Counsel-/FINMA-, Terms-, Privacy- und Risk-Gates sind vor Launch hart

Das frühere Vault-/Genesis-/Zap-/v4-Hook-/eigene-LP-/RewardBuyer-/Managed-Cycle-/
Checkpoint-/Claim- und NOXA-Merkle-Modell bleibt historische Engineering-Evidence.
Kein alter Contract, Keeper, Monitor, Testnet- oder Release-Pfad ist für dieses Modell
launchfähig oder darf einen aktuellen PASS erzeugen.

---

## 1. Das Produkt in einem Satz

**mETF startet extern als normal handelbarer Memecoin. Ein separater, trusted Bot kann
tatsächlich in seiner Operator-Wallet eingegangene Reward-Funds ab einer sicheren
Mindestgröße in zehn gleiche Inputs teilen, über fest typisierte und frisch geprüfte
Uniswap-v2-/v3-/v4-Routen zehn Memecoins kaufen und die gemessenen Tokenoutputs anhand
eines finalisierten mETF-Holder-Snapshots direkt proportional an Holder pushen.**

Zwingende Klarstellungen:

- mETF ist nicht gedeckt, besitzt keinen NAV und ist weder gegen WETH noch gegen die
  Reward-Tokens einlösbar.
- Rewards sind freiwillige, trusted Operator-Aktionen; Holder erwerben keinen Anspruch
  auf Walletbestände, Fees, bestimmte Tokens, Beträge oder Termine.
- Der 3-Sekunden-Takt betrifft nur das Prüfen neuer finalisierter Blöcke. Er verspricht
  weder einen Kauf noch eine Auszahlung alle drei Sekunden.
- Der Operator kontrolliert Funds, Auswahl, Käufe, Snapshot und Versand. Er kann
  verzögern, stoppen, falsch konfigurieren oder Funds zweckwidrig bewegen.
- Price-Impact-, Slippage-, Deadline- und Input-Caps begrenzen Ausführungen. Sie können
  MEV, Preisbewegungen, Tokenfehler oder Verluste nicht ausschließen.
- Unterschiedliche v3-Fee-Tiers werden vor dem Poolpreisvergleich fee-neutralisiert;
  der separate 100-bp-Impact-Cap bleibt unverändert.

## 2. Systemgrenze

### 2.1 Externer manueller Tokenlaunch

Wir deployen für den mETF-Launch keinen eigenen Token-, Pool-, Hook-, LP-, Vault-,
Bonding-Curve-, NAV- oder Redeem-Contract. Der Founder startet mETF selbst über die
live verifizierte externe Oberfläche und signiert die irreversible Launch-Transaktion.

Der Reward-Bot ist **nicht** an eine NOXA-Factory, einen FeeRouter, Locker oder eine
bestimmte Launchplattform gekoppelt. Er kennt nur:

1. die nach Launch onchain verifizierte mETF-ERC-20-Adresse und ihren Creation-Block;
2. den konfigurierten Reward-Funding-Asset, auf Robinhood grundsätzlich WETH;
3. die Operator-Wallet;
4. zehn versionierte Reward-Token-Routen.

Tokenadresse, Supply, Pool, Pool-Fee, Restrictions, LP- und Fee-Receiver-Werte werden
erst aus der echten Launch-Transaktion und dem Live-State behauptet. Falls NOXA genutzt
wird, bleibt seine 1-%-Pool-Fee eine LP-Fee und ist nicht automatisch unsere Einnahme.

### 2.2 Eigene Reward-Schicht

```text
extern gestarteter mETF
          │ Transfer-Logs
          ▼
  3-Sekunden-Scanner ──► finalisierter Holder-State

tatsächlich empfangene WETH in trusted Operator-Wallet
          │ ab Mindestbudget, zehn gleiche Inputs
          ▼
 typed v2/v3/v4 buys ──► tatsächliche Token-Balance-Deltas
          │
          ▼
 direkter Pro-rata-Plan für einen eingefrorenen Snapshot
          │ max. 32 Empfänger je Token-Batch
          ▼
 immutable DirectBatchPayout ──► mETF-Holder
```

Der Bot baut ausschließlich deterministische Pläne und Transaktionen. Live-Signing
kommt aus einem lokalen Secret-Store der separaten Operator-Runtime, nie aus Repository,
CI, Chat, Website oder öffentlicher Evidence. Dry-run ist der Default.

## 3. Funding-Wahrheit

Ein Reward-Budget entsteht nur durch einen bestätigten Balance-Delta des konfigurierten
Funding-Assets in der veröffentlichten Operator-Wallet. Nicht zulässig sind:

- Handelsvolumen mal eine angenommene Fee;
- ein UI-Schätzwert oder unbestätigter Transfer;
- native ETH und WETH dimensionswidrig zu addieren;
- bereits für Gas, eine offene Transaktion oder eine andere Runde reservierte Funds.

Ein neues Runtime-Ledger wird ausschließlich an einer von beiden RPCs bestätigten
finalisierten WETH-Balance von null initialisiert. Sind bereits Funds vorhanden, muss
der zuvor geprüfte private Ledgerstand wiederhergestellt werden; ein frischer Start
darf Walletbestand niemals still als neue Einnahme übernehmen.

Es gibt keine Dev-, Founder- oder Revenue-Abzweigung. Für eine gestartete Runde werden
100 % des dafür gebundenen WETH-Budgets als zehn gleiche Zielinputs vorgesehen. DEX-
Fees und Slippage reduzieren die gekauften Outputs; natives ETH für Gas bleibt ein
separates Budget. Nicht teilbare Wei, abgelehnte oder noch nicht ausgegebene Inputs
bleiben transparent für eine spätere Runde und sind keine Einnahme.

## 4. Der einfache Reward-Zyklus

1. Der Scanner fragt alle drei Sekunden nur nach **neuen finalisierten Blöcken** und
   verarbeitet mETF-`Transfer`-Logs ab dem verifizierten Creation-Block.
2. Ein Zyklus startet erst, wenn neues bestätigtes WETH das veröffentlichte
   Mindestbudget erreicht, die Gasreserve mindestens 1,2-mal der konservativen
   Schätzung entspricht, Gas höchstens 20 % des Zyklusbudgets kostet und alle
   Live-Gates grün sind.
3. Der Bot friert genau einen finalisierten Snapshot-Block samt Blockhash,
   Ausschlüssen, Holderbalances und eligible Supply ein.
4. Das verfügbare Rundenbudget wird Wei-genau in zehn gleiche WETH-Inputs geteilt.
5. Vor Zyklusstart müssen zwei RPCs zwei vollständige Routensätze im Abstand von
   mindestens 30 Sekunden reproduzieren. Vor jedem Kauf prüft der Bot Token, Router,
   Pool, Codehash, Pair, Fee, Liquidität,
   Quote, Price Impact, Slippage, Deadline und Input-Cap neu. Jede Transaktion wird
   simuliert. Freie Manager-Calldata ist verboten.
6. Der Bot führt ausschließlich die gebundene typed v2-, v3- oder v4-Route aus und
   misst den echten Reward-Token-Balancezuwachs der Operator-Wallet. Ein erwarteter
   Output oder `amountOutMinimum` ist kein Verteilbudget.
7. Erst wenn alle zehn Käufe receipt-gebunden sind, berechnet der Bot pro Token die
   direkten Holderbeträge und friert ein content-adressiertes Zyklusmanifest ein.
8. Die Operator-Wallet gibt dem unveränderlichen `DirectBatchPayout` nur die exakt für
   den Zyklus geplante Tokenmenge frei. Der Bot sendet pro Token Batches mit höchstens
   32 Empfängern und persistiert Plan, Nonce, Tx-Hash, Receipt und Ergebnis.
9. Ein Neustart setzt beim letzten eindeutig bestätigten Zustand fort. Eine ungeklärte
   Transaktion wird niemals blind neu gesendet.

Ein Fehler stoppt oder pausiert den Zyklus. Bereits bestätigte Käufe oder Auszahlungen
werden nicht erfunden, umgebucht oder als erfolgreich markiert. Es gibt keine Claim-UX.

## 5. Zehn Reward-Tokens

Der aktuelle Kandidatensatz ist manager-ausgewählt. Adressen sind maßgeblich; Namen
sind nur Hinweise. Jede Route bleibt bis zur frischen Live-Admission **unbestätigt**.

| # | Hinweis | Tokenadresse | gebundener Venue-Typ |
|---:|---|---|---|
| 1 | CASHCAT | `0x020bfC650A365f8BB26819deAAbF3E21291018b4` | Uniswap v3 |
| 2 | WALLET | `0x0339f5459FC690aC85F1782e15782A151b4A9E1b` | Uniswap v3 |
| 3 | HOODRAT | `0x8e62F281f282686fCa6dCB39288069a93fC23F1c` | Uniswap v2 |
| 4 | MARIAN | `0x01637b14B7378B99dE75A64d50656d98488D9a4d` | Uniswap v3 |
| 5 | Index | `0x56910D4409F3a0C78C64DD8D0545FF0705389870` | Uniswap v4 |
| 6 | GME | `0x7e86381A763F0Ecca2bDF27C54eAC403ddD48123` | Uniswap v3 |
| 7 | TENDIES | `0x45242320DBB855EeA8Fd36804C6487E10E97FCF9` | Uniswap v3 |
| 8 | 530A | `0x6E47d95928CB39b5E51bE425Aab2A5190418E943` | Uniswap v3 |
| 9 | worth | `0xfB1bcB6817F7b8fA86896D3253b16aEB7Bd6A5A8` | Uniswap v3 |
| 10 | JUGGERNAUT | `0xD7321801CAae694090694Ff55A9323139F043B88` | Uniswap v3 |

Der Manager kann den Satz nur **zwischen** Zyklen über ein neues versioniertes Manifest
ändern. Ein neuer Token benötigt dieselben Source-/Codehash-, Admin-/Mint-/Pause-/Tax-,
Transfer-, Pool-, Buy-/Sell-/Push- und Input-Cap-Gates. Es gibt zunächst kein Voting.

Bekannte wirtschaftliche Besonderheit: Die gebundene Index-v4-Route hat neben 1 % LP-
Fee eine unveränderliche 3-%-Hook-Fee auf Kauf und Verkauf. Die gepinnte `0.01`-WETH-
Probe verlor im Roundtrip rund 7,81 %. Der Bot modelliert diesen Cap, aber die Route
bleibt teuer und benötigt vor jedem Zyklus erneut eine grüne Admission.

## 6. Kauf-Sicherheit

Jede Route bindet Token, WETH, Venue-Version, Factory, Router, Quoter, Pool beziehungsweise
v4-`PoolKey`, Fee und erwartete Runtime-Codehashes. Erlaubt sind nur typisierte Adapter:

- v2: feste Zwei-Asset-Route WETH → Reward-Token;
- v3: `exactInputSingle` mit gebundener Pool-Fee;
- v4: gebundener `PoolKey`, Hook-Adresse und Actions; keine freie Universal-Router-Calldata.

Vor dem Signieren gelten fail-closed:

- Chain-ID, Router-, Quoter-, Factory-, Pool- und Token-Codehash stimmen;
- Pool enthält exakt WETH und den konfigurierten Reward-Token;
- aktuelle Quote und fee-neutralisierte Cross-Pool-Referenz bleiben unter den
  getrennten Impact- und Preisabweichungs-Caps;
- `amountOutMinimum`, Slippage, Deadline und maximaler WETH-Input sind gesetzt;
- beobachtete Liquidität und verfügbare Gasreserve liegen über den Mindestwerten;
- die exakt geplante Kauftransaktion simuliert mit dem echten Operator erfolgreich;
- der simulierte Empfänger ist ausschließlich die Operator-Wallet.

Die vollständige Source-/Admin-/Mint-/Pause-/Blacklist-/Tax-/Rebase-Prüfung und echte
Buy-/Transfer-/Sell-/Push-Probe ist ein separates versioniertes Token-Admission-Gate.
Ein unveränderter Codehash allein erkennt keine später umgelegte mutable Adminvariable.

Ein Scannerwert oder sichtbarer Pool beweist keine Sicherheit. Bei Quote-, RPC-,
Codehash- oder State-Drift wird nicht gekauft. „Kein MEV“ oder „keine harte Price
Impact“ wird nicht garantiert; die Caps begrenzen nur das akzeptierte Ergebnis.

## 7. Holder-Snapshot und direkte Beträge

Der laufende Scanner hält einen restart-sicheren Kandidatenindex. Für einen Zyklus
werden an einem finalisierten, blockhash-gebundenen Block alle Kandidaten per historischem
`balanceOf` gegengeprüft. Mindestens Nulladresse, Burn-Adresse, kanonische mETF-Pools,
Operator-Wallet und `DirectBatchPayout` sind ausgeschlossen.

Für Holder `a` und Reward-Token `t` gilt:

```text
amount(a,t) = floor(actualBought(t) * eligibleBalance(a) / eligibleSupply)
dust(t)     = actualBought(t) - sum(amount(a,t))
```

Die Gewichtung kommt nur aus mETF, nicht aus der Walletzahl oder Haltedauer. Ein Transfer
nach dem Snapshot ändert diesen Zyklus nicht. Nullbeträge werden nicht gesendet. Dust
bleibt inventar- und zyklusgebunden in der Operator-Wallet, wird öffentlich ausgewiesen
und darf ausschließlich dem nächsten Zyklus **desselben Reward-Tokens** zugerechnet
werden. Er ist keine Operator-Einnahme. Ein unerklärter Reward-Token-Zu- oder Abfluss
pausiert das Accounting und alle weiteren Auszahlungen dieses Tokens.

Wird ein Token aus dem Zehner-Set entfernt, bleibt sein Dust in einem privaten,
content-adressierten und auf 256 Tokens begrenzten Dust-Ledger quarantänisiert. Er wird
nicht auf den Ersatz-Token übertragen und blockiert dessen Zyklus nicht. Kommt der alte
Token später zurück, wird genau sein alter Dust weitergeführt; jede Balanceabweichung stoppt.

Zwei frische Runs mit getrennten Datencaches müssen denselben Blockhash, dieselbe
Holderliste, eligible Supply und dieselben Beträge erzeugen.

## 8. `DirectBatchPayout`

Der einzige neue onchain Hilfscontract ist klein, unveränderlich und nicht custodial:

- keine Owner-, Admin-, Upgrade-, Pause-, Rescue-, Sweep- oder beliebige Call-Funktion;
- `MAX_RECIPIENTS = 32` je Token-Batch;
- ein Batch enthält genau einen Reward-Token sowie gleich lange `recipients`- und
  `amounts`-Arrays;
- der Contract zieht per `transferFrom(msg.sender, holder, amount)` direkt aus der
  Operator-Wallet zum Holder;
- die Operator-Wallet setzt höchstens die exakte Zyklus-Allowance;
- der Replay-Key bindet Chain, Contract, Sender, Cycle, Token, Recipients und Amounts;
- derselbe exakte Batch kann nicht zweimal ausgeführt werden;
- ein Tokenfehler revertiert nur den aktuellen bounded Batch; bestätigte Batches
  anderer Tokens bleiben bestehen.

Der Contract beweist **nicht**, dass der Snapshot korrekt oder der Operator ehrlich ist.
Ein trusted Operator könnte einen anders geschnittenen oder falschen Batch signieren.
Deterministische Manifeste, Simulation, Journal und öffentliche Receipts machen Fehler
prüfbar, ersetzen aber keine onchain Berechtigungsprüfung.

## 9. Rollen und Secrets

### Founder

Startet mETF manuell und signiert den externen Launch selbst. Codex oder CI broadcastet
keinen Mainnet-Launch.

### Operator / Manager

Eine veröffentlichte Wallet empfängt Reward-Funds, hält gekaufte Tokens, wählt das
versionierte Zehner-Set und signiert Käufe, Approvals und Payout-Batches. Sie ist trusted
und custodial. Ein Verlust oder Missbrauch ihres Keys kann alle gehaltenen Funds treffen.

Automatisches Mainnet-Signing darf erst nach separater operativer Freigabe, Spending-
Caps, Gasreserve, kontrollierter Generalprobe und einem unabhängigen HTTPS-Alertkanal
aktiviert werden. Fehlgeschlagene Alertzustellung stoppt die Runtime. Private Key
oder Seed Phrase werden nie im Chat angefordert. Das Secret liegt ausschließlich in
einem lokalen Keychain-/Secret-Manager der Produktionsruntime.

## 10. Website

`thememes.finance` bleibt eine ultra-einfache statische Marketing-Landingpage. Vor
Launch ist der offizielle X-Link ihr einziges Ziel. Erst nach onchain verifizierter
mETF-Identität darf genau der offizielle Coin-Link als zweites Ziel hinzukommen.

Keine Wallet, kein Claim, Swap, Redeem oder NAV, kein Dashboard, keine Live-Funding-,
Holder-, Kauf- oder Payoutdaten, keine Admin-Oberfläche, kein GitHub-Link und keine
weitere Navigation. Risk-/Legal- und No-Guarantee-Copy bleibt statischer Text.
Technische Evidence und Monitoring laufen separat über Repository-/Release-Bundles.

## 11. Recht und öffentliche Sprache

Der Founder sitzt in der Schweiz. Vor Launch sind Betreiber-/Issuer-Identität,
projektgenaue Schweizer Counsel-/FINMA-Einordnung, Zieljurisdiktionen, Terms, Privacy
und Risk Notice harte Gates.

Öffentlich zwingend:

- Tokenname, aber kein regulierter ETF;
- kein Backing, NAV, Redeem oder Eigentumsanspruch an Operator-/Reward-Vermögen;
- externe Pool- oder Plattformfees sind nicht automatisch unser Reward-Budget;
- Operator, Manager, Wallet, RPC, DEX, Reward-Tokens und Snapshot sind trusted oder
  externe Abhängigkeiten;
- keine garantierte Auswahl, Höhe, Frequenz, Zustellzeit, Automation oder Werthaltigkeit;
- extern unauditiert und Totalverlust möglich.

Verboten sind insbesondere „Dividende“, „Yield“, „passives Einkommen“, „garantierte
Rewards“, „vollautomatisch“, „trustless“, „backed“, „NAV“, „audited“, „safe“ oder
„FINMA approved“ ohne echten Beleg.

## 12. Harte Launch-Gates

- mETF-Adresse, Creation-Block, Pool-/Launch-Fakten und Operator-Wallet onchain bestätigt.
- Zehn versionierte typed Routen mit frischen Codehash-, Pool-, Quote-, Liquiditäts-,
  Price-Impact-, Slippage-, Deadline-, Simulation- und Input-Cap-Evidences.
- 3-Sekunden-Scanner verarbeitet nur neue finalisierte Blöcke, erkennt Reorgs, kann
  vollständig neu aufbauen und reproduziert Snapshots unabhängig.
- `DirectBatchPayout` besteht Unit-, Fuzz-, Invariant-, Replay-, Tokenfehler-,
  Reentrancy- und bounded-gas Tests; Source und Runtime sind exakt verifiziert.
- Ein wertloser End-to-End-Zyklus beweist zehn Käufe, echte Outputmessung, Snapshot,
  Pro-rata-Plan, mindestens 700 Holder, 32er-Batches, Restart und keine Doppelzahlung.
- Bot bleibt default-off/dry-run; keine Mainnet-Signatur ohne separaten Operations-PASS.
- Journal und Evidence erklären jeden Funding-Wei, jeden Tokenoutput, jeden Batch,
  jeden Rest und jeden Fehler.
- Landingpage hält die statische Ein-/Zwei-Link-Grenze ein.
- Interner Security Review hat keine offenen Critical/High-Funde.
- Schweizer Legal-/FINMA-, Terms-/Privacy-/Risk-, Gas-/Budget- und Founder-Gates sind grün.

Bis dahin existiert **kein Mainnet-Launchkandidat**. „Fertig vorbereitet“ bedeutet,
dass der direkte Botpfad reproduzierbar getestet, begrenzt und operativ belegbar ist.
Es bedeutet nicht: extern auditiert, trustless, profitabel, garantiert oder gestartet.

## Externe Primärquellen

- [Robinhood Chain verbinden](https://docs.robinhood.com/chain/connecting/)
- [Robinhood Chain Contracts](https://docs.robinhood.com/chain/contracts/)
- [Uniswap v2 Deployments](https://developers.uniswap.org/docs/protocols/v2/deployments)
- [Uniswap v3 Deployments](https://developers.uniswap.org/docs/protocols/v3/deployments)
- [Uniswap v4 Deployments](https://developers.uniswap.org/docs/protocols/v4/deployments)

Externe Dokumentation ist Discovery. Vor jeder Signatur zählt der aktuelle On-chain-
State und die exakt simulierte Transaktion.
