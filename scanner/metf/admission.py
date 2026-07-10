"""Fail-closed admission semantics.

Only results produced by scanner-owned RPC or collector code can admit.  Pure
evaluators in this module are useful for deterministic tests and future
collectors, but deliberately carry ``FIXTURE`` origin until a collector binds
their inputs to archived upstream responses.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
from enum import Enum
import re
from typing import Any, Dict, Mapping, Sequence, Set, Tuple


MANDATORY_GATES: Tuple[str, ...] = (
    "bytecode",
    "admin_code_freeze",
    "route_roundtrip",
    "lp_lock",
    "holder_concentration",
    "minimum_twal",
    "age",
    "trading_continuity",
)

BURN_ADDRESSES = {
    "0x0000000000000000000000000000000000000000",
    "0x000000000000000000000000000000000000dead",
}
EXCLUDABLE_CONTRACT_CLASSIFICATIONS = {"pool", "locker"}
ADDRESS_RE = re.compile(r"^0x[0-9a-fA-F]{40}$")
CODEHASH_RE = re.compile(r"^0x[0-9a-fA-F]{64}$")
SHA256_RE = re.compile(r"^[0-9a-fA-F]{64}$")
ZERO_HASH = "0x" + "00" * 32


class GateStatus(str, Enum):
    PASS = "pass"
    FAIL = "fail"
    UNKNOWN = "unknown"


class EvidenceOrigin(str, Enum):
    NONE = "none"
    AUTHORED = "authored"
    FIXTURE = "fixture-nonlaunchable"
    SCANNER_RPC = "scanner-rpc"
    SCANNER_COLLECTOR = "scanner-collector"


TRUSTED_PASS_ORIGINS = {
    EvidenceOrigin.SCANNER_RPC,
    EvidenceOrigin.SCANNER_COLLECTOR,
}


@dataclass(frozen=True)
class GateResult:
    name: str
    status: GateStatus
    detail: str
    evidence_sha256: Tuple[str, ...] = ()
    origin: EvidenceOrigin = EvidenceOrigin.NONE

    def to_dict(self) -> Dict[str, Any]:
        return {
            "status": self.status.value,
            "detail": self.detail,
            "origin": self.origin.value,
            "evidenceSha256": list(self.evidence_sha256),
        }


@dataclass(frozen=True)
class AdmissionDecision:
    admitted: bool
    gates: Mapping[str, GateResult]
    blockers: Tuple[str, ...]

    def to_dict(self) -> Dict[str, Any]:
        return {
            "admitted": self.admitted,
            "blockers": list(self.blockers),
            "gates": {name: self.gates[name].to_dict() for name in MANDATORY_GATES},
        }


def _valid_sha256(value: Any) -> bool:
    return isinstance(value, str) and SHA256_RE.fullmatch(value) is not None


def _valid_codehash(value: Any) -> bool:
    return (
        isinstance(value, str)
        and CODEHASH_RE.fullmatch(value) is not None
        and value.lower() != ZERO_HASH
    )


def _valid_address(value: Any) -> bool:
    return isinstance(value, str) and ADDRESS_RE.fullmatch(value) is not None


def _fixture(name: str, status: GateStatus, detail: str) -> GateResult:
    return GateResult(name, status, detail, origin=EvidenceOrigin.FIXTURE)


def decide_admission(gates: Mapping[str, GateResult]) -> AdmissionDecision:
    """Recompute the mandatory truth table; caller-provided decisions are ignored."""

    normalized: Dict[str, GateResult] = {}
    blockers = []
    for name in MANDATORY_GATES:
        result = gates.get(name)
        if result is None:
            result = GateResult(name, GateStatus.UNKNOWN, "mandatory evidence missing")
        elif result.name != name:
            raise ValueError("gate key/name mismatch: {} != {}".format(name, result.name))
        elif not isinstance(result.status, GateStatus):
            raise ValueError("invalid status for gate {}".format(name))
        elif result.status is GateStatus.PASS and (
            result.origin not in TRUSTED_PASS_ORIGINS
            or not result.evidence_sha256
            or any(not _valid_sha256(digest) for digest in result.evidence_sha256)
        ):
            result = GateResult(
                name,
                GateStatus.UNKNOWN,
                "PASS lacks scanner-owned archived evidence",
                result.evidence_sha256,
                result.origin,
            )
        normalized[name] = result
        if result.status is not GateStatus.PASS:
            blockers.append(name)
    return AdmissionDecision(not blockers, normalized, tuple(blockers))


def evaluate_authored_evidence(name: str, _payload: Mapping[str, Any]) -> GateResult:
    """Authored JSON is data, never an authority capable of producing PASS."""

    return GateResult(
        name,
        GateStatus.UNKNOWN,
        "authored evidence is not a scanner-owned semantic proof",
        origin=EvidenceOrigin.AUTHORED,
    )


def evaluate_holder_concentration(
    total_supply: int,
    holders: Sequence[Mapping[str, Any]],
    max_share_bps: int,
    *,
    complete: bool,
) -> GateResult:
    name = "holder_concentration"
    if complete is not True:
        return _fixture(name, GateStatus.UNKNOWN, "holder pagination is incomplete")
    if isinstance(total_supply, bool) or not isinstance(total_supply, int) or total_supply <= 0:
        return _fixture(name, GateStatus.UNKNOWN, "positive total supply not proven")
    if (
        isinstance(max_share_bps, bool)
        or not isinstance(max_share_bps, int)
        or not 0 < max_share_bps <= 10_000
    ):
        return _fixture(name, GateStatus.UNKNOWN, "invalid concentration threshold")
    if not holders:
        return _fixture(name, GateStatus.UNKNOWN, "holder set is empty")

    seen = set()
    accounted = 0
    circulating = 0
    largest_balance = 0
    largest_address = ""
    for holder in holders:
        if not isinstance(holder, Mapping):
            return _fixture(name, GateStatus.UNKNOWN, "holder entry is malformed")
        address = str(holder.get("address") or "").lower()
        balance = holder.get("balance")
        if (
            not _valid_address(address)
            or address in seen
            or isinstance(balance, bool)
            or not isinstance(balance, int)
            or balance < 0
        ):
            return _fixture(name, GateStatus.UNKNOWN, "holder entry is invalid or duplicated")
        seen.add(address)
        accounted += balance
        if accounted > total_supply:
            return _fixture(name, GateStatus.UNKNOWN, "holder balances exceed total supply")

        if address in BURN_ADDRESSES:
            continue
        if holder.get("conservativelyIncluded") is True:
            # No EOA claim is made. Unknown/unclassified contracts remain in the
            # concentration denominator and can themselves be the largest
            # holder; only positively proven pools/lockers are excluded.
            circulating += balance
            if balance > largest_balance:
                largest_balance = balance
                largest_address = address
            continue
        if holder.get("isContract") is True:
            if (
                holder.get("classification") in EXCLUDABLE_CONTRACT_CLASSIFICATIONS
                and holder.get("classificationVerified") is True
                and _valid_codehash(holder.get("codehash"))
                and _valid_sha256(holder.get("classificationEvidenceSha256"))
            ):
                continue
            if (
                holder.get("classification") == "other"
                and holder.get("classificationVerified") is True
                and _valid_codehash(holder.get("codehash"))
                and _valid_sha256(holder.get("classificationEvidenceSha256"))
            ):
                circulating += balance
                if balance > largest_balance:
                    largest_balance = balance
                    largest_address = address
                continue
            else:
                return _fixture(
                    name,
                    GateStatus.UNKNOWN,
                    "contract holder {} lacks verified classification".format(address),
                )
        if holder.get("isContract") is not False:
            return _fixture(name, GateStatus.UNKNOWN, "holder type is not proven")
        circulating += balance
        if balance > largest_balance:
            largest_balance = balance
            largest_address = address

    if accounted != total_supply:
        return _fixture(name, GateStatus.UNKNOWN, "holder pagination does not reconcile total supply")
    if circulating <= 0:
        return _fixture(name, GateStatus.UNKNOWN, "circulating holder denominator is zero")

    passes = largest_balance * 10_000 <= max_share_bps * circulating
    share_bps = largest_balance * 10_000 // circulating
    status = GateStatus.PASS if passes else GateStatus.FAIL
    return _fixture(
        name,
        status,
        "largest non-excluded holder {} has {} bps of classified circulating supply (limit {} bps)".format(
            largest_address or "none", share_bps, max_share_bps
        ),
    )


def evaluate_lp_lock(
    positions: Sequence[Mapping[str, Any]],
    minimum_locked_usd_micros: int,
    trusted_locker_codehashes: Set[str],
    *,
    complete: bool,
) -> GateResult:
    name = "lp_lock"
    if (
        isinstance(minimum_locked_usd_micros, bool)
        or not isinstance(minimum_locked_usd_micros, int)
        or minimum_locked_usd_micros <= 0
    ):
        return _fixture(name, GateStatus.UNKNOWN, "invalid minimum locked value")
    if not positions:
        return _fixture(name, GateStatus.UNKNOWN, "no LP positions supplied")

    trusted = {value.lower() for value in trusted_locker_codehashes if _valid_codehash(value)}
    verified_locked = 0
    uncertain_locked = 0
    seen_positions = set()
    for position in positions:
        if not isinstance(position, Mapping):
            return _fixture(name, GateStatus.UNKNOWN, "LP position is malformed")
        owner = str(position.get("owner") or "").lower()
        pool = str(position.get("poolAddress") or "").lower()
        value = position.get("lockedUsdMicros")
        if (
            position.get("venue") not in ("v2", "v3")
            or not _valid_address(owner)
            or not _valid_address(pool)
            or isinstance(value, bool)
            or not isinstance(value, int)
            or value < 0
            or position.get("positionBelongsToPool") is not True
            or position.get("ownershipVerified") is not True
            or position.get("valuationVerified") is not True
            or not _valid_sha256(position.get("ownerEvidenceSha256"))
            or not _valid_sha256(position.get("positionEvidenceSha256"))
            or not _valid_sha256(position.get("valuationEvidenceSha256"))
        ):
            return _fixture(name, GateStatus.UNKNOWN, "LP ownership, position or valuation is unverified")

        venue = str(position.get("venue"))
        if venue == "v3":
            position_id = position.get("positionId")
            if (
                isinstance(position_id, bool)
                or not isinstance(position_id, int)
                or position_id < 0
            ):
                return _fixture(
                    name,
                    GateStatus.UNKNOWN,
                    "v3 LP position identity is missing or malformed",
                )
            identity = (venue, pool, "positionId", position_id)
        else:
            lp_token = str(position.get("lpTokenAddress") or "").lower()
            if not _valid_address(lp_token) or lp_token != pool:
                return _fixture(
                    name,
                    GateStatus.UNKNOWN,
                    "v2 LP-token identity is missing or does not match the pool",
                )
            # A v2 pool is itself the fungible LP token, so one enumerated
            # position exists per current holder, not per pool.  Omitting the
            # holder from the identity would incorrectly reject every pool with
            # more than one LP holder as a duplicate.
            identity = (venue, pool, "lpTokenHolder", lp_token, owner)
        if identity in seen_positions:
            return _fixture(name, GateStatus.UNKNOWN, "duplicate LP position identity")
        seen_positions.add(identity)

        owner_kind = position.get("ownerKind")
        if owner in BURN_ADDRESSES:
            if owner_kind != "burn":
                return _fixture(
                    name,
                    GateStatus.UNKNOWN,
                    "burn ownership is not classified consistently",
                )
            verified_locked += value
            continue
        if owner_kind in ("eoa", "unlocked-contract"):
            # Complete enumeration must include unlocked positions as well. They
            # contribute zero, but their existence is not an unknown fact and
            # must not prevent the scanner from proving that the locked subset
            # falls below the minimum.
            if position.get("lockVerified") is not False:
                return _fixture(
                    name,
                    GateStatus.UNKNOWN,
                    "unlocked LP owner is not classified consistently",
                )
            continue
        if owner_kind in ("unknown", "locker-candidate"):
            # The position is real and valued, but its custody semantics are not
            # proven.  Preserve its full value as a conservative upper bound.
            # This allows a hard FAIL when even every uncertain position being
            # locked could not reach the policy minimum.
            uncertain_locked += value
            continue
        if owner_kind != "locker":
            return _fixture(name, GateStatus.UNKNOWN, "LP owner classification is missing")
        codehash = str(position.get("ownerCodehash") or "").lower()
        if (
            not _valid_codehash(codehash)
            or codehash not in trusted
            or position.get("lockVerified") is not True
        ):
            return _fixture(name, GateStatus.UNKNOWN, "locker contract is not semantically verified")
        verified_locked += value

    if verified_locked >= minimum_locked_usd_micros:
        status = GateStatus.PASS
    elif complete is not True:
        status = GateStatus.UNKNOWN
    elif verified_locked + uncertain_locked < minimum_locked_usd_micros:
        status = GateStatus.FAIL
    else:
        status = GateStatus.UNKNOWN
    return _fixture(
        name,
        status,
        "verified locked value {} micros; uncertain upper bound {} micros; enumeration {}; {} minimum {} micros".format(
            verified_locked,
            uncertain_locked,
            "complete" if complete is True else "incomplete",
            ">=" if status is GateStatus.PASS else "potentially reaches" if status is GateStatus.UNKNOWN else "cannot reach",
            minimum_locked_usd_micros,
        ),
    )


def evaluate_route_roundtrip(
    payload: Mapping[str, Any], maximum_roundtrip_loss_bps: int
) -> GateResult:
    name = "route_roundtrip"
    if (
        isinstance(maximum_roundtrip_loss_bps, bool)
        or not isinstance(maximum_roundtrip_loss_bps, int)
        or not 0 <= maximum_roundtrip_loss_bps < 10_000
    ):
        return _fixture(name, GateStatus.UNKNOWN, "invalid roundtrip loss policy")
    amount_in = payload.get("nativeInputWei")
    buy_out = payload.get("buyTokenOut")
    amount_out = payload.get("nativeOutputWei")
    if any(isinstance(value, bool) or not isinstance(value, int) or value <= 0 for value in (amount_in, buy_out, amount_out)):
        return _fixture(name, GateStatus.UNKNOWN, "roundtrip amounts are incomplete")
    if payload.get("buySuccess") is not True:
        return _fixture(name, GateStatus.FAIL, "buy leg failed")
    if payload.get("transferSuccess") is not True:
        return _fixture(name, GateStatus.FAIL, "wallet transfer leg failed")
    if payload.get("sellSuccess") is not True:
        return _fixture(name, GateStatus.FAIL, "sell leg failed")
    passes = amount_out * 10_000 >= amount_in * (10_000 - maximum_roundtrip_loss_bps)
    loss_bps = max(0, (amount_in - amount_out) * 10_000 // amount_in)
    return _fixture(
        name,
        GateStatus.PASS if passes else GateStatus.FAIL,
        "roundtrip loss {} bps (limit {} bps)".format(loss_bps, maximum_roundtrip_loss_bps),
    )


def evaluate_twal(
    *,
    samples: Sequence[Mapping[str, Any]],
    minimum_twal_usd_micros: int,
    minimum_observation_seconds: int,
    maximum_sample_gap_seconds: int,
    snapshot_timestamp: int,
    complete: bool,
) -> GateResult:
    name = "minimum_twal"
    policy_values = (
        minimum_twal_usd_micros,
        minimum_observation_seconds,
        maximum_sample_gap_seconds,
        snapshot_timestamp,
    )
    if complete is not True:
        return _fixture(name, GateStatus.UNKNOWN, "TWAL pagination is incomplete")
    if any(isinstance(value, bool) or not isinstance(value, int) or value <= 0 for value in policy_values):
        return _fixture(name, GateStatus.UNKNOWN, "TWAL policy is invalid")
    if len(samples) < 2:
        return _fixture(name, GateStatus.UNKNOWN, "TWAL samples are incomplete")

    previous_timestamp = None
    previous_liquidity = None
    start_timestamp = None
    doubled_area = 0
    for sample in samples:
        timestamp = sample.get("timestamp") if isinstance(sample, Mapping) else None
        liquidity = sample.get("liquidityUsdMicros") if isinstance(sample, Mapping) else None
        if (
            isinstance(timestamp, bool)
            or not isinstance(timestamp, int)
            or isinstance(liquidity, bool)
            or not isinstance(liquidity, int)
            or timestamp <= 0
            or liquidity < 0
            or timestamp > snapshot_timestamp
        ):
            return _fixture(name, GateStatus.UNKNOWN, "TWAL sample values are malformed or future-dated")
        if previous_timestamp is None:
            start_timestamp = timestamp
        else:
            gap = timestamp - previous_timestamp
            if gap <= 0 or gap > maximum_sample_gap_seconds:
                return _fixture(name, GateStatus.UNKNOWN, "TWAL timestamps are gapped or unordered")
            doubled_area += (int(previous_liquidity) + liquidity) * gap
        previous_timestamp = timestamp
        previous_liquidity = liquidity

    if previous_timestamp != snapshot_timestamp:
        return _fixture(name, GateStatus.UNKNOWN, "TWAL does not terminate at snapshot time")
    observed = int(previous_timestamp) - int(start_timestamp)
    if observed < minimum_observation_seconds:
        return _fixture(name, GateStatus.FAIL, "TWAL observation window is too short")
    passes = doubled_area >= minimum_twal_usd_micros * 2 * observed
    twal = doubled_area // (2 * observed)
    return _fixture(
        name,
        GateStatus.PASS if passes else GateStatus.FAIL,
        "TWAL {} USD-micros (minimum {})".format(twal, minimum_twal_usd_micros),
    )


def evaluate_age(
    *,
    created_at_timestamp: int,
    snapshot_timestamp: int,
    expected_snapshot_timestamp: int,
    minimum_age_seconds: int,
    source_verified: bool,
) -> GateResult:
    name = "age"
    values = (created_at_timestamp, snapshot_timestamp, expected_snapshot_timestamp, minimum_age_seconds)
    if source_verified is not True:
        return _fixture(name, GateStatus.UNKNOWN, "creation source is unverified")
    if any(isinstance(value, bool) or not isinstance(value, int) or value <= 0 for value in values):
        return _fixture(name, GateStatus.UNKNOWN, "age timestamps are invalid")
    if snapshot_timestamp != expected_snapshot_timestamp or created_at_timestamp > snapshot_timestamp:
        return _fixture(name, GateStatus.UNKNOWN, "age is not bound to the pinned snapshot")
    age_seconds = snapshot_timestamp - created_at_timestamp
    return _fixture(
        name,
        GateStatus.PASS if age_seconds >= minimum_age_seconds else GateStatus.FAIL,
        "age {} seconds (minimum {})".format(age_seconds, minimum_age_seconds),
    )


def evaluate_trading_continuity(
    days: Sequence[Mapping[str, Any]],
    *,
    minimum_days: int,
    snapshot_date: str,
    complete: bool,
) -> GateResult:
    name = "trading_continuity"
    if complete is not True:
        return _fixture(name, GateStatus.UNKNOWN, "trading pagination is incomplete")
    if isinstance(minimum_days, bool) or not isinstance(minimum_days, int) or minimum_days <= 0:
        return _fixture(name, GateStatus.UNKNOWN, "continuity policy is invalid")
    try:
        expected_end = date.fromisoformat(snapshot_date)
    except (TypeError, ValueError):
        return _fixture(name, GateStatus.UNKNOWN, "snapshot date is invalid")
    if len(days) < minimum_days:
        return _fixture(name, GateStatus.FAIL, "continuity window is too short")

    parsed = []
    for day in days:
        if not isinstance(day, Mapping):
            return _fixture(name, GateStatus.UNKNOWN, "continuity day is malformed")
        try:
            current = date.fromisoformat(day.get("date"))
        except (TypeError, ValueError):
            return _fixture(name, GateStatus.UNKNOWN, "continuity date is invalid")
        trades = day.get("tradeCount")
        volume = day.get("volumeUsdMicros")
        if (
            isinstance(trades, bool)
            or not isinstance(trades, int)
            or trades <= 0
        ):
            return _fixture(name, GateStatus.FAIL, "zero or invalid trading day")
        if volume is not None and (
            isinstance(volume, bool) or not isinstance(volume, int) or volume <= 0
        ):
            return _fixture(name, GateStatus.FAIL, "zero or invalid trading volume")
        parsed.append(current)
    if parsed[-1] != expected_end:
        return _fixture(name, GateStatus.UNKNOWN, "continuity does not end at snapshot date")
    for previous, current in zip(parsed, parsed[1:]):
        if current != previous + timedelta(days=1):
            return _fixture(name, GateStatus.UNKNOWN, "continuity dates are not consecutive")
    return _fixture(name, GateStatus.PASS, "{} consecutive trading days".format(len(parsed)))


def unimplemented_gate(name: str) -> GateResult:
    if name not in MANDATORY_GATES:
        raise ValueError("unknown gate {}".format(name))
    return GateResult(
        name,
        GateStatus.UNKNOWN,
        "scanner-owned collector is not implemented; launch admission is blocked",
    )
