"""Scanner-owned, block-pinned on-chain admission collectors.

These collectors derive facts from raw JSON-RPC responses.  They never accept a
caller-authored ``status`` or ``complete`` flag.  Every response is handed to an
archive callback before it is interpreted.  A malformed log, an uncovered block
range, a provider-size boundary, or a failed reconciliation returns ``UNKNOWN``.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Tuple

from .admission import (
    BURN_ADDRESSES,
    EvidenceOrigin,
    GateResult,
    GateStatus,
    evaluate_age,
    evaluate_holder_concentration,
    evaluate_lp_lock,
    evaluate_trading_continuity,
    evaluate_twal,
)
from .admission_input import (
    CANONICAL_USD_REFERENCE_FACTORY_ADDRESS_4663,
    CANONICAL_USD_REFERENCE_FACTORY_CODEHASH_4663,
    CANONICAL_USD_REFERENCE_FEE_4663,
    CANONICAL_USD_REFERENCE_POOL_ADDRESS_4663,
    CANONICAL_USD_REFERENCE_POOL_CODEHASH_4663,
    CANONICAL_USD_REFERENCE_STABLE_ADDRESS_4663,
    CANONICAL_USD_REFERENCE_STABLE_CODEHASH_4663,
    CANONICAL_USD_REFERENCE_STABLE_DECIMALS_4663,
    CANONICAL_USD_REFERENCE_STABLE_IMPLEMENTATION_ADDRESS_4663,
    CANONICAL_USD_REFERENCE_STABLE_IMPLEMENTATION_CODEHASH_4663,
    CANONICAL_USD_REFERENCE_WETH_ADDRESS_4663,
    CANONICAL_USD_REFERENCE_WETH_CODEHASH_4663,
    MINIMUM_USD_REFERENCE_ACTIVE_LIQUIDITY_4663,
    MINIMUM_USD_REFERENCE_STABLE_RESERVE_RAW_4663,
)
from .rpc import (
    PinnedRpcClient,
    RpcEvidence,
    RpcProtocolError,
    keccak256,
    keccak256_hex,
)
from .mpt import (
    ProofVerificationError,
    verify_account_proof,
    verify_account_proof_or_absence,
    verify_storage_proofs,
)
from .source_rebuild import AlternateAuthorityProfile, OwnerAuthorityProfile
from .receipt_trie import ReceiptTrieError, block_header_hash, receipts_root


ArchiveRpc = Callable[[RpcEvidence], str]

TRANSFER_TOPIC = "0x" + keccak256(b"Transfer(address,address,uint256)").hex()
V2_SWAP_TOPIC = "0x" + keccak256(
    b"Swap(address,uint256,uint256,uint256,uint256,address)"
).hex()
V3_SWAP_TOPIC = "0x" + keccak256(
    b"Swap(address,address,int256,int256,uint160,uint128,int24)"
).hex()
V2_PAIR_CREATED_TOPIC = "0x" + keccak256(
    b"PairCreated(address,address,address,uint256)"
).hex()
V3_POOL_CREATED_TOPIC = "0x" + keccak256(
    b"PoolCreated(address,address,uint24,int24,address)"
).hex()
TOTAL_SUPPLY_SELECTOR = "0x18160ddd"
BALANCE_OF_SELECTOR = "0x70a08231"
TOKEN0_SELECTOR = "0x0dfe1681"
TOKEN1_SELECTOR = "0xd21220a7"
SLOT0_SELECTOR = "0x3850c7bd"
GET_RESERVES_SELECTOR = "0x0902f1ac"
OWNER_OF_SELECTOR = "0x6352211e"
POSITIONS_SELECTOR = "0x99fbab88"
GET_POOL_SELECTOR = "0x1698ee82"
FACTORY_SELECTOR = "0xc45a0155"
FEE_SELECTOR = "0xddca3f43"
LIQUIDITY_SELECTOR = "0x1a686502"
DECIMALS_SELECTOR = "0x313ce567"
GET_LAUNCHED_TOKEN_SELECTOR = "0x3cf28b5a"
SAFE_GET_OWNERS_SELECTOR = "0xa0e67e2b"
ZERO_ADDRESS = "0x" + "00" * 20
EMPTY_CODE_HASH = "0x" + keccak256(b"").hex()
Q96 = 1 << 96
Q192 = 1 << 192
MIN_TICK = -887272
MAX_TICK = 887272
UNISWAP_V3_POOL_CODEHASHES_4663 = frozenset(
    {
        "0xf54b18fdd4021731542b67112c0f0e745ca7ed610df17dae69a13b06dddf92f8",
        "0xee5880e0485c109dc1c072e9af9b8e2a2404a3bdf3c8662e47cb40c06cb64e9c",
        "0xe6cdd16efcee7bb14009edab3e568965653c17dc182269c757c4396d096a5bd4",
        "0xc7f469505cec278e701871c92857b6b7aa39e5424146b7ab5c3337a7fd29f612",
        "0x77c81972b2f40568bc06f92e3ad673a833f1c3eb27369740b54d55361f1c3ca4",
        "0x9b98726382f028f694ba15f1cc769f840133290d438b34551f3f568219ab2948",
        "0x3e6cf31c4ae7099b898b9b787465ecbdcc2b1310dcc3454caad88cdf038ab35b",
        "0x8c80c35f2c7f065f0a6536a835a4e9ba7e9eb6bab099d1aeda4ab51c4750950a",
        CANONICAL_USD_REFERENCE_POOL_CODEHASH_4663,
    }
)

# ERC-1967 slots: keccak(label) - 1.
EIP1967_IMPLEMENTATION_SLOT = (
    "0x360894a13ba1a3210667c828492db98dca3e2076cc3735a920a3ca505d382bbc"
)
EIP1967_ADMIN_SLOT = (
    "0xb53127684a568b3173ae13b9f8a6016e243e63b6e8ee1178d6a717850b5d6103"
)
EIP1967_BEACON_SLOT = (
    "0xa3f0ad74e5423aebfd80d3ef4346578335a9a72aeaee59ff6cb3582b35133d50"
)


class CollectorUnknown(RuntimeError):
    pass


@dataclass(frozen=True)
class TransferLedger:
    total_supply: int
    balances: Mapping[str, int]
    first_transfer_block: int
    evidence_sha256: Tuple[str, ...]


@dataclass(frozen=True)
class StablePriceSource:
    """Fully pinned Chain-4663 USDG/WETH reference identity and depth policy."""

    pool: str
    pool_codehash: str
    stable_token: str
    stable_token_codehash: str
    stable_implementation: str
    stable_implementation_codehash: str
    weth: str
    weth_codehash: str
    factory: str
    factory_codehash: str
    fee: int
    minimum_stable_reserve_raw: int
    minimum_active_liquidity: int


@dataclass(frozen=True)
class PoolValue:
    usd_micros: int
    weth_wei: int
    evidence_sha256: Tuple[str, ...]


@dataclass(frozen=True)
class TwalMeasurement:
    gate: GateResult
    twal24h_wei: Optional[int]
    twal24h_usd_micros: Optional[int]
    observation_seconds: int
    sample_count: int


@dataclass(frozen=True)
class V3OracleCoverage:
    oldest_timestamp: int
    latest_timestamp: int
    covered_seconds: int
    covers_window: bool
    evidence_sha256: Tuple[str, ...]


@dataclass(frozen=True)
class UnlockedContractProfile:
    address: str
    codehash: str
    semantic_evidence_sha256: Tuple[str, ...]


@dataclass(frozen=True)
class V3PositionProfile:
    position_id: int
    owner: str
    owner_codehash: str
    owner_kind: str
    lock_verified: bool
    semantic_evidence_sha256: Tuple[str, ...] = ()


@dataclass(frozen=True)
class V2LpInventory:
    ledger: TransferLedger
    owner_accounts: Mapping[str, Tuple[str, str]]


def _word_uint(value: Any, label: str) -> int:
    if not isinstance(value, str) or not value.startswith("0x") or len(value) != 66:
        raise CollectorUnknown("{} returned malformed uint256".format(label))
    try:
        return int(value[2:], 16)
    except ValueError as exc:
        raise CollectorUnknown("{} returned malformed hex".format(label)) from exc


def _words(value: Any, count: int, label: str) -> Tuple[int, ...]:
    if (
        not isinstance(value, str)
        or not value.startswith("0x")
        or len(value) != 2 + 64 * count
    ):
        raise CollectorUnknown("{} returned malformed ABI words".format(label))
    result = []
    for index in range(count):
        word = value[2 + index * 64 : 2 + (index + 1) * 64]
        try:
            result.append(int(word, 16))
        except ValueError as exc:
            raise CollectorUnknown("{} returned malformed hex".format(label)) from exc
    return tuple(result)


def _word_address(value: int, label: str) -> str:
    if value < 0 or value >= 1 << 160:
        raise CollectorUnknown("{} returned a non-canonical address".format(label))
    return "0x{:040x}".format(value)


def _address_argument(value: str) -> str:
    if not isinstance(value, str) or len(value) != 42 or not value.startswith("0x"):
        raise CollectorUnknown("address argument is malformed")
    try:
        number = int(value[2:], 16)
    except ValueError as exc:
        raise CollectorUnknown("address argument is malformed hex") from exc
    return "{:064x}".format(number)


def _uint_argument(value: int) -> str:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0 or value >= 1 << 256:
        raise CollectorUnknown("uint256 argument is malformed")
    return "{:064x}".format(value)


def _signed_word(value: int, bits: int, label: str) -> int:
    if value >= 1 << bits:
        value -= 1 << 256
    if value < -(1 << (bits - 1)) or value >= 1 << (bits - 1):
        raise CollectorUnknown("{} is outside int{}".format(label, bits))
    return value


def _call_at(
    client: PinnedRpcClient,
    archive: ArchiveRpc,
    *,
    target: str,
    data: str,
    block_number: int,
) -> Tuple[Any, str]:
    response = client.eth_call_at(
        {"to": target, "data": data}, block_number
    )
    return response.result, archive(response)


def _token_balance_at(
    client: PinnedRpcClient,
    archive: ArchiveRpc,
    *,
    token: str,
    holder: str,
    block_number: int,
) -> Tuple[int, str]:
    result, digest = _call_at(
        client,
        archive,
        target=token,
        data=BALANCE_OF_SELECTOR + _address_argument(holder),
        block_number=block_number,
    )
    return _word_uint(result, "balanceOf"), digest


def _pool_tokens_at(
    client: PinnedRpcClient,
    archive: ArchiveRpc,
    *,
    pool: str,
    block_number: int,
) -> Tuple[str, str, Tuple[str, ...]]:
    token0_raw, evidence0 = _call_at(
        client,
        archive,
        target=pool,
        data=TOKEN0_SELECTOR,
        block_number=block_number,
    )
    token1_raw, evidence1 = _call_at(
        client,
        archive,
        target=pool,
        data=TOKEN1_SELECTOR,
        block_number=block_number,
    )
    token0 = _word_address(_words(token0_raw, 1, "token0")[0], "token0")
    token1 = _word_address(_words(token1_raw, 1, "token1")[0], "token1")
    if token0 == token1:
        raise CollectorUnknown("pool tokens are duplicated")
    return token0, token1, (evidence0, evidence1)


def _sqrt_price_at(
    client: PinnedRpcClient,
    archive: ArchiveRpc,
    *,
    pool: str,
    block_number: int,
) -> Tuple[int, str]:
    raw, digest = _call_at(
        client,
        archive,
        target=pool,
        data=SLOT0_SELECTOR,
        block_number=block_number,
    )
    if not isinstance(raw, str) or not raw.startswith("0x") or len(raw) < 66:
        raise CollectorUnknown("slot0 returned malformed ABI data")
    try:
        sqrt_price = int(raw[2:66], 16)
    except ValueError as exc:
        raise CollectorUnknown("slot0 sqrtPrice is malformed") from exc
    if sqrt_price <= 0 or sqrt_price >= 1 << 160:
        raise CollectorUnknown("slot0 sqrtPrice is outside uint160")
    return sqrt_price, digest


def _ratio_value(amount: int, sqrt_price_x96: int, *, input_is_token0: bool) -> int:
    squared = sqrt_price_x96 * sqrt_price_x96
    if input_is_token0:
        return amount * squared // Q192
    return amount * Q192 // squared


def _stable_micros_from_weth(
    weth_wei: int,
    sqrt_price_x96: int,
    *,
    weth_is_token0: bool,
    stable_decimals: int,
) -> int:
    stable_raw = _ratio_value(
        weth_wei, sqrt_price_x96, input_is_token0=weth_is_token0
    )
    if stable_decimals >= 6:
        return stable_raw // (10 ** (stable_decimals - 6))
    return stable_raw * (10 ** (6 - stable_decimals))


def _sqrt_ratio_at_tick(tick: int) -> int:
    if isinstance(tick, bool) or not isinstance(tick, int) or tick < MIN_TICK or tick > MAX_TICK:
        raise CollectorUnknown("v3 position tick is outside TickMath bounds")
    absolute = -tick if tick < 0 else tick
    ratio = (
        0xFFFcb933BD6FAD37AA2D162D1A594001
        if absolute & 0x1
        else 0x100000000000000000000000000000000
    )
    constants = (
        (0x2, 0xFFF97272373D413259A46990580E213A),
        (0x4, 0xFFF2E50F5F656932EF12357CF3C7FDCC),
        (0x8, 0xFFE5CACA7E10E4E61C3624EAA0941CD0),
        (0x10, 0xFFCB9843D60F6159C9DB58835C926644),
        (0x20, 0xFF973B41FA98C081472E6896DFB254C0),
        (0x40, 0xFF2EA16466C96A3843EC78B326B52861),
        (0x80, 0xFE5DEE046A99A2A811C461F1969C3053),
        (0x100, 0xFCBE86C7900A88AEDCFFC83B479AA3A4),
        (0x200, 0xF987A7253AC413176F2B074CF7815E54),
        (0x400, 0xF3392B0822B70005940C7A398E4B70F3),
        (0x800, 0xE7159475A2C29B7443B29C7FA6E889D9),
        (0x1000, 0xD097F3BDFD2022B8845AD8F792AA5825),
        (0x2000, 0xA9F746462D870FDF8A65DC1F90E061E5),
        (0x4000, 0x70D869A156D2A1B890BB3DF62BAF32F7),
        (0x8000, 0x31BE135F97D08FD981231505542FCFA6),
        (0x10000, 0x9AA508B5B7A84E1C677DE54F3E99BC9),
        (0x20000, 0x5D6AF8DEDB81196699C329225EE604),
        (0x40000, 0x2216E584F5FA1EA926041BEDFE98),
        (0x80000, 0x48A170391F7DC42444E8FA2),
    )
    for mask, multiplier in constants:
        if absolute & mask:
            ratio = (ratio * multiplier) >> 128
    if tick > 0:
        ratio = ((1 << 256) - 1) // ratio
    return (ratio >> 32) + (1 if ratio & ((1 << 32) - 1) else 0)


def _position_amounts(
    liquidity: int, tick_lower: int, tick_upper: int, sqrt_price_x96: int
) -> Tuple[int, int]:
    if liquidity < 0 or liquidity >= 1 << 128 or tick_lower >= tick_upper:
        raise CollectorUnknown("v3 position liquidity/ticks are invalid")
    sqrt_lower = _sqrt_ratio_at_tick(tick_lower)
    sqrt_upper = _sqrt_ratio_at_tick(tick_upper)
    if sqrt_price_x96 <= sqrt_lower:
        amount0 = liquidity * (sqrt_upper - sqrt_lower) * Q96 // sqrt_upper // sqrt_lower
        amount1 = 0
    elif sqrt_price_x96 < sqrt_upper:
        amount0 = liquidity * (sqrt_upper - sqrt_price_x96) * Q96 // sqrt_upper // sqrt_price_x96
        amount1 = liquidity * (sqrt_price_x96 - sqrt_lower) // Q96
    else:
        amount0 = 0
        amount1 = liquidity * (sqrt_upper - sqrt_lower) // Q96
    return amount0, amount1


def _position_usd_value(
    *,
    amount0: int,
    amount1: int,
    token0: str,
    token1: str,
    token: str,
    weth: str,
    route_sqrt_price_x96: int,
    stable_sqrt_price_x96: int,
    stable_token0: str,
    price_source: StablePriceSource,
) -> Tuple[int, int]:
    if {token0, token1} != {token.lower(), weth.lower()}:
        raise CollectorUnknown("v3 position token pair does not match route")
    weth_amount = amount0 if token0 == weth.lower() else amount1
    token_amount = amount0 if token0 == token.lower() else amount1
    weth_amount += _ratio_value(
        token_amount,
        route_sqrt_price_x96,
        input_is_token0=(token0 == token.lower()),
    )
    usd_micros = _stable_micros_from_weth(
        weth_amount,
        stable_sqrt_price_x96,
        weth_is_token0=(stable_token0 == weth.lower()),
        stable_decimals=CANONICAL_USD_REFERENCE_STABLE_DECIMALS_4663,
    )
    return weth_amount, usd_micros


def _route_pool_value_at(
    client: PinnedRpcClient,
    archive: ArchiveRpc,
    *,
    token: str,
    pool: str,
    venue: str,
    weth: str,
    price_source: StablePriceSource,
    block_number: int,
) -> PoolValue:
    evidence: List[str] = []
    pool_token0, pool_token1, token_evidence = _pool_tokens_at(
        client, archive, pool=pool, block_number=block_number
    )
    evidence.extend(token_evidence)
    if {pool_token0, pool_token1} != {token.lower(), weth.lower()}:
        raise CollectorUnknown("route pool is not the exact token/WETH pair")

    if venue == "v2":
        reserves_raw, reserves_evidence = _call_at(
            client,
            archive,
            target=pool,
            data=GET_RESERVES_SELECTOR,
            block_number=block_number,
        )
        evidence.append(reserves_evidence)
        reserves = _words(reserves_raw, 3, "getReserves")
        reserve0, reserve1 = reserves[0], reserves[1]
        if reserve0 <= 0 or reserve1 <= 0 or reserve0 >= 1 << 112 or reserve1 >= 1 << 112:
            raise CollectorUnknown("v2 reserves are empty or outside uint112")
        token_raw = reserve0 if pool_token0 == token.lower() else reserve1
        weth_raw = reserve0 if pool_token0 == weth.lower() else reserve1
        # Constant-product reserves are already mutually priced; the
        # conservative two-sided value is exactly twice the WETH reserve.
        token_value_weth = weth_raw
    elif venue == "v3":
        token_raw, token_balance_evidence = _token_balance_at(
            client,
            archive,
            token=token,
            holder=pool,
            block_number=block_number,
        )
        weth_raw, weth_balance_evidence = _token_balance_at(
            client,
            archive,
            token=weth,
            holder=pool,
            block_number=block_number,
        )
        sqrt_price, slot_evidence = _sqrt_price_at(
            client, archive, pool=pool, block_number=block_number
        )
        evidence.extend(
            (token_balance_evidence, weth_balance_evidence, slot_evidence)
        )
        if token_raw <= 0 or weth_raw <= 0:
            raise CollectorUnknown("v3 route pool has an empty side")
        token_value_weth = _ratio_value(
            token_raw,
            sqrt_price,
            input_is_token0=(pool_token0 == token.lower()),
        )
    else:
        raise CollectorUnknown("unsupported route venue")
    conservative_weth = 2 * min(weth_raw, token_value_weth)
    if conservative_weth <= 0:
        raise CollectorUnknown("route pool conservative two-sided value is zero")

    stable0, stable1, stable_token_evidence = _pool_tokens_at(
        client,
        archive,
        pool=price_source.pool,
        block_number=block_number,
    )
    evidence.extend(stable_token_evidence)
    if {stable0, stable1} != {
        price_source.stable_token.lower(),
        price_source.weth.lower(),
    } or price_source.weth.lower() != weth.lower():
        raise CollectorUnknown("USD price source is not the exact stable/WETH pool")
    stable_sqrt, stable_slot_evidence = _sqrt_price_at(
        client,
        archive,
        pool=price_source.pool,
        block_number=block_number,
    )
    evidence.append(stable_slot_evidence)
    usd_micros = _stable_micros_from_weth(
        conservative_weth,
        stable_sqrt,
        weth_is_token0=(stable0 == weth.lower()),
        stable_decimals=CANONICAL_USD_REFERENCE_STABLE_DECIMALS_4663,
    )
    if usd_micros <= 0:
        raise CollectorUnknown("USD-valued pool liquidity rounded to zero")
    return PoolValue(
        usd_micros=usd_micros,
        weth_wei=conservative_weth,
        evidence_sha256=tuple(dict.fromkeys(evidence)),
    )


def _account_codehash(
    client: PinnedRpcClient,
    archive: ArchiveRpc,
    *,
    address: str,
    state_root: str,
) -> Tuple[str, str]:
    response = client.get_proof(address, [])
    digest = archive(response)
    try:
        account = verify_account_proof_or_absence(
            state_root=state_root,
            address=address,
            proof_result=response.result,
        )
    except ProofVerificationError as exc:
        raise CollectorUnknown(
            "LP owner lacks a valid stateRoot account proof: {}".format(exc)
        ) from exc
    return (EMPTY_CODE_HASH if account is None else account.code_hash), digest


def _validate_canonical_price_source(
    client: PinnedRpcClient,
    archive: ArchiveRpc,
    *,
    price_source: StablePriceSource,
    snapshot_block: int,
    state_root: str,
) -> Tuple[str, ...]:
    """Archive and contradiction-check the one allowed Chain-4663 USD source.

    Account proofs bind the four runtime code hashes to ``state_root``.  The
    view-call outputs are archived and checked for contradictions, but are not
    treated as state-root proofs.  Callers therefore may use this only as
    diagnostics and must remain UNKNOWN until those storage values are proven.
    """

    expected = (
        price_source.pool.lower() == CANONICAL_USD_REFERENCE_POOL_ADDRESS_4663
        and price_source.pool_codehash.lower()
        == CANONICAL_USD_REFERENCE_POOL_CODEHASH_4663
        and price_source.stable_token.lower()
        == CANONICAL_USD_REFERENCE_STABLE_ADDRESS_4663
        and price_source.stable_token_codehash.lower()
        == CANONICAL_USD_REFERENCE_STABLE_CODEHASH_4663
        and price_source.stable_implementation.lower()
        == CANONICAL_USD_REFERENCE_STABLE_IMPLEMENTATION_ADDRESS_4663
        and price_source.stable_implementation_codehash.lower()
        == CANONICAL_USD_REFERENCE_STABLE_IMPLEMENTATION_CODEHASH_4663
        and price_source.weth.lower() == CANONICAL_USD_REFERENCE_WETH_ADDRESS_4663
        and price_source.weth_codehash.lower()
        == CANONICAL_USD_REFERENCE_WETH_CODEHASH_4663
        and price_source.factory.lower()
        == CANONICAL_USD_REFERENCE_FACTORY_ADDRESS_4663
        and price_source.factory_codehash.lower()
        == CANONICAL_USD_REFERENCE_FACTORY_CODEHASH_4663
        and price_source.fee == CANONICAL_USD_REFERENCE_FEE_4663
        and price_source.minimum_stable_reserve_raw
        == MINIMUM_USD_REFERENCE_STABLE_RESERVE_RAW_4663
        and price_source.minimum_active_liquidity
        == MINIMUM_USD_REFERENCE_ACTIVE_LIQUIDITY_4663
    )
    if not expected:
        raise CollectorUnknown("canonical USD reference identity/policy mismatch")

    evidence: List[str] = []
    for label, address, expected_codehash in (
        ("pool", price_source.pool, price_source.pool_codehash),
        ("stable token", price_source.stable_token, price_source.stable_token_codehash),
        (
            "stable implementation",
            price_source.stable_implementation,
            price_source.stable_implementation_codehash,
        ),
        ("WETH", price_source.weth, price_source.weth_codehash),
        ("factory", price_source.factory, price_source.factory_codehash),
    ):
        observed_codehash, digest = _account_codehash(
            client, archive, address=address, state_root=state_root
        )
        evidence.append(digest)
        if observed_codehash.lower() != expected_codehash.lower():
            raise CollectorUnknown(
                "canonical USD reference {} codehash contradicts stateRoot".format(
                    label
                )
            )

    implementation_proof = client.get_proof(
        price_source.stable_token, [EIP1967_IMPLEMENTATION_SLOT]
    )
    implementation_evidence = archive(implementation_proof)
    evidence.append(implementation_evidence)
    try:
        implementation_slots = verify_storage_proofs(
            state_root=state_root,
            address=price_source.stable_token,
            proof_result=implementation_proof.result,
            expected_slots=[EIP1967_IMPLEMENTATION_SLOT],
        )
    except ProofVerificationError as exc:
        raise CollectorUnknown(
            "canonical USD reference implementation slot proof is invalid"
        ) from exc
    if (
        implementation_slots[EIP1967_IMPLEMENTATION_SLOT] & ((1 << 160) - 1)
        != int(price_source.stable_implementation, 16)
    ):
        raise CollectorUnknown(
            "canonical USD reference implementation contradicts stateRoot"
        )

    token0, token1, pair_evidence = _pool_tokens_at(
        client,
        archive,
        pool=price_source.pool,
        block_number=snapshot_block,
    )
    evidence.extend(pair_evidence)
    if {token0, token1} != {
        price_source.stable_token.lower(),
        price_source.weth.lower(),
    }:
        raise CollectorUnknown("canonical USD reference pool token pair mismatch")

    factory_raw, factory_evidence = _call_at(
        client,
        archive,
        target=price_source.pool,
        data=FACTORY_SELECTOR,
        block_number=snapshot_block,
    )
    fee_raw, fee_evidence = _call_at(
        client,
        archive,
        target=price_source.pool,
        data=FEE_SELECTOR,
        block_number=snapshot_block,
    )
    liquidity_raw, liquidity_evidence = _call_at(
        client,
        archive,
        target=price_source.pool,
        data=LIQUIDITY_SELECTOR,
        block_number=snapshot_block,
    )
    decimals_raw, decimals_evidence = _call_at(
        client,
        archive,
        target=price_source.stable_token,
        data=DECIMALS_SELECTOR,
        block_number=snapshot_block,
    )
    live_factory = _word_address(
        _words(factory_raw, 1, "USD reference factory")[0],
        "USD reference factory",
    )
    live_fee = _words(fee_raw, 1, "USD reference fee")[0]
    live_liquidity = _words(liquidity_raw, 1, "USD reference liquidity")[0]
    live_decimals = _words(decimals_raw, 1, "USD reference decimals")[0]
    evidence.extend(
        (factory_evidence, fee_evidence, liquidity_evidence, decimals_evidence)
    )
    if live_factory != price_source.factory.lower() or live_fee != price_source.fee:
        raise CollectorUnknown("canonical USD reference factory/fee mismatch")
    if live_decimals != CANONICAL_USD_REFERENCE_STABLE_DECIMALS_4663:
        raise CollectorUnknown("canonical USD reference decimals mismatch")
    if live_liquidity < price_source.minimum_active_liquidity:
        raise CollectorUnknown("canonical USD reference active liquidity is too shallow")

    get_pool_raw, get_pool_evidence = _call_at(
        client,
        archive,
        target=price_source.factory,
        data=(
            GET_POOL_SELECTOR
            + _address_argument(price_source.stable_token)
            + _address_argument(price_source.weth)
            + _uint_argument(price_source.fee)
        ),
        block_number=snapshot_block,
    )
    stable_reserve, reserve_evidence = _token_balance_at(
        client,
        archive,
        token=price_source.stable_token,
        holder=price_source.pool,
        block_number=snapshot_block,
    )
    evidence.extend((get_pool_evidence, reserve_evidence))
    if (
        _word_address(
            _words(get_pool_raw, 1, "USD reference factory.getPool")[0],
            "USD reference factory.getPool",
        )
        != price_source.pool.lower()
    ):
        raise CollectorUnknown("canonical USD reference factory.getPool mismatch")
    if stable_reserve < price_source.minimum_stable_reserve_raw:
        raise CollectorUnknown("canonical USD reference stable reserve is too shallow")
    return tuple(dict.fromkeys(evidence))


def _signed_bits(value: int, bits: int) -> int:
    masked = value & ((1 << bits) - 1)
    return masked - (1 << bits) if masked & (1 << (bits - 1)) else masked


def _parse_v3_observation(value: int) -> Tuple[int, int, int, bool]:
    return (
        value & ((1 << 32) - 1),
        _signed_bits(value >> 32, 56),
        (value >> 88) & ((1 << 160) - 1),
        bool((value >> 248) & 0xFF),
    )


def _prove_v3_oracle_coverage(
    client: PinnedRpcClient,
    archive: ArchiveRpc,
    *,
    pool: str,
    pool_codehash: str,
    snapshot_block: int,
    state_root: str,
    snapshot_timestamp: int,
    window_seconds: int,
) -> V3OracleCoverage:
    """State-root prove the oldest/newest v3 oracle observations at a snapshot."""

    if pool_codehash.lower() not in UNISWAP_V3_POOL_CODEHASHES_4663:
        raise CollectorUnknown("v3 oracle storage layout is not bound to a pinned codehash")
    if (
        snapshot_timestamp <= window_seconds
        or snapshot_timestamp >= 1 << 32
        or window_seconds <= 0
    ):
        raise CollectorUnknown("v3 oracle coverage timestamp domain is invalid")
    state_slots = [_storage_slot(0), _storage_slot(4)]
    state_proof = client.get_proof(pool, state_slots)
    state_evidence = archive(state_proof)
    try:
        state_values = verify_storage_proofs(
            state_root=state_root,
            address=pool,
            proof_result=state_proof.result,
            expected_slots=state_slots,
        )
        account = verify_account_proof(
            state_root=state_root,
            address=pool,
            proof_result=state_proof.result,
        )
    except ProofVerificationError as exc:
        raise CollectorUnknown("v3 oracle state proof is invalid") from exc
    if account.code_hash.lower() != pool_codehash.lower():
        raise CollectorUnknown("v3 oracle pool codehash contradicts stateRoot")
    slot0 = state_values[_storage_slot(0)]
    liquidity = state_values[_storage_slot(4)] & ((1 << 128) - 1)
    observation_index = (slot0 >> 184) & 0xFFFF
    observation_cardinality = (slot0 >> 200) & 0xFFFF
    if (
        liquidity <= 0
        or observation_cardinality <= 0
        or observation_index >= observation_cardinality
    ):
        raise CollectorUnknown("v3 oracle slot0/liquidity state is invalid")

    oldest_index = (observation_index + 1) % observation_cardinality
    observation_slots = list(
        dict.fromkeys(
            (
                _storage_slot(8 + oldest_index),
                _storage_slot(8 + observation_index),
                _storage_slot(8),
            )
        )
    )
    observation_proof = client.get_proof(pool, observation_slots)
    observation_evidence = archive(observation_proof)
    try:
        observations = verify_storage_proofs(
            state_root=state_root,
            address=pool,
            proof_result=observation_proof.result,
            expected_slots=observation_slots,
        )
    except ProofVerificationError as exc:
        raise CollectorUnknown("v3 oracle observation proof is invalid") from exc
    oldest = _parse_v3_observation(
        observations[_storage_slot(8 + oldest_index)]
    )
    if not oldest[3]:
        oldest = _parse_v3_observation(observations[_storage_slot(8)])
    latest = _parse_v3_observation(
        observations[_storage_slot(8 + observation_index)]
    )
    if (
        not oldest[3]
        or not latest[3]
        or oldest[0] > latest[0]
        or latest[0] > snapshot_timestamp
    ):
        raise CollectorUnknown("v3 oracle ring chronology is invalid")
    covered_seconds = snapshot_timestamp - oldest[0]
    return V3OracleCoverage(
        oldest_timestamp=oldest[0],
        latest_timestamp=latest[0],
        covered_seconds=covered_seconds,
        covers_window=oldest[0] <= snapshot_timestamp - window_seconds,
        evidence_sha256=(state_evidence, observation_evidence),
    )


def _storage_slot(number: int) -> str:
    return "0x" + number.to_bytes(32, "big").hex()


def _mapping_address_slot(key: str, slot: int) -> str:
    encoded = int(key, 16).to_bytes(32, "big") + slot.to_bytes(32, "big")
    return "0x" + keccak256(encoded).hex()


def _address_array(value: Any, label: str) -> Tuple[str, ...]:
    if not isinstance(value, str) or not value.startswith("0x"):
        raise CollectorUnknown("{} returned malformed ABI data".format(label))
    body = value[2:]
    if len(body) < 128 or len(body) % 64:
        raise CollectorUnknown("{} returned malformed dynamic array".format(label))
    try:
        words = [int(body[index : index + 64], 16) for index in range(0, len(body), 64)]
    except ValueError as exc:
        raise CollectorUnknown("{} returned malformed hex".format(label)) from exc
    if words[0] != 32 or len(words) != 2 + words[1]:
        raise CollectorUnknown("{} returned non-canonical dynamic array".format(label))
    addresses = tuple(_word_address(word, label) for word in words[2:])
    if not addresses or len(set(addresses)) != len(addresses) or ZERO_ADDRESS in addresses:
        raise CollectorUnknown("{} returned invalid owners".format(label))
    return addresses


def collect_safe_unlocked_profile(
    client: PinnedRpcClient,
    archive: ArchiveRpc,
    *,
    proxy: str,
    proxy_codehash: str,
    singleton: str,
    singleton_codehash: str,
    state_root: str,
    source_semantics_verified: bool,
    source_evidence_sha256: Sequence[str],
    singleton_runtime_evidence_sha256: Sequence[str] = (),
) -> UnlockedContractProfile:
    """Prove an exact Safe proxy is initialized and owner-movable."""

    if source_semantics_verified is not True or not source_evidence_sha256:
        raise CollectorUnknown("Safe source semantics are not independently verified")
    owners_raw = client.eth_call(
        {"to": proxy, "data": SAFE_GET_OWNERS_SELECTOR}
    )
    owners_evidence = archive(owners_raw)
    owners = _address_array(owners_raw.result, "Safe.getOwners")
    sentinel = "0x" + "00" * 19 + "01"
    mapping_keys = (sentinel,) + owners
    mapping_slots = [_mapping_address_slot(key, 2) for key in mapping_keys]
    slots = [_storage_slot(0), _storage_slot(3), _storage_slot(4)] + mapping_slots
    proxy_proof = client.get_proof(proxy, slots)
    proxy_proof_evidence = archive(proxy_proof)
    try:
        values = verify_storage_proofs(
            state_root=state_root,
            address=proxy,
            proof_result=proxy_proof.result,
            expected_slots=slots,
        )
        proxy_account = verify_account_proof(
            state_root=state_root,
            address=proxy,
            proof_result=proxy_proof.result,
        )
    except ProofVerificationError as exc:
        raise CollectorUnknown("Safe storage/account proof is invalid: {}".format(exc)) from exc
    if proxy_account.code_hash != proxy_codehash.lower():
        raise CollectorUnknown("Safe proxy runtime codehash contradicts stateRoot")
    if values[_storage_slot(0)] & ((1 << 160) - 1) != int(singleton, 16):
        raise CollectorUnknown("Safe singleton slot does not match source binding")
    if values[_storage_slot(0)] >> 160:
        raise CollectorUnknown("Safe singleton slot has non-address high bits")
    if values[_storage_slot(3)] != len(owners):
        raise CollectorUnknown("Safe ownerCount contradicts stateRoot owner chain")
    threshold = values[_storage_slot(4)]
    if threshold <= 0 or threshold > len(owners):
        raise CollectorUnknown("Safe threshold is not live/attainable")
    expected_chain = owners + (sentinel,)
    for slot, expected in zip(mapping_slots, expected_chain):
        if values[slot] != int(expected, 16):
            raise CollectorUnknown("Safe owner linked list contradicts stateRoot")
    singleton_evidence = tuple(
        str(item).lower() for item in singleton_runtime_evidence_sha256
    )
    if singleton_evidence:
        if (
            len(singleton_evidence) != 2
            or len(set(singleton_evidence)) != 2
            or any(
                len(item) != 64
                or any(character not in "0123456789abcdef" for character in item)
                for item in singleton_evidence
            )
        ):
            raise CollectorUnknown(
                "Safe singleton runtime evidence is malformed"
            )
    else:
        singleton_proof = client.get_proof(singleton, [])
        singleton_digest = archive(singleton_proof)
        try:
            singleton_account = verify_account_proof(
                state_root=state_root,
                address=singleton,
                proof_result=singleton_proof.result,
            )
        except ProofVerificationError as exc:
            raise CollectorUnknown("Safe singleton account proof is invalid: {}".format(exc)) from exc
        if singleton_account.code_hash != singleton_codehash.lower():
            raise CollectorUnknown("Safe singleton runtime codehash contradicts stateRoot")
        singleton_evidence = (singleton_digest,)
    return UnlockedContractProfile(
        address=proxy.lower(),
        codehash=proxy_codehash.lower(),
        semantic_evidence_sha256=tuple(
            dict.fromkeys(
                tuple(str(item).lower() for item in source_evidence_sha256)
                + (owners_evidence, proxy_proof_evidence)
                + singleton_evidence
            )
        ),
    )


def collect_v2_lp_inventory(
    client: PinnedRpcClient,
    archive: ArchiveRpc,
    *,
    pool: str,
    snapshot_block: int,
    state_root: str,
    log_chunk_size: int = 50_000,
) -> V2LpInventory:
    """Enumerate the LP ledger and stateRoot-classify every live owner."""

    ledger = collect_transfer_ledger(
        client,
        archive,
        token=pool,
        snapshot_block=snapshot_block,
        chunk_size=log_chunk_size,
        preserve_zero_address_mints=True,
    )
    accounts: Dict[str, Tuple[str, str]] = {}
    for owner, balance in sorted(ledger.balances.items()):
        if balance <= 0 or owner in BURN_ADDRESSES:
            continue
        accounts[owner] = _account_codehash(
            client,
            archive,
            address=owner,
            state_root=state_root,
        )
    return V2LpInventory(ledger=ledger, owner_accounts=accounts)


def collect_v2_lp_lock_gate(
    client: PinnedRpcClient,
    archive: ArchiveRpc,
    *,
    token: str,
    pool: str,
    weth: str,
    price_source: StablePriceSource,
    snapshot_block: int,
    state_root: str,
    minimum_locked_usd_micros: int,
    trusted_locker_codehashes: Sequence[str] = (),
    permanent_locker_evidence: Optional[Mapping[str, Sequence[str]]] = None,
    unlocked_contracts: Sequence[UnlockedContractProfile] = (),
    inventory: Optional[V2LpInventory] = None,
    log_chunk_size: int = 50_000,
) -> GateResult:
    """Fail closed until every LP custody and valuation value has a state proof."""

    reference_evidence = _validate_canonical_price_source(
        client,
        archive,
        price_source=price_source,
        snapshot_block=snapshot_block,
        state_root=state_root,
    )
    return GateResult(
        "lp_lock",
        GateStatus.UNKNOWN,
        (
            "LP custody/valuation is UNKNOWN: balanceOf, totalSupply and pool "
            "reserve view calls are archived but not stateRoot-proven; canonical "
            "USD reference diagnostics cannot promote this gate"
        ),
        reference_evidence,
        EvidenceOrigin.SCANNER_COLLECTOR,
    )



def collect_v3_lp_lock_gate(
    client: PinnedRpcClient,
    archive: ArchiveRpc,
    *,
    token: str,
    pool: str,
    fee: int,
    weth: str,
    factory: str,
    position_manager: str,
    price_source: StablePriceSource,
    snapshot_block: int,
    state_root: str,
    minimum_locked_usd_micros: int,
    positions: Sequence[V3PositionProfile],
    trusted_locker_codehashes: Sequence[str],
    complete: bool = False,
) -> GateResult:
    """Fail closed until NFT custody, position state and valuation are proven."""

    reference_evidence = _validate_canonical_price_source(
        client,
        archive,
        price_source=price_source,
        snapshot_block=snapshot_block,
        state_root=state_root,
    )
    return GateResult(
        "lp_lock",
        GateStatus.UNKNOWN,
        (
            "LP custody/valuation is UNKNOWN: ownerOf, positions, balanceOf and "
            "slot0 view calls are archived but not stateRoot-proven; canonical "
            "USD reference diagnostics cannot promote this gate"
        ),
        reference_evidence,
        EvidenceOrigin.SCANNER_COLLECTOR,
    )



def _log_address(topic: Any, label: str) -> str:
    if (
        not isinstance(topic, str)
        or not topic.startswith("0x")
        or len(topic) != 66
        or any(character != "0" for character in topic[2:26])
    ):
        raise CollectorUnknown("{} topic is not a canonical address".format(label))
    try:
        int(topic[26:], 16)
    except ValueError as exc:
        raise CollectorUnknown("{} topic is malformed hex".format(label)) from exc
    return "0x" + topic[-40:].lower()


def _strict_log_identity(
    log: Any,
    *,
    expected_address: str,
    expected_topic: str,
    from_block: int,
    to_block: int,
) -> Tuple[int, int, int, str, str]:
    if not isinstance(log, Mapping):
        raise CollectorUnknown("log entry is not an object")
    if str(log.get("address") or "").lower() != expected_address:
        raise CollectorUnknown("log address does not match requested contract")
    topics = log.get("topics")
    if not isinstance(topics, list) or not topics or str(topics[0]).lower() != expected_topic:
        raise CollectorUnknown("log topic does not match requested event")
    if log.get("removed") is True:
        raise CollectorUnknown("removed log is not canonical evidence")
    try:
        block = int(log.get("blockNumber"), 16)
        transaction_index = int(log.get("transactionIndex"), 16)
        log_index = int(log.get("logIndex"), 16)
    except (TypeError, ValueError) as exc:
        raise CollectorUnknown("log position is malformed") from exc
    transaction_hash = str(log.get("transactionHash") or "").lower()
    block_hash = str(log.get("blockHash") or "").lower()
    if (
        block < from_block
        or block > to_block
        or len(transaction_hash) != 66
        or len(block_hash) != 66
    ):
        raise CollectorUnknown("log position escapes requested block range")
    try:
        int(transaction_hash[2:], 16)
        int(block_hash[2:], 16)
    except ValueError as exc:
        raise CollectorUnknown("log hash is malformed") from exc
    return block, transaction_index, log_index, transaction_hash, block_hash


def _collect_logs(
    client: PinnedRpcClient,
    archive: ArchiveRpc,
    *,
    address: str,
    topic: str,
    from_block: int,
    to_block: int,
    chunk_size: int,
    filter_topics: Optional[List[Any]] = None,
) -> Tuple[List[Mapping[str, Any]], Tuple[str, ...]]:
    if from_block < 1 or to_block < from_block or chunk_size <= 0:
        raise CollectorUnknown("log coverage range is invalid")
    records: List[Mapping[str, Any]] = []
    evidence: List[str] = []
    seen = set()
    previous_position: Optional[Tuple[int, int, int]] = None
    ranges: List[Tuple[int, int]] = []
    cursor = from_block
    while cursor <= to_block:
        end = min(to_block, cursor + chunk_size - 1)
        ranges.append((cursor, end))
        cursor = end + 1
    while ranges:
        cursor, end = ranges.pop(0)
        try:
            response = client.get_logs(
                address=address,
                from_block=cursor,
                to_block=end,
                topics=list(filter_topics) if filter_topics is not None else [topic],
            )
        except RpcProtocolError as exc:
            # Providers commonly reject an otherwise valid range before
            # returning a capped result.  Deterministically bisect it; a
            # single-block failure remains unknowable and fails closed.
            if cursor == end:
                raise CollectorUnknown(
                    "single-block eth_getLogs request failed: {}".format(exc)
                ) from exc
            middle = (cursor + end) // 2
            ranges[0:0] = [(cursor, middle), (middle + 1, end)]
            continue
        evidence.append(archive(response))
        if not isinstance(response.result, list):
            raise CollectorUnknown("eth_getLogs result is not an array")
        # 10k is the documented/common provider cap.  Split and retry a capped
        # range instead of discarding otherwise recoverable evidence.  A single
        # block that itself reaches the cap remains unknowable without a receipt
        # trie/indexer proof and therefore fails closed.
        if len(response.result) >= 10_000:
            if cursor == end:
                raise CollectorUnknown(
                    "single-block eth_getLogs response may be provider-truncated"
                )
            middle = (cursor + end) // 2
            ranges[0:0] = [(cursor, middle), (middle + 1, end)]
            continue
        for raw_log in response.result:
            identity = _strict_log_identity(
                raw_log,
                expected_address=address.lower(),
                expected_topic=topic.lower(),
                from_block=cursor,
                to_block=end,
            )
            unique = (identity[3], identity[2])
            position = identity[:3]
            if unique in seen or (
                previous_position is not None and position <= previous_position
            ):
                raise CollectorUnknown("logs are duplicated or not strictly ordered")
            seen.add(unique)
            previous_position = position
            records.append(raw_log)
    return records, tuple(evidence)


def collect_transfer_ledger(
    client: PinnedRpcClient,
    archive: ArchiveRpc,
    *,
    token: str,
    snapshot_block: int,
    chunk_size: int = 50_000,
    preserve_zero_address_mints: bool = False,
) -> TransferLedger:
    supply_call = client.eth_call({"to": token, "data": TOTAL_SUPPLY_SELECTOR})
    evidence: List[str] = [archive(supply_call)]
    total_supply = _word_uint(supply_call.result, "totalSupply")
    if total_supply <= 0:
        raise CollectorUnknown("token totalSupply is not positive")
    logs, log_evidence = _collect_logs(
        client,
        archive,
        address=token,
        topic=TRANSFER_TOPIC,
        from_block=1,
        to_block=snapshot_block,
        chunk_size=chunk_size,
    )
    evidence.extend(log_evidence)
    if not logs:
        raise CollectorUnknown("token has no Transfer history")
    balances: Dict[str, int] = {}
    first_block = snapshot_block
    for log in logs:
        topics = log.get("topics")
        if not isinstance(topics, list) or len(topics) != 3:
            raise CollectorUnknown("Transfer log must contain exactly three topics")
        sender = _log_address(topics[1], "Transfer.from")
        receiver = _log_address(topics[2], "Transfer.to")
        value = _word_uint(log.get("data"), "Transfer.value")
        block = int(str(log.get("blockNumber")), 16)
        first_block = min(first_block, block)
        if (
            preserve_zero_address_mints
            and sender == ZERO_ADDRESS
            and receiver == ZERO_ADDRESS
        ):
            # Uniswap v2 permanently locks MINIMUM_LIQUIDITY by minting to the
            # zero address, producing a zero->zero Transfer while increasing
            # totalSupply.  Keep that balance only for LP-token enumeration.
            balances[ZERO_ADDRESS] = balances.get(ZERO_ADDRESS, 0) + value
            continue
        if sender != ZERO_ADDRESS:
            available = balances.get(sender, 0)
            if value > available:
                raise CollectorUnknown("Transfer history underflows holder balance")
            balances[sender] = available - value
        if receiver != ZERO_ADDRESS:
            balances[receiver] = balances.get(receiver, 0) + value
    balances = {address: value for address, value in balances.items() if value > 0}
    if sum(balances.values()) != total_supply:
        raise CollectorUnknown(
            "complete Transfer ledger does not reconcile on-chain totalSupply"
        )
    return TransferLedger(
        total_supply=total_supply,
        balances=balances,
        first_transfer_block=first_block,
        evidence_sha256=tuple(dict.fromkeys(evidence)),
    )


def collect_holder_gate(
    *,
    ledger: TransferLedger,
    max_share_bps: int,
    proven_pool: str,
    pool_codehash: str,
    pool_classification_evidence_sha256: str,
) -> GateResult:
    holders: List[Dict[str, Any]] = []
    for address, balance in sorted(ledger.balances.items()):
        if address == proven_pool.lower():
            holders.append(
                {
                    "address": address,
                    "balance": balance,
                    "isContract": True,
                    "classification": "pool",
                    "classificationVerified": True,
                    "codehash": pool_codehash,
                    "classificationEvidenceSha256": pool_classification_evidence_sha256,
                }
            )
        else:
            holders.append(
                {
                    "address": address,
                    "balance": balance,
                    "conservativelyIncluded": True,
                }
            )
    evaluated = evaluate_holder_concentration(
        ledger.total_supply,
        holders,
        max_share_bps,
        complete=True,
    )
    return GateResult(
        "holder_concentration",
        evaluated.status,
        evaluated.detail,
        tuple(
            dict.fromkeys(
                ledger.evidence_sha256
                + (pool_classification_evidence_sha256,)
            )
        ),
        EvidenceOrigin.SCANNER_RPC,
    )


def _block_timestamp(
    client: PinnedRpcClient,
    archive: ArchiveRpc,
    block_number: int,
    cache: Optional[Dict[int, Tuple[int, str]]] = None,
) -> Tuple[int, str]:
    if cache is not None and block_number in cache:
        return cache[block_number]
    response = client.get_block(block_number)
    digest = archive(response)
    result = response.result
    if not isinstance(result, Mapping) or result.get("number") != hex(block_number):
        raise CollectorUnknown("block lookup returned wrong block")
    try:
        timestamp = int(result.get("timestamp"), 16)
    except (TypeError, ValueError) as exc:
        raise CollectorUnknown("block timestamp is malformed") from exc
    if timestamp <= 0:
        raise CollectorUnknown("block timestamp is not positive")
    result_value = (timestamp, digest)
    if cache is not None:
        cache[block_number] = result_value
    return result_value


def _first_block_at_or_after(
    client: PinnedRpcClient,
    archive: ArchiveRpc,
    *,
    target_timestamp: int,
    snapshot_block: int,
    snapshot_timestamp: int,
    cache: Optional[Dict[int, Tuple[int, str]]] = None,
) -> Tuple[int, Tuple[str, ...]]:
    if target_timestamp > snapshot_timestamp:
        raise CollectorUnknown("time boundary is after snapshot")
    low = 1
    high = snapshot_block
    evidence: List[str] = []
    while low < high:
        middle = (low + high) // 2
        timestamp, digest = _block_timestamp(client, archive, middle, cache)
        evidence.append(digest)
        if timestamp < target_timestamp:
            low = middle + 1
        else:
            high = middle
    timestamp, digest = _block_timestamp(client, archive, low, cache)
    evidence.append(digest)
    if timestamp < target_timestamp:
        raise CollectorUnknown("chain history does not reach time boundary")
    if low > 1:
        previous_timestamp, previous_digest = _block_timestamp(
            client, archive, low - 1, cache
        )
        evidence.append(previous_digest)
        if previous_timestamp >= target_timestamp:
            raise CollectorUnknown("binary time boundary is not minimal")
    return low, tuple(dict.fromkeys(evidence))


def collect_pool_age_gate(
    client: PinnedRpcClient,
    archive: ArchiveRpc,
    *,
    token: str,
    pool: str,
    factory: str,
    venue: str,
    fee: int,
    weth: str,
    snapshot_block: int,
    snapshot_timestamp: int,
    minimum_age_seconds: int,
) -> GateResult:
    token0, token1 = sorted((token.lower(), weth.lower()))
    token0_topic = "0x" + "00" * 12 + token0[2:]
    token1_topic = "0x" + "00" * 12 + token1[2:]
    if venue == "v3":
        topic = V3_POOL_CREATED_TOPIC
        filters = [
            topic,
            token0_topic,
            token1_topic,
            "0x" + fee.to_bytes(32, "big").hex(),
        ]
    elif venue == "v2" and fee == 0:
        topic = V2_PAIR_CREATED_TOPIC
        filters = [topic, token0_topic, token1_topic]
    else:
        raise CollectorUnknown("pool-age venue/fee is unsupported")
    logs, log_evidence = _collect_logs(
        client,
        archive,
        address=factory,
        topic=topic,
        from_block=1,
        to_block=snapshot_block,
        chunk_size=snapshot_block,
        filter_topics=filters,
    )
    if len(logs) != 1:
        raise CollectorUnknown(
            "exact factory creation event is missing or duplicated"
        )
    creation_log = logs[0]
    topics = creation_log.get("topics")
    if not isinstance(topics, list) or topics != filters:
        raise CollectorUnknown("factory creation event indexed fields are not exact")
    if venue == "v3":
        data_words = _words(creation_log.get("data"), 2, "PoolCreated.data")
        _signed_word(data_words[0], 24, "PoolCreated.tickSpacing")
        created_pool = _word_address(data_words[1], "PoolCreated.pool")
    else:
        data_words = _words(creation_log.get("data"), 2, "PairCreated.data")
        created_pool = _word_address(data_words[0], "PairCreated.pair")
        if data_words[1] <= 0:
            raise CollectorUnknown("PairCreated pair count is not positive")
    if created_pool != pool.lower():
        raise CollectorUnknown("factory creation event pool does not match route")
    creation_block = int(str(creation_log.get("blockNumber")), 16)
    block_response = client.get_block(creation_block)
    block_evidence = archive(block_response)
    block = block_response.result
    if not isinstance(block, Mapping):
        raise CollectorUnknown("creation block header is malformed")
    if block.get("number") != hex(creation_block):
        raise CollectorUnknown("creation block header number is wrong")
    try:
        reconstructed_header_hash = block_header_hash(block)
    except ReceiptTrieError as exc:
        raise CollectorUnknown(
            "creation block header cannot be reconstructed: {}".format(exc)
        ) from exc
    if reconstructed_header_hash != str(block.get("hash") or "").lower():
        raise CollectorUnknown("creation block header hash is invalid")
    receipts_response = client.get_block_receipts(creation_block)
    receipts_evidence = archive(receipts_response)
    receipts = receipts_response.result
    if not isinstance(receipts, list):
        raise CollectorUnknown("creation block receipts are not an array")
    try:
        reconstructed_root = receipts_root(receipts)
    except ReceiptTrieError as exc:
        raise CollectorUnknown(
            "creation receipt trie cannot be reconstructed: {}".format(exc)
        ) from exc
    if reconstructed_root != str(block.get("receiptsRoot") or "").lower():
        raise CollectorUnknown("creation receiptsRoot does not match block header")
    block_hash = str(block.get("hash") or "").lower()
    if block_hash != str(creation_log.get("blockHash") or "").lower():
        raise CollectorUnknown("creation log blockHash contradicts block header")
    matches: List[Tuple[Mapping[str, Any], int, int]] = []
    global_log_index = 0
    for receipt_index, receipt in enumerate(receipts):
        if not isinstance(receipt, Mapping):
            raise CollectorUnknown("creation block receipt is malformed")
        if (
            receipt.get("blockNumber") != hex(creation_block)
            or str(receipt.get("blockHash") or "").lower() != block_hash
        ):
            raise CollectorUnknown("receipt is not bound to the creation block")
        receipt_logs = receipt.get("logs")
        if not isinstance(receipt_logs, list):
            raise CollectorUnknown("receipt logs are malformed")
        if receipt.get("transactionIndex") != hex(receipt_index):
            raise CollectorUnknown("receipt transactionIndex is not canonical")
        for receipt_log_index, receipt_log in enumerate(receipt_logs):
            if not isinstance(receipt_log, Mapping):
                raise CollectorUnknown("receipt log is malformed")
            if (
                str(receipt_log.get("address") or "").lower()
                == factory.lower()
                and [str(item).lower() for item in receipt_log.get("topics") or []]
                == [str(item).lower() for item in filters]
                and str(receipt_log.get("data") or "").lower()
                == str(creation_log.get("data") or "").lower()
            ):
                matches.append(
                    (receipt_log, receipt_index, global_log_index)
                )
            global_log_index += 1
    if len(matches) != 1:
        raise CollectorUnknown("factory event is not unique in the receipt trie")
    matched, derived_transaction_index, derived_log_index = matches[0]
    if (
        creation_log.get("transactionIndex") != hex(derived_transaction_index)
        or creation_log.get("logIndex") != hex(derived_log_index)
    ):
        raise CollectorUnknown("factory event metadata contradicts receipt position")
    for field in (
        "address",
        "topics",
        "data",
        "blockNumber",
        "transactionHash",
        "transactionIndex",
        "blockHash",
        "logIndex",
    ):
        observed = matched.get(field)
        expected = creation_log.get(field)
        if isinstance(observed, str) and isinstance(expected, str):
            if observed.lower() != expected.lower():
                raise CollectorUnknown("receipt-trie factory event field mismatch")
        elif observed != expected:
            raise CollectorUnknown("receipt-trie factory event field mismatch")
    try:
        timestamp = int(str(block.get("timestamp")), 16)
    except (TypeError, ValueError) as exc:
        raise CollectorUnknown("creation block timestamp is malformed") from exc
    evaluated = evaluate_age(
        created_at_timestamp=timestamp,
        snapshot_timestamp=snapshot_timestamp,
        expected_snapshot_timestamp=snapshot_timestamp,
        minimum_age_seconds=minimum_age_seconds,
        source_verified=True,
    )
    detail = "receipt-trie-authenticated factory creation is block {}; {}".format(
        creation_block, evaluated.detail
    )
    return GateResult(
        "age",
        evaluated.status,
        detail,
        tuple(
            dict.fromkeys(
                log_evidence + (block_evidence, receipts_evidence)
            )
        ),
        EvidenceOrigin.SCANNER_RPC,
    )


# Backwards import compatibility; callers must use the route-bound signature.
collect_age_gate = collect_pool_age_gate


def collect_twal_measurement(
    client: PinnedRpcClient,
    archive: ArchiveRpc,
    *,
    token: str,
    pool: str,
    pool_codehash: str,
    venue: str,
    weth: str,
    price_source: StablePriceSource,
    snapshot_block: int,
    state_root: str,
    snapshot_timestamp: int,
    minimum_twal_usd_micros: int,
    minimum_observation_seconds: int,
    maximum_sample_gap_seconds: int,
) -> TwalMeasurement:
    """Return UNKNOWN until a proof-complete 24h event/state replay exists."""

    evidence = list(
        _validate_canonical_price_source(
            client,
            archive,
            price_source=price_source,
            snapshot_block=snapshot_block,
            state_root=state_root,
        )
    )
    detail = (
        "24h TWAL is UNKNOWN: v2 has no stateRoot-proven, event-complete "
        "cumulative-liquidity replay"
    )
    if venue == "v3":
        route_coverage = _prove_v3_oracle_coverage(
            client,
            archive,
            pool=pool,
            pool_codehash=pool_codehash,
            snapshot_block=snapshot_block,
            state_root=state_root,
            snapshot_timestamp=snapshot_timestamp,
            window_seconds=minimum_observation_seconds,
        )
        usd_coverage = _prove_v3_oracle_coverage(
            client,
            archive,
            pool=price_source.pool,
            pool_codehash=price_source.pool_codehash,
            snapshot_block=snapshot_block,
            state_root=state_root,
            snapshot_timestamp=snapshot_timestamp,
            window_seconds=minimum_observation_seconds,
        )
        evidence.extend(route_coverage.evidence_sha256)
        evidence.extend(usd_coverage.evidence_sha256)
        if not route_coverage.covers_window or not usd_coverage.covers_window:
            detail = (
                "24h TWAL is UNKNOWN: stateRoot-proven Uniswap-v3 oracle history "
                "covers only {}s for the route and {}s for the canonical USD "
                "reference ({}s required)"
            ).format(
                route_coverage.covered_seconds,
                usd_coverage.covered_seconds,
                minimum_observation_seconds,
            )
        else:
            detail = (
                "24h TWAL is UNKNOWN: oracle coverage is stateRoot-proven, but the "
                "tickCumulative/secondsPerLiquidity interpolation and USD conversion "
                "are not yet implemented as a receipt-replayed proof"
            )
    elif venue != "v2":
        raise CollectorUnknown("TWAL route venue is unsupported")
    return TwalMeasurement(
        gate=GateResult(
            "minimum_twal",
            GateStatus.UNKNOWN,
            detail,
            tuple(dict.fromkeys(evidence)),
            EvidenceOrigin.SCANNER_RPC,
        ),
        twal24h_wei=None,
        twal24h_usd_micros=None,
        observation_seconds=0,
        sample_count=0,
    )



def collect_twal_gate(*args: Any, **kwargs: Any) -> GateResult:
    return collect_twal_measurement(*args, **kwargs).gate


def collect_trading_continuity_gate(
    client: PinnedRpcClient,
    archive: ArchiveRpc,
    *,
    pool: str,
    venue: str,
    snapshot_block: int,
    snapshot_timestamp: int,
    minimum_days: int,
    chunk_size: int = 50_000,
) -> GateResult:
    if venue not in ("v2", "v3"):
        return GateResult(
            "trading_continuity",
            GateStatus.UNKNOWN,
            "route venue is unsupported",
        )
    snapshot_dt = datetime.fromtimestamp(snapshot_timestamp, timezone.utc)
    snapshot_date = snapshot_dt.date()
    first_date = snapshot_date - timedelta(days=minimum_days - 1)
    days: List[Dict[str, Any]] = []
    evidence: List[str] = []
    topic = V2_SWAP_TOPIC if venue == "v2" else V3_SWAP_TOPIC
    for offset in range(minimum_days):
        day = first_date + timedelta(days=offset)
        start_timestamp = int(
            datetime(day.year, day.month, day.day, tzinfo=timezone.utc).timestamp()
        )
        start_block, boundary_evidence = _first_block_at_or_after(
            client,
            archive,
            target_timestamp=start_timestamp,
            snapshot_block=snapshot_block,
            snapshot_timestamp=snapshot_timestamp,
        )
        evidence.extend(boundary_evidence)
        if day == snapshot_date:
            end_block = snapshot_block
        else:
            next_day = day + timedelta(days=1)
            next_timestamp = int(
                datetime(
                    next_day.year,
                    next_day.month,
                    next_day.day,
                    tzinfo=timezone.utc,
                ).timestamp()
            )
            next_block, next_evidence = _first_block_at_or_after(
                client,
                archive,
                target_timestamp=next_timestamp,
                snapshot_block=snapshot_block,
                snapshot_timestamp=snapshot_timestamp,
            )
            evidence.extend(next_evidence)
            end_block = next_block - 1
        if end_block < start_block:
            return GateResult(
                "trading_continuity",
                GateStatus.FAIL,
                "UTC day {} contains no chain block".format(day.isoformat()),
                tuple(dict.fromkeys(evidence)),
                EvidenceOrigin.SCANNER_RPC,
            )
        logs, day_evidence = _collect_logs(
            client,
            archive,
            address=pool,
            topic=topic,
            from_block=start_block,
            to_block=end_block,
            chunk_size=chunk_size,
        )
        evidence.extend(day_evidence)
        days.append({"date": day.isoformat(), "tradeCount": len(logs)})
    evaluated = evaluate_trading_continuity(
        days,
        minimum_days=minimum_days,
        snapshot_date=snapshot_date.isoformat(),
        complete=True,
    )
    return GateResult(
        "trading_continuity",
        evaluated.status,
        evaluated.detail,
        tuple(dict.fromkeys(evidence)),
        EvidenceOrigin.SCANNER_RPC,
    )


def collect_admin_code_freeze_gate(
    client: PinnedRpcClient,
    archive: ArchiveRpc,
    *,
    token: str,
    state_root: str,
    owner_profile: Optional[OwnerAuthorityProfile] = None,
    alternate_authorities: Sequence[AlternateAuthorityProfile] = (),
    source_evidence_sha256: Sequence[str] = (),
    route_replay_gate: Optional[GateResult] = None,
    runtime_semantics_verified: bool = False,
) -> GateResult:
    """Detect standard proxy authority from a stateRoot-bound storage proof.

    Empty proxy slots are only a necessary condition.  PASS additionally needs
    an independently rebuilt foreign-token source and exhaustive authority-path
    analysis, so this collector intentionally returns UNKNOWN after proving the
    three standard slots empty.
    """

    slots = [
        EIP1967_IMPLEMENTATION_SLOT,
        EIP1967_ADMIN_SLOT,
        EIP1967_BEACON_SLOT,
    ]
    if owner_profile is not None:
        slots.append(owner_profile.owner_slot)
    slots.extend(profile.slot for profile in alternate_authorities)
    slots = list(dict.fromkeys(slots))
    response = client.get_proof(token, slots)
    digest = archive(response)
    try:
        values = verify_storage_proofs(
            state_root=state_root,
            address=token,
            proof_result=response.result,
            expected_slots=slots,
        )
    except ProofVerificationError as exc:
        raise CollectorUnknown(
            "standard proxy slots lack a valid stateRoot proof: {}".format(exc)
        ) from exc
    if any(values[slot] for slot in (
        EIP1967_IMPLEMENTATION_SLOT,
        EIP1967_ADMIN_SLOT,
        EIP1967_BEACON_SLOT,
    )):
        return GateResult(
            "admin_code_freeze",
            GateStatus.FAIL,
            "standard ERC-1967 implementation/admin/beacon authority is live",
            (digest,),
            EvidenceOrigin.SCANNER_RPC,
        )
    evidence = tuple(
        dict.fromkeys(
            (digest,)
            + tuple(str(value).lower() for value in source_evidence_sha256)
            + (
                tuple(route_replay_gate.evidence_sha256)
                if route_replay_gate is not None
                else ()
            )
        )
    )
    for profile in alternate_authorities:
        packed = values[profile.slot]
        address_value = (packed >> (profile.offset * 8)) & ((1 << 160) - 1)
        if address_value:
            return GateResult(
                "admin_code_freeze",
                GateStatus.FAIL,
                "rebuilt source proves live alternate authority {} can call {}".format(
                    profile.role, ", ".join(profile.mutators)
                ),
                evidence,
                EvidenceOrigin.SCANNER_COLLECTOR,
            )
    if owner_profile is not None:
        packed_owner = values[owner_profile.owner_slot]
        owner_value = (packed_owner >> (owner_profile.owner_offset * 8)) & (
            (1 << 160) - 1
        )
        if owner_value:
            return GateResult(
                "admin_code_freeze",
                GateStatus.FAIL,
                "rebuilt source proves live owner authority can call {}".format(
                    ", ".join(owner_profile.guarded_mutators)
                ),
                evidence,
                EvidenceOrigin.SCANNER_COLLECTOR,
            )
        if (
            source_evidence_sha256
            and route_replay_gate is not None
            and route_replay_gate.status is GateStatus.PASS
            and route_replay_gate.origin is EvidenceOrigin.SCANNER_COLLECTOR
        ):
            return GateResult(
                "admin_code_freeze",
                GateStatus.PASS,
                "independently rebuilt token source binds every nonstandard mutator to the now-zero owner slot; standard proxy slots and alternate recognized authority slots are stateRoot-proven empty; same-run route replay passes",
                evidence,
                EvidenceOrigin.SCANNER_COLLECTOR,
            )
        if source_evidence_sha256:
            return GateResult(
                "admin_code_freeze",
                GateStatus.UNKNOWN,
                "independently rebuilt source and stateRoot proofs bind every nonstandard mutator to the now-zero owner and prove standard proxy/recognized alternate authority slots empty; clean same-run route replay is still missing",
                evidence,
                EvidenceOrigin.SCANNER_COLLECTOR,
            )
    if runtime_semantics_verified:
        if not source_evidence_sha256:
            raise CollectorUnknown(
                "runtime semantics are not bound to content-addressed evidence"
            )
        if (
            route_replay_gate is not None
            and route_replay_gate.status is GateStatus.PASS
            and route_replay_gate.origin is EvidenceOrigin.SCANNER_COLLECTOR
        ):
            return GateResult(
                "admin_code_freeze",
                GateStatus.PASS,
                "fail-closed runtime analysis proves only ERC20 storage writers, no proxy/create/delegate/selfdestruct path and only fixed read-only external calls; standard proxy slots are stateRoot-proven empty; same-run route replay passes",
                evidence,
                EvidenceOrigin.SCANNER_COLLECTOR,
            )
        return GateResult(
            "admin_code_freeze",
            GateStatus.UNKNOWN,
            "fail-closed runtime analysis proves a frozen authority surface and standard proxy slots are stateRoot-proven empty; clean same-run route replay is still missing",
            evidence,
            EvidenceOrigin.SCANNER_COLLECTOR,
        )
    return GateResult(
        "admin_code_freeze",
        GateStatus.UNKNOWN,
        "stateRoot-bound standard proxy slots are empty, but arbitrary mint/pause/blacklist authority still requires an independently rebuilt foreign-token source and exhaustive live authority-slot proof",
        evidence or (digest,),
        (
            EvidenceOrigin.SCANNER_COLLECTOR
            if source_evidence_sha256
            else EvidenceOrigin.SCANNER_RPC
        ),
    )


def unknown_collector_gate(name: str, detail: str) -> GateResult:
    return GateResult(name, GateStatus.UNKNOWN, detail)
