#!/usr/bin/env python3

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from check_public_copy import (
    PUBLIC_INPUTS,
    PublicCopyError,
    REQUIRED_DISCLOSURES,
    REQUIRED_SURFACE_DISCLOSURES,
    REPOSITORY_ROOT,
    check_public_copy,
    collect_public_files,
)


class PublicCopyCheckTest(unittest.TestCase):
    def test_scope_contains_every_phase_zero_public_handoff_document(self) -> None:
        required = {
            Path("README.md"),
            Path("MASTERPLAN.md"),
            Path("LAUNCH-CHECKLIST.md"),
            Path("contracts/README.md"),
            Path("scanner/README.md"),
            Path("website/README.md"),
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
        }
        self.assertTrue(required.issubset(set(PUBLIC_INPUTS)))

    def test_forbidden_claim_is_rejected_in_every_collected_handoff_file(self) -> None:
        current = collect_public_files(REPOSITORY_ROOT)
        relatives = tuple(path.relative_to(REPOSITORY_ROOT) for path in current)
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            for relative in relatives:
                path = root / relative
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text("Neutral copy.", encoding="utf-8")
            for relative in PUBLIC_INPUTS:
                if (REPOSITORY_ROOT / relative).is_dir():
                    (root / relative).mkdir(parents=True, exist_ok=True)
            for relative in relatives:
                with self.subTest(relative=relative.as_posix()):
                    path = root / relative
                    path.write_text("Every transaction pays us 1%.", encoding="utf-8")
                    with self.assertRaisesRegex(PublicCopyError, "universal-one-percent-fee"):
                        check_public_copy(
                            collect_public_files(root), require_disclosures=False
                        )
                    path.write_text("Neutral copy.", encoding="utf-8")

    def test_forbidden_claim_in_ops_runbook_is_in_release_scope(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            for relative in PUBLIC_INPUTS:
                path = root / relative
                if relative == Path("website/src"):
                    path.mkdir(parents=True)
                    (path / "neutral.tsx").write_text("Neutral copy.", encoding="utf-8")
                else:
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_text("Neutral copy.", encoding="utf-8")
            target = root / "docs" / "OPS-RUNBOOK.md"
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text("Every transaction pays us 1%.", encoding="utf-8")
            with self.assertRaisesRegex(PublicCopyError, "universal-one-percent-fee"):
                check_public_copy(collect_public_files(root), require_disclosures=False)

    def test_current_public_copy_passes_with_all_required_disclosures(self) -> None:
        files = collect_public_files(REPOSITORY_ROOT)
        checked = check_public_copy(files)
        self.assertGreater(len(checked), 5)

    def test_each_public_surface_requires_its_own_disclosures(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            paths = {Path("README.md"), Path("MASTERPLAN.md")}
            for rule in REQUIRED_SURFACE_DISCLOSURES.values():
                paths.update(rule["paths"])
            for relative in paths:
                target = root / relative
                if relative.suffix:
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_text("Neutral copy.\n", encoding="utf-8")
                else:
                    target.mkdir(parents=True, exist_ok=True)
                    (target / "surface.tsx").write_text("Neutral copy.\n", encoding="utf-8")

            root_readme = root / "README.md"
            root_readme.write_text(
                root_readme.read_text(encoding="utf-8")
                + "\n".join(REQUIRED_DISCLOSURES)
                + "\n",
                encoding="utf-8",
            )
            for rule in REQUIRED_SURFACE_DISCLOSURES.values():
                selector = rule["paths"][0]
                target = root / selector
                if target.is_dir():
                    target = target / "surface.tsx"
                target.write_text(
                    target.read_text(encoding="utf-8") + "\n".join(rule["phrases"]) + "\n",
                    encoding="utf-8",
                )

            files = tuple(path for path in root.rglob("*") if path.is_file())
            check_public_copy(files)
            for surface, rule in REQUIRED_SURFACE_DISCLOSURES.items():
                selector = rule["paths"][0]
                target = root / selector
                if target.is_dir():
                    target = target / "surface.tsx"
                original = target.read_text(encoding="utf-8")
                missing = rule["phrases"][0]
                target.write_text(original.replace(missing, "REMOVED", 1), encoding="utf-8")
                with self.subTest(surface=surface), self.assertRaisesRegex(
                    PublicCopyError, "missing required disclosure on {}".format(surface)
                ):
                    check_public_copy(files)
                target.write_text(original, encoding="utf-8")

    def test_rejects_every_forbidden_claim_family(self) -> None:
        claims = (
            "mETF never falls below basket value.",
            "You can redeem anytime without a discount.",
            "The basket is always 20% each.",
            "Every transaction pays us 1%.",
            "There is no smart-contract risk.",
            "Audited smart contracts protect users.",
            "Guaranteed return for every buyer.",
            "This is a risk-free investment.",
            "More than 100% backed at all times.",
            "Externally audited smart contracts.",
            "FINMA approved token.",
            "A 1% Founder Tax applies.",
        )
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "public.tsx"
            for claim in claims:
                with self.subTest(claim=claim):
                    path.write_text(claim, encoding="utf-8")
                    with self.assertRaises(PublicCopyError):
                        check_public_copy((path,), require_disclosures=False)

    def test_allows_explicit_negations_and_quantity_claim_language(self) -> None:
        text = (
            "No guaranteed price floor. The quote is not guaranteed until execution. "
            "In-kind redeem guarantees quantity claims, not ETH value. "
            "Redemption can execute at a discount; discount-free redemption is not guaranteed. "
            "Weights started near 20% and then drift. Direct paths can avoid the 1% project fee. "
            "Smart-contract risk remains. The contracts are not audited; the system is externally unaudited."
        )
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "risk.md"
            path.write_text(text, encoding="utf-8")
            check_public_copy((path,), require_disclosures=False)

    def test_rejects_missing_disclosures(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "public.md"
            path.write_text("Neutral copy.", encoding="utf-8")
            with self.assertRaisesRegex(PublicCopyError, "missing required disclosure"):
                check_public_copy((path,))

    def test_rejects_symlinked_public_input(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            target = root / "target.md"
            target.write_text("Neutral copy.", encoding="utf-8")
            link = root / "link.md"
            link.symlink_to(target)
            with self.assertRaisesRegex(PublicCopyError, "symlinked"):
                check_public_copy((link,), require_disclosures=False)

    def test_rejects_non_utf8_or_nul_copy(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "public.md"
            for raw in (b"\xff", b"copy\x00hidden"):
                with self.subTest(raw=raw):
                    path.write_bytes(raw)
                    with self.assertRaises(PublicCopyError):
                        check_public_copy((path,), require_disclosures=False)


if __name__ == "__main__":
    unittest.main()
