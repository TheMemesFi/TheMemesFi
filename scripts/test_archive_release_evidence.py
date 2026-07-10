#!/usr/bin/env python3

from __future__ import annotations

import json
import unittest

from archive_release_evidence import archive_release_evidence


class ArchiveReleaseEvidenceTest(unittest.TestCase):
    def test_archives_every_fully_validated_runtime_blob_without_committing(self) -> None:
        from test_validate_manifest import ReleaseManifestTest

        fixture = ReleaseManifestTest("test_generates_and_validates_complete_git_bound_manifest")
        fixture.setUp()
        try:
            manifest = fixture.manifest()
            manifest_path = fixture.logs / "manifest.json"
            manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
            destination = archive_release_evidence(
                root=fixture.root,
                manifest_path=manifest_path,
                logs_root=fixture.logs,
                chain_id=4663,
            )
            archived = sorted(path for path in destination.rglob("*") if path.is_file())
            self.assertEqual(len(archived), len(manifest["runEvidence"]))
        finally:
            fixture.tearDown()


if __name__ == "__main__":
    unittest.main()
