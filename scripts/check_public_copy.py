#!/usr/bin/env python3
"""Fail closed on forbidden mETF public claims and missing risk disclosures."""

from __future__ import annotations

import argparse
from dataclasses import dataclass
from pathlib import Path
import re
import sys
from typing import Iterable, List, Sequence, Tuple


REPOSITORY_ROOT = Path(__file__).resolve().parent.parent
PUBLIC_INPUTS = (
    Path("README.md"),
    Path("MASTERPLAN.md"),
    Path("LAUNCH-CHECKLIST.md"),
    Path("contracts/README.md"),
    Path("scanner/README.md"),
    Path("website/index.html"),
    Path("website/README.md"),
    Path("website/DESIGN-SPEC.md"),
    Path("website/src"),
    Path("docs/README.md"),
    Path("docs/OPS-RUNBOOK.md"),
    Path("docs/SECURITY-REVIEW-INTERNAL.md"),
    Path("docs/AUDIT-PREP.md"),
    Path("docs/TECH-OVERVIEW-SIMPLE.md"),
    Path("docs/MAINNET-SIGNING-RUNBOOK.md"),
    Path("docs/DEPLOYMENTS.md"),
    Path("deployments/README.md"),
    Path("release/evidence/4663/README.md"),
    Path("docs/superpowers/specs/2026-07-09-metf-phase0-launch-design.md"),
    Path("docs/superpowers/plans/2026-07-09-metf-phase0-launch-readiness.md"),
)
PUBLIC_SUFFIXES = {".css", ".html", ".md", ".ts", ".tsx"}


@dataclass(frozen=True)
class ForbiddenClaim:
    claim_id: str
    expression: re.Pattern[str]
    explanation: str


FORBIDDEN_CLAIMS = (
    ForbiddenClaim(
        "absolute-price-floor",
        re.compile(
            r"(?:\bnever\s+(?:falls?|trades?|goes?|drops?)\s+below\b|"
            r"\bnever\s+below\s+(?:nav|basket\s+value)\b|"
            r"\bnie\s+unter\s+(?:nav|korbwert)\b)",
            re.IGNORECASE,
        ),
        "absolute price-floor claims are forbidden",
    ),
    ForbiddenClaim(
        "guaranteed-financial-outcome",
        re.compile(
            r"(?<!\bno\s)(?<!\bnot\s)\bguaranteed\s+"
            r"(?:apy|floor|price|profit|return|value|yield)\b|"
            r"\b(?:apy|floor|price|profit|return|value|yield)\s+is\s+guaranteed\b|"
            r"\bgarantierte?\s+(?:rendite|gewinn|kurs|wert|preisuntergrenze)\b",
            re.IGNORECASE,
        ),
        "guaranteed financial outcomes are forbidden",
    ),
    ForbiddenClaim(
        "discount-free-redemption",
        re.compile(
            r"\bredeem(?:able|ed|s|ing)?\s+(?:anytime|at\s+any\s+time)\s+"
            r"(?:without\s+(?:a\s+)?discount|at\s+no\s+discount)\b|"
            r"\b(?:always|guaranteed)\s+(?:redeem|redemption)\b.{0,36}"
            r"\b(?:without\s+(?:a\s+)?discount|at\s+full\s+value)\b|"
            r"\bjederzeit\s+ohne\s+abschlag\s+(?:einloesbar|einlösbar)\b",
            re.IGNORECASE,
        ),
        "discount-free or always-available redemption claims are forbidden",
    ),
    ForbiddenClaim(
        "permanent-equal-weights",
        re.compile(
            r"\b(?:basket|weights?)\s+(?:is|are|stay|remain)\s+always\s+20\s*%\s*(?:each)?\b|"
            r"\b(?:always|permanently|forever|fixed)\s+20\s*%\s+(?:each|per\s+(?:coin|token))\b|"
            r"\b(?:immer|dauerhaft)\s+20\s*%\s+(?:je|pro)\s+(?:coin|token)\b",
            re.IGNORECASE,
        ),
        "Phase-0 weights drift after the approximate 20 percent start",
    ),
    ForbiddenClaim(
        "universal-one-percent-fee",
        re.compile(
            r"\b(?:every|each|all)\s+(?:transaction|transfer|trade)s?\s+"
            r"(?:pays?|charges?|generates?)\s+(?:us\s+)?1\s*%|"
            r"\b1\s*%\s+(?:on|from)\s+(?:every|each|all)\s+(?:transaction|transfer|trade)s?\b|"
            r"\b(?:jede|alle)\s+transaktion(?:en)?\s+(?:zahlt|zahlen|kostet|kosten)\s+(?:uns\s+)?1\s*%\b",
            re.IGNORECASE,
        ),
        "direct transfers and in-kind paths can avoid the project fee",
    ),
    ForbiddenClaim(
        "no-smart-contract-risk",
        re.compile(
            r"\b(?:there\s+is\s+)?no\s+smart[ -]?contract\s+risk\b|"
            r"\b(?:free|safe|protected)\s+from\s+smart[ -]?contract\s+risk\b|"
            r"\bkein\s+smart[ -]?contract[ -]risiko\b",
            re.IGNORECASE,
        ),
        "smart-contract risk remains and must not be denied",
    ),
    ForbiddenClaim(
        "risk-free",
        re.compile(r"\b(?:risk[ -]?free|risikofrei)\b", re.IGNORECASE),
        "risk-free claims are forbidden",
    ),
    ForbiddenClaim(
        "overcollateralized",
        re.compile(
            r"(?:>|over|more\s+than|greater\s+than|mehr\s+als)\s*100\s*%\s*"
            r"(?:backed|collateralized|covered|gedeckt)|"
            r"\b(?:overcollateralized|ueberbesichert|überbesichert)\b",
            re.IGNORECASE,
        ),
        "coverage above 100 percent must not be claimed",
    ),
    ForbiddenClaim(
        "external-audit",
        re.compile(
            r"\bexternally\s+audited\b|\baudited\s+by\b|"
            r"\baudited\s+(?:smart[ -]?)?contracts?\b|"
            r"\b(?:smart[ -]?)?contracts?\s+(?:is|are|was|were)\s+audited\b|"
            r"\bextern\s+(?:auditiert|geprueft|geprüft)\b|"
            r"\bauditiert(?:e|er|en)?\s+(?:smart[ -]?)?contracts?\b",
            re.IGNORECASE,
        ),
        "the project has no external audit",
    ),
    ForbiddenClaim(
        "regulatory-approval",
        re.compile(
            r"\b(?:finma|sec|fca|bafin)\s+(?:approved|authori[sz]ed|regulated)\b|"
            r"\b(?:finma|sec|fca|bafin)[ -]?(?:genehmigt|zugelassen)\b|"
            r"\bfdic\s+insured\b",
            re.IGNORECASE,
        ),
        "unsupported regulator or deposit-insurance claims are forbidden",
    ),
    ForbiddenClaim(
        "founder-tax",
        re.compile(r"\bfounder[ -]?tax\b|\bgruender[ -]?steuer\b|\bgründer[ -]?steuer\b", re.IGNORECASE),
        "the public term is project fee or developer revenue, not Founder Tax",
    ),
)

REQUIRED_DISCLOSURES = (
    "UNAUDITED",
    "No guaranteed price floor",
    "Project fees are developer revenue, not holder accrual.",
    "Foreign-token, liquidity, sequencer and RPC risk",
    "External audit not performed.",
    "Genesis reserves 1% of participant ETH exactly once.",
)

# A disclosure hidden in an internal document does not protect a website user.
# These requirements therefore apply independently to each principal public
# surface, in addition to the whole-corpus guard above.
REQUIRED_SURFACE_DISCLOSURES = {
    "root-readme": {
        "paths": (Path("README.md"),),
        "phrases": (
            "extern unauditiert",
            "keine Preis- oder Ausführungsgarantie",
            "Fremdtoken-, Liquiditäts-, Sequencer- und RPC-Risiko",
            "Projektgebühren sind Entwickler-Umsatz",
            "kein Zuwachs für Holder.",
            "Genesis reserviert einmalig 1 % der Einzahlungen",
        ),
    },
    "website": {
        "paths": (Path("website/index.html"), Path("website/src")),
        "phrases": (
            "UNAUDITED",
            "No guaranteed price floor",
            "Project fees are developer revenue, not holder accrual.",
            "Foreign-token, liquidity, sequencer and RPC risk",
            "External audit not performed.",
            "Genesis reserves 1% of participant ETH exactly once.",
        ),
    },
    "technical-overview": {
        "paths": (Path("docs/TECH-OVERVIEW-SIMPLE.md"),),
        "phrases": (
            "externally unaudited",
            "There is no guaranteed price floor",
            "Any of the five foreign memecoins",
            "sequencer, RPC providers",
            "does not add more basket coins per mETF",
            "Genesis reserves 1% of participant ETH exactly once.",
        ),
    },
}


class PublicCopyError(ValueError):
    pass


def _within(root: Path, candidate: Path) -> bool:
    try:
        candidate.relative_to(root)
    except ValueError:
        return False
    return True


def collect_public_files(root: Path = REPOSITORY_ROOT) -> Tuple[Path, ...]:
    root = root.resolve()
    files: List[Path] = []
    for relative in PUBLIC_INPUTS:
        candidate = root / relative
        if candidate.is_symlink():
            raise PublicCopyError("public-copy input is symlinked: {}".format(relative))
        if candidate.is_file():
            files.append(candidate)
            continue
        if not candidate.is_dir():
            raise PublicCopyError("public-copy input is missing: {}".format(relative))
        for path in sorted(candidate.rglob("*")):
            if path.is_symlink():
                raise PublicCopyError(
                    "public-copy tree contains a symlink: {}".format(path.relative_to(root))
                )
            if path.is_file() and path.suffix.lower() in PUBLIC_SUFFIXES:
                files.append(path)
    unique = tuple(sorted(set(files)))
    if not unique:
        raise PublicCopyError("public-copy file set is empty")
    if any(not _within(root, path.resolve()) for path in unique):
        raise PublicCopyError("public-copy path escaped the repository")
    return unique


def _read(path: Path) -> str:
    if path.is_symlink() or not path.is_file():
        raise PublicCopyError("public-copy file is missing or symlinked: {}".format(path))
    try:
        raw = path.read_bytes()
        if b"\x00" in raw:
            raise PublicCopyError("public-copy file contains NUL bytes: {}".format(path))
        return raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise PublicCopyError("public-copy file is not UTF-8: {}".format(path)) from exc


def _public_root(files: Sequence[Path]) -> Path | None:
    resolved = {path.resolve() for path in files}
    for path in resolved:
        if path.name == "README.md" and (path.parent / "MASTERPLAN.md").resolve() in resolved:
            return path.parent
    return None


def check_public_copy(
    files: Sequence[Path], *, require_disclosures: bool = True
) -> Tuple[str, ...]:
    if not files:
        raise PublicCopyError("public-copy file set is empty")
    findings: List[str] = []
    combined: List[str] = []
    for path in sorted(files):
        text = _read(path)
        combined.append(text)
        for line_number, line in enumerate(text.splitlines(), 1):
            for claim in FORBIDDEN_CLAIMS:
                if claim.expression.search(line):
                    findings.append(
                        "{}:{}: {} ({})".format(
                            path, line_number, claim.explanation, claim.claim_id
                        )
                    )
    if require_disclosures:
        corpus = "\n".join(combined)
        for disclosure in REQUIRED_DISCLOSURES:
            if disclosure not in corpus:
                findings.append("missing required disclosure: {!r}".format(disclosure))
        root = _public_root(files)
        if root is None:
            findings.append("missing required disclosure surface root")
        else:
            by_relative = {
                path.resolve().relative_to(root).as_posix(): text
                for path, text in zip(sorted(files), combined)
                if _within(root, path.resolve())
            }
            for surface, rule in REQUIRED_SURFACE_DISCLOSURES.items():
                selectors = tuple(rule["paths"])
                surface_text = "\n".join(
                    text
                    for relative, text in by_relative.items()
                    if any(
                        relative == selector.as_posix()
                        or relative.startswith(selector.as_posix().rstrip("/") + "/")
                        for selector in selectors
                    )
                )
                for disclosure in rule["phrases"]:
                    if disclosure not in surface_text:
                        findings.append(
                            "missing required disclosure on {}: {!r}".format(surface, disclosure)
                        )
    if findings:
        raise PublicCopyError("\n".join(findings))
    return tuple(str(path) for path in sorted(files))


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=REPOSITORY_ROOT)
    return parser


def main(argv: Iterable[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        files = collect_public_files(args.root)
        checked = check_public_copy(files)
    except PublicCopyError as exc:
        print("public-copy check failed:\n{}".format(exc), file=sys.stderr)
        return 1
    print("public-copy check passed ({} files)".format(len(checked)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
