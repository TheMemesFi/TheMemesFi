from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from json_schema import JsonSchemaError, validate_json_schema
from hermetic_env import HermeticEnvironmentError
from scanner.metf.deployment_graph import GENESIS_STORAGE_SLOTS, ZAP_STORAGE_SLOTS
from scanner.metf.mpt import EMPTY_TRIE_ROOT
from scanner.metf.rpc import keccak256
from scanner.tests.helpers import SyntheticMpt, rlp_encode
from validate_public_deployment import (
    ASSERTION_CONFIRMED_TOPIC,
    MAINNET_V3_QUOTER_V2,
    LAUNCH_GATE_SOURCE_PATHS,
    OUTBOX_ADDRESSES,
    PROJECT_KEYS,
    SERVICE_ARTIFACT_PATHS,
    PublicDeploymentError,
    ROLLUP_ADDRESSES,
    SEND_ROOT_UPDATED_TOPIC,
    _git_blob,
    _service_evidence_identity,
    _validate_canonical_checkpoint,
    _validate_task10_state,
    validate_public_deployment,
    validate_public_deployment_candidate,
)


SCHEMA = ROOT / "release" / "public-deployment.schema.json"
COMMIT = "a" * 40
CHAIN_ID = 46630
EXPLORER = "https://explorer.testnet.chain.robinhood.com"


def address(number: int) -> str:
    return "0x{:040x}".format(number)


def hash32(number: int) -> str:
    return "0x{:064x}".format(number)


def sha(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


class PublicDeploymentValidationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        (self.root / "release").mkdir(parents=True)
        for schema_name in (
            "public-deployment.schema.json",
            "public-deployment-candidate.schema.json",
            "public-launch-attestation.schema.json",
        ):
            shutil.copyfile(ROOT / "release" / schema_name, self.root / "release" / schema_name)
        for relative in LAUNCH_GATE_SOURCE_PATHS:
            source = ROOT / relative
            target = self.root / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            if not target.exists():
                shutil.copyfile(source, target)
        self.evidence_root = self.root / "release" / "evidence" / str(CHAIN_ID) / COMMIT
        self.evidence_root.mkdir(parents=True)
        self.public_path = self.root / "public.json"
        self.service_artifact = self._prepare_service_artifact()
        self.task10 = self._task10()
        self.checkpoint_material = self._checkpoint_material()
        self.build_info = {"solcVersion": "0.8.26", "input": {"language": "Solidity"}}
        self.public = self._build_public()

    def tearDown(self) -> None:
        self.temporary.cleanup()

    def _write(self, name: str, value: object) -> tuple[str, str]:
        path = self.evidence_root / name
        raw = (json.dumps(value, sort_keys=True, separators=(",", ":")) + "\n").encode()
        path.write_bytes(raw)
        return path.relative_to(self.root).as_posix(), sha(raw)

    def _prepare_service_artifact(self) -> dict:
        files = []
        for index, relative in enumerate(SERVICE_ARTIFACT_PATHS):
            path = self.root / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            raw = "service-source-{}:{}\n".format(index, relative).encode()
            path.write_bytes(raw)
            files.append({"path": relative, "sha256": sha(raw)})
        return {"format": "metf.quote-service-artifact-v1", "files": files}

    def _task10(self) -> dict:
        contracts = {
            key: {
                "address": address(index + 1),
                "codehash": hash32(index + 1),
                "deploymentTx": hash32(index + 101),
                "explorerUrl": "{}/address/{}".format(EXPLORER, address(index + 1)),
                "sourceVerificationStatus": "pending-task18",
            }
            for index, key in enumerate(PROJECT_KEYS)
        }
        tokens = [
            {
                "index": index,
                "symbol": symbol,
                "address": address(index + 20),
                "decimals": 18,
                "totalSupply": 10**24,
                "tokenCodehash": hash32(index + 20),
            }
            for index, symbol in enumerate(("CASHCAT", "DIH", "ARROW", "MARIAN", "4663"))
        ]
        route_infrastructure = {
            key: {
                "address": address(index + 40),
                "codehash": hash32(index + 40),
            }
            for index, key in enumerate(("weth", "v2Router", "v2Factory", "v3Router", "v3Factory"))
        }
        routes = []
        for index, token in enumerate(tokens):
            venue = "v2" if index % 2 == 0 else "v3"
            routes.append(
                {
                    "index": index,
                    "token": token["address"],
                    "venue": venue,
                    "router": route_infrastructure["v2Router" if venue == "v2" else "v3Router"]["address"],
                    "factory": route_infrastructure["v2Factory" if venue == "v2" else "v3Factory"]["address"],
                    "pool": address(index + 50),
                    "fee": 0 if venue == "v2" else 3000,
                    "poolCodehash": hash32(index + 50),
                }
            )
        infrastructure = {
            key: {"address": address(index + 70), "codehash": hash32(index + 70)}
            for index, key in enumerate(("poolManager", "positionManager", "universalRouter", "quoter", "permit2"))
        }
        return {
            "receiptType": "metf.phase0.deployment",
            "schemaVersion": 1,
            "deploymentStatus": "untrusted-rpc-archive",
            "chainId": CHAIN_ID,
            "networkName": "Robinhood Chain Testnet",
            "gitCommit": COMMIT,
            "compiler": {
                "version": "0.8.26",
                "evmVersion": "cancun",
                "optimizer": {"enabled": True, "runs": 200},
                "viaIR": False,
            },
            "blockContext": {"kind": "finalization", "number": 100, "hash": hash32(100), "timestamp": 1_800_000_000},
            "contracts": contracts,
            "tokens": tokens,
            "routes": routes,
            "routeHash": hash32(90),
            "seedConfigHash": hash32(92),
            "requiredFounderNotional": 2_000,
            "canonicalPoolKey": {
                "currency0": address(0),
                "currency1": contracts["metf"]["address"],
                "fee": 3000,
                "tickSpacing": 60,
                "hooks": contracts["feeHook"]["address"],
                "poolId": hash32(91),
            },
            "infrastructure": infrastructure,
            "routeInfrastructure": route_infrastructure,
            "buildAttestation": {"status": "reconstructed-final"},
            "finalizationEvidence": {"trustStatus": "untrusted-remote-rpc"},
            "quoteService": {"status": "pending-task18", "endpoint": "", "serviceVersion": "", "evidenceSha256": ""},
            "explorerBaseUrl": EXPLORER,
        }

    @staticmethod
    def _storage_proof(trie: SyntheticMpt, values: dict[int, int], slots: tuple[str, ...]) -> list[dict]:
        rows = []
        for slot in slots:
            number = int(slot, 16)
            key = number.to_bytes(32, "big")
            rows.append(
                {
                    "key": hex(number),
                    "value": hex(values.get(number, 0)),
                    "proof": ["0x" + node.hex() for node in trie.proof(keccak256(key))],
                }
            )
        return rows

    def _checkpoint_material(self) -> dict:
        routes = self.task10["routes"]
        contracts = self.task10["contracts"]
        tokens = self.task10["tokens"]
        zap_values: dict[int, int] = {
            **{index: int(token["address"], 16) for index, token in enumerate(tokens)},
            15: 1 << 160,
            16: int(self.task10["routeHash"], 16),
        }
        for index, route in enumerate(routes):
            venue = 1 if route["venue"] == "v2" else 2
            zap_values[5 + index * 2] = venue | (int(route["pool"], 16) << 8) | (int(route["fee"]) << 168)
            zap_values[6 + index * 2] = int(route["poolCodehash"], 16)

        genesis_addresses = (
            contracts["basketVault"]["address"],
            contracts["metf"]["address"],
            contracts["zapRouter"]["address"],
            contracts["feeCollector"]["address"],
            contracts["feeHook"]["address"],
            contracts["liquiditySeedEscrow"]["address"],
            contracts["liquidityLock"]["address"],
            self.task10["infrastructure"]["positionManager"]["address"],
            self.task10["routeInfrastructure"]["weth"]["address"],
        )
        genesis_codehashes = (
            contracts["basketVault"]["codehash"],
            contracts["metf"]["codehash"],
            contracts["zapRouter"]["codehash"],
            contracts["feeCollector"]["codehash"],
            contracts["feeHook"]["codehash"],
            contracts["liquiditySeedEscrow"]["codehash"],
            contracts["liquidityLock"]["codehash"],
            self.task10["infrastructure"]["positionManager"]["codehash"],
            self.task10["routeInfrastructure"]["weth"]["codehash"],
        )
        genesis_values: dict[int, int] = {
            0: 1 << 168,
            **{1 + index: int(value, 16) for index, value in enumerate(genesis_addresses)},
            **{10 + index: int(value, 16) for index, value in enumerate(genesis_codehashes)},
            19: int(self.task10["routeHash"], 16),
            20: int(self.task10["seedConfigHash"], 16),
            21: self.task10["requiredFounderNotional"],
            **{22 + index: int(token["address"], 16) for index, token in enumerate(tokens)},
            27: sum((1 if route["venue"] == "v2" else 2) << (index * 8) for index, route in enumerate(routes)),
            **{28 + index: int(route["pool"], 16) for index, route in enumerate(routes)},
            **{33 + index: int(route["poolCodehash"], 16) for index, route in enumerate(routes)},
            38: int(any(route["venue"] == "v2" for route in routes)),
        }
        zap_trie = SyntheticMpt(
            {keccak256(slot.to_bytes(32, "big")): rlp_encode(value) for slot, value in zap_values.items()}
        )
        genesis_trie = SyntheticMpt(
            {keccak256(slot.to_bytes(32, "big")): rlp_encode(value) for slot, value in genesis_values.items()}
        )
        storage_roots = {
            "zapRouter": "0x" + zap_trie.root_hash.hex(),
            "genesisEscrow": "0x" + genesis_trie.root_hash.hex(),
        }
        underlying = {
            **deepcopy(self.task10["routeInfrastructure"]),
            "v3QuoterV2": {"address": address(60), "codehash": hash32(60)},
        }
        all_bindings = [
            *contracts.values(),
            *(
                {"address": token["address"], "codehash": token["tokenCodehash"]}
                for token in tokens
            ),
            *self.task10["infrastructure"].values(),
            *underlying.values(),
            *(
                {"address": route["pool"], "codehash": route["poolCodehash"]}
                for route in routes
            ),
        ]
        if len({row["address"].lower() for row in all_bindings}) != len(all_bindings):
            raise AssertionError("checkpoint fixture bindings must be unique")
        storage_roots_by_address = {
            contracts[key]["address"].lower(): value for key, value in storage_roots.items()
        }
        account_values = {}
        for row in all_bindings:
            storage_root = storage_roots_by_address.get(row["address"].lower(), EMPTY_TRIE_ROOT)
            account_values[keccak256(bytes.fromhex(row["address"][2:]))] = rlp_encode(
                [1, 0, bytes.fromhex(storage_root[2:]), bytes.fromhex(row["codehash"][2:])]
            )
        account_trie = SyntheticMpt(account_values)
        proofs_by_address = {}
        for row in all_bindings:
            row_address = row["address"].lower()
            storage_root = storage_roots_by_address.get(row_address, EMPTY_TRIE_ROOT)
            storage_proof: list[dict] = []
            if row_address == contracts["zapRouter"]["address"].lower():
                storage_proof = self._storage_proof(zap_trie, zap_values, ZAP_STORAGE_SLOTS)
            elif row_address == contracts["genesisEscrow"]["address"].lower():
                storage_proof = self._storage_proof(genesis_trie, genesis_values, GENESIS_STORAGE_SLOTS)
            proofs_by_address[row_address] = {
                "address": row["address"],
                "accountProof": [
                    "0x" + node.hex()
                    for node in account_trie.proof(keccak256(bytes.fromhex(row["address"][2:])))
                ],
                "balance": "0x0",
                "codeHash": row["codehash"],
                "nonce": "0x1",
                "storageHash": storage_root,
                "storageProof": storage_proof,
            }

        deployment_header = rlp_encode(
            [
                bytes.fromhex(hash32(191)[2:]),
                bytes.fromhex(hash32(192)[2:]),
                bytes.fromhex(address(193)[2:]),
                account_trie.root_hash,
                bytes.fromhex(hash32(194)[2:]),
                bytes.fromhex(hash32(195)[2:]),
                b"\x00" * 256,
                1,
                100,
                30_000_000,
                900_000,
                1_800_000_000,
                b"metf-deployment",
                bytes.fromhex(hash32(196)[2:]),
                b"\x00" * 8,
            ]
        )
        deployment_block_hash = "0x" + keccak256(deployment_header).hex()
        self.task10["blockContext"]["hash"] = deployment_block_hash
        header = rlp_encode(
            [
                bytes.fromhex(hash32(201)[2:]),
                bytes.fromhex(hash32(202)[2:]),
                bytes.fromhex(address(203)[2:]),
                account_trie.root_hash,
                bytes.fromhex(hash32(204)[2:]),
                bytes.fromhex(hash32(205)[2:]),
                b"\x00" * 256,
                1,
                105,
                30_000_000,
                1_000_000,
                1_800_000_050,
                b"metf-checkpoint",
                bytes.fromhex(hash32(206)[2:]),
                b"\x00" * 8,
            ]
        )
        block_hash = "0x" + keccak256(header).hex()
        return {
            "rawHeader": "0x" + header.hex(),
            "blockHash": block_hash,
            "deploymentRawHeader": "0x" + deployment_header.hex(),
            "deploymentBlockHash": deployment_block_hash,
            "stateRoot": "0x" + account_trie.root_hash.hex(),
            "underlying": underlying,
            "proofsByAddress": proofs_by_address,
        }

    def _build_public(self) -> dict:
        deployment_path, deployment_sha = self._write("deployment.json", self.task10)
        build_path, build_sha = self._write("build-info.json", self.build_info)

        def checkpoint_account(row: dict, *, codehash_key: str = "codehash") -> dict:
            return {
                "address": row["address"],
                "codehash": row[codehash_key],
                "proof": self.checkpoint_material["proofsByAddress"][row["address"].lower()],
            }

        blockscout_response = {
            "arbitrum": {
                "commitment_transaction": {
                    "hash": hash32(301),
                    "status": "finalized",
                    "timestamp": "2027-01-15T08:00:01.000000Z",
                },
                "confirmation_transaction": {
                    "hash": hash32(302),
                    "status": "finalized",
                    "timestamp": "2027-01-15T08:00:02.000000Z",
                },
                "send_root": hash32(303),
                "status": "Confirmed on base",
            },
            "hash": self.task10["blockContext"]["hash"],
            "height": 100,
            "is_pending_update": False,
            "timestamp": "2027-01-15T08:00:00.000000Z",
            "type": "block",
        }
        blockscout_path, blockscout_sha = self._write("blockscout-block-100.json", blockscout_response)
        l1_receipt_response = {
            "jsonrpc": "2.0",
            "id": 2,
            "result": {
                "blockHash": hash32(401),
                "blockNumber": "0x123",
                "contractAddress": None,
                "from": address(402),
                "logs": [
                    {
                        "address": OUTBOX_ADDRESSES[CHAIN_ID],
                        "topics": [
                            SEND_ROOT_UPDATED_TOPIC,
                            hash32(303),
                            self.checkpoint_material["blockHash"],
                        ],
                        "data": "0x",
                        "blockNumber": "0x123",
                        "transactionHash": hash32(302),
                        "blockHash": hash32(401),
                        "removed": False,
                    },
                    {
                        "address": ROLLUP_ADDRESSES[CHAIN_ID],
                        "topics": [ASSERTION_CONFIRMED_TOPIC, hash32(305)],
                        "data": "0x" + self.checkpoint_material["blockHash"][2:] + hash32(303)[2:],
                        "blockNumber": "0x123",
                        "transactionHash": hash32(302),
                        "blockHash": hash32(401),
                        "removed": False,
                    },
                ],
                "status": "0x1",
                "to": ROLLUP_ADDRESSES[CHAIN_ID],
                "transactionHash": hash32(302),
                "transactionIndex": "0x1",
                "type": "0x2",
            },
        }
        l1_receipt_path, l1_receipt_sha = self._write("l1-confirmation-receipt.json", l1_receipt_response)
        checkpoint = {
            "checkpointType": "metf.phase0.canonical-checkpoint",
            "schemaVersion": 1,
            "trustStatus": "blockscout-confirmed-mpt",
            "chainId": CHAIN_ID,
            "gitCommit": COMMIT,
            "deploymentReceiptSha256": deployment_sha,
            "explorerBlockUrl": "{}/block/105".format(EXPLORER),
            "blockscout": {
                "apiUrl": "{}/api/v2/blocks/100".format(EXPLORER),
                "observedAtUtc": "2027-01-15T08:00:03.000000Z",
                "response": {"path": blockscout_path, "sha256": blockscout_sha},
            },
            "l1Confirmation": {
                "chainId": 11_155_111,
                "transactionHash": hash32(302),
                "receipt": {"path": l1_receipt_path, "sha256": l1_receipt_sha},
            },
            "rawHeader": self.checkpoint_material["rawHeader"],
            "block": {
                "number": 105,
                "hash": self.checkpoint_material["blockHash"],
                "stateRoot": self.checkpoint_material["stateRoot"],
                "timestamp": 1_800_000_050,
            },
            "accounts": {
                "contracts": {
                    key: checkpoint_account(row) for key, row in self.task10["contracts"].items()
                },
                "tokens": [
                    {
                        "index": index,
                        "symbol": row["symbol"],
                        "account": checkpoint_account(row, codehash_key="tokenCodehash"),
                    }
                    for index, row in enumerate(self.task10["tokens"])
                ],
                "infrastructure": {
                    key: checkpoint_account(row) for key, row in self.task10["infrastructure"].items()
                },
                "underlyingInfrastructure": {
                    key: checkpoint_account(row) for key, row in self.checkpoint_material["underlying"].items()
                },
                "routePools": [
                    {
                        "index": index,
                        "token": row["token"],
                        "account": checkpoint_account(
                            {"address": row["pool"], "codehash": row["poolCodehash"]}
                        ),
                    }
                    for index, row in enumerate(self.task10["routes"])
                ],
            },
        }
        checkpoint_path, checkpoint_sha = self._write("canonical-checkpoint.json", checkpoint)
        contracts = {
            key: {
                "address": row["address"],
                "codehash": row["codehash"],
                "deploymentTx": row["deploymentTx"],
                "sourceVerificationUrl": "{}/address/{}?tab=contract".format(EXPLORER, row["address"]),
                "sourceVerificationStatus": "verified",
            }
            for key, row in self.task10["contracts"].items()
        }
        source = {
            "evidenceType": "metf.phase0.source-verification",
            "schemaVersion": 1,
            "status": "verified",
            "chainId": CHAIN_ID,
            "gitCommit": COMMIT,
            "deploymentReceiptSha256": deployment_sha,
            "buildInfoSha256": build_sha,
            "verificationBlock": {"number": 110, "hash": hash32(110), "timestamp": 1_800_000_100},
            "contracts": {
                key: {
                    "address": row["address"],
                    "codehash": row["codehash"],
                    "deploymentTx": row["deploymentTx"],
                    "sourceVerificationUrl": row["sourceVerificationUrl"],
                    "status": "verified",
                }
                for key, row in contracts.items()
            },
        }
        source_path, source_sha = self._write("source-verification.json", source)
        underlying = deepcopy(self.checkpoint_material["underlying"])
        service_artifact_sha = sha(json.dumps(self.service_artifact, sort_keys=True, separators=(",", ":")).encode())
        quote = {
            "evidenceType": "metf.phase0.quote-service",
            "schemaVersion": 1,
            "status": "verified-live",
            "chainId": CHAIN_ID,
            "gitCommit": COMMIT,
            "deploymentReceiptSha256": deployment_sha,
            "buildInfoSha256": build_sha,
            "canonicalCheckpointSha256": checkpoint_sha,
            "sourceVerificationSha256": source_sha,
            "endpoint": "https://thememeetf.com/api/quote",
            "serviceVersion": COMMIT,
            "serviceArtifactSha256": service_artifact_sha,
            "serviceArtifact": self.service_artifact,
            "routeHash": self.task10["routeHash"],
            "poolId": self.task10["canonicalPoolKey"]["poolId"],
            "underlyingInfrastructure": underlying,
            "gasPolicy": {
                "poolRouterOverhead": 280_000,
                "zapInBase": 850_000,
                "zapOutBase": 1_300_000,
                "v2Leg": 180_000,
            },
        }
        service_evidence_sha = _service_evidence_identity(quote)
        quote["serviceIdentitySha256"] = service_evidence_sha
        probe_request = {
            "schemaVersion": 1,
            "chainId": CHAIN_ID,
            "account": address(99),
            "action": "buy",
            "amountIn": "1000",
            "genesisState": 5,
            "degradedPoolExit": False,
            "routeHash": quote["routeHash"],
            "poolId": quote["poolId"],
            "serviceVersion": COMMIT,
            "serviceIdentitySha256": service_evidence_sha,
            "serviceArtifactSha256": service_artifact_sha,
        }
        costs = {
            "projectFee": "10",
            "lpFee": "3",
            "underlyingFees": "4",
            "priceImpact": "5",
            "gas": "6",
            "total": "28",
        }
        sell_costs = {
            "projectFee": "9",
            "lpFee": "0",
            "underlyingFees": "4",
            "priceImpact": "5",
            "gas": "6",
            "total": "24",
        }
        probe_response = {
            "schemaVersion": 1,
            "chainId": CHAIN_ID,
            "serviceVersion": COMMIT,
            "serviceIdentitySha256": service_evidence_sha,
            "serviceArtifactSha256": service_artifact_sha,
            "action": "buy",
            "amountIn": "1000",
            "routeHash": quote["routeHash"],
            "poolId": quote["poolId"],
            "quotedAtMs": 1_800_000_200_000,
            "blockNumber": "120",
            "blockHash": hash32(120),
            "routes": [
                {
                    "route": "pool",
                    "complete": True,
                    "expectedOutput": "950",
                    "minimumOutput": "921",
                    "costs": costs,
                    "failureBehavior": "The complete pool route reverts below its minimum.",
                    "execution": {"kind": "pool", "amountIn": "1000", "amountOutMinimum": "921", "value": "1000"},
                },
                {
                    "route": "zap",
                    "complete": True,
                    "expectedOutput": "940",
                    "minimumOutput": "911",
                    "costs": costs,
                    "failureBehavior": "The five-leg Zap route reverts atomically.",
                    "execution": {
                        "kind": "zapIn",
                        "ethSplits": ["198", "198", "198", "198", "198"],
                        "minTokenOut": ["1", "2", "3", "4", "5"],
                        "expectedTokenRefunds": ["0", "1", "0", "2", "0"],
                        "minShares": "911",
                        "value": "1000",
                    },
                },
            ],
            "market": {
                "indicativeNav": "100",
                "executableEthExit": "96",
                "executableEthExitIncludesProjectFee": True,
                "poolMarketPrice": "101",
                "premiumDiscountBps": 100,
                "basket": [
                    {"symbol": symbol, "amountPerMetf": str(index + 1), "startWeightBps": 2000, "currentWeightBps": 2000}
                    for index, symbol in enumerate(("CASHCAT", "DIH", "ARROW", "MARIAN", "4663"))
                ],
            },
        }
        self.live_probe_blocks = {}

        def probe(mode: str, request: dict, response: dict, number: int, timestamp: int) -> dict:
            mode_key, rpc_id = {
                "finalized-buy": ("finalizedBuy", 201),
                "recovery-sell": ("recoverySell", 202),
                "degraded-sell": ("degradedSell", 203),
            }[mode]
            block_header = rlp_encode(
                [
                    bytes.fromhex(hash32(1_000 + number)[2:]),
                    bytes.fromhex(hash32(2_000 + number)[2:]),
                    bytes.fromhex(address(3_000 + number)[2:]),
                    bytes.fromhex(hash32(4_000 + number)[2:]),
                    bytes.fromhex(hash32(5_000 + number)[2:]),
                    bytes.fromhex(hash32(6_000 + number)[2:]),
                    b"\x00" * 256,
                    1,
                    number,
                    30_000_000,
                    1_000_000,
                    timestamp,
                    b"metf-live-quote",
                    bytes.fromhex(hash32(7_000 + number)[2:]),
                    b"\x00" * 8,
                ]
            )
            block_hash = "0x" + keccak256(block_header).hex()
            block = {
                "parentHash": hash32(1_000 + number),
                "sha3Uncles": hash32(2_000 + number),
                "miner": address(3_000 + number),
                "stateRoot": hash32(4_000 + number),
                "transactionsRoot": hash32(5_000 + number),
                "receiptsRoot": hash32(6_000 + number),
                "logsBloom": "0x" + "00" * 256,
                "difficulty": "0x1",
                "number": hex(number),
                "gasLimit": hex(30_000_000),
                "gasUsed": hex(1_000_000),
                "timestamp": hex(timestamp),
                "extraData": "0x" + b"metf-live-quote".hex(),
                "mixHash": hash32(7_000 + number),
                "nonce": "0x" + "00" * 8,
                "hash": block_hash,
            }
            response["blockNumber"] = str(number)
            response["blockHash"] = block_hash
            response["quotedAtMs"] = timestamp * 1_000
            request_path, request_sha = self._write("quote-probe-{}-request.json".format(mode), request)
            response_path, response_sha = self._write("quote-probe-{}-response.json".format(mode), response)
            block_path, block_sha = self._write(
                "quote-probe-{}-l2-block.json".format(mode),
                {"jsonrpc": "2.0", "id": rpc_id, "result": block},
            )
            self.live_probe_blocks[mode_key] = {"path": block_path, "sha256": block_sha}
            return {
                "status": "passed",
                "observedBlock": {"number": number, "hash": block_hash, "timestamp": timestamp},
                "request": {"path": request_path, "sha256": request_sha},
                "response": {"path": response_path, "sha256": response_sha},
                "passedAtUtc": datetime.fromtimestamp(timestamp + 1, tz=timezone.utc).isoformat().replace("+00:00", "Z"),
            }

        recovery_request = deepcopy(probe_request)
        recovery_request.update({"action": "sellToETH", "genesisState": 7})
        recovery_response = deepcopy(probe_response)
        recovery_response.update({
            "action": "sellToETH",
            "routes": [{
                "route": "zap",
                "complete": True,
                "expectedOutput": "900",
                "minimumOutput": "873",
                "costs": sell_costs,
                "failureBehavior": "The five-leg Zap-out route reverts atomically.",
                "execution": {
                    "kind": "zapOut",
                    "shares": "1000",
                    "minEthPerLeg": ["1", "2", "3", "4", "5"],
                    "minTotalEth": "873",
                },
            }],
            "market": None,
        })
        degraded_request = deepcopy(recovery_request)
        degraded_request.update({"genesisState": None, "degradedPoolExit": True})
        degraded_request.pop("routeHash")
        degraded_response = deepcopy(recovery_response)
        degraded_response.pop("routeHash")
        degraded_response.update({
            "routes": [{
                "route": "pool",
                "complete": True,
                "expectedOutput": "900",
                "minimumOutput": "873",
                "costs": sell_costs,
                "failureBehavior": "The canonical pool exit reverts below its minimum.",
                "execution": {"kind": "pool", "amountIn": "1000", "amountOutMinimum": "873", "value": "0"},
            }],
        })
        quote["probes"] = {
            "finalizedBuy": probe("finalized-buy", probe_request, probe_response, 120, 1_800_000_200),
            "recoverySell": probe("recovery-sell", recovery_request, recovery_response, 121, 1_800_000_201),
            "degradedSell": probe("degraded-sell", degraded_request, degraded_response, 122, 1_800_000_202),
        }
        quote_path, quote_sha = self._write("quote-service.json", quote)
        candidate = {
            "receiptType": "metf.phase0.public-deployment-candidate",
            "schemaVersion": 1,
            "status": "launch-candidate",
            "chainId": CHAIN_ID,
            "networkName": self.task10["networkName"],
            "gitCommit": COMMIT,
            "compiler": {"version": "0.8.26", "evmVersion": "cancun"},
            "deploymentBlock": {
                "number": 100,
                "hash": self.task10["blockContext"]["hash"],
                "timestamp": 1_800_000_000,
            },
            "contracts": contracts,
            "tokens": [
                {
                    "index": row["index"],
                    "symbol": row["symbol"],
                    "address": row["address"],
                    "decimals": row["decimals"],
                    "codehash": row["tokenCodehash"],
                }
                for row in self.task10["tokens"]
            ],
            "routes": deepcopy(self.task10["routes"]),
            "routeHash": self.task10["routeHash"],
            "canonicalPoolKey": deepcopy(self.task10["canonicalPoolKey"]),
            "infrastructure": {
                key: {"address": row["address"], "codehash": row["codehash"]}
                for key, row in self.task10["infrastructure"].items()
            },
            "underlyingInfrastructure": underlying,
            "quoteService": {
                "status": "verified-live",
                "endpoint": quote["endpoint"],
                "serviceVersion": COMMIT,
                "serviceArtifactSha256": quote["serviceArtifactSha256"],
                "serviceIdentitySha256": service_evidence_sha,
                "gasPolicy": quote["gasPolicy"],
            },
            "evidence": {
                "deploymentReceipt": {"path": deployment_path, "sha256": deployment_sha},
                "buildInfo": {"path": build_path, "sha256": build_sha},
                "canonicalCheckpoint": {"path": checkpoint_path, "sha256": checkpoint_sha},
                "sourceVerification": {"path": source_path, "sha256": source_sha},
                "quoteService": {"path": quote_path, "sha256": quote_sha},
            },
            "explorerBaseUrl": EXPLORER,
        }
        candidate_relative, candidate_sha = self._write("public-deployment-candidate.json", candidate)
        self.candidate_path = self.root / candidate_relative
        live_checkpoint_relative, live_checkpoint_sha = self._write(
            "public-launch-live-checkpoint.json", checkpoint
        )
        gate_sources = []
        for relative in LAUNCH_GATE_SOURCE_PATHS:
            raw = (self.root / relative).read_bytes()
            gate_sources.append({"path": relative, "sha256": sha(raw)})
        live_challenge_sha = sha(
            (json.dumps(quote["probes"], sort_keys=True, separators=(",", ":")) + "\n").encode()
        )
        attestation = {
            "attestationType": "metf.phase0.public-launch-gate",
            "schemaVersion": 1,
            "status": "passed",
            "chainId": CHAIN_ID,
            "gitCommit": COMMIT,
            "startedAtUtc": datetime.fromtimestamp(1_800_000_200, tz=timezone.utc).isoformat().replace("+00:00", "Z"),
            "completedAtUtc": datetime.fromtimestamp(1_800_000_204, tz=timezone.utc).isoformat().replace("+00:00", "Z"),
            "candidateReceipt": {"path": candidate_relative, "sha256": candidate_sha},
            "candidateReceiptIdentitySha256": sha(
                json.dumps(candidate, sort_keys=True, separators=(",", ":")).encode()
            ),
            "canonicalCheckpoint": {"path": checkpoint_path, "sha256": checkpoint_sha},
            "liveCheckpoint": {"path": live_checkpoint_relative, "sha256": live_checkpoint_sha},
            "blockscoutResponse": checkpoint["blockscout"]["response"],
            "l1ConfirmationReceipt": checkpoint["l1Confirmation"]["receipt"],
            "liveChallengeSetSha256": live_challenge_sha,
            "liveProbes": deepcopy(quote["probes"]),
            "liveProbeBlocks": deepcopy(self.live_probe_blocks),
            "liveQuoteVerification": {
                "status": "passed",
                "challengeSetSha256": live_challenge_sha,
                "verifierSourceSha256": sha(
                    (self.root / "website" / "tests" / "live-quote-attestation.test.ts").read_bytes()
                ),
            },
            "gateSources": gate_sources,
        }
        attestation_path, attestation_sha = self._write("public-launch-attestation.json", attestation)
        public = deepcopy(candidate)
        public["receiptType"] = "metf.phase0.public-deployment"
        public["status"] = "verified-live"
        public["evidence"]["launchAttestation"] = {
            "path": attestation_path,
            "sha256": attestation_sha,
        }
        self.public_path.write_text(json.dumps(public), encoding="utf-8")
        return public

    def _save_public(self) -> None:
        self.public_path.write_text(json.dumps(self.public), encoding="utf-8")

    def _load_checkpoint(self) -> dict:
        path = self.root / self.public["evidence"]["canonicalCheckpoint"]["path"]
        return json.loads(path.read_text(encoding="utf-8"))

    def _validate_checkpoint(self, checkpoint: dict) -> None:
        _validate_canonical_checkpoint(
            checkpoint,
            public=self.public,
            task10=self.task10,
            deployment_sha=self.public["evidence"]["deploymentReceipt"]["sha256"],
            root=self.root.resolve(),
            reserved_paths={
                (self.root / reference["path"]).resolve() for reference in self.public["evidence"].values()
            },
        )

    def _rewrite_probe_response(self, mutate, mode: str = "finalizedBuy") -> None:
        quote_path = self.root / self.public["evidence"]["quoteService"]["path"]
        quote = json.loads(quote_path.read_text(encoding="utf-8"))
        response_path = self.root / quote["probes"][mode]["response"]["path"]
        response = json.loads(response_path.read_text(encoding="utf-8"))
        mutate(response)
        raw_response = (json.dumps(response, sort_keys=True, separators=(",", ":")) + "\n").encode()
        response_path.write_bytes(raw_response)
        quote["probes"][mode]["response"]["sha256"] = sha(raw_response)
        raw_quote = (json.dumps(quote, sort_keys=True, separators=(",", ":")) + "\n").encode()
        quote_path.write_bytes(raw_quote)
        self.public["evidence"]["quoteService"]["sha256"] = sha(raw_quote)
        self._save_public()

    def _validate(self) -> dict:
        with patch("validate_public_deployment._replay_task10") as replay, patch(
            "validate_public_deployment._git_blob",
            side_effect=lambda root, _commit, relative: (root / relative).read_bytes(),
        ):
            result = validate_public_deployment(self.public_path, repo_root=self.root)
        replay.assert_called_once()
        return result

    def _validate_candidate(self) -> dict:
        with patch("validate_public_deployment._replay_task10"), patch(
            "validate_public_deployment._git_blob",
            side_effect=lambda root, _commit, relative: (root / relative).read_bytes(),
        ):
            return validate_public_deployment_candidate(self.candidate_path, repo_root=self.root)

    def test_accepts_exact_content_addressed_live_receipt(self) -> None:
        result = self._validate()
        self.assertEqual(result["status"], "verified-live")
        self.assertEqual(len(result["contracts"]), 8)
        self.assertEqual(len(result["tokens"]), 5)
        self.assertEqual(len(result["routes"]), 5)

    def test_task10_receipt_cannot_masquerade_as_public(self) -> None:
        with self.assertRaises(JsonSchemaError):
            validate_json_schema(self.task10, self.root / "release" / SCHEMA.name)
        broken = deepcopy(self.public)
        broken["receiptType"] = "metf.phase0.deployment"
        self.public_path.write_text(json.dumps(broken), encoding="utf-8")
        with self.assertRaisesRegex(JsonSchemaError, "const mismatch|missing launchAttestation"):
            self._validate()

    def test_candidate_is_launch_ready_but_never_accepted_as_the_public_receipt(self) -> None:
        candidate = self._validate_candidate()
        self.assertEqual(candidate["status"], "launch-candidate")
        with self.assertRaisesRegex(JsonSchemaError, "const mismatch|missing launchAttestation"):
            with patch("validate_public_deployment._replay_task10"), patch(
                "validate_public_deployment._git_blob",
                side_effect=lambda root, _commit, relative: (root / relative).read_bytes(),
            ):
                validate_public_deployment(self.candidate_path, repo_root=self.root)

        final_without_attestation = deepcopy(self.public)
        del final_without_attestation["evidence"]["launchAttestation"]
        self.public_path.write_text(json.dumps(final_without_attestation), encoding="utf-8")
        with self.assertRaisesRegex(JsonSchemaError, "missing launchAttestation"):
            self._validate()

    def test_rejects_rehashed_but_forged_launch_attestation(self) -> None:
        reference = self.public["evidence"]["launchAttestation"]
        path = self.root / reference["path"]
        attestation = json.loads(path.read_text(encoding="utf-8"))
        attestation["candidateReceiptIdentitySha256"] = "0" * 64
        raw = (json.dumps(attestation, sort_keys=True, separators=(",", ":")) + "\n").encode()
        path.write_bytes(raw)
        reference["sha256"] = sha(raw)
        self._save_public()
        with self.assertRaisesRegex(PublicDeploymentError, "semantic identity"):
            self._validate()

    def test_rejects_tampered_or_symlinked_evidence(self) -> None:
        deployment = self.root / self.public["evidence"]["deploymentReceipt"]["path"]
        deployment.write_bytes(deployment.read_bytes() + b" ")
        with self.assertRaisesRegex(PublicDeploymentError, "SHA-256 mismatch"):
            self._validate()

        self.public = self._build_public()
        source = self.root / self.public["evidence"]["sourceVerification"]["path"]
        target = source.with_suffix(".target")
        source.rename(target)
        source.symlink_to(target)
        with self.assertRaisesRegex(PublicDeploymentError, "symlinked"):
            self._validate()

    def test_rejects_non_live_markers_and_missing_graph_nodes(self) -> None:
        self.public["networkName"] = "fixture pending network"
        self._save_public()
        with self.assertRaisesRegex(PublicDeploymentError, "non-live marker"):
            self._validate()

        self.public = self._build_public()
        del self.public["contracts"]["feeHook"]
        self._save_public()
        with self.assertRaises(JsonSchemaError):
            self._validate()

        self.public = self._build_public()
        self.public["routes"].pop()
        self._save_public()
        with self.assertRaises(JsonSchemaError):
            self._validate()

    def test_rejects_route_token_and_underlying_infrastructure_drift(self) -> None:
        self.public["routes"][1]["token"] = self.public["tokens"][0]["address"]
        self._save_public()
        with self.assertRaisesRegex(PublicDeploymentError, "routes differ|route/token"):
            self._validate()

        self.public = self._build_public()
        self.public["underlyingInfrastructure"]["v2Factory"]["codehash"] = hash32(999)
        self._save_public()
        with self.assertRaisesRegex(PublicDeploymentError, "underlying v2Factory"):
            self._validate()

    def test_rejects_quote_and_source_identity_drift(self) -> None:
        self.public["quoteService"]["serviceVersion"] = "e" * 40
        self._save_public()
        with self.assertRaisesRegex(PublicDeploymentError, "quote service identity"):
            self._validate()

        self.public = self._build_public()
        self.public["contracts"]["metf"]["sourceVerificationUrl"] = (
            "{}/address/{}?tab=contract".format(EXPLORER, address(999))
        )
        self._save_public()
        with self.assertRaisesRegex(PublicDeploymentError, "source verification mismatch"):
            self._validate()

    def test_rejects_gas_policy_not_bound_to_quote_evidence(self) -> None:
        self.public["quoteService"]["gasPolicy"]["zapOutBase"] += 1
        self._save_public()
        with self.assertRaises((PublicDeploymentError, JsonSchemaError)):
            self._validate()

    def test_rejects_probe_artifact_tampering_and_semantic_forgery_after_rehash(self) -> None:
        quote_path = self.root / self.public["evidence"]["quoteService"]["path"]
        quote = json.loads(quote_path.read_text(encoding="utf-8"))
        response_path = self.root / quote["probes"]["finalizedBuy"]["response"]["path"]
        response_path.write_bytes(response_path.read_bytes() + b" ")
        with self.assertRaisesRegex(PublicDeploymentError, "quote probe .*response SHA-256 mismatch"):
            self._validate()

        mutations = (
            lambda response: response.__setitem__("quotedAtMs", response["quotedAtMs"] + 1),
            lambda response: response["routes"][0].__setitem__("minimumOutput", "920"),
            lambda response: response["routes"][1]["costs"].__setitem__("projectFee", "9"),
            lambda response: response.__setitem__("untrustedRpc", "https://attacker.invalid"),
        )
        patterns = ("timestamp", "incomplete or misordered", "total does not close|one percent", "must contain exactly")
        for mutation, pattern in zip(mutations, patterns):
            self.public = self._build_public()
            self._rewrite_probe_response(mutation)
            with self.assertRaisesRegex(PublicDeploymentError, pattern):
                self._validate()

    def test_rejects_service_source_drift_even_when_authored_hashes_are_unchanged(self) -> None:
        source = self.root / SERVICE_ARTIFACT_PATHS[0]
        source.write_bytes(source.read_bytes() + b"// drift\n")
        with self.assertRaisesRegex(PublicDeploymentError, "quote service source drift"):
            self._validate()

    def test_requires_live_evidence_for_recovery_and_degraded_modes(self) -> None:
        self._rewrite_probe_response(lambda response: response.__setitem__("market", {"fake": True}), "recoverySell")
        with self.assertRaisesRegex(PublicDeploymentError, "must not fabricate market telemetry"):
            self._validate()

    def test_checkpoint_requires_blockscout_finality_all_29_accounts_and_sealed_storage(self) -> None:
        checkpoint = self._load_checkpoint()
        response_path = self.root / checkpoint["blockscout"]["response"]["path"]
        response = json.loads(response_path.read_text(encoding="utf-8"))
        response["arbitrum"]["status"] = "Sent to base"
        response["arbitrum"]["confirmation_transaction"] = {"hash": None, "status": None, "timestamp": None}
        raw = (json.dumps(response, sort_keys=True, separators=(",", ":")) + "\n").encode()
        response_path.write_bytes(raw)
        checkpoint["blockscout"]["response"]["sha256"] = sha(raw)
        with self.assertRaisesRegex(PublicDeploymentError, "confirmation"):
            self._validate_checkpoint(checkpoint)

        self.public = self._build_public()
        checkpoint = self._load_checkpoint()
        l1_path = self.root / checkpoint["l1Confirmation"]["receipt"]["path"]
        l1_response = json.loads(l1_path.read_text(encoding="utf-8"))
        l1_response["result"]["status"] = "0x0"
        raw_l1 = (json.dumps(l1_response, sort_keys=True, separators=(",", ":")) + "\n").encode()
        l1_path.write_bytes(raw_l1)
        checkpoint["l1Confirmation"]["receipt"]["sha256"] = sha(raw_l1)
        with self.assertRaisesRegex(PublicDeploymentError, "did not succeed"):
            self._validate_checkpoint(checkpoint)

        self.public = self._build_public()
        checkpoint = self._load_checkpoint()
        l1_path = self.root / checkpoint["l1Confirmation"]["receipt"]["path"]
        l1_response = json.loads(l1_path.read_text(encoding="utf-8"))
        forged_confirmed_hash = hash32(999)
        l1_response["result"]["logs"][0]["topics"][2] = forged_confirmed_hash
        l1_response["result"]["logs"][1]["data"] = (
            "0x" + forged_confirmed_hash[2:] + hash32(303)[2:]
        )
        raw_l1 = (json.dumps(l1_response, sort_keys=True, separators=(",", ":")) + "\n").encode()
        l1_path.write_bytes(raw_l1)
        checkpoint["l1Confirmation"]["receipt"]["sha256"] = sha(raw_l1)
        with self.assertRaisesRegex(PublicDeploymentError, "header hash/state root mismatch"):
            self._validate_checkpoint(checkpoint)

        self.public = self._build_public()
        checkpoint = self._load_checkpoint()
        checkpoint["accounts"]["tokens"].pop()
        with self.assertRaisesRegex(PublicDeploymentError, "five token accounts"):
            self._validate_checkpoint(checkpoint)

        checkpoint = self._load_checkpoint()
        checkpoint["accounts"]["contracts"]["zapRouter"]["proof"]["storageProof"].pop()
        with self.assertRaisesRegex(PublicDeploymentError, "storage proof is incomplete"):
            self._validate_checkpoint(checkpoint)

        self.public = self._build_public()
        self._rewrite_probe_response(lambda response: response.__setitem__("routeHash", self.public["routeHash"]), "degradedSell")
        with self.assertRaisesRegex(PublicDeploymentError, "must contain exactly"):
            self._validate()

        self.public = self._build_public()
        quote_path = self.root / self.public["evidence"]["quoteService"]["path"]
        quote = json.loads(quote_path.read_text(encoding="utf-8"))
        quote["probes"]["finalizedBuy"]["passedAtUtc"] = "2027-01-15T08:03:35.001Z"
        raw_quote = (json.dumps(quote, sort_keys=True, separators=(",", ":")) + "\n").encode()
        quote_path.write_bytes(raw_quote)
        self.public["evidence"]["quoteService"]["sha256"] = sha(raw_quote)
        self._save_public()
        with self.assertRaisesRegex(PublicDeploymentError, "not bound to its block"):
            self._validate()

    def test_rejects_service_artifact_not_present_at_declared_service_version(self) -> None:
        with patch("validate_public_deployment._replay_task10"), patch(
            "validate_public_deployment._git_blob", return_value=b"different committed source"
        ):
            with self.assertRaisesRegex(PublicDeploymentError, "differs from serviceVersion"):
                validate_public_deployment(self.public_path, repo_root=self.root)

    def test_rejects_wrong_task10_state_before_replay(self) -> None:
        wrong = deepcopy(self.task10)
        wrong["deploymentStatus"] = "local-rehearsal"
        with self.assertRaisesRegex(PublicDeploymentError, "source-final remote archive"):
            _validate_task10_state(wrong)

    def test_mainnet_quoter_constant_is_the_official_bound_address(self) -> None:
        self.assertEqual(MAINNET_V3_QUOTER_V2, "0x33e885ed0ec9bf04ecfb19341582aadcb4c8a9e7")

    def test_git_source_replay_uses_closed_environment_and_absolute_binding(self) -> None:
        hostile = {"PATH": "/hostile/bin", "HOME": "/attacker", "GIT_CONFIG_GLOBAL": "/attacker/gitconfig"}
        completed = subprocess.CompletedProcess(("/trusted/bin/git", "show"), 0, stdout=b"committed", stderr=b"")
        with patch("validate_public_deployment.closed_environment", return_value=hostile), patch(
            "validate_public_deployment.bind_command",
            return_value=("/trusted/bin/git", "show", "{}:{}".format(COMMIT, SERVICE_ARTIFACT_PATHS[0])),
        ) as bind, patch("validate_public_deployment.subprocess.run", return_value=completed) as run:
            self.assertEqual(_git_blob(self.root, COMMIT, SERVICE_ARTIFACT_PATHS[0]), b"committed")
        bind.assert_called_once_with(
            ("git", "show", "{}:{}".format(COMMIT, SERVICE_ARTIFACT_PATHS[0])), hostile
        )
        self.assertEqual(run.call_args.args[0][0], "/trusted/bin/git")
        self.assertIs(run.call_args.kwargs["env"], hostile)

        with patch("validate_public_deployment.closed_environment", return_value=hostile), patch(
            "validate_public_deployment.bind_command", side_effect=HermeticEnvironmentError("missing")
        ):
            with self.assertRaisesRegex(PublicDeploymentError, "bound git executable"):
                _git_blob(self.root, COMMIT, SERVICE_ARTIFACT_PATHS[0])


if __name__ == "__main__":
    unittest.main()
