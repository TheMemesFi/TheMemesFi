from __future__ import annotations

import json
from pathlib import Path
import tempfile
import unittest
from unittest import mock

from anvil_deployment_rehearsal import (
    JsonRpcClient,
    _atomic_write_json,
    _decode_type_two_transaction,
    _read_json,
)
from deployment_receipt import ReceiptError


class LocalAnvilRehearsalHelperTest(unittest.TestCase):
    def test_signed_raw_transaction_hash_and_fields_are_independently_decoded(self) -> None:
        raw = (
            "0x02f86e827a6980843b9aca008477359400825de0940000000000000000000000000000000000000001"
            "80821234c080a04ce5140f76688dd0f4530b632a8a610a47cc6afb5458ef41f97de59fd8ec588ca0"
            "4e4f54498054fe658562713839b65fae6ac747976fdf147fc5ae58681f810c09"
        )
        tx_hash = "0xcad88f6c7f4457830559b08de2128c6bb6465c997ce2ad3b47c85705fdacd99e"
        decoded = _decode_type_two_transaction(raw, tx_hash)
        self.assertEqual(decoded["chainId"], 31337)
        self.assertEqual(decoded["nonce"], 0)
        self.assertEqual(decoded["to"], "0x0000000000000000000000000000000000000001")
        self.assertEqual(decoded["data"], "0x1234")
        forged = raw[:-2] + ("8" if raw[-1] != "8" else "9") + raw[-1]
        with self.assertRaisesRegex(ReceiptError, "hash or signature"):
            _decode_type_two_transaction(forged, tx_hash)

        impersonated_raw = (
            "0x02ee827a6980843b9aca008477359400825de0940000000000000000000000000000000000000001"
            "80821234c0808080"
        )
        impersonated_hash = "0x9e6d099d3ebf739551664fdd2a687b6005399fca33bafcc4c7863e251c61ca8a"
        impersonated = _decode_type_two_transaction(
            impersonated_raw, impersonated_hash, impersonated=True
        )
        self.assertEqual(impersonated["r"], 0)
        with self.assertRaisesRegex(ReceiptError, "hash or signature"):
            _decode_type_two_transaction(impersonated_raw, impersonated_hash)

    def test_setup_and_deployment_record_sequences_are_independent(self) -> None:
        client = JsonRpcClient("http://127.0.0.1:1")

        def fake_call(method: str, params: list[object], request_id: int) -> tuple[object, str, str]:
            request = json.dumps(
                {"jsonrpc": "2.0", "id": request_id, "method": method, "params": params},
                sort_keys=True,
                separators=(",", ":"),
            )
            response = json.dumps(
                {"jsonrpc": "2.0", "id": request_id, "result": True},
                separators=(",", ":"),
            )
            return True, request, response

        with mock.patch.object(client, "_call", side_effect=fake_call):
            client.record_setup("anvil_impersonateAccount", ["0x" + "11" * 20])
            client.record_setup("anvil_setBalance", ["0x" + "11" * 20, "0x1"])
            client.record("eth_chainId", [])
        self.assertEqual([row["sequence"] for row in client.setup_records], [1, 2])
        self.assertEqual([row["sequence"] for row in client.records], [1])

    def test_read_json_rejects_duplicate_keys(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "duplicate.json"
            path.write_text('{"chainId":4663,"chainId":46630}')
            with self.assertRaisesRegex(ReceiptError, "duplicate key"):
                _read_json(path, "deployment receipt")

    def test_atomic_writer_preserves_previous_artifact_if_replace_fails(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "execution.json"
            path.write_text('{"previous":true}\n')
            with mock.patch(
                "anvil_deployment_rehearsal.os.replace", side_effect=OSError("injected")
            ):
                with self.assertRaises(OSError):
                    _atomic_write_json(path, {"replacement": True})
            self.assertEqual(json.loads(path.read_text()), {"previous": True})
            self.assertEqual(list(path.parent.glob(f".{path.name}.*.tmp")), [])


if __name__ == "__main__":
    unittest.main()
