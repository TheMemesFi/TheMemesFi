#!/usr/bin/env python3

from __future__ import annotations

from copy import deepcopy
import subprocess
import unittest

from founder_phase_runtime import (
    PhaseRuntimeError,
    _state_call_specs,
    calldata_sha256,
    capacity_calldata,
    commit_tranche_calldata,
    execute_tranche_calldata,
    genesis_quote_calldata,
    selector,
    tranche_commitment,
    validate_phase_runtime_receipt,
)
from scanner.metf.capacity import capacity_receipt_digest


TEST_PRIVATE_KEY = "0xac0974bec39a17e36ba4a6b4d238ff944bacb478cbed5efcae784d7bf4f2ff80"
TEST_SIGNER = "0xf39fd6e51aad88f6f4ce6ab8827279cfffb92266"


def word(value: int) -> str:
    return "0x" + value.to_bytes(32, "big").hex()


class FakeRpc:
    def __init__(self, block_number: int, block_hash: str, timestamp: int) -> None:
        self.block = {
            "number": hex(block_number),
            "hash": block_hash,
            "timestamp": hex(timestamp),
        }
        self.latest_block = dict(self.block)
        self.calls = {}
        self.nonces = {}
        self.transactions = {}
        self.receipts = {}

    def __call__(self, method, params):
        if method == "eth_getBlockByNumber":
            return self.latest_block if params[0] == "latest" else self.block
        if method == "eth_call":
            tx = params[0]
            key = (str(tx["to"]).lower(), str(tx["data"]).lower(), str(tx.get("value", "0x0")))
            if key not in self.calls:
                raise AssertionError("unexpected eth_call {}".format(key))
            return self.calls[key]
        if method == "eth_getTransactionCount":
            return hex(self.nonces[str(params[0]).lower()])
        if method == "eth_getTransactionByHash":
            return self.transactions[params[0]]
        if method == "eth_getTransactionReceipt":
            return self.receipts[params[0]]
        raise AssertionError("unexpected RPC method {}".format(method))


class FounderPhaseRuntimeTest(unittest.TestCase):
    def setUp(self) -> None:
        self.block_number = 1_000_000
        self.timestamp = 1_800_000_000
        self.block_hash = "0x" + "a" * 64
        self.contracts = {
            "genesisEscrow": "0x" + "1" * 40,
            "liquiditySeedEscrow": "0x" + "2" * 40,
            "zapRouter": "0x" + "3" * 40,
        }
        self.capacity_data = {
            "chainId": "4663",
            "genesis": self.contracts["genesisEscrow"],
            "routesHash": "0x" + "4" * 64,
            "seedConfigHash": "0x" + "5" * 64,
            "snapshotBlock": str(self.block_number),
            "snapshotTimestamp": str(self.timestamp),
            "cap": "1000000000000000000",
            "founderNotional": "2000000000000000000",
            "expiresAt": str(self.timestamp + 3_600),
            "nonce": "7",
        }
        self.digest = capacity_receipt_digest(self.capacity_data)
        self.signature = subprocess.run(
            [
                "cast",
                "wallet",
                "sign",
                "--no-hash",
                self.digest,
                "--private-key",
                TEST_PRIVATE_KEY,
            ],
            check=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        ).stdout.strip()
        self.capacity = {"receiptData": self.capacity_data, "eip712Digest": self.digest}
        self.deployment_sha = "d" * 64
        self.evidence_hashes = ["e" * 64, "f" * 64]

    def state_calls(self, rpc: FakeRpc, overrides=None):
        values = {
            "genesis.state": 0,
            "genesis.routeHash": int(self.capacity_data["routesHash"], 16),
            "genesis.trancheNonce": 0,
            "genesis.totalCommittedETH": 1_000_000,
            "genesis.totalExecutedETH": 0,
            "genesis.basketBudget": 900_000,
            "genesis.minExecutableTranche": 1,
            "genesis.pendingTrancheCommitment": 0,
            "genesis.pendingTrancheBlock": 0,
            "genesis.windowEnd": self.timestamp + 72 * 3_600,
            "genesis.v2StartTimestamp": 0,
            "genesis.v2EndTimestamp": 0,
            "genesis.firstSuccessfulTrancheAt": 0,
            "genesis.lastSuccessfulTrancheAt": 0,
            "genesis.launchDeadline": self.timestamp + 80 * 3_600,
            "genesis.usedReceiptNonce": 0,
            "seed.prefundedETH": 0,
        }
        for index in range(5):
            values["genesis.referenceRateX18.{}".format(index)] = 10**18
        values.update(overrides or {})
        calls = []
        for label, target, data in _state_call_specs(self.contracts, self.capacity):
            result = word(values[label])
            rpc.calls[(target.lower(), data.lower(), "0x0")] = result
            calls.append(
                {"label": label, "to": target, "data": data, "valueWei": "0", "result": result}
            )
        return calls

    def base_receipt(self, phase, instance, state_calls, transactions, authorization=None, tranche=None):
        return {
            "receiptType": "metf.phase0.founder-phase-runtime",
            "schemaVersion": 1,
            "chainId": 4663,
            "phase": phase,
            "phaseInstance": instance,
            "executionMode": "NORMAL",
            "deploymentReceiptSha256": self.deployment_sha,
            "boundEvidenceSha256": self.evidence_hashes,
            "rpcUrl": "https://rpc.mainnet.chain.robinhood.com",
            "snapshot": {
                "blockNumber": self.block_number,
                "blockHash": self.block_hash,
                "timestamp": self.timestamp,
            },
            "contracts": self.contracts,
            "stateCalls": state_calls,
            "completedPrefix": [],
            "transactions": transactions,
            "capacityAuthorization": authorization,
            "tranche": tranche,
        }

    def row(self, tx_id, role, signer, nonce, target, data, value="0"):
        return {
            "id": tx_id,
            "signerRole": role,
            "signer": signer,
            "nonce": nonce,
            "to": target,
            "valueWei": value,
            "data": data,
            "calldataSha256": calldata_sha256(data),
        }

    def validate(self, receipt, rpc):
        validate_phase_runtime_receipt(
            receipt,
            phase=receipt["phase"],
            phase_instance=receipt["phaseInstance"],
            deployment_receipt_sha256=self.deployment_sha,
            bound_evidence_sha256=self.evidence_hashes,
            contracts=self.contracts,
            capacity_receipt=self.capacity,
            capacity_signer=TEST_SIGNER,
            rpc_call=rpc,
        )

    def test_open_decodes_exact_capacity_data_and_recovers_capacity_signer(self):
        rpc = FakeRpc(self.block_number, self.block_hash, self.timestamp)
        calls = self.state_calls(rpc)
        founder = "0x" + "6" * 40
        opener = "0x" + "7" * 40
        rpc.nonces[founder] = 2
        rpc.nonces[opener] = 9
        open_data = capacity_calldata("open", self.capacity_data, self.signature)
        transactions = [
            self.row(
                "L01",
                "founder",
                founder,
                2,
                self.contracts["liquiditySeedEscrow"],
                "0x" + selector("fund()").hex(),
                self.capacity_data["founderNotional"],
            ),
            self.row("L02", "opener", opener, 9, self.contracts["genesisEscrow"], open_data),
        ]
        authorization = {
            "receiptData": self.capacity_data,
            "eip712Digest": self.digest,
            "signature": self.signature,
            "capacitySigner": TEST_SIGNER,
        }
        receipt = self.base_receipt("OPEN", "OPEN", calls, transactions, authorization)
        self.validate(receipt, rpc)

        tampered = deepcopy(receipt)
        tampered["capacityAuthorization"]["receiptData"]["cap"] = "999999999999999999"
        with self.assertRaisesRegex(PhaseRuntimeError, "differs from fresh capacity"):
            self.validate(tampered, rpc)

    def test_commit_rejects_total_that_cannot_finish_exactly_ten_tranches(self):
        rpc = FakeRpc(self.block_number, self.block_hash, self.timestamp)
        calls = self.state_calls(
            rpc,
            {"genesis.state": 1, "genesis.totalCommittedETH": 500},
        )
        relayer = "0x" + "7" * 40
        rpc.nonces[relayer] = 3
        commit_data = capacity_calldata("commit", self.capacity_data, self.signature)
        transactions = [
            self.row(
                "L03S",
                "relayer",
                relayer,
                3,
                self.contracts["genesisEscrow"],
                "0x" + selector("checkpointV2Start()").hex(),
            ),
            self.row(
                "L03E",
                "relayer",
                relayer,
                4,
                self.contracts["genesisEscrow"],
                "0x" + selector("checkpointV2End()").hex(),
            ),
            self.row(
                "L03",
                "relayer",
                relayer,
                5,
                self.contracts["genesisEscrow"],
                commit_data,
            ),
        ]
        authorization = {
            "receiptData": self.capacity_data,
            "eip712Digest": self.digest,
            "signature": self.signature,
            "capacitySigner": TEST_SIGNER,
        }
        receipt = self.base_receipt("COMMIT", "COMMIT", calls, transactions, authorization)
        with self.assertRaisesRegex(PhaseRuntimeError, "exact ten-tranche"):
            self.validate(receipt, rpc)

    def tranche_receipt(self, *, resumed=False):
        rpc = FakeRpc(self.block_number, self.block_hash, self.timestamp)
        keeper = "0x" + "8" * 40
        amount = 90_000
        min_out = [18_000, 18_500, 19_000, 20_000, 21_000]
        salt = "0x" + "9" * 64
        commitment = tranche_commitment(
            genesis=self.contracts["genesisEscrow"],
            route_hash=self.capacity_data["routesHash"],
            tranche_nonce=0,
            total_executed=0,
            amount=amount,
            min_out=min_out,
            salt=salt,
        )
        pending_block = self.block_number - 100 if resumed else 0
        calls = self.state_calls(
            rpc,
            {
                "genesis.state": 2,
                "genesis.pendingTrancheCommitment": int(commitment, 16) if resumed else 0,
                "genesis.pendingTrancheBlock": pending_block,
            },
        )
        quote_data = genesis_quote_calldata(min_out)
        quote_result = "0x" + b"".join((value + 1_000).to_bytes(32, "big") for value in min_out).hex()
        rpc.calls[
            (
                self.contracts["zapRouter"].lower(),
                quote_data.lower(),
                hex(amount),
            )
        ] = quote_result
        transactions = [
            self.row(
                "T01C",
                "keeper",
                keeper,
                4,
                self.contracts["genesisEscrow"],
                commit_tranche_calldata(commitment),
            ),
            self.row(
                "T01E",
                "keeper",
                keeper,
                5,
                self.contracts["genesisEscrow"],
                execute_tranche_calldata(amount, min_out, salt),
            ),
        ]
        rpc.nonces[keeper] = 5 if resumed else 4
        detail = {
            "index": 0,
            "trancheNonce": "0",
            "totalExecutedETH": "0",
            "amount": str(amount),
            "minOut": [str(value) for value in min_out],
            "salt": salt,
            "commitment": commitment,
            "quoteCall": {
                "label": "zap.executeGenesisBasket",
                "to": self.contracts["zapRouter"],
                "data": quote_data,
                "valueWei": str(amount),
                "result": quote_result,
            },
        }
        receipt = self.base_receipt("TRANCHE", "TRANCHE_01", calls, transactions, tranche=detail)
        if resumed:
            tx_hash = "0x" + "b" * 64
            receipt["completedPrefix"] = [
                {
                    "id": "T01C",
                    "transactionHash": tx_hash,
                    "blockNumber": pending_block,
                    "blockHash": "0x" + "c" * 64,
                    "transactionIndex": 3,
                    "status": 1,
                    "signer": keeper,
                    "nonce": 4,
                    "to": self.contracts["genesisEscrow"],
                    "valueWei": "0",
                    "data": transactions[0]["data"],
                    "calldataSha256": transactions[0]["calldataSha256"],
                }
            ]
            rpc.transactions[tx_hash] = {
                "from": keeper,
                "nonce": "0x4",
                "to": self.contracts["genesisEscrow"],
                "value": "0x0",
                "input": transactions[0]["data"],
            }
            rpc.receipts[tx_hash] = {
                "blockNumber": hex(pending_block),
                "blockHash": "0x" + "c" * 64,
                "transactionIndex": "0x3",
                "status": "0x1",
            }
        return receipt, rpc

    def test_tranche_binds_state_commitment_five_minouts_and_pinned_quote(self):
        receipt, rpc = self.tranche_receipt()
        self.validate(receipt, rpc)
        tampered = deepcopy(receipt)
        tampered["tranche"]["minOut"][0] = "17999"
        with self.assertRaisesRegex(PhaseRuntimeError, "commitment"):
            self.validate(tampered, rpc)

    def test_tranche_can_resume_from_canonical_commit_receipt(self):
        receipt, rpc = self.tranche_receipt(resumed=True)
        self.validate(receipt, rpc)
        tampered = deepcopy(receipt)
        tampered["completedPrefix"][0]["blockHash"] = "0x" + "d" * 64
        with self.assertRaisesRegex(PhaseRuntimeError, "not canonical"):
            self.validate(tampered, rpc)

        expired_receipt, expired_rpc = self.tranche_receipt(resumed=True)
        expired_rpc.latest_block["number"] = hex(self.block_number + 1_100)
        with self.assertRaisesRegex(PhaseRuntimeError, "no longer live"):
            self.validate(expired_receipt, expired_rpc)

    def test_expired_pending_commitment_has_a_fresh_recovery_plan(self):
        rpc = FakeRpc(self.block_number, self.block_hash, self.timestamp)
        relayer = "0x" + "a" * 40
        rpc.nonces[relayer] = 12
        calls = self.state_calls(
            rpc,
            {
                "genesis.state": 3,
                "genesis.pendingTrancheCommitment": int("f" * 64, 16),
                "genesis.pendingTrancheBlock": self.block_number - 1_200,
            },
        )
        receipt = self.base_receipt(
            "TRANCHE",
            "TRANCHE_02",
            calls,
            [
                self.row(
                    "T02X",
                    "relayer",
                    relayer,
                    12,
                    self.contracts["genesisEscrow"],
                    "0x" + selector("expireTranche()").hex(),
                )
            ],
        )
        receipt["executionMode"] = "EXPIRE_COMMITMENT"
        rpc.calls[
            (
                self.contracts["genesisEscrow"].lower(),
                ("0x" + selector("expireTranche()").hex()).lower(),
                "0x0",
            )
        ] = "0x"
        self.validate(receipt, rpc)


if __name__ == "__main__":
    unittest.main()
