"""Fail-closed Phase-0 capacity and operational-reserve receipts.

The predeploy trust boundary emits only a non-launchable operational budget
proof from the exact Task-10 plan and raw rehearsal/Orbit RPC archives. The
postdeploy trust boundary separately requires a finalized live Task-10 graph,
Task-12 admission, a fresh persistent-fork capacity run, and Solidity plus
Node/viem EIP-712 digest agreement.

There is deliberately no public input for an authored fork result, PASS bit,
fee amount, capacity, gas estimate, supply split, digest, or private key.
"""

from __future__ import annotations

from dataclasses import dataclass
import argparse
import hashlib
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

from .rpc import keccak256
from scripts.hermetic_env import closed_environment


WEI = 10**18
GENESIS_SUPPLY = 1_000_000_000 * WEI
DEAD_START_SHARES = 1_000_000
SYMBOLS = ("CASHCAT", "DIH", "ARROW", "MARIAN", "4663")
ZERO_HASH = "0x" + "00" * 32
ZERO_ADDRESS = "0x" + "00" * 20
QUOTE_SIZES_WEI = (10**16, 25 * 10**15, 5 * 10**16)
MIN_LAUNCH_ORDER_WEI = 5 * 10**16
LIFECYCLE_REHEARSAL_CHAIN_ID = 4_663
PREDEPLOY_REQUEST_TYPE = "metf.phase0.predeploy-operational-reserve-request"
PREDEPLOY_TOOLCHAIN = {
    "foundryVersion": "1.7.1",
    "foundryCommit": "4072e48705af9d93e3c0f6e29e93b5e9a40caed8",
    "solcIdentity": "0.8.26+commit.8a97fa7a",
    "evmVersion": "cancun",
    "optimizer": {"enabled": True, "runs": 200},
    "viaIR": False,
}

ADDRESS_RE = re.compile(r"^0x[0-9a-fA-F]{40}$")
HASH_RE = re.compile(r"^0x[0-9a-fA-F]{64}$")
SHA_RE = re.compile(r"^[0-9a-f]{64}$")
COMMIT_RE = re.compile(r"^[0-9a-f]{40}$")

CAPACITY_RECEIPT_TYPE = (
    "CapacityReceiptData(uint256 chainId,address genesis,bytes32 routesHash,"
    "bytes32 seedConfigHash,uint256 snapshotBlock,uint256 snapshotTimestamp,"
    "uint256 cap,uint256 founderNotional,uint256 expiresAt,uint256 nonce)"
)
DOMAIN_TYPE = "EIP712Domain(string name,string version,uint256 chainId,address verifyingContract)"
DOMAIN_NAME = "mETF Capacity Receipt"
DOMAIN_VERSION = "1"

POLICY_FIELDS = {
    "schemaVersion",
    "policyType",
    "chainId",
    "basketSize",
    "projectFeeBps",
    "canonicalPoolLpFeePips",
    "maximumModeledPriceImpactBps",
    "maximumTwalAllocationBps",
    "quoteSizesWei",
    "minimumRecommendedOrderWei",
    "safetyMarginBps",
    "receiptFreshnessSeconds",
    "genesisTrancheCount",
    "genesisCommitmentGranularityWei",
    "tenTrancheCapGranularityWei",
    "binarySearchIterations",
    "gasReserveMultiplierBps",
    "maximumTransactionExecutionGasUnits",
}


class CapacityValidationError(ValueError):
    pass


def _integer(value: Any, label: str, minimum: int = 0) -> int:
    if isinstance(value, bool):
        raise CapacityValidationError("{} must be an integer".format(label))
    if isinstance(value, int):
        result = value
    elif isinstance(value, str) and re.fullmatch(r"0|[1-9][0-9]*", value):
        result = int(value)
    else:
        raise CapacityValidationError("{} must be a canonical non-negative integer".format(label))
    if result < minimum:
        raise CapacityValidationError("{} is below its minimum".format(label))
    return result


def _uint_string(value: Any, label: str, minimum: int = 0) -> int:
    if not isinstance(value, str) or re.fullmatch(r"0|[1-9][0-9]*", value) is None:
        raise CapacityValidationError("{} must be a canonical decimal string".format(label))
    result = int(value)
    if result < minimum or result >= 1 << 256:
        raise CapacityValidationError("{} is outside uint256".format(label))
    return result


def _address(value: Any, label: str, *, allow_zero: bool = False) -> str:
    if not isinstance(value, str) or ADDRESS_RE.fullmatch(value) is None:
        raise CapacityValidationError("{} must be an address".format(label))
    normalized = value.lower()
    if not allow_zero and normalized == ZERO_ADDRESS:
        raise CapacityValidationError("{} must be non-zero".format(label))
    return normalized


def _hash(value: Any, label: str, *, allow_zero: bool = False) -> str:
    if not isinstance(value, str) or HASH_RE.fullmatch(value) is None:
        raise CapacityValidationError("{} must be bytes32".format(label))
    normalized = value.lower()
    if not allow_zero and normalized == ZERO_HASH:
        raise CapacityValidationError("{} must be non-zero".format(label))
    return normalized


def _mapping(value: Any, label: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise CapacityValidationError("{} must be an object".format(label))
    return value


def _exact(value: Mapping[str, Any], fields: Sequence[str] | set[str], label: str) -> None:
    expected = set(fields)
    if set(value) != expected:
        missing = sorted(expected - set(value))
        extra = sorted(set(value) - expected)
        raise CapacityValidationError(
            "{} fields are not exact (missing={}, extra={})".format(label, missing, extra)
        )


def _parse_predeploy_request(
    request: Mapping[str, Any],
) -> Tuple[int, int, str, int, int, Dict[str, Any]]:
    _exact(
        request,
        {
            "requestType",
            "schemaVersion",
            "chainId",
            "snapshot",
            "expiresAt",
            "policyIdentity",
            "deploymentPlanIdentity",
            "sourceReplayIdentity",
            "toolchain",
            "references",
        },
        "predeploy reserve request",
    )
    if (
        request.get("requestType") != PREDEPLOY_REQUEST_TYPE
        or request.get("schemaVersion") != 1
    ):
        raise CapacityValidationError("predeploy reserve request header is invalid")
    chain_id = _integer(request.get("chainId"), "predeploy chainId", 1)
    if chain_id != 4663:
        raise CapacityValidationError("predeploy reserve request must target Robinhood mainnet")
    snapshot = _mapping(request.get("snapshot"), "predeploy snapshot")
    _exact(snapshot, {"blockNumber", "blockHash", "timestamp", "finality"}, "predeploy snapshot")
    snapshot_block = _integer(snapshot.get("blockNumber"), "predeploy snapshot block", 1)
    snapshot_hash = _hash(snapshot.get("blockHash"), "predeploy snapshot hash")
    snapshot_timestamp = _integer(snapshot.get("timestamp"), "predeploy snapshot timestamp", 1)
    finality = _mapping(snapshot.get("finality"), "predeploy snapshot finality")
    _exact(finality, {"tag", "blockNumber", "blockHash"}, "predeploy snapshot finality")
    if (
        finality.get("tag") != "finalized"
        or _integer(finality.get("blockNumber"), "finalized block", 1) != snapshot_block
        or _hash(finality.get("blockHash"), "finalized block hash") != snapshot_hash
    ):
        raise CapacityValidationError("predeploy snapshot is not the exact finalized block")
    expires_at = _uint_string(request.get("expiresAt"), "predeploy expiry", 1)
    if expires_at != snapshot_timestamp + 3_600:
        raise CapacityValidationError("predeploy expiry is not the approved one-hour freshness window")
    references = dict(_mapping(request.get("references"), "predeploy references"))
    reference_names = {
        "capacityPolicy",
        "deploymentPlan",
        "shadowDeploymentPlan",
        "deploymentBuildInfo",
        "founderGasEvidence",
    }
    _exact(references, reference_names, "predeploy references")
    for name in reference_names:
        reference = _mapping(references.get(name), "predeploy {} reference".format(name))
        _exact(reference, {"file", "sha256"}, "predeploy {} reference".format(name))
        if (
            not isinstance(reference.get("file"), str)
            or not reference.get("file")
            or not isinstance(reference.get("sha256"), str)
            or SHA_RE.fullmatch(str(reference.get("sha256"))) is None
        ):
            raise CapacityValidationError("predeploy {} reference is invalid".format(name))
    policy_identity = _mapping(request.get("policyIdentity"), "predeploy policy identity")
    _exact(policy_identity, {"schemaVersion", "policyType", "sha256"}, "predeploy policy identity")
    policy_reference = _mapping(references.get("capacityPolicy"), "predeploy capacity policy reference")
    if (
        policy_identity.get("schemaVersion") != 1
        or policy_identity.get("policyType") != "metf.phase0.capacity-policy"
        or not isinstance(policy_identity.get("sha256"), str)
        or SHA_RE.fullmatch(str(policy_identity.get("sha256"))) is None
        or policy_identity.get("sha256") != policy_reference.get("sha256")
    ):
        raise CapacityValidationError("predeploy policy identity is invalid or unbound")
    deployment_identity = _mapping(
        request.get("deploymentPlanIdentity"), "predeploy deployment plan identity"
    )
    _exact(
        deployment_identity,
        {
            "gitCommit",
            "graphHash",
            "routeHash",
            "seedConfigHash",
            "requiredFounderNotionalWei",
            "deploymentSigner",
            "deploymentNonce",
            "roles",
            "hasV2Routes",
        },
        "predeploy deployment plan identity",
    )
    if COMMIT_RE.fullmatch(str(deployment_identity.get("gitCommit"))) is None:
        raise CapacityValidationError("predeploy deployment plan Git identity is invalid")
    for key in ("graphHash", "routeHash", "seedConfigHash"):
        _hash(deployment_identity.get(key), "predeploy deployment {}".format(key))
    _uint_string(
        deployment_identity.get("requiredFounderNotionalWei"),
        "predeploy required Founder notional",
        1,
    )
    _address(deployment_identity.get("deploymentSigner"), "predeploy deployment signer")
    _uint_string(deployment_identity.get("deploymentNonce"), "predeploy deployment nonce")
    roles = _mapping(deployment_identity.get("roles"), "predeploy deployment roles")
    role_names = {"guardian", "feeRecipient", "opener", "keeper", "capacitySigner", "founder"}
    _exact(roles, role_names, "predeploy deployment roles")
    for role in role_names:
        _address(roles.get(role), "predeploy role {}".format(role))
    if not isinstance(deployment_identity.get("hasV2Routes"), bool):
        raise CapacityValidationError("predeploy route venue identity is invalid")
    source_identity = _mapping(request.get("sourceReplayIdentity"), "predeploy source replay identity")
    _exact(
        source_identity,
        {"attestationSha256", "compilerInputSha256", "compilerOutputSha256"},
        "predeploy source replay identity",
    )
    if any(SHA_RE.fullmatch(str(source_identity.get(key))) is None for key in source_identity):
        raise CapacityValidationError("predeploy source replay identity is invalid")
    if request.get("toolchain") != PREDEPLOY_TOOLCHAIN:
        raise CapacityValidationError("predeploy toolchain/compiler identity is not exact")
    return chain_id, snapshot_block, snapshot_hash, snapshot_timestamp, expires_at, references


def _strict_json(raw: bytes, label: str) -> Dict[str, Any]:
    def reject_duplicates(pairs: Sequence[Tuple[str, Any]]) -> Dict[str, Any]:
        result: Dict[str, Any] = {}
        for key, value in pairs:
            if key in result:
                raise CapacityValidationError("{} contains duplicate key {!r}".format(label, key))
            result[key] = value
        return result

    def reject_constant(value: str) -> None:
        raise CapacityValidationError("{} contains non-finite {}".format(label, value))

    try:
        value = json.loads(
            raw.decode("utf-8"),
            object_pairs_hook=reject_duplicates,
            parse_constant=reject_constant,
        )
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise CapacityValidationError("{} is not strict JSON".format(label)) from exc
    if not isinstance(value, dict):
        raise CapacityValidationError("{} must be a JSON object".format(label))
    return value


def _assert_no_symlink(root: Path, relative: Path, label: str) -> None:
    cursor = root
    for part in relative.parts:
        cursor = cursor / part
        if cursor.is_symlink():
            raise CapacityValidationError("{} must not traverse a symlink".format(label))


def _safe_artifact(
    repo_root: Path, value: Any, label: str
) -> Tuple[Dict[str, str], Path, Dict[str, Any]]:
    reference = _mapping(value, label)
    _exact(reference, {"file", "sha256"}, label)
    relative_raw = reference.get("file")
    digest = reference.get("sha256")
    if not isinstance(relative_raw, str) or not relative_raw:
        raise CapacityValidationError("{} file is required".format(label))
    relative = Path(relative_raw)
    if relative.is_absolute() or ".." in relative.parts or relative.as_posix() != relative_raw:
        raise CapacityValidationError("{} file is unsafe or non-canonical".format(label))
    if not isinstance(digest, str) or SHA_RE.fullmatch(digest) is None:
        raise CapacityValidationError("{} sha256 is invalid".format(label))
    root = repo_root.resolve()
    _assert_no_symlink(root, relative, label)
    path = (root / relative).resolve()
    try:
        path.relative_to(root)
    except ValueError as exc:
        raise CapacityValidationError("{} escapes repo_root".format(label)) from exc
    if not path.is_file():
        raise CapacityValidationError("{} file is missing".format(label))
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != digest:
        raise CapacityValidationError("{} sha256 mismatch".format(label))
    return {"file": relative_raw, "sha256": digest}, path, _strict_json(raw, label)


def _align_up(value: int, unit: int) -> int:
    if unit <= 0:
        raise CapacityValidationError("alignment unit must be positive")
    return ((value + unit - 1) // unit) * unit


def _align_down(value: int, unit: int) -> int:
    if unit <= 0:
        raise CapacityValidationError("alignment unit must be positive")
    return value - value % unit


def _ceil_div(numerator: int, denominator: int) -> int:
    if denominator <= 0:
        raise CapacityValidationError("division denominator must be positive")
    return (numerator + denominator - 1) // denominator


def _decimalize_ints(value: Any) -> Any:
    if isinstance(value, bool):
        return value
    if isinstance(value, int):
        return str(value)
    if isinstance(value, list):
        return [_decimalize_ints(item) for item in value]
    if isinstance(value, Mapping):
        return {key: _decimalize_ints(item) for key, item in value.items()}
    return value


@dataclass(frozen=True)
class CapacityPolicy:
    chain_id: int
    basket_size: int
    project_fee_bps: int
    lp_fee_pips: int
    maximum_impact_bps: int
    maximum_twal_bps: int
    quote_sizes_wei: Tuple[int, ...]
    minimum_recommended_order_wei: int
    safety_margin_bps: int
    freshness_seconds: int
    tranche_count: int
    commitment_granularity_wei: int
    cap_granularity_wei: int
    binary_search_iterations: int
    gas_reserve_multiplier_bps: int
    maximum_transaction_execution_gas_units: int

    @classmethod
    def parse(cls, value: Mapping[str, Any]) -> "CapacityPolicy":
        _exact(value, POLICY_FIELDS, "capacity policy")
        if value.get("schemaVersion") != 1 or value.get("policyType") != "metf.phase0.capacity-policy":
            raise CapacityValidationError("unsupported capacity policy")
        quote_values = value.get("quoteSizesWei")
        if not isinstance(quote_values, list):
            raise CapacityValidationError("capacity policy quoteSizesWei must be an array")
        quotes = tuple(_integer(item, "quoteSizesWei", 1) for item in quote_values)
        result = cls(
            chain_id=_integer(value.get("chainId"), "policy chainId", 1),
            basket_size=_integer(value.get("basketSize"), "policy basketSize", 1),
            project_fee_bps=_integer(value.get("projectFeeBps"), "policy projectFeeBps"),
            lp_fee_pips=_integer(value.get("canonicalPoolLpFeePips"), "policy LP fee"),
            maximum_impact_bps=_integer(
                value.get("maximumModeledPriceImpactBps"), "policy maximum impact", 1
            ),
            maximum_twal_bps=_integer(
                value.get("maximumTwalAllocationBps"), "policy TWAL allocation", 1
            ),
            quote_sizes_wei=quotes,
            minimum_recommended_order_wei=_integer(
                value.get("minimumRecommendedOrderWei"), "policy minimum recommended order", 1
            ),
            safety_margin_bps=_integer(value.get("safetyMarginBps"), "policy safety margin"),
            freshness_seconds=_integer(value.get("receiptFreshnessSeconds"), "policy freshness", 1),
            tranche_count=_integer(value.get("genesisTrancheCount"), "policy tranche count", 1),
            commitment_granularity_wei=_integer(
                value.get("genesisCommitmentGranularityWei"), "policy commitment granularity", 1
            ),
            cap_granularity_wei=_integer(
                value.get("tenTrancheCapGranularityWei"), "policy cap granularity", 1
            ),
            binary_search_iterations=_integer(
                value.get("binarySearchIterations"), "policy binary search iterations", 1
            ),
            gas_reserve_multiplier_bps=_integer(
                value.get("gasReserveMultiplierBps"), "policy gas multiplier", 10_000
            ),
            maximum_transaction_execution_gas_units=_integer(
                value.get("maximumTransactionExecutionGasUnits"),
                "policy maximum transaction execution gas",
                1,
            ),
        )
        # These are Phase-0 product facts, not caller-tunable suggestions.
        if (
            result.chain_id != 4663
            or result.basket_size != 5
            or result.project_fee_bps != 100
            or result.lp_fee_pips != 3_000
            or result.maximum_impact_bps != 200
            or result.maximum_twal_bps != 1_000
            or result.quote_sizes_wei != (10**16, 25 * 10**15, 5 * 10**16)
            or result.minimum_recommended_order_wei != 5 * 10**16
            or result.safety_margin_bps != 2_500
            or result.freshness_seconds != 3_600
            or result.tranche_count != 10
            or result.commitment_granularity_wei != 500
            or result.cap_granularity_wei != 5_000
            or result.binary_search_iterations != 64
            or result.gas_reserve_multiplier_bps != 20_000
            or result.maximum_transaction_execution_gas_units != 15_000_000
        ):
            raise CapacityValidationError("capacity policy differs from the approved Phase-0 rules")
        # Ten equal Genesis tranches require net basketBudget divisible by 50.
        # A gross cap multiple of 5,000 produces net=99% gross, divisible by 50.
        if (
            result.cap_granularity_wei % result.commitment_granularity_wei != 0
            or (result.cap_granularity_wei * 99 // 100) % 50 != 0
            or result.cap_granularity_wei % 100 != 0
        ):
            raise CapacityValidationError("capacity cap granularity cannot produce ten exact five-way tranches")
        return result

    def as_json(self, sha256: str) -> Dict[str, Any]:
        return {
            "schemaVersion": 1,
            "policyType": "metf.phase0.capacity-policy",
            "sha256": sha256,
            "chainId": self.chain_id,
            "basketSize": self.basket_size,
            "projectFeeBps": self.project_fee_bps,
            "canonicalPoolLpFeePips": self.lp_fee_pips,
            "maximumModeledPriceImpactBps": self.maximum_impact_bps,
            "maximumTwalAllocationBps": self.maximum_twal_bps,
            "quoteSizesWei": [str(item) for item in self.quote_sizes_wei],
            "minimumRecommendedOrderWei": str(self.minimum_recommended_order_wei),
            "safetyMarginBps": self.safety_margin_bps,
            "receiptFreshnessSeconds": self.freshness_seconds,
            "genesisTrancheCount": self.tranche_count,
            "genesisCommitmentGranularityWei": str(self.commitment_granularity_wei),
            "tenTrancheCapGranularityWei": str(self.cap_granularity_wei),
            "binarySearchIterations": self.binary_search_iterations,
            "gasReserveMultiplierBps": self.gas_reserve_multiplier_bps,
            "maximumTransactionExecutionGasUnits": str(
                self.maximum_transaction_execution_gas_units
            ),
        }


def calculate_genesis_policy(min_executable_tranche_wei: int, maximum_raise_wei: int) -> Dict[str, int]:
    """Mirror the GenesisEscrow constructor exactly, including both ceil steps."""

    minimum_input = _integer(min_executable_tranche_wei, "minExecutableTranche", 1)
    maximum = _integer(maximum_raise_wei, "maxRaise", 1)
    if maximum % 500 != 0:
        raise CapacityValidationError("maxRaise must be aligned to the Genesis 500-wei commitment domain")
    minimum = _align_up(minimum_input, 5)
    required = _align_up(_ceil_div(minimum * 1_000, 99), 500)
    minimum_raise = max(WEI, required)
    wallet_cap = _align_down(min(WEI // 2, maximum // 10), 500)
    if maximum < minimum_raise or wallet_cap == 0:
        raise CapacityValidationError("Genesis immutable raise policy is not executable")
    return {
        "minExecutableTrancheWei": minimum,
        "minRaiseWei": minimum_raise,
        "maxRaiseWei": maximum,
        "perWalletCapWei": wallet_cap,
    }


def calculate_raise_bounds(
    capacities_wei: Sequence[int],
    min_executable_tranche_wei: int,
    deployed_max_raise_wei: Optional[int] = None,
    cap_granularity_wei: int = 5_000,
) -> Dict[str, int]:
    if len(capacities_wei) != 5:
        raise CapacityValidationError("exactly five leg capacities are required")
    capacities = [_integer(value, "leg net-raise capacity", 1) for value in capacities_wei]
    weakest = min(capacities)
    raw_max_raise = weakest * 100 // 99
    deployed_maximum = (
        _align_down(raw_max_raise, 500)
        if deployed_max_raise_wei is None
        else _integer(deployed_max_raise_wei, "deployed maxRaise", 1)
    )
    genesis = calculate_genesis_policy(min_executable_tranche_wei, deployed_maximum)
    executable_cap = _align_down(min(raw_max_raise, deployed_maximum), cap_granularity_wei)
    if executable_cap == 0:
        raise CapacityValidationError("capacity is below one executable cap unit")
    return {
        "weakestCapacityNetRaiseWei": weakest,
        "rawCapacityMaxRaiseWei": raw_max_raise,
        "executableCapWei": executable_cap,
        **genesis,
    }


def evaluate_twal_limits(
    genesis_net_raise_wei: int,
    founder_basket_notional_wei: int,
    twal_wei: Sequence[int],
    maximum_twal_allocation_bps: int = 1_000,
) -> Dict[str, Any]:
    if len(twal_wei) != 5:
        raise CapacityValidationError("exactly five TWAL values are required")
    genesis = _integer(genesis_net_raise_wei, "genesis net raise")
    founder = _integer(founder_basket_notional_wei, "founder basket notional")
    total = genesis + founder
    if total % 5 != 0:
        raise CapacityValidationError("Genesis plus Founder basket must split exactly five ways")
    limit_bps = _integer(maximum_twal_allocation_bps, "maximum TWAL allocation", 1)
    if limit_bps > 10_000:
        raise CapacityValidationError("maximum TWAL allocation exceeds 100 percent")
    per_leg = total // 5
    legs = []
    passed = True
    for index, value in enumerate(twal_wei):
        twal = _integer(value, "TWAL", 1)
        limit = twal * limit_bps // 10_000
        leg_passed = per_leg <= limit
        passed = passed and leg_passed
        legs.append(
            {
                "index": index,
                "symbol": SYMBOLS[index],
                "allocationWei": per_leg,
                "twal24hNativeWei": twal,
                "limitWei": limit,
                "passed": leg_passed,
            }
        )
    return {"passed": passed, "legs": legs}


def calculate_configured_operational_reserve(
    basket_wei: int,
    lp_eth_wei: int,
    l2_execution_gas_units: int,
    l1_poster_gas_units: int,
    eth_gas_price_wei: int,
    node_interface_base_fee_wei: int,
    *,
    deployment_transaction_count: int,
    lifecycle_transaction_count: int,
    gas_reserve_multiplier_bps: int = 10_000,
    safety_margin_bps: int = 2_500,
) -> Dict[str, int]:
    """Calculate the configured, evidence-validated reserve.

    This is deliberately not named or presented as a global minimum: the
    configured basket and LP notionals are deployment inputs, and every gas
    component comes from the exact 24-deployment plus 24/26-lifecycle
    transaction rehearsal/evidence plan.
    """

    basket = _integer(basket_wei, "founder basket", 1)
    lp_eth = _integer(lp_eth_wei, "LP ETH", 1)
    l2_units = _integer(l2_execution_gas_units, "L2 execution gas units", 1)
    poster_units = _integer(l1_poster_gas_units, "L1 poster gas units")
    gas_price = _integer(eth_gas_price_wei, "eth_gasPrice", 1)
    node_base_fee = _integer(node_interface_base_fee_wei, "NodeInterface base fee", 1)
    deployment_count = _integer(
        deployment_transaction_count, "deployment transaction count", 1
    )
    lifecycle_count = _integer(lifecycle_transaction_count, "lifecycle transaction count", 1)
    if deployment_count != 24 or lifecycle_count not in {24, 26}:
        raise CapacityValidationError("operational gas plan must contain 24+(24 or 26) transactions")
    multiplier = _integer(gas_reserve_multiplier_bps, "gas multiplier", 10_000)
    margin_bps = _integer(safety_margin_bps, "safety margin")
    if margin_bps > 10_000:
        raise CapacityValidationError("safety margin exceeds 100 percent")
    l2_reserve = l2_units * gas_price
    poster_reserve = poster_units * node_base_fee
    raw_gas_reserve = l2_reserve + poster_reserve
    configured_gas_reserve = _ceil_div(raw_gas_reserve * multiplier, 10_000)
    subtotal = basket + lp_eth + configured_gas_reserve
    margin = _ceil_div(subtotal * margin_bps, 10_000)
    return {
        "founderBasketNotionalWei": basket,
        "lpNativeBudgetWei": lp_eth,
        "seedEscrowPrefundWei": basket + lp_eth,
        "deploymentTransactionCount": deployment_count,
        "lifecycleTransactionCount": lifecycle_count,
        "totalTransactionCount": deployment_count + lifecycle_count,
        "l2ExecutionGasUnits": l2_units,
        "l1PosterGasUnits": poster_units,
        "ethGasPriceWei": gas_price,
        "nodeInterfaceBaseFeeWei": node_base_fee,
        "l2ExecutionReserveWei": l2_reserve,
        "l1PosterReserveWei": poster_reserve,
        "rawGasReserveWei": raw_gas_reserve,
        "gasReserveMultiplierBps": multiplier,
        "configuredGasReserveWei": configured_gas_reserve,
        "subtotalWei": subtotal,
        "safetyMarginBps": margin_bps,
        "safetyMarginWei": margin,
        "configuredValidatedOperationalReserveWei": subtotal + margin,
        "walletReserveWei": configured_gas_reserve + margin,
    }


def _impact_bps(reference: int, actual: int) -> int:
    if reference <= 0 or actual < 0 or actual > reference:
        raise CapacityValidationError("quote output is outside the fee-excluded reference")
    return _ceil_div((reference - actual) * 10_000, reference)


QUOTE_FIELDS = {
    "direction",
    "nativeNotionalWei",
    "inputCurrency",
    "inputAmount",
    "poolSpecifiedInput",
    "feeExclusiveCurveInput",
    "outputCurrency",
    "grossOutputAmount",
    "netOutputAmount",
    "projectFeeNativeWei",
    "lpFeeCurrency",
    "lpFeeAmount",
    "feeExcludedReferenceOutput",
    "actualOutputExcludingProjectFee",
    "priceImpactBps",
}


def evaluate_quote_ladder(
    quotes: Sequence[Mapping[str, Any]],
    maximum_recommended_order_wei: int | Mapping[str, Any],
    policy: Optional[CapacityPolicy] = None,
) -> Dict[str, Any]:
    policy = policy or CapacityPolicy.parse(_default_policy_payload())
    if not isinstance(quotes, Sequence) or isinstance(quotes, (str, bytes)):
        raise CapacityValidationError("quote ladder must be an array")
    expected = {
        (direction, notional)
        for direction in ("BUY", "SELL")
        for notional in policy.quote_sizes_wei
    }
    seen = set()
    normalized = []
    blockers: List[str] = []
    for raw in quotes:
        quote = _mapping(raw, "quote")
        _exact(quote, QUOTE_FIELDS, "quote")
        direction = quote.get("direction")
        if direction not in {"BUY", "SELL"}:
            raise CapacityValidationError("quote direction must be BUY or SELL")
        notional = _integer(quote.get("nativeNotionalWei"), "quote native notional", 1)
        key = (direction, notional)
        if key not in expected or key in seen:
            raise CapacityValidationError("quote ladder contains an unexpected or duplicate point")
        seen.add(key)
        input_currency = quote.get("inputCurrency")
        output_currency = quote.get("outputCurrency")
        lp_currency = quote.get("lpFeeCurrency")
        expected_units = (
            ("NATIVE", "METF", "NATIVE")
            if direction == "BUY"
            else ("METF", "NATIVE", "METF")
        )
        if (input_currency, output_currency, lp_currency) != expected_units:
            raise CapacityValidationError("quote currencies do not match its direction")
        input_amount = _integer(quote.get("inputAmount"), "quote input", 1)
        pool_input = _integer(quote.get("poolSpecifiedInput"), "pool specified input", 1)
        curve_input = _integer(quote.get("feeExclusiveCurveInput"), "fee-exclusive curve input", 1)
        gross_output = _integer(quote.get("grossOutputAmount"), "gross output", 1)
        net_output = _integer(quote.get("netOutputAmount"), "net output", 1)
        project_fee = _integer(quote.get("projectFeeNativeWei"), "project fee")
        lp_fee = _integer(quote.get("lpFeeAmount"), "LP fee", 1)
        reference = _integer(quote.get("feeExcludedReferenceOutput"), "fee-excluded reference", 1)
        actual = _integer(
            quote.get("actualOutputExcludingProjectFee"), "fee-excluded actual output", 1
        )
        if pool_input - curve_input != lp_fee:
            raise CapacityValidationError("LP fee does not reconcile to measured pool input")
        # A full-range launch position has one active range at these quote sizes.
        # v4 exact-input takes the remainder after floor(input*(1-fee)).
        expected_lp_fee = pool_input - pool_input * (1_000_000 - policy.lp_fee_pips) // 1_000_000
        if lp_fee != expected_lp_fee:
            raise CapacityValidationError("LP fee is not the measured v4 exact-input fee")
        if direction == "BUY":
            expected_project_fee = notional * policy.project_fee_bps // 10_000
            if input_amount != notional or project_fee != expected_project_fee:
                raise CapacityValidationError("BUY project fee is not exactly 1% of gross native input")
            if pool_input != input_amount - project_fee:
                raise CapacityValidationError("BUY pool input does not exclude the project fee")
            if gross_output != net_output or actual != gross_output:
                raise CapacityValidationError("BUY output accounting is inconsistent")
        else:
            expected_project_fee = gross_output * policy.project_fee_bps // 10_000
            if pool_input != input_amount or project_fee != expected_project_fee:
                raise CapacityValidationError("SELL project fee is not exactly 1% of gross native output")
            if net_output != gross_output - project_fee or actual != gross_output:
                raise CapacityValidationError("SELL gross/net native output accounting is inconsistent")
        computed_impact = _impact_bps(reference, actual)
        declared_impact = _integer(quote.get("priceImpactBps"), "price impact")
        if declared_impact != computed_impact:
            raise CapacityValidationError("declared price impact does not match fee-excluded outputs")
        if computed_impact > policy.maximum_impact_bps:
            blockers.append("{}_{}_impact_above_2_percent".format(direction.lower(), notional))
        normalized.append(
            {
                "direction": direction,
                "nativeNotionalWei": str(notional),
                "inputCurrency": input_currency,
                "inputAmount": str(input_amount),
                "poolSpecifiedInput": str(pool_input),
                "feeExclusiveCurveInput": str(curve_input),
                "outputCurrency": output_currency,
                "grossOutputAmount": str(gross_output),
                "netOutputAmount": str(net_output),
                "projectFeeNativeWei": str(project_fee),
                "lpFeeCurrency": lp_currency,
                "lpFeeAmount": str(lp_fee),
                "feeExcludedReferenceOutput": str(reference),
                "actualOutputExcludingProjectFee": str(actual),
                "priceImpactBps": computed_impact,
            }
        )
    if seen != expected:
        raise CapacityValidationError("quote ladder must contain both directions at all three policy sizes")
    if isinstance(maximum_recommended_order_wei, Mapping):
        maximums = maximum_recommended_order_wei
        _exact(
            maximums,
            {
                "searchCeilingNativeWei",
                "buy",
                "sell",
                "minimumBothDirectionsWei",
                "binarySearchIterations",
            },
            "maximum recommended orders",
        )
        search_ceiling = _integer(
            maximums.get("searchCeilingNativeWei"), "quote search ceiling", 1
        )
        if search_ceiling > 2**64 - 1:
            raise CapacityValidationError("quote search domain is larger than 64 exact iterations")
        buy_boundary = _normalize_quote_boundary(
            _mapping(maximums.get("buy"), "maximum BUY boundary"),
            "BUY",
            search_ceiling,
            policy,
        )
        sell_boundary = _normalize_quote_boundary(
            _mapping(maximums.get("sell"), "maximum SELL boundary"),
            "SELL",
            search_ceiling,
            policy,
        )
        buy_max = int(buy_boundary["lastPassNativeWei"])
        sell_max = int(sell_boundary["lastPassNativeWei"])
        maximum = _integer(maximums.get("minimumBothDirectionsWei"), "maximum both-directions order")
        iterations = _integer(maximums.get("binarySearchIterations"), "quote binary iterations")
        if maximum != min(buy_max, sell_max) or iterations != policy.binary_search_iterations:
            raise CapacityValidationError("maximum recommended order search metadata is inconsistent")
    else:
        maximum = _integer(maximum_recommended_order_wei, "maximum recommended order")
        buy_max = maximum
        sell_max = maximum
        search_ceiling = maximum
        buy_boundary = None
        sell_boundary = None
        iterations = policy.binary_search_iterations
    if maximum < policy.minimum_recommended_order_wei:
        blockers.append("maximum_recommended_order_below_0.05_eth")
    normalized.sort(key=lambda item: (item["direction"], int(item["nativeNotionalWei"])))
    return {
        "passed": not blockers,
        "blockers": blockers,
        "maximumBuyNativeWei": str(buy_max),
        "maximumSellNativeWei": str(sell_max),
        "maximumRecommendedOrderWei": str(maximum),
        "searchCeilingNativeWei": str(search_ceiling),
        "buyBoundary": buy_boundary,
        "sellBoundary": sell_boundary,
        "binarySearchIterations": iterations,
        "quotes": normalized,
    }


QUOTE_BOUNDARY_FIELDS = {
    "lastPassNativeWei",
    "lastPassImpactBps",
    "lastPassCandidatePassed",
    "nextCandidateNativeWei",
    "nextCandidateImpactBps",
    "nextCandidatePassed",
    "boundaryReason",
}


def _normalize_quote_boundary(
    value: Mapping[str, Any],
    direction: str,
    search_ceiling: int,
    policy: CapacityPolicy,
) -> Dict[str, Any]:
    _exact(value, QUOTE_BOUNDARY_FIELDS, "{} quote boundary".format(direction))
    last_pass = _integer(value.get("lastPassNativeWei"), "{} last PASS".format(direction), 1)
    last_impact = _integer(value.get("lastPassImpactBps"), "{} last PASS impact".format(direction))
    next_candidate = _integer(
        value.get("nextCandidateNativeWei"), "{} next candidate".format(direction)
    )
    next_impact = _integer(
        value.get("nextCandidateImpactBps"), "{} next candidate impact".format(direction)
    )
    if value.get("lastPassCandidatePassed") is not True or last_impact > policy.maximum_impact_bps:
        raise CapacityValidationError("{} boundary does not contain an authenticated last PASS".format(direction))
    if value.get("nextCandidatePassed") is not False:
        raise CapacityValidationError("{} next boundary candidate must not be PASS".format(direction))
    reason = value.get("boundaryReason")
    if reason == "NEXT_CANDIDATE_FAILS_IMPACT":
        if (
            last_pass >= search_ceiling
            or next_candidate != last_pass + 1
            or next_impact <= policy.maximum_impact_bps
        ):
            raise CapacityValidationError("{} adjacent failing boundary is invalid".format(direction))
    elif reason == "LP_NATIVE_HALF_CEILING":
        if last_pass != search_ceiling or next_candidate != 0 or next_impact != 0:
            raise CapacityValidationError("{} hard quote ceiling proof is invalid".format(direction))
    else:
        raise CapacityValidationError("{} quote boundary reason is invalid".format(direction))
    return {
        "lastPassNativeWei": str(last_pass),
        "lastPassImpactBps": last_impact,
        "lastPassCandidatePassed": True,
        "nextCandidateNativeWei": str(next_candidate),
        "nextCandidateImpactBps": next_impact,
        "nextCandidatePassed": False,
        "boundaryReason": reason,
    }


GAS_EVIDENCE_FIELDS = {
    "evidenceType",
    "schemaVersion",
    "status",
    "source",
    "chainId",
    "lifecycleChainId",
    "shadowLifecycleBinding",
    "snapshotBlock",
    "snapshotBlockHash",
    "snapshotTimestamp",
    "deploymentReceiptSha256",
    "payers",
    "deploymentTransactionCount",
    "lifecycleTransactionCount",
    "transactionCount",
    "pricing",
    "transactions",
    "statefulRehearsalArchive",
    "orbitRpcArchive",
    "reproduceCommand",
}
GAS_PRICING_FIELDS = {
    "rpcUrl",
    "nodeInterface",
    "pricingBlockTag",
    "ethGasPriceWei",
    "blockBaseFeePerGasWei",
    "configuredL2GasPriceWei",
    "nodeInterfaceBaseFeeWei",
    "l1BaseFeeEstimateWei",
    "pricingBlockNumber",
    "pricingBlockHash",
    "pricingBlockTimestamp",
}
GAS_PAYER_FIELDS = {"address", "startNonce"}
GAS_TRANSACTION_FIELDS = {
    "sequence",
    "phase",
    "action",
    "from",
    "nonce",
    "to",
    "contractCreation",
    "valueWei",
    "calldata",
    "pricingCalldata",
    "calldataMode",
    "calldataSha256",
    "pricingCalldataSha256",
    "l2ReplayGasUnits",
    "ethEstimateGasUnits",
    "budgetedL2ExecutionGasUnits",
    "posterGasUnits",
    "rehearsalEvidenceSha256",
    "estimateGasEvidenceSha256",
    "posterEvidenceSha256",
}
NODE_INTERFACE = "0x00000000000000000000000000000000000000c8"
SHADOW_LIFECYCLE_FIELDS = {
    "scope",
    "targetDeploymentReceiptSha256",
    "shadowDeploymentReceiptSha256",
    "targetGraphHash",
    "shadowGraphHash",
    "targetCapacitySigner",
    "shadowCapacitySigner",
    "compilerInputSha256",
    "compilerOutputSha256",
    "bytecodeManifestSha256",
    "maskedRuntimeSha256",
    "openDigest",
    "commitDigest",
    "openRecoveredSigner",
    "commitRecoveredSigner",
}


def _hex_bytes(value: Any, label: str, *, allow_empty: bool = False) -> bytes:
    if not isinstance(value, str) or not re.fullmatch(r"0x(?:[0-9a-f]{2})*", value):
        raise CapacityValidationError("{} must be canonical lowercase hex bytes".format(label))
    raw = bytes.fromhex(value[2:])
    if not allow_empty and not raw:
        raise CapacityValidationError("{} must not be empty".format(label))
    return raw


def _selector(signature: str) -> bytes:
    return keccak256(signature.encode())[:4]


def _expected_lifecycle_actions(has_v2_routes: bool) -> List[Tuple[str, str, int, str, str]]:
    """Return action, target, length, evidence mode and payer role."""

    actions: List[Tuple[str, str, int, str, str]] = [
        ("lifecycle:fund", "seed", 4, "EXACT", "founder"),
        (
            "lifecycle:open",
            "genesis",
            484,
            "RUNTIME_HIGH_ENTROPY_UNKNOWN_RECEIPT_AND_SIGNATURE",
            "opener",
        ),
    ]
    if has_v2_routes:
        actions.extend(
            (
                ("lifecycle:checkpointV2Start", "genesis", 4, "EXACT", "operational"),
                ("lifecycle:checkpointV2End", "genesis", 4, "EXACT", "operational"),
            )
        )
    actions.append(
        (
            "lifecycle:commit",
            "genesis",
            484,
            "RUNTIME_HIGH_ENTROPY_UNKNOWN_RECEIPT_AND_SIGNATURE",
            "operational",
        )
    )
    # GenesisEscrow has a single pendingTrancheCommitment.  Each commitment
    # must therefore be followed by its matching execution before the next
    # commitment is installed.
    for index in range(10):
        actions.append(
            (
                "lifecycle:commitTranche:{}".format(index),
                "genesis",
                36,
                "RUNTIME_HIGH_ENTROPY_UNKNOWN_BYTES",
                "keeper",
            )
        )
        actions.append(
            (
                "lifecycle:executeTranche:{}".format(index),
                "genesis",
                228,
                "RUNTIME_HIGH_ENTROPY_UNKNOWN_BYTES",
                "keeper",
            )
        )
    actions.append(
        ("lifecycle:seedAndLockAndFinalize", "seed", 4, "EXACT", "operational")
    )
    return actions


def _lifecycle_selector(action: str) -> bytes:
    if action == "lifecycle:fund":
        return _selector("fund()")
    if action == "lifecycle:open":
        return _selector(
            "open((uint256,address,bytes32,bytes32,uint256,uint256,uint256,uint256,uint256,uint256),bytes)"
        )
    if action == "lifecycle:checkpointV2Start":
        return _selector("checkpointV2Start()")
    if action == "lifecycle:checkpointV2End":
        return _selector("checkpointV2End()")
    if action == "lifecycle:commit":
        return _selector(
            "commit((uint256,address,bytes32,bytes32,uint256,uint256,uint256,uint256,uint256,uint256),bytes)"
        )
    if action.startswith("lifecycle:commitTranche:"):
        return _selector("commitTranche(bytes32)")
    if action.startswith("lifecycle:executeTranche:"):
        return _selector("executeTranche(uint256,uint256[5],bytes32)")
    if action == "lifecycle:seedAndLockAndFinalize":
        return _selector("seedAndLockAndFinalize()")
    raise CapacityValidationError("unknown lifecycle gas action")


def _require_high_entropy(value: bytes, label: str, minimum_unique: int) -> None:
    if len(set(value)) < minimum_unique:
        raise CapacityValidationError("{} is not a conservative high-entropy byte bound".format(label))


def _validate_runtime_pricing_calldata(
    action: str, calldata: bytes, pricing_calldata: bytes, mode: str
) -> None:
    if mode == "EXACT":
        if pricing_calldata != calldata:
            raise CapacityValidationError("exact lifecycle calldata differs from pricing calldata")
        return
    allowed_runtime_modes = {
        "RUNTIME_HIGH_ENTROPY_UNKNOWN_BYTES",
        "RUNTIME_HIGH_ENTROPY_UNKNOWN_RECEIPT_AND_SIGNATURE",
    }
    if mode not in allowed_runtime_modes:
        raise CapacityValidationError("runtime calldata pricing mode is invalid")
    if len(calldata) != len(pricing_calldata) or calldata[:4] != pricing_calldata[:4]:
        raise CapacityValidationError("runtime pricing calldata selector/length mismatch")
    if action in {"lifecycle:open", "lifecycle:commit"}:
        # The receipt struct, ABI offset/length and padding are known. Only the
        # 65-byte ECDSA signature is runtime-dependent and replaced for Orbit
        # poster pricing by deterministic high-entropy bytes.
        signature_start = 4 + 11 * 32 + 32
        signature_end = signature_start + 65
        if (
            len(calldata) != 484
            or int.from_bytes(calldata[4 : 4 + 32], "big") != LIFECYCLE_REHEARSAL_CHAIN_ID
            or int.from_bytes(calldata[4 + 10 * 32 : 4 + 11 * 32], "big") != 11 * 32
            or int.from_bytes(calldata[4 + 11 * 32 : 4 + 12 * 32], "big") != 65
            or pricing_calldata[4 + 10 * 32 : signature_start]
            != calldata[4 + 10 * 32 : signature_start]
            or calldata[signature_end:] != bytes(len(calldata) - signature_end)
            or pricing_calldata[signature_end:] != bytes(len(pricing_calldata) - signature_end)
            or mode != "RUNTIME_HIGH_ENTROPY_UNKNOWN_RECEIPT_AND_SIGNATURE"
        ):
            raise CapacityValidationError("open/commit runtime calldata is not canonical ABI")
        _require_high_entropy(
            pricing_calldata[4 : 4 + 10 * 32] + pricing_calldata[signature_start:signature_end],
            "capacity receipt/signature pricing bytes",
            96,
        )
        return
    if action.startswith("lifecycle:commitTranche:"):
        if len(calldata) != 36:
            raise CapacityValidationError("commitTranche calldata length is invalid")
        _require_high_entropy(pricing_calldata[4:], "commitment pricing bytes", 16)
        return
    if action.startswith("lifecycle:executeTranche:"):
        if len(calldata) != 228:
            raise CapacityValidationError("executeTranche calldata length is invalid")
        _require_high_entropy(pricing_calldata[4:], "tranche pricing bytes", 32)
        return
    raise CapacityValidationError("unexpected runtime-priced lifecycle action")


def _task10_expected_transactions(receipt: Mapping[str, Any]) -> Sequence[Any]:
    script_dir = Path(__file__).resolve().parents[2] / "contracts" / "script"
    inserted = False
    if str(script_dir) not in sys.path:
        sys.path.insert(0, str(script_dir))
        inserted = True
    try:
        from deployment_receipt import ReceiptError, _derive_transaction_plan  # type: ignore

        try:
            return _derive_transaction_plan(receipt)
        except ReceiptError as exc:
            raise CapacityValidationError("Task10 transaction plan is invalid") from exc
    finally:
        if inserted:
            sys.path.remove(str(script_dir))


def _validate_shadow_lifecycle_binding(
    value: Any,
    *,
    target_receipt: Mapping[str, Any],
    shadow_receipt: Mapping[str, Any],
    target_receipt_sha256: str,
    shadow_receipt_sha256: str,
    transactions: Sequence[Mapping[str, Any]],
) -> Dict[str, Any]:
    binding = _mapping(value, "shadow lifecycle binding")
    _exact(binding, SHADOW_LIFECYCLE_FIELDS, "shadow lifecycle binding")
    if binding.get("scope") != "gas-only-shadow-lifecycle-not-production-security-proof":
        raise CapacityValidationError("shadow lifecycle scope is invalid")
    if (
        binding.get("targetDeploymentReceiptSha256") != target_receipt_sha256
        or binding.get("shadowDeploymentReceiptSha256") != shadow_receipt_sha256
    ):
        raise CapacityValidationError("shadow lifecycle receipt hash binding mismatch")

    target_roles = _mapping(target_receipt.get("roles"), "target Task10 roles")
    shadow_roles = _mapping(shadow_receipt.get("roles"), "shadow Task10 roles")
    target_signer = _address(target_roles.get("capacitySigner"), "target capacity signer")
    shadow_signer = _address(shadow_roles.get("capacitySigner"), "shadow capacity signer")
    if (
        _address(binding.get("targetCapacitySigner"), "bound target capacity signer") != target_signer
        or _address(binding.get("shadowCapacitySigner"), "bound shadow capacity signer") != shadow_signer
        or shadow_signer == target_signer
    ):
        raise CapacityValidationError("shadow capacity signer isolation mismatch")
    if set(target_roles) != set(shadow_roles):
        raise CapacityValidationError("target/shadow role fields differ")
    for role in target_roles:
        if role != "capacitySigner" and _address(target_roles[role], "target role") != _address(
            shadow_roles[role], "shadow role"
        ):
            raise CapacityValidationError("shadow changes a non-capacity role")
    forbidden = {_address(value, "target role") for value in target_roles.values()}
    forbidden.add(
        _address(
            _mapping(target_receipt.get("deploymentIntent"), "target deployment intent").get("signer"),
            "target deployment signer",
        )
    )
    if shadow_signer in forbidden:
        raise CapacityValidationError("shadow signer overlaps a target authority")

    for field in (
        "deploymentIntent",
        "tokens",
        "routes",
        "genesisPolicy",
        "seedPolicy",
        "infrastructure",
        "routeInfrastructure",
        "canonicalPoolKey",
    ):
        if target_receipt.get(field) != shadow_receipt.get(field):
            raise CapacityValidationError("shadow lifecycle changes target {}".format(field))
    target_graph = _hash(target_receipt.get("graphHash"), "target graphHash")
    shadow_graph = _hash(shadow_receipt.get("graphHash"), "shadow graphHash")
    if (
        target_graph == shadow_graph
        or _hash(binding.get("targetGraphHash"), "bound target graphHash") != target_graph
        or _hash(binding.get("shadowGraphHash"), "bound shadow graphHash") != shadow_graph
    ):
        raise CapacityValidationError("shadow graph identity is not distinct and bound")

    target_attestation = _mapping(target_receipt.get("buildAttestation"), "target build attestation")
    shadow_attestation = _mapping(shadow_receipt.get("buildAttestation"), "shadow build attestation")
    digest_fields = (
        ("compilerInputSha256", "compilerInputSha256"),
        ("compilerOutputSha256", "compilerOutputSha256"),
        ("bytecodeManifestSha256", "bytecodeManifestSha256"),
    )
    for attestation_field, binding_field in digest_fields:
        target_digest = target_attestation.get(attestation_field)
        shadow_digest = shadow_attestation.get(attestation_field)
        bound_digest = binding.get(binding_field)
        if (
            not isinstance(target_digest, str)
            or SHA_RE.fullmatch(target_digest) is None
            or target_digest != shadow_digest
            or bound_digest != target_digest
        ):
            raise CapacityValidationError("shadow compiler/source digest mismatch")
    target_contracts = _mapping(target_attestation.get("contracts"), "target attested contracts")
    shadow_contracts = _mapping(shadow_attestation.get("contracts"), "shadow attested contracts")
    if set(target_contracts) != set(shadow_contracts):
        raise CapacityValidationError("shadow attested contract set differs")
    supplied_masked = _mapping(binding.get("maskedRuntimeSha256"), "masked runtime digests")
    _exact(supplied_masked, set(target_contracts), "masked runtime digests")
    normalized_masked = {}
    for key in sorted(target_contracts):
        target_entry = _mapping(target_contracts[key], "target attested {}".format(key))
        shadow_entry = _mapping(shadow_contracts[key], "shadow attested {}".format(key))
        if (
            target_entry.get("sourcePath") != shadow_entry.get("sourcePath")
            or target_entry.get("contractName") != shadow_entry.get("contractName")
        ):
            raise CapacityValidationError("shadow runtime source identity differs")
        target_runtime = bytearray(
            _hex_bytes(target_entry.get("runtimeBytecode"), "target runtime {}".format(key))
        )
        shadow_runtime = bytearray(
            _hex_bytes(shadow_entry.get("runtimeBytecode"), "shadow runtime {}".format(key))
        )
        if len(target_runtime) != len(shadow_runtime):
            raise CapacityValidationError("shadow runtime length differs")
        for entry, runtime, label in (
            (target_entry, target_runtime, "target"),
            (shadow_entry, shadow_runtime, "shadow"),
        ):
            references = entry.get("immutableReferences")
            if not isinstance(references, list):
                raise CapacityValidationError("{} immutable references missing".format(label))
            ranges = []
            for raw_reference in references:
                reference = _mapping(raw_reference, "{} immutable reference".format(label))
                start = _integer(reference.get("start"), "immutable start")
                length = _integer(reference.get("length"), "immutable length", 1)
                if start + length > len(runtime):
                    raise CapacityValidationError("immutable reference exceeds runtime")
                ranges.append((start, length))
                runtime[start : start + length] = bytes(length)
            if ranges != sorted(ranges) or len(ranges) != len(set(ranges)):
                raise CapacityValidationError("immutable reference ranges are not canonical")
        if target_runtime != shadow_runtime:
            raise CapacityValidationError("shadow runtime differs outside compiler immutables")
        masked_digest = hashlib.sha256(bytes(target_runtime)).hexdigest()
        if supplied_masked.get(key) != masked_digest:
            raise CapacityValidationError("shadow masked runtime digest mismatch")
        normalized_masked[key] = masked_digest

    authorizations = {}
    for action, digest_field, signer_field in (
        ("lifecycle:open", "openDigest", "openRecoveredSigner"),
        ("lifecycle:commit", "commitDigest", "commitRecoveredSigner"),
    ):
        matches = [tx for tx in transactions if tx.get("action") == action]
        if len(matches) != 1:
            raise CapacityValidationError("rehearsal capacity authorization transaction is missing")
        digest, recovered = _capacity_authorization_from_calldata(
            _hex_bytes(matches[0].get("calldata"), "capacity authorization calldata"),
            action,
        )
        if (
            _hash(binding.get(digest_field), digest_field) != digest
            or _address(binding.get(signer_field), signer_field) != recovered
            or recovered != shadow_signer
            or recovered == target_signer
        ):
            raise CapacityValidationError("shadow signature is target-replayable or incorrectly bound")
        authorizations[action] = (digest, recovered)
    return {
        "scope": binding.get("scope"),
        "targetDeploymentReceiptSha256": target_receipt_sha256,
        "shadowDeploymentReceiptSha256": shadow_receipt_sha256,
        "targetGraphHash": target_graph,
        "shadowGraphHash": shadow_graph,
        "targetCapacitySigner": target_signer,
        "shadowCapacitySigner": shadow_signer,
        "compilerInputSha256": binding.get("compilerInputSha256"),
        "compilerOutputSha256": binding.get("compilerOutputSha256"),
        "bytecodeManifestSha256": binding.get("bytecodeManifestSha256"),
        "maskedRuntimeSha256": normalized_masked,
        "openDigest": authorizations["lifecycle:open"][0],
        "commitDigest": authorizations["lifecycle:commit"][0],
        "openRecoveredSigner": authorizations["lifecycle:open"][1],
        "commitRecoveredSigner": authorizations["lifecycle:commit"][1],
    }


def _validate_task10_deployment_calldata(
    raw: bytes, expected: Any, *, is_factory_creation: bool
) -> None:
    if is_factory_creation:
        if "0x" + keccak256(raw).hex() != str(expected.init_code_hash).lower():
            raise CapacityValidationError("factory creation calldata differs from Task10 initcode")
        return
    if expected.method in {"deployCreate", "deployCreate2"}:
        script_dir = Path(__file__).resolve().parents[2] / "contracts" / "script"
        inserted = False
        if str(script_dir) not in sys.path:
            sys.path.insert(0, str(script_dir))
            inserted = True
        try:
            from deployment_receipt import ReceiptError, _validate_deployment_call  # type: ignore

            try:
                _validate_deployment_call(raw, expected)
            except ReceiptError as exc:
                raise CapacityValidationError(
                    "deployment gas calldata differs from Task10 plan"
                ) from exc
        finally:
            if inserted:
                sys.path.remove(str(script_dir))
    elif raw != expected.input_bytes:
        raise CapacityValidationError("setup gas calldata differs from Task10 plan")


def _validate_task10_raw_transaction(
    raw_hex: Any, tx_hash: str, expected_call: Mapping[str, Any]
) -> None:
    script_dir = Path(__file__).resolve().parents[2] / "contracts" / "script"
    inserted = False
    if str(script_dir) not in sys.path:
        sys.path.insert(0, str(script_dir))
        inserted = True
    try:
        from anvil_deployment_rehearsal import (  # type: ignore
            _decode_type_two_transaction,
        )

        try:
            decoded = _decode_type_two_transaction(raw_hex, tx_hash, impersonated=True)
        except Exception as exc:
            raise CapacityValidationError("Task10 raw transaction is invalid") from exc
    finally:
        if inserted:
            sys.path.remove(str(script_dir))
    expected_to = expected_call.get("to")
    if (
        decoded["chainId"] != 4663
        or decoded["nonce"] != _hex_quantity(expected_call.get("nonce"), "Task10 raw nonce")
        or decoded["to"] != (None if expected_to is None else _address(expected_to, "Task10 raw to"))
        or decoded["value"] != _hex_quantity(expected_call.get("value"), "Task10 raw value")
        or decoded["data"] != expected_call.get("data")
        or decoded["accessList"] != []
    ):
        raise CapacityValidationError("Task10 raw transaction differs from exact calldata")


def _hex_quantity(value: Any, label: str) -> int:
    if not isinstance(value, str) or re.fullmatch(r"0x(?:0|[1-9a-f][0-9a-f]*)", value) is None:
        raise CapacityValidationError("{} must be a canonical lowercase RPC quantity".format(label))
    return int(value, 16)


def _rpc_record_result(record: Mapping[str, Any], expected_sequence: int) -> Any:
    fields = {
        "sequence",
        "method",
        "params",
        "requestJson",
        "requestSha256",
        "responseJson",
        "responseSha256",
    }
    _exact(record, fields, "gas RPC record")
    if record.get("sequence") != expected_sequence:
        raise CapacityValidationError("gas RPC record sequence mismatch")
    request_raw = record.get("requestJson")
    response_raw = record.get("responseJson")
    if not isinstance(request_raw, str) or not isinstance(response_raw, str):
        raise CapacityValidationError("gas RPC record raw JSON is missing")
    request_bytes = request_raw.encode()
    response_bytes = response_raw.encode()
    if (
        hashlib.sha256(request_bytes).hexdigest() != record.get("requestSha256")
        or hashlib.sha256(response_bytes).hexdigest() != record.get("responseSha256")
    ):
        raise CapacityValidationError("gas RPC raw JSON digest mismatch")
    request = _strict_json(request_bytes, "gas RPC request")
    response = _strict_json(response_bytes, "gas RPC response")
    expected_request = {
        "jsonrpc": "2.0",
        "id": expected_sequence,
        "method": record.get("method"),
        "params": record.get("params"),
    }
    if request != expected_request:
        raise CapacityValidationError("gas RPC request envelope differs from archived fields")
    if set(response) != {"jsonrpc", "id", "result"} or response.get("jsonrpc") != "2.0" or response.get(
        "id"
    ) != expected_sequence:
        raise CapacityValidationError("gas RPC response envelope is not a successful exact response")
    return response.get("result")


def _setup_rpc_record_result(
    record: Mapping[str, Any], expected_sequence: int
) -> Tuple[Any, int]:
    _exact(
        record,
        {
            "sequence",
            "method",
            "params",
            "requestJson",
            "requestSha256",
            "responseJson",
            "responseSha256",
            "plannedTransactionsCompleted",
        },
        "gas setup RPC record",
    )
    completed = _integer(
        record.get("plannedTransactionsCompleted"), "setup planned transaction marker"
    )
    base = {key: value for key, value in record.items() if key != "plannedTransactionsCompleted"}
    return _rpc_record_result(base, expected_sequence), completed


def _validate_setup_records(
    raw_records: Any,
    *,
    deployment_receipt: Mapping[str, Any],
    evidence: Mapping[str, Any],
    transactions: Sequence[Mapping[str, Any]],
) -> None:
    if not isinstance(raw_records, list):
        raise CapacityValidationError("rehearsal setup RPC records are missing")
    records = [_mapping(value, "rehearsal setup RPC") for value in raw_records]
    parsed: List[Tuple[Mapping[str, Any], Any, int]] = []
    previous_marker = 0
    for sequence, record in enumerate(records, 1):
        result, marker = _setup_rpc_record_result(record, sequence)
        if marker < previous_marker or marker > len(transactions):
            raise CapacityValidationError("setup RPC transaction markers are not monotonic")
        previous_marker = marker
        parsed.append((record, result, marker))

    intent = _mapping(deployment_receipt.get("deploymentIntent"), "Task10 deployment intent")
    deployer_raw = intent.get("signer")
    _address(deployer_raw, "Task10 deployment signer")
    expected_prefix = (
        ("anvil_impersonateAccount", [deployer_raw], 0),
        ("anvil_setBalance", [deployer_raw, hex(10**21)], 0),
    )
    cursor = 0

    def consume(method: str, params: List[Any], marker: int) -> Any:
        nonlocal cursor
        if cursor >= len(parsed):
            raise CapacityValidationError("rehearsal setup RPC stream is truncated")
        record, result, observed_marker = parsed[cursor]
        cursor += 1
        if (
            record.get("method") != method
            or record.get("params") != params
            or observed_marker != marker
        ):
            raise CapacityValidationError("rehearsal setup RPC order or parameters differ")
        return result

    for method, params, marker in expected_prefix:
        consume(method, params, marker)

    contracts = _mapping(deployment_receipt.get("contracts"), "shadow Task10 contracts")
    genesis = _address(
        _mapping(contracts.get("genesisEscrow"), "shadow GenesisEscrow").get("address"),
        "shadow GenesisEscrow",
    )

    payers = _mapping(evidence.get("payers"), "gas payers")
    payer_order: List[str] = []
    for role in ("deploymentSigner", "operational", "founder", "opener", "keeper"):
        address = _address(_mapping(payers.get(role), "gas payer").get("address"), "gas payer")
        if address not in payer_order:
            payer_order.append(address)
    for address in payer_order:
        consume("anvil_impersonateAccount", [address], 24)
        consume("anvil_setBalance", [address, hex(10**21)], 24)

    # Deposits are setup, not budgeted transactions.  They occur after the
    # open transaction and must exactly fill minRaise using distinct non-role
    # wallets under perWalletCap.
    genesis_policy = _mapping(deployment_receipt.get("genesisPolicy"), "Genesis policy")
    min_raise = _integer(genesis_policy.get("minRaise"), "minimum raise", 1)
    per_wallet = _integer(genesis_policy.get("perWalletCap"), "per-wallet cap", 1)
    remaining = min_raise
    depositors = set()
    forbidden = set(payer_order)
    forbidden.update(
        _address(value, "Task10 role")
        for value in _mapping(deployment_receipt.get("roles"), "Task10 roles").values()
    )
    while remaining:
        amount = min(remaining, per_wallet)
        amount -= amount % 500
        if amount == 0:
            raise CapacityValidationError("setup deposit plan cannot meet alignment")
        if cursor >= len(parsed):
            raise CapacityValidationError("setup deposit stream is truncated")
        send_record, send_result, marker = parsed[cursor]
        cursor += 1
        if send_record.get("method") != "eth_sendTransaction" or marker != 26:
            raise CapacityValidationError("setup deposit send marker is invalid")
        params = send_record.get("params")
        if not isinstance(params, list) or len(params) != 1:
            raise CapacityValidationError("setup deposit send params are invalid")
        tx = _mapping(params[0], "setup deposit transaction")
        if set(tx) != {"from", "to", "data", "value", "nonce"}:
            raise CapacityValidationError("setup deposit transaction fields are not exact")
        depositor = _address(tx.get("from"), "setup depositor")
        if (
            depositor in forbidden
            or depositor in depositors
            or _address(tx.get("to"), "setup deposit target") != genesis
            or tx.get("data") != "0x"
            or _hex_quantity(tx.get("value"), "setup deposit value") != amount
        ):
            raise CapacityValidationError("setup deposit is not isolated or exact")
        _hex_quantity(tx.get("nonce"), "setup deposit nonce")
        depositors.add(depositor)
        tx_hash = _hash(send_result, "setup deposit hash")
        receipt = _mapping(
            consume("eth_getTransactionReceipt", [tx_hash], 26), "setup deposit receipt"
        )
        if (
            _hash(receipt.get("transactionHash"), "setup deposit receipt hash") != tx_hash
            or _hex_quantity(receipt.get("status"), "setup deposit status") != 1
            or _address(receipt.get("from"), "setup deposit receipt sender") != depositor
            or _address(receipt.get("to"), "setup deposit receipt target") != genesis
        ):
            raise CapacityValidationError("setup deposit receipt does not prove success")
        remaining -= amount

    has_v2 = any(
        _mapping(route, "Task10 route").get("venue") == "v2"
        for route in deployment_receipt.get("routes", [])
    )
    timestamp_markers = [26, 27, 28] if has_v2 else [26]
    previous_timestamp = 0
    for marker in timestamp_markers:
        if cursor >= len(parsed):
            raise CapacityValidationError("setup timestamp stream is truncated")
        record = parsed[cursor][0]
        params = record.get("params")
        if not isinstance(params, list) or len(params) != 1:
            raise CapacityValidationError("setup timestamp params are invalid")
        timestamp = _integer(params[0], "setup timestamp", previous_timestamp + 1)
        consume("evm_setNextBlockTimestamp", [timestamp], marker)
        consume("evm_mine", [], marker)
        previous_timestamp = timestamp

    for index in range(10):
        action = "lifecycle:commitTranche:{}".format(index)
        matches = [tx for tx in transactions if tx.get("action") == action]
        if len(matches) != 1:
            raise CapacityValidationError("setup tranche marker cannot be derived")
        marker = _integer(matches[0].get("sequence"), "tranche sequence", 1)
        consume("anvil_mine", ["0x32"], marker)
        if cursor >= len(parsed):
            raise CapacityValidationError("setup tranche timestamp stream is truncated")
        params = parsed[cursor][0].get("params")
        if not isinstance(params, list) or len(params) != 1:
            raise CapacityValidationError("setup tranche timestamp params are invalid")
        timestamp = _integer(params[0], "setup tranche timestamp", previous_timestamp + 1)
        consume("evm_setNextBlockTimestamp", [timestamp], marker)
        consume("evm_mine", [], marker)
        previous_timestamp = timestamp
    if cursor != len(parsed):
        raise CapacityValidationError("rehearsal setup RPC stream contains unrecognized mutations")


def _rpc_tx_object(tx: Mapping[str, Any]) -> Dict[str, Any]:
    value = {
        "from": tx["from"],
        "data": tx["calldata"],
        "value": hex(_integer(tx["valueWei"], "RPC tx value")),
        "nonce": hex(_integer(tx["nonce"], "RPC tx nonce")),
    }
    if tx.get("contractCreation") is not True:
        value["to"] = tx["to"]
    return value


def _node_interface_l1_calldata(tx: Mapping[str, Any]) -> str:
    target = ZERO_ADDRESS if tx.get("contractCreation") is True else _address(tx.get("to"), "poster target")
    payload = _hex_bytes(tx.get("pricingCalldata"), "poster pricing calldata")
    padding = bytes((-len(payload)) % 32)
    encoded = b"".join(
        (
            _selector("gasEstimateL1Component(address,bool,bytes)"),
            bytes(12) + bytes.fromhex(target[2:]),
            (1 if tx.get("contractCreation") is True else 0).to_bytes(32, "big"),
            (96).to_bytes(32, "big"),
            len(payload).to_bytes(32, "big"),
            payload,
            padding,
        )
    )
    return "0x" + encoded.hex()


def _validate_rehearsal_archive(
    archive: Mapping[str, Any],
    *,
    evidence: Mapping[str, Any],
    transactions: Sequence[Mapping[str, Any]],
    payer_addresses: Mapping[str, str],
    deployment_receipt_sha256: str,
    deployment_receipt: Mapping[str, Any],
    shadow_deployment_receipt_sha256: str,
    shadow_deployment_receipt: Mapping[str, Any],
) -> None:
    _exact(
        archive,
        {
            "archiveType",
            "schemaVersion",
            "status",
            "source",
            "chainId",
            "lifecycleChainId",
            "targetDeploymentReceiptSha256",
            "shadowDeploymentReceiptSha256",
            "targetDeploymentTransactionCount",
            "lifecycleTransactionCount",
            "shadowLifecycleBinding",
            "targetDeployment",
            "shadowLifecycle",
        },
        "stateful gas rehearsal archive",
    )
    if (
        archive.get("archiveType") != "metf.phase0.stateful-operational-gas-rehearsal-rpc"
        or archive.get("schemaVersion") != 1
        or archive.get("status") != "PASS"
        or archive.get("source")
        != "exact-target-deployment-plus-gas-only-shadow-lifecycle-rpc"
        or archive.get("chainId") != 4663
        or archive.get("lifecycleChainId") != LIFECYCLE_REHEARSAL_CHAIN_ID
        or archive.get("targetDeploymentReceiptSha256") != deployment_receipt_sha256
        or archive.get("shadowDeploymentReceiptSha256") != shadow_deployment_receipt_sha256
        or archive.get("targetDeploymentTransactionCount") != 24
        or archive.get("lifecycleTransactionCount") != len(transactions) - 24
    ):
        raise CapacityValidationError("stateful rehearsal archive header mismatch")
    if archive.get("shadowLifecycleBinding") != evidence.get("shadowLifecycleBinding"):
        raise CapacityValidationError("shadow lifecycle binding differs from gas evidence")

    target_section = _mapping(archive.get("targetDeployment"), "target deployment RPC section")
    shadow_section = _mapping(archive.get("shadowLifecycle"), "shadow lifecycle RPC section")
    _exact(target_section, {"setupRecords", "records"}, "target deployment RPC section")
    _exact(shadow_section, {"setupRecords", "records"}, "shadow lifecycle RPC section")
    target_setup = target_section.get("setupRecords")
    if not isinstance(target_setup, list) or len(target_setup) != 2:
        raise CapacityValidationError("target Task10 setup RPC records are not exact")
    target_intent = _mapping(
        deployment_receipt.get("deploymentIntent"), "target deployment intent"
    )
    deployer_raw = target_intent.get("signer")
    _address(deployer_raw, "target deployment signer")
    for sequence, (raw, method, params) in enumerate(
        zip(
            target_setup,
            ("anvil_impersonateAccount", "anvil_setBalance"),
            ([deployer_raw], [deployer_raw, hex(10**21)]),
        ),
        1,
    ):
        record = _mapping(raw, "target setup RPC")
        _result, marker = _setup_rpc_record_result(record, sequence)
        if record.get("method") != method or record.get("params") != params or marker != 0:
            raise CapacityValidationError("target Task10 setup RPC differs")
    _validate_setup_records(
        shadow_section.get("setupRecords"),
        deployment_receipt=shadow_deployment_receipt,
        evidence=evidence,
        transactions=transactions,
    )

    def validate_chain(records: Sequence[Any]) -> int:
        if not records:
            raise CapacityValidationError("rehearsal RPC records are empty")
        chain_record = _mapping(records[0], "rehearsal chain RPC")
        if chain_record.get("method") != "eth_chainId" or chain_record.get("params") != []:
            raise CapacityValidationError("rehearsal chain RPC request mismatch")
        if _hex_quantity(_rpc_record_result(chain_record, 1), "rehearsal chainId") != 4663:
            raise CapacityValidationError("rehearsal RPC chainId mismatch")
        return 1

    def consume_task10_tail(
        records: Sequence[Any],
        cursor: int,
        expected_call: Mapping[str, Any],
        tx_hash: str,
        receipt: Mapping[str, Any],
        previous_block: int,
        previous_hash: str,
    ) -> Tuple[int, int, str]:
        raw_record = _mapping(records[cursor], "Task10 raw transaction RPC")
        cursor += 1
        if raw_record.get("method") != "eth_getRawTransactionByHash" or raw_record.get(
            "params"
        ) != [tx_hash]:
            raise CapacityValidationError("Task10 raw transaction request mismatch")
        raw_hex = _rpc_record_result(raw_record, cursor)
        _validate_task10_raw_transaction(raw_hex, tx_hash, expected_call)

        transaction_record = _mapping(records[cursor], "Task10 transaction RPC")
        cursor += 1
        if transaction_record.get("method") != "eth_getTransactionByHash" or transaction_record.get(
            "params"
        ) != [tx_hash]:
            raise CapacityValidationError("Task10 transaction request mismatch")
        transaction = _mapping(
            _rpc_record_result(transaction_record, cursor), "Task10 transaction result"
        )
        expected_to = expected_call.get("to")
        observed_to = transaction.get("to")
        receipt_block = _hex_quantity(receipt.get("blockNumber"), "Task10 receipt block")
        receipt_hash = _hash(receipt.get("blockHash"), "Task10 receipt block hash")
        if (
            _hash(transaction.get("hash"), "Task10 transaction hash") != tx_hash
            or _address(transaction.get("from"), "Task10 transaction from")
            != _address(expected_call.get("from"), "Task10 expected from")
            or (
                expected_to is None
                and observed_to is not None
                or expected_to is not None
                and _address(observed_to, "Task10 transaction to")
                != _address(expected_to, "Task10 expected to")
            )
            or transaction.get("input") != expected_call.get("data")
            or _hex_quantity(transaction.get("value"), "Task10 transaction value")
            != _hex_quantity(expected_call.get("value"), "Task10 expected value")
            or _hex_quantity(transaction.get("nonce"), "Task10 transaction nonce")
            != _hex_quantity(expected_call.get("nonce"), "Task10 expected nonce")
            or _hex_quantity(transaction.get("chainId"), "Task10 transaction chainId") != 4663
            or transaction.get("type") != "0x2"
            or _hash(transaction.get("blockHash"), "Task10 transaction block hash")
            != receipt_hash
            or _hex_quantity(transaction.get("blockNumber"), "Task10 transaction block")
            != receipt_block
            or _hex_quantity(transaction.get("transactionIndex"), "Task10 transaction index")
            != 0
        ):
            raise CapacityValidationError("Task10 queried transaction differs from exact call")

        block_record = _mapping(records[cursor], "Task10 block RPC")
        cursor += 1
        if block_record.get("method") != "eth_getBlockByHash" or block_record.get("params") != [
            receipt_hash,
            False,
        ]:
            raise CapacityValidationError("Task10 block request mismatch")
        block = _mapping(_rpc_record_result(block_record, cursor), "Task10 block result")
        if (
            receipt_block != previous_block + 1
            or _hash(block.get("hash"), "Task10 block hash") != receipt_hash
            or _hash(block.get("parentHash"), "Task10 parent hash") != previous_hash
            or _hex_quantity(block.get("number"), "Task10 block number") != receipt_block
            or block.get("transactions") != [tx_hash]
            or _hex_quantity(block.get("gasUsed"), "Task10 block gas used")
            != _hex_quantity(receipt.get("gasUsed"), "Task10 receipt gas used")
        ):
            raise CapacityValidationError("Task10 block chain semantics mismatch")
        return cursor, receipt_block, receipt_hash

    def validate_evidence_rows(
        records: Sequence[Any],
        cursor: int,
        rows: Sequence[Mapping[str, Any]],
        previous_block: int,
        previous_hash: str,
        *,
        task10_tail: bool,
    ) -> Tuple[int, int, str]:
        for tx in rows:
            estimate_record = _mapping(records[cursor], "rehearsal estimate RPC")
            cursor += 1
            expected_call = _rpc_tx_object(tx)
            if estimate_record.get("method") != "eth_estimateGas" or estimate_record.get("params") != [
                expected_call
            ]:
                raise CapacityValidationError("stateful eth_estimateGas request differs from exact tx")
            estimate = _hex_quantity(
                _rpc_record_result(estimate_record, cursor), "stateful eth_estimateGas result"
            )
            if estimate != _integer(
                tx.get("ethEstimateGasUnits"), "evidence estimate gas", 1
            ) or estimate_record.get("responseSha256") != tx.get("estimateGasEvidenceSha256"):
                raise CapacityValidationError("stateful eth_estimateGas evidence mismatch")

            send_record = _mapping(records[cursor], "rehearsal send RPC")
            cursor += 1
            expected_send = (
                expected_call
                if task10_tail
                else {**expected_call, "gas": hex(estimate * 2)}
            )
            if send_record.get("method") != "eth_sendTransaction" or send_record.get("params") != [
                expected_send
            ]:
                raise CapacityValidationError("stateful rehearsal send request differs from exact tx")
            tx_hash = _hash(_rpc_record_result(send_record, cursor), "rehearsal tx hash")

            receipt_record = _mapping(records[cursor], "rehearsal receipt RPC")
            cursor += 1
            if receipt_record.get("method") != "eth_getTransactionReceipt" or receipt_record.get(
                "params"
            ) != [tx_hash]:
                raise CapacityValidationError("stateful rehearsal receipt request mismatch")
            receipt = _mapping(_rpc_record_result(receipt_record, cursor), "rehearsal transaction receipt")
            block_number = _hex_quantity(receipt.get("blockNumber"), "rehearsal receipt block")
            receipt_to = receipt.get("to")
            expected_to = None if tx.get("contractCreation") is True else tx.get("to")
            if (
                _hash(receipt.get("transactionHash"), "rehearsal receipt tx hash") != tx_hash
                or _hex_quantity(receipt.get("status"), "rehearsal receipt status") != 1
                or _hex_quantity(receipt.get("gasUsed"), "rehearsal receipt gas")
                != _integer(tx.get("l2ReplayGasUnits"), "evidence replay gas", 1)
                or _address(receipt.get("from"), "rehearsal receipt from")
                != _address(tx.get("from"), "tx from")
                or (
                    expected_to is None
                    and receipt_to is not None
                    or expected_to is not None
                    and _address(receipt_to, "rehearsal receipt to") != _address(expected_to, "tx to")
                )
                or block_number <= previous_block
                or receipt_record.get("responseSha256") != tx.get("rehearsalEvidenceSha256")
            ):
                raise CapacityValidationError("stateful rehearsal receipt does not prove exact successful tx")
            if task10_tail:
                cursor, previous_block, previous_hash = consume_task10_tail(
                    records,
                    cursor,
                    expected_call,
                    tx_hash,
                    receipt,
                    previous_block,
                    previous_hash,
                )
            else:
                previous_block = block_number
                previous_hash = _hash(receipt.get("blockHash"), "lifecycle receipt block hash")
        return cursor, previous_block, previous_hash

    target_records = target_section.get("records")
    target_route = _mapping(deployment_receipt.get("routeCandidate"), "target route candidate")
    target_start_block = _integer(target_route.get("snapshotBlock"), "target snapshot block", 1)
    target_start_hash = _hash(target_route.get("snapshotBlockHash"), "target snapshot hash")
    if not isinstance(target_records, list) or len(target_records) != 145:
        raise CapacityValidationError("target deployment RPC record count mismatch")
    cursor = validate_chain(target_records)
    cursor, _, _ = validate_evidence_rows(
        target_records,
        cursor,
        transactions[:24],
        target_start_block,
        target_start_hash,
        task10_tail=True,
    )
    if cursor != len(target_records):
        raise CapacityValidationError("target deployment RPC stream has trailing records")

    shadow_records = shadow_section.get("records")
    expected_shadow_count = 145 + 3 * (len(transactions) - 24)
    if not isinstance(shadow_records, list) or len(shadow_records) != expected_shadow_count:
        raise CapacityValidationError("shadow lifecycle RPC record count mismatch")
    cursor = validate_chain(shadow_records)
    shadow_plan = _task10_expected_transactions(shadow_deployment_receipt)
    shadow_intent = _mapping(shadow_deployment_receipt.get("deploymentIntent"), "shadow deployment intent")
    shadow_signer = _address(shadow_intent.get("signer"), "shadow deployment signer")
    shadow_nonce = _integer(shadow_intent.get("nonce"), "shadow deployment nonce")
    shadow_factory = _address(
        _mapping(shadow_deployment_receipt.get("deploymentFactory"), "shadow factory").get("address"),
        "shadow factory",
    )
    shadow_route = _mapping(
        shadow_deployment_receipt.get("routeCandidate"), "shadow route candidate"
    )
    previous_block = _integer(shadow_route.get("snapshotBlock"), "shadow snapshot block", 1)
    previous_hash = _hash(shadow_route.get("snapshotBlockHash"), "shadow snapshot hash")
    for index, expected in enumerate(shadow_plan):
        estimate_record = _mapping(shadow_records[cursor], "shadow deployment estimate RPC")
        cursor += 1
        params = estimate_record.get("params")
        if not isinstance(params, list) or len(params) != 1:
            raise CapacityValidationError("shadow deployment estimate params are invalid")
        expected_call = _mapping(params[0], "shadow deployment call")
        expected_target = None if index == 0 else shadow_factory
        expected_fields = {"from", "data", "value", "nonce"}
        if expected_target is not None:
            expected_fields.add("to")
        _exact(expected_call, expected_fields, "shadow deployment call")
        if (
            estimate_record.get("method") != "eth_estimateGas"
            or _address(expected_call.get("from"), "shadow deployment from") != shadow_signer
            or _hex_quantity(expected_call.get("nonce"), "shadow deployment nonce")
            != shadow_nonce + index
            or _hex_quantity(expected_call.get("value"), "shadow deployment value") != 0
            or (
                expected_target is None
                and expected_call.get("to") is not None
                or expected_target is not None
                and _address(expected_call.get("to"), "shadow deployment to")
                != expected_target
            )
        ):
            raise CapacityValidationError("shadow deployment call domain mismatch")
        raw_calldata = _hex_bytes(expected_call.get("data"), "shadow deployment calldata")
        _validate_task10_deployment_calldata(
            raw_calldata, expected, is_factory_creation=index == 0
        )
        estimate = _hex_quantity(
            _rpc_record_result(estimate_record, cursor), "stateful eth_estimateGas result"
        )
        if estimate <= 0:
            raise CapacityValidationError("shadow deployment estimate is zero")

        send_record = _mapping(shadow_records[cursor], "shadow deployment send RPC")
        cursor += 1
        if send_record.get("method") != "eth_sendTransaction" or send_record.get("params") != [expected_call]:
            raise CapacityValidationError("shadow deployment send request differs")
        tx_hash = _hash(_rpc_record_result(send_record, cursor), "rehearsal tx hash")

        receipt_record = _mapping(shadow_records[cursor], "shadow deployment receipt RPC")
        cursor += 1
        if receipt_record.get("method") != "eth_getTransactionReceipt" or receipt_record.get("params") != [
            tx_hash
        ]:
            raise CapacityValidationError("stateful rehearsal receipt request mismatch")
        receipt = _mapping(_rpc_record_result(receipt_record, cursor), "rehearsal transaction receipt")
        block_number = _hex_quantity(receipt.get("blockNumber"), "rehearsal receipt block")
        receipt_to = receipt.get("to")
        if (
            _hash(receipt.get("transactionHash"), "rehearsal receipt tx hash") != tx_hash
            or _hex_quantity(receipt.get("status"), "rehearsal receipt status") != 1
            or not 0 < _hex_quantity(receipt.get("gasUsed"), "rehearsal receipt gas") <= estimate
            or _address(receipt.get("from"), "rehearsal receipt from") != shadow_signer
            or (
                expected_target is None
                and receipt_to is not None
                or expected_target is not None
                and _address(receipt_to, "rehearsal receipt to") != expected_target
            )
        ):
            raise CapacityValidationError("stateful rehearsal receipt does not prove exact successful tx")
        cursor, previous_block, previous_hash = consume_task10_tail(
            shadow_records,
            cursor,
            expected_call,
            tx_hash,
            receipt,
            previous_block,
            previous_hash,
        )
    cursor, _, _ = validate_evidence_rows(
        shadow_records,
        cursor,
        transactions[24:],
        previous_block,
        previous_hash,
        task10_tail=False,
    )
    if cursor != len(shadow_records):
        raise CapacityValidationError("shadow lifecycle RPC stream has trailing records")


def _validate_orbit_archive(
    archive: Mapping[str, Any],
    *,
    evidence: Mapping[str, Any],
    transactions: Sequence[Mapping[str, Any]],
    payer_addresses: Mapping[str, str],
    payer_start_nonces: Mapping[str, int],
    pricing: Mapping[str, Any],
    target_deployment: Mapping[str, Any],
    shadow_deployment: Mapping[str, Any],
) -> None:
    _exact(
        archive,
        {
            "archiveType",
            "schemaVersion",
            "status",
            "source",
            "chainId",
            "rpcUrl",
            "transactionCount",
            "records",
        },
        "Orbit gas RPC archive",
    )
    unique_payers = ("deploymentSigner", "founder", "opener", "keeper")
    expected_records = 3 + len(unique_payers) + len(transactions)
    if (
        archive.get("archiveType") != "metf.phase0.orbit-operational-gas-pricing-rpc"
        or archive.get("schemaVersion") != 1
        or archive.get("status") != "PASS"
        or archive.get("source") != "robinhood-mainnet-node-interface"
        or archive.get("chainId") != 4663
        or archive.get("rpcUrl") != "https://rpc.mainnet.chain.robinhood.com"
        or archive.get("transactionCount") != len(transactions)
    ):
        raise CapacityValidationError("Orbit pricing archive header mismatch")
    records = archive.get("records")
    if not isinstance(records, list) or len(records) != expected_records:
        raise CapacityValidationError("Orbit pricing archive record count mismatch")
    cursor = 0
    chain_record = _mapping(records[cursor], "Orbit chain RPC")
    cursor += 1
    if chain_record.get("method") != "eth_chainId" or chain_record.get("params") != []:
        raise CapacityValidationError("Orbit chain RPC request mismatch")
    if _hex_quantity(_rpc_record_result(chain_record, cursor), "Orbit chainId") != 4663:
        raise CapacityValidationError("Orbit RPC chainId mismatch")

    block_record = _mapping(records[cursor], "Orbit pricing block RPC")
    cursor += 1
    if block_record.get("method") != "eth_getBlockByNumber" or block_record.get("params") != [
        "finalized",
        False,
    ]:
        raise CapacityValidationError("Orbit pricing block request is not finalized-block capture")
    block = _mapping(_rpc_record_result(block_record, cursor), "Orbit pricing block")
    if (
        _hex_quantity(block.get("number"), "Orbit pricing block number")
        != _integer(pricing.get("pricingBlockNumber"), "pricing block")
        or _hash(block.get("hash"), "Orbit pricing block hash")
        != _hash(pricing.get("pricingBlockHash"), "pricing hash")
        or _hex_quantity(block.get("timestamp"), "Orbit pricing timestamp")
        != _integer(pricing.get("pricingBlockTimestamp"), "pricing timestamp")
        or _hex_quantity(block.get("baseFeePerGas"), "Orbit block base fee")
        != _integer(pricing.get("blockBaseFeePerGasWei"), "pricing block base fee", 1)
    ):
        raise CapacityValidationError("Orbit pricing block response mismatch")

    gas_price_record = _mapping(records[cursor], "Orbit gas-price RPC")
    cursor += 1
    if gas_price_record.get("method") != "eth_gasPrice" or gas_price_record.get("params") != []:
        raise CapacityValidationError("Orbit eth_gasPrice request mismatch")
    if _hex_quantity(_rpc_record_result(gas_price_record, cursor), "Orbit eth_gasPrice") != _integer(
        pricing.get("ethGasPriceWei"), "pricing eth_gasPrice", 1
    ):
        raise CapacityValidationError("Orbit eth_gasPrice response mismatch")

    block_hash = _hash(pricing.get("pricingBlockHash"), "pricing block hash")
    for role in unique_payers:
        nonce_record = _mapping(records[cursor], "Orbit nonce RPC")
        cursor += 1
        address = payer_addresses[role]
        if nonce_record.get("method") != "eth_getTransactionCount" or nonce_record.get("params") != [
            address,
            {"blockHash": block_hash},
        ]:
            raise CapacityValidationError("Orbit payer nonce request mismatch")
        observed = _hex_quantity(_rpc_record_result(nonce_record, cursor), "Orbit payer nonce")
        expected = (
            payer_start_nonces["deploymentSigner"]
            if role == "deploymentSigner"
            else payer_start_nonces[role]
        )
        if observed != expected:
            raise CapacityValidationError("Orbit payer start nonce differs from gas plan")

    expected_node_base = _integer(pricing.get("nodeInterfaceBaseFeeWei"), "NodeInterface base fee", 1)
    expected_l1_base = _integer(pricing.get("l1BaseFeeEstimateWei"), "L1 base fee estimate")
    for tx in transactions:
        poster_record = _mapping(records[cursor], "Orbit poster RPC")
        cursor += 1
        pricing_tx = dict(tx)
        if tx.get("phase") == "LIFECYCLE":
            target_contracts = _mapping(
                target_deployment.get("contracts"), "target deployment contracts"
            )
            shadow_contracts = _mapping(
                shadow_deployment.get("contracts"), "shadow deployment contracts"
            )
            for key in ("genesisEscrow", "liquiditySeedEscrow"):
                target_address = _address(
                    _mapping(target_contracts.get(key), key).get("address"), key
                )
                shadow_address = _address(
                    _mapping(shadow_contracts.get(key), key).get("address"), key
                )
                if _address(tx.get("to"), "shadow lifecycle target") == shadow_address:
                    pricing_tx["to"] = target_address
        call = {
            "from": tx.get("from"),
            "to": NODE_INTERFACE,
            "data": _node_interface_l1_calldata(pricing_tx),
            "value": hex(_integer(tx.get("valueWei"), "poster tx value")),
        }
        if poster_record.get("method") != "eth_call" or poster_record.get("params") != [
            call,
            {"blockHash": block_hash},
        ]:
            raise CapacityValidationError("NodeInterface poster request differs from exact pricing calldata")
        raw = _hex_bytes(_rpc_record_result(poster_record, cursor), "NodeInterface tuple")
        if len(raw) != 96:
            raise CapacityValidationError("NodeInterface response is not the exact three-word tuple")
        poster_units = int.from_bytes(raw[:32], "big")
        node_base = int.from_bytes(raw[32:64], "big")
        l1_base = int.from_bytes(raw[64:96], "big")
        if (
            poster_units != _integer(tx.get("posterGasUnits"), "poster gas units")
            or node_base != expected_node_base
            or l1_base != expected_l1_base
            or poster_record.get("responseSha256") != tx.get("posterEvidenceSha256")
        ):
            raise CapacityValidationError("NodeInterface tuple differs from bound gas evidence")


def validate_founder_gas_evidence(
    evidence: Mapping[str, Any],
    *,
    stateful_rehearsal_archive: Mapping[str, Any],
    orbit_rpc_archive: Mapping[str, Any],
    deployment_receipt: Mapping[str, Any],
    deployment_receipt_sha256: str,
    shadow_deployment_receipt: Mapping[str, Any],
    shadow_deployment_receipt_sha256: str,
    snapshot_block: int,
    snapshot_hash: str,
    snapshot_timestamp: int,
    policy: CapacityPolicy,
) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    """Validate the exact role-bound 24-deploy + 24/26-lifecycle gas plan.

    The evidence is produced by the full stateful rehearsal.  Task13 derives
    every count, calldata boundary and budget component again; it never accepts
    an authored total or a `gasleft`/`block.basefee` proxy.
    """

    _exact(evidence, GAS_EVIDENCE_FIELDS, "operational gas evidence")
    if (
        evidence.get("evidenceType") != "metf.phase0.configured-operational-gas-evidence"
        or evidence.get("schemaVersion") != 1
        or evidence.get("status") != "PASS"
        or evidence.get("source")
        != "exact-target-deployment-plus-gas-only-shadow-lifecycle-and-pinned-orbit-rpc"
        or evidence.get("chainId") != 4663
        or evidence.get("lifecycleChainId") != LIFECYCLE_REHEARSAL_CHAIN_ID
    ):
        raise CapacityValidationError("operational gas evidence is not a PASS evidence bundle")
    if (
        evidence.get("snapshotBlock") != snapshot_block
        or _hash(evidence.get("snapshotBlockHash"), "gas snapshot hash") != snapshot_hash
        or evidence.get("snapshotTimestamp") != snapshot_timestamp
        or evidence.get("deploymentReceiptSha256") != deployment_receipt_sha256
    ):
        raise CapacityValidationError("operational gas evidence snapshot/artifact binding mismatch")
    archive_references = {}
    for key in ("statefulRehearsalArchive", "orbitRpcArchive"):
        value = _mapping(evidence.get(key), "gas evidence {}".format(key))
        _exact(value, {"file", "sha256"}, "gas evidence {}".format(key))
        if not isinstance(value.get("file"), str) or not value.get("file") or SHA_RE.fullmatch(
            str(value.get("sha256"))
        ) is None:
            raise CapacityValidationError("operational gas archive reference is invalid")
        archive_references[key] = dict(value)

    intent = _mapping(deployment_receipt.get("deploymentIntent"), "Task10 deployment intent")
    roles = _mapping(deployment_receipt.get("roles"), "Task10 roles")
    deployment_signer = _address(intent.get("signer"), "Task10 deployment signer")
    deployment_nonce = _integer(intent.get("nonce"), "Task10 deployment nonce")
    expected_payer_addresses = {
        "deploymentSigner": deployment_signer,
        "operational": deployment_signer,
        "founder": _address(roles.get("founder"), "Task10 Founder"),
        "opener": _address(roles.get("opener"), "Task10 opener"),
        "keeper": _address(roles.get("keeper"), "Task10 keeper"),
    }
    payers_raw = _mapping(evidence.get("payers"), "gas evidence payers")
    _exact(payers_raw, set(expected_payer_addresses), "gas evidence payers")
    payer_addresses: Dict[str, str] = {}
    payer_start_nonces: Dict[str, int] = {}
    for role, expected_address in expected_payer_addresses.items():
        payer = _mapping(payers_raw.get(role), "gas payer {}".format(role))
        _exact(payer, GAS_PAYER_FIELDS, "gas payer {}".format(role))
        address = _address(payer.get("address"), "gas payer {} address".format(role))
        start = _integer(payer.get("startNonce"), "gas payer {} nonce".format(role))
        if address != expected_address:
            raise CapacityValidationError("gas payer role/address differs from Task10")
        payer_addresses[role] = address
        payer_start_nonces[role] = start
    if (
        payer_start_nonces["deploymentSigner"] != deployment_nonce
        or payer_start_nonces["operational"] != deployment_nonce + 24
    ):
        raise CapacityValidationError("deployment/operational payer nonce plan differs from Task10")

    pricing = _mapping(evidence.get("pricing"), "gas pricing")
    _exact(pricing, GAS_PRICING_FIELDS, "gas pricing")
    if (
        pricing.get("rpcUrl") != "https://rpc.mainnet.chain.robinhood.com"
        or _address(pricing.get("nodeInterface"), "NodeInterface") != NODE_INTERFACE
        or pricing.get("pricingBlockTag") != "finalized"
    ):
        raise CapacityValidationError("gas pricing is not Robinhood mainnet NodeInterface evidence")
    pricing_block = _integer(pricing.get("pricingBlockNumber"), "gas pricing block", snapshot_block)
    pricing_hash = _hash(pricing.get("pricingBlockHash"), "gas pricing block hash")
    pricing_timestamp = _integer(
        pricing.get("pricingBlockTimestamp"), "gas pricing block timestamp", snapshot_timestamp
    )
    if pricing_timestamp > snapshot_timestamp + policy.freshness_seconds:
        raise CapacityValidationError("gas pricing head is outside receipt freshness")
    observed_gas_price = _integer(pricing.get("ethGasPriceWei"), "eth_gasPrice", 1)
    block_base_fee = _integer(pricing.get("blockBaseFeePerGasWei"), "block base fee", 1)
    gas_price = _integer(
        pricing.get("configuredL2GasPriceWei"), "configured L2 gas price", 1
    )
    node_base_fee = _integer(pricing.get("nodeInterfaceBaseFeeWei"), "NodeInterface base fee", 1)
    l1_base_fee = _integer(pricing.get("l1BaseFeeEstimateWei"), "L1 base fee estimate")
    if gas_price != max(observed_gas_price, block_base_fee):
        raise CapacityValidationError("configured L2 gas price is not the conservative maximum")

    deployment_plan = _task10_expected_transactions(deployment_receipt)
    routes = deployment_receipt.get("routes")
    if not isinstance(routes, list) or len(routes) != 5:
        raise CapacityValidationError("Task10 routes missing from gas plan")
    has_v2_routes = any(_mapping(route, "Task10 gas route").get("venue") == "v2" for route in routes)
    lifecycle_plan = _expected_lifecycle_actions(has_v2_routes)
    lifecycle_count = 26 if has_v2_routes else 24
    total_count = 24 + lifecycle_count
    if len(deployment_plan) != 24 or len(lifecycle_plan) != lifecycle_count:
        raise CapacityValidationError("internal operational gas plan count is inconsistent")
    if (
        evidence.get("deploymentTransactionCount") != 24
        or evidence.get("lifecycleTransactionCount") != lifecycle_count
        or evidence.get("transactionCount") != total_count
    ):
        raise CapacityValidationError("operational gas evidence transaction counts are not exact")
    transactions = evidence.get("transactions")
    if not isinstance(transactions, list) or len(transactions) != total_count:
        raise CapacityValidationError("operational gas evidence transaction array has the wrong count")

    contracts = _mapping(deployment_receipt.get("contracts"), "target Task10 contracts")
    target_genesis = _address(
        _mapping(contracts.get("genesisEscrow"), "target GenesisEscrow").get("address"),
        "target GenesisEscrow",
    )
    shadow_contracts = _mapping(shadow_deployment_receipt.get("contracts"), "shadow Task10 contracts")
    genesis = _address(
        _mapping(shadow_contracts.get("genesisEscrow"), "shadow GenesisEscrow").get("address"),
        "shadow GenesisEscrow",
    )
    seed = _address(
        _mapping(shadow_contracts.get("liquiditySeedEscrow"), "shadow LiquiditySeedEscrow").get("address"),
        "shadow LiquiditySeedEscrow",
    )
    factory = _address(
        _mapping(deployment_receipt.get("deploymentFactory"), "deploymentFactory").get("address"),
        "deploymentFactory",
    )
    founder_notional = _integer(
        deployment_receipt.get("requiredFounderNotional"), "required Founder notional", 1
    )
    total_l2_units = 0
    total_poster_units = 0
    normalized_transactions = []
    payer_transaction_counts = {role: 0 for role in payer_addresses}
    payer_gas = {
        role: {"l2": 0, "poster": 0, "transactions": 0} for role in payer_addresses
    }
    for index, raw_value in enumerate(transactions):
        tx = _mapping(raw_value, "operational gas transaction")
        _exact(tx, GAS_TRANSACTION_FIELDS, "operational gas transaction")
        sequence = index + 1
        if tx.get("sequence") != sequence:
            raise CapacityValidationError("operational gas transaction sequence mismatch")
        payer_role = "deploymentSigner" if index < 24 else lifecycle_plan[index - 24][4]
        payer_address = payer_addresses[payer_role]
        if _address(tx.get("from"), "gas tx from") != payer_address:
            raise CapacityValidationError("operational gas transaction payer mismatch")
        nonce = _integer(tx.get("nonce"), "gas tx nonce")
        expected_nonce = payer_start_nonces[payer_role] + payer_transaction_counts[payer_role]
        if nonce != expected_nonce:
            raise CapacityValidationError("operational gas nonces are not contiguous per payer")
        payer_transaction_counts[payer_role] += 1
        to = _address(tx.get("to"), "gas tx to", allow_zero=True)
        value_wei = _integer(tx.get("valueWei"), "gas tx value")
        calldata = _hex_bytes(tx.get("calldata"), "gas tx calldata")
        pricing_calldata = _hex_bytes(tx.get("pricingCalldata"), "gas pricing calldata")
        if hashlib.sha256(calldata).hexdigest() != tx.get("calldataSha256") or hashlib.sha256(
            pricing_calldata
        ).hexdigest() != tx.get("pricingCalldataSha256"):
            raise CapacityValidationError("operational gas calldata SHA-256 binding mismatch")
        for key in (
            "rehearsalEvidenceSha256",
            "estimateGasEvidenceSha256",
            "posterEvidenceSha256",
        ):
            if not isinstance(tx.get(key), str) or SHA_RE.fullmatch(str(tx.get(key))) is None:
                raise CapacityValidationError("operational gas RPC evidence binding is invalid")

        if index < 24:
            expected = deployment_plan[index]
            if (
                tx.get("phase") != "DEPLOYMENT"
                or tx.get("action") != expected.action
                or tx.get("calldataMode") != "EXACT"
                or pricing_calldata != calldata
                or value_wei != 0
            ):
                raise CapacityValidationError("deployment gas transaction metadata mismatch")
            creation = index == 0
            if tx.get("contractCreation") is not creation or to != (ZERO_ADDRESS if creation else factory):
                raise CapacityValidationError("deployment gas transaction target mismatch")
            _validate_task10_deployment_calldata(calldata, expected, is_factory_creation=creation)
        else:
            action, target_role, expected_length, mode, _payer_role = lifecycle_plan[index - 24]
            expected_target = genesis if target_role == "genesis" else seed
            if (
                tx.get("phase") != "LIFECYCLE"
                or tx.get("action") != action
                or tx.get("calldataMode") != mode
                or tx.get("contractCreation") is not False
                or to != expected_target
                or len(calldata) != expected_length
                or len(pricing_calldata) != expected_length
                or calldata[:4] != _lifecycle_selector(action)
                or pricing_calldata[:4] != _lifecycle_selector(action)
            ):
                raise CapacityValidationError("lifecycle gas transaction calldata/target mismatch")
            expected_value = founder_notional if action == "lifecycle:fund" else 0
            if value_wei != expected_value:
                raise CapacityValidationError("lifecycle gas transaction value mismatch")
            _validate_runtime_pricing_calldata(action, calldata, pricing_calldata, mode)

        replay_units = _integer(tx.get("l2ReplayGasUnits"), "stateful replay gas", 1)
        estimate_units = _integer(tx.get("ethEstimateGasUnits"), "eth_estimateGas", 1)
        budgeted_units = _integer(tx.get("budgetedL2ExecutionGasUnits"), "budgeted L2 gas", 1)
        poster_units = _integer(tx.get("posterGasUnits"), "NodeInterface poster gas")
        if budgeted_units != max(replay_units, estimate_units):
            raise CapacityValidationError("budgeted L2 gas is not max(replay, eth_estimateGas)")
        if budgeted_units > policy.maximum_transaction_execution_gas_units:
            raise CapacityValidationError("operational transaction exceeds configured execution gas guard")
        total_l2_units += budgeted_units
        total_poster_units += poster_units
        payer_gas[payer_role]["l2"] += budgeted_units
        payer_gas[payer_role]["poster"] += poster_units
        payer_gas[payer_role]["transactions"] += 1
        normalized_transactions.append(
            {
                "sequence": sequence,
                "phase": tx.get("phase"),
                "action": tx.get("action"),
                "payerRole": payer_role,
                "payer": payer_address,
                "nonce": str(nonce),
                "calldataMode": tx.get("calldataMode"),
                "calldataSha256": tx.get("calldataSha256"),
                "pricingCalldataSha256": tx.get("pricingCalldataSha256"),
                "l2ReplayGasUnits": str(replay_units),
                "ethEstimateGasUnits": str(estimate_units),
                "budgetedL2ExecutionGasUnits": str(budgeted_units),
                "posterGasUnits": str(poster_units),
            }
        )

    shadow_binding = _validate_shadow_lifecycle_binding(
        evidence.get("shadowLifecycleBinding"),
        target_receipt=deployment_receipt,
        shadow_receipt=shadow_deployment_receipt,
        target_receipt_sha256=deployment_receipt_sha256,
        shadow_receipt_sha256=shadow_deployment_receipt_sha256,
        transactions=[_mapping(value, "gas transaction") for value in transactions],
    )

    _validate_rehearsal_archive(
        stateful_rehearsal_archive,
        evidence=evidence,
        transactions=[_mapping(value, "gas transaction") for value in transactions],
        payer_addresses=payer_addresses,
        deployment_receipt_sha256=deployment_receipt_sha256,
        deployment_receipt=deployment_receipt,
        shadow_deployment_receipt_sha256=shadow_deployment_receipt_sha256,
        shadow_deployment_receipt=shadow_deployment_receipt,
    )
    _validate_orbit_archive(
        orbit_rpc_archive,
        evidence=evidence,
        transactions=[_mapping(value, "gas transaction") for value in transactions],
        payer_addresses=payer_addresses,
        payer_start_nonces=payer_start_nonces,
        pricing=pricing,
        target_deployment=deployment_receipt,
        shadow_deployment=shadow_deployment_receipt,
    )

    seed_policy = _mapping(deployment_receipt.get("seedPolicy"), "Task10 seed policy")
    reserve = calculate_configured_operational_reserve(
        _integer(seed_policy.get("basketEth"), "Task10 basket ETH", 1),
        _integer(seed_policy.get("lpNativeBudget"), "Task10 LP native budget", 1),
        total_l2_units,
        total_poster_units,
        gas_price,
        node_base_fee,
        deployment_transaction_count=24,
        lifecycle_transaction_count=lifecycle_count,
        gas_reserve_multiplier_bps=policy.gas_reserve_multiplier_bps,
        safety_margin_bps=policy.safety_margin_bps,
    )
    wallet_rows = []
    for role in sorted(payer_gas):
        raw_reserve = payer_gas[role]["l2"] * gas_price + payer_gas[role]["poster"] * node_base_fee
        wallet_rows.append(
            {
                "payerRole": role,
                "address": payer_addresses[role],
                "transactionCount": payer_gas[role]["transactions"],
                "l2ExecutionGasUnits": payer_gas[role]["l2"],
                "l1PosterGasUnits": payer_gas[role]["poster"],
                "rawGasReserveWei": raw_reserve,
                "configuredGasReserveWei": _ceil_div(
                    raw_reserve * policy.gas_reserve_multiplier_bps,
                    10_000,
                ),
            }
        )

    # The Founder-to-SeedEscrow prefund is reported separately. Every wei that
    # remains in operational wallets is assigned to a concrete payer: the
    # safety margin is split pro rata over configured gas reserves, with the
    # indivisible remainder assigned to the Founder wallet.
    configured_wallet_gas = sum(row["configuredGasReserveWei"] for row in wallet_rows)
    if configured_wallet_gas != reserve["configuredGasReserveWei"]:
        raise CapacityValidationError("per-wallet configured gas reserve does not close")
    allocated_margin = 0
    for row in wallet_rows:
        margin_share = reserve["safetyMarginWei"] * row["configuredGasReserveWei"] // configured_wallet_gas
        row["safetyMarginWei"] = margin_share
        allocated_margin += margin_share
    founder_row = next(row for row in wallet_rows if row["payerRole"] == "founder")
    founder_row["safetyMarginWei"] += reserve["safetyMarginWei"] - allocated_margin
    for row in wallet_rows:
        row["walletReserveWei"] = row["configuredGasReserveWei"] + row["safetyMarginWei"]
    if sum(row["walletReserveWei"] for row in wallet_rows) != reserve["walletReserveWei"]:
        raise CapacityValidationError("per-wallet operational reserve does not close")
    reserve["walletDistribution"] = wallet_rows
    summary = {
        "classification": "configured-validated-operational-reserve-not-global-minimum",
        "source": evidence.get("source"),
        "lifecycleChainId": LIFECYCLE_REHEARSAL_CHAIN_ID,
        "shadowLifecycleBinding": shadow_binding,
        "payers": {
            role: {"address": payer_addresses[role], "startNonce": str(payer_start_nonces[role])}
            for role in sorted(payer_addresses)
        },
        "deploymentTransactionCount": 24,
        "lifecycleTransactionCount": lifecycle_count,
        "transactionCount": total_count,
        "statefulRehearsalArchive": archive_references["statefulRehearsalArchive"],
        "orbitRpcArchive": archive_references["orbitRpcArchive"],
        "pricing": {
            "rpcUrl": pricing.get("rpcUrl"),
            "nodeInterface": NODE_INTERFACE,
            "pricingBlockTag": "finalized",
            "ethGasPriceWei": str(observed_gas_price),
            "blockBaseFeePerGasWei": str(block_base_fee),
            "configuredL2GasPriceWei": str(gas_price),
            "nodeInterfaceBaseFeeWei": str(node_base_fee),
            "l1BaseFeeEstimateWei": str(l1_base_fee),
            "pricingBlockNumber": pricing_block,
            "pricingBlockHash": pricing_hash,
            "pricingBlockTimestamp": pricing_timestamp,
        },
        "transactions": normalized_transactions,
        "payerGas": {
            role: {
                "transactionCount": payer_gas[role]["transactions"],
                "l2ExecutionGasUnits": str(payer_gas[role]["l2"]),
                "l1PosterGasUnits": str(payer_gas[role]["poster"]),
            }
            for role in sorted(payer_gas)
        },
        "reproduceCommand": evidence.get("reproduceCommand"),
    }
    return summary, reserve


def _deployment_plan_identity(deployment: Mapping[str, Any]) -> Dict[str, Any]:
    roles = _mapping(deployment.get("roles"), "Task10 roles")
    intent = _mapping(deployment.get("deploymentIntent"), "Task10 deployment intent")
    routes = deployment.get("routes")
    if not isinstance(routes, list) or len(routes) != 5:
        raise CapacityValidationError("Task10 deployment plan requires five routes")
    return {
        "gitCommit": str(deployment.get("gitCommit")),
        "graphHash": _hash(deployment.get("graphHash"), "Task10 graphHash"),
        "routeHash": _hash(deployment.get("routeHash"), "Task10 routeHash"),
        "seedConfigHash": _hash(deployment.get("seedConfigHash"), "Task10 seedConfigHash"),
        "requiredFounderNotionalWei": str(
            _integer(deployment.get("requiredFounderNotional"), "Task10 Founder notional", 1)
        ),
        "deploymentSigner": _address(intent.get("signer"), "Task10 deployment signer"),
        "deploymentNonce": str(_integer(intent.get("nonce"), "Task10 deployment nonce")),
        "roles": {
            key: _address(roles.get(key), "Task10 role {}".format(key))
            for key in ("guardian", "feeRecipient", "opener", "keeper", "capacitySigner", "founder")
        },
        "hasV2Routes": any(_mapping(route, "Task10 route").get("venue") == "v2" for route in routes),
    }


def _source_replay_identity(deployment: Mapping[str, Any]) -> Dict[str, str]:
    attestation = _mapping(deployment.get("buildAttestation"), "Task10 build attestation")
    canonical = json.dumps(attestation, sort_keys=True, separators=(",", ":")).encode()
    compiler_input = attestation.get("compilerInputSha256")
    compiler_output = attestation.get("compilerOutputSha256")
    if (
        not isinstance(compiler_input, str)
        or SHA_RE.fullmatch(compiler_input) is None
        or not isinstance(compiler_output, str)
        or SHA_RE.fullmatch(compiler_output) is None
    ):
        raise CapacityValidationError("Task10 source replay identity is incomplete")
    return {
        "attestationSha256": hashlib.sha256(canonical).hexdigest(),
        "compilerInputSha256": compiler_input,
        "compilerOutputSha256": compiler_output,
    }


def _assemble_predeploy_operational_reserve(
    request: Mapping[str, Any],
    *,
    deployment_plan: Mapping[str, Any],
    shadow_deployment_plan: Mapping[str, Any],
    founder_gas_evidence: Mapping[str, Any],
    stateful_rehearsal_archive: Mapping[str, Any],
    orbit_rpc_archive: Mapping[str, Any],
    references: Mapping[str, Any],
    policy: CapacityPolicy,
) -> Dict[str, Any]:
    (
        chain_id,
        snapshot_block,
        snapshot_hash,
        snapshot_timestamp,
        expires_at,
        _request_references,
    ) = _parse_predeploy_request(request)
    if chain_id != 4663 or deployment_plan.get("deploymentStatus") != "dry-run":
        raise CapacityValidationError("predeploy reserve requires a Task10 dry-run for Robinhood mainnet")
    if (
        request.get("deploymentPlanIdentity") != _deployment_plan_identity(deployment_plan)
        or request.get("sourceReplayIdentity") != _source_replay_identity(deployment_plan)
        or request.get("toolchain") != PREDEPLOY_TOOLCHAIN
    ):
        raise CapacityValidationError("predeploy request identity differs from its Task10 source plan")
    gas_summary, reserve = validate_founder_gas_evidence(
        founder_gas_evidence,
        stateful_rehearsal_archive=stateful_rehearsal_archive,
        orbit_rpc_archive=orbit_rpc_archive,
        deployment_receipt=deployment_plan,
        deployment_receipt_sha256=str(references["deploymentPlan"]["sha256"]),
        shadow_deployment_receipt=shadow_deployment_plan,
        shadow_deployment_receipt_sha256=str(
            references["shadowDeploymentPlan"]["sha256"]
        ),
        snapshot_block=snapshot_block,
        snapshot_hash=snapshot_hash,
        snapshot_timestamp=snapshot_timestamp,
        policy=policy,
    )
    return {
        "receiptType": "metf.phase0.predeploy-operational-reserve",
        "schemaVersion": 1,
        "status": "PREDEPLOY_ONLY",
        "launchable": False,
        "blockers": ["live_finalized_graph_and_admission_not_yet_verified"],
        "chainId": chain_id,
        "snapshot": {
            "blockNumber": snapshot_block,
            "blockHash": snapshot_hash,
            "timestamp": snapshot_timestamp,
            "finality": {
                "tag": "finalized",
                "blockNumber": snapshot_block,
                "blockHash": snapshot_hash,
            },
        },
        "expiresAt": str(expires_at),
        "bindings": dict(references),
        "deploymentPlanIdentity": _deployment_plan_identity(deployment_plan),
        "sourceReplayIdentity": _source_replay_identity(deployment_plan),
        "toolchain": dict(PREDEPLOY_TOOLCHAIN),
        "policy": policy.as_json(str(references["capacityPolicy"]["sha256"])),
        "gasEvidence": gas_summary,
        "configuredValidatedOperationalReserve": _decimalize_ints(reserve),
        "typedData": None,
        "eip712Digest": None,
        "reproduceCommand": "python3 -m scanner.metf.capacity --predeploy --content-addressed-input release/predeploy-reserve-request.json",
    }


def _default_policy_payload() -> Dict[str, Any]:
    return {
        "schemaVersion": 1,
        "policyType": "metf.phase0.capacity-policy",
        "chainId": 4663,
        "basketSize": 5,
        "projectFeeBps": 100,
        "canonicalPoolLpFeePips": 3_000,
        "maximumModeledPriceImpactBps": 200,
        "maximumTwalAllocationBps": 1_000,
        "quoteSizesWei": [str(10**16), str(25 * 10**15), str(5 * 10**16)],
        "minimumRecommendedOrderWei": str(5 * 10**16),
        "safetyMarginBps": 2_500,
        "receiptFreshnessSeconds": 3_600,
        "genesisTrancheCount": 10,
        "genesisCommitmentGranularityWei": "500",
        "tenTrancheCapGranularityWei": "5000",
        "binarySearchIterations": 64,
        "gasReserveMultiplierBps": 20_000,
        "maximumTransactionExecutionGasUnits": "15000000",
    }


def _abi_uint(value: int) -> bytes:
    if value < 0 or value >= 1 << 256:
        raise CapacityValidationError("EIP-712 uint256 is out of range")
    return value.to_bytes(32, "big")


def _abi_address(value: str) -> bytes:
    return bytes(12) + bytes.fromhex(_address(value, "EIP-712 address")[2:])


def _abi_hash(value: str, label: str) -> bytes:
    return bytes.fromhex(_hash(value, label)[2:])


SECP256K1_P = 0xFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFEFFFFFC2F
SECP256K1_N = 0xFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFEBAAEDCE6AF48A03BBFD25E8CD0364141
SECP256K1_G = (
    0x79BE667EF9DCBBAC55A06295CE870B07029BFCDB2DCE28D959F2815B16F81798,
    0x483ADA7726A3C4655DA4FBFC0E1108A8FD17B448A68554199C47D08FFB10D4B8,
)


def _secp_add(
    left: Optional[Tuple[int, int]], right: Optional[Tuple[int, int]]
) -> Optional[Tuple[int, int]]:
    if left is None:
        return right
    if right is None:
        return left
    x1, y1 = left
    x2, y2 = right
    if x1 == x2 and (y1 + y2) % SECP256K1_P == 0:
        return None
    if left == right:
        slope = (3 * x1 * x1) * pow(2 * y1, -1, SECP256K1_P) % SECP256K1_P
    else:
        slope = (y2 - y1) * pow(x2 - x1, -1, SECP256K1_P) % SECP256K1_P
    x3 = (slope * slope - x1 - x2) % SECP256K1_P
    return x3, (slope * (x1 - x3) - y1) % SECP256K1_P


def _secp_mul(
    value: int,
    point: Optional[Tuple[int, int]],
    *,
    reduce_scalar: bool = True,
) -> Optional[Tuple[int, int]]:
    scalar = value % SECP256K1_N if reduce_scalar else value
    if scalar < 0:
        if point is not None:
            point = (point[0], (-point[1]) % SECP256K1_P)
        scalar = -scalar
    result: Optional[Tuple[int, int]] = None
    addend = point
    while scalar:
        if scalar & 1:
            result = _secp_add(result, addend)
        addend = _secp_add(addend, addend)
        scalar >>= 1
    return result


def _recover_eip712_signer(digest: str, signature: bytes) -> str:
    """Recover an Ethereum EOA without an optional third-party secp package."""

    raw_digest = bytes.fromhex(_hash(digest, "EIP-712 digest")[2:])
    if len(signature) != 65:
        raise CapacityValidationError("EIP-712 signature must contain 65 bytes")
    r = int.from_bytes(signature[:32], "big")
    s = int.from_bytes(signature[32:64], "big")
    recovery = signature[64]
    if recovery in {27, 28}:
        recovery -= 27
    if recovery not in {0, 1} or not (0 < r < SECP256K1_N) or not (0 < s <= SECP256K1_N // 2):
        raise CapacityValidationError("EIP-712 signature is non-canonical")
    x = r
    alpha = (pow(x, 3, SECP256K1_P) + 7) % SECP256K1_P
    beta = pow(alpha, (SECP256K1_P + 1) // 4, SECP256K1_P)
    y = beta if beta & 1 == recovery else SECP256K1_P - beta
    point_r = (x, y)
    if _secp_mul(SECP256K1_N, point_r, reduce_scalar=False) is not None:
        raise CapacityValidationError("EIP-712 signature recovery point is invalid")
    inverse_r = pow(r, -1, SECP256K1_N)
    message = int.from_bytes(raw_digest, "big")
    public_key = _secp_add(
        _secp_mul(s * inverse_r, point_r),
        _secp_mul((-message) * inverse_r, SECP256K1_G),
    )
    if public_key is None:
        raise CapacityValidationError("EIP-712 signature recovered infinity")
    encoded = public_key[0].to_bytes(32, "big") + public_key[1].to_bytes(32, "big")
    return "0x" + keccak256(encoded)[-20:].hex()


def _capacity_authorization_from_calldata(calldata: bytes, action: str) -> Tuple[str, str]:
    if len(calldata) != 484 or calldata[:4] != _lifecycle_selector(action):
        raise CapacityValidationError("capacity authorization calldata is malformed")
    words = [int.from_bytes(calldata[4 + index * 32 : 4 + (index + 1) * 32], "big") for index in range(12)]
    if words[10] != 11 * 32 or words[11] != 65:
        raise CapacityValidationError("capacity authorization ABI offset/length is invalid")
    data = {
        "chainId": str(words[0]),
        "genesis": "0x" + words[1].to_bytes(32, "big")[-20:].hex(),
        "routesHash": "0x" + words[2].to_bytes(32, "big").hex(),
        "seedConfigHash": "0x" + words[3].to_bytes(32, "big").hex(),
        "snapshotBlock": str(words[4]),
        "snapshotTimestamp": str(words[5]),
        "cap": str(words[6]),
        "founderNotional": str(words[7]),
        "expiresAt": str(words[8]),
        "nonce": str(words[9]),
    }
    digest = capacity_receipt_digest(data)
    signature_start = 4 + 12 * 32
    signer = _recover_eip712_signer(digest, calldata[signature_start : signature_start + 65])
    return digest, signer


def capacity_receipt_digest(data: Mapping[str, Any]) -> str:
    required = {
        "chainId",
        "genesis",
        "routesHash",
        "seedConfigHash",
        "snapshotBlock",
        "snapshotTimestamp",
        "cap",
        "founderNotional",
        "expiresAt",
        "nonce",
    }
    _exact(data, required, "CapacityReceiptData")
    chain_id = _uint_string(data["chainId"], "chainId", 1)
    genesis = _address(data["genesis"], "genesis")
    struct_encoded = b"".join(
        (
            keccak256(CAPACITY_RECEIPT_TYPE.encode()),
            _abi_uint(chain_id),
            _abi_address(genesis),
            _abi_hash(data["routesHash"], "routesHash"),
            _abi_hash(data["seedConfigHash"], "seedConfigHash"),
            _abi_uint(_uint_string(data["snapshotBlock"], "snapshotBlock", 1)),
            _abi_uint(_uint_string(data["snapshotTimestamp"], "snapshotTimestamp", 1)),
            _abi_uint(_uint_string(data["cap"], "cap", 1)),
            _abi_uint(_uint_string(data["founderNotional"], "founderNotional", 1)),
            _abi_uint(_uint_string(data["expiresAt"], "expiresAt", 1)),
            _abi_uint(_uint_string(data["nonce"], "nonce")),
        )
    )
    domain_encoded = b"".join(
        (
            keccak256(DOMAIN_TYPE.encode()),
            keccak256(DOMAIN_NAME.encode()),
            keccak256(DOMAIN_VERSION.encode()),
            _abi_uint(chain_id),
            _abi_address(genesis),
        )
    )
    digest = keccak256(b"\x19\x01" + keccak256(domain_encoded) + keccak256(struct_encoded))
    return "0x" + digest.hex()


def _typed_data(data: Mapping[str, Any], digest: str) -> Dict[str, Any]:
    fields = [
        {"name": "chainId", "type": "uint256"},
        {"name": "genesis", "type": "address"},
        {"name": "routesHash", "type": "bytes32"},
        {"name": "seedConfigHash", "type": "bytes32"},
        {"name": "snapshotBlock", "type": "uint256"},
        {"name": "snapshotTimestamp", "type": "uint256"},
        {"name": "cap", "type": "uint256"},
        {"name": "founderNotional", "type": "uint256"},
        {"name": "expiresAt", "type": "uint256"},
        {"name": "nonce", "type": "uint256"},
    ]
    return {
        "types": {
            "EIP712Domain": [
                {"name": "name", "type": "string"},
                {"name": "version", "type": "string"},
                {"name": "chainId", "type": "uint256"},
                {"name": "verifyingContract", "type": "address"},
            ],
            "CapacityReceiptData": fields,
        },
        "primaryType": "CapacityReceiptData",
        "domain": {
            "name": DOMAIN_NAME,
            "version": DOMAIN_VERSION,
            "chainId": str(_uint_string(data["chainId"], "typed domain chainId", 1)),
            "verifyingContract": data["genesis"],
        },
        "message": dict(data),
        "digest": digest,
    }


def _blocked_receipt(
    *,
    chain_id: int,
    snapshot_block: int,
    snapshot_hash: str,
    snapshot_timestamp: int,
    blockers: Sequence[str],
    bindings: Optional[Mapping[str, Any]] = None,
    policy: Optional[Mapping[str, Any]] = None,
) -> Dict[str, Any]:
    return {
        "receiptType": "metf.phase0.capacity",
        "schemaVersion": 1,
        "launchable": False,
        "status": "UNKNOWN",
        "blockers": list(dict.fromkeys(blockers)),
        "chainId": chain_id,
        "snapshot": {
            "blockNumber": snapshot_block,
            "blockHash": snapshot_hash,
            "timestamp": snapshot_timestamp,
        },
        "bindings": dict(bindings or {}),
        "policy": dict(policy) if policy is not None else None,
        "formulaVersion": "metf-capacity-v3",
        "livePolicy": None,
        "forkSimulation": None,
        "legCapacities": [],
        "weakestLeg": None,
        "raise": None,
        "quoteLadder": None,
        "gasEvidence": None,
        "configuredValidatedOperationalReserve": None,
        "supplySplit": None,
        "receiptData": None,
        "typedData": None,
        "eip712Digest": None,
        "reproduceCommand": None,
    }


def _route_identity(route_candidate: Mapping[str, Any]) -> List[Tuple[Any, ...]]:
    tokens = route_candidate.get("tokens")
    if not isinstance(tokens, list) or len(tokens) != 5:
        raise CapacityValidationError("Task11 candidate must contain five tokens")
    result = []
    for index, (item, symbol) in enumerate(zip(tokens, SYMBOLS)):
        token = _mapping(item, "Task11 token")
        route = _mapping(token.get("route"), "Task11 route")
        if token.get("index") != index or token.get("symbol") != symbol:
            raise CapacityValidationError("Task11 token order mismatch")
        venue = route.get("venue")
        fee = _integer(route.get("fee"), "Task11 fee")
        if venue not in {"v2", "v3"} or (venue == "v2" and fee != 0) or (venue == "v3" and fee == 0):
            raise CapacityValidationError("Task11 venue/fee mismatch")
        result.append(
            (
                index,
                symbol,
                _address(token.get("address"), "Task11 token address"),
                _integer(token.get("decimals"), "Task11 decimals"),
                _hash(token.get("tokenCodehash"), "Task11 token codehash"),
                venue,
                _address(route.get("router"), "Task11 router"),
                _address(route.get("factory"), "Task11 factory"),
                _address(route.get("pool"), "Task11 pool"),
                fee,
                _hash(route.get("poolCodehash"), "Task11 pool codehash"),
            )
        )
    return result


def _deployment_route_identity(deployment: Mapping[str, Any]) -> List[Tuple[Any, ...]]:
    tokens = deployment.get("tokens")
    routes = deployment.get("routes")
    if not isinstance(tokens, list) or len(tokens) != 5 or not isinstance(routes, list) or len(routes) != 5:
        raise CapacityValidationError("Task10 receipt must contain five tokens and routes")
    result = []
    for index, symbol in enumerate(SYMBOLS):
        token = _mapping(tokens[index], "Task10 token")
        route = _mapping(routes[index], "Task10 route")
        if token.get("index") != index or token.get("symbol") != symbol or route.get("index") != index:
            raise CapacityValidationError("Task10 token/route order mismatch")
        token_address = _address(token.get("address"), "Task10 token address")
        if _address(route.get("token"), "Task10 route token") != token_address:
            raise CapacityValidationError("Task10 route token mismatch")
        result.append(
            (
                index,
                symbol,
                token_address,
                _integer(token.get("decimals"), "Task10 decimals"),
                _hash(token.get("tokenCodehash"), "Task10 token codehash"),
                route.get("venue"),
                _address(route.get("router"), "Task10 router"),
                _address(route.get("factory"), "Task10 factory"),
                _address(route.get("pool"), "Task10 pool"),
                _integer(route.get("fee"), "Task10 fee"),
                _hash(route.get("poolCodehash"), "Task10 pool codehash"),
            )
        )
    return result


def _validate_supply_split(value: Any, blockers: List[str]) -> Dict[str, str]:
    split = _mapping(value, "supply split")
    required = {
        "genesisSupply",
        "additionalCoveredLpMint",
        "finalLaunchSupply",
        "positionMetf",
        "lockBalanceMetf",
        "liquidFounderMetf",
        "liveTotalSupply",
    }
    _exact(split, required, "supply split")
    numbers = {key: _integer(split[key], key) for key in required}
    if numbers["genesisSupply"] != GENESIS_SUPPLY:
        blockers.append("genesis_supply_mismatch")
    if numbers["finalLaunchSupply"] != numbers["genesisSupply"] + numbers["additionalCoveredLpMint"]:
        blockers.append("final_launch_supply_mismatch")
    if numbers["liveTotalSupply"] != numbers["finalLaunchSupply"]:
        blockers.append("live_total_supply_mismatch")
    # The lock holds the one-million-base-unit dead bootstrap shares plus every
    # covered seed share not consumed by the permanent position.
    if (
        numbers["additionalCoveredLpMint"] + DEAD_START_SHARES
        != numbers["positionMetf"] + numbers["lockBalanceMetf"]
    ):
        blockers.append("covered_seed_supply_identity_mismatch")
    if numbers["lockBalanceMetf"] < DEAD_START_SHARES:
        blockers.append("dead_start_shares_not_locked")
    if numbers["liquidFounderMetf"] != 0:
        blockers.append("liquid_founder_metf_must_be_zero")
    return {key: str(numbers[key]) for key in sorted(required)}


def _task12_twal_metrics(admission: Mapping[str, Any]) -> List[Tuple[int, Tuple[str, ...]]]:
    tokens = admission.get("tokens")
    if not isinstance(tokens, list) or len(tokens) != 5:
        raise CapacityValidationError("Task12 receipt must contain five token metrics")
    result: List[Tuple[int, Tuple[str, ...]]] = []
    for index, symbol in enumerate(SYMBOLS):
        token = _mapping(tokens[index], "Task12 token")
        if token.get("index") != index or token.get("symbol") != symbol:
            raise CapacityValidationError("Task12 TWAL token order mismatch")
        metrics = _mapping(token.get("metrics"), "Task12 metrics")
        native = _integer(metrics.get("twal24hNativeWei"), "Task12 native TWAL", 1)
        _integer(metrics.get("twal24hUsdMicros"), "Task12 USD TWAL", 1)
        observation = _integer(metrics.get("twalObservationSeconds"), "Task12 TWAL observation", 86_400)
        sample_count = _integer(metrics.get("twalSampleCount"), "Task12 TWAL sample count", 2)
        if observation < 86_400 or sample_count < 2:
            raise CapacityValidationError("Task12 TWAL observation is incomplete")
        evidence_raw = metrics.get("twalEvidenceSha256")
        if not isinstance(evidence_raw, list) or not evidence_raw:
            raise CapacityValidationError("Task12 TWAL evidence is missing")
        evidence = tuple(str(item) for item in evidence_raw)
        if any(SHA_RE.fullmatch(item) is None for item in evidence) or list(evidence) != sorted(set(evidence)):
            raise CapacityValidationError("Task12 TWAL evidence is not unique canonical SHA order")
        gates = _mapping(token.get("gates"), "Task12 gates")
        gate = _mapping(gates.get("minimum_twal"), "Task12 minimum_twal gate")
        if gate.get("status") != "PASS" or gate.get("evidenceSha256") != list(evidence):
            raise CapacityValidationError("Task12 TWAL metrics do not bind the PASS gate evidence")
        result.append((native, evidence))
    return result


LIVE_POLICY_FIELDS = {
    "deploymentFactory",
    "genesisEscrow",
    "liquiditySeedEscrow",
    "feeHook",
    "metf",
    "liquidityLock",
    "minExecutableTrancheWei",
    "minRaiseWei",
    "maxRaiseWei",
    "perWalletCapWei",
    "basketEthWei",
    "lpNativeBudgetWei",
    "requiredFounderNotionalWei",
    "routeHash",
    "seedConfigHash",
    "projectFeeBps",
    "lpFeePips",
    "canonicalPoolId",
}


def _normalize_live_policy(
    value: Any,
    deployment: Mapping[str, Any],
    policy: CapacityPolicy,
    blockers: List[str],
) -> Dict[str, Any]:
    live = _mapping(value, "fork live policy")
    _exact(live, LIVE_POLICY_FIELDS, "fork live policy")
    contracts = _mapping(deployment.get("contracts"), "Task10 contracts")
    factory = _mapping(deployment.get("deploymentFactory"), "Task10 deploymentFactory")
    expected_addresses = {
        "deploymentFactory": _address(factory.get("address"), "Task10 factory"),
        "genesisEscrow": _address(_mapping(contracts.get("genesisEscrow"), "Genesis").get("address"), "Genesis"),
        "liquiditySeedEscrow": _address(_mapping(contracts.get("liquiditySeedEscrow"), "Seed").get("address"), "Seed"),
        "feeHook": _address(_mapping(contracts.get("feeHook"), "Hook").get("address"), "Hook"),
        "metf": _address(_mapping(contracts.get("metf"), "METF").get("address"), "METF"),
        "liquidityLock": _address(_mapping(contracts.get("liquidityLock"), "Lock").get("address"), "Lock"),
    }
    normalized: Dict[str, Any] = {}
    for key, expected in expected_addresses.items():
        actual = _address(live.get(key), "live {}".format(key))
        normalized[key] = actual
        if actual != expected:
            blockers.append("live_{}_address_mismatch".format(key))
    integer_fields = (
        "minExecutableTrancheWei",
        "minRaiseWei",
        "maxRaiseWei",
        "perWalletCapWei",
        "basketEthWei",
        "lpNativeBudgetWei",
        "requiredFounderNotionalWei",
        "projectFeeBps",
        "lpFeePips",
    )
    for key in integer_fields:
        normalized[key] = _integer(live.get(key), "live {}".format(key), 1)
    normalized["routeHash"] = _hash(live.get("routeHash"), "live routeHash")
    normalized["seedConfigHash"] = _hash(live.get("seedConfigHash"), "live seedConfigHash")
    normalized["canonicalPoolId"] = _hash(live.get("canonicalPoolId"), "live poolId")
    genesis_policy = _mapping(deployment.get("genesisPolicy"), "Task10 genesisPolicy")
    seed_policy = _mapping(deployment.get("seedPolicy"), "Task10 seedPolicy")
    comparisons = {
        "minExecutableTrancheWei": _integer(genesis_policy.get("minExecutableTranche"), "Task10 min tranche", 1),
        "minRaiseWei": _integer(genesis_policy.get("minRaise"), "Task10 minRaise", 1),
        "maxRaiseWei": _integer(genesis_policy.get("maxRaise"), "Task10 maxRaise", 1),
        "perWalletCapWei": _integer(genesis_policy.get("perWalletCap"), "Task10 wallet cap", 1),
        "basketEthWei": _integer(seed_policy.get("basketEth"), "Task10 basketEth", 1),
        "lpNativeBudgetWei": _integer(seed_policy.get("lpNativeBudget"), "Task10 LP budget", 1),
        "requiredFounderNotionalWei": _integer(deployment.get("requiredFounderNotional"), "Task10 founder notional", 1),
        "routeHash": _hash(deployment.get("routeHash"), "Task10 routeHash"),
        "seedConfigHash": _hash(deployment.get("seedConfigHash"), "Task10 seedConfigHash"),
        "projectFeeBps": policy.project_fee_bps,
        "lpFeePips": policy.lp_fee_pips,
        "canonicalPoolId": _hash(
            _mapping(deployment.get("canonicalPoolKey"), "Task10 pool key").get("poolId"),
            "Task10 poolId",
        ),
    }
    for key, expected in comparisons.items():
        if normalized[key] != expected:
            blockers.append("live_{}_policy_mismatch".format(key))
    derived = calculate_genesis_policy(
        comparisons["minExecutableTrancheWei"], comparisons["maxRaiseWei"]
    )
    for key in ("minExecutableTrancheWei", "minRaiseWei", "maxRaiseWei", "perWalletCapWei"):
        if normalized[key] != derived[key]:
            blockers.append("live_genesis_constructor_formula_mismatch")
            break
    if normalized["requiredFounderNotionalWei"] != normalized["basketEthWei"] + normalized["lpNativeBudgetWei"]:
        blockers.append("live_seed_policy_sum_mismatch")
    if normalized["basketEthWei"] % 5 != 0:
        blockers.append("live_seed_basket_not_five_way_aligned")
    return normalized


SIMULATION_FIELDS = {
    "receiptType",
    "schemaVersion",
    "status",
    "source",
    "chainId",
    "snapshotBlock",
    "snapshotBlockHash",
    "snapshotTimestamp",
    "observedHeadBlock",
    "observedHeadTimestamp",
    "routeHash",
    "seedConfigHash",
    "capacityPolicySha256",
    "routeCandidateSha256",
    "deploymentReceiptSha256",
    "admissionReceiptSha256",
    "persistentFork",
    "cleanGit",
    "trancheCount",
    "binarySearchIterations",
    "livePolicy",
    "legs",
    "quoteLadder",
    "maximumRecommendedOrders",
    "supplySplit",
    "reproduceCommand",
}


def _assemble_authenticated_capacity_receipt(
    request: Mapping[str, Any],
    *,
    route_candidate: Mapping[str, Any],
    deployment_receipt: Mapping[str, Any],
    admission_receipt: Mapping[str, Any],
    fork_simulation: Mapping[str, Any],
    predeploy_operational_reserve: Optional[Mapping[str, Any]],
    gas_deployment_plan: Optional[Mapping[str, Any]],
    gas_shadow_deployment_plan: Optional[Mapping[str, Any]],
    founder_gas_evidence: Optional[Mapping[str, Any]],
    stateful_rehearsal_archive: Optional[Mapping[str, Any]],
    orbit_rpc_archive: Optional[Mapping[str, Any]],
    references: Mapping[str, Any],
    policy: CapacityPolicy,
) -> Dict[str, Any]:
    """Assemble arithmetic after the production caller authenticated the run."""

    _exact(
        request,
        {"chainId", "snapshotBlock", "snapshotBlockHash", "snapshotTimestamp", "nonce", "references"},
        "capacity request",
    )
    chain_id = _integer(request.get("chainId"), "chainId", 1)
    snapshot_block = _integer(request.get("snapshotBlock"), "snapshotBlock", 1)
    snapshot_hash = _hash(request.get("snapshotBlockHash"), "snapshotBlockHash")
    snapshot_timestamp = _integer(request.get("snapshotTimestamp"), "snapshotTimestamp", 1)
    nonce = _integer(request.get("nonce"), "nonce")
    policy_json = policy.as_json(references["capacityPolicy"]["sha256"])
    blockers: List[str] = []

    if chain_id != policy.chain_id:
        blockers.append("wrong_chain")
    if route_candidate.get("manifestType") != "metf.phase0.predeployment-route-candidate":
        blockers.append("task11_route_candidate_invalid")
    if route_candidate.get("chainId") != chain_id:
        blockers.append("task11_chain_mismatch")
    if deployment_receipt.get("receiptType") != "metf.phase0.deployment":
        blockers.append("task10_deployment_invalid")
    # Task 10 deliberately emits only dry-run, local-rehearsal, or
    # untrusted-rpc-archive. None is a live launch authorization. Task 18 must
    # later add a separately validated, cryptographically/live anchored
    # finalization proof before this boundary is allowed to emit typed data.
    # Until that verifier exists there is intentionally no accepted status.
    if deployment_receipt.get("deploymentStatus") in {
        "dry-run",
        "local-rehearsal",
        "untrusted-rpc-archive",
    }:
        blockers.append("task18_live_finalization_evidence_required")
    else:
        blockers.append("task10_deployment_status_invalid")
    git_commit = deployment_receipt.get("gitCommit")
    if not isinstance(git_commit, str) or COMMIT_RE.fullmatch(git_commit) is None or git_commit == "0" * 40:
        blockers.append("task10_source_replay_required")
    if deployment_receipt.get("chainId") != chain_id:
        blockers.append("task10_chain_mismatch")
    try:
        if _route_identity(route_candidate) != _deployment_route_identity(deployment_receipt):
            blockers.append("task11_task10_route_mismatch")
    except CapacityValidationError:
        blockers.append("task11_task10_route_mismatch")

    routes_hash = _hash(deployment_receipt.get("routeHash"), "Task10 routeHash")
    seed_hash = _hash(deployment_receipt.get("seedConfigHash"), "Task10 seedConfigHash")
    seed_policy = _mapping(deployment_receipt.get("seedPolicy"), "Task10 seedPolicy")
    _exact(seed_policy, {"basketEth", "lpNativeBudget"}, "Task10 seedPolicy")
    basket_eth = _integer(seed_policy.get("basketEth"), "Task10 basketEth", 1)
    lp_eth = _integer(seed_policy.get("lpNativeBudget"), "Task10 lpNativeBudget", 1)
    founder_notional = _integer(
        deployment_receipt.get("requiredFounderNotional"), "Task10 requiredFounderNotional", 1
    )
    if basket_eth % 5 != 0 or founder_notional != basket_eth + lp_eth:
        blockers.append("task10_seed_policy_mismatch")

    genesis_policy = _mapping(deployment_receipt.get("genesisPolicy"), "Task10 genesisPolicy")
    _exact(
        genesis_policy,
        {"minExecutableTranche", "minRaise", "maxRaise", "perWalletCap"},
        "Task10 genesisPolicy",
    )
    min_tranche = _integer(genesis_policy.get("minExecutableTranche"), "minExecutableTranche", 1)
    deployed_min_raise = _integer(genesis_policy.get("minRaise"), "deployed minRaise", 1)
    deployed_max_raise = _integer(genesis_policy.get("maxRaise"), "deployed maxRaise", 1)
    deployed_wallet_cap = _integer(genesis_policy.get("perWalletCap"), "deployed perWalletCap", 1)
    expected_genesis = calculate_genesis_policy(min_tranche, deployed_max_raise)
    if (
        deployed_min_raise != expected_genesis["minRaiseWei"]
        or deployed_wallet_cap != expected_genesis["perWalletCapWei"]
        or min_tranche != expected_genesis["minExecutableTrancheWei"]
    ):
        blockers.append("task10_genesis_policy_formula_mismatch")

    if admission_receipt.get("receiptType") != "metf.phase0.admission":
        blockers.append("task12_admission_invalid")
    if admission_receipt.get("launchable") is not True:
        blockers.append("task12_admission_not_launchable")
    for key, expected, blocker in (
        ("chainId", chain_id, "task12_chain_mismatch"),
        ("snapshotBlock", snapshot_block, "task12_snapshot_block_mismatch"),
        ("snapshotTimestamp", snapshot_timestamp, "task12_snapshot_timestamp_mismatch"),
    ):
        if admission_receipt.get(key) != expected:
            blockers.append(blocker)
    try:
        if _hash(admission_receipt.get("snapshotBlockHash"), "Task12 snapshot hash") != snapshot_hash:
            blockers.append("task12_snapshot_hash_mismatch")
        if _hash(admission_receipt.get("routeHash"), "Task12 routeHash") != routes_hash:
            blockers.append("task12_route_hash_mismatch")
    except CapacityValidationError:
        blockers.append("task12_hash_binding_invalid")
    admission_deployment = admission_receipt.get("deploymentReceipt")
    admission_route = admission_receipt.get("routeCandidateManifest")
    if not isinstance(admission_deployment, Mapping) or any(
        admission_deployment.get(key) != references["deploymentReceipt"].get(key)
        for key in ("file", "sha256")
    ):
        blockers.append("task12_task10_artifact_mismatch")
    if not isinstance(admission_route, Mapping) or dict(admission_route) != dict(references["routeCandidate"]):
        blockers.append("task12_task11_artifact_mismatch")

    simulation = _mapping(fork_simulation, "fork simulation")
    _exact(simulation, SIMULATION_FIELDS, "fork simulation")
    if (
        simulation.get("receiptType") != "metf.phase0.capacity-fork-simulation"
        or simulation.get("schemaVersion") != 1
        or simulation.get("status") != "PASS"
        or simulation.get("source") != "forge-persistent-mainnet-fork"
        or simulation.get("persistentFork") is not True
        or simulation.get("cleanGit") is not True
    ):
        blockers.append("fork_simulation_not_passed")
    for key, expected, blocker in (
        ("chainId", chain_id, "fork_simulation_chain_mismatch"),
        ("snapshotBlock", snapshot_block, "fork_simulation_snapshot_block_mismatch"),
        ("snapshotTimestamp", snapshot_timestamp, "fork_simulation_snapshot_timestamp_mismatch"),
        ("trancheCount", policy.tranche_count, "fork_tranche_count_mismatch"),
        ("binarySearchIterations", policy.binary_search_iterations, "fork_binary_iterations_mismatch"),
    ):
        if simulation.get(key) != expected:
            blockers.append(blocker)
    try:
        if _hash(simulation.get("snapshotBlockHash"), "fork snapshot hash") != snapshot_hash:
            blockers.append("fork_simulation_snapshot_hash_mismatch")
        if _hash(simulation.get("routeHash"), "fork routeHash") != routes_hash:
            blockers.append("fork_simulation_route_hash_mismatch")
        if _hash(simulation.get("seedConfigHash"), "fork seedConfigHash") != seed_hash:
            blockers.append("fork_simulation_seed_config_mismatch")
    except CapacityValidationError:
        blockers.append("fork_simulation_binding_invalid")
    for simulation_key, reference_key, blocker in (
        ("capacityPolicySha256", "capacityPolicy", "fork_policy_artifact_mismatch"),
        ("routeCandidateSha256", "routeCandidate", "fork_task11_artifact_mismatch"),
        ("deploymentReceiptSha256", "deploymentReceipt", "fork_task10_artifact_mismatch"),
        ("admissionReceiptSha256", "admissionReceipt", "fork_task12_artifact_mismatch"),
    ):
        if simulation.get(simulation_key) != references[reference_key]["sha256"]:
            blockers.append(blocker)
    head_block = _integer(simulation.get("observedHeadBlock"), "observed head block", snapshot_block)
    head_timestamp = _integer(simulation.get("observedHeadTimestamp"), "observed head timestamp", snapshot_timestamp)
    if head_block < snapshot_block or head_timestamp > snapshot_timestamp + policy.freshness_seconds:
        blockers.append("snapshot_older_than_one_hour_at_simulation")

    live_policy = _normalize_live_policy(simulation.get("livePolicy"), deployment_receipt, policy, blockers)

    leg_values = simulation.get("legs")
    if not isinstance(leg_values, list) or len(leg_values) != 5:
        raise CapacityValidationError("fork simulation must contain five leg results")
    capacities: List[int] = []
    twals: List[int] = []
    normalized_legs = []
    leg_fields = {
        "index",
        "symbol",
        "capacityNetRaiseWei",
        "capacityCandidatePassed",
        "nextCandidateNetRaiseWei",
        "nextCandidatePassed",
        "boundaryReason",
        "twal24hNativeWei",
        "genesisLegInputWei",
        "founderLegInputWei",
        "maxTrancheImpactBps",
        "founderLegImpactBps",
        "cumulativeImpactBps",
        "trancheCount",
        "binarySearchIterations",
        "twalEvidenceSha256",
    }
    task12_twal = _task12_twal_metrics(admission_receipt)
    for index, (raw, symbol) in enumerate(zip(leg_values, SYMBOLS)):
        leg = _mapping(raw, "fork leg")
        _exact(leg, leg_fields, "fork leg")
        if leg.get("index") != index or leg.get("symbol") != symbol:
            raise CapacityValidationError("fork leg order mismatch")
        capacity = _integer(leg.get("capacityNetRaiseWei"), "leg capacity", 1)
        twal = _integer(leg.get("twal24hNativeWei"), "leg TWAL", 1)
        if leg.get("capacityCandidatePassed") is not True:
            raise CapacityValidationError("leg capacity candidate must be an authenticated PASS")
        next_capacity = _integer(
            leg.get("nextCandidateNetRaiseWei"), "next leg capacity candidate"
        )
        if leg.get("nextCandidatePassed") is not False:
            raise CapacityValidationError("next leg candidate must not be reported as PASS")
        boundary_reason = leg.get("boundaryReason")
        if boundary_reason not in {
            "NEXT_CANDIDATE_FAILS_IMPACT",
            "TWAL_CEILING",
            "DEPLOYED_MAX_CEILING",
        }:
            raise CapacityValidationError("leg boundary reason is invalid")
        deployed_net_ceiling = deployed_max_raise - deployed_max_raise // 100
        twal_limit = twal * policy.maximum_twal_bps // 10_000
        founder_allocation = basket_eth // 5
        if founder_allocation >= twal_limit:
            raise CapacityValidationError("Founder allocation exhausts the authenticated TWAL ceiling")
        twal_net_ceiling = (twal_limit - founder_allocation) * 5
        search_ceiling = _align_down(min(deployed_net_ceiling, twal_net_ceiling), 50)
        if search_ceiling // 50 > 2**64 - 1:
            raise CapacityValidationError("leg search domain is larger than 64 exact iterations")
        if capacity % 50 != 0 or capacity > search_ceiling:
            raise CapacityValidationError("leg capacity is outside its exact search domain")
        if boundary_reason == "NEXT_CANDIDATE_FAILS_IMPACT":
            if capacity >= search_ceiling or next_capacity != capacity + 50:
                raise CapacityValidationError("next failing leg candidate does not prove the boundary")
        else:
            if next_capacity != 0 or capacity != search_ceiling:
                raise CapacityValidationError("hard-ceiling leg proof does not reach its boundary")
            expected_reason = (
                "TWAL_CEILING"
                if twal_net_ceiling <= deployed_net_ceiling
                else "DEPLOYED_MAX_CEILING"
            )
            if boundary_reason != expected_reason:
                raise CapacityValidationError("hard-ceiling leg reason is inconsistent")
        evidence_value = leg.get("twalEvidenceSha256")
        if not isinstance(evidence_value, list):
            raise CapacityValidationError("fork TWAL evidence must be an array")
        evidence = tuple(str(item) for item in evidence_value)
        if (twal, evidence) != task12_twal[index]:
            blockers.append("leg_{}_task12_twal_evidence_mismatch".format(index))
        genesis_leg = _integer(leg.get("genesisLegInputWei"), "genesis leg input")
        founder_leg = _integer(leg.get("founderLegInputWei"), "founder leg input")
        single = _integer(leg.get("maxTrancheImpactBps"), "single impact")
        founder_impact = _integer(leg.get("founderLegImpactBps"), "Founder impact")
        cumulative = _integer(leg.get("cumulativeImpactBps"), "cumulative impact")
        if leg.get("trancheCount") != policy.tranche_count or leg.get("binarySearchIterations") != policy.binary_search_iterations:
            blockers.append("leg_{}_search_metadata_mismatch".format(index))
        if genesis_leg != capacity // 5 or capacity % 5 != 0 or founder_leg != basket_eth // 5:
            blockers.append("leg_{}_allocation_mismatch".format(index))
        capacities.append(capacity)
        twals.append(twal)
        for label, impact in (("tranche", single), ("founder", founder_impact), ("cumulative", cumulative)):
            if impact > policy.maximum_impact_bps:
                blockers.append("leg_{}_{}_impact_above_2_percent".format(index, label))
        normalized_legs.append(
            {
                "index": index,
                "symbol": symbol,
                "capacityNetRaiseWei": str(capacity),
                "capacityCandidatePassed": True,
                "nextCandidateNetRaiseWei": str(next_capacity),
                "nextCandidatePassed": False,
                "boundaryReason": boundary_reason,
                "twal24hNativeWei": str(twal),
                "genesisLegInputWei": str(genesis_leg),
                "founderLegInputWei": str(founder_leg),
                "maxTrancheImpactBps": single,
                "founderLegImpactBps": founder_impact,
                "cumulativeImpactBps": cumulative,
                "trancheCount": policy.tranche_count,
                "binarySearchIterations": policy.binary_search_iterations,
                "twalEvidenceSha256": list(evidence),
            }
        )

    raise_bounds = calculate_raise_bounds(
        capacities,
        min_tranche,
        deployed_max_raise,
        policy.cap_granularity_wei,
    )
    if raise_bounds["executableCapWei"] < deployed_min_raise:
        blockers.append("capacity_below_deployed_min_raise")
    if raise_bounds["executableCapWei"] % 500 != 0:
        blockers.append("capacity_cap_not_genesis_500_wei_aligned")
    net_at_cap = raise_bounds["executableCapWei"] - raise_bounds["executableCapWei"] // 100
    if net_at_cap % 50 != 0:
        blockers.append("capacity_not_ten_tranche_aligned")
    twal_result = evaluate_twal_limits(net_at_cap, basket_eth, twals, policy.maximum_twal_bps)
    for item in twal_result["legs"]:
        if not item["passed"]:
            blockers.append("leg_{}_twal_limit_exceeded".format(item["index"]))
        normalized_legs[item["index"]]["launchAllocationWei"] = str(item["allocationWei"])
        normalized_legs[item["index"]]["twalLimitWei"] = str(item["limitWei"])

    quote_ladder = evaluate_quote_ladder(
        simulation.get("quoteLadder") if isinstance(simulation.get("quoteLadder"), list) else [],
        _mapping(simulation.get("maximumRecommendedOrders"), "maximum recommended orders"),
        policy,
    )
    blockers.extend(quote_ladder["blockers"])

    gas_summary: Optional[Dict[str, Any]] = None
    configured_reserve: Optional[Dict[str, Any]] = None
    gas_reference = references.get("predeployOperationalReserve")
    if (
        predeploy_operational_reserve is None
        or gas_deployment_plan is None
        or gas_shadow_deployment_plan is None
        or founder_gas_evidence is None
        or stateful_rehearsal_archive is None
        or orbit_rpc_archive is None
        or not isinstance(gas_reference, Mapping)
    ):
        blockers.append("predeploy_operational_reserve_missing")
    else:
        try:
            predeploy = _mapping(predeploy_operational_reserve, "predeploy operational reserve")
            if (
                predeploy.get("receiptType") != "metf.phase0.predeploy-operational-reserve"
                or predeploy.get("status") != "PREDEPLOY_ONLY"
                or predeploy.get("launchable") is not False
                or predeploy.get("typedData") is not None
                or predeploy.get("eip712Digest") is not None
                or predeploy.get("chainId") != chain_id
                or _deployment_plan_identity(gas_deployment_plan)
                != _deployment_plan_identity(deployment_receipt)
                or predeploy.get("sourceReplayIdentity")
                != _source_replay_identity(gas_deployment_plan)
                or predeploy.get("sourceReplayIdentity")
                != _source_replay_identity(deployment_receipt)
            ):
                raise CapacityValidationError("predeploy reserve envelope/plan identity mismatch")
            predeploy_bindings = _mapping(predeploy.get("bindings"), "predeploy bindings")
            if predeploy_bindings.get("capacityPolicy") != references.get("capacityPolicy"):
                raise CapacityValidationError("predeploy capacity policy binding mismatch")
            deployment_plan_reference = _mapping(
                predeploy_bindings.get("deploymentPlan"), "predeploy deployment plan reference"
            )
            shadow_deployment_plan_reference = _mapping(
                predeploy_bindings.get("shadowDeploymentPlan"),
                "predeploy shadow deployment plan reference",
            )
            gas_summary, configured_reserve = validate_founder_gas_evidence(
                founder_gas_evidence,
                stateful_rehearsal_archive=stateful_rehearsal_archive,
                orbit_rpc_archive=orbit_rpc_archive,
                deployment_receipt=gas_deployment_plan,
                deployment_receipt_sha256=str(deployment_plan_reference["sha256"]),
                shadow_deployment_receipt=gas_shadow_deployment_plan,
                shadow_deployment_receipt_sha256=str(
                    shadow_deployment_plan_reference["sha256"]
                ),
                snapshot_block=snapshot_block,
                snapshot_hash=snapshot_hash,
                snapshot_timestamp=snapshot_timestamp,
                policy=policy,
            )
            if (
                predeploy.get("gasEvidence") != gas_summary
                or predeploy.get("configuredValidatedOperationalReserve")
                != _decimalize_ints(configured_reserve)
                or _integer(predeploy.get("expiresAt"), "predeploy reserve expiry")
                < snapshot_timestamp
            ):
                raise CapacityValidationError("predeploy reserve recomputation/freshness mismatch")
        except CapacityValidationError:
            blockers.append("predeploy_operational_reserve_invalid")
    supply_split = _validate_supply_split(simulation.get("supplySplit"), blockers)

    weakest_index = min(range(5), key=lambda item: capacities[item])
    weakest = {
        "index": weakest_index,
        "symbol": SYMBOLS[weakest_index],
        "capacityNetRaiseWei": str(capacities[weakest_index]),
    }
    raise_human = {key: str(value) for key, value in raise_bounds.items()}
    fork_metadata = {
        "source": simulation.get("source"),
        "persistentFork": True,
        "cleanGit": True,
        "observedHeadBlock": head_block,
        "observedHeadTimestamp": head_timestamp,
        "trancheCount": policy.tranche_count,
        "binarySearchIterations": policy.binary_search_iterations,
    }

    if blockers:
        blocked = _blocked_receipt(
            chain_id=chain_id,
            snapshot_block=snapshot_block,
            snapshot_hash=snapshot_hash,
            snapshot_timestamp=snapshot_timestamp,
            blockers=blockers,
            bindings=references,
            policy=policy_json,
        )
        blocked.update(
            {
                "livePolicy": live_policy,
                "forkSimulation": fork_metadata,
                "legCapacities": normalized_legs,
                "weakestLeg": weakest,
                "raise": raise_human,
                "quoteLadder": quote_ladder,
                "gasEvidence": gas_summary,
                "configuredValidatedOperationalReserve": (
                    _decimalize_ints(configured_reserve)
                    if configured_reserve is not None
                    else None
                ),
                "supplySplit": supply_split,
                "reproduceCommand": simulation.get("reproduceCommand"),
            }
        )
        return blocked

    contracts = _mapping(deployment_receipt.get("contracts"), "Task10 contracts")
    genesis = _address(
        _mapping(contracts.get("genesisEscrow"), "Task10 GenesisEscrow").get("address"),
        "Task10 GenesisEscrow address",
    )
    receipt_data = {
        "chainId": str(chain_id),
        "genesis": genesis,
        "routesHash": routes_hash,
        "seedConfigHash": seed_hash,
        "snapshotBlock": str(snapshot_block),
        "snapshotTimestamp": str(snapshot_timestamp),
        "cap": str(raise_bounds["executableCapWei"]),
        "founderNotional": str(founder_notional),
        "expiresAt": str(snapshot_timestamp + policy.freshness_seconds),
        "nonce": str(nonce),
    }
    digest = capacity_receipt_digest(receipt_data)
    return {
        "receiptType": "metf.phase0.capacity",
        "schemaVersion": 1,
        "launchable": True,
        "status": "PASS",
        "blockers": [],
        "chainId": chain_id,
        "snapshot": {
            "blockNumber": snapshot_block,
            "blockHash": snapshot_hash,
            "timestamp": snapshot_timestamp,
        },
        "bindings": dict(references),
        "policy": policy_json,
        "formulaVersion": "metf-capacity-v3",
        "livePolicy": live_policy,
        "forkSimulation": fork_metadata,
        "legCapacities": normalized_legs,
        "weakestLeg": weakest,
        "raise": raise_human,
        "quoteLadder": quote_ladder,
        "gasEvidence": gas_summary,
        "configuredValidatedOperationalReserve": _decimalize_ints(configured_reserve or {}),
        "supplySplit": supply_split,
        "receiptData": receipt_data,
        "typedData": _typed_data(receipt_data, digest),
        "eip712Digest": digest,
        "reproduceCommand": simulation.get("reproduceCommand"),
    }


def _python_for_task10() -> str:
    if sys.version_info >= (3, 10):
        return sys.executable
    return (
        shutil.which("python3.13")
        or shutil.which("python3.12")
        or shutil.which("python3.11")
        or ""
    )


def _validate_task10(
    path: Path, repo_root: Path, build_info_path: Optional[Path] = None
) -> Optional[str]:
    python = _python_for_task10()
    if not python or build_info_path is None:
        return "task10_validator_runtime_unavailable"
    result = subprocess.run(
        [
            python,
            str(repo_root / "contracts" / "script" / "deployment_receipt.py"),
            "validate",
            str(path),
            "--build-info",
            str(build_info_path),
            "--schema",
            str(repo_root / "deployments" / "schema.json"),
        ],
        cwd=repo_root,
        env=closed_environment(),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    return None if result.returncode == 0 else "task10_semantics_invalid"


def _validate_task11_bundle(
    admission: Mapping[str, Any],
    references: Mapping[str, Any],
    repo_root: Path,
    chain_id: int,
) -> Optional[str]:
    try:
        from .admission_input import InputValidationError, load_admission_input

        input_reference = _mapping(admission.get("inputConfig"), "Task12 inputConfig")
        reference, path, _payload = _safe_artifact(repo_root, input_reference, "Task12 inputConfig")
        context = load_admission_input(path, repo_root=repo_root, expected_chain_id=chain_id)
        if (
            context.route_candidate_manifest.file != references["routeCandidate"]["file"]
            or context.route_candidate_manifest.sha256 != references["routeCandidate"]["sha256"]
            or context.deployment_receipt.file != references["deploymentReceipt"]["file"]
            or context.deployment_receipt.sha256 != references["deploymentReceipt"]["sha256"]
            or admission.get("inputConfig") != reference
        ):
            return "task11_bundle_binding_invalid"
    except (InputValidationError, CapacityValidationError, OSError, ValueError):
        return "task11_semantics_invalid"
    return None


def _validate_task12(receipt: Mapping[str, Any], path: Path, repo_root: Path) -> Optional[str]:
    try:
        from .receipt import ReceiptValidationError, validate_receipt_semantics

        validate_receipt_semantics(receipt, evidence_root=path.parent, repo_root=repo_root)
    except (ReceiptValidationError, OSError, ValueError):
        return "task12_semantics_invalid"
    return None


def _require_clean_tracked_artifacts(repo_root: Path, paths: Sequence[Path]) -> str:
    status = subprocess.run(
        ["git", "status", "--porcelain=v1", "--untracked-files=all"],
        cwd=repo_root,
        env=closed_environment(),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    if status.returncode != 0 or status.stdout:
        raise CapacityValidationError("capacity simulation requires the exact clean evidence commit")
    head = subprocess.run(
        ["git", "rev-parse", "HEAD"],
        cwd=repo_root,
        env=closed_environment(),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    if head.returncode != 0:
        raise CapacityValidationError("capacity simulation cannot resolve Git HEAD")
    commit = head.stdout.decode().strip()
    if COMMIT_RE.fullmatch(commit) is None:
        raise CapacityValidationError("capacity simulation Git HEAD is malformed")
    root = repo_root.resolve()
    for path in paths:
        relative = path.resolve().relative_to(root).as_posix()
        check = subprocess.run(
            ["git", "ls-files", "--error-unmatch", "--", relative],
            cwd=root,
            env=closed_environment(),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        blob = subprocess.run(
            ["git", "show", "{}:{}".format(commit, relative)],
            cwd=root,
            env=closed_environment(),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        if check.returncode != 0 or blob.returncode != 0 or blob.stdout != path.read_bytes():
            raise CapacityValidationError("capacity evidence is not the exact tracked HEAD blob: {}".format(relative))
    return commit


def _run_fork_simulation(
    *,
    repo_root: Path,
    request: Mapping[str, Any],
    paths: Mapping[str, Path],
    references: Mapping[str, Any],
) -> Mapping[str, Any]:
    """Execute Foundry now; an authored PASS simulation is never an input."""

    commit = _require_clean_tracked_artifacts(repo_root, tuple(paths.values()))
    payload = {
        "schemaVersion": 1,
        "manifestType": "metf.phase0.capacity-simulation-input",
        "gitCommit": commit,
        "chainId": request.get("chainId"),
        "snapshotBlock": request.get("snapshotBlock"),
        "snapshotBlockHash": request.get("snapshotBlockHash"),
        "snapshotTimestamp": request.get("snapshotTimestamp"),
        "capacityPolicyPath": paths["capacityPolicy"].relative_to(repo_root).as_posix(),
        "routeCandidatePath": paths["routeCandidate"].relative_to(repo_root).as_posix(),
        "deploymentReceiptPath": paths["deploymentReceipt"].relative_to(repo_root).as_posix(),
        "admissionReceiptPath": paths["admissionReceipt"].relative_to(repo_root).as_posix(),
        "capacityPolicySha256": references["capacityPolicy"]["sha256"],
        "routeCandidateSha256": references["routeCandidate"]["sha256"],
        "deploymentReceiptSha256": references["deploymentReceipt"]["sha256"],
        "admissionReceiptSha256": references["admissionReceipt"]["sha256"],
    }
    with tempfile.NamedTemporaryFile("w", suffix=".json", dir=repo_root, delete=False) as handle:
        json.dump(payload, handle, sort_keys=True, separators=(",", ":"))
        handle.write("\n")
        input_path = Path(handle.name)
    try:
        command = [
            "forge",
            "script",
            "script/CapacitySimulation.s.sol:CapacitySimulation",
            "--sig",
            "simulate(string)",
            "../" + input_path.name,
            "-vv",
        ]
        result = subprocess.run(
            command,
            cwd=repo_root / "contracts",
            env=closed_environment({
                "FOUNDRY_PROFILE": "task13_capacity",
                "FOUNDRY_OUT": "out-task13",
                "FOUNDRY_CACHE_PATH": "cache-task13",
            }),
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
        )
    finally:
        input_path.unlink(missing_ok=True)
    if result.returncode != 0:
        raise CapacityValidationError("Foundry capacity simulation failed")
    marker = "CAPACITY_SIMULATION_JSON:"
    rows = [line.split(marker, 1)[1].strip() for line in result.stdout.splitlines() if marker in line]
    if len(rows) != 1:
        raise CapacityValidationError("Foundry simulation did not emit one canonical JSON result")
    return _strict_json(rows[0].encode(), "Foundry simulation")


def _crosscheck_digest_with_solidity(
    repo_root: Path, receipt_data: Mapping[str, Any], expected_digest: str
) -> None:
    payload = {"receiptData": dict(receipt_data)}
    with tempfile.NamedTemporaryFile("w", suffix=".json", dir=repo_root, delete=False) as handle:
        json.dump(payload, handle, sort_keys=True, separators=(",", ":"))
        handle.write("\n")
        input_path = Path(handle.name)
    try:
        result = subprocess.run(
            [
                "forge",
                "script",
                "script/CapacitySimulation.s.sol:CapacitySimulation",
                "--sig",
                "crossCheckDigest(string)",
                "../" + input_path.name,
                "-vv",
            ],
            cwd=repo_root / "contracts",
            env=closed_environment({
                "FOUNDRY_PROFILE": "task13_capacity",
                "FOUNDRY_OUT": "out-task13",
                "FOUNDRY_CACHE_PATH": "cache-task13",
            }),
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
        )
    finally:
        input_path.unlink(missing_ok=True)
    marker = "CAPACITY_SOLIDITY_DIGEST:"
    rows = [line.split(marker, 1)[1].strip().lower() for line in result.stdout.splitlines() if marker in line]
    if result.returncode != 0 or rows != [expected_digest.lower()]:
        raise CapacityValidationError("Solidity CapacityReceipt.digest cross-check failed")


def _crosscheck_digest_with_viem(
    repo_root: Path, typed_data: Mapping[str, Any], expected_digest: str
) -> None:
    """Round-trip the emitted JSON strings through Node/viem without coercion."""

    script = """
import { hashTypedData } from 'viem';
let raw = '';
for await (const chunk of process.stdin) raw += chunk;
const typed = JSON.parse(raw);
const digest = hashTypedData({
  domain: typed.domain,
  types: typed.types,
  primaryType: typed.primaryType,
  message: typed.message,
});
process.stdout.write(digest + '\\n');
"""
    result = subprocess.run(
        ["node", "--input-type=module", "--eval", script],
        cwd=repo_root / "website",
        env=closed_environment(),
        input=json.dumps(dict(typed_data), sort_keys=True, separators=(",", ":")),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    if result.returncode != 0 or result.stdout.strip().lower() != expected_digest.lower():
        raise CapacityValidationError("Node/viem CapacityReceipt digest cross-check failed")


def build_predeploy_operational_reserve(
    request: Mapping[str, Any], *, repo_root: Path
) -> Dict[str, Any]:
    """Build the unsigned budget-only proof used before any deployment.

    This artifact can never become a launch authorization and intentionally has
    no EIP-712 payload. The later capacity receipt independently requires a
    finalized live graph and launchable admission evidence.
    """

    if not isinstance(request, Mapping):
        raise CapacityValidationError("predeploy reserve request must be an object")
    _, _, _, _, _, parsed_references = _parse_predeploy_request(request)
    references_value = _mapping(parsed_references, "predeploy references")
    _exact(
        references_value,
        {
            "capacityPolicy",
            "deploymentPlan",
            "shadowDeploymentPlan",
            "deploymentBuildInfo",
            "founderGasEvidence",
        },
        "predeploy references",
    )
    root = repo_root.resolve()
    references: Dict[str, Any] = {}
    artifacts: Dict[str, Any] = {}
    paths: Dict[str, Path] = {}
    for key in (
        "capacityPolicy",
        "deploymentPlan",
        "shadowDeploymentPlan",
        "deploymentBuildInfo",
        "founderGasEvidence",
    ):
        reference, path, payload = _safe_artifact(root, references_value[key], key)
        references[key] = reference
        paths[key] = path
        artifacts[key] = payload
    gas_bundle = _mapping(artifacts["founderGasEvidence"], "operational gas evidence")
    for evidence_key in ("statefulRehearsalArchive", "orbitRpcArchive"):
        reference, path, payload = _safe_artifact(
            root, gas_bundle.get(evidence_key), "operational gas {}".format(evidence_key)
        )
        if reference != gas_bundle.get(evidence_key):
            raise CapacityValidationError("operational gas archive reference mismatch")
        paths[evidence_key] = path
        artifacts[evidence_key] = payload
    policy = CapacityPolicy.parse(artifacts["capacityPolicy"])
    if _validate_task10(paths["deploymentPlan"], root, paths["deploymentBuildInfo"]) is not None:
        raise CapacityValidationError("Task10 source-final dry-run semantics are invalid")
    if _validate_task10(
        paths["shadowDeploymentPlan"], root, paths["deploymentBuildInfo"]
    ) is not None:
        raise CapacityValidationError("Task10 shadow dry-run semantics are invalid")
    _require_clean_tracked_artifacts(root, tuple(paths.values()))
    return _assemble_predeploy_operational_reserve(
        request,
        deployment_plan=artifacts["deploymentPlan"],
        shadow_deployment_plan=artifacts["shadowDeploymentPlan"],
        founder_gas_evidence=artifacts["founderGasEvidence"],
        stateful_rehearsal_archive=artifacts["statefulRehearsalArchive"],
        orbit_rpc_archive=artifacts["orbitRpcArchive"],
        references=references,
        policy=policy,
    )


def build_capacity_receipt(request: Mapping[str, Any], *, repo_root: Path) -> Dict[str, Any]:
    """Authenticate all artifacts, run Foundry, and emit an unsigned receipt.

    Missing or semantically incomplete Task-10/11/12 evidence returns UNKNOWN
    with no typed data.  Malformed or hash-mismatched caller input is rejected.
    """

    if not isinstance(request, Mapping):
        raise CapacityValidationError("capacity request must be an object")
    forbidden = {
        "minExecutableTrancheWei",
        "forkSimulation",
        "privateKey",
        "signature",
        "digest",
        "capacity",
        "gasReserveWei",
        "supplySplit",
    }
    if any(key in request for key in forbidden):
        raise CapacityValidationError("request contains a forbidden caller-controlled field")
    _exact(
        request,
        {"chainId", "snapshotBlock", "snapshotBlockHash", "snapshotTimestamp", "nonce", "references"},
        "capacity request",
    )
    references_value = _mapping(request.get("references"), "references")
    base_reference_keys = {
        "capacityPolicy",
        "routeCandidate",
        "deploymentReceipt",
        "admissionReceipt",
        "predeployOperationalReserve",
    }
    if frozenset(references_value) != frozenset(base_reference_keys):
        raise CapacityValidationError("references fields are not exact")
    root = repo_root.resolve()
    references: Dict[str, Any] = {}
    artifacts: Dict[str, Any] = {}
    paths: Dict[str, Path] = {}
    for key in (
        "capacityPolicy",
        "routeCandidate",
        "deploymentReceipt",
        "admissionReceipt",
        "predeployOperationalReserve",
    ):
        if key not in references_value:
            continue
        reference, path, payload = _safe_artifact(root, references_value[key], key)
        references[key] = reference
        paths[key] = path
        artifacts[key] = payload

    predeploy = _mapping(artifacts["predeployOperationalReserve"], "predeploy operational reserve")
    predeploy_bindings = _mapping(predeploy.get("bindings"), "predeploy bindings")
    for evidence_key, artifact_key in (
        ("deploymentPlan", "gasDeploymentPlan"),
        ("shadowDeploymentPlan", "gasShadowDeploymentPlan"),
        ("deploymentBuildInfo", "deploymentBuildInfo"),
        ("founderGasEvidence", "founderGasEvidence"),
    ):
        reference, path, payload = _safe_artifact(
            root, predeploy_bindings.get(evidence_key), "predeploy {}".format(evidence_key)
        )
        paths[artifact_key] = path
        artifacts[artifact_key] = payload
    gas_bundle = _mapping(artifacts["founderGasEvidence"], "operational gas evidence")
    for evidence_key in ("statefulRehearsalArchive", "orbitRpcArchive"):
        reference, path, payload = _safe_artifact(
            root, gas_bundle.get(evidence_key), "operational gas {}".format(evidence_key)
        )
        if reference != gas_bundle.get(evidence_key):
            raise CapacityValidationError("operational gas archive reference mismatch")
        paths[evidence_key] = path
        artifacts[evidence_key] = payload

    policy = CapacityPolicy.parse(artifacts["capacityPolicy"])
    chain_id = _integer(request.get("chainId"), "chainId", 1)
    snapshot_block = _integer(request.get("snapshotBlock"), "snapshotBlock", 1)
    snapshot_hash = _hash(request.get("snapshotBlockHash"), "snapshotBlockHash")
    snapshot_timestamp = _integer(request.get("snapshotTimestamp"), "snapshotTimestamp", 1)
    _integer(request.get("nonce"), "nonce")
    policy_json = policy.as_json(references["capacityPolicy"]["sha256"])
    semantic_blockers = []
    task10_blocker = _validate_task10(
        paths["deploymentReceipt"], root, paths["deploymentBuildInfo"]
    )
    if task10_blocker:
        semantic_blockers.append(task10_blocker)
    deployment_status = artifacts["deploymentReceipt"].get("deploymentStatus")
    if deployment_status in {"dry-run", "local-rehearsal", "untrusted-rpc-archive"}:
        semantic_blockers.append("task18_live_finalization_evidence_required")
    else:
        semantic_blockers.append("task10_deployment_status_invalid")
    task11_blocker = _validate_task11_bundle(
        artifacts["admissionReceipt"], references, root, chain_id
    )
    if task11_blocker:
        semantic_blockers.append(task11_blocker)
    task12_blocker = _validate_task12(artifacts["admissionReceipt"], paths["admissionReceipt"], root)
    if task12_blocker:
        semantic_blockers.append(task12_blocker)
    if _validate_task10(
        paths["gasDeploymentPlan"], root, paths["deploymentBuildInfo"]
    ) is not None:
        semantic_blockers.append("predeploy_task10_plan_semantics_invalid")
    if _validate_task10(
        paths["gasShadowDeploymentPlan"], root, paths["deploymentBuildInfo"]
    ) is not None:
        semantic_blockers.append("predeploy_shadow_task10_plan_semantics_invalid")
    if semantic_blockers:
        return _blocked_receipt(
            chain_id=chain_id,
            snapshot_block=snapshot_block,
            snapshot_hash=snapshot_hash,
            snapshot_timestamp=snapshot_timestamp,
            blockers=semantic_blockers,
            bindings=references,
            policy=policy_json,
        )

    simulation = _run_fork_simulation(
        repo_root=root,
        request=request,
        paths=paths,
        references=references,
    )
    receipt = _assemble_authenticated_capacity_receipt(
        request,
        route_candidate=artifacts["routeCandidate"],
        deployment_receipt=artifacts["deploymentReceipt"],
        admission_receipt=artifacts["admissionReceipt"],
        fork_simulation=simulation,
        predeploy_operational_reserve=artifacts.get("predeployOperationalReserve"),
        gas_deployment_plan=artifacts.get("gasDeploymentPlan"),
        gas_shadow_deployment_plan=artifacts.get("gasShadowDeploymentPlan"),
        founder_gas_evidence=artifacts.get("founderGasEvidence"),
        stateful_rehearsal_archive=artifacts.get("statefulRehearsalArchive"),
        orbit_rpc_archive=artifacts.get("orbitRpcArchive"),
        references=references,
        policy=policy,
    )
    if receipt["launchable"]:
        _crosscheck_digest_with_solidity(root, receipt["receiptData"], receipt["eip712Digest"])
        _crosscheck_digest_with_viem(root, receipt["typedData"], receipt["eip712Digest"])
    return receipt


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Build a predeploy reserve proof or postdeploy unsigned mETF capacity receipt"
    )
    parser.add_argument("--content-addressed-input", type=Path, required=True)
    parser.add_argument("--predeploy", action="store_true")
    parser.add_argument("--output", type=Path)
    parser.add_argument("--repo-root", type=Path, default=Path(__file__).resolve().parents[2])
    args = parser.parse_args(argv)
    root = args.repo_root.resolve()
    input_path = args.content_addressed_input.resolve()
    try:
        relative_input = input_path.relative_to(root).as_posix()
        expected_path = (
            "release/predeploy-reserve-request.json"
            if args.predeploy
            else "release/capacity-request.json"
        )
        if relative_input != expected_path:
            raise CapacityValidationError("production request path must be {}".format(expected_path))
        request = _strict_json(
            input_path.read_bytes(),
            "predeploy reserve request" if args.predeploy else "capacity request",
        )
        _require_clean_tracked_artifacts(root, (input_path,))
        receipt = (
            build_predeploy_operational_reserve(request, repo_root=root)
            if args.predeploy
            else build_capacity_receipt(request, repo_root=root)
        )
    except (CapacityValidationError, OSError, ValueError) as exc:
        print("capacity receipt error: {}".format(exc), file=sys.stderr)
        return 1
    encoded = json.dumps(receipt, sort_keys=True, indent=2) + "\n"
    if args.output is None:
        sys.stdout.write(encoded)
    else:
        output = args.output.resolve()
        try:
            output.relative_to(root)
        except ValueError:
            print("capacity receipt error: output must stay inside repo_root", file=sys.stderr)
            return 1
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(encoded)
    return 0


__all__ = (
    "CapacityPolicy",
    "CapacityValidationError",
    "build_capacity_receipt",
    "build_predeploy_operational_reserve",
    "calculate_configured_operational_reserve",
    "calculate_genesis_policy",
    "calculate_raise_bounds",
    "capacity_receipt_digest",
    "evaluate_quote_ladder",
    "evaluate_twal_limits",
)


if __name__ == "__main__":
    raise SystemExit(main())
