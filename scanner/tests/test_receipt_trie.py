from __future__ import annotations

import unittest

from scanner.metf.receipt_trie import ReceiptTrieError, receipts_root


class ReceiptTrieTest(unittest.TestCase):
    def receipts(self):
        return [
            {
                "type": "0x6a",
                "status": "0x1",
                "cumulativeGasUsed": "0x0",
                "logsBloom": "0x" + "00" * 256,
                "transactionIndex": "0x0",
                "logs": [],
            },
            {
                "type": "0x2",
                "status": "0x1",
                "cumulativeGasUsed": "0x5208",
                "logsBloom": "0x" + "00" * 256,
                "transactionIndex": "0x1",
                "logs": [
                    {
                        "address": "0x" + "11" * 20,
                        "topics": ["0x" + "22" * 32],
                        "data": "0x1234",
                    }
                ],
            },
        ]

    def test_eip2718_and_arbitrum_receipts_have_known_trie_root(self) -> None:
        self.assertEqual(
            receipts_root(self.receipts()),
            "0xb3c12ee7b0174430c2c1ecdbc2cd746ab5a3c04198faeb1677a1ea78c52ce8c6",
        )

    def test_log_mutation_or_index_gap_cannot_preserve_root(self) -> None:
        original = self.receipts()
        mutated = self.receipts()
        mutated[1]["logs"][0]["data"] = "0x1235"
        self.assertNotEqual(receipts_root(mutated), receipts_root(original))

        gapped = self.receipts()
        gapped[1]["transactionIndex"] = "0x2"
        with self.assertRaisesRegex(ReceiptTrieError, "coverage"):
            receipts_root(gapped)

    def test_noncanonical_hex_integer_is_rejected(self) -> None:
        forged = self.receipts()
        forged[0]["cumulativeGasUsed"] = "0x00"
        with self.assertRaisesRegex(ReceiptTrieError, "canonical"):
            receipts_root(forged)


if __name__ == "__main__":
    unittest.main()
