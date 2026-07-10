"""Launch admission orchestration over deployment-bound inputs only."""

from __future__ import annotations

import argparse
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
import platform
import re
import shutil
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
    store_collector_snapshot,
    store_raw_snapshot,
    write_receipt,
)
from .receipt_trie import ReceiptTrieError, block_header_hash
from .fork_replay import (
    ForkReplayError,
    forge_sha_for_platform,
    run_forge_replay,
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
from .mpt import ProofVerificationError, verify_account_proof
from .deployment_graph import (
    DeploymentGraphProofError,
    GENESIS_STORAGE_SLOTS,
    ZAP_STORAGE_SLOTS,
    verify_deployment_storage_graph,
)
from .live_collectors import (
    CollectorUnknown,
    EMPTY_CODE_HASH,
    StablePriceSource,
    V3PositionProfile,
    collect_admin_code_freeze_gate,
    collect_holder_gate,
    collect_pool_age_gate,
    collect_safe_unlocked_profile,
    collect_trading_continuity_gate,
    collect_transfer_ledger,
    collect_twal_measurement,
    collect_v2_lp_inventory,
    collect_v2_lp_lock_gate,
    collect_v3_lp_lock_gate,
)
from .version import SCANNER_VERSION
from .evm_semantics import NOXA_LOCKER_CODEHASH
from .noxa_evidence import (
    NOXA_LOCKER_ADDRESS,
    NoxaEvidenceError,
    build_noxa_locker_archive,
    build_noxa_token_archive,
    fetch_noxa_frontend,
)
from .source_rebuild import (
    SourceRebuildError,
    compiler_binding,
    detect_alternate_token_authorities,
    ensure_compiler,
    fetch_blockscout_source,
    rebuild_foreign_source,
    source_compiler_version,
    source_rebuild_archive,
    verify_owner_guarded_token_semantics,
    verify_permanent_lp_locker_semantics,
    verify_safe_130_movable_semantics,
)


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
    state_proof_verified: bool
    present: bool
    expected_codehash: str
    local_codehash: str
    rpc_reported_codehash: str
    evidence_sha256: Tuple[str, ...]
    detail: str
    runtime_hex: str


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


def _parse_block(evidence: RpcEvidence, expected_number: int) -> Tuple[str, str, str, int]:
    result = evidence.result
    if not isinstance(result, Mapping) or result.get("number") != hex(expected_number):
        raise RpcProtocolError("block number mismatch")
    block_hash = _strict_hash(result.get("hash"), "block hash")
    try:
        reconstructed_hash = block_header_hash(result)
    except ReceiptTrieError as exc:
        raise RpcProtocolError(
            "block header cannot be reconstructed: {}".format(exc)
        ) from exc
    if reconstructed_hash.lower() != block_hash:
        raise RpcProtocolError("block header hash does not match advertised block hash")
    parent_hash = _strict_hash(result.get("parentHash"), "parent hash")
    state_root = _strict_hash(result.get("stateRoot"), "block stateRoot")
    timestamp_raw = result.get("timestamp")
    try:
        timestamp = int(timestamp_raw, 16)
    except (TypeError, ValueError) as exc:
        raise RpcProtocolError("block timestamp is malformed") from exc
    if timestamp <= 0:
        raise RpcProtocolError("block timestamp must be positive")
    return block_hash, parent_hash, state_root, timestamp


def _parse_evm_block_number(evidence: RpcEvidence) -> int:
    result = evidence.result
    raw = result.get("l1BlockNumber") if isinstance(result, Mapping) else None
    try:
        number = int(raw, 16)
    except (TypeError, ValueError) as exc:
        raise RpcProtocolError("Robinhood l1BlockNumber is malformed") from exc
    if number <= 0 or raw != hex(number):
        raise RpcProtocolError("Robinhood l1BlockNumber is non-canonical")
    mix_hash = _strict_hash(result.get("mixHash"), "Robinhood mixHash")
    if int.from_bytes(bytes.fromhex(mix_hash[2:])[8:16], "big") != number:
        raise RpcProtocolError("Robinhood l1BlockNumber contradicts Nitro mixHash")
    return number


def _canonical_price_source(config: AdmissionInput) -> StablePriceSource:
    source = config.collector_infrastructure.usd_price_source
    return StablePriceSource(
        pool=source.pool.address,
        pool_codehash=source.pool.codehash,
        stable_token=source.stable_token.address,
        stable_token_codehash=source.stable_token.codehash,
        stable_implementation=source.stable_implementation.address,
        stable_implementation_codehash=source.stable_implementation.codehash,
        weth=source.weth.address,
        weth_codehash=source.weth.codehash,
        factory=source.factory.address,
        factory_codehash=source.factory.codehash,
        fee=source.fee,
        minimum_stable_reserve_raw=(
            config.policy.minimum_usd_reference_stable_reserve_raw
        ),
        minimum_active_liquidity=(
            config.policy.minimum_usd_reference_active_liquidity
        ),
    )


def _inspect_runtime_code(
    client: PinnedRpcClient,
    binding: ContractBinding,
    output_directory: Path,
    references: List[Dict[str, Any]],
    state_root: str,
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
            False,
            binding.codehash,
            ZERO_HASH,
            ZERO_HASH,
            evidence_hashes,
            "runtime bytecode is malformed",
            "",
        )
    try:
        local_hash = keccak256_hex(runtime).lower()
    except RpcProtocolError as exc:
        return CodeInspection(
            False,
            False,
            False,
            binding.codehash,
            ZERO_HASH,
            ZERO_HASH,
            evidence_hashes,
            str(exc),
            runtime,
        )
    present = runtime.lower() not in ("0x", "0x0", "0x00")
    proof_result = proof.result
    if not isinstance(proof_result, Mapping):
        return CodeInspection(
            False,
            False,
            present,
            binding.codehash,
            local_hash,
            ZERO_HASH,
            evidence_hashes,
            "eth_getProof result is malformed",
            runtime,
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
            False,
            present,
            binding.codehash,
            local_hash,
            ZERO_HASH,
            evidence_hashes,
            str(exc),
            runtime,
        )
    rpc_matched = (
        present
        and reported_address == binding.address
        and local_hash == reported_hash
        and local_hash == binding.codehash
    )
    proof_verified = False
    if rpc_matched:
        try:
            account = verify_account_proof(
                state_root=state_root,
                address=binding.address,
                proof_result=proof_result,
            )
            proof_verified = account.code_hash == local_hash
        except ProofVerificationError:
            proof_verified = False
    detail = (
        "eth_getCode runtime and deployment receipt match; EIP-1186 account proof is cryptographically verified against the pinned block stateRoot"
        if rpc_matched and proof_verified
        else "eth_getCode runtime matches the RPC-reported account codeHash and deployment receipt, but the account proof is not valid against the pinned block stateRoot"
        if rpc_matched
        else "eth_getCode runtime, RPC-reported account codeHash or deployment receipt codehash mismatch"
    )
    return CodeInspection(
        rpc_matched,
        proof_verified,
        present,
        binding.codehash,
        local_hash,
        reported_hash,
        evidence_hashes,
        detail,
        runtime,
    )


def _inspect_discovered_runtime_code(
    client: PinnedRpcClient,
    address: str,
    output_directory: Path,
    references: List[Dict[str, Any]],
    state_root: str,
) -> CodeInspection:
    """Bind an address discovered during collection to code plus an MPT proof."""

    code = client.get_code(address)
    code_digest = _archive_rpc_evidence(output_directory, code, references)
    runtime = code.result
    if (
        not isinstance(runtime, str)
        or not runtime.startswith("0x")
        or runtime.lower() in ("0x", "0x0", "0x00")
    ):
        raise CollectorUnknown("discovered contract runtime is missing")
    local_hash = keccak256_hex(runtime).lower()
    proof = client.get_proof(address, [])
    proof_digest = _archive_rpc_evidence(output_directory, proof, references)
    try:
        account = verify_account_proof(
            state_root=state_root,
            address=address,
            proof_result=proof.result,
        )
    except ProofVerificationError as exc:
        raise CollectorUnknown(
            "discovered contract account proof is invalid"
        ) from exc
    if account.code_hash != local_hash:
        raise CollectorUnknown("discovered runtime contradicts stateRoot")
    return CodeInspection(
        True,
        True,
        True,
        local_hash,
        local_hash,
        local_hash,
        (code_digest, proof_digest),
        "discovered runtime is stateRoot-bound",
        runtime,
    )


def _inspect_runtime_with_verified_account(
    client: PinnedRpcClient,
    *,
    address: str,
    expected_codehash: str,
    account_proof_evidence_sha256: str,
    output_directory: Path,
    references: List[Dict[str, Any]],
) -> CodeInspection:
    """Add runtime code when an earlier collector already verified the account."""

    code = client.get_code(address)
    code_digest = _archive_rpc_evidence(output_directory, code, references)
    runtime = code.result
    if (
        not isinstance(runtime, str)
        or not runtime.startswith("0x")
        or runtime.lower() in ("0x", "0x0", "0x00")
        or keccak256_hex(runtime).lower() != expected_codehash.lower()
    ):
        raise CollectorUnknown("discovered runtime contradicts owner account proof")
    return CodeInspection(
        True,
        True,
        True,
        expected_codehash.lower(),
        expected_codehash.lower(),
        expected_codehash.lower(),
        (code_digest, account_proof_evidence_sha256.lower()),
        "runtime matches the already stateRoot-verified owner account",
        runtime,
    )


def _storage_word_address(value: Any, label: str) -> str:
    if not isinstance(value, str) or not value.startswith("0x"):
        raise CollectorUnknown("{} is malformed".format(label))
    try:
        number = int(value, 16)
    except ValueError as exc:
        raise CollectorUnknown("{} is malformed".format(label)) from exc
    if number <= 0 or number >= 1 << 160:
        raise CollectorUnknown("{} is not a canonical nonzero address".format(label))
    return "0x{:040x}".format(number)


def _rebuild_explorer_source(
    *,
    repository: Path,
    address: str,
    inspection: CodeInspection,
) -> Tuple[str, bytes, str, Any]:
    explorer_url, explorer_raw = fetch_blockscout_source(address)
    compiler_version = source_compiler_version(
        explorer_raw, expected_address=address
    )
    compiler = compiler_binding(
        repository / "scanner" / "foreign-compilers.lock.json",
        compiler_version,
    )
    binary = ensure_compiler(
        compiler, Path.home() / ".cache" / "metf" / "foreign-solc"
    )
    rebuild = rebuild_foreign_source(
        explorer_payload_raw=explorer_raw,
        live_runtime_hex=inspection.runtime_hex,
        compiler=binary,
        expected_compiler_sha256=compiler.sha256,
        expected_address=address,
    )
    return explorer_url, explorer_raw, compiler_version, rebuild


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
    state_root: str,
) -> Tuple[str, ...]:
    zap = config.project_contracts["zapRouter"].address
    genesis = config.project_contracts["genesisEscrow"].address
    expected_basket = tuple(token.address for token in config.tokens)
    graph_hashes: List[str] = []
    # Getter calls below are archived consistency diagnostics. Only these two
    # stateRoot-bound proof digests enter routeGraphEvidenceSha256.
    diagnostic_hashes: List[str] = []

    zap_proof = client.get_proof(zap, list(ZAP_STORAGE_SLOTS))
    graph_hashes.append(
        _archive_rpc_evidence(output_directory, zap_proof, references)
    )
    genesis_proof = client.get_proof(genesis, list(GENESIS_STORAGE_SLOTS))
    graph_hashes.append(
        _archive_rpc_evidence(output_directory, genesis_proof, references)
    )
    try:
        proven = verify_deployment_storage_graph(
            state_root=state_root,
            zap_address=zap,
            zap_codehash=config.project_contracts["zapRouter"].codehash,
            zap_proof=zap_proof.result,
            genesis_address=genesis,
            genesis_codehash=config.project_contracts["genesisEscrow"].codehash,
            genesis_proof=genesis_proof.result,
        )
    except (ProofVerificationError, DeploymentGraphProofError) as exc:
        raise DeploymentGraphError(
            "deployment graph storage proof is invalid: {}".format(exc)
        ) from exc

    expected_routes = tuple(
        (
            1 if candidate.venue == "v2" else 2,
            candidate.pool,
            candidate.fee,
            candidate.pool_codehash,
        )
        for candidate in config.tokens
    )
    proven_zap_routes = tuple(
        (route.venue, route.pool, route.fee, route.pool_codehash)
        for route in proven.zap.routes
    )
    proven_genesis_routes = tuple(
        (route.venue, route.pool, route.pool_codehash)
        for route in proven.genesis.routes
    )
    expected_genesis_routes = tuple(
        (route[0], route[1], route[3]) for route in expected_routes
    )
    expected_genesis_addresses = (
        config.project_contracts["basketVault"].address,
        config.project_contracts["metf"].address,
        zap,
        config.project_contracts["feeCollector"].address,
        config.project_contracts["feeHook"].address,
        config.project_contracts["liquiditySeedEscrow"].address,
        config.project_contracts["liquidityLock"].address,
        config.infrastructure["positionManager"].address,
        config.weth.address,
    )
    expected_genesis_codehashes = (
        config.project_contracts["basketVault"].codehash,
        config.project_contracts["metf"].codehash,
        config.project_contracts["zapRouter"].codehash,
        config.project_contracts["feeCollector"].codehash,
        config.project_contracts["feeHook"].codehash,
        config.project_contracts["liquiditySeedEscrow"].codehash,
        config.project_contracts["liquidityLock"].codehash,
        config.infrastructure["positionManager"].codehash,
        config.weth.codehash,
    )
    proven_genesis_addresses = (
        proven.genesis.vault,
        proven.genesis.metf,
        proven.genesis.zap,
        proven.genesis.fee_collector,
        proven.genesis.hook,
        proven.genesis.liquidity_seed_escrow,
        proven.genesis.liquidity_lock,
        proven.genesis.position_manager,
        proven.genesis.weth,
    )
    proven_genesis_codehashes = (
        proven.genesis.vault_codehash,
        proven.genesis.metf_codehash,
        proven.genesis.zap_codehash,
        proven.genesis.fee_collector_codehash,
        proven.genesis.hook_codehash,
        proven.genesis.liquidity_seed_escrow_codehash,
        proven.genesis.liquidity_lock_codehash,
        proven.genesis.position_manager_codehash,
        proven.genesis.weth_codehash,
    )
    if (
        proven.zap.route_hash != config.route_hash
        or proven.genesis.route_hash != config.route_hash
        or not proven.zap.routes_finalized
        or not proven.genesis.system_configured
        or proven.zap.setup_authority != ZERO_ADDRESS
        or proven.genesis.setup_authority != ZERO_ADDRESS
        or proven.zap.basket != expected_basket
        or proven.genesis.basket != expected_basket
        or proven.genesis.expected_seed_config_hash != config.seed_config_hash
        or proven.genesis.required_founder_notional
        != config.required_founder_notional
        or proven_zap_routes != expected_routes
        or proven_genesis_routes != expected_genesis_routes
        or proven.genesis.has_v2_routes
        != any(route[0] == 1 for route in expected_routes)
        or proven_genesis_addresses != expected_genesis_addresses
        or proven_genesis_codehashes != expected_genesis_codehashes
    ):
        raise DeploymentGraphError(
            "stateRoot-proven deployment graph does not match the authoritative bundle"
        )

    zap_stored = _decode_hash(
        _graph_call(
            client,
            zap,
            SELECTOR_ROUTE_HASH,
            output_directory,
            references,
            diagnostic_hashes,
        ),
        "ZapRouter.routeHash",
    )
    zap_computed = _decode_hash(
        _graph_call(
            client,
            zap,
            SELECTOR_COMPUTE_ROUTE_HASH,
            output_directory,
            references,
            diagnostic_hashes,
        ),
        "ZapRouter.computeRouteHash",
    )
    routes_finalized = _decode_bool(
        _graph_call(
            client,
            zap,
            SELECTOR_ROUTES_FINALIZED,
            output_directory,
            references,
            diagnostic_hashes,
        ),
        "ZapRouter.routesFinalized",
    )
    zap_setup = _decode_address(
        _graph_call(
            client,
            zap,
            SELECTOR_SETUP_AUTHORITY,
            output_directory,
            references,
            diagnostic_hashes,
        ),
        "ZapRouter.setupAuthority",
        allow_zero=True,
    )
    zap_genesis = _decode_address(
        _graph_call(
            client,
            zap,
            SELECTOR_GENESIS_ESCROW,
            output_directory,
            references,
            diagnostic_hashes,
        ),
        "ZapRouter.genesisEscrow",
    )
    zap_basket = _decode_basket(
        _graph_call(
            client,
            zap,
            SELECTOR_BASKET,
            output_directory,
            references,
            diagnostic_hashes,
        ),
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
                    diagnostic_hashes,
                ),
                label,
            )
        )
    live_weth = _decode_address(
        _graph_call(
            client,
            zap,
            SELECTOR_WETH,
            output_directory,
            references,
            diagnostic_hashes,
        ),
        "ZapRouter.weth",
    )
    live_v2_router = _decode_address(
        _graph_call(
            client,
            zap,
            SELECTOR_V2_ROUTER,
            output_directory,
            references,
            diagnostic_hashes,
        ),
        "ZapRouter.v2Router",
    )
    live_v2_factory = _decode_address(
        _graph_call(
            client,
            zap,
            SELECTOR_V2_FACTORY,
            output_directory,
            references,
            diagnostic_hashes,
        ),
        "ZapRouter.v2Factory",
    )
    live_v3_router = _decode_address(
        _graph_call(
            client,
            zap,
            SELECTOR_V3_ROUTER,
            output_directory,
            references,
            diagnostic_hashes,
        ),
        "ZapRouter.v3Router",
    )
    live_v3_factory = _decode_address(
        _graph_call(
            client,
            zap,
            SELECTOR_V3_FACTORY,
            output_directory,
            references,
            diagnostic_hashes,
        ),
        "ZapRouter.v3Factory",
    )

    genesis_route = _decode_hash(
        _graph_call(
            client,
            genesis,
            SELECTOR_ROUTE_HASH,
            output_directory,
            references,
            diagnostic_hashes,
        ),
        "GenesisEscrow.routeHash",
    )
    genesis_setup = _decode_address(
        _graph_call(
            client,
            genesis,
            SELECTOR_SETUP_AUTHORITY,
            output_directory,
            references,
            diagnostic_hashes,
        ),
        "GenesisEscrow.setupAuthority",
        allow_zero=True,
    )
    genesis_zap = _decode_address(
        _graph_call(
            client,
            genesis,
            SELECTOR_ZAP,
            output_directory,
            references,
            diagnostic_hashes,
        ),
        "GenesisEscrow.zap",
    )
    genesis_basket = _decode_basket(
        _graph_call(
            client,
            genesis,
            SELECTOR_BASKET,
            output_directory,
            references,
            diagnostic_hashes,
        ),
        "GenesisEscrow.basket",
    )
    system_configured = _decode_bool(
        _graph_call(
            client,
            genesis,
            SELECTOR_SYSTEM_CONFIGURED,
            output_directory,
            references,
            diagnostic_hashes,
        ),
        "GenesisEscrow.systemConfigured",
    )

    if (
        zap_stored != config.route_hash
        or zap_computed != config.route_hash
        or genesis_route != config.route_hash
    ):
        raise DeploymentGraphError(
            "live stored/computed/Genesis routeHash does not match Task10 receipt"
        )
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
    enable_live_collectors: Optional[bool] = None,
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
    transport_was_supplied = transport is not None
    if transport is None:
        transport = HttpJsonTransport(endpoint)
    collect_live = (
        not transport_was_supplied
        if enable_live_collectors is None
        else enable_live_collectors
    )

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
    snapshot_hash, _snapshot_parent, snapshot_state_root, snapshot_timestamp = _parse_block(snapshot, block_number)
    snapshot_evm_block_number = _parse_evm_block_number(snapshot)
    confirmation = client.get_confirmation_block()
    _archive_rpc_evidence(output_directory, confirmation, references)
    confirmation_hash, confirmation_parent, _confirmation_state_root, confirmation_timestamp = _parse_block(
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
                client, binding, output_directory, references, snapshot_state_root
            )
        return code_cache[key]

    system_runtime_hashes: List[str] = []
    for group_name, group in (
        ("deployment factory", {"deploymentFactory": config.deployment_factory}),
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
        (
            "collector infrastructure",
            {
                "v3PositionManager": config.collector_infrastructure.v3_position_manager,
                **{
                    "lpCustodian{}".format(index): binding
                    for index, binding in enumerate(
                        config.collector_infrastructure.lp_custodians
                    )
                },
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
        client, config, output_directory, references, snapshot_state_root
    )

    collector_references: List[Dict[str, Any]] = []
    roundtrip_gates: Mapping[str, GateResult] = {}
    roundtrip_blocked_detail = "same-run clean Forge route replay is disabled"
    if collect_live:
        try:
            forge_name = shutil.which("forge")
            if forge_name is None:
                raise ForkReplayError("Forge executable is unavailable")
            replay = run_forge_replay(
                repo_root=repository,
                forge_binary=Path(forge_name).resolve(),
                forge_sha256=forge_sha_for_platform(
                    repository / "scanner" / "forge.lock.json"
                ),
                rpc_url=endpoint,
                snapshot_block=block_number,
                snapshot_block_hash=snapshot_hash,
                evm_block_number=snapshot_evm_block_number,
                maximum_roundtrip_loss_bps=config.policy.maximum_roundtrip_loss_bps,
                git_commit=config.evidence_git_commit,
                allowed_untracked_directory=output_directory,
            )
            reference = store_collector_snapshot(
                output_directory, "forge-route-roundtrip-v1", replay.archive
            )
            if reference["sha256"] != replay.archive_sha256:
                raise ForkReplayError("stored Forge archive digest changed")
            collector_references.append(reference)
            roundtrip_gates = replay.gates
        except (ForkReplayError, OSError) as exc:
            roundtrip_blocked_detail = "same-run Forge route replay blocked: {}".format(
                exc
            )

    permanent_locker_sources: Dict[str, str] = {}
    noxa_token_sources: Dict[str, str] = {}
    noxa_locker_reference: Optional[Dict[str, Any]] = None
    noxa_locker_address: Optional[str] = None
    if collect_live:
        noxa_bindings = [
            binding
            for binding in config.collector_infrastructure.lp_custodians
            if binding.address == NOXA_LOCKER_ADDRESS
            and binding.codehash == NOXA_LOCKER_CODEHASH
        ]
        if len(noxa_bindings) == 1:
            try:
                binding = noxa_bindings[0]
                inspection = inspect(binding)
                frontend_raw = fetch_noxa_frontend()
                archive = build_noxa_locker_archive(
                    locker_address=binding.address,
                    locker_runtime=inspection.runtime_hex,
                    runtime_evidence_sha256=inspection.evidence_sha256,
                    frontend_raw=frontend_raw,
                )
                noxa_locker_reference = store_collector_snapshot(
                    output_directory,
                    "noxa-locker-semantics-v1",
                    archive,
                )
                collector_references.append(noxa_locker_reference)
                noxa_locker_address = binding.address
            except (NoxaEvidenceError, OSError):
                noxa_locker_reference = None
                noxa_locker_address = None
    if collect_live:
        for binding in config.collector_infrastructure.lp_custodians:
            if binding.address == NOXA_LOCKER_ADDRESS:
                continue
            try:
                inspection = inspect(binding)
                explorer_url, explorer_raw = fetch_blockscout_source(
                    binding.address
                )
                compiler_version = source_compiler_version(
                    explorer_raw, expected_address=binding.address
                )
                compiler = compiler_binding(
                    repository / "scanner" / "foreign-compilers.lock.json",
                    compiler_version,
                )
                binary = ensure_compiler(
                    compiler, Path.home() / ".cache" / "metf" / "foreign-solc"
                )
                rebuild = rebuild_foreign_source(
                    explorer_payload_raw=explorer_raw,
                    live_runtime_hex=inspection.runtime_hex,
                    compiler=binary,
                    expected_compiler_sha256=compiler.sha256,
                    expected_address=binding.address,
                )
                expected_position_manager = (
                    "0x"
                    + "00" * 12
                    + config.collector_infrastructure.v3_position_manager.address[2:]
                )
                fee_recipient = rebuild.immutable_values.get("feeRecipient", "")
                parameters = {
                    "positionManager": expected_position_manager,
                    "feeRecipient": fee_recipient,
                }
                if (
                    fee_recipient in ("", "0x" + "00" * 32)
                    or not verify_permanent_lp_locker_semantics(
                        rebuild, expected_immutables=parameters
                    )
                ):
                    raise SourceRebuildError(
                        "LP custodian source does not prove permanent custody"
                    )
                source_archive = source_rebuild_archive(
                    address=binding.address,
                    explorer_url=explorer_url,
                    explorer_payload_raw=explorer_raw,
                    live_runtime_hex=inspection.runtime_hex,
                    compiler_version=compiler_version,
                    result=rebuild,
                    runtime_evidence_sha256=inspection.evidence_sha256,
                    semantic_kind="permanent-lp-locker",
                    semantic_parameters=parameters,
                )
                source_reference = store_collector_snapshot(
                    output_directory,
                    "foreign-source-rebuild-v1",
                    source_archive,
                )
                collector_references.append(source_reference)
                permanent_locker_sources[binding.address] = source_reference[
                    "sha256"
                ]
            except (SourceRebuildError, OSError):
                continue

    token_receipts = []
    for token in config.tokens:
        metrics: Dict[str, Any] = {
            "twal24hNativeWei": None,
            "twal24hUsdMicros": None,
            "twalObservationSeconds": None,
            "twalSampleCount": None,
            "twalEvidenceSha256": [],
        }
        token_inspection = inspect(
            ContractBinding(token.address, token.token_codehash)
        )
        pool_inspection = inspect(ContractBinding(token.pool, token.pool_codehash))
        router_inspection = inspect(
            ContractBinding(token.router, token.router_codehash)
        )
        factory_inspection = inspect(
            ContractBinding(token.factory, token.factory_codehash)
        )
        components = (
            token_inspection,
            pool_inspection,
            router_inspection,
            factory_inspection,
        )
        evidence_hashes = tuple(
            dict.fromkeys(
                digest for component in components for digest in component.evidence_sha256
            )
        )
        matched = all(component.matched for component in components)
        state_proofs_verified = all(
            component.state_proof_verified for component in components
        )
        gates: Dict[str, GateResult] = {
            "bytecode": GateResult(
                "bytecode",
                GateStatus.UNKNOWN if matched else GateStatus.FAIL,
                (
                    "token, pool, router and factory runtime observations match and all EIP-1186 proofs are stateRoot-bound; no scanner-validated clean Source-A build attestation is available"
                    if matched and state_proofs_verified
                    else "token, pool, router and factory runtime observations match, but at least one EIP-1186 proof is not independently verified against the pinned stateRoot and no scanner-validated clean Source-A build attestation is available"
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
        if token.symbol in roundtrip_gates:
            gates["route_roundtrip"] = roundtrip_gates[token.symbol]
        else:
            gates["route_roundtrip"] = GateResult(
                "route_roundtrip",
                GateStatus.UNKNOWN,
                roundtrip_blocked_detail,
            )
        if collect_live:
            def archive_collector(evidence: RpcEvidence) -> str:
                return _archive_rpc_evidence(
                    output_directory, evidence, references
                )

            collector_start = len(references)
            owner_profile = None
            alternate_authorities = ()
            source_evidence_sha256: Tuple[str, ...] = ()
            runtime_semantics_verified = False
            try:
                explorer_url, explorer_raw = fetch_blockscout_source(
                    token.address
                )
                compiler_version = source_compiler_version(
                    explorer_raw, expected_address=token.address
                )
                compiler = compiler_binding(
                    repository / "scanner" / "foreign-compilers.lock.json",
                    compiler_version,
                )
                binary = ensure_compiler(
                    compiler, Path.home() / ".cache" / "metf" / "foreign-solc"
                )
                rebuild = rebuild_foreign_source(
                    explorer_payload_raw=explorer_raw,
                    live_runtime_hex=token_inspection.runtime_hex,
                    compiler=binary,
                    expected_compiler_sha256=compiler.sha256,
                    expected_address=token.address,
                )
                owner_profile = verify_owner_guarded_token_semantics(rebuild)
                alternate_authorities = detect_alternate_token_authorities(
                    rebuild
                )
                if owner_profile is None and not alternate_authorities:
                    raise SourceRebuildError(
                        "token source has no recognized authority profile"
                    )
                source_archive = source_rebuild_archive(
                    address=token.address,
                    explorer_url=explorer_url,
                    explorer_payload_raw=explorer_raw,
                    live_runtime_hex=token_inspection.runtime_hex,
                    compiler_version=compiler_version,
                    result=rebuild,
                    runtime_evidence_sha256=token_inspection.evidence_sha256,
                    semantic_kind="token-admin",
                    semantic_parameters={},
                )
                source_reference = store_collector_snapshot(
                    output_directory,
                    "foreign-source-rebuild-v1",
                    source_archive,
                )
                collector_references.append(source_reference)
                source_evidence_sha256 = (source_reference["sha256"],)
            except (SourceRebuildError, OSError):
                owner_profile = None
                alternate_authorities = ()

            if (
                owner_profile is None
                and not alternate_authorities
                and noxa_locker_reference is not None
                and noxa_locker_address is not None
                and token.venue == "v3"
            ):
                try:
                    noxa_archive = build_noxa_token_archive(
                        token_address=token.address,
                        token_runtime=token_inspection.runtime_hex,
                        token_codehash=token.token_codehash,
                        runtime_evidence_sha256=token_inspection.evidence_sha256,
                        v3_factory=token.factory,
                        locker_evidence_sha256=noxa_locker_reference["sha256"],
                    )
                    noxa_reference = store_collector_snapshot(
                        output_directory,
                        "noxa-token-semantics-v1",
                        noxa_archive,
                    )
                    collector_references.append(noxa_reference)
                    noxa_token_sources[token.address] = noxa_reference["sha256"]
                    source_evidence_sha256 = (
                        noxa_reference["sha256"],
                        noxa_locker_reference["sha256"],
                    )
                    runtime_semantics_verified = True
                except (NoxaEvidenceError, OSError):
                    runtime_semantics_verified = False

            try:
                gates["admin_code_freeze"] = collect_admin_code_freeze_gate(
                    client,
                    archive_collector,
                    token=token.address,
                    state_root=snapshot_state_root,
                    owner_profile=owner_profile,
                    alternate_authorities=alternate_authorities,
                    source_evidence_sha256=source_evidence_sha256,
                    route_replay_gate=roundtrip_gates.get(token.symbol),
                    runtime_semantics_verified=runtime_semantics_verified,
                )
            except (CollectorUnknown, RpcProtocolError) as exc:
                gates["admin_code_freeze"] = GateResult(
                    "admin_code_freeze",
                    GateStatus.UNKNOWN,
                    "admin/code-freeze collector blocked before complete verifiable evidence",
                    tuple(
                        reference["sha256"]
                        for reference in references[collector_start:]
                    ),
                    EvidenceOrigin.SCANNER_RPC,
                )

            collector_start = len(references)
            try:
                price_source = _canonical_price_source(config)
                if token.venue == "v2":
                    gates["lp_lock"] = collect_v2_lp_lock_gate(
                        client,
                        archive_collector,
                        token=token.address,
                        pool=token.pool,
                        weth=config.weth.address,
                        price_source=price_source,
                        snapshot_block=block_number,
                        state_root=snapshot_state_root,
                        minimum_locked_usd_micros=config.policy.minimum_locked_usd_micros,
                        trusted_locker_codehashes=config.policy.trusted_locker_codehashes,
                    )
                else:
                    hints = [
                        hint
                        for hint in config.collector_infrastructure.v3_positions
                        if hint.token_index == token.index
                    ]
                    if len(hints) != 1:
                        raise CollectorUnknown(
                            "v3 position hint is missing or duplicated"
                        )
                    hint = hints[0]
                    custodian = next(
                        (
                            binding
                            for binding in config.collector_infrastructure.lp_custodians
                            if binding.address == hint.custodian
                        ),
                        None,
                    )
                    if custodian is None:
                        raise CollectorUnknown("v3 custodian binding is missing")
                    source_digest = permanent_locker_sources.get(
                        custodian.address
                    )
                    if (
                        source_digest is None
                        and custodian.address == noxa_locker_address
                        and token.address in noxa_token_sources
                        and noxa_locker_reference is not None
                    ):
                        source_digest = noxa_locker_reference["sha256"]
                    verified = source_digest is not None
                    semantic_evidence = ((source_digest,) if verified else ())
                    profile = V3PositionProfile(
                        position_id=hint.position_id,
                        owner=custodian.address,
                        owner_codehash=custodian.codehash,
                        owner_kind="locker" if verified else "locker-candidate",
                        lock_verified=verified,
                        semantic_evidence_sha256=semantic_evidence,
                    )
                    trusted = set(config.policy.trusted_locker_codehashes)
                    if verified:
                        trusted.add(custodian.codehash)
                    gates["lp_lock"] = collect_v3_lp_lock_gate(
                        client,
                        archive_collector,
                        token=token.address,
                        pool=token.pool,
                        fee=token.fee,
                        weth=config.weth.address,
                        factory=token.factory,
                        position_manager=config.collector_infrastructure.v3_position_manager.address,
                        price_source=price_source,
                        snapshot_block=block_number,
                        state_root=snapshot_state_root,
                        minimum_locked_usd_micros=config.policy.minimum_locked_usd_micros,
                        positions=(profile,),
                        trusted_locker_codehashes=tuple(trusted),
                        complete=False,
                    )
            except (CollectorUnknown, RpcProtocolError) as exc:
                gates["lp_lock"] = GateResult(
                    "lp_lock",
                    GateStatus.UNKNOWN,
                    "LP-lock collector blocked before complete verifiable evidence",
                    tuple(
                        reference["sha256"]
                        for reference in references[collector_start:]
                    ),
                    EvidenceOrigin.SCANNER_COLLECTOR,
                )

            collector_start = len(references)
            try:
                ledger = collect_transfer_ledger(
                    client,
                    archive_collector,
                    token=token.address,
                    snapshot_block=block_number,
                )
                if not pool_inspection.state_proof_verified:
                    raise CollectorUnknown(
                        "route-pool classification lacks a stateRoot proof"
                    )
                pool_proof_digest = pool_inspection.evidence_sha256[1]
                gates["holder_concentration"] = collect_holder_gate(
                    ledger=ledger,
                    max_share_bps=config.policy.max_holder_share_bps,
                    proven_pool=token.pool,
                    pool_codehash=token.pool_codehash,
                    pool_classification_evidence_sha256=pool_proof_digest,
                )
            except (CollectorUnknown, RpcProtocolError) as exc:
                partial = tuple(
                    reference["sha256"]
                    for reference in references[collector_start:]
                )
                gates["holder_concentration"] = GateResult(
                    "holder_concentration",
                    GateStatus.UNKNOWN,
                    "holder_concentration collector blocked before complete verifiable evidence",
                    partial,
                    EvidenceOrigin.SCANNER_RPC,
                )

            collector_start = len(references)
            try:
                gates["age"] = collect_pool_age_gate(
                    client,
                    archive_collector,
                    token=token.address,
                    pool=token.pool,
                    factory=token.factory,
                    venue=token.venue,
                    fee=token.fee,
                    weth=config.weth.address,
                    snapshot_block=block_number,
                    snapshot_timestamp=snapshot_timestamp,
                    minimum_age_seconds=config.policy.minimum_age_seconds,
                )
            except (CollectorUnknown, RpcProtocolError) as exc:
                gates["age"] = GateResult(
                    "age",
                    GateStatus.UNKNOWN,
                    "pool-age collector blocked before complete verifiable evidence",
                    tuple(
                        reference["sha256"]
                        for reference in references[collector_start:]
                    ),
                    EvidenceOrigin.SCANNER_RPC,
                )

            collector_start = len(references)
            try:
                measurement = collect_twal_measurement(
                    client,
                    archive_collector,
                    token=token.address,
                    pool=token.pool,
                    pool_codehash=token.pool_codehash,
                    venue=token.venue,
                    weth=config.weth.address,
                    price_source=_canonical_price_source(config),
                    snapshot_block=block_number,
                    state_root=snapshot_state_root,
                    snapshot_timestamp=snapshot_timestamp,
                    minimum_twal_usd_micros=config.policy.minimum_twal_usd_micros,
                    minimum_observation_seconds=config.policy.minimum_twal_observation_seconds,
                    maximum_sample_gap_seconds=config.policy.maximum_twal_sample_gap_seconds,
                )
                gates["minimum_twal"] = measurement.gate
                if measurement.gate.status is GateStatus.PASS:
                    metrics = {
                        "twal24hNativeWei": str(measurement.twal24h_wei),
                        "twal24hUsdMicros": str(
                            measurement.twal24h_usd_micros
                        ),
                        "twalObservationSeconds": measurement.observation_seconds,
                        "twalSampleCount": measurement.sample_count,
                        "twalEvidenceSha256": list(
                            measurement.gate.evidence_sha256
                        ),
                    }
            except (CollectorUnknown, RpcProtocolError) as exc:
                gates["minimum_twal"] = GateResult(
                    "minimum_twal",
                    GateStatus.UNKNOWN,
                    "TWAL collector blocked before complete verifiable evidence",
                    tuple(
                        reference["sha256"]
                        for reference in references[collector_start:]
                    ),
                    EvidenceOrigin.SCANNER_RPC,
                )

            collector_start = len(references)
            try:
                gates["trading_continuity"] = collect_trading_continuity_gate(
                    client,
                    archive_collector,
                    pool=token.pool,
                    venue=token.venue,
                    snapshot_block=block_number,
                    snapshot_timestamp=snapshot_timestamp,
                    minimum_days=config.policy.minimum_continuity_days,
                )
            except (CollectorUnknown, RpcProtocolError) as exc:
                gates["trading_continuity"] = GateResult(
                    "trading_continuity",
                    GateStatus.UNKNOWN,
                    "trading-continuity collector blocked before complete verifiable evidence",
                    tuple(
                        reference["sha256"]
                        for reference in references[collector_start:]
                    ),
                    EvidenceOrigin.SCANNER_RPC,
                )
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
                "metrics": (
                    metrics
                    if metrics["twalEvidenceSha256"]
                    else {
                        **metrics,
                        "twalEvidenceSha256": list(
                            gates["minimum_twal"].evidence_sha256
                        ),
                    }
                ),
            }
        )

    final_snapshot = client.get_snapshot_block()
    _archive_rpc_evidence(output_directory, final_snapshot, references)
    final_hash, final_parent, final_state_root, final_timestamp = _parse_block(final_snapshot, block_number)
    final_evm_block_number = _parse_evm_block_number(final_snapshot)
    if (
        final_hash != snapshot_hash
        or final_parent != _snapshot_parent
        or final_state_root != snapshot_state_root
        or final_timestamp != snapshot_timestamp
        or final_evm_block_number != snapshot_evm_block_number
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
        snapshot_state_root=snapshot_state_root,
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
        deployment_factory=config.deployment_factory,
        contracts=config.project_contracts,
        libraries=config.libraries,
        infrastructure=config.infrastructure,
        route_infrastructure={
            "weth": config.weth,
            "v2": config.venue_infrastructure["v2"],
            "v3": config.venue_infrastructure["v3"],
        },
        collector_infrastructure=config.collector_infrastructure,
        runtime_evidence_sha256=system_runtime_hashes,
        route_graph_evidence_sha256=route_graph_hashes,
        tokens=token_receipts,
        raw_evidence=references,
        collector_evidence=collector_references,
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
