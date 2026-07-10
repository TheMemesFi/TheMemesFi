from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any, Dict


BASKET = (
    ("CASHCAT", "0x020bfc650a365f8bb26819deaabf3e21291018b4"),
    ("DIH", "0x17bb0c898254406b1ea2e8e99b0c263e26c9e4a4"),
    ("ARROW", "0xf2915d1e3c1b0c769d0c756ec43f1c1f6c99cd03"),
    ("MARIAN", "0x01637b14b7378b99de75a64d50656d98488d9a4d"),
    ("4663", "0xd4052415613b34af236024b895574c467f65b6dd"),
)
DEPLOYMENT_COMMIT = "a" * 40
EVIDENCE_COMMIT = "b" * 40
COMMIT = DEPLOYMENT_COMMIT
ROUTE_HASH = "0x" + "ef" * 32
RUNTIME = "0x6000"
RUNTIME_HASH = "0x07ad118d6cc8642c86c03827f276d8b791a65e5c99a3845faf186be720a1455d"
ZERO_ADDRESS = "0x" + "00" * 20


def address(number: int) -> str:
    return "0x{:040x}".format(number)


def hash32(byte: int) -> str:
    return "0x" + ("{:02x}".format(byte) * 32)


PROJECT_KEYS = (
    "metf",
    "basketVault",
    "zapRouter",
    "feeCollector",
    "feeHook",
    "genesisEscrow",
    "liquiditySeedEscrow",
    "liquidityLock",
)
INFRASTRUCTURE_KEYS = (
    "poolManager",
    "positionManager",
    "universalRouter",
    "quoter",
    "permit2",
)


class AdmissionInputFixture:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.config_path = root / "config" / "admission-4663.json"
        self.route_path = root / "config" / "chains" / "4663.json"
        self.deployment_path = root / "deployments" / "4663" / "deployment.json"
        self.project_addresses = {
            key: address(0x100 + index) for index, key in enumerate(PROJECT_KEYS)
        }
        self.infrastructure_addresses = {
            key: address(0x200 + index) for index, key in enumerate(INFRASTRUCTURE_KEYS)
        }
        self.library_addresses = {
            "genesisSystemValidation": address(0x300),
            "genesisVerification": address(0x301),
            "liquiditySeedValidation": address(0x302),
        }
        self.library_address = self.library_addresses["liquiditySeedValidation"]
        self.pool_addresses = [address(0x400 + index) for index in range(5)]
        self.weth_address = address(0x700)
        self.venue_routers = {"v2": address(0x501), "v3": address(0x500)}
        self.venue_factories = {"v2": address(0x601), "v3": address(0x600)}
        self.router_addresses = [
            self.venue_routers["v2" if index == 2 else "v3"] for index in range(5)
        ]
        self.route_payload = self._route_payload()
        self.deployment_payload = self._deployment_payload()
        self.input_payload: Dict[str, Any] = {}
        self._write_all()

    def _contract(self, key: str) -> Dict[str, Any]:
        return {
            "address": self.project_addresses[key],
            "codehash": RUNTIME_HASH,
            "deploymentTx": hash32(0x40 + PROJECT_KEYS.index(key)),
            "sourceVerificationUrl": "https://explorer.example/address/{}?tab=contract".format(
                self.project_addresses[key]
            ),
        }

    def _deployment_payload(self) -> Dict[str, Any]:
        return {
            "receiptType": "metf.phase0.deployment",
            "schemaVersion": 1,
            "chainId": 4663,
            "networkName": "Robinhood Chain",
            "gitCommit": DEPLOYMENT_COMMIT,
            "sourceManifest": {
                "gitCommit": DEPLOYMENT_COMMIT,
                "contractsTree": "c" * 40,
                "dependenciesLockSha256": "11" * 32,
                "foundryTomlSha256": "22" * 32,
            },
            "compiler": {"version": "0.8.26", "evmVersion": "cancun"},
            "deploymentBlock": {
                "number": 12_000,
                "hash": hash32(0x12),
                "timestamp": 1_800_000_000,
            },
            "contracts": {key: self._contract(key) for key in PROJECT_KEYS},
            "libraries": {
                key: {"address": library_address, "codehash": RUNTIME_HASH}
                for key, library_address in self.library_addresses.items()
            },
            "tokens": [
                {"symbol": symbol, "address": token, "decimals": 18}
                for symbol, token in BASKET
            ],
            "routeHash": ROUTE_HASH,
            "canonicalPoolKey": {
                "currency0": ZERO_ADDRESS,
                "currency1": self.project_addresses["metf"],
                "fee": 3000,
                "tickSpacing": 60,
                "hooks": self.project_addresses["feeHook"],
                "poolId": hash32(0x55),
            },
            "infrastructure": {
                key: {
                    "address": self.infrastructure_addresses[key],
                    "codehash": RUNTIME_HASH,
                }
                for key in INFRASTRUCTURE_KEYS
            },
            "quoteService": {"endpoint": "https://quotes.example/v1/quote"},
            "explorerBaseUrl": "https://explorer.example",
        }

    def _route_payload(self) -> Dict[str, Any]:
        tokens = []
        for index, (symbol, token) in enumerate(BASKET):
            venue = "v2" if index == 2 else "v3"
            tokens.append(
                {
                    "index": index,
                    "symbol": symbol,
                    "address": token,
                    "decimals": 18,
                    "tokenCodehash": RUNTIME_HASH,
                    "pool": self.pool_addresses[index],
                    "router": self.router_addresses[index],
                    "route": {
                        "venue": venue,
                        "router": self.router_addresses[index],
                        "factory": self.venue_factories[venue],
                        "pool": self.pool_addresses[index],
                        "fee": 0 if venue == "v2" else 10_000,
                        "poolCodehash": RUNTIME_HASH,
                        "routerCodehash": RUNTIME_HASH,
                        "factoryCodehash": RUNTIME_HASH,
                    },
                }
            )
        return {
            "schemaVersion": 1,
            "manifestType": "metf.phase0.predeployment-route-candidate",
            "chainId": 4663,
            "chainName": "Robinhood Chain",
            "rpcUrl": "https://rpc.example",
            "routeHashStatus": "pending-task10-deployment-graph",
            "infrastructure": {
                "weth": {"address": self.weth_address, "codehash": RUNTIME_HASH},
                "v2": {
                    "router": self.venue_routers["v2"],
                    "routerCodehash": RUNTIME_HASH,
                    "factory": self.venue_factories["v2"],
                    "factoryCodehash": RUNTIME_HASH,
                },
                "v3": {
                    "router": self.venue_routers["v3"],
                    "routerCodehash": RUNTIME_HASH,
                    "factory": self.venue_factories["v3"],
                    "factoryCodehash": RUNTIME_HASH,
                },
                "v4": {
                    **dict(self.infrastructure_addresses),
                    **{
                        "{}Codehash".format(key): RUNTIME_HASH
                        for key in self.infrastructure_addresses
                    },
                },
            },
            "tokens": tokens,
        }

    @staticmethod
    def _write_json(path: Path, value: Dict[str, Any]) -> bytes:
        path.parent.mkdir(parents=True, exist_ok=True)
        raw = (json.dumps(value, sort_keys=True, indent=2) + "\n").encode()
        path.write_bytes(raw)
        return raw

    def _write_all(self) -> None:
        route_raw = self._write_json(self.route_path, self.route_payload)
        deployment_raw = self._write_json(self.deployment_path, self.deployment_payload)
        self.input_payload = {
            "schemaVersion": 1,
            "manifestType": "metf.phase0.deployment-bound-admission-input",
            "chainId": 4663,
            "rpcUrl": "https://rpc.example",
            "deploymentReceipt": {
                "file": self.deployment_path.relative_to(self.root).as_posix(),
                "sha256": hashlib.sha256(deployment_raw).hexdigest(),
                "gitCommit": DEPLOYMENT_COMMIT,
            },
            "routeCandidateManifest": {
                "file": self.route_path.relative_to(self.root).as_posix(),
                "sha256": hashlib.sha256(route_raw).hexdigest(),
            },
            "policy": {
                "maximumRoundtripLossBps": 3000,
                "maxHolderShareBps": 1000,
                "minimumLockedUsdMicros": 150_000_000_000,
                "minimumTwalUsdMicros": 150_000_000_000,
                "minimumTwalObservationSeconds": 86_400,
                "maximumTwalSampleGapSeconds": 3_600,
                "minimumAgeSeconds": 432_000,
                "minimumContinuityDays": 5,
                "trustedLockerCodehashes": [],
            },
        }
        self._write_json(self.config_path, self.input_payload)

    def rewrite(self) -> None:
        self._write_all()

    def rewrite_input_only(self) -> None:
        self._write_json(self.config_path, self.input_payload)

    def provenance(self, clean: bool = True, omit: str = ""):
        from scanner.metf.admission_input import GitProvenance, GitSourceFacts

        tracked = {}
        for path in (self.config_path, self.route_path, self.deployment_path):
            relative = path.relative_to(self.root).as_posix()
            if relative != omit:
                tracked[relative] = hashlib.sha256(path.read_bytes()).hexdigest()
        return GitProvenance(
            commit=EVIDENCE_COMMIT,
            clean=clean,
            tracked_file_sha256=tracked,
            available_ancestor_commits=(DEPLOYMENT_COMMIT,),
            source_facts={
                DEPLOYMENT_COMMIT: GitSourceFacts(
                    contracts_tree="c" * 40,
                    dependencies_lock_sha256="11" * 32,
                    foundry_toml_sha256="22" * 32,
                )
            },
        )
