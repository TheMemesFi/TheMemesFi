# The Memes Direct Reward v1 — verbindliche Architektur

Stand: 12. Juli 2026
Status: Kernimplementierung und lokale Gates vorhanden; Live-, Operations- und Legal-Gates offen
Produkt: **The Memes ETF (`mETF`)** auf Robinhood Chain `4663`

## 1. Geltung und Reset

Sechs Dokumente werden synchron gehalten: [`../../MASTERPLAN.md`](../../MASTERPLAN.md)
für Produktwahrheit, diese Datei für die technische Norm,
[`VERIFICATION.md`](./VERIFICATION.md) für Gates,
[`../../LAUNCH-CHECKLIST.md`](../../LAUNCH-CHECKLIST.md) für Evidence-Status sowie
[`../../README.md`](../../README.md) und [`../../AGENTS.md`](../../AGENTS.md) als
abgeleitete Zusammenfassungen. Bei Konflikten gilt genau diese Reihenfolge.

Einzige aktive Architektur ist ein manuell extern gestarteter mETF plus ein separater,
trusted Direct-Reward-Bot. Historisch und nicht launchfähig sind Varianten mit:

- eigenem mETF-ERC-20, eigenem Pool, v4-Hook, LP-Bootstrap oder LP-Lock;
- Transfer-Tax, 1-%-Dev-/1-%-Reward-Hook-Fee, Vault, Genesis, Zap, NAV oder Redeem;
- RewardBuyer-/Managed-Set-/Cycle-/Checkpoint-/Claim-Code;
- NOXA-FeeRouter-Collection als Botabhängigkeit;
- Merkle-Tree, Root-Publisher, `MerklePushDistributor` oder Claim-UX.

Alter Source, Keeper, Monitor, Website-, Testnet- und Release-Code bleibt nur
historische Evidence. Er darf nicht deployed oder als PASS für Direct Reward v1 genutzt werden.

## 2. Komponenten und Trust Boundary

```text
External manual launch
         │
         └── verified mETF ERC-20 + creation block
                         │ Transfer logs
                         ▼
              Holder Index / 3s Poller
                         │ finalized snapshot
                         ▼
                 Pro-rata Planner

Operator wallet (trusted, custodial)
     │ confirmed WETH funding
     ├── typed v2/v3/v4 Buyer ──► 10 actual token outputs
     │                                  │
     └── exact allowances               ▼
                              immutable DirectBatchPayout
                              max 32 recipients per token batch
                                          │
                                          ▼
                                      mETF holders
```

### 2.1 Externer Launch

Der Founder startet mETF selbst über eine externe Oberfläche, aktuell geplant NOXA Fun.
Der Bot besitzt keine NOXA-Factory-, Locker-, FeeRouter- oder Collect-Integration und
setzt keine bestimmte Poolfee oder Einnahmesemantik voraus. Seine Launchinputs sind nur:

```text
chainId = 4663
metfToken
metfCreationBlock
canonicalMetfPools[]
```

Diese Werte werden erst nach Launch aus Transaktion, Receipt, Logs, Runtime und Live-
State gebunden. Der Tokenlaunch bleibt außerhalb dieser Automation und Founder-only.

### 2.2 Offchain Bot

Der Bot enthält genau fünf aktive Module:

1. `holder-indexer`: inkrementeller `Transfer`-Log-Index plus Snapshot-Reconciliation;
2. `funding-ledger`: tatsächliche WETH-Deltas, Reservierungen und Restbestände;
3. `route-engine`: fest typisierte v2-/v3-/v4-Quotes, Simulationen und Käufe;
4. `payout-planner`: deterministische Pro-rata-Beträge und 32er-Batches;
5. `executor-journal`: nonce-/receiptgebundene, restart-sichere Zustandsmaschine.

Dry-run und unsigned output sind Default. Live-Signing ist ein eigener, explizit
freizugebender Runtime-Modus mit lokalem Secret-Store.

### 2.3 Onchain Batch-Helper

`DirectBatchPayout` ist der einzige neue Contract. Er verifiziert keinen Snapshot und
hält keine Funds zwischen Calls. Er reduziert nur die Zahl der Transaktionen und bindet
identische Batch-Replays.

## 3. Unveränderliche Produktregeln

1. mETF wird manuell extern gestartet; kein eigener Launch-Contract.
2. Kein NOXA- oder Fee-Collection-Call ist Teil der Botlogik.
3. Nur tatsächlich bestätigter WETH-Zufluss der Operator-Wallet zählt als Funding.
4. Keine Dev-, Founder-, Treasury- oder Revenue-Abzweigung.
5. Ein Zyklus verwendet genau zehn eindeutige, versioniert konfigurierte Reward-Tokens.
6. Der gebundene WETH-Input ist für alle zehn Tokens Wei-genau gleich.
7. Nur tatsächliche Operator-Balance-Deltas nach bestätigten Käufen werden verteilt.
8. Holdergewichtung stammt aus genau einem finalisierten, blockhash-gebundenen Snapshot.
9. Auszahlungen gehen direkt und nur an Snapshot-Holder, in maximal 32er-Tokenbatches.
10. Kein Merkle, Root-Publisher, Holder-Claim, Wallet-Connect oder frei wählbarer Empfänger.
11. Der Operator ist trusted und custodial; `DirectBatchPayout` macht das System nicht trustless.
12. Keine Reward-, Frequenz-, Preis-, MEV-, Zustell-, Liquiditäts- oder Wertgarantie.
13. Schweizer Legal-, Terms-, Privacy- und Risk-Gates bleiben vor Launch hart.

## 4. Konfiguration

Ein livefähiger Config-Snapshot bindet mindestens:

```text
schemaVersion
chainId
metfToken
metfCreationBlock
canonicalMetfPools[]
operator
fundingToken             // WETH
pollIntervalMs           // 3000
minimumConfirmations
minCycleWeth
nativeGasReserve
maxCycleWeth
rewardRoutes[10]
snapshotExclusions[]
batchPayout
maxRecipientsPerBatch    // 32
rpcIdentityPolicy
liveSigningEnabled       // false by default
stateDirectory           // live: absolut, privat und außerhalb des Repository
```

Ein Reward-Route-Eintrag ist eine diskriminierte Union, keine freie Calldata:

```text
common: token, venue, poolIdentity, inputCapWeth, maxImpactBps,
        maxSlippageBps, deadlineSeconds, tokenCodehash, routerCodehash
v2:     factory, router, pair, path = [WETH, token]
v3:     factory, router, quoter, pool, fee, sqrtPriceLimitX96 policy
v4:     poolManager, universalRouter, quoter, stateView, permit2,
        PoolKey(currency0,currency1,fee,tickSpacing,hooks), actionTemplateHash
```

Alle Adressen werden EIP-55-normalisiert, alle Integerwerte als verlustfreie Base-
Units verarbeitet. Ein fehlender Cap, eine freie Router-Target-Adresse oder ein
unbekannter Venue-Typ macht Live-Mode ungültig.

## 5. Holder-Indexer

### 5.1 Drei-Sekunden-Takt

Alle `3_000 ms` prüft der Poller die Heads seiner RPCs. Er verarbeitet nur den Bereich:

```text
lastFinalizedProcessed + 1 ... observedHead - minimumConfirmations
```

Kein neuer finalisierter Block bedeutet keine Arbeit. Der Takt löst niemals direkt
einen Kauf oder Payout aus. Provider-Ausfall, Rate-Limit oder Head-Uneinigkeit darf den
Bot verlangsamen; ein 3-Sekunden-Ergebnis wird nicht garantiert.

### 5.2 Persistenter Index

Für jedes verarbeitete Chunk persistiert der Index atomar:

- Start-/Endblock und Endblockhash;
- RPC-Identität;
- sortierte Logs `(blockNumber, transactionIndex, logIndex)`;
- betroffene From-/To-Adressen;
- abgeleitete Balances und Cursor;
- Hash des vorherigen Journalzustands.

Logs sind nach `(transactionHash, logIndex)` idempotent. Self-Transfers und Zero-
Transfers verändern Balances nicht; Mint/Burn via Nulladresse werden korrekt bilanziert.
Chunkgrößen werden nur bei echten Result-Range-/Payload-Limits verkleinert. Rate-Limits
oder Timeouts lösen keine unbeschränkte rekursive Request-Vermehrung aus.

### 5.3 Reorg und Wiederaufbau

Vor einem neuen Chunk wird der gespeicherte Endblockhash erneut gelesen. Bei Drift wird
bis zum letzten gemeinsamen Checkpoint zurückgerollt und deterministisch neu aufgebaut.
Ein kompletter Rebuild ab `metfCreationBlock` muss jederzeit möglich sein.

### 5.4 Snapshot-Freeze

Ein Zyklus bindet genau:

```text
chainId
metfToken
snapshotBlock
snapshotBlockHash
minimumConfirmations
allCandidateAddresses
exclusions
eligibleBalances
eligibleSupply
holderCount
```

Alle Kandidaten werden per `balanceOf({blockNumber: snapshotBlock})` gegengeprüft.
Mindestausschlüsse sind Nulladresse, Burn-Adresse, kanonische mETF-Pools,
Operator-Wallet und `DirectBatchPayout`. Der Snapshot wird kanonisch nach Adresse
sortiert. Zwei Runs mit getrennten Caches müssen byteidentisch sein.

Ein Token, dessen historische `balanceOf`-Reads nicht funktionieren oder dessen
Transferlogs die Balances nicht reproduzieren, ist für dieses Modell nicht launchfähig.

## 6. Funding-Ledger und Zykluszustand

### 6.1 Funding

Das Ledger zählt ausschließlich bestätigte WETH-`Transfer`-Logs und pinned
`balanceOf`-Deltas der Operator-Wallet. Natives ETH ist nur Gas und wird getrennt
geführt. Ein externer Plattformanteil, UI-Wert oder `volume * fee` zählt nicht.

```text
availableWeth = confirmedReceivedWeth
              + carriedUnspentWeth
              - confirmedPurchaseInputs
              - reservedInputsOfOpenCycles
              - documentedOutflows
```

Ein Zyklus startet nur wenn:

```text
availableWeth >= minCycleWeth
availableWeth <= maxCycleWeth or cycleInput is capped
nativeEth >= nativeGasReserve
nativeEth >= 1.2 * conservativeGasEstimate
conservativeGasCost <= 20% of cycleWeth
all ten route admissions are fresh
no unresolved transaction exists
```

Ein **neues** Runtime-Ledger darf nur an einem von beiden RPCs bestätigten finalisierten
Block mit WETH-Balance null initialisiert werden. Existieren bereits Funds, muss der
vorherige private, content-adressierte Ledgerstand wiederhergestellt werden; ein
Neustart darf vorhandene Walletbestände nicht still als neues Funding klassifizieren.

### 6.2 Zustandsmaschine

```text
DISCOVERED
  -> SNAPSHOT_FROZEN
  -> INPUTS_RESERVED
  -> BUYING
  -> PURCHASED
  -> PAYOUT_PLANNED
  -> APPROVED
  -> PUSHING
  -> COMPLETE

any state -> PAUSED | INCIDENT
```

Jeder Übergang schreibt zuerst den beabsichtigten Call, dann bei Broadcast den Tx-Hash
und erst nach Finalität Receipt plus Balance-Deltas. Ein Neustart fragt ungeklärte
Hashes ab und sendet nie blind mit einer neuen Nonce erneut.

## 7. Typed Route Engine

### 7.1 Gemeinsame Preflight-Gates

Vor einem neuen Zyklus müssen zwei unabhängige RPCs zwei vollständige Zehn-Routen-
Bundles an unterschiedlichen kanonischen Heads mit mindestens 30 Sekunden Abstand
reproduzieren. Vor jeder einzelnen Kauftransaktion wird zusätzlich ein frisches
Dual-RPC-Bundle verlangt.

Vor **jedem** Kauf liest und bindet der Bot frisch:

- Chain-ID und finalisierten Referenzblock;
- Runtime-Codehash von Token, Router, Quoter, Factory, Pool/Manager und Permit2 soweit relevant;
- Pooltokens, Fee, v4-Hook und Poolinitialisierung;
- WETH- und Reward-Token-Balances beziehungsweise Venue-Liquiditätsstate;
- Quote für den echten Input und eine kleine Referenzquote;
- berechneten Price Impact, Slippage-Cap, Deadline, Gas und Input-Cap;
- Simulation der exakt geplanten Kauftransaktion mit dem echten Operator als Sender.

Der aktuelle Input darf weder Token-Cap noch `maxCycleWeth / 10` überschreiten.
Quote und Signatur dürfen höchstens bis zur gebundenen Deadline auseinanderliegen.
Bei RPC-Dissens, Stale-Quote, Codehash-Drift oder Simulationsfehler wird nicht gesendet.

Source-, Proxy-, Admin-, Mint-, Pause-, Blacklist-, Tax-, Rebase- und Restriction-
Prüfung sowie echte Buy-/Transfer-/Sell-/Push-Proben gehören in die versionierte
Token-Admission vor Freigabe einer Route. Ein generischer ERC-20-Runtimecheck kann
nicht jede mutable Adminvariable zuverlässig entdecken. Deshalb bleibt eine Route bei
fehlender oder abgelaufener Admission rot, auch wenn Codehash und Quote stimmen.

### 7.2 Price Impact und Mindestoutput

Der Adapter normalisiert echte und kleine Referenzquote auf dieselben Dezimalstellen.
Die Referenzquote dient als lokale marginale Preisnäherung; Venue-Fee wirkt in beiden
Quotes. Der konservative `impactBps` muss unter dem konfigurierten harten Cap liegen.
Werden zwei v3-Pools mit unterschiedlichen Fee-Tiers verglichen, werden die
deterministischen LP-Fees vor dem Preisvergleich neutralisiert. Der separate
Price-Impact-Cap bleibt davon unverändert.

```text
amountOutMinimum = floor(expectedOut * (10_000 - maxSlippageBps) / 10_000)
```

V2 bindet Reserves und Pair; v3 bindet QuoterV2/Pool/Fee und `sqrtPriceX96After`; v4
bindet Quoter/StateView und den vollständigen `PoolKey`. Kein Adapter akzeptiert
Manager-Calldata, mehrstufige unbekannte Paths oder einen frei gewählten Empfänger.

Diese Regeln begrenzen akzeptierte Ausführung, garantieren aber weder Best Execution
noch Schutz vor MEV oder schnellen Preisbewegungen.

### 7.3 Gleiche Inputs und echte Outputs

Für `cycleWeth`:

```text
perTokenInput = floor(cycleWeth / 10)
unallocatedWei = cycleWeth - 10 * perTokenInput
```

Jeder Kauf nutzt exakt `perTokenInput`. Nach finalem Receipt gilt ausschließlich:

```text
actualBought(token) = operatorBalanceAfter - operatorBalanceBefore
```

Der Bot darf `expectedOut`, Eventdaten allein oder `amountOutMinimum` nicht als Output
verbuchen. Ein partiell gekaufter Zyklus pausiert; vorhandene Outputs bleiben dem Zyklus
zugeordnet. Sie werden weder heimlich ersetzt noch auf neun Tokens umverteilt.

## 8. Pro-rata-Plan

Für jeden Snapshot-Holder `a` und Reward-Token `t`:

```text
entitlement(a,t)
  = floor(actualBought(t) * eligibleBalance(a) / eligibleSupply)

dust(t)
  = actualBought(t) - sum(entitlement(a,t))
```

Regeln:

- Berechnung ausschließlich mit Ganzzahlen;
- deterministische Sortierung nach Reward-Token, dann Holderadresse;
- ein Holder mit berechnetem Nullbetrag bleibt im eligible Supply, erzeugt aber keinen Call;
- Summe der Entitlements darf `actualBought(t)` nie überschreiten;
- Dust bleibt transparent in der Operator-Wallet und darf ausschließlich dem nächsten
  Zyklus desselben Reward-Tokens über dessen content-adressiertes Manifest zugerechnet werden;
- verlässt ein Token das aktive Set, bleibt sein Dust in einem auf 256 eindeutige Tokens
  begrenzten Runtime-Ledger quarantänisiert; ein Ersatz erhält null Carry, und nur eine
  spätere Wiederaufnahme desselben Tokens darf dessen alten Dust verwenden;
- ein unerklärter Reward-Token-Zu- oder Abfluss pausiert Accounting und Payouts dieses Tokens;
- Snapshot- oder Amount-Manifest ist nach dem ersten Approval unveränderlich;
- ein Fehler erzeugt eine neue Zyklus-ID, niemals stilles Überschreiben.

Das Manifest bindet Config-Hash, Snapshot, Funding, zehn Buy-Receipts, echte Outputs,
alle Entitlements, Dust, Batchgrenzen und geordnete Batches.

## 9. `DirectBatchPayout`

### 9.1 Oberfläche

Die minimale semantische Oberfläche ist:

```text
MAX_RECIPIENTS() -> 32
pushBatch(cycleId, token, recipients[], amounts[]) -> batchId
executedBatch(batchId) -> bool
computeBatchId(sender, cycleId, token, recipients[], amounts[]) -> bytes32
```

Der Replay-Key ist domain-separiert:

```text
keccak256(abi.encode(
  block.chainid,
  address(this),
  msg.sender,
  cycleId,
  token,
  recipients,
  amounts
))
```

### 9.2 Harte Contract-Invarianten

- kein Proxy, Owner, Admin, Upgrade, Pause, Rescue oder Sweep;
- kein beliebiger External Call, Router oder Approval durch den Contract;
- nonzero Token, 1 bis 32 Empfänger, gleiche Arraylängen;
- nonzero, eindeutige Empfänger und nonzero Beträge im Batch;
- checked Summe ohne Overflow;
- identischer Batch-Key höchstens einmal;
- Replay-Key wird vor externen Transfers markiert; ein Revert rollt die Markierung zurück;
- reentrancy-safe Ausführung;
- Transfer ausschließlich `token.transferFrom(msg.sender, recipient, amount)`;
- kein Custody- oder Restbestandspfad im Contract;
- ein Batchfehler kann keine bereits finalisierten anderen Batches verändern.

Vor dem ersten Batch eines Tokens genehmigt die Operator-Wallet höchstens die exakte
Summe der noch geplanten Entitlements dieses Zyklus. Nach Abschluss muss die Allowance
verbraucht sein; bei Abbruch wird sie explizit auf null gesetzt.

### 9.3 Ehrliche Grenze

Der Contract kennt mETF, Holderbalances und Snapshot nicht. Er verhindert nur den
identischen Replay. Der trusted Operator könnte einen anderen `cycleId`, andere Arrays
oder einen anders geschnittenen Batch signieren. Offchain Manifest, Simulation,
Allowances, Journal und Receipts sind deshalb Sicherheits- und Transparenzgates, aber
keine trustless Berechtigung.

Reward-Tokens mit Tax, Rebase, Blacklist, pausierbarem Transfer oder ungewöhnlichen
Returnwerten werden in Admission abgelehnt. Ein später verändertes Token kann trotzdem
einen Batch blockieren; der Bot pausiert und veröffentlicht den Fehler.

## 10. Executor und Signer

Jeder Transaktionstyp besitzt einen festen Encoder:

- v2/v3/v4 Kauf;
- ERC-20 Approval mit exaktem Spender und Cap;
- `DirectBatchPayout.pushBatch`.

Vor Broadcast werden Chain, Sender, Nonce, Ziel, Wert, Calldata-Hash, Gas-Cap,
Simulationsergebnis, Deadline und erwartete State-Deltas angezeigt und journalisiert.
Live-Mode darf nur die freigegebenen Targets und Funktionsselektoren senden.

Secrets:

- nie in Git, `.env.example`, CI, Browserformular, Logs, Evidence oder Chat;
- nur lokaler OS-Keychain-/Secret-Manager der Operator-Runtime;
- keine Seed Phrase; ein einzelner dedizierter Operator-Key mit begrenzten Funds;
- Rotation stoppt zuerst den Bot, klärt Pending-Nonces und setzt Allowances auf null.

Die Runtime hält eine Single-Process-Sperre und private `0600`-Journale außerhalb des
Repository. Intents und exakte signierte Bytes werden vor Broadcast persistiert.
Nach einem unklaren Ergebnis ist nur die identische Raw-Transaktion bounded erneut
sendbar; eine neue Nonce oder geänderte Transaktion wird nicht automatisch erzeugt.

## 11. Evidence und Monitoring

Jeder grüne Clean-Clone-CI-Lauf erzeugt zusätzlich zweimal ein byteidentisches,
SHA-256-adressiertes **repository-only Offline-Bundle** aus dem exakten Commit, den
aktiven Konfigurationen, dem Contract-Artefakt und dem statischen Website-Build. Das
veröffentlichte Archiv wird nach dem Download erneut gegen sein Manifest geprüft.
Dieses Bundle belegt keine Mainnet-Transaktion, kein Deployment, keine frische Route,
keinen Provider-, Operations-, Security- oder Legal-PASS.

Jeder Zyklus erzeugt no-clobber, content-adressierte Artefakte für:

- Config und zehn Route-Admissions;
- Funding-Deltas und reserviertes Budget;
- Snapshot-Block/-Hash, Transfer-Cursor, Holder, Ausschlüsse und eligible Supply;
- zehn Quotes, Simulationen, signed-request hashes, Receipts und echte Outputs;
- Pro-rata-Manifest, Dust, Allowances und geordnete 32er-Batches;
- Tx-/Nonce-/Receiptjournal, Holder-Deltas, Fehler und Restinventar.

Monitoring alarmiert mindestens bei:

- RPC-Head-Dissens, Reorg, Scannerstillstand oder Rebuild-Abweichung;
- Funding-Abfluss, Gasreserve unter Minimum oder unbekannter Allowance;
- Token-/Pool-/Router-/Quoter-/Factory-/Codehash-Drift;
- Price Impact, Slippage, Liquidität oder Quote außerhalb Caps;
- Pending-/replaced/dropped Tx, Nonce-Lücke, Batchreplay oder Partial Failure;
- Operator-Bestand, geplantem Output und bestätigter Zustellung im Widerspruch;
- unerklärtem Reward-Token-Zu- oder Abfluss gegenüber dem zyklusgebundenen Inventar.

Live-Mode verlangt einen unabhängigen HTTPS-Alertwebhook ohne URL-Userinfo. Ein bounded
Startup-Probe läuft vor Scanner-/Runtime-Arbeit; danach sendet die Runtime ausschließlich
redigierte `retrying`-, `failed`- und `recovered`-Events. Ein HTTP-/Netzwerkfehler oder
eine volle bounded Alertqueue bricht die Runtime ab; der
echte Endpoint und optionale private Path-/Query-Tokens bleiben im Host-Secret-Store.

Monitoring verhindert weder Keymissbrauch noch externe Token-/DEX-Änderungen und ist
keine Rewardgarantie.

## 12. Website-Grenze

Die Website ist statisches Marketing. Vor Launch ist X das einzige Ziel; nach onchain
verifiziertem Launch darf genau der offizielle Coin-Link hinzukommen. Keine Wallet,
kein Claim, Swap, Redeem, NAV, Dashboard, Live-Holder-/Funding-/Kauf-/Payoutdaten,
Admin-Oberfläche, GitHub-Link oder weitere Navigation.

Risk-/Legal- und No-Guarantee-Copy bleibt statischer Text. Technische Evidence und
Monitoring laufen separat und werden nicht in die Landingpage eingebettet.

## 13. Sicherheits-, Operations- und Legal-Grenze

Vor Live-Mode erforderlich:

- verifizierte mETF-Identität und externe Launch-Fakten;
- provider-taugliche redundante RPCs statt eines ungeprüften Single-Endpoint-Betriebs;
- feste nicht-null Caps für Funding, Impact, Slippage, Deadline, Gas und Tokeninputs;
- Test/Fuzz/Invariant/Adversarial-PASS für Scanner, Planner, Route Engine, Journal und Contract;
- kontrollierter E2E-Zyklus mit zehn Tokens und mindestens 700 Holdern; lokal belegt,
  aber vor Live-Mode aus Clean Clone und mit finalen Identitäten erneut zu erzeugen;
- interner Review ohne offene Critical/High-Funde;
- dokumentierter Operator-Key-/Allowance-/Incident-/Stop-Prozess;
- Schweizer Counsel-/FINMA-, Terms-, Privacy- und Risk-PASS.

Kein Mainnet-Broadcast aus Codex oder CI. Kein externes Audit wird behauptet. Die
Operator-Automation darf erst nach separater Operations-Freigabe von default-off auf
live gesetzt werden.

## 14. Definition of Done

Technisch fertig ist Direct Reward v1 erst, wenn:

1. alle alten Launch-/Merkle-/Claim-/Managed-Pfade fail-closed historisch sind;
2. Scanner und Snapshots reproduzierbar und reorg-sicher sind;
3. zehn typed Routen vor jeder Ausführung alle Caps fail-closed prüfen;
4. nur echte gekaufte Outputs in direkte Pro-rata-Batches gelangen;
5. `DirectBatchPayout` und der restart-sichere Executor die finalen Gates bestehen;
6. ein realistischer wertloser Zyklus end-to-end reproduziert ist;
7. Website-, Security-, Operations-, Legal- und Founder-Gates vollständig sind.

Das manuelle Erzeugen eines mETF-Tokens allein erfüllt diese Definition nicht.
