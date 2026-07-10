from __future__ import annotations

import hashlib
import json
from pathlib import Path
import unittest
from unittest.mock import patch

from scanner.metf.noxa_evidence import (
    NOXA_LOCKER_ADDRESS,
    NoxaEvidenceError,
    build_noxa_locker_archive,
    build_noxa_token_archive,
    parse_noxa_locker_archive,
    parse_noxa_token_archive,
)


FIXTURES = Path(__file__).parent / "fixtures"
FACTORY = "0x1f7d7550b1b028f7571e69a784071f0205fd2efa"
TOKEN = "0xd7321801caae694090694ff55a9323139f043b88"
TOKEN_CODEHASH = "0xba58e03f943d3f67997c9e4623880836b57a04fac6cdef039c8750b451be7ac0"
EVIDENCE = ("11" * 32, "22" * 32)


class NoxaEvidenceTests(unittest.TestCase):
    def test_locker_archive_is_exact_and_content_addressable(self) -> None:
        runtime = (FIXTURES / "noxa-lp-locker-runtime.hex").read_text().strip()
        frontend = b"frontend-fixture"
        digest = hashlib.sha256(frontend).hexdigest()
        with patch("scanner.metf.noxa_evidence.NOXA_FRONTEND_SHA256", digest), patch(
            "scanner.metf.noxa_evidence.verify_noxa_locker_runtime"
        ) as verify:
            raw = build_noxa_locker_archive(
                locker_address=NOXA_LOCKER_ADDRESS,
                locker_runtime=runtime,
                runtime_evidence_sha256=EVIDENCE,
                frontend_raw=frontend,
            )
            parsed = parse_noxa_locker_archive(raw)

        self.assertEqual(parsed.locker_address, NOXA_LOCKER_ADDRESS)
        self.assertEqual(parsed.runtime_evidence_sha256, EVIDENCE)
        self.assertEqual(verify.call_count, 2)

    def test_token_archive_replays_runtime_hash_and_factory_semantics(self) -> None:
        runtime = (FIXTURES / "noxa-juggernaut-runtime.hex").read_text().strip()
        locker_digest = "33" * 32
        with patch("scanner.metf.noxa_evidence.verify_noxa_token_runtime") as verify:
            raw = build_noxa_token_archive(
                token_address=TOKEN,
                token_runtime=runtime,
                token_codehash=TOKEN_CODEHASH,
                runtime_evidence_sha256=EVIDENCE,
                v3_factory=FACTORY,
                locker_evidence_sha256=locker_digest,
            )
            parsed = parse_noxa_token_archive(raw)

        self.assertEqual(parsed.token_address, TOKEN)
        self.assertEqual(parsed.token_codehash, TOKEN_CODEHASH)
        self.assertEqual(parsed.v3_factory, FACTORY)
        self.assertEqual(parsed.locker_evidence_sha256, locker_digest)
        self.assertEqual(verify.call_count, 2)

    def test_token_archive_rejects_forged_runtime_hash_before_semantics(self) -> None:
        runtime = (FIXTURES / "noxa-juggernaut-runtime.hex").read_text().strip()
        with patch("scanner.metf.noxa_evidence.verify_noxa_token_runtime"):
            raw = build_noxa_token_archive(
                token_address=TOKEN,
                token_runtime=runtime,
                token_codehash=TOKEN_CODEHASH,
                runtime_evidence_sha256=EVIDENCE,
                v3_factory=FACTORY,
                locker_evidence_sha256="33" * 32,
            )
        payload = json.loads(raw)
        payload["token"]["runtimeCodehash"] = "0x" + "44" * 32
        forged = (json.dumps(payload, sort_keys=True, indent=2) + "\n").encode()

        with self.assertRaisesRegex(NoxaEvidenceError, "runtimeCodehash is forged"):
            parse_noxa_token_archive(forged)


if __name__ == "__main__":
    unittest.main()
