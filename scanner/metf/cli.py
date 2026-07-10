"""Launch admission orchestration over deployment-bound inputs only."""

from __future__ import annotations

import argparse
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
import platform
import re
import sys
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

from .admission import (
    EvidenceOrigin,
    GateResult,
    GateStatus,
    MANDATORY_GATES,
    unimplemented_gate,
)
from .admission_input import (
    AdmissionInput,
    ContractBinding,
    GitProvenance,
    InputValidationError,
    load_admission_input,
)
from .receipt import (
    ContentAddressedBundleContext,
    ReceiptValidationError,
    build_admission_receipt,
    store_raw_snapshot,
    write_receipt,
)
from .reproduce import build_reproduce_command, evidence_output_relative
from .rpc import (
    HttpJsonTransport,
    PinnedRpcClient,
    RpcEvidence,
    RpcProtocolError,
    Transport,
    keccak256_hex,
)
from .version import SCANNER_VERSION


HASH_RE = re.compile(r"^0x[0-9a-fA-F]{64}$")
ADDRESS_RE = re.compile(r"^0x[0-9a-fA-F]{40}$")
ZERO_ADDRESS = "0x" + "00" * 20
ZERO_HASH = "0x" + "00" * 32

SELECTOR_ROUTE_HASH = "0xd03be67d"
SELECTOR_COMPUTE_ROUTE_HASH = "0x71d336bb"
SELECTOR_ROUTES_FINALIZED = "0x6d983640"
SELECTOR_SETUP_AUTHORITY = "0x7484d738"
SELECTOR_GENESIS_ESCROW = "0xaad3052c"
SELECTOR_ZAP = "0x262d6152"
SELECTOR_BASKET = "0xedc832b3"
SELECTOR_SYSTEM_CONFIGURED = "0x4f55fef2"
SELECTOR_ROUTES = "0x726f16d8"
SELECTOR_WETH = "0x3fc8cef3"
SELECTOR_V2_ROUTER = "0xdeadbc14"
SELECTOR_V2_FACTORY = "0xb4b57c39"
SELECTOR_V3_ROUTER = "0x0dc91306"
SELECTOR_V3_FACTORY = "0x7c887c59"


class DeploymentGraphError(RuntimeError):
    pass


@dataclass(frozen=True)
class ScanResult:
    receipt_path: Path
    all_admitted: bool
    config_path: Path


@dataclass(frozen=True)
class CodeInspection:
    matched: bool
    present: bool
    expected_codehash: str
    local_codehash: str
    rpc_reported_codehash: str
    evidence_sha256: Tuple[str, ...]
    detail: str


def _archive_rpc_evidence(
    output_directory: Path,
    evidence: RpcEvidence,
    references: List[Dict[str, Any]],
) -> str:
    archive = evidence.archive_bytes()
    reference = store_raw_snapshot(
        output_directory, "json-rpc:{}".format(evidence.method), archive
    )
    reference.update(
        {
            "method": evidence.method,
            "params": evidence.params,
            "blockNumber": evidence.block_number,
        }
    )
    references.append(reference)
    return reference["sha256"]


def _strict_hash(value: Any, label: str) -> str:
    if not isinstance(value, str) or HASH_RE.fullmatch(value) is None or value.lower() == ZERO_HASH:
        raise RpcProtocolError("{} is missing or malformed".format(label))
    return value.lower()


def _strict_address(value: Any, label: str, allow_zero: bool = False) -> str:
    if not isinstance(value, str) or ADDRESS_RE.fullmatch(value) is None:
        raise RpcProtocolError("{} is malformed".format(label))
    normalized = value.lower()
    if not allow_zero and normalized == ZERO_ADDRESS:
        raise RpcProtocolError("{} is zero".format(label))
    return normalized


def _parse_block(evidence: RpcEvidence, expected_number: int) -> Tuple[str, str, int]:
    result = evidence.result
    if not isinstance(result, Mapping) or result.get("number") != hex(expected_number):
        raise RpcProtocolError("block number mismatch")
    block_hash = _strict_hash(result.get("hash"), "block hash")
    parent_hash = _strict_hash(result.get("parentHash"), "parent hash")
    timestamp_raw = result.get("timestamp")
    try:
        timestamp = int(timestamp_raw, 16)
    except (TypeError, ValueError) as exc:
        raise RpcProtocolError("block timestamp is malformed") from exc
    if timestamp <= 0:
        raise RpcProtocolError("block timestamp must be positive")
    return block_hash, parent_hash, timestamp


def _inspect_runtime_code(
    client: PinnedRpcClient,
    binding: ContractBinding,
    output_directory: Path,
    references: List[Dict[str, Any]],
) -> CodeInspection:
    code = client.get_code(binding.address)
    code_digest = _archive_rpc_evidence(output_directory, code, references)
    proof = client.get_proof(binding.address)
    proof_digest = _archive_rpc_evidence(output_directory, proof, references)
    evidence_hashes = (code_digest, proof_digest)

    runtime = code.result
    if not isinstance(runtime, str) or not runtime.startswith("0x"):
        return CodeInspection(
            False,
            False,
            binding.codehash,
            ZERO_HASH,
            ZERO_HASH,
            evidence_hashes,
            "runtime bytecode is malformed",
        )
    try:
        local_hash = keccak256_hex(runtime).lower()
    except RpcProtocolError as exc:
        return CodeInspection(
            False,
            False,
            binding.codehash,
            ZERO_HASH,
            ZERO_HASH,
            evidence_hashes,
            str(exc),
        )
    present = runtime.lower() not in ("0x", "0x0", "0x00")
    proof_result = proof.result
    if not isinstance(proof_result, Mapping):
        return CodeInspection(
            False,
            present,
            binding.codehash,
            local_hash,
            ZERO_HASH,
            evidence_hashes,
            "eth_getProof result is malformed",
        )
    try:
        reported_address = _strict_address(
            proof_result.get("address"), "RPC account address"
        )
        reported_hash = _strict_hash(
            proof_result.get("codeHash"), "RPC account codeHash"
        )
    except RpcProtocolError as exc:
        return CodeInspection(
            False,
            present,
            binding.codehash,
            local_hash,
            ZERO_HASH,
            evidence_hashes,
            str(exc),
        )
    matched = (
        present
        and reported_address == binding.address
        and local_hash == reported_hash
        and local_hash == binding.codehash
    )
    detail = (
        "eth_getCode runtime hash matches the RPC-reported eth_getProof codeHash and deployment receipt; "
        "the EIP-1186 account proof is not independently verified against the block stateRoot"
        if matched
        else "eth_getCode runtime, RPC-reported account codeHash or deployment receipt codehash mismatch"
    )
    return CodeInspection(
        matched,
        present,
        binding.codehash,
        local_hash,
        reported_hash,
        evidence_hashes,
        detail,
    )


def _decode_word(result: Any, label: str) -> str:
    if not isinstance(result, str) or not result.startswith("0x") or len(result) != 66:
        raise DeploymentGraphError("{} returned malformed ABI word".format(label))
    try:
        int(result[2:], 16)
    except ValueError as exc:
        raise DeploymentGraphError("{} returned malformed hex".format(label)) from exc
    return result[2:].lower()


def _decode_hash(result: Any, label: str) -> str:
    value = "0x" + _decode_word(result, label)
    if value == ZERO_HASH:
        raise DeploymentGraphError("{} returned zero routeHash".format(label))
    return value


def _decode_address(result: Any, label: str, allow_zero: bool = False) -> str:
    word = _decode_word(result, label)
    if any(character != "0" for character in word[:24]):
        raise DeploymentGraphError("{} returned non-canonical address".format(label))
    value = "0x" + word[-40:]
    if not allow_zero and value == ZERO_ADDRESS:
        raise DeploymentGraphError("{} returned zero address".format(label))
    return value


def _decode_bool(result: Any, label: str) -> bool:
    word = _decode_word(result, label)
    value = int(word, 16)
    if value not in (0, 1):
        raise DeploymentGraphError("{} returned non-canonical bool".format(label))
    return bool(value)


def _decode_basket(result: Any, label: str) -> Tuple[str, ...]:
    if not isinstance(result, str) or not result.startswith("0x") or len(result) != 2 + 64 * 5:
        raise DeploymentGraphError("{} returned malformed address[5]".format(label))
    values = []
    for index in range(5):
        values.append(_decode_address("0x" + result[2 + index * 64 : 2 + (index + 1) * 64], label))
    return tuple(values)


def _decode_route(result: Any, label: str) -> Tuple[int, str, int, str]:
    if not isinstance(result, str) or not result.startswith("0x") or len(result) != 2 + 64 * 4:
        raise DeploymentGraphError("{} returned malformed route tuple".format(label))
    words = [
        result[2 + index * 64 : 2 + (index + 1) * 64]
        for index in range(4)
    ]
    try:
        venue = int(words[0], 16)
        fee = int(words[2], 16)
        int(words[3], 16)
    except ValueError as exc:
        raise DeploymentGraphError("{} returned malformed hex".format(label)) from exc
    if venue not in (1, 2) or venue > 0xFF:
        raise DeploymentGraphError("{} returned non-canonical venue".format(label))
    pool = _decode_address("0x" + words[1], label)
    if fee > (1 << 24) - 1:
        raise DeploymentGraphError("{} returned non-canonical fee".format(label))
    pool_codehash = "0x" + words[3].lower()
    if pool_codehash == ZERO_HASH:
        raise DeploymentGraphError("{} returned zero poolCodehash".format(label))
    return venue, pool, fee, pool_codehash


def _uint256_argument(value: int) -> str:
    if value < 0:
        raise ValueError("uint256 argument must be non-negative")
    return "{:064x}".format(value)


def _graph_call(
    client: PinnedRpcClient,
    target: str,
    selector: str,
    output_directory: Path,
    references: List[Dict[str, Any]],
    graph_hashes: List[str],
) -> Any:
    evidence = client.eth_call({"to": target, "data": selector})
    graph_hashes.append(_archive_rpc_evidence(output_directory, evidence, references))
    return evidence.result


def _verify_deployment_graph(
    client: PinnedRpcClient,
    config: AdmissionInput,
    output_directory: Path,
    references: List[Dict[str, Any]],
) -> Tuple[str, ...]:
    zap = config.project_contracts["zapRouter"].address
    genesis = config.project_contracts["genesisEscrow"].address
    expected_basket = tuple(token.address for token in config.tokens)
    graph_hashes: List[str] = []

    zap_stored = _decode_hash(
        _graph_call(client, zap, SELECTOR_ROUTE_HASH, output_directory, references, graph_hashes),
        "ZapRouter.routeHash",
    )
    zap_computed = _decode_hash(
        _graph_call(client, zap, SELECTOR_COMPUTE_ROUTE_HASH, output_directory, references, graph_hashes),
        "ZapRouter.computeRouteHash",
    )
    routes_finalized = _decode_bool(
        _graph_call(client, zap, SELECTOR_ROUTES_FINALIZED, output_directory, references, graph_hashes),
        "ZapRouter.routesFinalized",
    )
    zap_setup = _decode_address(
        _graph_call(client, zap, SELECTOR_SETUP_AUTHORITY, output_directory, references, graph_hashes),
        "ZapRouter.setupAuthority",
        allow_zero=True,
    )
    zap_genesis = _decode_address(
        _graph_call(client, zap, SELECTOR_GENESIS_ESCROW, output_directory, references, graph_hashes),
        "ZapRouter.genesisEscrow",
    )
    zap_basket = _decode_basket(
        _graph_call(client, zap, SELECTOR_BASKET, output_directory, references, graph_hashes),
        "ZapRouter.basket",
    )
    stored_routes = []
    for index in range(5):
        label = "ZapRouter.routes({})".format(index)
        stored_routes.append(
            _decode_route(
                _graph_call(
                    client,
                    zap,
                    SELECTOR_ROUTES + _uint256_argument(index),
                    output_directory,
                    references,
                    graph_hashes,
                ),
                label,
            )
        )
    live_weth = _decode_address(
        _graph_call(client, zap, SELECTOR_WETH, output_directory, references, graph_hashes),
        "ZapRouter.weth",
    )
    live_v2_router = _decode_address(
        _graph_call(client, zap, SELECTOR_V2_ROUTER, output_directory, references, graph_hashes),
        "ZapRouter.v2Router",
    )
    live_v2_factory = _decode_address(
        _graph_call(client, zap, SELECTOR_V2_FACTORY, output_directory, references, graph_hashes),
        "ZapRouter.v2Factory",
    )
    live_v3_router = _decode_address(
        _graph_call(client, zap, SELECTOR_V3_ROUTER, output_directory, references, graph_hashes),
        "ZapRouter.v3Router",
    )
    live_v3_factory = _decode_address(
        _graph_call(client, zap, SELECTOR_V3_FACTORY, output_directory, references, graph_hashes),
        "ZapRouter.v3Factory",
    )

    genesis_route = _decode_hash(
        _graph_call(client, genesis, SELECTOR_ROUTE_HASH, output_directory, references, graph_hashes),
        "GenesisEscrow.routeHash",
    )
    genesis_setup = _decode_address(
        _graph_call(client, genesis, SELECTOR_SETUP_AUTHORITY, output_directory, references, graph_hashes),
        "GenesisEscrow.setupAuthority",
        allow_zero=True,
    )
    genesis_zap = _decode_address(
        _graph_call(client, genesis, SELECTOR_ZAP, output_directory, references, graph_hashes),
        "GenesisEscrow.zap",
    )
    genesis_basket = _decode_basket(
        _graph_call(client, genesis, SELECTOR_BASKET, output_directory, references, graph_hashes),
        "GenesisEscrow.basket",
    )
    system_configured = _decode_bool(
        _graph_call(client, genesis, SELECTOR_SYSTEM_CONFIGURED, output_directory, references, graph_hashes),
        "GenesisEscrow.systemConfigured",
    )

    if zap_stored != config.route_hash or zap_computed != config.route_hash or genesis_route != config.route_hash:
        raise DeploymentGraphError("live stored/computed/Genesis routeHash does not match Task10 receipt")
    if not routes_finalized:
        raise DeploymentGraphError("ZapRouter routes are not finalized")
    if zap_setup != ZERO_ADDRESS or genesis_setup != ZERO_ADDRESS:
        raise DeploymentGraphError("setupAuthority was not erased")
    if zap_genesis != genesis or genesis_zap != zap:
        raise DeploymentGraphError("ZapRouter/GenesisEscrow cross-link mismatch")
    if zap_basket != expected_basket or genesis_basket != expected_basket:
        raise DeploymentGraphError("ZapRouter/GenesisEscrow basket mismatch")
    for index, (stored, candidate) in enumerate(zip(stored_routes, config.tokens)):
        expected_route = (
            1 if candidate.venue == "v2" else 2,
            candidate.pool,
            candidate.fee,
            candidate.pool_codehash,
        )
        if stored != expected_route:
            raise DeploymentGraphError(
                "ZapRouter.routes({}) does not match route candidate".format(index)
            )
    if (
        live_weth != config.weth.address
        or live_v2_router != config.venue_infrastructure["v2"].router.address
        or live_v2_factory != config.venue_infrastructure["v2"].factory.address
        or live_v3_router != config.venue_infrastructure["v3"].router.address
        or live_v3_factory != config.venue_infrastructure["v3"].factory.address
    ):
        raise DeploymentGraphError(
            "ZapRouter venue infrastructure does not match route candidate"
        )
    if not system_configured:
        raise DeploymentGraphError("GenesisEscrow system graph is not configured")
    return tuple(graph_hashes)


def _relative_file(path: Path, repo_root: Path) -> str:
    return path.resolve().relative_to(repo_root.resolve()).as_posix()


def run_admission_scan(
    *,
    chain_id: int,
    block_number: int,
    tokens_path: Path,
    output_directory: Path,
    transport: Optional[Transport] = None,
    rpc_url: Optional[str] = None,
    provenance: Optional[GitProvenance] = None,
    generated_at_utc: Optional[str] = None,
    repo_root: Optional[Path] = None,
) -> ScanResult:
    repository = (repo_root or Path(__file__).resolve().parents[2]).resolve()
    if provenance is not None and repo_root is None:
        repository = tokens_path.resolve().parent
        while repository != repository.parent and not (repository / "deployments").exists():
            repository = repository.parent
    config = load_admission_input(
        tokens_path,
        repo_root=repository,
        expected_chain_id=chain_id,
        provenance=provenance,
    )
    bundle_context = ContentAddressedBundleContext(repository, config)
    if rpc_url is not None and rpc_url != config.rpc_url:
        raise InputValidationError(
            "--rpc-url must exactly match the authoritative admission rpcUrl"
        )
    endpoint = config.rpc_url
    if transport is None:
        transport = HttpJsonTransport(endpoint)

    output_directory = output_directory.resolve()
    output_directory.mkdir(parents=True, exist_ok=True)
    client = PinnedRpcClient(chain_id, block_number, transport)
    references: List[Dict[str, Any]] = []

    client.assert_chain_id()
    if client.chain_id_evidence is None:
        raise RpcProtocolError("chain identity evidence is missing")
    _archive_rpc_evidence(output_directory, client.chain_id_evidence, references)

    snapshot = client.get_snapshot_block()
    _archive_rpc_evidence(output_directory, snapshot, references)
    snapshot_hash, _snapshot_parent, snapshot_timestamp = _parse_block(snapshot, block_number)
    confirmation = client.get_confirmation_block()
    _archive_rpc_evidence(output_directory, confirmation, references)
    confirmation_hash, confirmation_parent, confirmation_timestamp = _parse_block(
        confirmation, block_number + 1
    )
    if confirmation_parent != snapshot_hash:
        raise RpcProtocolError("confirmation block parent does not match snapshot hash")
    if confirmation_timestamp < snapshot_timestamp:
        raise RpcProtocolError("confirmation block timestamp precedes snapshot")

    code_cache: Dict[Tuple[str, str], CodeInspection] = {}

    def inspect(binding: ContractBinding) -> CodeInspection:
        key = (binding.address, binding.codehash)
        other_expectations = {
            expected for address, expected in code_cache if address == binding.address
        }
        if other_expectations and binding.codehash not in other_expectations:
            raise InputValidationError("same address is bound to conflicting codehashes")
        if key not in code_cache:
            code_cache[key] = _inspect_runtime_code(
                client, binding, output_directory, references
            )
        return code_cache[key]

    system_runtime_hashes: List[str] = []
    for group_name, group in (
        ("project contract", config.project_contracts),
        ("linked library", config.libraries),
        ("infrastructure contract", config.infrastructure),
        (
            "route infrastructure",
            {
                "weth": config.weth,
                "v2Router": config.venue_infrastructure["v2"].router,
                "v2Factory": config.venue_infrastructure["v2"].factory,
                "v3Router": config.venue_infrastructure["v3"].router,
                "v3Factory": config.venue_infrastructure["v3"].factory,
            },
        ),
    ):
        for name, binding in group.items():
            result = inspect(binding)
            system_runtime_hashes.extend(result.evidence_sha256)
            if not result.matched:
                raise DeploymentGraphError(
                    "{} {} codehash mismatch: {}".format(group_name, name, result.detail)
                )

    route_graph_hashes = _verify_deployment_graph(
        client, config, output_directory, references
    )

    token_receipts = []
    for token in config.tokens:
        components = (
            inspect(ContractBinding(token.address, token.token_codehash)),
            inspect(ContractBinding(token.pool, token.pool_codehash)),
            inspect(ContractBinding(token.router, token.router_codehash)),
            inspect(ContractBinding(token.factory, token.factory_codehash)),
        )
        evidence_hashes = tuple(
            dict.fromkeys(
                digest for component in components for digest in component.evidence_sha256
            )
        )
        matched = all(component.matched for component in components)
        gates: Dict[str, GateResult] = {
            "bytecode": GateResult(
                "bytecode",
                GateStatus.UNKNOWN if matched else GateStatus.FAIL,
                (
                    "token, pool, router and factory RPC runtime observations match, but the EIP-1186 "
                    "account proof is not independently verified and no scanner-validated Task10 "
                    "source/build attestation binds commit A to deployed runtime"
                    if matched
                    else "token, pool, router or factory RPC runtime/account-codehash/deployment-receipt mismatch"
                ),
                evidence_hashes,
                EvidenceOrigin.SCANNER_RPC,
            )
        }
        for name in MANDATORY_GATES:
            if name != "bytecode":
                gates[name] = unimplemented_gate(name)
        token_receipts.append(
            {
                "index": token.index,
                "symbol": token.symbol,
                "address": token.address,
                "decimals": token.decimals,
                "tokenCodehash": token.token_codehash,
                "venue": token.venue,
                "pool": token.pool,
                "poolCodehash": token.pool_codehash,
                "fee": token.fee,
                "router": token.router,
                "routerCodehash": token.router_codehash,
                "factory": token.factory,
                "factoryCodehash": token.factory_codehash,
                "gates": gates,
            }
        )

    final_snapshot = client.get_snapshot_block()
    _archive_rpc_evidence(output_directory, final_snapshot, references)
    final_hash, final_parent, final_timestamp = _parse_block(final_snapshot, block_number)
    if (
        final_hash != snapshot_hash
        or final_parent != _snapshot_parent
        or final_timestamp != snapshot_timestamp
    ):
        raise RpcProtocolError("snapshot block changed during scan")

    generated = generated_at_utc or datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    input_relative = _relative_file(tokens_path, repository)
    output_relative = evidence_output_relative(
        repository, output_directory, chain_id, block_number
    )
    reproduce_command = build_reproduce_command(
        evidence_commit=config.evidence_git_commit,
        chain_id=chain_id,
        block_number=block_number,
        input_relative=input_relative,
        output_relative=output_relative,
        rpc_url=endpoint,
        scanner_version=SCANNER_VERSION,
        python_version=platform.python_version(),
        python_implementation=platform.python_implementation(),
    )
    receipt = build_admission_receipt(
        chain_id=chain_id,
        rpc_url=endpoint,
        snapshot_block=block_number,
        snapshot_block_hash=snapshot_hash,
        snapshot_timestamp=snapshot_timestamp,
        confirmation_block=block_number + 1,
        confirmation_block_hash=confirmation_hash,
        generated_at_utc=generated,
        git_commit=config.evidence_git_commit,
        scanner_version=SCANNER_VERSION,
        toolchain={
            "python": platform.python_version(),
            "implementation": platform.python_implementation(),
        },
        input_config={
            "file": _relative_file(config.path, repository),
            "sha256": config.input_sha256,
        },
        deployment_receipt={
            "file": config.deployment_receipt.file,
            "sha256": config.deployment_receipt.sha256,
            "gitCommit": config.deployment_receipt.git_commit,
        },
        deployment_source_manifest=config.deployment_source_manifest,
        route_candidate_manifest={
            "file": config.route_candidate_manifest.file,
            "sha256": config.route_candidate_manifest.sha256,
        },
        route_hash=config.route_hash,
        contracts=config.project_contracts,
        libraries=config.libraries,
        infrastructure=config.infrastructure,
        route_infrastructure={
            "weth": config.weth,
            "v2": config.venue_infrastructure["v2"],
            "v3": config.venue_infrastructure["v3"],
        },
        runtime_evidence_sha256=system_runtime_hashes,
        route_graph_evidence_sha256=route_graph_hashes,
        tokens=token_receipts,
        raw_evidence=references,
        reproduce_command=reproduce_command,
        evidence_root=output_directory,
        bundle_context=bundle_context,
    )
    receipt_path = output_directory / "admission-receipt.json"
    write_receipt(receipt_path, receipt, bundle_context=bundle_context)
    return ScanResult(
        receipt_path=receipt_path,
        all_admitted=receipt["launchable"],
        config_path=config.path,
    )


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Deployment-bound mETF admission scanner")
    parser.add_argument("--chain", type=int, required=True)
    parser.add_argument("--block", type=int, required=True)
    parser.add_argument("--tokens", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--rpc-url")
    args = parser.parse_args(argv)
    try:
        result = run_admission_scan(
            chain_id=args.chain,
            block_number=args.block,
            tokens_path=args.tokens,
            output_directory=args.out,
            rpc_url=args.rpc_url,
        )
    except (InputValidationError, RpcProtocolError, DeploymentGraphError, ReceiptValidationError) as exc:
        print("admission blocked: {}".format(exc), file=sys.stderr)
        return 2
    print(result.receipt_path)
    return 0 if result.all_admitted else 2


if __name__ == "__main__":
    raise SystemExit(main())
