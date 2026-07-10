# Mainnet-Signing-Runbook — mETF Phase 0

> **STOP-DOKUMENT:** Dieses Runbook prüft und simuliert. Es signiert oder sendet nichts.
> Jede Mainnet-Signatur bleibt eine neue Entscheidung der auf der Hardware-Wallet angezeigten Rolle.
> Private Keys, Seed Phrases und Passwörter gehören nie in Shell, Repo, CI oder Chat.

## 0. Zwei getrennte Freigaben statt eines ablaufenden Gesamtmanifests

Es gibt bewusst zwei Ebenen:

1. `founder-input.json` ist die **dauerhafte Release- und Risikoakzeptanz**. Sie bindet Source-Commit A,
   Evidence-Archive-Commit B, den signierten annotierten Release-Tag, das kanonische Repository,
   den content-adressierten Deployment-Intent, alle sieben Rollen, Fee-Begünstigten und Risiken.
   Sie enthält weder Capacity noch Kapitalbetrag, Nonce oder Launch-Zeit und verfällt deshalb nicht
   während des 72-Stunden-Fensters.
2. Für jede operative Phase gibt es einen **neuen, maximal eine Stunde gültigen Phasenplan**. Erst
   dieser autorisiert konkrete Transaktionen. Er bindet exakte Reihenfolge, Chain, Signer, Nonce,
   Ziel, Wert, Calldata plus Calldata-SHA-256, sämtliche Evidence-Hashes und den vollständigen
   Plan-Digest.

Die dauerhafte Akzeptanz ist niemals allein ein Mainnet-Go. Ohne frischen gültigen Phasenplan wird
keine Wallet-Signatur vorbereitet.

## 1. Verbindliche Release-Eingaben

```bash
export RPC='https://rpc.mainnet.chain.robinhood.com'
export SOURCE_COMMIT='<40-hex getesteter Source-Commit A>'
export ARCHIVE_COMMIT='<40-hex Evidence-only-Commit B>'
export RELEASE_PACKAGE='<absoluter externer Pfad zum unveränderten Release-Gate-Paket>'
export RELEASE="$RELEASE_PACKAGE/manifest.json"
export EVIDENCE_ROOT='<absoluter externer Pfad zum aktuellen Phase-Paket>'
export DEPLOYMENT_INTENT="$EVIDENCE_ROOT/deployment-intent.json"
export DEPLOYMENT="$DEPLOYMENT_INTENT" # ab D24: Pfad zum separaten live Deployment-Receipt
export FOUNDER_INPUT="$EVIDENCE_ROOT/founder-input.json"
export PHASE_PLAN='<Pfad zum aktuell freigegebenen Phasenplan>'
```

Der Validator akzeptiert nur `https://github.com/thememeetf/meme-etf`. Der annotierte SSH-signierte
Tag `v1.0.0-rc.N` muss direkt auf Source A zeigen. Das dauerhafte Manifest bindet den erlaubten
SSH-Public-Key, dessen `SHA256:`-Fingerprint und den exakten Principal. Der Validator erzeugt daraus
eine eigene temporäre `allowed_signers`-Datei; lokale Git-Vertrauenseinstellungen reichen nicht. Er
fetcht außerdem `refs/heads/main` und den Tag neu aus dem kanonischen öffentlichen Remote und
vergleicht Commit-, Tag-Object- und Dereferenzierungs-ID.

B muss ein Nachfahre von A sein; zwischen A und B dürfen sich ausschließlich Dateien unter
`release/evidence/<chainId>/<SOURCE_COMMIT>/` ändern. Historische Evidence, die schon in A lag,
behält ihre ursprüngliche `testedCommit`-/`archiveCommit`-Provenance. Nur die neue A→B-Differenz
muss A/B binden. Die aktuellen Release-Logs einschließlich der 52 Browserfälle müssen bytegleich in
dieser Differenz liegen. Dafür auf dem noch sauberen A-Checkout:

```bash
python3 scripts/archive_release_evidence.py \
  --manifest "$RELEASE" \
  --logs-root "$RELEASE_PACKAGE" \
  --chain-id 4663
```

Danach ausschließlich diese neuen Evidence-Dateien prüfen und als B committen. Anschließend wird mit
demselben unveränderten Log-Paket ein neues externes Manifest gegen den sauberen B-Checkout erzeugt.
Optional darf ein leerer, tree-identischer Commit C der veröffentlichte `main`-Ref sein; Code-,
Konfigurations- oder Dokumentänderungen nach A bleiben verboten. Founder- und Phasenpläne bleiben
außerhalb des Git-Worktrees, damit die vollständige Release-Manifestprüfung einen sauberen Checkout
prüfen kann und kein Hash-Zirkel entsteht.

Vor dem ersten Phasenplan:

```bash
python3 scripts/validate_founder_input.py \
  --manifest "$FOUNDER_INPUT" \
  --deployment-receipt "$DEPLOYMENT_INTENT" \
  --release-manifest "$RELEASE"
```

Der Digest dieser dauerhaften Signatur ist
`SHA-256("mETF Phase-0 Durable Founder Release Acceptance v2" || 0x00 || canonical-json)`;
`canonical-json` ist das gesamte Manifest ohne `riskAcceptance.digest` und
`riskAcceptance.signature`.

## 2. Inhalt und Signatur eines Phasenplans

Jeder Plan folgt `config/founder-phase-plan.schema.json`. Seine zwei Digest-Stufen sind:

- `planDigest = SHA-256("mETF Phase-0 Mainnet Phase Plan v1" || 0x00 || canonical-plan)`;
  `canonical-plan` lässt nur `planDigest` und den gesamten Block `authorization` weg.
- `authorization.digest = SHA-256("mETF Phase-0 Founder Phase Authorization v1" || 0x00 ||
  canonical-authorization)`; diese zweite Payload bindet Plan-Digest, Phase, Instanz, Ablauf,
  Founder, Signaturtyp und Signaturzeit.

Alle Evidence-Dateien sind nicht symlinked und müssen ihren gebundenen SHA-256 exakt treffen. Die
Pfade sind relativ zu `$EVIDENCE_ROOT`, einem externen,
content-adressierten Phase-Paket; sie liegen bewusst nicht im sauberen Source-Checkout. Der Plan
bindet den dauerhaften Intent-Receipt-Hash und, nach D24, zusätzlich
den davon verschiedenen Live-Deployment-Receipt-Hash. Jede Transaktion wiederholt die beiden
Evidence-Hashes in derselben kanonischen Reihenfolge. Zusätzlich muss jede Zeile bei Signer, Nonce,
Ziel, Wert und Calldata-SHA-256 exakt der unabhängig gebundenen 24+26-Gas-/Lifecycle-Planzeile
entsprechen. Ein bloß vom Generator geschriebener und vom Founder signierter Fremd-Call reicht nicht.
`RUNTIME_HIGH_ENTROPY_UNKNOWN_*` im Gas-Beleg bedeutet nur „Budget mit gleich langer Test-Calldata",
nicht „unprüfbar“. Der zusätzliche `phaseRuntime`-Beleg muss die echte Calldata liefern:

- `open`/`commit`: ABI wird zurückdekodiert, alle zehn `CapacityReceiptData`-Felder müssen dem
  frischen Receipt entsprechen und die eingebettete 65-Byte-Signatur muss den unveränderlichen
  `capacitySigner` über den EIP-712-Digest recovern;
- Tranche: `routeHash`, `trancheNonce`, `totalExecutedETH`, Betrag, fünf `minOut`, Salt und Commitment
  werden gegen den blockgepinnten Live-State neu berechnet; ein exakter
  `ZapRouter.executeGenesisBasket`-`eth_call` für diesen Block muss alle fünf Minima erfüllen;
- L01, L04 und Checkpoints: Ziel/Calldata bleiben an den festen Gasplan gebunden, während Signer und
  Nonce aus dem frischen Block stammen.

Der Founder signiert erst den so geprüften fertigen Plan.

### Produktiver Generator (keine Keys, keine Signatur, kein Broadcast)

`prepare` erzeugt `phase-runtime.json` und einen Signing-Request. Für OPEN/COMMIT liegt die bereits
auf der Capacity-Hardware-Wallet erzeugte **öffentliche** Signatur als Datei vor. Beispiel OPEN:

```bash
python3 scripts/generate_founder_phase.py prepare \
  --evidence-root "$EVIDENCE_ROOT" \
  --phase OPEN --phase-instance OPEN \
  --founder-input "$FOUNDER_INPUT" \
  --deployment-intent-receipt "$DEPLOYMENT_INTENT" \
  --deployment-receipt "$DEPLOYMENT" \
  --first-evidence "$EVIDENCE_ROOT/admission.json" \
  --second-evidence "$EVIDENCE_ROOT/capacity.json" \
  --capacity-signature-file "$EVIDENCE_ROOT/capacity-signature.txt" \
  --signed-at '<UTC>' --not-before '<UTC>' --expires-at '<UTC>' \
  --runtime-output "$EVIDENCE_ROOT/phase-runtime.json" \
  --request-output "$EVIDENCE_ROOT/phase-signing-request.json"
```

Die ausgegebene `authorizationDigest` wird auf der Founder-Hardware-Wallet mit EIP-191 signiert. Nur
die öffentliche Signatur kommt in eine Datei. `finalize` setzt sie ein und ruft den vollständigen
Founder-, Release-, Runtime- und Phasenvalidator auf:

```bash
python3 scripts/generate_founder_phase.py finalize \
  --evidence-root "$EVIDENCE_ROOT" \
  --request "$EVIDENCE_ROOT/phase-signing-request.json" \
  --signature-file "$EVIDENCE_ROOT/founder-phase-signature.txt" \
  --founder-input "$FOUNDER_INPUT" \
  --deployment-intent-receipt "$DEPLOYMENT_INTENT" \
  --deployment-receipt "$DEPLOYMENT" \
  --release-manifest "$RELEASE" \
  --output "$PHASE_PLAN"
```

Die übrigen Varianten verwenden denselben Befehl: DEPLOYMENT erhält Predeploy-Request/-Receipt als
erste/zweite Evidence; COMMIT erhält Admission/Capacity, Capacity-Signatur und `--relayer`; eine
normale TRANCHE erhält Admission/Capacity und leitet Betrag, fünf Minima, zufälligen Salt und
Commitment selbst aus dem gepinnten State/Quote ab; SEED erhält Admission/Capacity und `--relayer`.
`--phase` und `--phase-instance` müssen die im folgenden Ablauf genannten exakten Werte tragen.

```bash
validate_phase () {
  python3 scripts/validate_founder_phase.py \
    --plan "$PHASE_PLAN" \
    --founder-input "$FOUNDER_INPUT" \
    --deployment-intent-receipt "$DEPLOYMENT_INTENT" \
    --deployment-receipt "$DEPLOYMENT" \
    --release-manifest "$RELEASE" \
    --evidence-root "$EVIDENCE_ROOT"
}

show_tx () {
  jq -e --arg id "$1" '.transactions[] | select(.id == $id)' "$PHASE_PLAN"
}

preflight_tx () {
  validate_phase || return 1
  row="$(show_tx "$1")" || return 1
  expected_chain="$(printf '%s' "$row" | jq -r '.chainId')" || return 1
  signer="$(printf '%s' "$row" | jq -r '.signer')" || return 1
  expected_nonce="$(printf '%s' "$row" | jq -r '.nonce')" || return 1
  test "$expected_chain" = 4663 || return 1
  test "$(cast chain-id --rpc-url "$RPC")" = 4663 || return 1
  test "$(cast nonce "$signer" pending --rpc-url "$RPC")" = "$expected_nonce" || return 1
  value_wei="$(printf '%s' "$row" | jq -r '.valueWei')" || return 1
  value_hex="$(cast to-hex "$value_wei")" || return 1
  request="$(printf '%s' "$row" | jq -c --arg value "$value_hex" '
    {from:.signer,value:$value,data:.data}
    + (if .to == null then {} else {to:.to} end)')" || return 1
  cast rpc eth_estimateGas "$request" --rpc-url "$RPC" >/dev/null || return 1
  cast rpc eth_call "$request" latest --rpc-url "$RPC" >/dev/null || return 1
  printf 'READY_FOR_HARDWARE_REVIEW: %s\n' "$1"
}
```

Nach `READY_FOR_HARDWARE_REVIEW` endet die Automatisierung. Die zuständige Rolle vergleicht Chain,
Signer, Nonce, Ziel, Wert und Data auf der Hardware-Wallet. Erst danach entscheidet sie selbst über
die Signatur. Receipt, Blockhash, Logs und neue State-/Runtime-Prüfung werden vor der nächsten Zeile
archiviert.

### Resume nach jedem bestätigten Prefix

Wenn ein Phasenplan nach einem bestätigten Prefix unterbrochen wird oder abläuft, wird statt einer
Verlängerung ein neues blockgepinntes `phaseRuntime` erzeugt. `--completed-tx <0x...>` darf mehrfach
in kanonischer Reihenfolge gesetzt werden. Der neue Plan enthält nur den noch nicht ausgeführten
Suffix; jeder Prefix-Eintrag wird über
`eth_getTransactionByHash` plus Receipt, Status, Blockhash, Signer, Nonce, Ziel, Wert und Calldata neu
geprüft. Ein alter oder abgelaufener Plan wird nie verlängert.

Besonders bei Tranchen: Wenn `TxxC` bestätigt wurde, wird für einen Resume zusätzlich
`--resume-runtime <vorheriger phase-runtime.json>` angegeben, damit Betrag, fünf Minima und Salt
unverändert zum on-chain Commitment bleiben. Liegt der Reveal noch zwischen Block +50 und +1199,
autorisiert der neue Plan ausschließlich `TxxE`. Ist das Commitment bereits abgelaufen, wird zuerst
ein eigener frischer `--execution-mode EXPIRE_COMMITMENT`-Plan für `TxxX = expireTranche()` erzeugt.
Nach dessen Receipt beginnt dieselbe `TRANCHE_xx` mit einem neuen Salt und dem nun erhöhten
`trancheNonce` von vorn. Diese Recovery-Transaktion ist ein Ausnahmefall; Gas und Relayer-Funding
werden vor ihrer separaten Founder-Freigabe erneut geprüft.

Abbruch bei: fehlender/abweichender Datei, rotem Gate, abgelaufenem Plan, falschem Snapshot oder
Blockhash, Source-/Codehash-/Route-/Rollen-/Fee-Empfänger-Mismatch, falscher Nonce, unerwartetem Wert,
Simulation-Revert, unzureichendem Seed/Gas, RPC-/Sequencer-Störung oder unbekannter Wallet-Anzeige.

## 3. Phase DEPLOYMENT — D01 bis D24

Diese Phase verwendet ausschließlich ein frisch rekonstruiertes Paar aus
`predeployReserveRequest` und `predeployReserve`. Sie verlangt ausdrücklich **kein** live
Post-Deployment-Admission-/Capacity-Receipt: Vor D01 existiert der Graph noch nicht. Beide
Predeploy-Dateien müssen denselben Deployment-Intent, Source A, alle Rollen und ein exaktes
Ein-Stunden-Fenster binden.
Für `DEPLOYMENT` sind `$DEPLOYMENT_INTENT` und `$DEPLOYMENT` exakt dieselbe Datei. Die 24 Planzeilen
müssen bytegenau den `EXACT`-Zeilen 1–24 des darin gebundenen Founder-Gas-Evidence entsprechen.

Signer aller D-Zeilen ist `roles.deployer`; die Nonces laufen lückenlos. Wert ist immer 0. D01 ist
der einzige Contract-Creation-Request ohne `to`.

| ID | Aktion | Erwartung / spezifischer Abbruch |
|---|---|---|
| D01 | DeploymentFactory per EOA-CREATE | Factory, Initcode und Startnonce exakt |
| D02–D04 | drei Validation-Libraries per CREATE2 | Salt, Adresse und Runtime-Codehash exakt |
| D05 | GenesisEscrow | Rollen, Caps, Links und Runtime exakt |
| D06 | LiquiditySeedEscrow; erzeugt Lock | Founder, PositionManager und Lock exakt |
| D07 | METF | Name, Symbol und vorhergesagter Vault exakt |
| D08 | BasketVault | fünf Token in Reihenfolge, Guardian und Commitment exakt |
| D09 | FeeCollector | unveränderlicher `feeRecipient` exakt |
| D10 | ZapRouter | Infrastruktur- und Codehash-Domain exakt |
| D11 | FeeHook | Flags, PoolManager, mETF, Collector und Guardian exakt |
| D12–D16 | fünf Zap-Routen | jede Route exakt wie der gebundene Admission-Kandidat |
| D17 | Seed-Konfiguration | Graph, Korb-ETH, LP-ETH und RouteHash exakt |
| D18 | Genesis konfigurieren | kompletter Graph und SeedHash exakt |
| D19 | Vault konfigurieren | reziproke Bindungen; Setup-Recht gelöscht |
| D20 | SeedEscrow konfigurieren | kompletter Laufzeitgraph; Setup-Recht gelöscht |
| D21–D22 | Fee-Quellen setzen/finalisieren | drei Quellen und Modi fix; Setup gelöscht |
| D23 | Zap-Routen finalisieren | RouteHash fix; Setter dauerhaft gesperrt |
| D24 | Factory versiegeln | Controller null; DeploymentDigest und GraphHash exakt |

### Harte Barriere nach D24

Kein `OPEN`-Plan entsteht, bis Factory, alle acht Contracts und drei Libraries mit Source A,
Solidity `0.8.26+commit.8a97fa7a`, Cancun und Optimizer 200 verifiziert sind und der live Graph durch
ein neues Admission-Receipt belegt ist. Alle sieben Rollen müssen weiterhin dem content-adressierten
Deployment-Intent entsprechen. Ab jetzt zeigt `$DEPLOYMENT` auf das separate live Deployment-Receipt;
sein Hash muss von `$DEPLOYMENT_INTENT` abweichen und mit Admission sowie Capacity übereinstimmen.

## 4. Phase OPEN — L01 und L02

Nach D24 werden Admission und Capacity vollständig neu erzeugt; beide gelten exakt eine Stunde und
binden denselben Deployment-Receipt-Hash. Der Capacity-Signer prüft und signiert zuerst das öffentliche
EIP-712-Receipt für `open()`. Diese Signatur steckt anschließend bereits in der finalen L02-Calldata,
bevor der Founder den OPEN-Plan autorisiert.

| ID | Signer | Aktion | Abbruch |
|---|---|---|---|
| L01 | Founder | exaktes Korb-/LP-Budget an `LiquiditySeedEscrow.fund()` | Ziel/Wert/Budget falsch; Gasreserve darf nicht mitgesendet werden |
| L02 | Opener | `GenesisEscrow.open(S01)` | Capacity alt/benutzt, Seed unvollständig, Cap/Nonce/Zeiten falsch |

## 5. Am Ende der 72 Stunden: Phase COMMIT — L03S, L03E, L03

Die OPEN-Autorisierung darf und soll dann längst abgelaufen sein. Ein frischer COMMIT-Plan wird so
spät erzeugt, dass sein Ein-Stunden-Fenster die gültige V2-Start-Observation vor `windowEnd`, die
End-Observation nahe `windowEnd` und L03 direkt danach vollständig umfasst. Der Capacity-Signer
signiert S02; die fertige Signatur wird in die L03-Calldata eingebettet, bevor der Founder diesen
Plan autorisiert. Ein erst nach `windowEnd` erzeugter Plan könnte den Start-Checkpoint nicht
nachträglich herstellen und ist verboten.

Zusätzlich gilt für den hier festgeschriebenen **exakten Zehn-Tranchen-Plan**:
`totalCommittedETH - floor(totalCommittedETH / 100)` muss durch 50 teilbar sein. Nur dann ist ein
Zehntel zugleich auf die on-chain Fünfer-Einheit ausgerichtet. Andernfalls könnte
die zehnte Tranche wegen des on-chain Maximalbetrags den Rundungsrest nicht ausführen. Der
Runtime-Validator stoppt L03 in diesem Fall fail-closed; es wird nicht erst nach neun Käufen entdeckt.
Weil Ein- und Auszahlungen nach dem Start-Checkpoint bis `windowEnd` weiter möglich sind, wiederholt
jeder L03-Preflight dieselbe Durch-50-Prüfung zusätzlich gegen den aktuellen Mainnet-Block. Eine
zwischenzeitlich unpassende Gesamtsumme stoppt L03 auch dann, wenn der gepinnte Start-Snapshot passte.

| ID | Signer | Aktion | Abbruch |
|---|---|---|---|
| L03S | exakt gebundener Relayer | V2-Start-Checkpoint | Ziel, Zeitfenster, Block oder Planzeile abweichend |
| L03E | exakt gebundener Relayer | V2-End-Checkpoint | 30–60-Minuten-Fenster oder Planzeile abweichend |
| L03 | exakt gebundener Relayer | `GenesisEscrow.commit(S02)` | MinRaise, TWAP, Cap, Seed, Receipt oder Refund-Zustand abweichend |

## 6. Zehn getrennte Phasen TRANCHE_01 bis TRANCHE_10

Es gibt **keinen** zwei Stunden oder länger gültigen Sammelplan. Vor jeder Tranche werden Admission
und Capacity frisch erzeugt und genau ein maximal einstündiger Zwei-Transaktions-Plan autorisiert.
So können zehn Tranchen über mehrere Stunden laufen, ohne eine alte globale Unterschrift zu dehnen.

| Instanz | Exakte Reihenfolge | Signer | Erwartung |
|---|---|---|---|
| `TRANCHE_01` … `TRANCHE_09` | `TxxC`, dann `TxxE` | Keeper | Commitment, Reveal-Delay, Quote, MinOut, Route und gemessene fünf Käufe exakt |
| `TRANCHE_10` | `T10C`, dann `T10E` | Keeper | Restbetrag exakt; danach Vault-Bootstrap, `LiquidityPending`, 1e27 Genesis-Supply |

Keeper-Nonces sind innerhalb jedes Plans lückenlos. Stale Quote, falsche Fünfer-Divisibilität,
abweichende 5–10-%-Größe, falsches Reveal-/Cooldown-Fenster oder veränderte Calldata stoppt die Phase.

## 7. Phase SEED — L04

Nach T10E werden Admission und Capacity ein letztes Mal frisch erzeugt. Der SEED-Plan enthält genau
L04 und bindet einen exakten Relayer.

| ID | Signer | Aktion | Erwartung / Abbruch |
|---|---|---|---|
| L04 | exakt gebundener Relayer | `seedAndLockAndFinalize()` | zusätzlicher Korb, v4-Pool, Full-Range-NFT im Lock und `Finalized`; bei jeder Abweichung stoppen |

## 8. Abschlussprüfung

Nach L04 und vor Website-Freischaltung:

- Deployment-, Source-, Codehash-, Rollen-, Fee-, Route- und Receipt-Prüfungen wiederholen;
- `PositionManager.ownerOf(tokenId) == LiquidityLock` und Lock-Getter prüfen;
- fünf Vault-Bestände, `accountedBalance`, mETF-Supply und offene Claims archivieren;
- Founder-mETF-Balance muss 0 sein; es gibt keinen liquiden Founder-Vorteil;
- FeeCollector-Bestand/Zähler und unveränderlichen `feeRecipient` prüfen;
- Website-Receipt auf Source A, Evidence B und denselben Graph umstellen; Browser-Smoke wiederholen;
- Watchdog-Heartbeat und Incident-Lifecycle live bestätigen.

Jeder Mismatch stoppt die Veröffentlichung. Ein technisch erfolgreicher Ablauf ist weiterhin kein
Audit-, Preis-, Liquiditäts- oder regulatorisches Versprechen.
