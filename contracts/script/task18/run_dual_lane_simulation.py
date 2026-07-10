#!/usr/bin/env python3
"""Build and execute the Task-18 dual-lane simulation without RPC or broadcast."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from generate_low_raise_harness import OUTPUT as HARNESS_SOURCE
from generate_low_raise_harness import SOURCE as PRODUCTION_SOURCE
from generate_low_raise_harness import render

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from testnet_calldata_builder import build_graph_calldata  # noqa: E402


HERE = Path(__file__).resolve().parent
CONTRACTS = HERE.parents[1]
ROOT = CONTRACTS.parent
CANONICAL_MANIFEST = ROOT / "deployments" / "bytecode" / "task10-standard.json"
SCRIPT_TARGET = "task18-tools/SimulateTestnetDualLane.s.sol:SimulateTestnetDualLane"


class SimulationError(RuntimeError):
    pass


def _sanitized_env(**updates: str) -> dict[str, str]:
    allowed = (
        "HOME",
        "LANG",
        "LC_ALL",
        "LOGNAME",
        "PATH",
        "SHELL",
        "SSL_CERT_FILE",
        "TERM",
        "TMPDIR",
        "USER",
    )
    env = {key: os.environ[key] for key in allowed if key in os.environ}
    env.update(updates)
    return env


def _run(command: list[str], *, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    completed = subprocess.run(
        command,
        cwd=CONTRACTS,
        env=env,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        check=False,
        timeout=600,
    )
    if completed.returncode:
        output_tail = completed.stdout[-50_000:]
        raise SimulationError(f"command failed ({completed.returncode}): {' '.join(command)}\n{output_tail}")
    return completed


def _ensure_generated_harness() -> None:
    expected = render(PRODUCTION_SOURCE.read_text(encoding="utf-8"))
    actual = HARNESS_SOURCE.read_text(encoding="utf-8") if HARNESS_SOURCE.exists() else ""
    if actual != expected:
        raise SimulationError("generated harness drift; run generate_low_raise_harness.py --write")


def _patch_links(object_code: str, artifact: dict, sentinel_links: dict[str, str]) -> str:
    if not object_code.startswith("0x"):
        raise SimulationError("harness bytecode is not 0x-prefixed")
    chars = list(object_code)
    for source_name, contracts in artifact["bytecode"]["linkReferences"].items():
        for contract_name, references in contracts.items():
            key = f"{source_name}:{contract_name}"
            replacement = sentinel_links.get(key, "")
            if not replacement.startswith("0x") or len(replacement) != 42:
                raise SimulationError(f"missing canonical sentinel link for {key}")
            for reference in references:
                if reference["length"] != 20:
                    raise SimulationError(f"unexpected link length for {key}")
                start = 2 + reference["start"] * 2
                chars[start : start + 40] = replacement[2:].lower()
    patched = "".join(chars)
    if "__$" in patched:
        raise SimulationError("unresolved harness link placeholder")
    try:
        bytes.fromhex(patched[2:])
    except ValueError as exc:
        raise SimulationError("patched harness creation code is not hex") from exc
    return patched


def build_harness_manifest(temp_dir: Path) -> Path:
    _ensure_generated_harness()
    out = temp_dir / "harness-out"
    cache = temp_dir / "harness-cache"
    env = _sanitized_env(FOUNDRY_PROFILE="task10_runtime", FOUNDRY_VIA_IR="false")
    _run(
        [
            "forge",
            "build",
            "--root",
            str(CONTRACTS),
            "-C",
            "script/task18",
            "--out",
            str(out),
            "--cache-path",
            str(cache),
            "--force",
        ],
        env=env,
    )
    artifact_path = out / "GenesisEscrowLowRaiseHarness.sol" / "GenesisEscrowLowRaiseHarness.json"
    artifact = json.loads(artifact_path.read_text(encoding="utf-8"))
    canonical = json.loads(CANONICAL_MANIFEST.read_text(encoding="utf-8"))
    canonical_genesis = canonical["contracts"]["genesisEscrow"]
    creation_code = _patch_links(
        artifact["bytecode"]["object"], artifact, canonical_genesis["sentinelLinks"]
    )

    harness_source = HARNESS_SOURCE.read_bytes()
    production_source = PRODUCTION_SOURCE.read_bytes()
    canonical["contracts"]["genesisEscrow"] = {
        "contractName": "GenesisEscrowLowRaiseHarness",
        "sourcePath": "script/task18/GenesisEscrowLowRaiseHarness.sol",
        "creationCode": creation_code,
        "sentinelLinks": canonical_genesis["sentinelLinks"],
    }
    canonical["task18Harness"] = {
        "admission": "NON_PRODUCTION_LOCAL_SIMULATION_ONLY",
        "semanticChangeCount": 1,
        "semanticChange": "remove the production 1 ETH minRaise floor",
        "productionSourceSha256": hashlib.sha256(production_source).hexdigest(),
        "harnessSourceSha256": hashlib.sha256(harness_source).hexdigest(),
        "compiler": "solc-0.8.26 optimizer-200 evm-cancun viaIR-false",
    }
    manifest_path = temp_dir / "task18-harness-manifest.json"
    manifest_path.write_text(json.dumps(canonical, sort_keys=True, separators=(",", ":")), encoding="utf-8")
    return manifest_path


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _validate_simulation_receipt(receipt: dict, lane_a_core: Path, lane_b_core: Path) -> None:
    expected = {
        "receiptType": "metf.task18.dual-lane-local-simulation",
        "schemaVersion": 1,
        "chainId": 46630,
        "status": "PASS_WITH_PRODUCTION_LIFECYCLE_BLOCKED_BY_1_ETH_FLOOR",
        "broadcast": False,
        "rpcUsed": False,
        "keystoreUsed": False,
        "harnessAdmission": "NON_PRODUCTION_LOCAL_SIMULATION_ONLY",
        "harnessSemanticChangeCount": 1,
        "laneAProductionBytecode": True,
        "laneALifecycleCapitalBlocked": True,
        "laneALowRaiseOpenRejected": True,
        "laneAProductionMinRaiseWei": 10**18,
        "laneBProductionBytecode": False,
        "laneBStatus": "PASS",
        "laneBGenesisWei": 6 * 10**15,
        "laneBMinRaiseWei": 6 * 10**15,
        "laneBMinExecutableTrancheWei": 594 * 10**12,
        "laneBReservedFeeWei": 60 * 10**12,
        "laneBBasketBudgetWei": 5_940 * 10**12,
        "laneBTrancheCount": 10,
        "laneBEqualTrancheWei": 594 * 10**12,
        "laneBTrancheTotalWei": 5_940 * 10**12,
        "laneBFounderSeedWei": 6,
        "laneBSeedBasketWei": 5,
        "laneBSeedLpBudgetWei": 1,
        "laneBNftPermanentlyLocked": True,
        "laneBFinalAccountingExact": True,
        "laneAContractCount": 8,
        "laneBContractCount": 8,
        "laneASetupErased": True,
        "laneBSetupErased": True,
        "laneAActionCount": 3,
        "laneBActionCount": 37,
    }
    for key, value in expected.items():
        if receipt.get(key) != value:
            raise SimulationError(f"dual-lane receipt field mismatch: {key}")
    if receipt.get("laneBCollectorFeesWei") != (
        receipt.get("laneBGenesisFeeWei", 0)
        + receipt.get("laneBZapBuyFeeWei", 0)
        + receipt.get("laneBZapSellFeeWei", 0)
    ):
        raise SimulationError("dual-lane fee accounting is not exact")
    for index in range(5):
        if not isinstance(receipt.get(f"laneBInKindPaid{index}"), int) or receipt[f"laneBInKindPaid{index}"] <= 0:
            raise SimulationError("dual-lane in-kind leg is zero")
    if receipt.get("laneACoreReceiptSha256") != "0x" + _sha256(lane_a_core):
        raise SimulationError("Lane A core receipt hash differs")
    if receipt.get("laneBCoreReceiptSha256") != "0x" + _sha256(lane_b_core):
        raise SimulationError("Lane B core receipt hash differs")
    for prefix in ("laneA", "laneB"):
        addresses: set[str] = set()
        for name in (
            "Metf",
            "BasketVault",
            "ZapRouter",
            "FeeCollector",
            "FeeHook",
            "GenesisEscrow",
            "LiquiditySeedEscrow",
            "LiquidityLock",
        ):
            address = receipt.get(f"{prefix}{name}Address")
            codehash = receipt.get(f"{prefix}{name}Codehash")
            if not isinstance(address, str) or len(address) != 42 or int(address, 16) == 0:
                raise SimulationError(f"{prefix} {name} address is invalid")
            if not isinstance(codehash, str) or len(codehash) != 66 or int(codehash, 16) == 0:
                raise SimulationError(f"{prefix} {name} codehash is invalid")
            addresses.add(address.lower())
        if len(addresses) != 8:
            raise SimulationError(f"{prefix} contract addresses are not unique")
    for prefix, count in (("laneA", 3), ("laneB", 37)):
        for index in range(count):
            calldata_hash = receipt.get(f"{prefix}Action{index}CalldataHash")
            gas_used = receipt.get(f"{prefix}Action{index}GasUsed")
            if not isinstance(calldata_hash, str) or len(calldata_hash) != 66:
                raise SimulationError(f"{prefix} action calldata hash is invalid")
            if not isinstance(gas_used, int) or gas_used <= 0:
                raise SimulationError(f"{prefix} action gas measurement is invalid")


def _atomic_json(path: Path, value: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        mode="w", encoding="utf-8", dir=path.parent, prefix=f".{path.name}.", delete=False
    ) as handle:
        temporary = Path(handle.name)
        json.dump(value, handle, sort_keys=True, indent=2)
        handle.write("\n")
    os.replace(temporary, path)


def _export_portable_core(source: Path, target: Path, runtime_directory_name: str) -> None:
    core = json.loads(source.read_text(encoding="utf-8"))
    contracts = core.get("buildAttestation", {}).get("contracts", {})
    if not isinstance(contracts, dict) or len(contracts) != 12:
        raise SimulationError("core receipt does not attest exactly twelve runtime artifacts")
    runtime_directory = target.parent / runtime_directory_name
    runtime_directory.mkdir(parents=True, exist_ok=True)
    for name, attestation in contracts.items():
        if not isinstance(attestation, dict):
            raise SimulationError(f"core runtime attestation is malformed: {name}")
        source_runtime = Path(str(attestation.get("runtimeFile", "")))
        if not source_runtime.is_file():
            raise SimulationError(f"core runtime artifact is missing: {name}")
        raw = source_runtime.read_bytes()
        expected_hash = str(attestation.get("runtimeFileSha256", "")).removeprefix("0x")
        if hashlib.sha256(raw).hexdigest() != expected_hash:
            raise SimulationError(f"core runtime artifact hash differs: {name}")
        target_runtime = runtime_directory / f"{name}.runtime"
        target_runtime.write_bytes(raw)
        attestation["runtimeFile"] = str(Path(runtime_directory_name) / target_runtime.name)
    _atomic_json(target, core)


def execute(receipt_path: Path) -> dict:
    if shutil.which("forge") is None:
        raise SimulationError("forge is not installed")
    receipt_path = receipt_path.resolve()
    receipt_path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".task18-dual-", dir=CONTRACTS) as temp_raw:
        temp_dir = Path(temp_raw)
        harness_manifest = build_harness_manifest(temp_dir)
        lane_a_receipt = temp_dir / "lane-a-receipt.json"
        lane_b_receipt = temp_dir / "lane-b-receipt.json"
        simulation_out = temp_dir / "simulation-out"
        simulation_cache = temp_dir / "simulation-cache"
        env = _sanitized_env(FOUNDRY_PROFILE="task18_rehearsal")
        _run(
            [
                "forge",
                "script",
                SCRIPT_TARGET,
                "--sig",
                "dryRunLaneAAndWrite(string)",
                str(lane_a_receipt),
                "--out",
                str(simulation_out),
                "--cache-path",
                str(simulation_cache),
                "--force",
            ],
            env=env,
        )
        _run(
            [
                "forge",
                "script",
                SCRIPT_TARGET,
                "--sig",
                "dryRunLaneBAndWrite(string,string)",
                str(lane_b_receipt),
                str(harness_manifest),
                "--out",
                str(simulation_out),
                "--cache-path",
                str(simulation_cache),
            ],
            env=env,
        )
        lane_a_core = Path(str(lane_a_receipt) + ".core.json")
        lane_b_core = Path(str(lane_b_receipt) + ".core.json")
        lane_a = json.loads(lane_a_receipt.read_text(encoding="utf-8"))
        lane_b = json.loads(lane_b_receipt.read_text(encoding="utf-8"))
        for key in (
            "receiptType",
            "schemaVersion",
            "chainId",
            "status",
            "broadcast",
            "rpcUsed",
            "keystoreUsed",
            "syntheticFixtureSigners",
            "gasMeasurementKind",
            "productionManifestSha256",
            "productionCompilerIdentity",
            "productionCompilerInputSha256",
            "productionCompilerOutputSha256",
            "productionGenesisSourceSha256",
            "harnessAdmission",
            "harnessSemanticChangeCount",
            "harnessSemanticChange",
            "harnessGeneratedSourceSha256",
            "harnessGeneratorSha256",
            "harnessCompiler",
        ):
            if lane_a.get(key) != lane_b.get(key):
                raise SimulationError(f"split receipt common field mismatch: {key}")
        receipt = dict(lane_b)
        receipt.update({key: value for key, value in lane_a.items() if key.startswith("laneA")})
        _validate_simulation_receipt(receipt, lane_a_core, lane_b_core)

        canonical = json.loads(CANONICAL_MANIFEST.read_text(encoding="utf-8"))
        harness = json.loads(harness_manifest.read_text(encoding="utf-8"))
        graph_calldata = {
            "artifactType": "metf.task18.dual-lane-graph-calldata",
            "schemaVersion": 1,
            "chainId": 46630,
            "broadcast": False,
            "laneA": build_graph_calldata(json.loads(lane_a_core.read_text()), canonical),
            "laneB": build_graph_calldata(json.loads(lane_b_core.read_text()), harness),
        }
        if len(graph_calldata["laneA"]) != 24 or len(graph_calldata["laneB"]) != 24:
            raise SimulationError("graph calldata is incomplete")

        lane_a_output = Path(str(receipt_path) + ".lane-a-core.json")
        lane_b_output = Path(str(receipt_path) + ".lane-b-core.json")
        harness_output = Path(str(receipt_path) + ".harness-manifest.json")
        calldata_output = Path(str(receipt_path) + ".graph-calldata.json")
        lane_a_solidity_core_hash = receipt["laneACoreReceiptSha256"]
        lane_b_solidity_core_hash = receipt["laneBCoreReceiptSha256"]
        _export_portable_core(
            lane_a_core,
            lane_a_output,
            lane_a_output.name + ".runtime",
        )
        _export_portable_core(
            lane_b_core,
            lane_b_output,
            lane_b_output.name + ".runtime",
        )
        shutil.copyfile(harness_manifest, harness_output)
        _atomic_json(calldata_output, graph_calldata)

        receipt["laneASolidityCoreReceiptSha256"] = lane_a_solidity_core_hash
        receipt["laneBSolidityCoreReceiptSha256"] = lane_b_solidity_core_hash
        receipt["laneACoreReceiptSha256"] = "0x" + _sha256(lane_a_output)
        receipt["laneBCoreReceiptSha256"] = "0x" + _sha256(lane_b_output)
        receipt["laneASolidityReceiptSha256"] = _sha256(lane_a_receipt)
        receipt["laneBSolidityReceiptSha256"] = _sha256(lane_b_receipt)
        receipt["localArtifacts"] = {
            "laneACoreReceipt": lane_a_output.name,
            "laneACoreReceiptSha256": _sha256(lane_a_output),
            "laneBCoreReceipt": lane_b_output.name,
            "laneBCoreReceiptSha256": _sha256(lane_b_output),
            "harnessManifest": harness_output.name,
            "harnessManifestSha256": _sha256(harness_output),
            "graphCalldata": calldata_output.name,
            "graphCalldataSha256": _sha256(calldata_output),
        }
        _atomic_json(receipt_path, receipt)
    return receipt


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--receipt",
        type=Path,
        default=ROOT / "deployments" / "testnet" / "task18-dual-lane-simulation.json",
    )
    args = parser.parse_args()
    receipt = execute(args.receipt)
    print(json.dumps({"status": receipt["status"], "receipt": str(args.receipt.resolve())}, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
