from __future__ import annotations

import base64
from contextlib import redirect_stderr
import hashlib
import io
import json
import platform
import shlex
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from scanner import scan as scanner_entrypoint
from scanner.metf import receipt as receipt_module
from scanner.metf.admission_input import InputValidationError, load_admission_input
from scanner.metf.cli import DeploymentGraphError, main as admission_main, run_admission_scan
from scanner.metf.receipt import (
    ContentAddressedBundleContext,
    ReceiptValidationError,
    validate_receipt_semantics,
)
from scanner.metf.rpc import HttpJsonTransport, PinnedRpcClient, RpcProtocolError, keccak256_hex
from scanner.tests.helpers import (
    AdmissionInputFixture,
    BASKET,
    DEPLOYMENT_COMMIT,
    EVIDENCE_COMMIT,
    ROUTE_HASH,
    RUNTIME,
    RUNTIME_HASH,
    ZERO_ADDRESS,
    address,
    hash32,
)


def word(value: int) -> str:
    return "{:064x}".format(value)


def address_word(value: str) -> str:
    return value[2:].rjust(64, "0")


def hash_word(value: str) -> str:
    return value[2:]


def validate_fixture_receipt(
    receipt: dict, fixture: AdmissionInputFixture, output: Path
) -> None:
    authoritative = load_admission_input(
        fixture.config_path,
        repo_root=fixture.root,
        expected_chain_id=4663,
        provenance=fixture.provenance(),
    )
    validate_receipt_semantics(
        receipt,
        evidence_root=output,
        bundle_context=ContentAddressedBundleContext(fixture.root, authoritative),
    )


class FakeTransport:
    SNAPSHOT = 12_345
    SNAPSHOT_HASH = "0x" + "ab" * 32
    CONFIRMATION_HASH = "0x" + "cd" * 32
    SNAPSHOT_TIMESTAMP = 1_783_645_200

    def __init__(self, fixture: AdmissionInputFixture) -> None:
        self.fixture = fixture
        self.payloads: list[dict] = []
        self.code_by_address: dict[str, str] = {}
        self.proof_hash_by_address: dict[str, str] = {}
        self.snapshot_reads = 0
        self.change_snapshot_on_second_read = False
        self.bad_confirmation_parent = False
        self.graph: dict[str, object] = {
            "zapStoredRouteHash": ROUTE_HASH,
            "zapComputedRouteHash": ROUTE_HASH,
            "routesFinalized": True,
            "zapSetupAuthority": ZERO_ADDRESS,
            "zapGenesis": fixture.project_addresses["genesisEscrow"],
            "zapBasket": [token for _, token in BASKET],
            "genesisRouteHash": ROUTE_HASH,
            "genesisSetupAuthority": ZERO_ADDRESS,
            "genesisZap": fixture.project_addresses["zapRouter"],
            "genesisBasket": [token for _, token in BASKET],
            "systemConfigured": True,
            "weth": fixture.weth_address,
            "v2Router": fixture.venue_routers["v2"],
            "v2Factory": fixture.venue_factories["v2"],
            "v3Router": fixture.venue_routers["v3"],
            "v3Factory": fixture.venue_factories["v3"],
            "routes": [dict(item["route"]) for item in fixture.route_payload["tokens"]],
            "routeRawOverrides": {},
        }

    def _block(self, tag: str) -> dict:
        number = int(tag, 16)
        if number == self.SNAPSHOT:
            self.snapshot_reads += 1
            block_hash = self.SNAPSHOT_HASH
            if self.change_snapshot_on_second_read and self.snapshot_reads > 1:
                block_hash = hash32(0xEE)
            return {
                "number": tag,
                "hash": block_hash,
                "parentHash": hash32(0x99),
                "timestamp": hex(self.SNAPSHOT_TIMESTAMP),
            }
        if number == self.SNAPSHOT + 1:
            return {
                "number": tag,
                "hash": self.CONFIRMATION_HASH,
                "parentHash": hash32(0xEE) if self.bad_confirmation_parent else self.SNAPSHOT_HASH,
                "timestamp": hex(self.SNAPSHOT_TIMESTAMP + 1),
            }
        raise AssertionError("unexpected block {}".format(tag))

    def _encoded_route(self, index: int) -> str:
        overrides = self.graph["routeRawOverrides"]
        if isinstance(overrides, dict) and index in overrides:
            return str(overrides[index])
        routes = self.graph["routes"]
        if not isinstance(routes, list):
            raise AssertionError("routes fixture must be a list")
        route = routes[index]
        if not isinstance(route, dict):
            raise AssertionError("route fixture must be an object")
        venue_value = route["venue"]
        if isinstance(venue_value, str):
            venue_value = {"v2": 1, "v3": 2}[venue_value]
        return "0x" + "".join(
            (
                word(int(venue_value)),
                address_word(str(route["pool"])),
                word(int(route["fee"])),
                hash_word(str(route["poolCodehash"])),
            )
        )

    def _call(self, to: str, data: str) -> str:
        selector = data[:10]
        zap = self.fixture.project_addresses["zapRouter"].lower()
        genesis = self.fixture.project_addresses["genesisEscrow"].lower()
        if to == zap:
            if selector == "0xd03be67d":
                return "0x" + hash_word(str(self.graph["zapStoredRouteHash"]))
            if selector == "0x71d336bb":
                return "0x" + hash_word(str(self.graph["zapComputedRouteHash"]))
            if selector == "0x6d983640":
                return "0x" + word(1 if self.graph["routesFinalized"] else 0)
            if selector == "0x7484d738":
                return "0x" + address_word(str(self.graph["zapSetupAuthority"]))
            if selector == "0xaad3052c":
                return "0x" + address_word(str(self.graph["zapGenesis"]))
            if selector == "0xedc832b3":
                return "0x" + "".join(address_word(str(item)) for item in self.graph["zapBasket"])
            if selector == "0x726f16d8":
                if len(data) != 74:
                    raise AssertionError("routes(uint256) calldata must contain one word")
                return self._encoded_route(int(data[10:], 16))
            if selector == "0x3fc8cef3":
                return "0x" + address_word(str(self.graph["weth"]))
            if selector == "0xdeadbc14":
                return "0x" + address_word(str(self.graph["v2Router"]))
            if selector == "0xb4b57c39":
                return "0x" + address_word(str(self.graph["v2Factory"]))
            if selector == "0x0dc91306":
                return "0x" + address_word(str(self.graph["v3Router"]))
            if selector == "0x7c887c59":
                return "0x" + address_word(str(self.graph["v3Factory"]))
        if to == genesis:
            if selector == "0xd03be67d":
                return "0x" + hash_word(str(self.graph["genesisRouteHash"]))
            if selector == "0x7484d738":
                return "0x" + address_word(str(self.graph["genesisSetupAuthority"]))
            if selector == "0x262d6152":
                return "0x" + address_word(str(self.graph["genesisZap"]))
            if selector == "0xedc832b3":
                return "0x" + "".join(address_word(str(item)) for item in self.graph["genesisBasket"])
            if selector == "0x4f55fef2":
                return "0x" + word(1 if self.graph["systemConfigured"] else 0)
        raise AssertionError("unexpected eth_call {} {}".format(to, selector))

    def __call__(self, payload: bytes) -> bytes:
        request = json.loads(payload)
        self.payloads.append(request)
        method = request["method"]
        if method == "eth_chainId":
            result = "0x1237"
        elif method == "eth_getBlockByNumber":
            result = self._block(request["params"][0])
        elif method == "eth_getCode":
            target = request["params"][0].lower()
            result = self.code_by_address.get(target, RUNTIME)
        elif method == "eth_getProof":
            target = request["params"][0].lower()
            runtime = self.code_by_address.get(target, RUNTIME)
            result = {
                "address": target,
                "codeHash": self.proof_hash_by_address.get(target, keccak256_hex(runtime)),
            }
        elif method == "eth_getStorageAt":
            result = "0x" + "00" * 32
        elif method == "eth_call":
            call = request["params"][0]
            target = call["to"].lower()
            if target not in {
                self.fixture.project_addresses["zapRouter"].lower(),
                self.fixture.project_addresses["genesisEscrow"].lower(),
            }:
                result = "0x" + "00" * 32
            else:
                result = self._call(target, call["data"].lower())
        else:
            raise AssertionError(method)
        return json.dumps(
            {"jsonrpc": "2.0", "id": request["id"], "result": result},
            separators=(",", ":"),
        ).encode()


class RpcTrustTest(unittest.TestCase):
    def test_keccak_is_ethereum_keccak_not_nist_sha3(self) -> None:
        self.assertEqual(keccak256_hex("0x"), "0xc5d2460186f7233c927e7db2dcc703c0e500b653ca82273b7bfad8045d85a470")
        self.assertEqual(keccak256_hex(RUNTIME), RUNTIME_HASH)

    def test_http_transport_sets_explicit_user_agent(self) -> None:
        captured = {}

        class Response:
            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return None

            def read(self):
                return b"{}"

        def fake_urlopen(request, timeout):
            captured.update(dict(request.header_items()))
            return Response()

        with patch("urllib.request.urlopen", fake_urlopen):
            HttpJsonTransport("https://rpc.example")(b"{}")
        self.assertIn("User-agent", captured)
        self.assertIn("mETF", captured["User-agent"])

    def test_all_state_queries_use_the_explicit_block_tag(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            fixture = AdmissionInputFixture(Path(temp))
            transport = FakeTransport(fixture)
            client = PinnedRpcClient(4663, 12_345, transport)
            client.get_code(address(1))
            client.eth_call({"to": address(2), "data": "0x12345678"})
            client.get_storage_at(address(3), "0x0")
            client.get_proof(address(4))
            for request in transport.payloads:
                self.assertEqual(request["params"][-1], "0x3039")

    def test_block_anchor_requires_stable_hash_timestamp_and_child_parent(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            fixture = AdmissionInputFixture(Path(temp))
            transport = FakeTransport(fixture)
            transport.bad_confirmation_parent = True
            with self.assertRaisesRegex(RpcProtocolError, "parent"):
                run_admission_scan(
                    chain_id=4663,
                    block_number=12_345,
                    tokens_path=fixture.config_path,
                    output_directory=fixture.root / "out",
                    transport=transport,
                    provenance=fixture.provenance(),
                    generated_at_utc="2026-07-10T01:02:03Z",
                )

        with tempfile.TemporaryDirectory() as temp:
            fixture = AdmissionInputFixture(Path(temp))
            transport = FakeTransport(fixture)
            transport.change_snapshot_on_second_read = True
            with self.assertRaisesRegex(RpcProtocolError, "changed"):
                run_admission_scan(
                    chain_id=4663,
                    block_number=12_345,
                    tokens_path=fixture.config_path,
                    output_directory=fixture.root / "out",
                    transport=transport,
                    provenance=fixture.provenance(),
                    generated_at_utc="2026-07-10T01:02:03Z",
                )


class AdmissionScanTest(unittest.TestCase):
    def test_standalone_receipt_validation_reloads_exact_git_b_bundle(self) -> None:
        def git(root: Path, *args: str) -> str:
            result = subprocess.run(
                ["git", "-C", str(root), *args],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            return result.stdout.strip()

        with tempfile.TemporaryDirectory() as temp, tempfile.TemporaryDirectory() as evidence_temp:
            root = Path(temp)
            git(root, "init", "-q")
            git(root, "config", "user.email", "scanner@example.invalid")
            git(root, "config", "user.name", "Scanner Test")
            (root / "contracts" / "src").mkdir(parents=True)
            (root / "contracts" / "src" / "Dummy.sol").write_text(
                "pragma solidity 0.8.26; contract Dummy {}\n"
            )
            (root / "contracts" / "foundry.toml").write_text("[profile.default]\n")
            (root / "dependencies.lock.json").write_text("{}\n")
            git(root, "add", ".")
            git(root, "commit", "-q", "-m", "deployment source A")
            deployment_commit = git(root, "rev-parse", "HEAD")
            contracts_tree = git(root, "rev-parse", "{}:contracts".format(deployment_commit))
            dependencies_hash = hashlib.sha256(
                (root / "dependencies.lock.json").read_bytes()
            ).hexdigest()
            foundry_hash = hashlib.sha256(
                (root / "contracts" / "foundry.toml").read_bytes()
            ).hexdigest()

            fixture = AdmissionInputFixture(root)
            fixture.deployment_payload["gitCommit"] = deployment_commit
            fixture.deployment_payload["sourceManifest"] = {
                "gitCommit": deployment_commit,
                "contractsTree": contracts_tree,
                "dependenciesLockSha256": dependencies_hash,
                "foundryTomlSha256": foundry_hash,
            }
            deployment_raw = AdmissionInputFixture._write_json(
                fixture.deployment_path, fixture.deployment_payload
            )
            fixture.input_payload["deploymentReceipt"] = {
                "file": fixture.deployment_path.relative_to(root).as_posix(),
                "sha256": hashlib.sha256(deployment_raw).hexdigest(),
                "gitCommit": deployment_commit,
            }
            fixture.rewrite_input_only()
            git(root, "add", ".")
            git(root, "commit", "-q", "-m", "evidence bundle B")

            output = Path(evidence_temp) / "evidence"
            result = run_admission_scan(
                chain_id=4663,
                block_number=12_345,
                tokens_path=fixture.config_path,
                output_directory=output,
                transport=FakeTransport(fixture),
                repo_root=root,
                generated_at_utc="2026-07-10T01:02:03Z",
            )
            receipt = json.loads(result.receipt_path.read_text())
            validate_receipt_semantics(
                receipt,
                evidence_root=output,
                repo_root=root,
            )

    def test_receipt_schema_cannot_describe_pass_for_unimplemented_gates(self) -> None:
        schema = json.loads(
            (
                Path(__file__).resolve().parents[1]
                / "schema"
                / "admission-receipt.schema.json"
            ).read_text()
        )
        gate_properties = schema["$defs"]["token"]["properties"]["gates"][
            "properties"
        ]
        self.assertEqual(
            gate_properties["bytecode"]["$ref"],
            "#/$defs/observedBytecodeGate",
        )
        for name in (
            "admin_code_freeze",
            "route_roundtrip",
            "lp_lock",
            "holder_concentration",
            "minimum_twal",
            "age",
            "trading_continuity",
        ):
            self.assertEqual(
                gate_properties[name]["$ref"], "#/$defs/unimplementedGate"
            )
        self.assertEqual(
            schema["$defs"]["unimplementedGate"]["allOf"][1]["properties"][
                "status"
            ]["const"],
            "unknown",
        )
        self.assertEqual(
            set(schema["properties"]["system"]["properties"]["libraries"]["required"]),
            {
                "genesisSystemValidation",
                "genesisVerification",
                "liquiditySeedValidation",
            },
        )
        self.assertTrue(
            {"routeInfrastructure", "runtimeEvidenceSha256"}.issubset(
                set(schema["properties"]["system"]["required"])
            )
        )

    def test_cli_reports_candidate_manifest_block_without_traceback_or_output(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            output = Path(temp) / "must-not-exist"
            candidate = Path(__file__).resolve().parents[2] / "config" / "chains" / "4663.json"
            stderr = io.StringIO()
            with redirect_stderr(stderr):
                exit_code = admission_main(
                    [
                        "--chain",
                        "4663",
                        "--block",
                        "12345",
                        "--tokens",
                        str(candidate),
                        "--out",
                        str(output),
                    ]
                )
            self.assertEqual(exit_code, 2)
            self.assertIn("deployment-bound", stderr.getvalue())
            self.assertNotIn("Traceback", stderr.getvalue())
            self.assertFalse(output.exists())

    def test_entrypoint_requires_explicit_admission_or_nonbinding_discovery(self) -> None:
        with patch.object(scanner_entrypoint, "legacy_main", return_value=0) as legacy:
            self.assertEqual(scanner_entrypoint.main([]), 2)
            legacy.assert_not_called()
            self.assertEqual(scanner_entrypoint.main(["discovery"]), 0)
            legacy.assert_called_once()

    def test_scanner_archives_method_params_exact_response_and_remains_nonadmitted(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            fixture = AdmissionInputFixture(Path(temp) / "repo with spaces")
            output = fixture.root / "evidence with spaces"
            transport = FakeTransport(fixture)
            result = run_admission_scan(
                chain_id=4663,
                block_number=12_345,
                tokens_path=fixture.config_path,
                output_directory=output,
                transport=transport,
                provenance=fixture.provenance(),
                generated_at_utc="2026-07-10T01:02:03Z",
            )
            receipt = json.loads(result.receipt_path.read_text())
            self.assertFalse(result.all_admitted)
            self.assertFalse(receipt["launchable"])
            self.assertEqual(receipt["rpcUrl"], "https://rpc.example")
            self.assertEqual(receipt["gitCommit"], EVIDENCE_COMMIT)
            self.assertEqual(receipt["deploymentReceipt"]["gitCommit"], DEPLOYMENT_COMMIT)
            self.assertEqual(receipt["deploymentSourceManifest"]["gitCommit"], DEPLOYMENT_COMMIT)
            self.assertEqual(receipt["deploymentSourceManifest"]["contractsTree"], "c" * 40)
            self.assertEqual(receipt["snapshotTimestamp"], FakeTransport.SNAPSHOT_TIMESTAMP)
            self.assertIs(receipt["generatedAtUtcAuthoritative"], False)
            self.assertEqual(receipt["confirmationBlock"], 12_346)
            self.assertEqual(len(receipt["tokens"]), 5)
            self.assertEqual(len(receipt["rawEvidence"]), len(transport.payloads))
            self.assertEqual(len(receipt["system"]["routeGraphEvidenceSha256"]), 21)
            self.assertEqual(len(receipt["system"]["runtimeEvidenceSha256"]), 42)
            self.assertEqual(
                set(receipt["system"]["routeInfrastructure"]),
                {"weth", "v2", "v3"},
            )
            self.assertTrue(all(not token["admitted"] for token in receipt["tokens"]))
            self.assertTrue(
                all(token["gates"]["bytecode"]["status"] == "unknown" for token in receipt["tokens"])
            )
            self.assertTrue(
                all(
                    "build attestation" in token["gates"]["bytecode"]["detail"].lower()
                    for token in receipt["tokens"]
                )
            )
            self.assertTrue(
                all(
                    "not independently verified"
                    in token["gates"]["bytecode"]["detail"].lower()
                    for token in receipt["tokens"]
                )
            )
            for token in receipt["tokens"]:
                for gate in (
                    "admin_code_freeze",
                    "route_roundtrip",
                    "lp_lock",
                    "holder_concentration",
                    "minimum_twal",
                    "age",
                    "trading_continuity",
                ):
                    self.assertEqual(token["gates"][gate]["status"], "unknown")

            for reference in receipt["rawEvidence"]:
                self.assertIn("method", reference)
                self.assertIn("params", reference)
                raw_path = output / reference["file"]
                archived = json.loads(raw_path.read_text())
                self.assertEqual(archived["method"], reference["method"])
                self.assertEqual(archived["params"], reference["params"])
                request_raw = base64.b64decode(archived["requestRawBase64"])
                response_raw = base64.b64decode(archived["responseRawBase64"])
                self.assertEqual(
                    hashlib.sha256(raw_path.read_bytes()).hexdigest(), reference["sha256"]
                )
                self.assertEqual(
                    hashlib.sha256(request_raw).hexdigest(), archived["requestSha256"]
                )
                self.assertEqual(json.loads(request_raw), archived["request"])
                self.assertEqual(
                    hashlib.sha256(response_raw).hexdigest(), archived["responseSha256"]
                )

            command = shlex.split(receipt["reproduceCommand"])
            self.assertIn("admission", command)
            self.assertIn("--rpc-url", command)
            self.assertIn("https://rpc.example", command)
            self.assertIn("$repo/config/admission-4663.json", command)
            self.assertEqual(receipt["toolchain"]["python"], platform.python_version())
            self.assertIn(EVIDENCE_COMMIT, receipt["reproduceCommand"])
            self.assertIn(platform.python_version(), receipt["reproduceCommand"])
            self.assertIn("--untracked-files=all", receipt["reproduceCommand"])
            self.assertIn("platform.python_implementation", receipt["reproduceCommand"])
            self.assertIn("scanner.metf.version", receipt["reproduceCommand"])
            self.assertNotIn(str(fixture.root), receipt["reproduceCommand"])
            syntax = subprocess.run(
                ["bash", "-n", "-c", receipt["reproduceCommand"]],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
            self.assertEqual(syntax.returncode, 0, syntax.stderr)

    def test_runtime_bytes_must_match_proof_and_recorded_codehash(self) -> None:
        for mismatch in ("manifest", "proof"):
            with self.subTest(mismatch=mismatch), tempfile.TemporaryDirectory() as temp:
                fixture = AdmissionInputFixture(Path(temp))
                transport = FakeTransport(fixture)
                token = BASKET[0][1].lower()
                if mismatch == "manifest":
                    fixture.route_payload["tokens"][0]["tokenCodehash"] = hash32(0x77)
                    route_raw = AdmissionInputFixture._write_json(fixture.route_path, fixture.route_payload)
                    fixture.input_payload["routeCandidateManifest"]["sha256"] = hashlib.sha256(route_raw).hexdigest()
                    fixture.rewrite_input_only()
                else:
                    transport.proof_hash_by_address[token] = hash32(0x77)
                result = run_admission_scan(
                    chain_id=4663,
                    block_number=12_345,
                    tokens_path=fixture.config_path,
                    output_directory=fixture.root / "out",
                    transport=transport,
                    provenance=fixture.provenance(),
                    generated_at_utc="2026-07-10T01:02:03Z",
                )
                receipt = json.loads(result.receipt_path.read_text())
                self.assertFalse(receipt["tokens"][0]["admitted"])
                self.assertEqual(receipt["tokens"][0]["gates"]["bytecode"]["status"], "fail")

    def test_every_project_library_and_infrastructure_runtime_is_fail_closed(self) -> None:
        for group, key in (
            ("project", "feeHook"),
            ("library", "genesisSystemValidation"),
            ("library", "genesisVerification"),
            ("library", "liquiditySeedValidation"),
            ("infrastructure", "permit2"),
        ):
            with self.subTest(group=group), tempfile.TemporaryDirectory() as temp:
                fixture = AdmissionInputFixture(Path(temp))
                if group == "project":
                    target = fixture.project_addresses[key]
                elif group == "library":
                    target = fixture.library_addresses[key]
                else:
                    target = fixture.infrastructure_addresses[key]
                transport = FakeTransport(fixture)
                transport.code_by_address[target.lower()] = "0x6001"
                with self.assertRaisesRegex(DeploymentGraphError, "codehash mismatch"):
                    run_admission_scan(
                        chain_id=4663,
                        block_number=12_345,
                        tokens_path=fixture.config_path,
                        output_directory=fixture.root / "out",
                        transport=transport,
                        provenance=fixture.provenance(),
                        generated_at_utc="2026-07-10T01:02:03Z",
                    )

    def test_live_graph_rejects_route_setup_and_genesis_mismatches(self) -> None:
        cases = {
            "zapStoredRouteHash": hash32(0x70),
            "zapComputedRouteHash": hash32(0x71),
            "routesFinalized": False,
            "zapSetupAuthority": address(0x777),
            "zapGenesis": address(0x778),
            "zapBasket": [address(0x779)] + [token for _, token in BASKET][1:],
            "genesisRouteHash": hash32(0x72),
            "genesisSetupAuthority": address(0x780),
            "genesisZap": address(0x781),
            "genesisBasket": [address(0x782)] + [token for _, token in BASKET][1:],
            "systemConfigured": False,
            "weth": address(0x783),
            "v2Router": address(0x784),
            "v2Factory": address(0x785),
            "v3Router": address(0x786),
            "v3Factory": address(0x787),
        }
        for field, value in cases.items():
            with self.subTest(field=field), tempfile.TemporaryDirectory() as temp:
                fixture = AdmissionInputFixture(Path(temp))
                transport = FakeTransport(fixture)
                transport.graph[field] = value
                with self.assertRaises(DeploymentGraphError):
                    run_admission_scan(
                        chain_id=4663,
                        block_number=12_345,
                        tokens_path=fixture.config_path,
                        output_directory=fixture.root / "out",
                        transport=transport,
                        provenance=fixture.provenance(),
                        generated_at_utc="2026-07-10T01:02:03Z",
                    )

    def test_candidate_contract_swap_is_rejected_even_when_live_route_hash_is_valid(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            fixture = AdmissionInputFixture(Path(temp))
            transport = FakeTransport(fixture)

            alternate_pool = address(0x900)
            alternate_router = address(0x901)
            alternate_factory = address(0x902)
            alternate_runtime = "0x6001"
            alternate_pool_hash = keccak256_hex(alternate_runtime)
            v3 = fixture.route_payload["infrastructure"]["v3"]
            v3.update(
                {
                    "router": alternate_router,
                    "routerCodehash": RUNTIME_HASH,
                    "factory": alternate_factory,
                    "factoryCodehash": RUNTIME_HASH,
                }
            )
            for item in fixture.route_payload["tokens"]:
                if item["route"]["venue"] == "v3":
                    item["router"] = alternate_router
                    item["route"]["router"] = alternate_router
                    item["route"]["factory"] = alternate_factory
                    item["route"]["routerCodehash"] = RUNTIME_HASH
                    item["route"]["factoryCodehash"] = RUNTIME_HASH
            first = fixture.route_payload["tokens"][0]
            first["pool"] = alternate_pool
            first["route"]["pool"] = alternate_pool
            first["route"]["fee"] = 3_000
            first["route"]["poolCodehash"] = alternate_pool_hash
            route_raw = AdmissionInputFixture._write_json(
                fixture.route_path, fixture.route_payload
            )
            fixture.input_payload["routeCandidateManifest"]["sha256"] = hashlib.sha256(
                route_raw
            ).hexdigest()
            fixture.rewrite_input_only()
            transport.code_by_address[alternate_pool] = alternate_runtime

            with self.assertRaisesRegex(DeploymentGraphError, "routes\\(0\\).*candidate"):
                run_admission_scan(
                    chain_id=4663,
                    block_number=12_345,
                    tokens_path=fixture.config_path,
                    output_directory=fixture.root / "out",
                    transport=transport,
                    provenance=fixture.provenance(),
                    generated_at_utc="2026-07-10T01:02:03Z",
                )

    def test_stored_route_decoder_rejects_malformed_and_noncanonical_words(self) -> None:
        malformed_routes = {
            "short": "0x00",
            "venue": "0x" + word(1 << 8) + address_word(address(0x400)) + word(10_000) + hash_word(RUNTIME_HASH),
            "pool": "0x" + word(2) + word(1 << 160) + word(10_000) + hash_word(RUNTIME_HASH),
            "fee": "0x" + word(2) + address_word(address(0x400)) + word(1 << 24) + hash_word(RUNTIME_HASH),
        }
        for case, raw_route in malformed_routes.items():
            with self.subTest(case=case), tempfile.TemporaryDirectory() as temp:
                fixture = AdmissionInputFixture(Path(temp))
                transport = FakeTransport(fixture)
                transport.graph["routeRawOverrides"] = {0: raw_route}
                with self.assertRaises(DeploymentGraphError):
                    run_admission_scan(
                        chain_id=4663,
                        block_number=12_345,
                        tokens_path=fixture.config_path,
                        output_directory=fixture.root / "out",
                        transport=transport,
                        provenance=fixture.provenance(),
                        generated_at_utc="2026-07-10T01:02:03Z",
                    )

    def test_stored_routes_are_read_by_exact_index_and_order(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            fixture = AdmissionInputFixture(Path(temp))
            transport = FakeTransport(fixture)
            run_admission_scan(
                chain_id=4663,
                block_number=12_345,
                tokens_path=fixture.config_path,
                output_directory=fixture.root / "out",
                transport=transport,
                provenance=fixture.provenance(),
                generated_at_utc="2026-07-10T01:02:03Z",
            )
            route_calls = [
                request["params"][0]["data"]
                for request in transport.payloads
                if request["method"] == "eth_call"
                and request["params"][0]["data"].startswith("0x726f16d8")
            ]
            self.assertEqual(
                route_calls,
                ["0x726f16d8" + word(index) for index in range(5)],
            )

        with tempfile.TemporaryDirectory() as temp:
            fixture = AdmissionInputFixture(Path(temp))
            transport = FakeTransport(fixture)
            routes = transport.graph["routes"]
            self.assertIsInstance(routes, list)
            routes[0], routes[1] = routes[1], routes[0]
            with self.assertRaisesRegex(DeploymentGraphError, "routes\\(0\\).*candidate"):
                run_admission_scan(
                    chain_id=4663,
                    block_number=12_345,
                    tokens_path=fixture.config_path,
                    output_directory=fixture.root / "out",
                    transport=transport,
                    provenance=fixture.provenance(),
                    generated_at_utc="2026-07-10T01:02:03Z",
                )

    def test_dummy_route_hash_bound_in_receipt_is_rejected_by_live_graph(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            fixture = AdmissionInputFixture(Path(temp))
            fixture.deployment_payload["routeHash"] = hash32(0x77)
            deployment_raw = AdmissionInputFixture._write_json(
                fixture.deployment_path, fixture.deployment_payload
            )
            fixture.input_payload["deploymentReceipt"]["sha256"] = hashlib.sha256(
                deployment_raw
            ).hexdigest()
            fixture.rewrite_input_only()
            with self.assertRaisesRegex(DeploymentGraphError, "routeHash"):
                run_admission_scan(
                    chain_id=4663,
                    block_number=12_345,
                    tokens_path=fixture.config_path,
                    output_directory=fixture.root / "out",
                    transport=FakeTransport(fixture),
                    provenance=fixture.provenance(),
                    generated_at_utc="2026-07-10T01:02:03Z",
                )

    def test_receipt_semantics_recompute_admitted_blockers_and_require_evidence(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            fixture = AdmissionInputFixture(Path(temp))
            result = run_admission_scan(
                chain_id=4663,
                block_number=12_345,
                tokens_path=fixture.config_path,
                output_directory=fixture.root / "out",
                transport=FakeTransport(fixture),
                provenance=fixture.provenance(),
                generated_at_utc="2026-07-10T01:02:03Z",
            )
            receipt = json.loads(result.receipt_path.read_text())
            receipt["tokens"][0]["admitted"] = True
            receipt["tokens"][0]["blockers"] = []
            with self.assertRaisesRegex(ReceiptValidationError, "decision semantics"):
                validate_fixture_receipt(receipt, fixture, fixture.root / "out")

            receipt = json.loads(result.receipt_path.read_text())
            receipt["tokens"][0]["gates"]["bytecode"]["evidenceSha256"] = [
                receipt["system"]["routeGraphEvidenceSha256"][0]
            ]
            with self.assertRaisesRegex(ReceiptValidationError, "bytecode evidence"):
                validate_fixture_receipt(receipt, fixture, fixture.root / "out")

    def test_posthoc_receipt_cannot_promote_unknown_gates_with_reused_raw_sha(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            fixture = AdmissionInputFixture(Path(temp))
            output = fixture.root / "out"
            result = run_admission_scan(
                chain_id=4663,
                block_number=12_345,
                tokens_path=fixture.config_path,
                output_directory=output,
                transport=FakeTransport(fixture),
                provenance=fixture.provenance(),
                generated_at_utc="2026-07-10T01:02:03Z",
            )
            forged = json.loads(result.receipt_path.read_text())
            reused = forged["rawEvidence"][0]["sha256"]
            for token in forged["tokens"]:
                for gate in token["gates"].values():
                    gate.update(
                        {
                            "status": "pass",
                            "origin": "scanner-rpc",
                            "evidenceSha256": [reused],
                        }
                    )
                token["admitted"] = True
                token["blockers"] = []
            forged["launchable"] = True

            with self.assertRaisesRegex(ReceiptValidationError, "not implemented|bytecode evidence"):
                validate_fixture_receipt(forged, fixture, output)

    def test_posthoc_receipt_cannot_rebind_graph_hash_routehash_or_zap(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            fixture = AdmissionInputFixture(Path(temp))
            output = fixture.root / "out"
            result = run_admission_scan(
                chain_id=4663,
                block_number=12_345,
                tokens_path=fixture.config_path,
                output_directory=output,
                transport=FakeTransport(fixture),
                provenance=fixture.provenance(),
                generated_at_utc="2026-07-10T01:02:03Z",
            )
            original = json.loads(result.receipt_path.read_text())
            chain_digest = next(
                reference["sha256"]
                for reference in original["rawEvidence"]
                if reference["method"] == "eth_chainId"
            )
            for attack in (
                "graph-sha",
                "route-hash",
                "system-zap",
                "extra-contract",
                "missing-library",
                "infra-role-swap",
                "project-role-swap",
                "library-role-swap",
            ):
                forged = json.loads(json.dumps(original))
                if attack == "graph-sha":
                    forged["system"]["routeGraphEvidenceSha256"][0] = chain_digest
                elif attack == "route-hash":
                    forged["routeHash"] = hash32(0x77)
                elif attack == "system-zap":
                    forged["system"]["contracts"]["zapRouter"]["address"] = BASKET[0][1]
                elif attack == "extra-contract":
                    forged["system"]["contracts"]["fake"] = {
                        "address": address(0x999),
                        "codehash": RUNTIME_HASH,
                    }
                else:
                    if attack == "missing-library":
                        del forged["system"]["libraries"]["genesisVerification"]
                    else:
                        runtime = forged["system"]["runtimeEvidenceSha256"]
                        if attack == "infra-role-swap":
                            section = forged["system"]["infrastructure"]
                            first, second = "poolManager", "positionManager"
                            first_offset, second_offset = 22, 24
                        elif attack == "project-role-swap":
                            section = forged["system"]["contracts"]
                            first, second = "metf", "basketVault"
                            first_offset, second_offset = 0, 2
                        else:
                            section = forged["system"]["libraries"]
                            first, second = (
                                "genesisSystemValidation",
                                "genesisVerification",
                            )
                            first_offset, second_offset = 16, 18
                        section[first], section[second] = section[second], section[first]
                        runtime[first_offset : first_offset + 2], runtime[
                            second_offset : second_offset + 2
                        ] = (
                            runtime[second_offset : second_offset + 2],
                            runtime[first_offset : first_offset + 2],
                        )
                with self.subTest(attack=attack), self.assertRaisesRegex(
                    ReceiptValidationError,
                    "graph|routeHash|system|runtime|contracts|libraries|authoritative|bundle",
                ):
                    validate_fixture_receipt(forged, fixture, output)

    def test_duplicate_chain_identity_archive_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            fixture = AdmissionInputFixture(Path(temp))
            output = fixture.root / "out"
            result = run_admission_scan(
                chain_id=4663,
                block_number=12_345,
                tokens_path=fixture.config_path,
                output_directory=output,
                transport=FakeTransport(fixture),
                provenance=fixture.provenance(),
                generated_at_utc="2026-07-10T01:02:03Z",
            )
            receipt = json.loads(result.receipt_path.read_text())
            chain_reference = next(
                reference
                for reference in receipt["rawEvidence"]
                if reference["method"] == "eth_chainId"
            )
            archive = json.loads((output / chain_reference["file"]).read_text())
            archive["request"]["id"] = 9_999
            request_raw = json.dumps(
                archive["request"], sort_keys=True, separators=(",", ":")
            ).encode()
            archive["requestRawBase64"] = base64.b64encode(request_raw).decode()
            archive["requestSha256"] = hashlib.sha256(request_raw).hexdigest()
            archive["response"]["id"] = 9_999
            response_raw = json.dumps(
                archive["response"], separators=(",", ":")
            ).encode()
            archive["responseRawBase64"] = base64.b64encode(response_raw).decode()
            archive["responseSha256"] = hashlib.sha256(response_raw).hexdigest()
            encoded = (
                json.dumps(archive, sort_keys=True, indent=2, separators=(",", ": "))
                + "\n"
            ).encode()
            digest = hashlib.sha256(encoded).hexdigest()
            (output / "raw" / (digest + ".json")).write_bytes(encoded)
            receipt["rawEvidence"].append(
                {
                    "source": "json-rpc:eth_chainId",
                    "file": "raw/{}.json".format(digest),
                    "sha256": digest,
                    "method": "eth_chainId",
                    "params": [],
                    "blockNumber": None,
                }
            )
            with self.assertRaisesRegex(ReceiptValidationError, "one chain identity"):
                validate_fixture_receipt(receipt, fixture, output)

    def test_receipt_bundle_refs_are_content_addressed_and_repo_scoped(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            fixture = AdmissionInputFixture(Path(temp))
            output = fixture.root / "out"
            result = run_admission_scan(
                chain_id=4663,
                block_number=12_345,
                tokens_path=fixture.config_path,
                output_directory=output,
                transport=FakeTransport(fixture),
                provenance=fixture.provenance(),
                generated_at_utc="2026-07-10T01:02:03Z",
            )
            original = json.loads(result.receipt_path.read_text())
            for attack in ("path-escape", "ref-swap"):
                forged = json.loads(json.dumps(original))
                if attack == "path-escape":
                    forged["inputConfig"]["file"] = "../admission-4663.json"
                else:
                    forged["inputConfig"] = dict(forged["routeCandidateManifest"])
                with self.subTest(attack=attack), self.assertRaisesRegex(
                    ReceiptValidationError, "unsafe|authoritative|artifact refs"
                ):
                    validate_fixture_receipt(forged, fixture, output)

    def test_posthoc_receipt_metadata_and_fake_security_claims_are_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            fixture = AdmissionInputFixture(Path(temp))
            output = fixture.root / "out"
            result = run_admission_scan(
                chain_id=4663,
                block_number=12_345,
                tokens_path=fixture.config_path,
                output_directory=output,
                transport=FakeTransport(fixture),
                provenance=fixture.provenance(),
                generated_at_utc="2026-07-10T01:02:03Z",
            )
            original = json.loads(result.receipt_path.read_text())
            for attack in (
                "rpc",
                "version",
                "command",
                "python",
                "implementation",
                "generated-future",
                "generated-before-snapshot",
                "fake-security-claim",
            ):
                forged = json.loads(json.dumps(original))
                if attack == "rpc":
                    forged["rpcUrl"] = "https://evil.example"
                elif attack == "version":
                    forged["scannerVersion"] = "999.0.0"
                elif attack == "command":
                    forged["reproduceCommand"] = "true"
                elif attack == "python":
                    forged["toolchain"]["python"] = "0.0.0"
                elif attack == "implementation":
                    forged["toolchain"]["implementation"] = "ForgedPython"
                elif attack == "generated-future":
                    forged["generatedAtUtc"] = "2099-01-01T00:00:00Z"
                elif attack == "generated-before-snapshot":
                    forged["generatedAtUtc"] = "2026-07-09T00:00:00Z"
                else:
                    forged["fakeSecurityClaim"] = True
                with self.subTest(attack=attack), self.assertRaisesRegex(
                    ReceiptValidationError,
                    "rpcUrl|version|reproduce|toolchain|generatedAtUtc|fields",
                ):
                    validate_fixture_receipt(forged, fixture, output)

    def test_rpc_override_must_equal_authoritative_admission_rpc(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            fixture = AdmissionInputFixture(Path(temp))
            with self.assertRaisesRegex(InputValidationError, "rpcUrl"):
                run_admission_scan(
                    chain_id=4663,
                    block_number=12_345,
                    tokens_path=fixture.config_path,
                    output_directory=fixture.root / "out",
                    transport=FakeTransport(fixture),
                    rpc_url="https://evil.example",
                    provenance=fixture.provenance(),
                    generated_at_utc="2026-07-10T01:02:03Z",
                )

    def test_receipt_file_loader_rejects_duplicate_top_level_keys(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            fixture = AdmissionInputFixture(Path(temp))
            output = fixture.root / "out"
            result = run_admission_scan(
                chain_id=4663,
                block_number=12_345,
                tokens_path=fixture.config_path,
                output_directory=output,
                transport=FakeTransport(fixture),
                provenance=fixture.provenance(),
                generated_at_utc="2026-07-10T01:02:03Z",
            )
            raw = result.receipt_path.read_text()
            result.receipt_path.write_text(
                '{\n  "rpcUrl": "https://evil.example",\n' + raw[2:]
            )
            authoritative = load_admission_input(
                fixture.config_path,
                repo_root=fixture.root,
                expected_chain_id=4663,
                provenance=fixture.provenance(),
            )
            with self.assertRaisesRegex(ReceiptValidationError, "duplicate key"):
                receipt_module.load_receipt_file(
                    result.receipt_path,
                    evidence_root=output,
                    bundle_context=ContentAddressedBundleContext(
                        fixture.root, authoritative
                    ),
                )

    def test_receipt_validation_opens_and_authenticates_every_raw_archive(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            fixture = AdmissionInputFixture(Path(temp))
            output = fixture.root / "out"
            result = run_admission_scan(
                chain_id=4663,
                block_number=12_345,
                tokens_path=fixture.config_path,
                output_directory=output,
                transport=FakeTransport(fixture),
                provenance=fixture.provenance(),
                generated_at_utc="2026-07-10T01:02:03Z",
            )
            receipt = json.loads(result.receipt_path.read_text())
            validate_fixture_receipt(receipt, fixture, output)

            reference = receipt["rawEvidence"][0]
            archive_path = output / reference["file"]
            archive_path.write_bytes(archive_path.read_bytes() + b" ")
            with self.assertRaisesRegex(ReceiptValidationError, "raw evidence file SHA"):
                validate_fixture_receipt(receipt, fixture, output)

    def test_raw_archive_request_response_params_and_block_tag_are_cross_checked(self) -> None:
        for mutation, pattern in (
            ("request", "request does not match"),
            ("response", "response does not match"),
            ("params", "method/params reference mismatch"),
            ("block", "not pinned"),
        ):
            with self.subTest(mutation=mutation), tempfile.TemporaryDirectory() as temp:
                fixture = AdmissionInputFixture(Path(temp))
                output = fixture.root / "out"
                result = run_admission_scan(
                    chain_id=4663,
                    block_number=12_345,
                    tokens_path=fixture.config_path,
                    output_directory=output,
                    transport=FakeTransport(fixture),
                    provenance=fixture.provenance(),
                    generated_at_utc="2026-07-10T01:02:03Z",
                )
                receipt = json.loads(result.receipt_path.read_text())
                if mutation == "block":
                    reference = next(
                        item
                        for item in receipt["rawEvidence"]
                        if item["method"] == "eth_getCode"
                    )
                    reference["blockNumber"] = 12_346
                else:
                    reference = next(
                        item
                        for item in receipt["rawEvidence"]
                        if item["method"] == "eth_chainId"
                    )
                    archive = json.loads((output / reference["file"]).read_text())
                    if mutation == "request":
                        archive["request"]["method"] = "eth_getCode"
                    elif mutation == "response":
                        archive["response"]["result"] = "0x1"
                    else:
                        reference["params"] = ["0x3039"]
                        with self.assertRaisesRegex(ReceiptValidationError, pattern):
                            validate_fixture_receipt(receipt, fixture, output)
                        continue
                    encoded = (
                        json.dumps(
                            archive,
                            sort_keys=True,
                            indent=2,
                            separators=(",", ": "),
                        )
                        + "\n"
                    ).encode()
                    digest = hashlib.sha256(encoded).hexdigest()
                    new_path = output / "raw" / (digest + ".json")
                    new_path.write_bytes(encoded)
                    reference["file"] = "raw/{}.json".format(digest)
                    reference["sha256"] = digest
                with self.assertRaisesRegex(ReceiptValidationError, pattern):
                    validate_fixture_receipt(receipt, fixture, output)

    def test_bytecode_status_is_recomputed_from_exact_address_evidence(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            fixture = AdmissionInputFixture(Path(temp))
            output = fixture.root / "out"
            result = run_admission_scan(
                chain_id=4663,
                block_number=12_345,
                tokens_path=fixture.config_path,
                output_directory=output,
                transport=FakeTransport(fixture),
                provenance=fixture.provenance(),
                generated_at_utc="2026-07-10T01:02:03Z",
            )
            receipt = json.loads(result.receipt_path.read_text())
            receipt["tokens"][0]["tokenCodehash"] = hash32(0x77)
            with self.assertRaisesRegex(
                ReceiptValidationError, "token roles|bytecode status"
            ):
                validate_fixture_receipt(receipt, fixture, output)

    def test_authored_build_attestation_cannot_promote_bytecode(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            fixture = AdmissionInputFixture(Path(temp))
            fixture.deployment_payload["buildAttestation"] = {
                "verified": True,
                "gitCommit": DEPLOYMENT_COMMIT,
                "runtimeCodehashes": {"metf": RUNTIME_HASH},
            }
            deployment_raw = AdmissionInputFixture._write_json(
                fixture.deployment_path, fixture.deployment_payload
            )
            fixture.input_payload["deploymentReceipt"]["sha256"] = hashlib.sha256(
                deployment_raw
            ).hexdigest()
            fixture.rewrite_input_only()
            result = run_admission_scan(
                chain_id=4663,
                block_number=12_345,
                tokens_path=fixture.config_path,
                output_directory=fixture.root / "out",
                transport=FakeTransport(fixture),
                provenance=fixture.provenance(),
                generated_at_utc="2026-07-10T01:02:03Z",
            )
            receipt = json.loads(result.receipt_path.read_text())
            self.assertTrue(
                all(
                    token["gates"]["bytecode"]["status"] == "unknown"
                    for token in receipt["tokens"]
                )
            )


if __name__ == "__main__":
    unittest.main()
