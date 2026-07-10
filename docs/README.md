# mETF-Dokumente

`MASTERPLAN.md` und die freigegebene Phase-0-Spezifikation sind normativ. Dokumente in diesem
Ordner erklären, betreiben oder belegen denselben Stand; sie dürfen keine abweichende Produktlogik einführen.

## Normativ

- [`../MASTERPLAN.md`](../MASTERPLAN.md) — einzige Produktquelle der Wahrheit.
- [`superpowers/specs/2026-07-09-metf-phase0-launch-design.md`](superpowers/specs/2026-07-09-metf-phase0-launch-design.md) — bindende technische Phase-0-Spezifikation.
- [`superpowers/plans/2026-07-09-metf-phase0-launch-readiness.md`](superpowers/plans/2026-07-09-metf-phase0-launch-readiness.md) — Tasks, Gates und Definition von launch-ready.

## Betrieb und Founder-Handoff

- [`OPS-RUNBOOK.md`](OPS-RUNBOOK.md) — read-only Monitoring, Incidents und begrenzte Guardian-Rechte.
- [`MAINNET-SIGNING-RUNBOOK.md`](MAINNET-SIGNING-RUNBOOK.md) — sichere Transaktionsfolge; stoppt vor jeder Hardware-Signatur.
- [`DEPLOYMENTS.md`](DEPLOYMENTS.md) — historisches Testnet und später das vollständige Task-18-Receipt.
- [`../LAUNCH-CHECKLIST.md`](../LAUNCH-CHECKLIST.md) — fail-closed Launch-Gates ohne Prozent-Fertigbehauptung.

## Sicherheit und Erklärung

- [`AUDIT-PREP.md`](AUDIT-PREP.md) — interner Security-Scope; ausdrücklich kein externes Audit.
- [`SECURITY-REVIEW-INTERNAL.md`](SECURITY-REVIEW-INTERNAL.md) — Status und später Findings des finalen Commits.
- [`TECH-OVERVIEW-SIMPLE.md`](TECH-OVERVIEW-SIMPLE.md) — einfache, veröffentlichbare technische Erklärung ohne Garantien.

## Historisch

Dateien unter `../research/`, alte Scanner-Reports und der historische Abschnitt in `DEPLOYMENTS.md`
sind Recherche/Evidence ihrer damaligen Snapshots. Sie können verworfene Designs enthalten und sind
niemals aktuelle Contract-, Korb- oder Launch-Anweisungen. Content-addressed Evidence wird nicht überschrieben.

Aktueller Release-Status: **PENDING**. Erst Task 20 bindet alle Dokumente und Evidence an denselben
Release-Candidate-Commit; bis dahin sind Mainnet, echtes Geld und Audit-/Regulierungsbehauptungen gesperrt.
