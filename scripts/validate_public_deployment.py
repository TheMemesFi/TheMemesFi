#!/usr/bin/env python3
"""Validate the only deployment receipt the public wallet may load.

The Task-10 receipt deliberately remains non-public and quote-pending.  This
validator derives a separate public receipt from six top-level,
content-addressed artifacts plus their nested raw Blockscout and quote-probe
records: Task-10 deployment evidence, solc build-info, a canonical checkpoint,
eight source-verification records, a live quote-service proof and the successful
launch-gate attestation.
"""

from __future__ import annotations

import argparse
from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path, PurePosixPath
import subprocess
import sys
from typing import Any, Dict, Mapping, Optional, Sequence
from urllib.parse import parse_qs, urlparse

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    # Direct ``python scripts/...`` entry points otherwise see ``scripts/`` but
    # not the repository packages used by the proof verifier.
    sys.path.insert(0, str(ROOT))

from json_schema import JsonSchemaError, load_json, validate_json_schema
from hermetic_env import HermeticEnvironmentError, bind_command, closed_environment


DEFAULT_SCHEMA = ROOT / "release" / "public-deployment.schema.json"
DEFAULT_CANDIDATE_SCHEMA = ROOT / "release" / "public-deployment-candidate.schema.json"
CORE_EVIDENCE_KEYS = (
    "deploymentReceipt",
    "buildInfo",
    "canonicalCheckpoint",
    "sourceVerification",
    "quoteService",
)
FINAL_EVIDENCE_KEYS = CORE_EVIDENCE_KEYS + ("launchAttestation",)
LAUNCH_GATE_SOURCE_PATHS = (
    "scripts/build_canonical_checkpoint.py",
    "scripts/collect_live_quote_probes.py",
    "scripts/validate_public_deployment.py",
    "scripts/verify_public_launch.py",
    "release/public-deployment.schema.json",
    "release/public-deployment-candidate.schema.json",
    "release/public-launch-attestation.schema.json",
    "website/tests/live-quote-attestation.test.ts",
    ".github/workflows/verify-public-launch.yml",
)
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
UNDERLYING_KEYS = (
    "weth",
    "v2Router",
    "v2Factory",
    "v3Router",
    "v3Factory",
    "v3QuoterV2",
)
L1_CHAIN_IDS = {4663: 1, 46630: 11_155_111}
ROLLUP_ADDRESSES = {
    4663: "0x23a19d23e89166adedbdcb432518ab01e4272d94",
    46630: "0xdc5f8e399dbd8a9f5f87aec4c23beb12431b386d",
}
OUTBOX_ADDRESSES = {
    4663: "0xf0ce991ea4a0d2400a4ab49b20ae333f6dce3de9",
    46630: "0x8d180caf588f3da027bef1f42a106da93f90b166",
}
SEND_ROOT_UPDATED_TOPIC = "0xb4df3847300f076a369cd76d2314b470a1194d9e8a6bb97f1860aee88a5f6748"
ASSERTION_CONFIRMED_TOPIC = "0xfc42829b29c259a7370ab56c8f69fce23b5f351a9ce151da453281993ec0090c"
TOKEN_SYMBOLS = ("CASHCAT", "DIH", "ARROW", "MARIAN", "4663")
EXPLORERS = {
    4663: "https://robinhoodchain.blockscout.com",
    46630: "https://explorer.testnet.chain.robinhood.com",
}
MAINNET_V3_QUOTER_V2 = "0x33e885ed0ec9bf04ecfb19341582aadcb4c8a9e7"
FORBIDDEN_PUBLIC_MARKERS = ("pending", "placeholder", "fixture", "localhost", ".example")
EXPECTED_GAS_POLICY = {
    "poolRouterOverhead": 280_000,
    "zapInBase": 850_000,
    "zapOutBase": 1_300_000,
    "v2Leg": 180_000,
}
SERVICE_ARTIFACT_PATHS = (
    "website/api/quote.ts",
    "website/server/bootstrap.ts",
    "website/server/quote-engine.ts",
    "website/server/viem-quote-source.ts",
    "website/src/config.ts",
    "website/package.json",
    "website/package-lock.json",
    "website/tsconfig.json",
    "website/vercel.json",
)


class PublicDeploymentError(ValueError):
    pass


def _exact(value: Any, keys: Sequence[str], label: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping) or set(value) != set(keys):
        raise PublicDeploymentError("{} must contain exactly {}".format(label, ", ".join(keys)))
    return value


def _sha(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _canonical(value: Any) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def _canonical_path(value: Any, label: str) -> str:
    if not isinstance(value, str) or not value or "\\" in value or "\x00" in value:
        raise PublicDeploymentError("{} path is not canonical".format(label))
    path = PurePosixPath(value)
    if path.is_absolute() or any(part in ("", ".", "..") for part in path.parts):
        raise PublicDeploymentError("{} path is not canonical".format(label))
    return path.as_posix()


def _artifact(
    reference: Any,
    *,
    root: Path,
    chain_id: int,
    commit: str,
    label: str,
) -> tuple[Path, Any]:
    item = _exact(reference, ("path", "sha256"), label)
    relative = _canonical_path(item["path"], label)
    required_prefix = "release/evidence/{}/{}/".format(chain_id, commit)
    if not relative.startswith(required_prefix):
        raise PublicDeploymentError("{} must live below {}".format(label, required_prefix))
    path = root / relative
    try:
        resolved = path.resolve(strict=True)
    except OSError as exc:
        raise PublicDeploymentError("{} artifact is missing".format(label)) from exc
    if root != resolved and root not in resolved.parents:
        raise PublicDeploymentError("{} escapes the repository".format(label))
    if path.is_symlink() or not path.is_file():
        raise PublicDeploymentError("{} artifact is missing or symlinked".format(label))
    raw = path.read_bytes()
    if item.get("sha256") != _sha(raw):
        raise PublicDeploymentError("{} SHA-256 mismatch".format(label))
    return path, load_json(path, label)


def _real_https(value: Any, *, path_suffix: Optional[str] = None) -> bool:
    if not isinstance(value, str) or any(character.isspace() for character in value):
        return False
    parsed = urlparse(value)
    if (
        parsed.scheme != "https"
        or not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
        or parsed.fragment
    ):
        return False
    host = parsed.hostname.lower()
    if host in {"localhost", "example.com", "example.org", "example.net"} or host.endswith(
        (".invalid", ".example", ".test", ".localhost")
    ):
        return False
    if path_suffix is not None and (parsed.path != path_suffix or parsed.query):
        return False
    return True


def _source_url(value: Any, explorer: str, address: str) -> bool:
    if not _real_https(value):
        return False
    parsed = urlparse(str(value))
    base = urlparse(explorer)
    if parsed.scheme != base.scheme or parsed.netloc.lower() != base.netloc.lower():
        return False
    if parsed.path.rstrip("/").lower() != "/address/{}".format(address).lower():
        return False
    query = parse_qs(parsed.query, keep_blank_values=True)
    return query == {"tab": ["contract"]}


def _reject_markers(value: Any, label: str) -> None:
    if isinstance(value, Mapping):
        for key, item in value.items():
            _reject_markers(item, "{}.{}".format(label, key))
    elif isinstance(value, list):
        for index, item in enumerate(value):
            _reject_markers(item, "{}[{}]".format(label, index))
    elif isinstance(value, str):
        lowered = value.lower()
        if any(marker in lowered for marker in FORBIDDEN_PUBLIC_MARKERS):
            raise PublicDeploymentError("{} contains a non-live marker".format(label))


def _block(value: Any, label: str) -> Mapping[str, Any]:
    item = _exact(value, ("number", "hash", "timestamp"), label)
    if (
        not isinstance(item.get("number"), int)
        or isinstance(item.get("number"), bool)
        or int(item["number"]) < 1
        or not isinstance(item.get("timestamp"), int)
        or isinstance(item.get("timestamp"), bool)
        or int(item["timestamp"]) < 1
        or not isinstance(item.get("hash"), str)
        or len(str(item["hash"])) != 66
        or int(str(item["hash"]), 16) == 0
    ):
        raise PublicDeploymentError("{} is malformed".format(label))
    return item


def _replay_task10(receipt: Mapping[str, Any], receipt_path: Path, build_info_path: Path, root: Path) -> None:
    script_root = root / "contracts" / "script"
    sys.path.insert(0, str(script_root))
    try:
        from deployment_receipt import (  # type: ignore
            validate_receipt,
            validate_schema_file,
            verify_source_attestation,
        )

        validate_schema_file(receipt, root / "deployments" / "schema.json")
        validate_receipt(receipt)
        verify_source_attestation(receipt, build_info_path, root)
    except (ImportError, OSError, ValueError) as exc:
        raise PublicDeploymentError("Task-10 deployment/build replay failed: {}".format(exc)) from exc
    finally:
        if sys.path and sys.path[0] == str(script_root):
            sys.path.pop(0)


def _validate_task10_state(receipt: Mapping[str, Any]) -> None:
    if (
        receipt.get("receiptType") != "metf.phase0.deployment"
        or receipt.get("schemaVersion") != 1
        or receipt.get("deploymentStatus") != "untrusted-rpc-archive"
        or not isinstance(receipt.get("finalizationEvidence"), Mapping)
        or receipt["finalizationEvidence"].get("trustStatus") != "untrusted-remote-rpc"
        or not isinstance(receipt.get("buildAttestation"), Mapping)
        or receipt["buildAttestation"].get("status") != "reconstructed-final"
        or receipt.get("quoteService")
        != {"status": "pending-task18", "endpoint": "", "serviceVersion": "", "evidenceSha256": ""}
    ):
        raise PublicDeploymentError(
            "Task-10 input must be a source-final remote archive with its quote service still pending"
        )


def _binding(value: Any, label: str) -> Dict[str, str]:
    item = _exact(value, ("address", "codehash"), label)
    address = str(item.get("address") or "")
    codehash = str(item.get("codehash") or "")
    try:
        valid = (
            len(address) == 42
            and address.startswith("0x")
            and int(address, 16) != 0
            and len(codehash) == 66
            and codehash.startswith("0x")
            and int(codehash, 16) != 0
        )
    except ValueError:
        valid = False
    if not valid:
        raise PublicDeploymentError("{} is not a non-zero address/codehash binding".format(label))
    return {"address": address, "codehash": codehash}


def _gas_policy(value: Any, label: str) -> Dict[str, int]:
    keys = ("poolRouterOverhead", "zapInBase", "zapOutBase", "v2Leg")
    item = _exact(value, keys, label)
    result: Dict[str, int] = {}
    for key in keys:
        amount = item.get(key)
        if not isinstance(amount, int) or isinstance(amount, bool) or amount < 1 or amount > 10_000_000:
            raise PublicDeploymentError("{}.{} is outside the closed gas-unit range".format(label, key))
        result[key] = amount
    if result != EXPECTED_GAS_POLICY:
        raise PublicDeploymentError("{} differs from the service artifact gas policy".format(label))
    return result


def _git_blob(root: Path, commit: str, relative: str, label: str = "quote service source") -> bytes:
    try:
        environment = closed_environment()
        command = bind_command(("git", "show", "{}:{}".format(commit, relative)), environment)
        result = subprocess.run(
            command,
            cwd=str(root),
            env=environment,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
    except (HermeticEnvironmentError, OSError) as exc:
        raise PublicDeploymentError("bound git executable is unavailable for {}".format(label)) from exc
    if result.returncode != 0:
        raise PublicDeploymentError("{} is absent from serviceVersion: {}".format(label, relative))
    return result.stdout


def _validate_service_artifact(value: Any, *, root: Path, commit: str, expected_sha: str) -> None:
    item = _exact(value, ("format", "files"), "quote service artifact")
    if item.get("format") != "metf.quote-service-artifact-v1":
        raise PublicDeploymentError("quote service artifact format is invalid")
    files = item.get("files")
    if not isinstance(files, list) or len(files) != len(SERVICE_ARTIFACT_PATHS):
        raise PublicDeploymentError("quote service artifact file set is incomplete")
    expected_rows = []
    for index, relative in enumerate(SERVICE_ARTIFACT_PATHS):
        row = _exact(files[index], ("path", "sha256"), "quote service artifact file")
        if row.get("path") != relative:
            raise PublicDeploymentError("quote service artifact file order/path mismatch")
        path = root / relative
        if path.is_symlink() or not path.is_file():
            raise PublicDeploymentError("quote service source is missing or symlinked: {}".format(relative))
        raw = path.read_bytes()
        if _git_blob(root, commit, relative) != raw:
            raise PublicDeploymentError("quote service source differs from serviceVersion: {}".format(relative))
        digest = _sha(raw)
        if row.get("sha256") != digest:
            raise PublicDeploymentError("quote service source drift: {}".format(relative))
        expected_rows.append({"path": relative, "sha256": digest})
    canonical = {"format": "metf.quote-service-artifact-v1", "files": expected_rows}
    if _sha(_canonical(canonical)) != expected_sha or item != canonical:
        raise PublicDeploymentError("quote service artifact SHA-256 mismatch")


def _service_evidence_identity(value: Mapping[str, Any]) -> str:
    payload = {
        "format": "metf.quote-service-identity-v1",
        "chainId": value.get("chainId"),
        "gitCommit": value.get("gitCommit"),
        "deploymentReceiptSha256": value.get("deploymentReceiptSha256"),
        "buildInfoSha256": value.get("buildInfoSha256"),
        "canonicalCheckpointSha256": value.get("canonicalCheckpointSha256"),
        "sourceVerificationSha256": value.get("sourceVerificationSha256"),
        "endpoint": value.get("endpoint"),
        "serviceVersion": value.get("serviceVersion"),
        "serviceArtifactSha256": value.get("serviceArtifactSha256"),
        "routeHash": value.get("routeHash"),
        "poolId": value.get("poolId"),
        "underlyingInfrastructure": value.get("underlyingInfrastructure"),
        "gasPolicy": value.get("gasPolicy"),
    }
    return _sha(_canonical(payload))


def _decimal(value: Any, label: str, *, positive: bool = False) -> int:
    if not isinstance(value, str) or not value.isdigit() or (len(value) > 1 and value.startswith("0")):
        raise PublicDeploymentError("{} is not a canonical unsigned decimal".format(label))
    amount = int(value)
    if positive and amount <= 0:
        raise PublicDeploymentError("{} must be positive".format(label))
    if amount >= 2**256:
        raise PublicDeploymentError("{} exceeds uint256".format(label))
    return amount


def _hash32(value: Any, label: str) -> str:
    if not isinstance(value, str) or len(value) != 66 or not value.startswith("0x"):
        raise PublicDeploymentError("{} is not a bytes32".format(label))
    try:
        if int(value, 16) == 0:
            raise PublicDeploymentError("{} is zero".format(label))
    except ValueError as exc:
        raise PublicDeploymentError("{} is not hexadecimal".format(label)) from exc
    return value


def _validate_probe_request(value: Any, *, public: Mapping[str, Any], mode: str) -> Mapping[str, Any]:
    common_keys = (
        "schemaVersion",
        "chainId",
        "account",
        "action",
        "amountIn",
        "genesisState",
        "degradedPoolExit",
        "poolId",
        "serviceVersion",
        "serviceIdentitySha256",
        "serviceArtifactSha256",
    )
    degraded = mode == "degradedSell"
    keys = common_keys if degraded else common_keys + ("routeHash",)
    item = _exact(value, keys, "quote probe request")
    quote = public["quoteService"]
    account = item.get("account")
    try:
        account_ok = isinstance(account, str) and len(account) == 42 and account.startswith("0x") and int(account, 16) != 0
    except ValueError:
        account_ok = False
    expected_mode = {
        "finalizedBuy": ("buy", 5, False),
        "recoverySell": ("sellToETH", 7, False),
        "degradedSell": ("sellToETH", None, True),
    }.get(mode)
    if expected_mode is None:
        raise PublicDeploymentError("quote probe mode is unsupported")
    if (
        item.get("schemaVersion") != 1
        or item.get("chainId") != public.get("chainId")
        or not account_ok
        or (item.get("action"), item.get("genesisState"), item.get("degradedPoolExit")) != expected_mode
        or (not degraded and item.get("routeHash") != public.get("routeHash"))
        or item.get("poolId") != public["canonicalPoolKey"].get("poolId")
        or item.get("serviceVersion") != quote.get("serviceVersion")
        or item.get("serviceIdentitySha256") != quote.get("serviceIdentitySha256")
        or item.get("serviceArtifactSha256") != quote.get("serviceArtifactSha256")
    ):
        raise PublicDeploymentError("quote probe request identity mismatch")
    _decimal(item.get("amountIn"), "quote probe request amount", positive=True)
    return item


def _validate_costs(value: Any, label: str) -> Dict[str, int]:
    keys = ("projectFee", "lpFee", "underlyingFees", "priceImpact", "gas", "total")
    item = _exact(value, keys, label)
    parts = [_decimal(item[key], "{}.{}".format(label, key)) for key in keys[:-1]]
    total = _decimal(item["total"], "{}.total".format(label))
    if sum(parts) != total:
        raise PublicDeploymentError("{} total does not close".format(label))
    return {key: _decimal(item[key], "{}.{}".format(label, key)) for key in keys}


def _tuple_decimals(value: Any, label: str, *, positive: bool) -> list[int]:
    if not isinstance(value, list) or len(value) != 5:
        raise PublicDeploymentError("{} must contain five values".format(label))
    return [_decimal(item, "{}[{}]".format(label, index), positive=positive) for index, item in enumerate(value)]


def _validate_probe_response(
    value: Any,
    *,
    public: Mapping[str, Any],
    request: Mapping[str, Any],
    observed_block: Mapping[str, Any],
) -> None:
    degraded = request.get("degradedPoolExit") is True
    common_keys = (
        "schemaVersion",
        "chainId",
        "serviceVersion",
        "serviceIdentitySha256",
        "serviceArtifactSha256",
        "action",
        "amountIn",
        "poolId",
        "quotedAtMs",
        "blockNumber",
        "blockHash",
        "routes",
        "market",
    )
    keys = common_keys if degraded else common_keys + ("routeHash",)
    item = _exact(value, keys, "quote probe response")
    identity_fields = (
        "schemaVersion",
        "chainId",
        "serviceVersion",
        "serviceIdentitySha256",
        "serviceArtifactSha256",
        "action",
        "amountIn",
        "poolId",
    ) + (() if degraded else ("routeHash",))
    for field in identity_fields:
        if item.get(field) != request.get(field):
            raise PublicDeploymentError("quote probe response differs from request at {}".format(field))
    if (
        not isinstance(item.get("quotedAtMs"), int)
        or isinstance(item.get("quotedAtMs"), bool)
        or item["quotedAtMs"] != int(observed_block["timestamp"]) * 1_000
    ):
        raise PublicDeploymentError("quote probe response timestamp is malformed")
    block_number = _decimal(item.get("blockNumber"), "quote probe response block", positive=True)
    block_hash = _hash32(item.get("blockHash"), "quote probe response block hash")
    if block_number != observed_block.get("number") or block_hash.lower() != str(observed_block.get("hash")).lower():
        raise PublicDeploymentError("quote probe response does not bind the observed block")
    expected_routes = (
        ("pool",)
        if degraded
        else ("zap",)
        if request.get("genesisState") == 7
        else ("pool", "zap")
    )
    routes = item.get("routes")
    if not isinstance(routes, list) or len(routes) != len(expected_routes):
        raise PublicDeploymentError("quote probe response route count does not match its mode")
    amount_in = _decimal(request.get("amountIn"), "quote probe request amount", positive=True)
    for index, name in enumerate(expected_routes):
        route = _exact(
            routes[index],
            ("route", "complete", "expectedOutput", "minimumOutput", "costs", "failureBehavior", "execution"),
            "quote probe route {}".format(index),
        )
        expected = _decimal(route.get("expectedOutput"), "quote expected output", positive=True)
        minimum = _decimal(route.get("minimumOutput"), "quote minimum output", positive=True)
        if route.get("route") != name or route.get("complete") is not True or minimum != expected * 9_700 // 10_000:
            raise PublicDeploymentError("quote probe route {} is incomplete or misordered".format(index))
        if not isinstance(route.get("failureBehavior"), str) or not route["failureBehavior"]:
            raise PublicDeploymentError("quote probe failure behavior is missing")
        costs = _validate_costs(route.get("costs"), "quote probe route costs")
        fee_base = amount_in if request.get("action") == "buy" else expected + costs["projectFee"]
        if (name == "zap" and costs["projectFee"] != fee_base // 100) or (
            name == "pool" and costs["projectFee"] > fee_base // 100
        ):
            raise PublicDeploymentError("quote probe project fee violates its route policy")
        execution = route.get("execution")
        if name == "pool":
            execution = _exact(execution, ("kind", "amountIn", "amountOutMinimum", "value"), "pool execution")
            if (
                execution.get("kind") != "pool"
                or _decimal(execution.get("amountIn"), "pool amount", positive=True) != amount_in
                or _decimal(execution.get("amountOutMinimum"), "pool minimum", positive=True) != minimum
                or _decimal(execution.get("value"), "pool value")
                != (amount_in if request.get("action") == "buy" else 0)
            ):
                raise PublicDeploymentError("quote probe pool execution mismatch")
        elif request.get("action") == "buy":
            execution = _exact(
                execution,
                ("kind", "ethSplits", "minTokenOut", "expectedTokenRefunds", "minShares", "value"),
                "Zap-in execution",
            )
            splits = _tuple_decimals(execution.get("ethSplits"), "Zap-in splits", positive=True)
            _tuple_decimals(execution.get("minTokenOut"), "Zap-in minima", positive=True)
            _tuple_decimals(execution.get("expectedTokenRefunds"), "Zap-in refunds", positive=False)
            if (
                execution.get("kind") != "zapIn"
                or _decimal(execution.get("minShares"), "Zap-in minimum shares", positive=True) != minimum
                or _decimal(execution.get("value"), "Zap-in value", positive=True) != amount_in
                or sum(splits) != amount_in - amount_in // 100
            ):
                raise PublicDeploymentError("quote probe Zap-in execution mismatch")
        else:
            execution = _exact(
                execution,
                ("kind", "shares", "minEthPerLeg", "minTotalEth"),
                "Zap-out execution",
            )
            _tuple_decimals(execution.get("minEthPerLeg"), "Zap-out minima", positive=True)
            if (
                execution.get("kind") != "zapOut"
                or _decimal(execution.get("shares"), "Zap-out shares", positive=True) != amount_in
                or _decimal(execution.get("minTotalEth"), "Zap-out minimum", positive=True) != minimum
            ):
                raise PublicDeploymentError("quote probe Zap-out execution mismatch")

    if degraded or request.get("genesisState") == 7:
        if item.get("market") is not None:
            raise PublicDeploymentError("exception-mode quote probe must not fabricate market telemetry")
        return
    market = _exact(
        item.get("market"),
        ("indicativeNav", "executableEthExit", "executableEthExitIncludesProjectFee", "poolMarketPrice", "premiumDiscountBps", "basket"),
        "quote probe market",
    )
    for field in ("indicativeNav", "executableEthExit", "poolMarketPrice"):
        _decimal(market.get(field), "market {}".format(field), positive=True)
    if market.get("executableEthExitIncludesProjectFee") is not True:
        raise PublicDeploymentError("quote probe market fee fact is missing")
    if not isinstance(market.get("premiumDiscountBps"), int) or isinstance(market.get("premiumDiscountBps"), bool):
        raise PublicDeploymentError("quote probe premium/discount is malformed")
    basket = market.get("basket")
    if not isinstance(basket, list) or len(basket) != 5:
        raise PublicDeploymentError("quote probe market basket is incomplete")
    weights = []
    for index, symbol in enumerate(TOKEN_SYMBOLS):
        row = _exact(
            basket[index],
            ("symbol", "amountPerMetf", "startWeightBps", "currentWeightBps"),
            "quote probe market basket row",
        )
        if row.get("symbol") != symbol or row.get("startWeightBps") != 2000:
            raise PublicDeploymentError("quote probe market basket order/start weight mismatch")
        _decimal(row.get("amountPerMetf"), "market amount per mETF")
        weight = row.get("currentWeightBps")
        if not isinstance(weight, int) or isinstance(weight, bool) or weight < 0 or weight > 10_000:
            raise PublicDeploymentError("quote probe market weight is malformed")
        weights.append(weight)
    if sum(weights) != 10_000:
        raise PublicDeploymentError("quote probe market weights do not total 100 percent")


def _validate_source_evidence(
    evidence: Any,
    *,
    public: Mapping[str, Any],
    deployment_sha: str,
    build_info_sha: str,
) -> None:
    item = _exact(
        evidence,
        (
            "evidenceType",
            "schemaVersion",
            "status",
            "chainId",
            "gitCommit",
            "deploymentReceiptSha256",
            "buildInfoSha256",
            "verificationBlock",
            "contracts",
        ),
        "source verification evidence",
    )
    if (
        item.get("evidenceType") != "metf.phase0.source-verification"
        or item.get("schemaVersion") != 1
        or item.get("status") != "verified"
        or item.get("chainId") != public.get("chainId")
        or item.get("gitCommit") != public.get("gitCommit")
        or item.get("deploymentReceiptSha256") != deployment_sha
        or item.get("buildInfoSha256") != build_info_sha
    ):
        raise PublicDeploymentError("source verification identity mismatch")
    verification_block = _block(item.get("verificationBlock"), "source verification block")
    if int(verification_block["number"]) < int(public["deploymentBlock"]["number"]):
        raise PublicDeploymentError("source verification predates deployment")
    contracts = _exact(item.get("contracts"), PROJECT_KEYS, "source verification contracts")
    explorer = str(public["explorerBaseUrl"])
    for key in PROJECT_KEYS:
        row = _exact(
            contracts[key],
            ("address", "codehash", "deploymentTx", "sourceVerificationUrl", "status"),
            "source verification {}".format(key),
        )
        public_row = public["contracts"][key]
        if (
            row.get("status") != "verified"
            or row.get("address") != public_row.get("address")
            or row.get("codehash") != public_row.get("codehash")
            or row.get("deploymentTx") != public_row.get("deploymentTx")
            or row.get("sourceVerificationUrl") != public_row.get("sourceVerificationUrl")
            or not _source_url(row.get("sourceVerificationUrl"), explorer, str(row.get("address")))
        ):
            raise PublicDeploymentError("source verification mismatch for {}".format(key))


def _header_uint(value: Any, label: str) -> int:
    if not isinstance(value, bytes) or (value and value[0] == 0):
        raise PublicDeploymentError("{} is not a canonical RLP integer".format(label))
    return int.from_bytes(value, "big") if value else 0


def _utc_timestamp(value: Any, label: str) -> int:
    if not isinstance(value, str) or not value.endswith("Z"):
        raise PublicDeploymentError("{} is not a UTC timestamp".format(label))
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise PublicDeploymentError("{} is malformed".format(label)) from exc
    if parsed.tzinfo is None or parsed.utcoffset() != timezone.utc.utcoffset(parsed):
        raise PublicDeploymentError("{} is not a UTC timestamp".format(label))
    return int(parsed.timestamp())


def _canonical_hex_int(value: Any, label: str, *, positive: bool = False) -> int:
    if not isinstance(value, str) or not value.startswith("0x"):
        raise PublicDeploymentError("{} is not a canonical hex integer".format(label))
    try:
        number = int(value, 16)
    except ValueError as exc:
        raise PublicDeploymentError("{} is malformed".format(label)) from exc
    if number < 0 or value.lower() != hex(number) or (positive and number == 0):
        raise PublicDeploymentError("{} is not a canonical hex integer".format(label))
    return number


def _nonzero_address(value: Any, label: str) -> str:
    if not isinstance(value, str) or len(value) != 42 or not value.startswith("0x"):
        raise PublicDeploymentError("{} is not an address".format(label))
    try:
        if int(value, 16) == 0:
            raise PublicDeploymentError("{} is zero".format(label))
    except ValueError as exc:
        raise PublicDeploymentError("{} is malformed".format(label)) from exc
    return value.lower()


def _validate_l1_confirmation_receipt(
    response: Any,
    *,
    transaction_hash: str,
    send_root: str,
    rollup_address: str,
    outbox_address: str,
) -> str:
    envelope = _exact(response, ("jsonrpc", "id", "result"), "L1 confirmation RPC response")
    if envelope.get("jsonrpc") != "2.0" or envelope.get("id") != 2:
        raise PublicDeploymentError("L1 confirmation RPC envelope is malformed")
    receipt = envelope.get("result")
    if not isinstance(receipt, Mapping):
        raise PublicDeploymentError("L1 confirmation receipt is missing")
    receipt_hash = _hash32(receipt.get("transactionHash"), "L1 confirmation receipt transaction hash")
    block_hash = _hash32(receipt.get("blockHash"), "L1 confirmation receipt block hash")
    block_number = _canonical_hex_int(
        receipt.get("blockNumber"), "L1 confirmation receipt block number", positive=True
    )
    rollup = _nonzero_address(receipt.get("to"), "L1 confirmation Rollup target")
    if receipt_hash.lower() != transaction_hash.lower() or receipt.get("status") != "0x1":
        raise PublicDeploymentError("L1 confirmation transaction did not succeed")
    logs = receipt.get("logs")
    if not isinstance(logs, list):
        raise PublicDeploymentError("L1 confirmation receipt logs are missing")
    send_logs: list[Mapping[str, Any]] = []
    assertion_logs: list[Mapping[str, Any]] = []
    for log in logs:
        if not isinstance(log, Mapping):
            raise PublicDeploymentError("L1 confirmation receipt log is malformed")
        topics = log.get("topics")
        if not isinstance(topics, list) or not topics:
            continue
        if str(topics[0]).lower() == SEND_ROOT_UPDATED_TOPIC:
            send_logs.append(log)
        elif str(topics[0]).lower() == ASSERTION_CONFIRMED_TOPIC:
            assertion_logs.append(log)
    if len(send_logs) != 1 or len(assertion_logs) != 1:
        raise PublicDeploymentError("L1 confirmation receipt lacks the exact Nitro confirmation events")

    send_log = send_logs[0]
    assertion_log = assertion_logs[0]

    def common(log: Mapping[str, Any], label: str) -> None:
        if (
            str(log.get("transactionHash") or "").lower() != transaction_hash.lower()
            or str(log.get("blockHash") or "").lower() != block_hash.lower()
            or _canonical_hex_int(log.get("blockNumber"), "{} block number".format(label), positive=True)
            != block_number
            or log.get("removed") is not False
        ):
            raise PublicDeploymentError("{} is not bound to the successful receipt".format(label))

    common(send_log, "L1 SendRootUpdated log")
    common(assertion_log, "L1 AssertionConfirmed log")
    send_topics = send_log.get("topics")
    assertion_topics = assertion_log.get("topics")
    if not isinstance(send_topics, list) or len(send_topics) != 3 or send_log.get("data") != "0x":
        raise PublicDeploymentError("L1 SendRootUpdated log is malformed")
    if not isinstance(assertion_topics, list) or len(assertion_topics) != 2:
        raise PublicDeploymentError("L1 AssertionConfirmed log is malformed")
    confirmed_send_root = _hash32(send_topics[1], "L1 confirmed send root")
    confirmed_l2_hash = _hash32(send_topics[2], "L1 confirmed L2 block hash")
    assertion_data = assertion_log.get("data")
    if not isinstance(assertion_data, str) or len(assertion_data) != 130 or not assertion_data.startswith("0x"):
        raise PublicDeploymentError("L1 AssertionConfirmed data is malformed")
    assertion_block_hash = _hash32("0x" + assertion_data[2:66], "L1 assertion L2 block hash")
    assertion_send_root = _hash32("0x" + assertion_data[66:130], "L1 assertion send root")
    _hash32(assertion_topics[1], "L1 assertion hash")
    if (
        confirmed_send_root.lower() != send_root.lower()
        or assertion_send_root.lower() != send_root.lower()
        or assertion_block_hash.lower() != confirmed_l2_hash.lower()
        or rollup != rollup_address.lower()
        or _nonzero_address(send_log.get("address"), "L1 Outbox") != outbox_address.lower()
        or _nonzero_address(assertion_log.get("address"), "L1 Rollup") != rollup_address.lower()
    ):
        raise PublicDeploymentError("L1 confirmation events do not bind the Blockscout send root")
    return confirmed_l2_hash


def _validate_canonical_checkpoint(
    evidence: Any,
    *,
    public: Mapping[str, Any],
    task10: Mapping[str, Any],
    deployment_sha: str,
    root: Path,
    reserved_paths: set[Path],
) -> set[Path]:
    item = _exact(
        evidence,
        (
            "checkpointType",
            "schemaVersion",
            "trustStatus",
            "chainId",
            "gitCommit",
            "deploymentReceiptSha256",
            "explorerBlockUrl",
            "blockscout",
            "l1Confirmation",
            "rawHeader",
            "block",
            "accounts",
        ),
        "canonical checkpoint",
    )
    if (
        item.get("checkpointType") != "metf.phase0.canonical-checkpoint"
        or item.get("schemaVersion") != 1
        or item.get("trustStatus") != "blockscout-confirmed-mpt"
        or item.get("chainId") != public.get("chainId")
        or item.get("gitCommit") != public.get("gitCommit")
        or item.get("deploymentReceiptSha256") != deployment_sha
    ):
        raise PublicDeploymentError("canonical checkpoint identity mismatch")
    block = _exact(item.get("block"), ("number", "hash", "stateRoot", "timestamp"), "canonical checkpoint block")
    number = block.get("number")
    timestamp = block.get("timestamp")
    if (
        not isinstance(number, int)
        or isinstance(number, bool)
        or number < 1
        or not isinstance(timestamp, int)
        or isinstance(timestamp, bool)
        or timestamp < 1
    ):
        raise PublicDeploymentError("canonical checkpoint block number/timestamp is malformed")
    block_hash = _hash32(block.get("hash"), "canonical checkpoint block hash")
    state_root = _hash32(block.get("stateRoot"), "canonical checkpoint state root")
    deployment_block = public.get("deploymentBlock")
    if (
        not isinstance(deployment_block, Mapping)
        or number < int(deployment_block.get("number", 0))
        or timestamp < int(deployment_block.get("timestamp", 0))
    ):
        raise PublicDeploymentError("canonical checkpoint predates the deployment block")
    expected_url = "{}/block/{}".format(public["explorerBaseUrl"], number)
    if item.get("explorerBlockUrl") != expected_url or not _real_https(item.get("explorerBlockUrl")):
        raise PublicDeploymentError("canonical checkpoint lacks the fixed independent explorer URL")

    blockscout = _exact(
        item.get("blockscout"),
        ("apiUrl", "observedAtUtc", "response"),
        "canonical checkpoint Blockscout observation",
    )
    expected_api_url = "{}/api/v2/blocks/{}".format(
        public["explorerBaseUrl"], deployment_block["number"]
    )
    if blockscout.get("apiUrl") != expected_api_url or not _real_https(blockscout.get("apiUrl")):
        raise PublicDeploymentError("canonical checkpoint Blockscout API URL is not canonical")
    blockscout_path, blockscout_response = _artifact(
        blockscout.get("response"),
        root=root,
        chain_id=int(public["chainId"]),
        commit=str(public["gitCommit"]),
        label="canonical checkpoint Blockscout response",
    )
    if blockscout_path.resolve() in reserved_paths:
        raise PublicDeploymentError("canonical checkpoint Blockscout response must be a distinct artifact")
    if not isinstance(blockscout_response, Mapping):
        raise PublicDeploymentError("canonical checkpoint Blockscout response must be an object")
    response_hash = _hash32(
        blockscout_response.get("hash"), "canonical checkpoint Blockscout block hash"
    )
    response_timestamp = _utc_timestamp(
        blockscout_response.get("timestamp"), "canonical checkpoint Blockscout block timestamp"
    )
    arbitrum = blockscout_response.get("arbitrum")
    commitment = arbitrum.get("commitment_transaction") if isinstance(arbitrum, Mapping) else None
    confirmation = arbitrum.get("confirmation_transaction") if isinstance(arbitrum, Mapping) else None
    if not isinstance(commitment, Mapping):
        raise PublicDeploymentError("canonical checkpoint lacks Blockscout commitment finality")
    if not isinstance(confirmation, Mapping):
        raise PublicDeploymentError("canonical checkpoint lacks Blockscout state confirmation")
    _hash32(
        commitment.get("hash"), "canonical checkpoint Blockscout commitment transaction"
    )
    commitment_timestamp = _utc_timestamp(
        commitment.get("timestamp"), "canonical checkpoint Blockscout commitment timestamp"
    )
    _hash32(
        confirmation.get("hash"), "canonical checkpoint Blockscout confirmation transaction"
    )
    confirmation_timestamp = _utc_timestamp(
        confirmation.get("timestamp"), "canonical checkpoint Blockscout confirmation timestamp"
    )
    observed_timestamp = _utc_timestamp(
        blockscout.get("observedAtUtc"), "canonical checkpoint Blockscout observation timestamp"
    )
    if (
        blockscout_response.get("height") != deployment_block["number"]
        or response_hash.lower() != str(deployment_block["hash"]).lower()
        or response_timestamp != deployment_block["timestamp"]
        or blockscout_response.get("type") != "block"
        or blockscout_response.get("is_pending_update") is not False
        or arbitrum.get("status") != "Confirmed on base"
        or commitment.get("status") != "finalized"
        or confirmation.get("status") != "finalized"
        or commitment_timestamp < deployment_block["timestamp"]
        or confirmation_timestamp < commitment_timestamp
        or observed_timestamp < confirmation_timestamp
    ):
        raise PublicDeploymentError("canonical checkpoint Blockscout state confirmation does not bind the block")

    l1_confirmation = _exact(
        item.get("l1Confirmation"),
        ("chainId", "transactionHash", "receipt"),
        "canonical checkpoint L1 confirmation",
    )
    expected_l1_chain = L1_CHAIN_IDS[int(public["chainId"])]
    confirmation_hash = _hash32(
        l1_confirmation.get("transactionHash"), "canonical checkpoint L1 confirmation transaction"
    )
    if (
        l1_confirmation.get("chainId") != expected_l1_chain
        or confirmation_hash.lower() != str(confirmation.get("hash")).lower()
    ):
        raise PublicDeploymentError("canonical checkpoint L1 confirmation identity mismatch")
    l1_receipt_path, l1_receipt_response = _artifact(
        l1_confirmation.get("receipt"),
        root=root,
        chain_id=int(public["chainId"]),
        commit=str(public["gitCommit"]),
        label="canonical checkpoint L1 confirmation receipt",
    )
    if l1_receipt_path.resolve() in reserved_paths or l1_receipt_path.resolve() == blockscout_path.resolve():
        raise PublicDeploymentError("canonical checkpoint L1 receipt must be a distinct artifact")
    confirmed_l2_hash = _validate_l1_confirmation_receipt(
        l1_receipt_response,
        transaction_hash=confirmation_hash,
        send_root=_hash32(arbitrum.get("send_root"), "canonical checkpoint Blockscout send root"),
        rollup_address=ROLLUP_ADDRESSES[int(public["chainId"])],
        outbox_address=OUTBOX_ADDRESSES[int(public["chainId"])],
    )

    raw_header_value = item.get("rawHeader")
    if not isinstance(raw_header_value, str) or not raw_header_value.startswith("0x") or len(raw_header_value) < 4:
        raise PublicDeploymentError("canonical checkpoint raw header is malformed")
    from scanner.metf.deployment_graph import (
        GENESIS_STORAGE_SLOTS,
        ZAP_STORAGE_SLOTS,
        DeploymentGraphProofError,
        verify_deployment_storage_graph,
    )
    from scanner.metf.mpt import ProofVerificationError, decode_rlp, verify_account_proof
    from scanner.metf.rpc import keccak256
    try:
        raw_header = bytes.fromhex(raw_header_value[2:])
        decoded = decode_rlp(raw_header)
    except (ValueError, ProofVerificationError) as exc:
        raise PublicDeploymentError("canonical checkpoint raw header is invalid") from exc
    if not isinstance(decoded, list) or len(decoded) < 15:
        raise PublicDeploymentError("canonical checkpoint header has an invalid field set")
    header_state_root = decoded[3]
    if (
        not isinstance(header_state_root, bytes)
        or len(header_state_root) != 32
        or "0x" + header_state_root.hex() != state_root.lower()
        or "0x" + keccak256(raw_header).hex() != block_hash.lower()
        or block_hash.lower() != confirmed_l2_hash.lower()
        or _header_uint(decoded[8], "checkpoint block number") != number
        or _header_uint(decoded[11], "checkpoint block timestamp") != timestamp
    ):
        raise PublicDeploymentError("canonical checkpoint header hash/state root mismatch")
    accounts = _exact(
        item.get("accounts"),
        ("contracts", "tokens", "infrastructure", "underlyingInfrastructure", "routePools"),
        "canonical checkpoint accounts",
    )
    contract_accounts = _exact(accounts.get("contracts"), PROJECT_KEYS, "canonical checkpoint contract accounts")
    infrastructure_accounts = _exact(
        accounts.get("infrastructure"), INFRASTRUCTURE_KEYS, "canonical checkpoint infrastructure accounts"
    )
    underlying_accounts = _exact(
        accounts.get("underlyingInfrastructure"), UNDERLYING_KEYS, "canonical checkpoint underlying accounts"
    )
    token_accounts = accounts.get("tokens")
    route_pool_accounts = accounts.get("routePools")
    if not isinstance(token_accounts, list) or len(token_accounts) != 5:
        raise PublicDeploymentError("canonical checkpoint must contain five token accounts")
    if not isinstance(route_pool_accounts, list) or len(route_pool_accounts) != 5:
        raise PublicDeploymentError("canonical checkpoint must contain five route-pool accounts")

    seen_addresses: set[str] = set()
    proofs: Dict[str, Mapping[str, Any]] = {}

    def verify_row(
        row_value: Any,
        *,
        label: str,
        expected_address: Any,
        expected_codehash: Any,
        storage_slots: Optional[int] = None,
    ) -> Mapping[str, Any]:
        row = _exact(row_value, ("address", "codehash", "proof"), label)
        proof = _exact(
            row.get("proof"),
            ("address", "accountProof", "balance", "codeHash", "nonce", "storageHash", "storageProof"),
            "{} proof".format(label),
        )
        if (
            row.get("address") != expected_address
            or row.get("codehash") != expected_codehash
            or str(proof.get("address") or "").lower() != str(expected_address).lower()
            or str(proof.get("codeHash") or "").lower() != str(expected_codehash).lower()
        ):
            raise PublicDeploymentError("{} binding mismatch".format(label))
        normalized_address = str(expected_address).lower()
        if normalized_address in seen_addresses:
            raise PublicDeploymentError("canonical checkpoint account addresses must be unique")
        seen_addresses.add(normalized_address)
        storage_proof = proof.get("storageProof")
        if storage_slots is not None:
            if not isinstance(storage_proof, list) or len(storage_proof) != storage_slots:
                raise PublicDeploymentError("{} storage proof is incomplete".format(label))
        elif storage_proof != []:
            raise PublicDeploymentError("{} must contain only its account proof".format(label))
        try:
            verified = verify_account_proof(
                state_root=state_root,
                address=str(expected_address),
                proof_result=dict(proof),
            )
        except ProofVerificationError as exc:
            raise PublicDeploymentError("{} MPT proof failed".format(label)) from exc
        if verified.code_hash.lower() != str(expected_codehash).lower():
            raise PublicDeploymentError("{} codehash mismatch".format(label))
        return proof

    for key in PROJECT_KEYS:
        proofs[key] = verify_row(
            contract_accounts[key],
            label="canonical checkpoint contract {}".format(key),
            expected_address=public["contracts"][key]["address"],
            expected_codehash=public["contracts"][key]["codehash"],
            storage_slots=(
                len(ZAP_STORAGE_SLOTS)
                if key == "zapRouter"
                else len(GENESIS_STORAGE_SLOTS) if key == "genesisEscrow" else None
            ),
        )
    for index, expected in enumerate(public["tokens"]):
        row = _exact(
            token_accounts[index],
            ("index", "symbol", "account"),
            "canonical checkpoint token account {}".format(index),
        )
        if row.get("index") != index or row.get("symbol") != expected.get("symbol"):
            raise PublicDeploymentError("canonical checkpoint token account order mismatch")
        verify_row(
            row.get("account"),
            label="canonical checkpoint token {}".format(expected["symbol"]),
            expected_address=expected["address"],
            expected_codehash=expected["codehash"],
        )
    for key in INFRASTRUCTURE_KEYS:
        verify_row(
            infrastructure_accounts[key],
            label="canonical checkpoint infrastructure {}".format(key),
            expected_address=public["infrastructure"][key]["address"],
            expected_codehash=public["infrastructure"][key]["codehash"],
        )
    for key in UNDERLYING_KEYS:
        verify_row(
            underlying_accounts[key],
            label="canonical checkpoint underlying {}".format(key),
            expected_address=public["underlyingInfrastructure"][key]["address"],
            expected_codehash=public["underlyingInfrastructure"][key]["codehash"],
        )
    for index, expected in enumerate(public["routes"]):
        row = _exact(
            route_pool_accounts[index],
            ("index", "token", "account"),
            "canonical checkpoint route-pool account {}".format(index),
        )
        if row.get("index") != index or row.get("token") != expected.get("token"):
            raise PublicDeploymentError("canonical checkpoint route-pool account order mismatch")
        verify_row(
            row.get("account"),
            label="canonical checkpoint route pool {}".format(index),
            expected_address=expected["pool"],
            expected_codehash=expected["poolCodehash"],
        )

    try:
        graph = verify_deployment_storage_graph(
            state_root=state_root,
            zap_address=str(public["contracts"]["zapRouter"]["address"]),
            zap_codehash=str(public["contracts"]["zapRouter"]["codehash"]),
            zap_proof=proofs["zapRouter"],
            genesis_address=str(public["contracts"]["genesisEscrow"]["address"]),
            genesis_codehash=str(public["contracts"]["genesisEscrow"]["codehash"]),
            genesis_proof=proofs["genesisEscrow"],
        )
    except (ProofVerificationError, DeploymentGraphProofError) as exc:
        raise PublicDeploymentError("canonical checkpoint deployment graph proof failed") from exc

    expected_basket = tuple(str(token["address"]).lower() for token in public["tokens"])
    expected_routes = tuple(
        (
            1 if route["venue"] == "v2" else 2,
            str(route["pool"]).lower(),
            int(route["fee"]),
            str(route["poolCodehash"]).lower(),
        )
        for route in public["routes"]
    )
    expected_genesis_addresses = tuple(
        str(value).lower()
        for value in (
            public["contracts"]["basketVault"]["address"],
            public["contracts"]["metf"]["address"],
            public["contracts"]["zapRouter"]["address"],
            public["contracts"]["feeCollector"]["address"],
            public["contracts"]["feeHook"]["address"],
            public["contracts"]["liquiditySeedEscrow"]["address"],
            public["contracts"]["liquidityLock"]["address"],
            public["infrastructure"]["positionManager"]["address"],
            public["underlyingInfrastructure"]["weth"]["address"],
        )
    )
    expected_genesis_codehashes = tuple(
        str(value).lower()
        for value in (
            public["contracts"]["basketVault"]["codehash"],
            public["contracts"]["metf"]["codehash"],
            public["contracts"]["zapRouter"]["codehash"],
            public["contracts"]["feeCollector"]["codehash"],
            public["contracts"]["feeHook"]["codehash"],
            public["contracts"]["liquiditySeedEscrow"]["codehash"],
            public["contracts"]["liquidityLock"]["codehash"],
            public["infrastructure"]["positionManager"]["codehash"],
            public["underlyingInfrastructure"]["weth"]["codehash"],
        )
    )
    proven_zap_routes = tuple(
        (route.venue, route.pool, route.fee, route.pool_codehash) for route in graph.zap.routes
    )
    proven_genesis_routes = tuple(
        (route.venue, route.pool, route.pool_codehash) for route in graph.genesis.routes
    )
    proven_genesis_addresses = (
        graph.genesis.vault,
        graph.genesis.metf,
        graph.genesis.zap,
        graph.genesis.fee_collector,
        graph.genesis.hook,
        graph.genesis.liquidity_seed_escrow,
        graph.genesis.liquidity_lock,
        graph.genesis.position_manager,
        graph.genesis.weth,
    )
    proven_genesis_codehashes = (
        graph.genesis.vault_codehash,
        graph.genesis.metf_codehash,
        graph.genesis.zap_codehash,
        graph.genesis.fee_collector_codehash,
        graph.genesis.hook_codehash,
        graph.genesis.liquidity_seed_escrow_codehash,
        graph.genesis.liquidity_lock_codehash,
        graph.genesis.position_manager_codehash,
        graph.genesis.weth_codehash,
    )
    if (
        graph.zap.route_hash.lower() != str(public["routeHash"]).lower()
        or graph.genesis.route_hash.lower() != str(public["routeHash"]).lower()
        or not graph.zap.routes_finalized
        or not graph.genesis.system_configured
        or graph.zap.setup_authority != "0x" + "00" * 20
        or graph.genesis.setup_authority != "0x" + "00" * 20
        or graph.zap.basket != expected_basket
        or graph.genesis.basket != expected_basket
        or graph.genesis.expected_seed_config_hash.lower() != str(task10.get("seedConfigHash") or "").lower()
        or graph.genesis.required_founder_notional != task10.get("requiredFounderNotional")
        or proven_zap_routes != expected_routes
        or proven_genesis_routes != tuple((route[0], route[1], route[3]) for route in expected_routes)
        or graph.genesis.has_v2_routes != any(route[0] == 1 for route in expected_routes)
        or proven_genesis_addresses != expected_genesis_addresses
        or proven_genesis_codehashes != expected_genesis_codehashes
    ):
        raise PublicDeploymentError("canonical checkpoint deployment graph differs from the sealed receipt")
    return {blockscout_path.resolve(), l1_receipt_path.resolve()}


def _validate_quote_evidence(
    evidence: Any,
    *,
    public: Mapping[str, Any],
    deployment_sha: str,
    build_info_sha: str,
    checkpoint_sha: str,
    source_sha: str,
    source_evidence: Mapping[str, Any],
    root: Path,
    reserved_paths: set[Path],
) -> None:
    item = _exact(
        evidence,
        (
            "evidenceType",
            "schemaVersion",
            "status",
            "chainId",
            "gitCommit",
            "deploymentReceiptSha256",
            "buildInfoSha256",
            "canonicalCheckpointSha256",
            "sourceVerificationSha256",
            "endpoint",
            "serviceVersion",
            "serviceArtifactSha256",
            "serviceIdentitySha256",
            "serviceArtifact",
            "routeHash",
            "poolId",
            "underlyingInfrastructure",
            "gasPolicy",
            "probes",
        ),
        "quote service evidence",
    )
    quote = public["quoteService"]
    if (
        item.get("evidenceType") != "metf.phase0.quote-service"
        or item.get("schemaVersion") != 1
        or item.get("status") != "verified-live"
        or item.get("chainId") != public.get("chainId")
        or item.get("gitCommit") != public.get("gitCommit")
        or item.get("deploymentReceiptSha256") != deployment_sha
        or item.get("buildInfoSha256") != build_info_sha
        or item.get("canonicalCheckpointSha256") != checkpoint_sha
        or item.get("sourceVerificationSha256") != source_sha
        or item.get("endpoint") != quote.get("endpoint")
        or item.get("serviceVersion") != quote.get("serviceVersion")
        or item.get("serviceArtifactSha256") != quote.get("serviceArtifactSha256")
        or item.get("serviceIdentitySha256") != quote.get("serviceIdentitySha256")
        or item.get("routeHash") != public.get("routeHash")
        or item.get("poolId") != public["canonicalPoolKey"].get("poolId")
        or item.get("underlyingInfrastructure") != public.get("underlyingInfrastructure")
        or item.get("gasPolicy") != quote.get("gasPolicy")
        or quote.get("serviceVersion") != public.get("gitCommit")
    ):
        raise PublicDeploymentError("quote service identity mismatch")
    if item.get("serviceIdentitySha256") != _service_evidence_identity(item):
        raise PublicDeploymentError("quote service evidence identity is not derived from its immutable inputs")
    endpoint = str(quote.get("endpoint") or "")
    if endpoint != "https://thememeetf.com/api/quote" or not _real_https(endpoint, path_suffix="/api/quote"):
        raise PublicDeploymentError("quote service endpoint is not the canonical same-origin /api/quote URL")
    _gas_policy(quote.get("gasPolicy"), "public quote gas policy")
    _gas_policy(item.get("gasPolicy"), "quote evidence gas policy")
    _validate_service_artifact(
        item.get("serviceArtifact"),
        root=root,
        commit=str(public["gitCommit"]),
        expected_sha=str(quote.get("serviceArtifactSha256")),
    )
    source_block = _block(source_evidence.get("verificationBlock"), "source verification block")
    probes = _exact(
        item.get("probes"),
        ("finalizedBuy", "recoverySell", "degradedSell"),
        "quote service probes",
    )
    used_paths = set(reserved_paths)
    for mode in ("finalizedBuy", "recoverySell", "degradedSell"):
        probe = _exact(
            probes[mode],
            ("status", "observedBlock", "request", "response", "passedAtUtc"),
            "quote service {} probe".format(mode),
        )
        if probe.get("status") != "passed":
            raise PublicDeploymentError("quote service {} probe did not pass".format(mode))
        observed = _block(probe.get("observedBlock"), "quote service {} observation block".format(mode))
        if int(observed["number"]) < int(source_block["number"]):
            raise PublicDeploymentError("quote service {} proof predates source verification".format(mode))
        request_path, request_value = _artifact(
            probe.get("request"),
            root=root,
            chain_id=int(public["chainId"]),
            commit=str(public["gitCommit"]),
            label="quote probe {} request".format(mode),
        )
        response_path, response_value = _artifact(
            probe.get("response"),
            root=root,
            chain_id=int(public["chainId"]),
            commit=str(public["gitCommit"]),
            label="quote probe {} response".format(mode),
        )
        resolved = (request_path.resolve(), response_path.resolve())
        if resolved[0] == resolved[1] or any(path in used_paths for path in resolved):
            raise PublicDeploymentError("quote probe artifacts must all be distinct")
        used_paths.update(resolved)
        request_record = _validate_probe_request(request_value, public=public, mode=mode)
        _validate_probe_response(
            response_value,
            public=public,
            request=request_record,
            observed_block=observed,
        )
        try:
            passed_at = datetime.fromisoformat(str(probe.get("passedAtUtc")).replace("Z", "+00:00"))
        except ValueError as exc:
            raise PublicDeploymentError("quote service {} probe time is malformed".format(mode)) from exc
        passed_seconds = passed_at.timestamp() if passed_at.tzinfo is not None else -1
        if (
            passed_at.tzinfo is None
            or passed_at.utcoffset() != timezone.utc.utcoffset(passed_at)
            or passed_seconds < int(observed["timestamp"])
            or passed_seconds > int(observed["timestamp"]) + 15
        ):
            raise PublicDeploymentError("quote service {} probe time is not bound to its block".format(mode))


def _validate_launch_attestation(
    evidence: Any,
    *,
    public: Mapping[str, Any],
    reference: Mapping[str, Any],
    task10: Mapping[str, Any],
    deployment_sha: str,
    archived_checkpoint: Mapping[str, Any],
    root: Path,
    reserved_paths: set[Path],
) -> None:
    if not isinstance(evidence, Mapping):
        raise PublicDeploymentError("public launch attestation must be an object")
    validate_json_schema(evidence, root / "release" / "public-launch-attestation.schema.json")
    if (
        evidence.get("chainId") != public.get("chainId")
        or evidence.get("gitCommit") != public.get("gitCommit")
        or evidence.get("status") != "passed"
    ):
        raise PublicDeploymentError("public launch attestation identity mismatch")

    started = _utc_timestamp(evidence.get("startedAtUtc"), "public launch gate start")
    completed = _utc_timestamp(evidence.get("completedAtUtc"), "public launch gate completion")
    if completed < started:
        raise PublicDeploymentError("public launch gate clock moved backwards")

    candidate_path, candidate = _artifact(
        evidence.get("candidateReceipt"),
        root=root,
        chain_id=int(public["chainId"]),
        commit=str(public["gitCommit"]),
        label="public launch candidate receipt",
    )
    if candidate_path.resolve() in reserved_paths or not isinstance(candidate, Mapping):
        raise PublicDeploymentError("public launch candidate must be a distinct object artifact")
    validate_json_schema(candidate, root / "release" / DEFAULT_CANDIDATE_SCHEMA.name)
    _reject_markers(candidate, "public launch candidate")
    if evidence.get("candidateReceiptIdentitySha256") != _sha(_canonical(candidate)):
        raise PublicDeploymentError("public launch candidate semantic identity mismatch")
    derived_final = deepcopy(candidate)
    derived_final["receiptType"] = "metf.phase0.public-deployment"
    derived_final["status"] = "verified-live"
    derived_evidence = dict(derived_final.get("evidence", {}))
    derived_evidence["launchAttestation"] = dict(reference)
    derived_final["evidence"] = derived_evidence
    if derived_final != public:
        raise PublicDeploymentError("final public receipt is not the exact attested candidate")
    if evidence.get("canonicalCheckpoint") != public["evidence"]["canonicalCheckpoint"]:
        raise PublicDeploymentError("public launch attestation checkpoint differs from the final receipt")

    live_checkpoint_path, live_checkpoint = _artifact(
        evidence.get("liveCheckpoint"),
        root=root,
        chain_id=int(public["chainId"]),
        commit=str(public["gitCommit"]),
        label="public launch live checkpoint",
    )
    if (
        live_checkpoint_path.resolve() in reserved_paths
        or live_checkpoint_path.resolve() == candidate_path.resolve()
        or not isinstance(live_checkpoint, Mapping)
    ):
        raise PublicDeploymentError("public launch live checkpoint must be a distinct object artifact")
    live_nested_paths = _validate_canonical_checkpoint(
        live_checkpoint,
        public=public,
        task10=task10,
        deployment_sha=deployment_sha,
        root=root,
        reserved_paths=reserved_paths | {candidate_path.resolve(), live_checkpoint_path.resolve()},
    )
    stable_checkpoint_keys = (
        "checkpointType",
        "schemaVersion",
        "trustStatus",
        "chainId",
        "gitCommit",
        "deploymentReceiptSha256",
        "explorerBlockUrl",
        "rawHeader",
        "block",
    )
    if any(live_checkpoint.get(key) != archived_checkpoint.get(key) for key in stable_checkpoint_keys):
        raise PublicDeploymentError("public launch checkpoint differs from the archived canonical state")
    if (
        evidence.get("blockscoutResponse") != live_checkpoint.get("blockscout", {}).get("response")
        or evidence.get("l1ConfirmationReceipt") != live_checkpoint.get("l1Confirmation", {}).get("receipt")
    ):
        raise PublicDeploymentError("public launch confirmation provenance differs from the live checkpoint")

    probes = _exact(
        evidence.get("liveProbes"),
        ("finalizedBuy", "recoverySell", "degradedSell"),
        "public launch live probes",
    )
    if evidence.get("liveChallengeSetSha256") != _sha(
        _canonical(probes) + b"\n"
    ):
        raise PublicDeploymentError("public launch challenge-set identity mismatch")
    used_paths = set(reserved_paths) | {candidate_path.resolve(), live_checkpoint_path.resolve()} | live_nested_paths
    observed_blocks: Dict[str, Mapping[str, Any]] = {}
    for mode in ("finalizedBuy", "recoverySell", "degradedSell"):
        probe = _exact(
            probes[mode],
            ("status", "observedBlock", "request", "response", "passedAtUtc"),
            "public launch {} probe".format(mode),
        )
        if probe.get("status") != "passed":
            raise PublicDeploymentError("public launch {} probe did not pass".format(mode))
        observed = _block(probe.get("observedBlock"), "public launch {} block".format(mode))
        observed_blocks[mode] = observed
        request_path, request_value = _artifact(
            probe.get("request"),
            root=root,
            chain_id=int(public["chainId"]),
            commit=str(public["gitCommit"]),
            label="public launch {} request".format(mode),
        )
        response_path, response_value = _artifact(
            probe.get("response"),
            root=root,
            chain_id=int(public["chainId"]),
            commit=str(public["gitCommit"]),
            label="public launch {} response".format(mode),
        )
        resolved = (request_path.resolve(), response_path.resolve())
        if resolved[0] == resolved[1] or any(path in used_paths for path in resolved):
            raise PublicDeploymentError("public launch probe artifacts must all be distinct")
        used_paths.update(resolved)
        request_record = _validate_probe_request(request_value, public=public, mode=mode)
        _validate_probe_response(
            response_value,
            public=public,
            request=request_record,
            observed_block=observed,
        )
        passed = _utc_timestamp(probe.get("passedAtUtc"), "public launch {} probe time".format(mode))
        if passed < started or passed > completed or completed - passed > 15:
            raise PublicDeploymentError("public launch {} probe was not fresh at gate completion".format(mode))

    live_probe_blocks = _exact(
        evidence.get("liveProbeBlocks"),
        ("finalizedBuy", "recoverySell", "degradedSell"),
        "public launch independent L2 blocks",
    )
    from scanner.metf.receipt_trie import ReceiptTrieError, block_header_hash
    for index, mode in enumerate(("finalizedBuy", "recoverySell", "degradedSell")):
        block_path, envelope = _artifact(
            live_probe_blocks[mode],
            root=root,
            chain_id=int(public["chainId"]),
            commit=str(public["gitCommit"]),
            label="public launch {} independent L2 block".format(mode),
        )
        if block_path.resolve() in used_paths or not isinstance(envelope, Mapping):
            raise PublicDeploymentError("public launch independent L2 block artifacts must be distinct")
        used_paths.add(block_path.resolve())
        rpc = _exact(envelope, ("jsonrpc", "id", "result"), "public launch independent L2 RPC response")
        block = rpc.get("result")
        if rpc.get("jsonrpc") != "2.0" or rpc.get("id") != 201 + index or not isinstance(block, Mapping):
            raise PublicDeploymentError("public launch independent L2 RPC envelope is malformed")
        observed = observed_blocks[mode]
        try:
            reconstructed = block_header_hash(block)
            block_number = _canonical_hex_int(block.get("number"), "independent L2 block number", positive=True)
            block_timestamp = _canonical_hex_int(block.get("timestamp"), "independent L2 block timestamp", positive=True)
        except (ReceiptTrieError, ValueError) as exc:
            raise PublicDeploymentError("public launch independent L2 header is malformed") from exc
        if (
            reconstructed.lower() != str(block.get("hash") or "").lower()
            or reconstructed.lower() != str(observed.get("hash") or "").lower()
            or block_number != observed.get("number")
            or block_timestamp != observed.get("timestamp")
        ):
            raise PublicDeploymentError("public launch quote block differs from the independent L2 header")

    quote_verification = _exact(
        evidence.get("liveQuoteVerification"),
        ("status", "challengeSetSha256", "verifierSourceSha256"),
        "public launch quote output verification",
    )
    verifier_path = root / "website" / "tests" / "live-quote-attestation.test.ts"
    if (
        quote_verification.get("status") != "passed"
        or quote_verification.get("challengeSetSha256") != evidence.get("liveChallengeSetSha256")
        or quote_verification.get("verifierSourceSha256") != _sha(verifier_path.read_bytes())
    ):
        raise PublicDeploymentError("public launch quote outputs lack independent pinned recomputation")

    sources = evidence.get("gateSources")
    if not isinstance(sources, list) or len(sources) != len(LAUNCH_GATE_SOURCE_PATHS):
        raise PublicDeploymentError("public launch gate source set is incomplete")
    for index, relative in enumerate(LAUNCH_GATE_SOURCE_PATHS):
        row = _exact(sources[index], ("path", "sha256"), "public launch gate source")
        path = root / relative
        if row.get("path") != relative or path.is_symlink() or not path.is_file():
            raise PublicDeploymentError("public launch gate source path mismatch")
        raw = path.read_bytes()
        if row.get("sha256") != _sha(raw) or _git_blob(root, str(public["gitCommit"]), relative) != raw:
            raise PublicDeploymentError("public launch gate source differs from the attested commit")


def _validate_derivation(public: Mapping[str, Any], task10: Mapping[str, Any]) -> None:
    if (
        public.get("chainId") != task10.get("chainId")
        or public.get("networkName") != task10.get("networkName")
        or public.get("gitCommit") != task10.get("gitCommit")
        or public.get("explorerBaseUrl") != task10.get("explorerBaseUrl")
        or public.get("routeHash") != task10.get("routeHash")
        or public.get("canonicalPoolKey") != task10.get("canonicalPoolKey")
        or public.get("compiler")
        != {"version": task10["compiler"].get("version"), "evmVersion": task10["compiler"].get("evmVersion")}
        or public.get("deploymentBlock")
        != {
            "number": task10["blockContext"].get("number"),
            "hash": task10["blockContext"].get("hash"),
            "timestamp": task10["blockContext"].get("timestamp"),
        }
    ):
        raise PublicDeploymentError("public receipt header differs from Task-10 evidence")

    for key in PROJECT_KEYS:
        public_row = public["contracts"][key]
        task_row = task10["contracts"][key]
        if (
            public_row.get("address") != task_row.get("address")
            or public_row.get("codehash") != task_row.get("codehash")
            or public_row.get("deploymentTx") != task_row.get("deploymentTx")
            or public_row.get("sourceVerificationStatus") != "verified"
        ):
            raise PublicDeploymentError("public contract {} differs from Task-10".format(key))

    if len(public["tokens"]) != 5 or len(task10.get("tokens", [])) != 5:
        raise PublicDeploymentError("public receipt must derive exactly five tokens")
    for index, symbol in enumerate(TOKEN_SYMBOLS):
        expected = task10["tokens"][index]
        observed = public["tokens"][index]
        if observed != {
            "index": index,
            "symbol": symbol,
            "address": expected.get("address"),
            "decimals": expected.get("decimals"),
            "codehash": expected.get("tokenCodehash"),
        }:
            raise PublicDeploymentError("public token {} differs from Task-10".format(symbol))

    if public.get("routes") != task10.get("routes") or len(public.get("routes", [])) != 5:
        raise PublicDeploymentError("public routes differ from the exact five Task-10 routes")
    for index, route in enumerate(public["routes"]):
        if route.get("token") != public["tokens"][index].get("address"):
            raise PublicDeploymentError("public route/token order mismatch")
        if (route.get("venue") == "v2" and route.get("fee") != 0) or (
            route.get("venue") == "v3" and not 0 < int(route.get("fee", 0)) < 1_000_000
        ):
            raise PublicDeploymentError("public route venue/fee mismatch")

    for key in INFRASTRUCTURE_KEYS:
        if public["infrastructure"][key] != {
            "address": task10["infrastructure"][key].get("address"),
            "codehash": task10["infrastructure"][key].get("codehash"),
        }:
            raise PublicDeploymentError("public infrastructure {} differs from Task-10".format(key))

    underlying = public["underlyingInfrastructure"]
    for key in UNDERLYING_KEYS:
        _binding(underlying[key], "underlyingInfrastructure.{}".format(key))
    for key in UNDERLYING_KEYS[:-1]:
        if underlying[key] != {
            "address": task10["routeInfrastructure"][key].get("address"),
            "codehash": task10["routeInfrastructure"][key].get("codehash"),
        }:
            raise PublicDeploymentError("public underlying {} differs from Task-10".format(key))
    if len({str(underlying[key]["address"]).lower() for key in UNDERLYING_KEYS}) != len(UNDERLYING_KEYS):
        raise PublicDeploymentError("underlying infrastructure addresses must be unique")
    if public.get("chainId") == 4663 and str(underlying["v3QuoterV2"]["address"]).lower() != MAINNET_V3_QUOTER_V2:
        raise PublicDeploymentError("Mainnet v3 QuoterV2 address is not canonical")


def _validate_deployment_receipt(
    receipt_path: Path,
    *,
    repo_root: Path = ROOT,
    schema_path: Optional[Path] = None,
    candidate: bool,
) -> Dict[str, Any]:
    root = repo_root.resolve()
    public = load_json(receipt_path.resolve(), "public deployment receipt")
    if not isinstance(public, Mapping):
        raise PublicDeploymentError("public deployment receipt must be an object")
    default_schema = DEFAULT_CANDIDATE_SCHEMA if candidate else DEFAULT_SCHEMA
    schema = (schema_path or root / "release" / default_schema.name).resolve()
    validate_json_schema(public, schema)
    _reject_markers(public, "public receipt")

    chain_id = int(public["chainId"])
    commit = str(public["gitCommit"])
    if public.get("explorerBaseUrl") != EXPLORERS[chain_id]:
        raise PublicDeploymentError("public explorer URL is not canonical for the chain")
    if not _real_https(public.get("explorerBaseUrl")):
        raise PublicDeploymentError("public explorer URL is not a real HTTPS origin")

    reference_keys = CORE_EVIDENCE_KEYS if candidate else FINAL_EVIDENCE_KEYS
    references = _exact(
        public.get("evidence"),
        reference_keys,
        "public evidence references",
    )
    paths: Dict[str, Path] = {}
    artifacts: Dict[str, Any] = {}
    for key in reference_keys:
        paths[key], artifacts[key] = _artifact(
            references[key], root=root, chain_id=chain_id, commit=commit, label=key
        )
    if len({path.resolve() for path in paths.values()}) != len(reference_keys):
        raise PublicDeploymentError(
            "public evidence references must name {} distinct artifacts".format(len(reference_keys))
        )

    task10 = artifacts["deploymentReceipt"]
    if not isinstance(task10, Mapping):
        raise PublicDeploymentError("Task-10 deployment receipt must be an object")
    _validate_task10_state(task10)
    _replay_task10(task10, paths["deploymentReceipt"], paths["buildInfo"], root)
    _validate_derivation(public, task10)

    checkpoint = artifacts["canonicalCheckpoint"]
    if not isinstance(checkpoint, Mapping):
        raise PublicDeploymentError("canonical checkpoint must be an object")
    deployment_sha = str(references["deploymentReceipt"]["sha256"])
    checkpoint_nested_paths = _validate_canonical_checkpoint(
        checkpoint,
        public=public,
        task10=task10,
        deployment_sha=deployment_sha,
        root=root,
        reserved_paths={path.resolve() for path in paths.values()},
    )

    source = artifacts["sourceVerification"]
    quote = artifacts["quoteService"]
    if not isinstance(source, Mapping) or not isinstance(quote, Mapping):
        raise PublicDeploymentError("source/quote evidence must be objects")
    _reject_markers(source, "source evidence")
    _reject_markers(quote, "quote evidence")
    build_info_sha = str(references["buildInfo"]["sha256"])
    checkpoint_sha = str(references["canonicalCheckpoint"]["sha256"])
    source_sha = str(references["sourceVerification"]["sha256"])
    _validate_source_evidence(
        source,
        public=public,
        deployment_sha=deployment_sha,
        build_info_sha=build_info_sha,
    )
    _validate_quote_evidence(
        quote,
        public=public,
        deployment_sha=deployment_sha,
        build_info_sha=build_info_sha,
        checkpoint_sha=checkpoint_sha,
        source_sha=source_sha,
        source_evidence=source,
        root=root,
        reserved_paths={path.resolve() for path in paths.values()} | checkpoint_nested_paths,
    )
    if not candidate:
        _validate_launch_attestation(
            artifacts["launchAttestation"],
            public=public,
            reference=references["launchAttestation"],
            task10=task10,
            deployment_sha=deployment_sha,
            archived_checkpoint=checkpoint,
            root=root,
            reserved_paths={path.resolve() for path in paths.values()},
        )
    return dict(public)


def validate_public_deployment(
    receipt_path: Path,
    *,
    repo_root: Path = ROOT,
    schema_path: Optional[Path] = None,
) -> Dict[str, Any]:
    return _validate_deployment_receipt(
        receipt_path,
        repo_root=repo_root,
        schema_path=schema_path,
        candidate=False,
    )


def validate_public_deployment_candidate(
    receipt_path: Path,
    *,
    repo_root: Path = ROOT,
    schema_path: Optional[Path] = None,
) -> Dict[str, Any]:
    return _validate_deployment_receipt(
        receipt_path,
        repo_root=repo_root,
        schema_path=schema_path,
        candidate=True,
    )


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("receipt", type=Path)
    parser.add_argument("--repo-root", type=Path, default=ROOT)
    parser.add_argument("--schema", type=Path)
    args = parser.parse_args(argv)
    try:
        receipt = validate_public_deployment(
            args.receipt,
            repo_root=args.repo_root,
            schema_path=args.schema,
        )
    except (JsonSchemaError, PublicDeploymentError, OSError, ValueError) as exc:
        print("public deployment validation failed: {}".format(exc), file=sys.stderr)
        return 1
    print(
        json.dumps(
            {
                "status": "EVIDENCE_ONLY_PASS",
                "launchAuthorized": False,
                "requiredLiveGate": "scripts/verify_public_launch.py",
                "receiptType": receipt["receiptType"],
                "chainId": receipt["chainId"],
                "gitCommit": receipt["gitCommit"],
                "contracts": len(receipt["contracts"]),
                "tokens": len(receipt["tokens"]),
                "routes": len(receipt["routes"]),
                "quoteServiceVersion": receipt["quoteService"]["serviceVersion"],
            },
            sort_keys=True,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
