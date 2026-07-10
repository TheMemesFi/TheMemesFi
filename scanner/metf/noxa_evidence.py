"""Content-addressed runtime-semantic evidence for unverified NOXA contracts.

NOXA's Robinhood contracts are not source-verified.  This evidence path never
substitutes an explorer label for source: it binds the exact stateRoot-proven
runtime, the launchpad's SHA-256-pinned frontend ABI, and the fail-closed EVM
analysis in :mod:`scanner.metf.evm_semantics`.
"""

from __future__ import annotations

import base64
import binascii
from dataclasses import dataclass
import hashlib
import json
import re
from typing import Any, Mapping, Sequence, Tuple
import urllib.request

from .evm_semantics import (
    NOXA_FRONTEND_SHA256,
    NOXA_FRONTEND_URL,
    NOXA_LOCKER_CODEHASH,
    verify_noxa_locker_runtime,
    verify_noxa_token_runtime,
)
from .rpc import keccak256_hex
from .source_rebuild import SourceRebuildError, strict_json


CHAIN_ID = 4663
NOXA_LOCKER_ADDRESS = "0x7f03effbd7ceb22a3f80dd468f67ef27826acd85"
ADDRESS_RE = re.compile(r"^0x[0-9a-f]{40}$")
HASH_RE = re.compile(r"^0x[0-9a-f]{64}$")
SHA_RE = re.compile(r"^[0-9a-f]{64}$")


class NoxaEvidenceError(RuntimeError):
    pass


@dataclass(frozen=True)
class NoxaLockerEvidence:
    locker_address: str
    locker_runtime: str
    locker_codehash: str
    runtime_evidence_sha256: Tuple[str, ...]
    frontend_raw: bytes


@dataclass(frozen=True)
class NoxaTokenEvidence:
    token_address: str
    token_runtime: str
    token_codehash: str
    runtime_evidence_sha256: Tuple[str, ...]
    v3_factory: str
    locker_evidence_sha256: str


def _address(value: Any, label: str) -> str:
    normalized = str(value or "").lower()
    if ADDRESS_RE.fullmatch(normalized) is None:
        raise NoxaEvidenceError("{} is not a canonical address".format(label))
    return normalized


def _hash(value: Any, label: str) -> str:
    normalized = str(value or "").lower()
    if HASH_RE.fullmatch(normalized) is None:
        raise NoxaEvidenceError("{} is not bytes32".format(label))
    return normalized


def _sha(value: Any, label: str) -> str:
    normalized = str(value or "").lower()
    if SHA_RE.fullmatch(normalized) is None:
        raise NoxaEvidenceError("{} is not SHA-256".format(label))
    return normalized


def _runtime(value: Any, label: str) -> str:
    if not isinstance(value, str) or not value.startswith("0x") or len(value) <= 2:
        raise NoxaEvidenceError("{} is not runtime bytecode".format(label))
    try:
        bytes.fromhex(value[2:])
    except ValueError as exc:
        raise NoxaEvidenceError("{} is malformed hex".format(label)) from exc
    return value.lower()


def _runtime_evidence(value: Any, label: str) -> Tuple[str, ...]:
    if not isinstance(value, list) or len(value) != 2:
        raise NoxaEvidenceError("{} must name code and account-proof evidence".format(label))
    normalized = tuple(_sha(item, label) for item in value)
    if len(set(normalized)) != 2:
        raise NoxaEvidenceError("{} evidence is duplicated".format(label))
    return normalized


def _canonical(payload: Mapping[str, Any]) -> bytes:
    return (
        json.dumps(payload, sort_keys=True, indent=2, separators=(",", ": "))
        + "\n"
    ).encode()


def fetch_noxa_frontend() -> bytes:
    request = urllib.request.Request(
        NOXA_FRONTEND_URL,
        headers={"User-Agent": "metf-admission-scanner/1"},
    )
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            raw = response.read()
    except Exception as exc:
        raise NoxaEvidenceError("NOXA frontend fetch failed") from exc
    if hashlib.sha256(raw).hexdigest() != NOXA_FRONTEND_SHA256:
        raise NoxaEvidenceError("NOXA frontend SHA-256 changed")
    return raw


def build_noxa_locker_archive(
    *,
    locker_address: str,
    locker_runtime: str,
    runtime_evidence_sha256: Sequence[str],
    frontend_raw: bytes,
) -> bytes:
    address = _address(locker_address, "NOXA locker")
    runtime = _runtime(locker_runtime, "NOXA locker runtime")
    evidence = _runtime_evidence(list(runtime_evidence_sha256), "NOXA locker runtime")
    if address != NOXA_LOCKER_ADDRESS:
        raise NoxaEvidenceError("NOXA locker address is not the Robinhood binding")
    if hashlib.sha256(frontend_raw).hexdigest() != NOXA_FRONTEND_SHA256:
        raise NoxaEvidenceError("NOXA frontend SHA-256 changed")
    try:
        verify_noxa_locker_runtime(runtime, frontend_raw)
    except Exception as exc:
        raise NoxaEvidenceError("NOXA locker semantic proof failed") from exc
    return _canonical(
        {
            "kind": "noxa-locker-semantics-v1",
            "schemaVersion": 1,
            "chainId": CHAIN_ID,
            "frontend": {
                "url": NOXA_FRONTEND_URL,
                "sha256": NOXA_FRONTEND_SHA256,
                "bodyBase64": base64.b64encode(frontend_raw).decode("ascii"),
            },
            "locker": {
                "address": address,
                "runtimeHex": runtime,
                "runtimeCodehash": NOXA_LOCKER_CODEHASH,
                "runtimeEvidenceSha256": list(evidence),
            },
        }
    )


def parse_noxa_locker_archive(raw: bytes) -> NoxaLockerEvidence:
    try:
        payload = strict_json(raw, "NOXA locker archive")
    except SourceRebuildError as exc:
        raise NoxaEvidenceError(str(exc)) from exc
    if not isinstance(payload, Mapping) or set(payload) != {
        "kind", "schemaVersion", "chainId", "frontend", "locker"
    }:
        raise NoxaEvidenceError("NOXA locker archive fields are not exact")
    if (
        payload.get("kind") != "noxa-locker-semantics-v1"
        or payload.get("schemaVersion") != 1
        or payload.get("chainId") != CHAIN_ID
    ):
        raise NoxaEvidenceError("NOXA locker archive identity is wrong")
    frontend = payload.get("frontend")
    locker = payload.get("locker")
    if not isinstance(frontend, Mapping) or set(frontend) != {
        "url", "sha256", "bodyBase64"
    }:
        raise NoxaEvidenceError("NOXA frontend fields are not exact")
    if not isinstance(locker, Mapping) or set(locker) != {
        "address", "runtimeHex", "runtimeCodehash", "runtimeEvidenceSha256"
    }:
        raise NoxaEvidenceError("NOXA locker fields are not exact")
    if frontend.get("url") != NOXA_FRONTEND_URL or _sha(
        frontend.get("sha256"), "NOXA frontend"
    ) != NOXA_FRONTEND_SHA256:
        raise NoxaEvidenceError("NOXA frontend binding changed")
    try:
        frontend_raw = base64.b64decode(frontend.get("bodyBase64"), validate=True)
    except (TypeError, ValueError, binascii.Error) as exc:
        raise NoxaEvidenceError("NOXA frontend body is invalid base64") from exc
    if hashlib.sha256(frontend_raw).hexdigest() != NOXA_FRONTEND_SHA256:
        raise NoxaEvidenceError("NOXA frontend body digest is wrong")
    address = _address(locker.get("address"), "NOXA locker")
    runtime = _runtime(locker.get("runtimeHex"), "NOXA locker runtime")
    codehash = _hash(locker.get("runtimeCodehash"), "NOXA locker runtimeCodehash")
    evidence = _runtime_evidence(
        locker.get("runtimeEvidenceSha256"), "NOXA locker runtime"
    )
    if address != NOXA_LOCKER_ADDRESS or codehash != NOXA_LOCKER_CODEHASH:
        raise NoxaEvidenceError("NOXA Robinhood locker binding is wrong")
    if keccak256_hex(runtime).lower() != codehash:
        raise NoxaEvidenceError("NOXA locker runtimeCodehash is forged")
    try:
        verify_noxa_locker_runtime(runtime, frontend_raw)
    except Exception as exc:
        raise NoxaEvidenceError("NOXA locker semantic replay failed") from exc
    return NoxaLockerEvidence(address, runtime, codehash, evidence, frontend_raw)


def build_noxa_token_archive(
    *,
    token_address: str,
    token_runtime: str,
    token_codehash: str,
    runtime_evidence_sha256: Sequence[str],
    v3_factory: str,
    locker_evidence_sha256: str,
) -> bytes:
    address = _address(token_address, "NOXA token")
    runtime = _runtime(token_runtime, "NOXA token runtime")
    codehash = _hash(token_codehash, "NOXA token runtimeCodehash")
    evidence = _runtime_evidence(list(runtime_evidence_sha256), "NOXA token runtime")
    factory = _address(v3_factory, "NOXA v3 factory")
    locker_digest = _sha(locker_evidence_sha256, "NOXA locker evidence")
    if keccak256_hex(runtime).lower() != codehash:
        raise NoxaEvidenceError("NOXA token runtimeCodehash is forged")
    try:
        verify_noxa_token_runtime(
            runtime,
            expected_codehash=codehash,
            expected_v3_factory=factory,
        )
    except Exception as exc:
        raise NoxaEvidenceError("NOXA token semantic proof failed") from exc
    return _canonical(
        {
            "kind": "noxa-token-semantics-v1",
            "schemaVersion": 1,
            "chainId": CHAIN_ID,
            "lockerEvidenceSha256": locker_digest,
            "v3Factory": factory,
            "token": {
                "address": address,
                "runtimeHex": runtime,
                "runtimeCodehash": codehash,
                "runtimeEvidenceSha256": list(evidence),
            },
        }
    )


def parse_noxa_token_archive(raw: bytes) -> NoxaTokenEvidence:
    try:
        payload = strict_json(raw, "NOXA token archive")
    except SourceRebuildError as exc:
        raise NoxaEvidenceError(str(exc)) from exc
    if not isinstance(payload, Mapping) or set(payload) != {
        "kind", "schemaVersion", "chainId", "lockerEvidenceSha256", "v3Factory", "token"
    }:
        raise NoxaEvidenceError("NOXA token archive fields are not exact")
    if (
        payload.get("kind") != "noxa-token-semantics-v1"
        or payload.get("schemaVersion") != 1
        or payload.get("chainId") != CHAIN_ID
    ):
        raise NoxaEvidenceError("NOXA token archive identity is wrong")
    token = payload.get("token")
    if not isinstance(token, Mapping) or set(token) != {
        "address", "runtimeHex", "runtimeCodehash", "runtimeEvidenceSha256"
    }:
        raise NoxaEvidenceError("NOXA token fields are not exact")
    address = _address(token.get("address"), "NOXA token")
    runtime = _runtime(token.get("runtimeHex"), "NOXA token runtime")
    codehash = _hash(token.get("runtimeCodehash"), "NOXA token runtimeCodehash")
    evidence = _runtime_evidence(token.get("runtimeEvidenceSha256"), "NOXA token runtime")
    factory = _address(payload.get("v3Factory"), "NOXA v3 factory")
    locker_digest = _sha(payload.get("lockerEvidenceSha256"), "NOXA locker evidence")
    if keccak256_hex(runtime).lower() != codehash:
        raise NoxaEvidenceError("NOXA token runtimeCodehash is forged")
    try:
        verify_noxa_token_runtime(
            runtime,
            expected_codehash=codehash,
            expected_v3_factory=factory,
        )
    except Exception as exc:
        raise NoxaEvidenceError("NOXA token semantic replay failed") from exc
    return NoxaTokenEvidence(address, runtime, codehash, evidence, factory, locker_digest)
