from __future__ import annotations

import hashlib
import json
import math
import unittest
from unittest.mock import patch

from scanner.metf.admission import EvidenceOrigin, GateResult, GateStatus
from scanner.metf.admission_input import (
    CANONICAL_USD_REFERENCE_FACTORY_ADDRESS_4663,
    CANONICAL_USD_REFERENCE_FACTORY_CODEHASH_4663,
    CANONICAL_USD_REFERENCE_FEE_4663,
    CANONICAL_USD_REFERENCE_POOL_ADDRESS_4663,
    CANONICAL_USD_REFERENCE_POOL_CODEHASH_4663,
    CANONICAL_USD_REFERENCE_STABLE_ADDRESS_4663,
    CANONICAL_USD_REFERENCE_STABLE_CODEHASH_4663,
    CANONICAL_USD_REFERENCE_STABLE_IMPLEMENTATION_ADDRESS_4663,
    CANONICAL_USD_REFERENCE_STABLE_IMPLEMENTATION_CODEHASH_4663,
    CANONICAL_USD_REFERENCE_WETH_ADDRESS_4663,
    CANONICAL_USD_REFERENCE_WETH_CODEHASH_4663,
    MINIMUM_USD_REFERENCE_ACTIVE_LIQUIDITY_4663,
    MINIMUM_USD_REFERENCE_STABLE_RESERVE_RAW_4663,
)
from scanner.metf.live_collectors import (
    CollectorUnknown,
    EIP1967_ADMIN_SLOT,
    EIP1967_BEACON_SLOT,
    EIP1967_IMPLEMENTATION_SLOT,
    TOTAL_SUPPLY_SELECTOR,
    TRANSFER_TOPIC,
    V3_SWAP_TOPIC,
    BALANCE_OF_SELECTOR,
    SLOT0_SELECTOR,
    TOKEN0_SELECTOR,
    TOKEN1_SELECTOR,
    V3_POOL_CREATED_TOPIC,
    EMPTY_CODE_HASH,
    PoolValue,
    StablePriceSource,
    TransferLedger,
    V3OracleCoverage,
    collect_admin_code_freeze_gate,
    collect_holder_gate,
    collect_pool_age_gate,
    collect_trading_continuity_gate,
    collect_transfer_ledger,
    collect_twal_measurement,
    collect_v2_lp_lock_gate,
)
from scanner.metf.rpc import RpcEvidence, RpcProtocolError
from scanner.metf.source_rebuild import AlternateAuthorityProfile
from scanner.metf.receipt_trie import block_header_hash, receipts_root


TOKEN = "0x" + "11" * 20
POOL = "0x" + "22" * 20
ALICE = "0x" + "33" * 20
BOB = "0x" + "44" * 20
ZERO = "0x" + "00" * 20
WETH = "0x" + "55" * 20
STABLE = "0x" + "66" * 20
PRICE_POOL = "0x" + "77" * 20


def canonical_price_source() -> StablePriceSource:
    return StablePriceSource(
        pool=CANONICAL_USD_REFERENCE_POOL_ADDRESS_4663,
        pool_codehash=CANONICAL_USD_REFERENCE_POOL_CODEHASH_4663,
        stable_token=CANONICAL_USD_REFERENCE_STABLE_ADDRESS_4663,
        stable_token_codehash=CANONICAL_USD_REFERENCE_STABLE_CODEHASH_4663,
        stable_implementation=CANONICAL_USD_REFERENCE_STABLE_IMPLEMENTATION_ADDRESS_4663,
        stable_implementation_codehash=CANONICAL_USD_REFERENCE_STABLE_IMPLEMENTATION_CODEHASH_4663,
        weth=CANONICAL_USD_REFERENCE_WETH_ADDRESS_4663,
        weth_codehash=CANONICAL_USD_REFERENCE_WETH_CODEHASH_4663,
        factory=CANONICAL_USD_REFERENCE_FACTORY_ADDRESS_4663,
        factory_codehash=CANONICAL_USD_REFERENCE_FACTORY_CODEHASH_4663,
        fee=CANONICAL_USD_REFERENCE_FEE_4663,
        minimum_stable_reserve_raw=MINIMUM_USD_REFERENCE_STABLE_RESERVE_RAW_4663,
        minimum_active_liquidity=MINIMUM_USD_REFERENCE_ACTIVE_LIQUIDITY_4663,
    )


def topic_address(value: str) -> str:
    return "0x" + "00" * 12 + value[2:]


def word(value: int) -> str:
    return "0x" + value.to_bytes(32, "big").hex()


def evidence(method: str, params, result, block=20) -> RpcEvidence:
    request = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params}
    request_raw = json.dumps(request, sort_keys=True, separators=(",", ":")).encode()
    response = {"jsonrpc": "2.0", "id": 1, "result": result}
    raw = json.dumps(response, separators=(",", ":")).encode()
    return RpcEvidence(
        method=method,
        params=list(params),
        request=request,
        request_raw=request_raw,
        request_raw_sha256=hashlib.sha256(request_raw).hexdigest(),
        response=response,
        result=result,
        raw=raw,
        raw_sha256=hashlib.sha256(raw).hexdigest(),
        block_number=block,
    )


def transfer(block: int, index: int, sender: str, receiver: str, value: int):
    return {
        "address": TOKEN,
        "topics": [TRANSFER_TOPIC, topic_address(sender), topic_address(receiver)],
        "data": word(value),
        "blockNumber": hex(block),
        "transactionIndex": "0x0",
        "logIndex": hex(index),
        "transactionHash": "0x{:064x}".format(block * 100 + index),
        "blockHash": "0x{:064x}".format(block),
        "removed": False,
    }


class LedgerClient:
    def __init__(self):
        self.logs = [
            transfer(2, 0, ZERO, ALICE, 700),
            transfer(3, 0, ZERO, BOB, 300),
            transfer(12, 0, ALICE, POOL, 100),
        ]

    def eth_call(self, call):
        assert call == {"to": TOKEN, "data": TOTAL_SUPPLY_SELECTOR}
        return evidence("eth_call", [call, "0x14"], word(1_000))

    def get_logs(self, *, address, from_block, to_block, topics):
        assert address == TOKEN
        selected = [
            item
            for item in self.logs
            if from_block <= int(item["blockNumber"], 16) <= to_block
        ]
        params = [
            {
                "address": address,
                "fromBlock": hex(from_block),
                "toBlock": hex(to_block),
                "topics": topics,
            }
        ]
        return evidence("eth_getLogs", params, selected)


class LiveCollectorTest(unittest.TestCase):
    def setUp(self):
        self.archived = []

    def archive(self, item):
        digest = hashlib.sha256(item.archive_bytes()).hexdigest()
        self.archived.append(digest)
        return digest

    def test_complete_transfer_pagination_reconciles_supply(self) -> None:
        ledger = collect_transfer_ledger(
            LedgerClient(),
            self.archive,
            token=TOKEN,
            snapshot_block=20,
            chunk_size=10,
        )
        self.assertEqual(ledger.first_transfer_block, 2)
        self.assertEqual(ledger.balances, {ALICE: 600, BOB: 300, POOL: 100})
        self.assertEqual(len(ledger.evidence_sha256), 3)

        gate = collect_holder_gate(
            ledger=ledger,
            max_share_bps=7_000,
            proven_pool=POOL,
            pool_codehash="0x" + "55" * 32,
            pool_classification_evidence_sha256="66" * 32,
        )
        self.assertEqual(gate.status, GateStatus.PASS)
        self.assertIn("6666 bps", gate.detail)

    def test_duplicate_or_underflowed_transfer_history_is_unknown(self) -> None:
        client = LedgerClient()
        client.logs.insert(1, dict(client.logs[0]))
        with self.assertRaises(CollectorUnknown):
            collect_transfer_ledger(
                client,
                self.archive,
                token=TOKEN,
                snapshot_block=20,
                chunk_size=20,
            )

        client = LedgerClient()
        client.logs[0] = transfer(2, 0, ALICE, BOB, 1)
        with self.assertRaisesRegex(CollectorUnknown, "underflows"):
            collect_transfer_ledger(
                client,
                self.archive,
                token=TOKEN,
                snapshot_block=20,
                chunk_size=20,
            )

    def test_provider_range_error_is_bisected_without_skipping_blocks(self) -> None:
        class Limited(LedgerClient):
            def get_logs(self, *, address, from_block, to_block, topics):
                if to_block - from_block + 1 > 10:
                    raise RpcProtocolError("provider range limit")
                return super().get_logs(
                    address=address,
                    from_block=from_block,
                    to_block=to_block,
                    topics=topics,
                )

        ledger = collect_transfer_ledger(
            Limited(),
            self.archive,
            token=TOKEN,
            snapshot_block=20,
            chunk_size=20,
        )
        self.assertEqual(ledger.balances, {ALICE: 600, BOB: 300, POOL: 100})

    def test_age_uses_receipt_trie_factory_event_not_old_token_transfer(self) -> None:
        ledger = collect_transfer_ledger(
            LedgerClient(),
            self.archive,
            token=TOKEN,
            snapshot_block=20,
            chunk_size=20,
        )

        self.assertEqual(ledger.first_transfer_block, 2)

        factory = "0x" + "88" * 20
        token0, token1 = sorted((TOKEN, WETH))
        topics = [
            V3_POOL_CREATED_TOPIC,
            topic_address(token0),
            topic_address(token1),
            word(10_000),
        ]
        creation_log = {
            "address": factory,
            "topics": topics,
            "data": word(60) + word(int(POOL, 16))[2:],
            "blockNumber": "0xf",
            "transactionHash": "0x" + "99" * 32,
            "transactionIndex": "0x0",
            "blockHash": "0x" + "00" * 32,
            "logIndex": "0x0",
            "removed": False,
        }
        receipt = {
            "type": "0x2",
            "status": "0x1",
            "cumulativeGasUsed": "0x5208",
            "logsBloom": "0x" + "00" * 256,
            "transactionIndex": "0x0",
            "blockNumber": "0xf",
            "blockHash": "0x" + "00" * 32,
            "transactionHash": creation_log["transactionHash"],
            "logs": [dict(creation_log)],
        }
        block = {
            "parentHash": "0x" + "01" * 32,
            "sha3Uncles": "0x" + "02" * 32,
            "miner": "0x" + "03" * 20,
            "stateRoot": "0x" + "04" * 32,
            "transactionsRoot": "0x" + "05" * 32,
            "receiptsRoot": receipts_root([receipt]),
            "logsBloom": "0x" + "00" * 256,
            "difficulty": "0x1",
            "number": "0xf",
            "gasLimit": "0x100000",
            "gasUsed": "0x5208",
            "timestamp": hex(1_500),
            "extraData": "0x",
            "mixHash": "0x" + "06" * 32,
            "nonce": "0x" + "00" * 8,
            "baseFeePerGas": "0x1",
        }
        block["hash"] = block_header_hash(block)
        creation_log["blockHash"] = block["hash"]
        receipt["blockHash"] = block["hash"]
        receipt["logs"] = [dict(creation_log)]

        class Blocks:
            def get_logs(_self, *, address, from_block, to_block, topics):
                self.assertEqual(address, factory)
                params = [{
                    "address": address,
                    "fromBlock": hex(from_block),
                    "toBlock": hex(to_block),
                    "topics": topics,
                }]
                return evidence("eth_getLogs", params, [creation_log])

            def get_block(_self, number):
                return evidence(
                    "eth_getBlockByNumber", [hex(number), False], block, number
                )

            def get_block_receipts(_self, number):
                return evidence(
                    "eth_getBlockReceipts", [hex(number)], [receipt], number
                )

        gate = collect_pool_age_gate(
            Blocks(),
            self.archive,
            token=TOKEN,
            pool=POOL,
            factory=factory,
            venue="v3",
            fee=10_000,
            weth=WETH,
            snapshot_block=20,
            snapshot_timestamp=2_000,
            minimum_age_seconds=800,
        )
        self.assertEqual(gate.status, GateStatus.FAIL)
        self.assertIn("block 15", gate.detail)

    def test_standard_proxy_slot_fails_and_empty_slots_stay_unknown(self) -> None:
        class Storage:
            def get_proof(_self, address, slots):
                return evidence(
                    "eth_getProof", [address, slots, "0x14"], {"proof": True}
                )

        slots = {
            EIP1967_IMPLEMENTATION_SLOT: 0,
            "0xb53127684a568b3173ae13b9f8a6016e243e63b6e8ee1178d6a717850b5d6103": 0,
            "0xa3f0ad74e5423aebfd80d3ef4346578335a9a72aeaee59ff6cb3582b35133d50": 0,
        }
        with patch(
            "scanner.metf.live_collectors.verify_storage_proofs",
            return_value=dict(slots, **{EIP1967_IMPLEMENTATION_SLOT: 1}),
        ):
            self.assertEqual(
                collect_admin_code_freeze_gate(
                    Storage(),
                    self.archive,
                    token=TOKEN,
                    state_root="0x" + "aa" * 32,
                ).status,
                GateStatus.FAIL,
            )
        with patch(
            "scanner.metf.live_collectors.verify_storage_proofs",
            return_value=slots,
        ):
            gate = collect_admin_code_freeze_gate(
                Storage(),
                self.archive,
                token=TOKEN,
                state_root="0x" + "aa" * 32,
            )
        self.assertEqual(gate.status, GateStatus.UNKNOWN)
        self.assertIn("independently rebuilt", gate.detail)

    def test_nonzero_source_derived_tax_wallet_is_hard_admin_fail(self) -> None:
        class Storage:
            def get_proof(_self, address, slots):
                return evidence(
                    "eth_getProof", [address, slots, "0x14"], {"proof": True}
                )

        alternate = AlternateAuthorityProfile(
            role="taxWallet",
            slot="0x" + "00" * 31 + "0a",
            offset=0,
            mutators=("setTaxes", "setSwapEnabled"),
        )
        values = {
            EIP1967_IMPLEMENTATION_SLOT: 0,
            "0xb53127684a568b3173ae13b9f8a6016e243e63b6e8ee1178d6a717850b5d6103": 0,
            "0xa3f0ad74e5423aebfd80d3ef4346578335a9a72aeaee59ff6cb3582b35133d50": 0,
            alternate.slot: int(ALICE, 16),
        }
        with patch(
            "scanner.metf.live_collectors.verify_storage_proofs",
            return_value=values,
        ):
            gate = collect_admin_code_freeze_gate(
                Storage(),
                self.archive,
                token=TOKEN,
                state_root="0x" + "aa" * 32,
                alternate_authorities=(alternate,),
                source_evidence_sha256=("bb" * 32,),
            )
        self.assertEqual(gate.status, GateStatus.FAIL)
        self.assertIn("taxWallet", gate.detail)

    def test_noxa_runtime_semantics_plus_route_replay_can_pass_admin_gate(self) -> None:
        class Storage:
            def get_proof(_self, address, slots):
                return evidence(
                    "eth_getProof", [address, slots, "0x14"], {"proof": True}
                )

        empty_proxy_slots = {
            EIP1967_IMPLEMENTATION_SLOT: 0,
            EIP1967_ADMIN_SLOT: 0,
            EIP1967_BEACON_SLOT: 0,
        }
        route = GateResult(
            "route_roundtrip",
            GateStatus.PASS,
            "pinned roundtrip",
            ("22" * 32,),
            EvidenceOrigin.SCANNER_COLLECTOR,
        )
        with patch(
            "scanner.metf.live_collectors.verify_storage_proofs",
            return_value=empty_proxy_slots,
        ):
            gate = collect_admin_code_freeze_gate(
                Storage(),
                self.archive,
                token=TOKEN,
                state_root="0x" + "aa" * 32,
                source_evidence_sha256=("11" * 32,),
                route_replay_gate=route,
                runtime_semantics_verified=True,
            )

        self.assertEqual(gate.status, GateStatus.PASS)
        self.assertEqual(gate.origin, EvidenceOrigin.SCANNER_COLLECTOR)
        self.assertIn("only ERC20 storage writers", gate.detail)

    def test_unproven_v2_custody_and_valuation_remain_unknown(self) -> None:
        with patch(
            "scanner.metf.live_collectors._validate_canonical_price_source",
            return_value=("55" * 32,),
        ):
            gate = collect_v2_lp_lock_gate(
                object(),
                lambda _item: "55" * 32,
                token=TOKEN,
                pool=POOL,
                weth=WETH,
                price_source=canonical_price_source(),
                snapshot_block=20,
                state_root="0x" + "aa" * 32,
                minimum_locked_usd_micros=150_000_000_000,
            )
        self.assertEqual(gate.status, GateStatus.UNKNOWN)
        self.assertIn("not stateRoot-proven", gate.detail)
        self.assertEqual(gate.origin.value, "scanner-collector")


class ContinuityCollectorTest(unittest.TestCase):
    # 2026-07-10 12:00 UTC with one block per hour from 2026-07-01 00:00.
    BASE = 1_783_814_400
    SNAPSHOT_BLOCK = 228
    SNAPSHOT_TIMESTAMP = BASE + SNAPSHOT_BLOCK * 3_600

    class Client:
        def get_block(self, number):
            result = {
                "number": hex(number),
                "hash": "0x{:064x}".format(number + 1),
                "parentHash": "0x{:064x}".format(number),
                "stateRoot": "0x" + "77" * 32,
                "timestamp": hex(ContinuityCollectorTest.BASE + number * 3_600),
            }
            return evidence(
                "eth_getBlockByNumber", [hex(number), False], result, number
            )

        def get_logs(self, *, address, from_block, to_block, topics):
            block = from_block
            result = [
                {
                    "address": POOL,
                    "topics": [V3_SWAP_TOPIC],
                    "data": "0x",
                    "blockNumber": hex(block),
                    "transactionIndex": "0x0",
                    "logIndex": "0x0",
                    "transactionHash": "0x{:064x}".format(block + 1000),
                    "blockHash": "0x{:064x}".format(block + 1),
                    "removed": False,
                }
            ]
            params = [
                {
                    "address": address,
                    "fromBlock": hex(from_block),
                    "toBlock": hex(to_block),
                    "topics": topics,
                }
            ]
            return evidence(
                "eth_getLogs",
                params,
                result,
                ContinuityCollectorTest.SNAPSHOT_BLOCK,
            )

    def test_each_utc_day_is_covered_by_onchain_swap_logs(self) -> None:
        archived = []

        def archive(item):
            digest = hashlib.sha256(item.archive_bytes()).hexdigest()
            archived.append(digest)
            return digest

        gate = collect_trading_continuity_gate(
            self.Client(),
            archive,
            pool=POOL,
            venue="v3",
            snapshot_block=self.SNAPSHOT_BLOCK,
            snapshot_timestamp=self.SNAPSHOT_TIMESTAMP,
            minimum_days=3,
            chunk_size=100,
        )
        self.assertEqual(gate.status, GateStatus.PASS)
        self.assertTrue(gate.evidence_sha256)


class TwalCollectorTest(unittest.TestCase):
    BASE = 1_783_814_400
    SNAPSHOT_BLOCK = 200
    SNAPSHOT_TIMESTAMP = BASE + SNAPSHOT_BLOCK * 60

    class Client:
        def get_block(self, number):
            result = {
                "number": hex(number),
                "hash": "0x{:064x}".format(number + 1),
                "parentHash": "0x{:064x}".format(number),
                "stateRoot": "0x" + "77" * 32,
                "timestamp": hex(TwalCollectorTest.BASE + number * 60),
            }
            return evidence(
                "eth_getBlockByNumber", [hex(number), False], result, number
            )

        def eth_call_at(self, call, block_number):
            target = call["to"]
            selector = call["data"][:10]
            if selector == TOKEN0_SELECTOR:
                value = TOKEN if target == POOL else STABLE
                result = word(int(value, 16))
            elif selector == TOKEN1_SELECTOR:
                result = word(int(WETH, 16))
            elif selector == BALANCE_OF_SELECTOR:
                result = word(100 * 10**18)
            elif selector == SLOT0_SELECTOR:
                if target == POOL:
                    sqrt_price = 1 << 96
                else:
                    # token1 raw WETH per token0 raw USDG = 5e8 at $2,000/ETH.
                    sqrt_price = math.isqrt(500_000_000 * (1 << 192))
                result = word(sqrt_price) + word(0)[2:] * 6
            else:
                raise AssertionError("unexpected call {}".format(call))
            return evidence(
                "eth_call", [call, hex(block_number)], result, block_number
            )

    def test_sparse_samples_never_promote_twal_to_pass(self) -> None:
        archived = []

        def archive(item):
            digest = hashlib.sha256(item.archive_bytes()).hexdigest()
            archived.append(digest)
            return digest

        with patch(
            "scanner.metf.live_collectors._validate_canonical_price_source",
            return_value=("66" * 32,),
        ), patch(
            "scanner.metf.live_collectors._prove_v3_oracle_coverage",
            side_effect=(
                V3OracleCoverage(1, 2, 32_724, False, ("67" * 32,)),
                V3OracleCoverage(1, 2, 11_780, False, ("68" * 32,)),
            ),
        ):
            measurement = collect_twal_measurement(
                self.Client(),
                archive,
                token=TOKEN,
                pool=POOL,
                pool_codehash="0xf54b18fdd4021731542b67112c0f0e745ca7ed610df17dae69a13b06dddf92f8",
                venue="v3",
                weth=WETH,
                price_source=canonical_price_source(),
                snapshot_block=self.SNAPSHOT_BLOCK,
                state_root="0x" + "aa" * 32,
                snapshot_timestamp=self.SNAPSHOT_TIMESTAMP,
                minimum_twal_usd_micros=150_000_000_000,
                minimum_observation_seconds=3_600,
                maximum_sample_gap_seconds=600,
            )
        self.assertEqual(measurement.gate.status, GateStatus.UNKNOWN)
        self.assertIsNone(measurement.twal24h_wei)
        self.assertIsNone(measurement.twal24h_usd_micros)
        self.assertEqual(measurement.observation_seconds, 0)
        self.assertEqual(measurement.sample_count, 0)
        self.assertIn("stateRoot-proven Uniswap-v3 oracle history", measurement.gate.detail)
        self.assertIn("32724s", measurement.gate.detail)
        self.assertIn("11780s", measurement.gate.detail)
        self.assertTrue(measurement.gate.evidence_sha256)

    def test_arbitrary_reference_pool_cannot_inflate_twal(self) -> None:
        source = canonical_price_source()
        forged = StablePriceSource(
            **{**source.__dict__, "pool": PRICE_POOL}
        )
        with self.assertRaisesRegex(CollectorUnknown, "canonical USD reference"):
            collect_twal_measurement(
                object(),
                lambda _item: "77" * 32,
                token=TOKEN,
                pool=POOL,
                pool_codehash="0xf54b18fdd4021731542b67112c0f0e745ca7ed610df17dae69a13b06dddf92f8",
                venue="v3",
                weth=WETH,
                price_source=forged,
                snapshot_block=self.SNAPSHOT_BLOCK,
                state_root="0x" + "aa" * 32,
                snapshot_timestamp=self.SNAPSHOT_TIMESTAMP,
                minimum_twal_usd_micros=1,
                minimum_observation_seconds=3_600,
                maximum_sample_gap_seconds=600,
            )


if __name__ == "__main__":
    unittest.main()
