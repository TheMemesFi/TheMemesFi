# mETF Phase 0 — verbindliches Launch-Design

**Status:** vom Founder am 9. Juli 2026 ausdrücklich freigegeben

**Datum:** 9. Juli 2026

**Produkt:** Meme ETF (`mETF`) auf Robinhood Chain

**Scope:** vollständig launch-ready bis vor die Founder-signierten Mainnet-Transaktionen

## 1. Verbindliche Produktregeln

1. Phase 0 verwendet genau fünf unveränderlich festgelegte Robinhood-Chain-Tokenadressen: CASHCAT, DIH, ARROW, MARIAN und 4663. Das spätere Verhalten, die Adminrechte, Liquidität und der Wert dieser fremden Tokens sind dadurch nicht garantiert. Die Adressen werden im Deployment-Receipt festgeschrieben.
2. Der Genesis-Korb wird nach tatsächlichem ETH-Einsatz ungefähr gleichgewichtet aufgebaut: 20 % des investierten Netto-ETH pro Coin. Danach gibt es keine Rotation und kein Rebalancing. Die Wertgewichte dürfen mit den Marktpreisen driften.
3. Ein mETF ist ein proportionaler Anspruch auf feste Mengen aller fünf Vault-Coins. Folge-Mints müssen den dann bestehenden Mengen pro mETF folgen; sie stellen nicht wieder 5 × 20 % her.
4. Die Supply ist variabel: faire Mints erhöhen Vault-Bestände und Supply im selben Verhältnis, Redeems reduzieren beides proportional. Normale ERC-20-Transfers sind steuerfrei.
5. Es gibt zwei Ausführungswege für denselben mETF:
   - Primärmarkt: ETH-Zap kauft den aktuellen proportionalen Korb und mintet neue mETF; der Rückweg verbrennt mETF, verkauft den Korb und zahlt ETH aus.
   - Sekundärmarkt: der kanonische Uniswap-v4-Pool handelt bereits existierende mETF gegen native ETH.
6. Der Marktpreis und der indikative Korbwert sind zwei getrennte Werte. Arbitrage koppelt sie nur innerhalb des vollständigen Kosten- und Risikobands.
7. Der öffentliche Kauf-/Verkaufsbutton quotiert beide Wege und verwendet pro Transaktion den besseren der beiden vollständig unsplitteten Netto-Quotes. Eine theoretisch bessere Aufteilung über beide Wege ist nicht Teil von Phase 0.
8. Neue Einlagen erhöhen Vault-Wert und Supply proportional. Steigendes AUM allein erhöht nicht den NAV pro mETF und ist keine Rendite.
9. Ein normaler Zap-In und der einmalige Seed-Mint erhalten fünf explizite ETH-Splits aus dem signierten Frontend-/Keeper-Quote. `minTokenOut` begrenzt nur die Ausführung und kann die aktuellen proportionalen Kaufmengen nicht selbst herleiten. Für den Zap-In muss die Summe exakt dem Brutto-ETH abzüglich der einmaligen Projektgebühr entsprechen; beim Seed-Mint exakt `msg.value`. Der Genesis-Kauf verwendet keine frei wählbaren Splits, sondern zwingend exakt ein Fünftel des Netto-Ausführungsbetrags je Coin.
10. Die fünf Underlying-Routen werden einmalig als geordnete v2-/v3-Routen festgeschrieben. Der Routen-Hash bindet Chain, Router, Systemadressen, erwartete Runtime-Codehashes, Basket-Reihenfolge und Pool-Codehashes. Nach Finalisierung existiert kein Route-Setter mehr, der erfolgreich sein kann.

## 2. Gebühren

1. Die **mETF-Projektgebühr** startet bei exakt 100 Basispunkten (1 %) und besitzt eine unveränderliche Obergrenze von 1 %. Sie ist keine Uniswap-Protokollgebühr.
2. Beim offiziellen ETH-Zap-Kauf gilt `fee = floor(bruttoETH × 100 / 10.000)` und `basketETH = bruttoETH − fee`. Nur `basketETH` wird, abzüglich externer Swapkosten, in den Korb investiert.
3. Beim offiziellen ETH-Zap-Verkauf gilt nach allen Underlying-Swaps `fee = floor(bruttoErzeugtesETH × 100 / 10.000)` und `userETH = bruttoErzeugtesETH − fee`.
4. Ein kanonischer Pool-Swap zahlt ausschließlich die Hook-Projektgebühr; ein Zap zahlt ausschließlich die Zap-Projektgebühr. Eine einzelne Transaktion darf nie beide mETF-Projektgebühren auslösen.
5. Der kanonische mETF/native-ETH-v4-Pool verwendet exakt 0,30 % statische LP-Gebühr. Frontend und Quotes zeigen Projektgebühr, LP-/Underlying-Gebühren, Price Impact und Gas getrennt sowie als eine Gesamtkostenzahl.
6. Ein unveränderter offizieller Zap-In-/Zap-Out-Roundtrip verliert allein durch die Projektgebühr `1 − 0,99² = 1,99 %`, bevor externe Kosten hinzukommen. Dies wird vor Transaktionen sichtbar ausgewiesen.
7. Direkte ERC-20-Transfers sind gebührenfrei. Direkte In-kind-Vault-Interaktionen und fremde Pools können die Convenience-/Poolgebühr umgehen; deshalb wird nie behauptet, 1 % jedes weltweit möglichen Transfers zu vereinnahmen.
8. Der FeeCollector führt keine Nutzerkonten. Nur die endgültig festgeschriebenen Adressen von ZapRouter, FeeHook und GenesisEscrow dürfen `recordProjectFee()` aufrufen und den monotonen Zähler `totalProjectFeesReceived` erhöhen. Direkte oder erzwungene ETH-Zahlungen können seine Balance, aber nie diesen Zähler erhöhen. Der Empfänger wird beim Deployment unveränderlich gesetzt. Eine permissionless `flush`-Funktion darf die gesamte vorhandene ETH-Balance nur an diesen Empfänger weiterleiten.
9. Phase-0-Projektgebühren fließen vollständig an den unveränderlichen Fee-Empfänger und erhöhen weder Vault-Backing noch LP-Tiefe.

## 3. Uniswap-v4-Hook

Der Phase-0-Hook bleibt absichtlich klein und prüfbar. Der kanonische Pool-Key besteht aus mETF, nativer ETH, exakt 0,30 % statischer LP-Gebühr, Tick-Spacing 60 und genau diesem Hook. Der Hook lehnt jeden anderen Pool-Key sowie Exact-Output-Swaps ab. Er unterstützt ausschließlich Exact-Input und darf ausschließlich:

1. die kanonische Pool-Initialisierung an die vorbereitete Launch-Sequenz binden,
2. für ETH→mETF exakt 1 % des tatsächlichen Brutto-ETH-Inputs und für mETF→ETH exakt 1 % des tatsächlichen Brutto-ETH-Outputs über belegte v4-Return-Deltas abrechnen,
3. Gebührenereignisse und einen eindeutigen kanonischen Pool-Identifier veröffentlichen,
4. über exakt festgelegte `beforeSwap`-/`afterSwap`-Permissions ausschließlich mit dem unveränderlichen PoolManager abzurechnen und die verdiente native ETH direkt an den unveränderlichen FeeCollector auszuzahlen,
5. über einen Circuit Breaker die aktuelle Projektgebühr ausschließlich monoton und irreversibel zu reduzieren. Null deaktiviert sie dauerhaft.

Der Hook darf nicht:

- den NAV berechnen,
- Basket-Coins verwahren oder handeln,
- die aktuelle Gebühr erhöhen oder eine frühere Reduktion rückgängig machen,
- eine 99-%-Sniper-Steuer erheben,
- Vault-Bestände verändern,
- caller- oder adminbestimmte externe Ziele aufrufen; erlaubt sind ausschließlich die fest verdrahtete Abrechnung mit PoolManager und FeeCollector,
- upgradebar sein.

Der Circuit Breaker ist ein irreversibler Sicherheitsabbau: Er kann Nutzerkosten und Hook-Komplexität verringern, niemals neue Rechte oder höhere Gebühren aktivieren. Exact-Input- und Gebühren-Deltagleichungen sind ein separates Testnet- und Invariant-Gate; Exact-Output bleibt in Phase 0 ausdrücklich unsupported.

## 4. Trust- und Admin-Modell

1. METF, BasketVault, ZapRouter, FeeCollector, FeeHook, GenesisEscrow, LiquiditySeedEscrow und LiquidityLock sind nicht upgradebar und verwenden keine Proxies.
2. Der Basket wird genau einmal gesetzt und danach technisch unveränderlich. Phase 0 hat keine Wochenrotation; der Scanner veröffentlicht nur Rankings und Warnungen.
3. Nach Abzug der vorab ausgewiesenen Projektgebühr kann kein Admin und keine Dev-Wallet freie Vault-Assets, verbleibendes Nutzer-ETH oder fremde mETF entnehmen.
4. Die unveränderliche Guardian-Rolle ist auf folgende Zustandsänderungen begrenzt:

| Recht | Setzen | Lösen | Harte Grenze |
|---|---|---|---|
| alle neuen Mints pausieren | ja | ja | berührt Redeem nie |
| Constituent quarantänisieren | ja | ja | pausiert **alle** neuen Mints; überspringt oder entfernt kein Leg |
| Redeem pausieren | ja | vorzeitig aufheben | höchstens 24 Stunden, danach mindestens 7 Tage Cooldown/offen |
| Hook-Projektgebühr senken | ja | nein | nur monoton bis 0 %, nie wieder erhöhbar |
| Guardian endgültig aufgeben | ja | nein | deaktiviert alle verbleibenden Guardian-Rechte |

5. Der Guardian darf Basket, Fee-Empfänger, Router-Adressen, Pool-Key, LP-Gebühr oder Projektgebührenobergrenze nicht ändern.
6. Handelsrouten werden über ein einmaliges `finalizeRoutes()` eingefroren. Zuvor müssen exakt fünf Routen, die unveränderlichen Router-Codehashes und die Pool-Existenz geprüft sein; danach reverten sämtliche Route-Setter permanent. Fällt später eine Route aus, bleibt der direkte In-kind-Redeem der unveränderliche Notausgang, vorbehaltlich der begrenzten Pause und möglicher Deferred Claims.
7. Der Founder verwendet keinen Multisig. Deshalb erhält die einzelne Hardware-Wallet nur die oben begrenzten Guardian-Rechte und niemals Custody- oder Upgrade-Rechte. Schlüsselverlust beseitigt die Sicherheitsfunktionen dauerhaft; Kompromittierung erlaubt begrenztes Mint-/Redeem-Griefing, aber keine Entnahme freier Vault-Assets. Dieses Single-Key-Risiko wird sichtbar akzeptiert.

## 5. Vault-Mathematik und Sicherheit

1. Pro Coin i gilt dauerhaft `Q_i = reale mETF-totalSupply + totalDeferredUnits_i`. Jede umlaufende mETF-Base-Unit und jede offene Deferred-Unit dieses Coins besitzt denselben proportionalen Anteil am gemessenen Live-Bestand. Folge-Mints verwenden je Leg `Q_i` plus Virtual Shares und den tatsächlichen Coin-Bestand plus Virtual Asset; der kleinste proportionale Eingang bindet. Überschüsse werden vollständig an den Einzahler zurückgegeben; es gibt keine stillen Donations. Offene Dust-Claims dürfen Mint nach wiederhergestellter Balance-Abfragbarkeit nicht blockieren.
2. Redeems snapshotten vor Burn und Auszahlung den Live-Bestand und `Q_i`. Jedes abfragbare Leg fordert exakt `floor(liveBalanceBefore_i × burnShares / Q_i)` an. Das Leg gilt nur dann als bezahlt, wenn innerhalb des isolierten Calls der vollständige Soll-Debit und ein positiver Empfänger-Credit gemessen werden. Bei Revert, Null-, Teil-, Sender-Surcharge-, Gas- oder Balance-Abfragefehler rollt der Token-Call vollständig zurück; die verbrannten mETF-Units werden 1:1 als Deferred-Units nur für diesen Coin und den festgelegten Claim-Eigentümer gebucht. Die anderen vier Legs laufen unabhängig weiter.
3. Alle Multiplikationen/Divisionen verwenden geprüfte `mulDiv`-Rundungsrichtungen. Ein Mint darf niemals Shares für ein auf null abgerundetes Asset-Leg erhalten.
4. Echte Virtual-Asset-/Virtual-Share-Offsets und ein ausreichend großer Bootstrap verhindern First-Depositor-, Donation- und Dust-Rounding-Angriffe. Virtuelle Werte sind reine Accounting-Größen und keine ERC-20-Supply. Für jedes Leg muss beim Bootstrap `virtualAsset_i / actualBalance_i ≤ 10⁻¹²` und `virtualShares / realSupply ≤ 10⁻¹²` gelten.
5. Einzüge und Auszahlungen werden mit Balance-Deltas gemessen. Fee-on-transfer-, falsche Return-Data-, no-return-, rebase-, pause- und blacklist-Verhalten werden adversarial getestet.
6. Ein Nutzer wählt für jeden Deferred-Claim exakt `0 < units ≤ userDeferredUnits_i`; die Auszahlung ist `floor(liveBalance_i × units / Q_i)`. Der isolierte Call muss einen positiven Betrag und exakt diesen Vault-Debit messen; erst danach werden genau die gewählten Units gelöscht. Revert, Teil-Debit, Null-Credit oder Slippage lassen diese und alle übrigen Units atomar bestehen. Dadurch können permanente Anti-Whale-/Max-Transfer-Limits mit kleineren Unit-Tranchen unterschritten werden. Zusätzliche Floor-Rundung darf nur den verbleibenden Eigentums-Units zugutekommen; Auszahlung plus Doppel-Claim muss technisch unmöglich sein.
7. Es gibt keinen fixen nominalen oder priorisierten Claim-Betrag. Positive und negative Rebases, Donations, Gewinn und Verlust treffen mETF-Halter und Deferred-Units pro Coin proportional, bis Assets den Vault tatsächlich verlassen. `accountedBalance` ist bei nicht abfragbaren Tokens ausschließlich klar markierte Telemetrie und niemals Auszahlungsbasis.
8. Scheitert erst der ETH-Verkauf nach einem erfolgreichen In-kind-Redeem, versucht der Zap das vollständige Coin-Leg zuerst direkt an den Initiator zurückzugeben. Nur ein exakt gemessener Debit **und** gleich hoher Empfänger-Credit gelten als direkte Rückgabe. Scheitert auch das, bucht der Zap anteilige Inventory-Units statt eines nominalen Anspruchs. Bei Live-Bestand `A`, realen Units `U`, Virtual Asset `1` und Virtual Units `10^18` gilt für neu gestrandete Assets `d`: `newUnits = floor(d × (U + 10^18) / (A_before + 1))`; ein Claim über frei gewählte Units `u` zahlt `floor(u × (A_live + 1) / (U + 10^18))`. Claims besitzen ein explizites `minNet`, unterstützen Teilmengen und lassen bei Revert, Teil-Debit, Null-Credit oder Slippage sämtliche Units atomar bestehen. Erzwungene Altbestände, Rebases und Donations können dadurch keinen nominalen First-Claimer-Vorteil erzeugen; die anderen vier Verkaufslegs laufen isoliert weiter.

## 6. Genesis

Die State Machine ist vollständig geschlossen:

| Zustand | Erlaubte Aktion | Übergang |
|---|---|---|
| `Configured` | nur Deployment-Konfiguration; keine Einzahlungen | `open()` durch Deployer, nachdem Codehashes/Routen geprüft sind |
| `Open` | einzahlen und vollständig in ETH zurückziehen | nach 72 Stunden: unter `minRaise` → `Refund`, sonst permissionless `commit()` → `Committed` |
| `Committed` | keine Nutzerabzüge; Tranche-Parameter festschreiben | erste gültige Tranche → `Executing` |
| `Executing` | gedeckelte Basket-Käufe | gesamte Netto-Ausführung erfolgreich → Vault-Bootstrap → `LiquidityPending`; Deadline → `Refund` |
| `LiquidityPending` | vorfinanzierten Founder-Pool seeden und NFT sperren | Seed + Lock verifiziert → Fee-Freigabe → `Finalized`; Deadline → `Recovery` |
| `Finalized` | mETF pro rata claimen | terminal |
| `Refund` | sechs unabhängige Pull-Claims abrufen | terminal |
| `Recovery` | mETF plus reservierte Genesis-Fee pro rata claimen; Founder-Seed zurückholen | terminal |

1. `open()` ist einmalig und startet das 72-Stunden-Fenster erst nach vollständiger Source-/Codehash-/Rollen-/Routenprüfung. Ein gültiges Commit muss spätestens eine Stunde nach Fensterschluss authentifiziert sein; die gemeinsame Ausführungs- und Liquiditätsdeadline endet sieben Tage nach Fensterschluss. `open()` revertiert, wenn `maxRaise < minRaise`, das Kapazitätsreceipt älter als eine Stunde ist oder der LiquiditySeedEscrow nicht mindestens das vollständige gültige Founder-Budget hält.
2. Einzahlungen und Abzüge erfolgen ausschließlich in 500-Wei-Schritten. Dadurch ist `totalCommittedETH` durch 500 teilbar, `reservedFee = totalCommittedETH / 100` exakt und das Netto-Ausführungsbudget immer durch fünf teilbar; es existiert weder Ausführungsdust noch eine versteckte Zusatzgebühr. `minExecutableTranche` wird auf das nächste Vielfache von fünf aufgerundet. `minRaise` ist mindestens 1 ETH und zusätzlich das kleinste 500-Wei-Vielfache, bei dem nach der 1-%-Fee eine maximale 10-%-Tranche mindestens `minExecutableTranche` erreicht, also konservativ `alignUp500(ceil(1000 × alignUp5(minExecutableTranche) / 99))`. Unter `minRaise` erfolgt vollständiger ETH-Refund.
3. `perWalletCap = alignDown500(min(0,5 ETH, 10 % von maxRaise))`. Dies begrenzt nur einzelne Adressen und wird nicht als Sybil-Schutz beworben.
4. Die 1-%-Genesis-Projektgebühr wird exakt einmal berechnet und bis zum erfolgreichen Zustand `Finalized` im Escrow reserviert. Weder Teil-Ausführung noch Vault-Bootstrap allein verdient oder überweist sie. Bei `Refund` oder `Recovery` wird die reservierte Gebühr pro rata an Teilnehmer zurückgegeben. Ein ausschließlich vom festgeschriebenen GenesisEscrow aufrufbarer Basket-Execution-Entry-Point des ZapRouters kauft Coins an den Escrow, mintet noch keine mETF und erhebt keine zweite Zap-Gebühr.
5. Jede Tranche ist durch fünf teilbar, beträgt höchstens 10 % und – außer dem letzten Rest – mindestens 5 % des Netto-Ausführungsbudgets. Auch der letzte Rest muss mindestens die auf fünf ausgerichtete `minExecutableTranche` erreichen; eine Tranche darf keinen kleineren, nicht mehr ausführbaren Rest erzeugen. Zwischen zwei erfolgreichen Tranchen liegen mindestens 12 Minuten; zwischen erster und letzter erfolgreicher Tranche mindestens zwei Stunden. Jedes Leg erhält exakt 20 % der Tranche.
6. Beim permissionless `commit()` berechnet der Contract für jedes Leg eine unveränderliche `referenceRate_i` aus einem gemeinsamen, vor Fensterschluss gepinnten Endzeitpunkt `observedEnd`. Für alle V2-Legs speichert ein einziger fester Fünfer-Loop die jeweils späteste gültige Start-Observation in `[windowEnd − 3600, windowEnd − 2100]` und die späteste gültige End-Observation in `[windowEnd − 300, windowEnd]`; damit liegt jedes tatsächliche Intervall zwischen 30 und 60 Minuten. V3 fragt auch bei verzögertem Commit exakt `[observedEnd − 1800, observedEnd]` über `observe([endSecondsAgo + 1800,endSecondsAgo])` ab. Gibt es kein V2-Leg, ist `observedEnd = windowEnd`. Ein Commit-Zeit-/Spot-Fallback ist verboten. Fehlt für nur ein V2-Leg eine gültige Observation, wechselt Genesis nach Fensterschluss objektiv zu `Refund`. Zusätzlich muss ein neues Kapazitäts- und Founder-Budget-Receipt EIP-712-signiert durch den unveränderlichen Capacity-Signer vorliegen. Signiert werden mindestens Chain-ID, GenesisEscrow-Adresse, Routenhash, Snapshot-Block/-Zeit, Cap, Founder-Notional, Ablaufzeit und Nonce. `commit()` darf permissionless relayed werden, akzeptiert aber nur eine gültige, unbenutzte, höchstens eine Stunde alte Signatur. Der Contract authentifiziert Signatur und statische Felder **vor** jeder live-state Entscheidung. Das Cap darf das beim Öffnen aktive Cap nur senken und muss mindestens `minRaise` betragen. `totalCommittedETH` darf das Cap nicht übersteigen und der LiquiditySeedEscrow muss mindestens das signierte Founder-Budget halten. Eine ungültige fremde Signatur revertiert nur; objektiv fehlende gültige Preis-/Budgetgrundlagen oder ein fehlendes gültiges Commit nach der einstündigen Commit-Deadline führen permissionless zu `Refund`.
7. Für jede Tranche committed der automatisierte Non-Custody-Keeper einen Hash aus Chain-ID, Genesis-Adresse, Routenhash, Tranche-Nonce, bisher ausgeführtem Betrag, Betrag, fünf `minOut`-Werten und Salt. Reveal ist ab Block `commitBlock + 50` und bis ausschließlich `commitBlock + 1200` möglich; ab `+1200` darf jeder den Pending-Commit löschen. Ein Ablauf zählt weder als Tranche noch als Cooldown. Der 12-Minuten-Cooldown zählt nur erfolgreiche Tranchen. Für jedes Leg gilt mit genau einer Rundung `minOut_i ≥ floor(ethLegAmount × referenceRateX18_i × 97 / 10^20)`; die Referenz ratcheted niemals nach unten. Unterschreitet der Markt diese absolute Grenze bis zur Deadline, endet Genesis in `Refund`. Der Keeper-Hot-Key kann ausschließlich committen/ausführen und weder Empfänger, Splits, Routen noch Assets kontrollieren; zehn aufeinanderfolgende Testnet-Tranchen sind ein Launch-Gate.
8. Scheitert ein Leg an seinem Minimum, revertiert nur die gesamte atomare Tranche. Wird die Deadline erreicht, wechselt der Escrow permissionless zu `Refund`; ein Voll-ETH-Refund nach Teilkäufen wird nicht versprochen.
9. `userCommittedETH` ist die endgültige Einzahlung eines Nutzers nach allen Abzügen durch eigene Withdrawals, aber vor Projektgebühr; `totalCommittedETH` ist deren Summe. In `Refund` existieren sechs unabhängige Remaining-Unit-Ledger: getracktes Rest-ETH sowie fünf tatsächliche Live-Tokenbestände. Pro Asset starten die offenen Units bei `totalCommittedETH`; ein Nutzer kann beim Token-Claim frei `0 < units ≤ userCommittedETH − usedUnits[user][asset]` wählen. Auszahlung ist `floor(liveBalance × units / remainingUnits)`; erst ein exakt gemessener Escrow-Debit, positiver Empfänger-Credit und `credit ≥ minNet` verbrennt diese Units. Revert, Teil-Debit, Sender-Surcharge, Null-Credit, unqueryable Balance oder Slippage erhält alle Units atomar. Dadurch teilen offene Units Rebase/Donation/Verlust proportional und permanente Transfer-Caps lassen sich mit Teilclaims unterschreiten. Der Refund-State-Eintritt selbst fragt keinen Tokenbestand ab; ein kaputtes Leg blockiert weder ETH noch die anderen vier Claims. Es gibt keine Teilnehmer-Schleife.
10. Nach vollständiger Ausführung bootstrappt ausschließlich die vorab per CREATE2 festgeschriebene GenesisEscrow-Adresse den Vault einmalig. Die Berechtigung erlischt atomar nach dem ersten erfolgreichen Bootstrap; das Deployment-Receipt belegt die Adressableitung und Reihenfolge.
11. METF verwendet 18 Decimals. Nach Bootstrap beträgt die reale ERC-20-`totalSupply` exakt `1.000.000.000 × 10¹⁸`. Davon gehen exakt 1.000.000 Base Units, also 10⁻¹² mETF, an den unveränderlichen LiquidityLock; der Rest ist `distributableSupply`. Nutzeranspruch ist `floor(distributableSupply × userCommittedETH / totalCommittedETH)`. `processedMETFCommitmentUnits` ersetzt jede Teilnehmer-Schleife: Erst der Claim, der den Zähler exakt auf `totalCommittedETH` bringt, überträgt den gesamten verbleibenden Rundungsdust an den LiquidityLock. Virtual Shares gehören nicht zur ERC-20-Supply. Es gibt keinen unbesicherten Team-Premine.
12. Erst nachdem der LiquiditySeedEscrow den kanonischen Pool erfolgreich geseedet und das Position-NFT im LiquidityLock verifiziert hat, wechselt Genesis **vor** der gemeinsamen Sieben-Tage-Deadline atomar zu `Finalized`, gibt exakt einmal die reservierte 1-%-Fee frei und erlaubt mETF-Claims. Ab der Deadline ist nur noch `Recovery` möglich: Nutzer claimen ihre gedeckten mETF plus ihren wegen der 500-Wei-Granularität exakt berechenbaren Anteil der unverdienten reservierten Fee; der Founder kann ausschließlich sein getrenntes Seed-Kapital zurückholen. Das Projekt gilt dann als nicht gelauncht, der In-kind-Redeem bleibt jedoch verfügbar.
13. Für jedes Leg `i` wird per sequentieller, stateful Fork-Simulation die größte zulässige Netto-Gesamtraise `C_i` bestimmt. Dabei dürfen jede einzelne Tranche und die gesamte simulierte Launch-Nachfrage aus Genesis **plus Founder-LP-Mint** jeweils höchstens 2 % modellierten Price Impact erzeugen; die gesamte 20-%-Leg-Allokation darf höchstens 10 % der routespezifischen, in ETH bewerteten 24-Stunden-TWAL-Kapazität ausmachen. `maxRaise = min_i(C_i) / 0,99`. Snapshot-Block, Routen, Quote-Formel und Founder-LP-Notional stehen im Receipt; es verfällt nach einer Stunde und wird vor `commit()` zwingend neu erzeugt.
14. Anspruchs-, Cap- und Fee-Rechnungen verwenden ausschließlich die getrackten Einzahlungen und Rest-ETH-Ledger, niemals `address(this).balance`. Erzwungenes ETH verändert weder Raise, Fee, Receipt, Refund noch Recovery und besitzt keinen Sweep-Pfad.

## 7. Start-Liquidität

1. Vault-Backing und Pool-ETH werden nie doppelt gezählt. Das mETF im Pool ist durch den Vault gedeckt; die native ETH-Seite ist separates Launch-Kapital.
2. Vor `open()` zahlt der Founder das vollständige Budget ausschließlich in den LiquiditySeedEscrow ein. Nach Vault-Bootstrap führt dessen permissionless `seedAndLockAndFinalize()` in **einer atomaren Transaktion** aus: festgeschriebenen ETH-Anteil projektgebührenfrei in einen zusätzlichen proportionalen Korb minten, gedeckte mETF mit festgeschriebenem restlichem ETH als Position bereitstellen, PositionManager-NFT an LiquidityLock übertragen, Lock-Eigentum prüfen und Genesis auf `Finalized` schalten. Jeder Fehler revertiert die gesamte Transaktion, sodass Founder-Seedkapital im Escrow recovery-fähig bleibt. Die Gebührenbefreiung gilt nur für diesen unwiderruflich gelockten Seed und erzeugt keinen liquiden Founder-Vorteil. Der Escrow kann nie Nutzerassets empfangen oder Ziele ändern.
3. Der Initialpreis basiert auf einem blockgepinnten indikativen NAV mit veröffentlichten Preisquellen; zusätzlich werden ausführbare Basket-/Liquidationsquotes für die Referenzgrößen veröffentlicht. Der Initialpreis ist keine Ausführungsgarantie.
4. Gelockt wird das konkrete Uniswap-v4-PositionManager-NFT einer Full-Range-Startposition. Es wird unwiderruflich an einen nicht-upgradebaren LiquidityLock ohne Entnahme-, Collect-, Approval- oder beliebige Call-Funktion übertragen. Es gibt keinen LP-Rug-Key; Gebühren dieser Startposition bleiben dauerhaft unabrufbar. Versehentlich an den Lock gesendete Assets sind ebenfalls unrettbar.
5. Das Liquiditätsgate simuliert Käufe und Verkäufe von 0,01, 0,025 und 0,05 ETH sowie per Binärsuche die größte empfohlene Launch-Order. Jede veröffentlichte Größe muss außerhalb der ausgewiesenen 1-%-Projekt- und 0,30-%-LP-Gebühr höchstens 2 % Price Impact haben. Der Launch erfordert mindestens 0,05 ETH als größte empfohlene Order.
6. Das Founder-Budget wird aus der gesamten simulierten Kurve mit 25 % Sicherheitsmarge berechnet und getrennt ausgewiesen als zusätzlicher proportionaler Fünf-Coin-Korb, LP-ETH und Gasreserve. Snapshot und Budget verfallen nach einer Stunde und werden unmittelbar vor `open`, vor `commit` und vor der Founder-Mainnet-Signatur neu berechnet.
7. Das Receipt weist Genesis-Supply, zusätzlichen gedeckten LP-Mint, endgültige Launch-Supply, im Lock gehaltene mETF und jeden liquiden Founder-mETF-Bestand getrennt aus. Liquide unbesicherte Founder-mETF sind unmöglich.
8. In `Refund` oder `Recovery` kann nur der festgeschriebene Founder sein ungenutztes Seed-Kapital zurückholen. In `Finalized` besitzt niemand einen Rückholpfad. Der LiquidityLock verhindert LP-Rugging, garantiert aber weder Tiefe, Preis noch die dauerhafte Verfügbarkeit beider Poolseiten. Reicht das Founder-Kapital für das Gate nicht, bleibt Mainnet blockiert.

## 8. Nutzeroberfläche und Offenlegung

Die Oberfläche besitzt drei klar getrennte Aktionen: **mETF kaufen** (Pool oder Mint), **mETF gegen ETH verkaufen** (Pool oder Zap-Out) und **fünf Coins direkt entnehmen** (In-kind-Notausgang). Vor jeder Transaktion zeigt die Website:

- gewählte Route und deren Ausfallverhalten,
- erwarteten Output und den contractseitig gesetzten Mindestoutput beziehungsweise Maximalinput; der Quote selbst ist bis zur Ausführung nicht garantiert,
- aktuelle Coin-Mengen pro mETF,
- Startgewicht und aktuell driftendes Wertgewicht jedes Coins,
- indikativen Bewertungs-NAV mit Quelle, Block und Zeitstempel,
- mETF/ETH-Marktpreis und Premium/Discount,
- geschätzten ausführbaren ETH-Exit für die konkrete Größe,
- Projekt-, LP-, Underlying-, Price-Impact- und Gas-Kosten,
- Pausen, Quarantänen und offene Deferred Claims.

Die Genesis-Ansicht zeigt ohne Umdeutung `Configured`, `Open`, `Committed`, `Executing`, `LiquidityPending`, `Finalized`, `Refund` oder `Recovery`, verbleibende Zeit, ausgeführte Tranchen und den konkreten ETH-/Coin-/mETF-Anspruch des verbundenen Nutzers. Falsche Chain, getrennte Wallet, RPC-Ausfall und stale Daten erhalten eigene blockierende Zustände.

Die angezeigten Werte sind eindeutig definiert:

- **On-chain-Korbanspruch:** fünf exakte freie Vault-Mengen pro mETF.
- **Indikativer NAV:** Summe aus Korbanspruch × blockgepinnter Bewertungspreis; kein garantierter Exitwert.
- **Ausführbarer ETH-Exit:** aktueller Größenquote nach Underlying-Fees und Price Impact, vor beziehungsweise nach Projektgebühr klar markiert.
- **Poolmarktpreis:** tatsächlicher Quote des kanonischen Pools für dieselbe Referenzgröße.
- **Premium/Discount:** `Poolmarktpreis / indikativer NAV − 1`.
- **Quote-Gültigkeit:** höchstens 15 Sekunden und 200 Chain-Blöcke, je nachdem was zuerst eintritt; danach muss neu quotiert werden. Fehlende oder stale Preise deaktivieren die Transaktion statt Fallback-Zahlen als live auszugeben.

Verbotene Aussagen sind insbesondere „garantierter Preisboden“, „jederzeit ohne Abschlag“, „immer 20 %“, „jede Transaktion zahlt uns 1 %“, „auditiert“ und jede Behauptung vollständig ausgeschlossener Smart-Contract-Risiken. `UNAUDITED` bleibt dauerhaft im Header und erscheint erneut in der Pre-Transaction-Bestätigung. Sichtbar sind acht Projektverträge, fünf Basket-Tokenadressen, der kanonische Pool-Key, Source-Verification-Links und das vollständige Risiko-/Gebührenmodell.

Die permanente Risikoanzeige erklärt zusätzlich:

- In-kind-Redeem garantiert Mengenansprüche, keinen ETH-Wert. Frühe Verkäufer können bessere Underlying-Ausführung erhalten; spätere Exits treffen bereits bewegte Pools.
- Arbitrage-Redemptions können indikativen NAV und Poolpreis reflexiv drücken.
- Ein nicht transferierbarer Constituent kann einen Deferred Claim erzeugen; ein nicht handelbarer Constituent kann den ETH-Zap blockieren.
- Ein 10×-Gewinner kann den ursprünglich gleichgewichteten Korb dominieren, weil Phase 0 nicht rebalanced.
- Single-Key-Guardian, fehlender externer Audit und fremde Token-/Sequencer-/RPC-Risiken bleiben bestehen.
- Die Projektgebühr ist Dev-Umsatz und keine Holder-Akkretion.

## 9. Open Source und reproduzierbare Auslieferung

1. Der Release verwendet die MIT-Lizenz. Alle produktiven Contracts, Tests, Deployment-Skripte, Scanner-Regeln, Website-Dateien und Deployment-Receipts werden öffentlich versioniert.
2. Foundry-Abhängigkeiten werden als commit-gepinnte Git-Submodule plus maschinenlesbares Lock-Manifest eingecheckt und in einem Clean Clone reproduzierbar.
3. Ein einziger Befehl `./scripts/verify-release.sh` führt Format, Build, Unit/Fuzz/Invariant, Fork-Gates, Scanner-Checks, Website-Checks und Manifest-Validierung aus. Derselbe Befehl läuft in öffentlicher CI.
4. Jeder Kandidat erhält einen signierten Release-Tag `v1.0.0-rc.N`. Evidence liegt unter `release/evidence/<chainId>/<gitCommit>/`; ein maschinenlesbares Manifest enthält Toolversionen, Dependency-Commits und Hashes aller Evidence-Dateien.
5. Deployment-Receipts enthalten Chain-ID, Git-Commit, Compiler/EVM-Einstellungen, Constructor-Argumente, Contract-Codehashes, Tx-Hashes, Deployer/Keeper/Guardian/Fee-Empfänger, Pool-Key und Source-Verification-Links.
6. Der Scanner darf Phase 0 nie automatisch rotieren. Er kann nur Warnungen auslösen und über eine explizite begrenzte Guardian-Transaktion sämtliche neuen Mints pausieren; er besitzt selbst keinen Schlüssel.
7. Website und Dokumentation werden vollständig an die tatsächlich deployte Semantik angepasst; alte Majors-, Rotation-, 100-%-Backing- und Always-Redeem-Copy wird entfernt.

Die freigegebene reproduzierbare Basis wird durch `dependencies.lock.json` definiert. Das Manifest enthält genau `forge-std`, `openzeppelin-contracts`, `solady`, `v4-core`, `v4-periphery`, `solmate` und `uniswap-hooks` mit Repository-URL, 40-stelligem Commit und lokalem Pfad. `scripts/validate_dependencies.py` verwirft fehlende oder zusätzliche Submodule unter `contracts/lib`, abweichende Gitlinks/Checkouts, Dirty Trees, Branch-Revisionen und eine fehlende MIT-Lizenz. Der Contract-Build verwendet Foundry/cast 1.7.1 (`4072e48705af9d93e3c0f6e29e93b5e9a40caed8`), Solidity 0.8.26 und EVM Cancun; die öffentliche CI pinnt Python 3.13.12, Node.js 24.18.0 und npm 11.16.0. Der Validator ist zusätzlich unter Python 3.9.6 lauffähig. Nach dem rekursiven Submodule-Checkout und Toolchain-Setup ruft die CI ausschließlich `./scripts/verify-release.sh` auf.

## 10. Founder-Handoff: dauerhafte Akzeptanz plus kurze Phasenpläne

Vor Mainnet wird zuerst ein maschinenlesbares, vom Founder signiertes **dauerhaftes Release- und
Risiko-Manifest** erzeugt. Es enthält keine live Capacity, keine Nonce, keinen Kapitalbetrag und keine
Launch-Zeit: Diese Werte würden vor D01 einen noch nicht existierenden Post-Deployment-Beleg verlangen
und während des 72-Stunden-Fensters ablaufen. Das dauerhafte Manifest ist deshalb niemals allein ein
Mainnet-Go. Jede operative Phase benötigt zusätzlich eine neue, höchstens eine Stunde gültige
Founder-Autorisierung für einen vollständig content-adressierten Transaktionsplan.

Das dauerhafte Manifest enthält:

| Eingabe | Regel |
|---|---|
| Deployer | Hardware-Wallet; verliert nach Finalisierung sämtliche Setup-Rechte |
| Opener | Hardware-Wallet; darf ausschließlich den bereits vollständig gebundenen OPEN-Call senden |
| Genesis-Keeper | separater Hot-Key; darf nur Tranche-Hashes committen und gedeckelte Tranchen auslösen; besitzt keine Custody |
| Capacity-Signer | unveränderliche Hardware-Wallet; signiert ausschließlich öffentliche EIP-712-Capacity-Receipts und kann keine Assets bewegen |
| Guardian | einzelne Hardware-Wallet ohne Custody; Single-Key-Risiko ausdrücklich akzeptiert |
| Fee-Empfänger | vom Guardian getrennte öffentliche Adresse; unveränderlich |
| Fee-Begünstigter | vom Founder benannte natürliche oder juristische Person; bindet ausdrücklich exakt denselben `feeRecipient` wie Deployment-Receipt und öffentliche Gebühren-/Steuerdokumentation |
| Founder | signiert dauerhafte Risikoakzeptanz und jeden kurzen Phasenplan selbst; bewegt nur sein getrenntes Seed-Kapital |
| GitHub/Release | kanonisch `https://github.com/thememeetf/meme-etf`, MIT, annotierter kryptografisch signierter Tag direkt auf getestetem Source-Commit A |
| Evidence-Archiv | separater Nachfolge-Commit B; zwischen A und B dürfen ausschließlich content-adressierte Dateien unter `release/evidence/<chainId>/<A>/` geändert werden |
| Deployment-Intent | SHA-256 des deterministischen Mainnet-Dry-Run-Receipts; bindet Deployer plus die sechs Runtime-Rollen und damit alle sieben Rollen. Post-D24-Pläne binden zusätzlich das davon verschiedene Live-Deployment-Receipt aus Admission/Capacity. |
| Domain/Hosting | öffentliches Produktionsziel und DNS-Verantwortlicher |
| Monitoring | Alarmkanal, Founder als verantwortliche Person, Reaktionsziel 15 Minuten |
| Distribution | vom Founder festgelegte Zielregionen und öffentliche Disclaimer |
| Risikoakzeptanz | signierte Akzeptanz von `UNAUDITED`, keinem Multisig, Single-Key, Gebühren, Rest-Risiken und der Pflicht zu separaten frischen Phasenfreigaben |

Die Phasen sind exakt `DEPLOYMENT`, `OPEN`, `COMMIT`, `TRANCHE_01` bis `TRANCHE_10` und `SEED`.
`DEPLOYMENT` bindet ein frisches Predeploy-Reserve-Request/-Receipt und benötigt bewusst keine live
Post-Deployment-Capacity. Nach D24 verwenden `OPEN`, das 72 Stunden später neu autorisierte `COMMIT`,
jede der zehn einzeln autorisierten Tranchen und `SEED` jeweils frische Admission-/Capacity-Receipts.
Jeder Phasenplan bindet kanonische Reihenfolge, Chain-ID, Signer, Nonce, Ziel, Wert, Calldata-SHA-256,
Evidence-Hashes und einen Digest des vollständigen Plans. Zusätzlich muss jede Transaktionszeile exakt
der unabhängig über Predeploy-/Capacity-Evidence gebundenen 24+26-Gas-/Lifecycle-Planzeile entsprechen;
`RUNTIME_HIGH_ENTROPY_UNKNOWN_*` ist für eine Mainnet-Autorisierung nicht ausreichend. Die COMMIT-Phase
enthält deshalb vor L03 auch die beiden V2-Checkpoint-Zeilen L03S und L03E. Eine Änderung an nur einem
Feld verwirft die Founder-Signatur oder scheitert bereits am kanonischen Planvergleich.

Private Keys, Seed Phrases und Passwörter sind niemals Teil des Manifests oder der Repo-Artefakte.

## 11. Verifikation und Launch-Gate

Vor dem Founder-Go müssen alle folgenden Gates grün sein:

1. `forge fmt --check`, Static Analysis, Clean-Clone-Build und alle Unit-Tests sind grün. Sicherheitsrelevante Fuzz-Tests laufen mit mindestens 10.000 Cases.
2. Invariants laufen mit mindestens 500 Runs und Tiefe 128. Ghost-Counter belegen in jedem erfolgreichen Gesamtlauf mindestens einen Bootstrap, Mint, Redeem, Deferred Claim, Claim-Auszahlung, Projektgebühreneinzug und Fee-Flush; `totalSupply > 0`. Ein Run ohne diese Aktionen gilt als vakant und schlägt fehl.
3. Fünf reale, blockgepinnte Mainnet-Fork-Roundtrips belegen Kauf und Verkauf jedes Basket-Coins. Separate lokale adversariale Suiten testen Fee-on-transfer, malformed/no return, Rebase, Blacklist, Donation, Pool-Ausfall und bösartige Callback-Semantik.
4. Belegte Tests decken Bootstrap, CREATE2-Berechtigung, sämtliche Genesis-Zustände, Abbruch nach Teil-Ausführung, Rundung, Claims, Gebühren ohne Doppelbelastung, monotone Fee-Reduktion, Route-Finalisierung und PositionManager-NFT-Lock ab.
5. Ein frisches vollständiges Testnet-Deployment umfasst Token, Vault, Router, Hook, FeeCollector, GenesisEscrow, LiquiditySeedEscrow und LiquidityLock sowie kontrollierte v2/v3-Mock-Routen. Alle Sources sind verifiziert und eine vollständige Test-Genesis, ein Pool-Seed und LP-Lock wurden ausgeführt.
6. Browser-QA umfasst Desktop 1440 px, Mobile 390 px, falsche Chain, Wallet getrennt/verbunden, stale/fehlende Quotes, alle drei Nutzeraktionen, sämtliche Genesis-Zustände, Pause, Quarantäne, Teil-Claim und Refund. Es gibt keine unerwarteten Console-Fehler.
7. Scanner und Watchdog verwenden feste Snapshot-Blöcke, deduplizierte/auflösbare Alerts und einen einminütigen Heartbeat; nach drei verpassten Heartbeats wird alarmiert. Für jeden Basket-Coin existiert ein reproduzierbares Admission-Receipt.
8. Ein interner Mehrfach-Security-Review dokumentiert alle Rest-Risiken; keine **bekannte ungelöste** kritische oder hohe Finding bleibt. Es wird kein externer Audit behauptet oder vorausgesetzt; dies ist die ausdrückliche Founder-Entscheidung.
9. Das Mainnet-Runbook listet für jede Transaktion Command, erwarteten Output, Evidence-Datei, Verantwortlichen, Signaturart und Abbruchkriterium. Der dauerhafte Founder-Handoff bindet Source A, Evidence B, Tag, Repository, Risiken und Rollen. Operative Mainnet-Freigaben erfolgen ausschließlich über getrennte kurze Pläne in der Reihenfolge: `DEPLOYMENT` D01–D24 → **alle Sources verifizieren** → `OPEN` L01/L02 → ein frisches, das 72h-Fensterende überlappendes `COMMIT` L03S/L03E/L03 → zehn frische `TRANCHE_xx`-Pläne → frisches `SEED` L04 → alle Source-/Codehash-/Rollen-/Balance-Prüfungen wiederholen.
10. Alle marktständischen Fork-/Quote-/Budget-Gates werden unmittelbar vor der jeweiligen Phasen-Autorisierung live wiederholt und verfallen bei abweichendem Snapshot oder nach einer Stunde. Das dauerhafte Release-/Risiko-Manifest verfällt nicht, autorisiert aber selbst keine Transaktion.
11. Kein Mainnet-Broadcast, kein echtes Geld und keine irreversible externe Aktion durch Codex. Der Founder prüft das finale Evidence-Paket, gibt separat Go und signiert selbst.

## 12. Nicht Teil von Phase 0

- wöchentliche oder automatische Rotation,
- NAV-abhängige Gebühren oder Buybacks,
- Proxies oder Upgrades,
- beliebige Admin-Calls,
- Transfer-Tax auf normale mETF-Transfers,
- Partnerschaften, Market Maker oder Multisig,
- Versprechen einer regulatorischen Einordnung,
- automatische Verwendung der Dev-Gebühren für Vault oder LP.

## 13. Definition von „launch-ready“

„Launch-ready“ bedeutet ausschließlich: technisch und evidenzseitig bereit für eine separate Founder-Risikoentscheidung. Es bedeutet ausdrücklich nicht „sicher“, „auditiert“ oder „regulatorisch freigegeben“. Dieser Zustand ist erst erreicht, wenn ein Dritter aus einem Clean Clone alle Artefakte bauen und prüfen kann, das komplette Produkt auf Testnet nachspielen kann, keine bekannte ungelöste kritische oder hohe technische Finding verbleibt, sämtliche öffentliche Aussagen der deployten Semantik entsprechen und nur noch die im Founder Input Manifest genannten Werte sowie die finalen Mainnet-Signaturen fehlen.
