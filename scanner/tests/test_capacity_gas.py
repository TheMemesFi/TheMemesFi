from __future__ import annotations

import unittest

from scanner.metf.capacity import _lifecycle_selector
from scanner.metf.capacity_gas import (
    COLLECTION_REQUEST_TYPE,
    GasCollectionError,
    _SetupRecorder,
    _capacity_call,
    _expected_payers,
    _pricing_capacity_call,
)


GENESIS = "0x" + "11" * 20
ROUTES_HASH = "0x" + "22" * 32
SEED_HASH = "0x" + "33" * 32
SIGNER = "0x" + "44" * 20
FOUNDER = "0x" + "55" * 20
OPENER = "0x" + "66" * 20
KEEPER = "0x" + "77" * 20


class CapacityGasCollectorContractTest(unittest.TestCase):
    def setUp(self) -> None:
        self.deployment = {
            "deploymentIntent": {"signer": SIGNER, "nonce": 9},
            "roles": {
                "founder": FOUNDER,
                "opener": OPENER,
                "keeper": KEEPER,
            },
        }
        self.request = {
            "requestType": COLLECTION_REQUEST_TYPE,
            "schemaVersion": 1,
            "chainId": 4663,
            "references": {},
            "expectedPayers": {
                "deploymentSigner": {"address": SIGNER, "startNonce": "9"},
                "operational": {"address": SIGNER, "startNonce": "33"},
                "founder": {"address": FOUNDER, "startNonce": "4"},
                "opener": {"address": OPENER, "startNonce": "5"},
                "keeper": {"address": KEEPER, "startNonce": "6"},
            },
        }

    def test_exact_capacity_abi_is_484_bytes_and_pricing_preserves_shape(self) -> None:
        data = {
            "chainId": "4663",
            "genesis": GENESIS,
            "routesHash": ROUTES_HASH,
            "seedConfigHash": SEED_HASH,
            "snapshotBlock": "123",
            "snapshotTimestamp": "1800000000",
            "cap": "1000000000000000000",
            "founderNotional": "2000000000000000000",
            "expiresAt": "1800003600",
            "nonce": "1",
        }
        signature = "0x" + "ab" * 65
        actual = _capacity_call("lifecycle:open", data, signature)
        pricing = _pricing_capacity_call("lifecycle:open")
        self.assertEqual(len(actual), 484)
        self.assertEqual(len(pricing), 484)
        self.assertEqual(actual[:4], _lifecycle_selector("lifecycle:open"))
        self.assertEqual(pricing[:4], actual[:4])
        self.assertEqual(int.from_bytes(actual[4 + 10 * 32 : 4 + 11 * 32], "big"), 11 * 32)
        self.assertEqual(int.from_bytes(actual[4 + 11 * 32 : 4 + 12 * 32], "big"), 65)
        self.assertEqual(actual[-31:], bytes(31))
        self.assertEqual(pricing[-31:], bytes(31))

    def test_final_addresses_and_every_start_nonce_are_request_bound(self) -> None:
        payers = _expected_payers(self.request, self.deployment)
        self.assertEqual(payers["operational"]["startNonce"], "33")
        for role, field, value in (
            ("founder", "address", OPENER),
            ("operational", "startNonce", "34"),
        ):
            mutated = {
                **self.request,
                "expectedPayers": {
                    key: dict(item) for key, item in self.request["expectedPayers"].items()
                },
            }
            mutated["expectedPayers"][role][field] = value
            with self.subTest(role=role, field=field), self.assertRaises(GasCollectionError):
                _expected_payers(mutated, self.deployment)

    def test_shadow_setup_records_are_extended_with_plan_markers(self) -> None:
        class FakeRpc:
            def __init__(self) -> None:
                self.setup_records = [
                    {"sequence": 1, "method": "a"},
                    {"sequence": 2, "method": "b"},
                ]

            def record_setup(self, method: str, params: list) -> object:
                self.setup_records.append(
                    {"sequence": len(self.setup_records) + 1, "method": method, "params": params}
                )
                return None

        rpc = FakeRpc()
        setup = _SetupRecorder(rpc)
        setup.record("evm_mine", [], 24)
        exported = setup.export()
        self.assertEqual([row["plannedTransactionsCompleted"] for row in exported], [0, 0, 24])
        self.assertEqual(exported[-1]["method"], "evm_mine")

        rpc.setup_records.pop()
        with self.assertRaises(GasCollectionError):
            setup.export()


if __name__ == "__main__":
    unittest.main()
