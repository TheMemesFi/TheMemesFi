"""State-root-bound decoding for the immutable Phase-0 deployment graph.

The public Solidity getters remain useful diagnostics, but admission truth is
decoded from exact EIP-1186 storage proofs anchored to the snapshot stateRoot.
Slot constants below are deliberately explicit and mirror the Solidity 0.8.26
storage layouts of ``ZapRouter`` and ``GenesisEscrow``.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping, Tuple

from .mpt import verify_account_proof, verify_storage_proofs


ZERO_ADDRESS = "0x" + "00" * 20
ZERO_HASH = "0x" + "00" * 32
ZAP_STORAGE_SLOTS = tuple(hex(slot) for slot in range(17))
GENESIS_STORAGE_SLOTS = tuple(hex(slot) for slot in range(39))


class DeploymentGraphProofError(ValueError):
    pass


@dataclass(frozen=True)
class StoredRoute:
    venue: int
    pool: str
    fee: int
    pool_codehash: str


@dataclass(frozen=True)
class ZapStorageGraph:
    basket: Tuple[str, ...]
    routes: Tuple[StoredRoute, ...]
    setup_authority: str
    routes_finalized: bool
    route_hash: str


@dataclass(frozen=True)
class GenesisStorageGraph:
    setup_authority: str
    state: int
    system_configured: bool
    vault: str
    metf: str
    zap: str
    fee_collector: str
    hook: str
    liquidity_seed_escrow: str
    liquidity_lock: str
    position_manager: str
    weth: str
    vault_codehash: str
    metf_codehash: str
    zap_codehash: str
    fee_collector_codehash: str
    hook_codehash: str
    liquidity_seed_escrow_codehash: str
    liquidity_lock_codehash: str
    position_manager_codehash: str
    weth_codehash: str
    route_hash: str
    expected_seed_config_hash: str
    required_founder_notional: int
    basket: Tuple[str, ...]
    routes: Tuple[StoredRoute, ...]
    has_v2_routes: bool


@dataclass(frozen=True)
class DeploymentStorageGraph:
    zap: ZapStorageGraph
    genesis: GenesisStorageGraph


def _slot_key(slot: int) -> str:
    return "0x" + slot.to_bytes(32, "big").hex()


def _word(values: Mapping[str, int], slot: int, label: str) -> int:
    key = _slot_key(slot)
    value = values.get(key)
    if isinstance(value, bool) or not isinstance(value, int) or value < 0 or value >= 1 << 256:
        raise DeploymentGraphProofError("{} storage word is missing".format(label))
    return value


def _address_word(value: int, label: str, *, allow_zero: bool = False) -> str:
    if value >> 160:
        raise DeploymentGraphProofError("{} address word is not canonical".format(label))
    result = "0x{:040x}".format(value)
    if not allow_zero and result == ZERO_ADDRESS:
        raise DeploymentGraphProofError("{} address is zero".format(label))
    return result


def _hash_word(value: int, label: str, *, allow_zero: bool = False) -> str:
    result = "0x{:064x}".format(value)
    if not allow_zero and result == ZERO_HASH:
        raise DeploymentGraphProofError("{} hash is zero".format(label))
    return result


def _decode_zap(values: Mapping[str, int]) -> ZapStorageGraph:
    basket = tuple(
        _address_word(_word(values, slot, "ZapRouter.basket"), "ZapRouter.basket")
        for slot in range(5)
    )
    routes = []
    for index in range(5):
        packed = _word(values, 5 + index * 2, "ZapRouter.routes")
        if packed >> 192:
            raise DeploymentGraphProofError(
                "ZapRouter.routes({}) packed word is not canonical".format(index)
            )
        venue = packed & 0xFF
        pool = _address_word(
            (packed >> 8) & ((1 << 160) - 1),
            "ZapRouter.routes({}).pool".format(index),
        )
        fee = (packed >> 168) & ((1 << 24) - 1)
        if venue not in (1, 2):
            raise DeploymentGraphProofError(
                "ZapRouter.routes({}) venue is invalid".format(index)
            )
        routes.append(
            StoredRoute(
                venue,
                pool,
                fee,
                _hash_word(
                    _word(values, 6 + index * 2, "ZapRouter.routes"),
                    "ZapRouter.routes({}).poolCodehash".format(index),
                ),
            )
        )
    packed_status = _word(values, 15, "ZapRouter setup/finalization")
    if packed_status >> 168:
        raise DeploymentGraphProofError(
            "ZapRouter setup/finalization word is not canonical"
        )
    finalized = (packed_status >> 160) & 0xFF
    if finalized not in (0, 1):
        raise DeploymentGraphProofError("ZapRouter.routesFinalized is not a bool")
    return ZapStorageGraph(
        basket=basket,
        routes=tuple(routes),
        setup_authority=_address_word(
            packed_status & ((1 << 160) - 1),
            "ZapRouter.setupAuthority",
            allow_zero=True,
        ),
        routes_finalized=bool(finalized),
        route_hash=_hash_word(
            _word(values, 16, "ZapRouter.routeHash"), "ZapRouter.routeHash"
        ),
    )


def _decode_genesis(values: Mapping[str, int]) -> GenesisStorageGraph:
    packed_status = _word(values, 0, "GenesisEscrow setup/state/configured")
    if packed_status >> 176:
        raise DeploymentGraphProofError(
            "GenesisEscrow setup/state/configured word is not canonical"
        )
    state = (packed_status >> 160) & 0xFF
    configured = (packed_status >> 168) & 0xFF
    if state > 7 or configured not in (0, 1):
        raise DeploymentGraphProofError("GenesisEscrow status word is invalid")
    addresses = tuple(
        _address_word(
            _word(values, slot, "GenesisEscrow system address"),
            "GenesisEscrow system address",
        )
        for slot in range(1, 10)
    )
    codehashes = tuple(
        _hash_word(
            _word(values, slot, "GenesisEscrow system codehash"),
            "GenesisEscrow system codehash",
        )
        for slot in range(10, 19)
    )
    basket = tuple(
        _address_word(
            _word(values, slot, "GenesisEscrow.basket"),
            "GenesisEscrow.basket",
        )
        for slot in range(22, 27)
    )
    packed_venues = _word(values, 27, "GenesisEscrow route venues")
    if packed_venues >> 40:
        raise DeploymentGraphProofError(
            "GenesisEscrow route venues word is not canonical"
        )
    routes = []
    for index in range(5):
        venue = (packed_venues >> (index * 8)) & 0xFF
        if venue not in (1, 2):
            raise DeploymentGraphProofError(
                "GenesisEscrow route {} venue is invalid".format(index)
            )
        routes.append(
            StoredRoute(
                venue,
                _address_word(
                    _word(values, 28 + index, "GenesisEscrow route pool"),
                    "GenesisEscrow route pool",
                ),
                0,
                _hash_word(
                    _word(values, 33 + index, "GenesisEscrow route pool codehash"),
                    "GenesisEscrow route pool codehash",
                ),
            )
        )
    packed_route_status = _word(values, 38, "GenesisEscrow route status")
    has_v2_routes = packed_route_status & 0xFF
    if has_v2_routes not in (0, 1) or packed_route_status >> 200:
        raise DeploymentGraphProofError(
            "GenesisEscrow route status word is not canonical"
        )
    return GenesisStorageGraph(
        setup_authority=_address_word(
            packed_status & ((1 << 160) - 1),
            "GenesisEscrow.setupAuthority",
            allow_zero=True,
        ),
        state=state,
        system_configured=bool(configured),
        vault=addresses[0],
        metf=addresses[1],
        zap=addresses[2],
        fee_collector=addresses[3],
        hook=addresses[4],
        liquidity_seed_escrow=addresses[5],
        liquidity_lock=addresses[6],
        position_manager=addresses[7],
        weth=addresses[8],
        vault_codehash=codehashes[0],
        metf_codehash=codehashes[1],
        zap_codehash=codehashes[2],
        fee_collector_codehash=codehashes[3],
        hook_codehash=codehashes[4],
        liquidity_seed_escrow_codehash=codehashes[5],
        liquidity_lock_codehash=codehashes[6],
        position_manager_codehash=codehashes[7],
        weth_codehash=codehashes[8],
        route_hash=_hash_word(
            _word(values, 19, "GenesisEscrow.routeHash"),
            "GenesisEscrow.routeHash",
        ),
        expected_seed_config_hash=_hash_word(
            _word(values, 20, "GenesisEscrow.expectedSeedConfigHash"),
            "GenesisEscrow.expectedSeedConfigHash",
        ),
        required_founder_notional=_word(
            values, 21, "GenesisEscrow.requiredFounderNotional"
        ),
        basket=basket,
        routes=tuple(routes),
        has_v2_routes=bool(has_v2_routes),
    )


def verify_deployment_storage_graph(
    *,
    state_root: str,
    zap_address: str,
    zap_codehash: str,
    zap_proof: Any,
    genesis_address: str,
    genesis_codehash: str,
    genesis_proof: Any,
) -> DeploymentStorageGraph:
    zap_account = verify_account_proof(
        state_root=state_root, address=zap_address, proof_result=zap_proof
    )
    genesis_account = verify_account_proof(
        state_root=state_root, address=genesis_address, proof_result=genesis_proof
    )
    if zap_account.code_hash != zap_codehash.lower():
        raise DeploymentGraphProofError("ZapRouter proof codehash mismatch")
    if genesis_account.code_hash != genesis_codehash.lower():
        raise DeploymentGraphProofError("GenesisEscrow proof codehash mismatch")
    zap_values = verify_storage_proofs(
        state_root=state_root,
        address=zap_address,
        proof_result=zap_proof,
        expected_slots=ZAP_STORAGE_SLOTS,
    )
    genesis_values = verify_storage_proofs(
        state_root=state_root,
        address=genesis_address,
        proof_result=genesis_proof,
        expected_slots=GENESIS_STORAGE_SLOTS,
    )
    return DeploymentStorageGraph(
        zap=_decode_zap(zap_values),
        genesis=_decode_genesis(genesis_values),
    )
