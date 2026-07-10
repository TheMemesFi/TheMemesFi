#!/usr/bin/env python3
"""Fail-closed Robinhood 46630 deployment/rehearsal planner.

The runner performs read-only network checks and produces a transaction plan.
It contains no transaction sender and never decrypts a wallet. A later reviewed
executor may consume an authorized, fully simulated plan; this preparation
module deliberately cannot send a transaction.
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import sys
import tempfile
from typing import Any, Dict, List, Mapping, MutableMapping, Optional, Sequence
import urllib.error
import urllib.parse
import urllib.request

from deployment_receipt import _keccak_bytes
from task18.generate_low_raise_harness import (
    OUTPUT as LOW_RAISE_HARNESS_SOURCE,
    SOURCE as PRODUCTION_GENESIS_SOURCE,
    GenerationError,
    render as render_low_raise_harness,
)


CHAIN_ID = 46_630
FORBIDDEN_MAINNET_CHAIN_ID = 4_663
CANONICAL_RPC = "https://rpc.testnet.chain.robinhood.com"
CANONICAL_EXPLORER = "https://explorer.testnet.chain.robinhood.com"
DEDICATED_DEPLOYER = "0x6D1bBdF7A16f474946E47Af7554e78AFbAB3A6C2"
BROADCAST_CONFIRMATION = (
    "BROADCAST ROBINHOOD TESTNET 46630 0x6D1bBdF7A16f474946E47Af7554e78AFbAB3A6C2"
)

POOL_MANAGER = "0x8366a39cc670b4001a1121b8f6a443a643e40951"
POSITION_MANAGER = "0x58daec3116aae6d93017baaea7749052e8a04fa7"
PERMIT2 = "0x000000000022d473030f116ddee9f6b43ac78ba3"
UNIVERSAL_ROUTER = "0x8876789976decbfcbbbe364623c63652db8c0904"
QUOTER = "0x8dc178efb8111bb0973dd9d722ebeff267c98f94"
STATE_VIEW = "0xf3334192d15450cdd385c8b70e03f9a6bd9e673b"

# One faucet claim is exactly 0.01 test ETH. The exact-production lane cannot
# execute Genesis because the production constructor enforces a 1 ETH floor.
# The separate harness lane uses a 0.006 ETH raise and recycles a fraction of
# its earned Genesis fee for the Zap round trip.
ONE_FAUCET_CLAIM_WEI = 10**16
TARGET_EXECUTION_CEILING_WEI = 9 * 10**15
PRODUCTION_MIN_RAISE_WEI = 10**18
PRODUCTION_MINIMAL_BASKET_WEI = 5
PRODUCTION_MINIMAL_LP_NATIVE_WEI = 1

HARNESS_GENESIS_CAPITAL_WEI = 6 * 10**15
HARNESS_MIN_EXECUTABLE_TRANCHE_WEI = 594 * 10**12
HARNESS_RESERVED_FEE_WEI = HARNESS_GENESIS_CAPITAL_WEI // 100
HARNESS_BASKET_BUDGET_WEI = HARNESS_GENESIS_CAPITAL_WEI - HARNESS_RESERVED_FEE_WEI
HARNESS_TRANCHE_COUNT = 10
HARNESS_TRANCHE_WEI = HARNESS_BASKET_BUDGET_WEI // HARNESS_TRANCHE_COUNT
HARNESS_LEG_WEI = HARNESS_TRANCHE_WEI // 5
HARNESS_FOUNDER_BASKET_WEI = 5
HARNESS_LP_NATIVE_WEI = 1
HARNESS_FOUNDER_SEED_WEI = HARNESS_FOUNDER_BASKET_WEI + HARNESS_LP_NATIVE_WEI
HARNESS_ZAP_BUY_WEI = 500
HARNESS_PARTICIPANT_DEPOSIT_WEI = HARNESS_GENESIS_CAPITAL_WEI // 2
HARNESS_WITHDRAWAL_WEI = 600 * 10**12

MEASURED_GAS_UNITS = 47_124_297
GAS_UNITS_UPPER_BOUND = 100_000_000
GAS_SAFETY_NUMERATOR = 5  # 2x measured price plus 25 percent total margin.
GAS_SAFETY_DENOMINATOR = 2

EXACT_PRODUCTION_CONTRACT_KEYS = (
    "metf",
    "basketVault",
    "zapRouter",
    "feeCollector",
    "feeHook",
    "genesisEscrow",
    "liquiditySeedEscrow",
    "liquidityLock",
)

ADDRESS_RE = re.compile(r"^0x[0-9a-fA-F]{40}$")
HASH_RE = re.compile(r"^0x[0-9a-fA-F]{64}$")
HEX_QUANTITY_RE = re.compile(r"^0x(?:0|[1-9a-fA-F][0-9a-fA-F]*)$")
READ_ONLY_RPC_METHODS = frozenset(
    {
        "eth_chainId",
        "eth_getBalance",
        "eth_getTransactionCount",
        "eth_gasPrice",
        "eth_getBlockByNumber",
        "eth_getCode",
        "eth_call",
    }
)
SECRET_ENV_NAMES = frozenset(
    {
        "PRIVATE_KEY",
        "ETH_PRIVATE_KEY",
        "MNEMONIC",
        "SEED_PHRASE",
        "ETH_PASSWORD",
        "KEYSTORE_PASSWORD",
    }
)
FORBIDDEN_EVIDENCE_TERMS = (
    "privatekey",
    "private_key",
    "mnemonic",
    "seedphrase",
    "seed_phrase",
    "password",
    "ciphertext",
    "keystorepath",
    "keystore_path",
)


class PreflightError(RuntimeError):
    pass


class BroadcastBlocked(RuntimeError):
    pass


@dataclass(frozen=True)
class WalletBinding:
    address: str
    kind: str


def build_testnet_harness_source() -> tuple[str, Dict[str, Any]]:
    """Verify and return the committed one-delta Task-18 harness."""

    try:
        production = PRODUCTION_GENESIS_SOURCE.read_text(encoding="utf-8")
        generated = LOW_RAISE_HARNESS_SOURCE.read_text(encoding="utf-8")
        expected = render_low_raise_harness(production)
    except (OSError, GenerationError) as exc:
        raise PreflightError("Task-18 low-raise harness cannot be derived") from exc
    if generated != expected:
        raise PreflightError("Task-18 low-raise harness drift; run generator --check")
    encoded = generated.encode("utf-8")
    identity = {
        "productionContract": "GenesisEscrow",
        "harnessContract": "GenesisEscrowLowRaiseHarness",
        "semanticDeltaCount": 1,
        "semanticDelta": "minRaise floor: Math.max(1 ether, requiredRaise) -> requiredRaise",
        "productionSourceSha256": hashlib.sha256(production.encode("utf-8")).hexdigest(),
        "sourceSha256": hashlib.sha256(encoded).hexdigest(),
        "generatedSourcePath": "script/task18/GenesisEscrowLowRaiseHarness.sol",
    }
    return generated, identity


def _strict_object(pairs: Sequence[tuple[str, Any]]) -> Dict[str, Any]:
    result: Dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise PreflightError("JSON contains a duplicate key")
        result[key] = value
    return result


def _strict_json_bytes(raw: bytes, label: str) -> Dict[str, Any]:
    if len(raw) > 4_000_000:
        raise PreflightError(f"{label} is unexpectedly large")
    try:
        value = json.loads(raw.decode("utf-8"), object_pairs_hook=_strict_object)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise PreflightError(f"{label} is not strict JSON") from exc
    if not isinstance(value, dict):
        raise PreflightError(f"{label} must be a JSON object")
    return value


def _normalize_address(value: Any, label: str) -> str:
    if not isinstance(value, str) or ADDRESS_RE.fullmatch(value) is None:
        raise PreflightError(f"{label} is not an address")
    return value.lower()


def _quantity(value: Any, label: str) -> int:
    if not isinstance(value, str) or HEX_QUANTITY_RE.fullmatch(value) is None:
        raise PreflightError(f"{label} is not a canonical RPC quantity")
    return int(value, 16)


def _codehash(code: Any, label: str) -> str:
    if not isinstance(code, str) or not code.startswith("0x") or len(code) % 2 != 0:
        raise PreflightError(f"{label} returned malformed bytecode")
    try:
        raw = bytes.fromhex(code[2:])
    except ValueError as exc:
        raise PreflightError(f"{label} returned malformed bytecode") from exc
    if not raw:
        raise PreflightError(f"{label} has no deployed code")
    return "0x" + _keccak_bytes(raw).hex()


def _word_address(value: Any, label: str) -> str:
    if not isinstance(value, str) or not value.startswith("0x") or len(value) != 66:
        raise PreflightError(f"{label} did not return one ABI word")
    return _normalize_address("0x" + value[-40:], label)


def inspect_keystore(path: Path, expected_address: str) -> WalletBinding:
    expected = _normalize_address(expected_address, "dedicated deployer")
    try:
        info = path.lstat()
    except OSError as exc:
        raise PreflightError("local wallet file is missing") from exc
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode):
        raise PreflightError("local wallet file must be a regular non-symlink file")
    if info.st_uid != os.getuid():
        raise PreflightError("local wallet file must be owned by the current user")
    if stat.S_IMODE(info.st_mode) != 0o600:
        raise PreflightError("local wallet file must have mode 0600")
    try:
        raw = path.read_bytes()
    except OSError as exc:
        raise PreflightError("local wallet file cannot be read") from exc
    data = _strict_json_bytes(raw, "local wallet file")
    crypto = data.get("crypto", data.get("Crypto"))
    if data.get("version") != 3 or not isinstance(crypto, dict):
        raise PreflightError("only an encrypted Web3 keystore v3 is accepted")
    required_crypto = ("cipher", "ciphertext", "cipherparams", "kdf", "kdfparams", "mac")
    if any(key not in crypto for key in required_crypto):
        raise PreflightError("only an encrypted Web3 keystore v3 is accepted")
    raw_address = data.get("address")
    if not isinstance(raw_address, str) or re.fullmatch(r"[0-9a-fA-F]{40}", raw_address) is None:
        raise PreflightError("encrypted wallet address is missing")
    actual = _normalize_address("0x" + raw_address, "encrypted wallet address")
    if actual != expected or actual != DEDICATED_DEPLOYER.lower():
        raise PreflightError("wallet is not bound to the dedicated deployer")
    return WalletBinding(address=actual, kind="encrypted-web3-v3")


class ReadOnlyHttpTransport:
    def __init__(self, rpc_url: str) -> None:
        if rpc_url != CANONICAL_RPC:
            raise PreflightError("only the canonical Robinhood testnet RPC is allowed")
        self.rpc_url = rpc_url
        self._request_id = 1

    def rpc(self, method: str, params: List[object]) -> object:
        if method not in READ_ONLY_RPC_METHODS:
            raise PreflightError("runner attempted a non-read-only RPC method")
        payload = json.dumps(
            {"jsonrpc": "2.0", "id": self._request_id, "method": method, "params": params},
            separators=(",", ":"),
        ).encode("utf-8")
        self._request_id += 1
        request = urllib.request.Request(
            self.rpc_url,
            data=payload,
            headers={
                "Content-Type": "application/json",
                "Accept": "application/json",
                "User-Agent": "metf-testnet-preflight/1",
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=20) as response:
                raw = response.read(4_000_001)
        except (OSError, urllib.error.URLError) as exc:
            raise PreflightError(f"read-only RPC request failed: {method}") from exc
        body = _strict_json_bytes(raw, f"RPC response {method}")
        if body.get("error") is not None or "result" not in body:
            raise PreflightError(f"read-only RPC returned an error: {method}")
        return body["result"]

    def get_json(self, url: str) -> object:
        parsed = urllib.parse.urlparse(url)
        canonical = urllib.parse.urlparse(CANONICAL_EXPLORER)
        if parsed.scheme != "https" or parsed.netloc != canonical.netloc:
            raise PreflightError("explorer preflight escaped the canonical host")
        request = urllib.request.Request(
            url,
            headers={"Accept": "application/json", "User-Agent": "metf-testnet-preflight/1"},
            method="GET",
        )
        try:
            with urllib.request.urlopen(request, timeout=20) as response:
                raw = response.read(4_000_001)
        except (OSError, urllib.error.URLError) as exc:
            raise PreflightError("read-only explorer request failed") from exc
        return _strict_json_bytes(raw, "explorer response")


def _rlp_encode_bytes(value: bytes) -> bytes:
    if len(value) == 1 and value[0] < 0x80:
        return value
    if len(value) <= 55:
        return bytes((0x80 + len(value),)) + value
    size = (len(value).bit_length() + 7) // 8
    return bytes((0xB7 + size,)) + len(value).to_bytes(size, "big") + value


def _rlp_encode_list(values: Sequence[bytes]) -> bytes:
    body = b"".join(_rlp_encode_bytes(value) for value in values)
    if len(body) <= 55:
        return bytes((0xC0 + len(body),)) + body
    size = (len(body).bit_length() + 7) // 8
    return bytes((0xF7 + size,)) + len(body).to_bytes(size, "big") + body


def _create_address(sender: str, nonce: int) -> str:
    normalized = _normalize_address(sender, "CREATE sender")
    if nonce < 0:
        raise PreflightError("CREATE nonce cannot be negative")
    nonce_bytes = b"" if nonce == 0 else nonce.to_bytes((nonce.bit_length() + 7) // 8, "big")
    encoded = _rlp_encode_list((bytes.fromhex(normalized[2:]), nonce_bytes))
    return "0x" + _keccak_bytes(encoded)[-20:].hex()


CONTROLLED_INFRASTRUCTURE_ACTIONS = tuple(
    [
        "deploy:actor:guardian",
        "deploy:actor:feeRecipient",
        "deploy:actor:opener",
        "deploy:actor:keeper",
        "deploy:actor:founder",
        "deploy:actor:participantB",
        "deploy:controlledWeth",
        "deploy:controlledUniversalRouter",
        "deploy:controlledQuoter",
        "deploy:controlledStateView",
        "deploy:controlledV2Factory",
        "deploy:controlledV3Factory",
        "deploy:controlledV2Router",
        "deploy:controlledV3Router",
    ]
    + [f"deploy:controlledToken:{index}" for index in range(5)]
    + [f"deploy:controlledV2Pool:{index}" for index in range(2)]
    + [f"deploy:controlledV3Pool:{index}" for index in range(2, 5)]
    + [f"configure:controlledRoute:{index}" for index in range(5)]
)

EXACT_PRODUCTION_ACTIONS = tuple(
    "laneA:" + action
    for action in (
        "deploy:deploymentFactory",
        "deploy:genesisSystemValidation",
        "deploy:genesisVerification",
        "deploy:liquiditySeedValidation",
        "deploy:genesisEscrow",
        "deploy:liquiditySeedEscrow",
        "deploy:metf",
        "deploy:basketVault",
        "deploy:feeCollector",
        "deploy:zapRouter",
        "deploy:feeHook",
        "setup:setRoute:0",
        "setup:setRoute:1",
        "setup:setRoute:2",
        "setup:setRoute:3",
        "setup:setRoute:4",
        "setup:commitSeedConfig",
        "setup:configureGenesis",
        "setup:configureVault",
        "setup:configureSeed",
        "setup:configureFeeSources",
        "setup:finalizeFeeSources",
        "setup:finalizeRoutes",
        "finalize:sealFactory",
    )
)

TESTNET_HARNESS_GRAPH_ACTIONS = tuple(
    "laneB:" + action
    for action in (
        # Lane B is fully isolated: its factory and three validation-library
        # deployments cannot be confused with Lane A evidence.
        "deploy:deploymentFactory",
        "deploy:genesisSystemValidation",
        "deploy:genesisVerification",
        "deploy:liquiditySeedValidation",
        "deploy:testnetGenesisEscrowHarness",
        "deploy:liquiditySeedEscrow",
        "deploy:metf",
        "deploy:basketVault",
        "deploy:feeCollector",
        "deploy:zapRouter",
        "deploy:feeHook",
        "setup:setRoute:0",
        "setup:setRoute:1",
        "setup:setRoute:2",
        "setup:setRoute:3",
        "setup:setRoute:4",
        "setup:commitSeedConfig",
        "setup:configureGenesis",
        "setup:configureVault",
        "setup:configureSeed",
        "setup:configureFeeSources",
        "setup:finalizeFeeSources",
        "setup:finalizeRoutes",
        "finalize:sealFactory",
    )
)

LIFECYCLE_ACTIONS = tuple(
    [
        "lifecycle:fundFounderSeed",
        "lifecycle:openGenesis",
        "lifecycle:participantADeposit",
        "lifecycle:participantBDeposit",
        "lifecycle:participantAWithdraw",
        "lifecycle:participantATopUp",
        "lifecycle:checkpointV2Start",
        "lifecycle:checkpointV2End",
        "lifecycle:commitGenesis",
    ]
    + [item for index in range(10) for item in (f"lifecycle:commitTranche:{index}", f"lifecycle:executeTranche:{index}")]
    + [
        "lifecycle:seedLockFinalize",
        "lifecycle:claimParticipantA",
        "lifecycle:claimParticipantB",
        "lifecycle:flushGenesisFeeToFeeRecipient",
        "lifecycle:zapBuy",
        "lifecycle:zapApproveForSell",
        "lifecycle:zapSell",
        "lifecycle:inKindRedeem",
    ]
)


def _is_deployment_action(action: str) -> bool:
    return action.startswith("deploy:") or ":deploy:" in action


def _is_direct_create(action: str, phase: str) -> bool:
    return (phase == "controlled-testnet-only" and action.startswith("deploy:")) or action.endswith(
        ":deploy:deploymentFactory"
    )


def _transaction_plan(deployer: str, starting_nonce: int) -> List[Dict[str, Any]]:
    rows: List[Dict[str, Any]] = []
    all_actions = (
        [("controlled-testnet-only", action) for action in CONTROLLED_INFRASTRUCTURE_ACTIONS]
        + [("exact-production-graph", action) for action in EXACT_PRODUCTION_ACTIONS]
        + [("testnet-harness-only", action) for action in TESTNET_HARNESS_GRAPH_ACTIONS]
        + [("harness-lifecycle", action) for action in LIFECYCLE_ACTIONS]
    )
    for offset, (phase, action) in enumerate(all_actions):
        sequence = offset + 1
        nonce = starting_nonce + offset
        is_deploy = _is_deployment_action(action)
        expected_address: Optional[str] = None
        if is_deploy and _is_direct_create(action, phase):
            expected_address = _create_address(deployer, nonce)
        value = 0
        if action in {"lifecycle:participantADeposit", "lifecycle:participantBDeposit"}:
            value = HARNESS_PARTICIPANT_DEPOSIT_WEI
        elif action == "lifecycle:fundFounderSeed":
            value = HARNESS_FOUNDER_SEED_WEI
        rows.append(
            {
                "sequence": sequence,
                "phase": phase,
                "action": action,
                "sender": deployer,
                "nonce": nonce,
                "callTarget": None,
                "calldataKeccak": None,
                "valueWei": value,
                "gasLimitCeiling": 4_000_000 if is_deploy else 1_500_000,
                "expectedAddress": expected_address,
                "expectedRuntimeCodehash": None,
                "simulationStatus": "REQUIRED",
            }
        )
    if len(rows) != 114:
        raise PreflightError("internal transaction plan is incomplete")
    return rows


def _contains_forbidden_evidence_term(value: Any) -> bool:
    if isinstance(value, Mapping):
        for key, item in value.items():
            compact = re.sub(r"[^a-z0-9_]", "", str(key).lower())
            if any(term in compact for term in FORBIDDEN_EVIDENCE_TERMS):
                return True
            if _contains_forbidden_evidence_term(item):
                return True
        return False
    if isinstance(value, list):
        return any(_contains_forbidden_evidence_term(item) for item in value)
    return False


LANE_A_CONTRACT_ACTIONS = {
    "metf": "laneA:deploy:metf",
    "basketVault": "laneA:deploy:basketVault",
    "zapRouter": "laneA:deploy:zapRouter",
    "feeCollector": "laneA:deploy:feeCollector",
    "feeHook": "laneA:deploy:feeHook",
    "genesisEscrow": "laneA:deploy:genesisEscrow",
    "liquiditySeedEscrow": "laneA:deploy:liquiditySeedEscrow",
}
LANE_B_CONTRACT_ACTIONS = {
    "metf": "laneB:deploy:metf",
    "basketVault": "laneB:deploy:basketVault",
    "zapRouter": "laneB:deploy:zapRouter",
    "feeCollector": "laneB:deploy:feeCollector",
    "feeHook": "laneB:deploy:feeHook",
    "genesisEscrow": "laneB:deploy:testnetGenesisEscrowHarness",
    "liquiditySeedEscrow": "laneB:deploy:liquiditySeedEscrow",
}


def _empty_contract_nodes() -> Dict[str, Dict[str, Optional[str]]]:
    return {
        key: {"address": None, "runtimeCodehash": None}
        for key in EXACT_PRODUCTION_CONTRACT_KEYS
    }


def _harness_economics() -> Dict[str, Any]:
    raw_required = (
        HARNESS_MIN_EXECUTABLE_TRANCHE_WEI * 1_000 + 99 - 1
    ) // 99
    derived_min_raise = ((raw_required + 500 - 1) // 500) * 500
    checks = (
        HARNESS_GENESIS_CAPITAL_WEI % 500 == 0
        and HARNESS_RESERVED_FEE_WEI == HARNESS_GENESIS_CAPITAL_WEI // 100
        and HARNESS_BASKET_BUDGET_WEI % 5 == 0
        and HARNESS_BASKET_BUDGET_WEI % HARNESS_TRANCHE_COUNT == 0
        and HARNESS_TRANCHE_WEI == HARNESS_MIN_EXECUTABLE_TRANCHE_WEI
        and HARNESS_TRANCHE_WEI % 5 == 0
        and HARNESS_LEG_WEI > 0
        and HARNESS_TRANCHE_WEI * HARNESS_TRANCHE_COUNT == HARNESS_BASKET_BUDGET_WEI
        and HARNESS_LEG_WEI * 5 == HARNESS_TRANCHE_WEI
        and derived_min_raise == HARNESS_GENESIS_CAPITAL_WEI
    )
    if not checks:
        raise PreflightError("internal harness economics are not exactly divisible")
    return {
        "minExecutableTrancheWei": HARNESS_MIN_EXECUTABLE_TRANCHE_WEI,
        "derivedMinRaiseFormula": "alignUp(ceil(minExecutableTrancheWei*1000/99),500)",
        "derivedMinRaiseWei": derived_min_raise,
        "genesisCapitalWei": HARNESS_GENESIS_CAPITAL_WEI,
        "reservedFeeWei": HARNESS_RESERVED_FEE_WEI,
        "basketBudgetWei": HARNESS_BASKET_BUDGET_WEI,
        "trancheCount": HARNESS_TRANCHE_COUNT,
        "trancheWei": HARNESS_TRANCHE_WEI,
        "legCountPerTranche": 5,
        "legWei": HARNESS_LEG_WEI,
        "founderBasketWei": HARNESS_FOUNDER_BASKET_WEI,
        "lpNativeWei": HARNESS_LP_NATIVE_WEI,
        "founderSeedWei": HARNESS_FOUNDER_SEED_WEI,
        "zapBuyWei": HARNESS_ZAP_BUY_WEI,
        "zapBuyFundingSource": "recycled-genesis-fee",
        "allTenTranchesNonzero": HARNESS_TRANCHE_WEI > 0 and HARNESS_LEG_WEI > 0,
        "allDivisibilityChecksPass": checks,
    }


def _lane_plan() -> Dict[str, Any]:
    _, harness_identity = build_testnet_harness_source()
    return {
        "exactProduction": {
            "label": "exact-production-bytecode",
            "productionEquivalent": True,
            "contractCount": 8,
            "genesisImplementation": "GenesisEscrow",
            "minRaiseWei": PRODUCTION_MIN_RAISE_WEI,
            "seedPolicy": {
                "basketWei": PRODUCTION_MINIMAL_BASKET_WEI,
                "lpNativeWei": PRODUCTION_MINIMAL_LP_NATIVE_WEI,
            },
            "contracts": _empty_contract_nodes(),
            "setupErasureEvidenceRequired": True,
            "setupErasureStatus": "REQUIRED",
            "lifecycleCapitalBlocked": True,
            "lifecycleExecuted": False,
            "blockReason": "unchanged production GenesisEscrow enforces minRaise >= 1 ether",
            "localExactProductionLifecycleEvidence": "script/RehearseGenesis.s.sol",
        },
        "testnetHarness": {
            "label": "testnet-harness-only",
            "productionEquivalent": False,
            "contractCount": 8,
            "genesisImplementation": "GenesisEscrowLowRaiseHarness",
            "semanticDelta": harness_identity,
            "isolatedValidationLibraries": True,
            "contracts": _empty_contract_nodes(),
            "setupErasureEvidenceRequired": True,
            "setupErasureStatus": "REQUIRED",
            "lifecycleCapitalBlocked": False,
            "lifecycleExecuted": False,
            "economics": _harness_economics(),
        },
    }


def _validated_evidence_contracts(
    value: Any,
    label: str,
    action_map: Mapping[str, str],
    simulated_by_action: Mapping[str, Mapping[str, Any]],
) -> Dict[str, Dict[str, str]]:
    if not isinstance(value, Mapping) or set(value) != set(EXACT_PRODUCTION_CONTRACT_KEYS):
        raise PreflightError(f"{label} must attest exactly eight contracts")
    result: Dict[str, Dict[str, str]] = {}
    for key in EXACT_PRODUCTION_CONTRACT_KEYS:
        node = value.get(key)
        if not isinstance(node, Mapping) or set(node) != {"address", "runtimeCodehash"}:
            raise PreflightError(f"{label}.{key} is malformed")
        address = _normalize_address(node.get("address"), f"{label}.{key}.address")
        codehash = node.get("runtimeCodehash")
        if not isinstance(codehash, str) or HASH_RE.fullmatch(codehash) is None or codehash == "0x" + "0" * 64:
            raise PreflightError(f"{label}.{key}.runtimeCodehash is missing")
        if key != "liquidityLock":
            simulated = simulated_by_action[action_map[key]]
            if address != simulated["expectedAddress"] or codehash.lower() != simulated["expectedRuntimeCodehash"]:
                raise PreflightError(f"{label}.{key} differs from transaction simulation")
        result[key] = {"address": address, "runtimeCodehash": codehash.lower()}
    expected_lock = _create_address(result["liquiditySeedEscrow"]["address"], 1)
    if result["liquidityLock"]["address"] != expected_lock:
        raise PreflightError(f"{label}.liquidityLock is not the SeedEscrow nonce-one child")
    return result


def _merge_simulation(
    transactions: List[Dict[str, Any]],
    lanes: MutableMapping[str, Any],
    evidence: Optional[Mapping[str, Any]],
    deployer: str,
    starting_nonce: int,
) -> bool:
    if evidence is None:
        return False
    if _contains_forbidden_evidence_term(evidence):
        raise PreflightError("simulation evidence contains a forbidden credential field")
    if evidence.get("receiptType") != "metf.phase0.testnet-local-simulation":
        raise PreflightError("simulation evidence has the wrong receipt type")
    if evidence.get("chainId") != CHAIN_ID:
        raise PreflightError("simulation evidence has the wrong chain")
    if _normalize_address(evidence.get("deployer"), "simulation deployer") != deployer:
        raise PreflightError("simulation evidence has the wrong deployer")
    if evidence.get("startingNonce") != starting_nonce:
        raise PreflightError("simulation evidence has the wrong starting nonce")
    rows = evidence.get("transactions")
    if not isinstance(rows, list) or len(rows) != len(transactions):
        raise PreflightError("simulation evidence transaction count is incomplete")
    total_gas_used = 0
    simulated_by_action: Dict[str, Mapping[str, Any]] = {}
    for planned, simulated in zip(transactions, rows):
        if not isinstance(simulated, Mapping):
            raise PreflightError("simulation transaction is malformed")
        if simulated.get("sequence") != planned["sequence"] or simulated.get("action") != planned["action"]:
            raise PreflightError("simulation transaction order differs from the plan")
        if (
            _normalize_address(simulated.get("sender"), "simulation sender") != deployer
            or simulated.get("nonce") != planned["nonce"]
            or simulated.get("valueWei") != planned["valueWei"]
        ):
            raise PreflightError("simulation transaction envelope differs from the plan")
        if simulated.get("status") != "PASS":
            raise PreflightError("simulation transaction did not pass")
        gas_used = simulated.get("gasUsed")
        if not isinstance(gas_used, int) or gas_used <= 0:
            raise PreflightError("simulation transaction gas is missing")
        total_gas_used += gas_used
        calldata_keccak = simulated.get("calldataKeccak")
        if not isinstance(calldata_keccak, str) or HASH_RE.fullmatch(calldata_keccak) is None:
            raise PreflightError("simulation transaction calldata hash is missing")
        call_target = simulated.get("callTarget")
        if call_target is not None:
            call_target = _normalize_address(call_target, "simulation call target")
        if _is_direct_create(planned["action"], planned["phase"]):
            if call_target is not None:
                raise PreflightError("direct CREATE transaction unexpectedly has a call target")
        elif call_target is None:
            raise PreflightError("simulation transaction call target is missing")
        expected_address = simulated.get("expectedAddress")
        expected_hash = simulated.get("expectedRuntimeCodehash")
        if _is_deployment_action(planned["action"]):
            expected_address = _normalize_address(expected_address, "simulated deployment address")
            if not isinstance(expected_hash, str) or HASH_RE.fullmatch(expected_hash) is None or expected_hash == "0x" + "0" * 64:
                raise PreflightError("simulated deployment codehash is missing")
            if planned["expectedAddress"] is not None and expected_address != planned["expectedAddress"]:
                raise PreflightError("simulated CREATE address differs from the deterministic plan")
        else:
            expected_address = None
            expected_hash = None
        planned["expectedAddress"] = expected_address
        planned["expectedRuntimeCodehash"] = expected_hash.lower() if isinstance(expected_hash, str) else None
        planned["callTarget"] = call_target
        planned["calldataKeccak"] = calldata_keccak.lower()
        planned["gasUsed"] = gas_used
        planned["simulationStatus"] = "PASS"
        simulated_by_action[planned["action"]] = planned
    if total_gas_used > GAS_UNITS_UPPER_BOUND:
        raise PreflightError("simulation exceeds the reviewed gas-unit upper bound")

    evidence_lanes = evidence.get("lanes")
    if not isinstance(evidence_lanes, Mapping) or set(evidence_lanes) != {"exactProduction", "testnetHarness"}:
        raise PreflightError("simulation must contain both isolated lanes")
    exact = evidence_lanes.get("exactProduction")
    harness = evidence_lanes.get("testnetHarness")
    if not isinstance(exact, Mapping) or not isinstance(harness, Mapping):
        raise PreflightError("simulation lane evidence is malformed")
    if exact.get("setupErasureStatus") != "PASS" or exact.get("lifecycleCapitalBlocked") is not True:
        raise PreflightError("exact-production lane evidence is incomplete")
    if (
        harness.get("setupErasureStatus") != "PASS"
        or harness.get("lifecycleStatus") != "PASS"
        or harness.get("lifecycleSteps") != list(LIFECYCLE_ACTIONS)
        or harness.get("economics") != lanes["testnetHarness"]["economics"]
    ):
        raise PreflightError("testnet-harness lifecycle evidence is incomplete")
    lanes["exactProduction"]["contracts"] = _validated_evidence_contracts(
        exact.get("contracts"), "exactProduction.contracts", LANE_A_CONTRACT_ACTIONS, simulated_by_action
    )
    lanes["exactProduction"]["setupErasureStatus"] = "PASS"
    lanes["testnetHarness"]["contracts"] = _validated_evidence_contracts(
        harness.get("contracts"), "testnetHarness.contracts", LANE_B_CONTRACT_ACTIONS, simulated_by_action
    )
    lanes["testnetHarness"]["setupErasureStatus"] = "PASS"
    lanes["testnetHarness"]["lifecycleExecuted"] = True
    return True


def _verification_commands(
    transactions: Sequence[Mapping[str, Any]], lanes: Mapping[str, Any]
) -> List[Dict[str, Any]]:
    addresses = {str(row["action"]): row.get("expectedAddress") for row in transactions}
    production_sources = {
        "metf": ("METF", "src/METF.sol:METF"),
        "basketVault": ("BasketVault", "src/BasketVault.sol:BasketVault"),
        "zapRouter": ("ZapRouter", "src/ZapRouter.sol:ZapRouter"),
        "feeCollector": ("FeeCollector", "src/FeeCollector.sol:FeeCollector"),
        "feeHook": ("FeeHook", "src/FeeHook.sol:FeeHook"),
        "genesisEscrow": ("GenesisEscrow", "src/GenesisEscrow.sol:GenesisEscrow"),
        "liquiditySeedEscrow": (
            "LiquiditySeedEscrow",
            "src/LiquiditySeedEscrow.sol:LiquiditySeedEscrow",
        ),
        "liquidityLock": ("LiquidityLock", "src/LiquidityLock.sol:LiquidityLock"),
    }
    controlled_sources = [
        ("ControlledWETH", "deploy:controlledWeth", "test/mocks/ZapExecutionMocks.sol:ZapExecutionWETH"),
        (
            "ControlledUniversalRouter",
            "deploy:controlledUniversalRouter",
            "script/DeploySystem.s.sol:DryCode",
        ),
        ("ControlledQuoter", "deploy:controlledQuoter", "script/DeploySystem.s.sol:DryCode"),
        ("ControlledStateView", "deploy:controlledStateView", "script/DeploySystem.s.sol:DryCode"),
        (
            "ControlledV2Factory",
            "deploy:controlledV2Factory",
            "test/mocks/ZapRouteMocks.sol:ZapMockV2Factory",
        ),
        (
            "ControlledV3Factory",
            "deploy:controlledV3Factory",
            "test/mocks/ZapRouteMocks.sol:ZapMockV3Factory",
        ),
        (
            "ControlledV2Router",
            "deploy:controlledV2Router",
            "test/mocks/ZapExecutionMocks.sol:ZapExecutionV2Router",
        ),
        (
            "ControlledV3Router",
            "deploy:controlledV3Router",
            "test/mocks/ZapExecutionMocks.sol:ZapExecutionV3Router",
        ),
    ]
    for role in ("guardian", "feeRecipient", "opener", "keeper", "founder", "participantB"):
        controlled_sources.append(
            (
                "ControlledTestnetActor_" + role,
                "deploy:actor:" + role,
                "script/testnet/ControlledTestnetActor.sol:ControlledTestnetActor",
            )
        )
    for index in range(5):
        controlled_sources.append(
            (
                f"ControlledToken_{index}",
                f"deploy:controlledToken:{index}",
                "test/mocks/ZapExecutionMocks.sol:ZapExecutionToken",
            )
        )
    for index in range(2):
        controlled_sources.append(
            (
                f"ControlledV2Pool_{index}",
                f"deploy:controlledV2Pool:{index}",
                "test/mocks/GenesisSystemMocks.sol:GenesisV2PoolMock",
            )
        )
    for index in range(2, 5):
        controlled_sources.append(
            (
                f"ControlledV3Pool_{index}",
                f"deploy:controlledV3Pool:{index}",
                "test/mocks/GenesisSystemMocks.sol:GenesisV3PoolMock",
            )
        )
    commands: List[Dict[str, Any]] = []

    def append_command(lane: str, name: str, address: Any, source: str) -> None:
        address_arg = address if isinstance(address, str) else "${" + name.upper() + "_ADDRESS}"
        commands.append(
            {
                "lane": lane,
                "contract": name,
                "address": address,
                "argv": [
                    "forge",
                    "verify-contract",
                    "--chain-id",
                    str(CHAIN_ID),
                    "--verifier",
                    "blockscout",
                    "--verifier-url",
                    CANONICAL_EXPLORER + "/api/",
                    address_arg,
                    source,
                ],
            }
        )

    exact_nodes = lanes["exactProduction"]["contracts"]
    harness_nodes = lanes["testnetHarness"]["contracts"]
    for key in EXACT_PRODUCTION_CONTRACT_KEYS:
        name, source = production_sources[key]
        append_command("exact-production-graph", name, exact_nodes[key]["address"], source)
    for key in EXACT_PRODUCTION_CONTRACT_KEYS:
        name, source = production_sources[key]
        if key == "genesisEscrow":
            name = "GenesisEscrowLowRaiseHarness"
            source = (
                "script/task18/GenesisEscrowLowRaiseHarness.sol:"
                "GenesisEscrowLowRaiseHarness"
            )
        append_command("testnet-harness-only", name, harness_nodes[key]["address"], source)
    graph_support_sources = [
        (
            "exact-production-graph",
            "SystemDeploymentFactory_LaneA",
            "laneA:deploy:deploymentFactory",
            "src/deployment/SystemDeploymentFactory.sol:SystemDeploymentFactory",
        ),
        (
            "exact-production-graph",
            "GenesisSystemValidation",
            "laneA:deploy:genesisSystemValidation",
            "src/libraries/GenesisSystemValidation.sol:GenesisSystemValidation",
        ),
        (
            "exact-production-graph",
            "GenesisVerification",
            "laneA:deploy:genesisVerification",
            "src/libraries/GenesisVerification.sol:GenesisVerification",
        ),
        (
            "exact-production-graph",
            "LiquiditySeedValidation",
            "laneA:deploy:liquiditySeedValidation",
            "src/libraries/LiquiditySeedValidation.sol:LiquiditySeedValidation",
        ),
        (
            "testnet-harness-only",
            "SystemDeploymentFactory_LaneB",
            "laneB:deploy:deploymentFactory",
            "src/deployment/SystemDeploymentFactory.sol:SystemDeploymentFactory",
        ),
        (
            "testnet-harness-only",
            "GenesisSystemValidation_LaneB",
            "laneB:deploy:genesisSystemValidation",
            "src/libraries/GenesisSystemValidation.sol:GenesisSystemValidation",
        ),
        (
            "testnet-harness-only",
            "GenesisVerification_LaneB",
            "laneB:deploy:genesisVerification",
            "src/libraries/GenesisVerification.sol:GenesisVerification",
        ),
        (
            "testnet-harness-only",
            "LiquiditySeedValidation_LaneB",
            "laneB:deploy:liquiditySeedValidation",
            "src/libraries/LiquiditySeedValidation.sol:LiquiditySeedValidation",
        ),
    ]
    for lane, name, action, source in graph_support_sources:
        append_command(lane, name, addresses.get(action), source)
    for name, action, source in controlled_sources:
        append_command("controlled-testnet-only", name, addresses.get(action), source)
    return commands


def _network_preflight(transport: Any, deployer: str, explorer_url: str) -> Dict[str, Any]:
    chain_id = _quantity(transport.rpc("eth_chainId", []), "RPC chainId")
    if chain_id == FORBIDDEN_MAINNET_CHAIN_ID:
        raise PreflightError("Mainnet 4663 is forbidden for this runner")
    if chain_id != CHAIN_ID:
        raise PreflightError(f"wrong chain: expected {CHAIN_ID}, got {chain_id}")
    balance = _quantity(transport.rpc("eth_getBalance", [deployer, "latest"]), "wallet balance")
    nonce = _quantity(transport.rpc("eth_getTransactionCount", [deployer, "pending"]), "pending nonce")
    gas_price = _quantity(transport.rpc("eth_gasPrice", []), "gas price")
    latest = transport.rpc("eth_getBlockByNumber", ["latest", False])
    if not isinstance(latest, Mapping):
        raise PreflightError("latest block response is malformed")
    block_number = _quantity(latest.get("number"), "latest block number")
    block_hash = latest.get("hash")
    if not isinstance(block_hash, str) or HASH_RE.fullmatch(block_hash) is None:
        raise PreflightError("latest block hash is malformed")
    base_fee = _quantity(latest.get("baseFeePerGas", "0x0"), "base fee")
    block_timestamp = _quantity(latest.get("timestamp"), "latest block timestamp")

    infrastructure = {
        "poolManager": POOL_MANAGER,
        "positionManager": POSITION_MANAGER,
        "permit2": PERMIT2,
        "universalRouter": UNIVERSAL_ROUTER,
        "quoter": QUOTER,
        "stateView": STATE_VIEW,
    }
    bindings: Dict[str, Dict[str, Any]] = {}
    optional_reference_contracts = {"universalRouter", "quoter", "stateView"}
    for label, address in infrastructure.items():
        code = transport.rpc("eth_getCode", [address, "latest"])
        if label in optional_reference_contracts and code == "0x":
            bindings[label] = {"address": address, "available": False, "runtimeCodehash": None}
        else:
            bindings[label] = {
                "address": address,
                "available": True,
                "runtimeCodehash": _codehash(code, label),
            }
    linked_manager = _word_address(
        transport.rpc("eth_call", [{"to": POSITION_MANAGER, "data": "0xdc4c90d3"}, "latest"]),
        "PositionManager.poolManager",
    )
    linked_permit2 = _word_address(
        transport.rpc("eth_call", [{"to": POSITION_MANAGER, "data": "0x12261ee7"}, "latest"]),
        "PositionManager.permit2",
    )
    if linked_manager != POOL_MANAGER.lower() or linked_permit2 != PERMIT2.lower():
        raise PreflightError("PositionManager dependency links are not canonical")

    explorer_block = transport.get_json(explorer_url + "/api?module=block&action=eth_block_number")
    if not isinstance(explorer_block, Mapping):
        raise PreflightError("explorer block API response is malformed")
    explorer_number = _quantity(explorer_block.get("result"), "explorer block number")
    if abs(block_number - explorer_number) > 100:
        raise PreflightError("explorer block API is stale")
    verifier = transport.get_json(explorer_url + "/api/v2/smart-contracts/verification/config")
    if not isinstance(verifier, Mapping) or verifier.get("is_rust_verifier_microservice_enabled") is not True:
        raise PreflightError("explorer source verifier is unavailable")
    licenses = verifier.get("license_types")
    if not isinstance(licenses, Mapping) or licenses.get("mit") != 3:
        raise PreflightError("explorer source verifier lacks MIT metadata")

    result: Dict[str, Any] = {
        "chainId": chain_id,
        "rpcUrl": CANONICAL_RPC,
        "blockNumber": block_number,
        "blockHash": block_hash.lower(),
        "blockTimestamp": block_timestamp,
        "balanceWei": balance,
        "pendingNonce": nonce,
        "gasPriceWei": gas_price,
        "baseFeePerGasWei": base_fee,
        "explorerApi": True,
        "sourceVerifier": True,
    }
    result.update(bindings)
    return result


def _budget(preflight: Mapping[str, Any]) -> Dict[str, Any]:
    conservative_gas_price = max(int(preflight["gasPriceWei"]), int(preflight["baseFeePerGasWei"]))
    numerator = GAS_UNITS_UPPER_BOUND * conservative_gas_price * GAS_SAFETY_NUMERATOR
    max_gas = (numerator + GAS_SAFETY_DENOMINATOR - 1) // GAS_SAFETY_DENOMINATOR
    # The 500 wei Zap amount can be recycled after FeeCollector.flush(), but it
    # is still counted again as a conservative contingency.
    protocol_capital = HARNESS_GENESIS_CAPITAL_WEI + HARNESS_FOUNDER_SEED_WEI + HARNESS_ZAP_BUY_WEI
    total = protocol_capital + max_gas
    within_target = total <= TARGET_EXECUTION_CEILING_WEI
    one_claim_enough = within_target and total <= ONE_FAUCET_CLAIM_WEI
    return {
        "exactProductionLifecycleCapitalBlockedWei": PRODUCTION_MIN_RAISE_WEI,
        "harnessGenesisCapitalWei": HARNESS_GENESIS_CAPITAL_WEI,
        "harnessFounderBasketWei": HARNESS_FOUNDER_BASKET_WEI,
        "harnessLpNativeWei": HARNESS_LP_NATIVE_WEI,
        "harnessFounderSeedWei": HARNESS_FOUNDER_SEED_WEI,
        "harnessZapBuyWei": HARNESS_ZAP_BUY_WEI,
        "zapBuyFundingSource": "recycled-genesis-fee",
        "zapBuyContingencyCountedAgain": True,
        "externalProtocolCapitalWei": protocol_capital,
        "gasUnitsEvidence": MEASURED_GAS_UNITS,
        "gasUnitsEvidenceScope": "existing exact-production local lifecycle baseline",
        "controlledInfrastructureAndContingencyGasUnits": GAS_UNITS_UPPER_BOUND - MEASURED_GAS_UNITS,
        "gasUnitsUpperBound": GAS_UNITS_UPPER_BOUND,
        "conservativeGasPriceWei": conservative_gas_price,
        "gasSafetyMultiplier": "2.5x",
        "maxGasWei": max_gas,
        "executionUpperBoundWei": total,
        "targetExecutionCeilingWei": TARGET_EXECUTION_CEILING_WEI,
        "withinNineMillietherTarget": within_target,
        "oneFaucetClaimWei": ONE_FAUCET_CLAIM_WEI,
        "recommendedFaucetWei": ONE_FAUCET_CLAIM_WEI,
        "oneFaucetClaimEnough": one_claim_enough,
        "reserveAfterExecutionUpperBoundWei": max(0, ONE_FAUCET_CLAIM_WEI - total),
    }


def build_plan(
    *,
    transport: Any,
    rpc_url: str,
    explorer_url: str,
    deployer: str,
    keystore: Path,
    simulation_evidence: Optional[Mapping[str, Any]] = None,
    simulation_complete: bool = False,
) -> Dict[str, Any]:
    if rpc_url != CANONICAL_RPC:
        raise PreflightError("only the canonical Robinhood testnet RPC is allowed")
    if explorer_url != CANONICAL_EXPLORER:
        raise PreflightError("only the canonical Robinhood testnet explorer is allowed")
    normalized = _normalize_address(deployer, "deployer")
    if normalized != DEDICATED_DEPLOYER.lower():
        raise PreflightError("only the dedicated deployer is allowed")
    binding = inspect_keystore(keystore, normalized)
    preflight = _network_preflight(transport, normalized, explorer_url)
    budget = _budget(preflight)
    transactions = _transaction_plan(normalized, int(preflight["pendingNonce"]))
    lanes = _lane_plan()

    # `simulation_complete` is test-only compatibility and cannot invent evidence.
    # It remains false unless a content-complete receipt is supplied.
    if simulation_complete and simulation_evidence is None:
        simulation_complete = False
    simulation_ready = _merge_simulation(
        transactions, lanes, simulation_evidence, normalized, int(preflight["pendingNonce"])
    )
    budget_ready = budget["oneFaucetClaimEnough"] is True
    funds_ready = int(preflight["balanceWei"]) >= int(budget["recommendedFaucetWei"])
    if not budget_ready:
        status = "BLOCKED_GAS_BUDGET"
    elif funds_ready and simulation_ready:
        status = "READY_FOR_SEPARATE_BROADCAST_REVIEW"
    elif not funds_ready and not simulation_ready:
        status = "BLOCKED_FUNDS_AND_SIMULATION"
    elif not funds_ready:
        status = "BLOCKED_FUNDS"
    else:
        status = "BLOCKED_SIMULATION"

    plan: Dict[str, Any] = {
        "receiptType": "metf.phase0.testnet-rehearsal-plan",
        "schemaVersion": 1,
        "chainId": CHAIN_ID,
        "network": "Robinhood Chain Testnet",
        "mode": "dry-run-no-broadcast",
        "status": status,
        "broadcastAuthorized": False,
        "deployer": binding.address,
        "walletBinding": binding.kind,
        "preflight": preflight,
        "budget": budget,
        "lanes": lanes,
        "controlledInfrastructure": {
            "label": "controlled-testnet-only",
            "routeMix": {"v2": 2, "v3": 3},
            "officialV4InfrastructureUsed": True,
            "sharedByBothLanes": True,
        },
        "simulationEvidenceComplete": simulation_ready,
        "transactions": transactions,
        "lifecycleSteps": list(LIFECYCLE_ACTIONS),
        "sourceVerificationCommands": _verification_commands(transactions, lanes),
        "abortCriteria": [
            "chainId differs from 46630",
            "deployer differs from the dedicated address",
            "pending nonce differs from this plan",
            "balance is below exactly one 0.01 ETH faucet claim",
            "fresh gas budget exceeds the hard 0.009 ETH execution ceiling",
            "any official v4 dependency has no code or wrong linkage",
            "explorer or source verifier is unavailable",
            "any local simulation row is absent, reverted, or codehash-mismatched",
            "exact-production and testnet-harness receipts are mixed or mislabeled",
            "exact-production setup authority is not fully erased",
            "harness source differs from production by more than the one documented floor change",
        ],
    }
    validate_plan(plan)
    return plan


def validate_plan(plan: Mapping[str, Any]) -> None:
    if _contains_forbidden_evidence_term(plan):
        raise PreflightError("plan contains a forbidden credential field")
    if plan.get("receiptType") != "metf.phase0.testnet-rehearsal-plan" or plan.get("schemaVersion") != 1:
        raise PreflightError("plan identity is invalid")
    if plan.get("chainId") != CHAIN_ID or plan.get("mode") != "dry-run-no-broadcast":
        raise PreflightError("plan is not a dry-run testnet plan")
    if _normalize_address(plan.get("deployer"), "plan deployer") != DEDICATED_DEPLOYER.lower():
        raise PreflightError("plan deployer is not dedicated")
    transactions = plan.get("transactions")
    if not isinstance(transactions, list) or len(transactions) != 114:
        raise PreflightError("plan must contain exactly 114 transactions")
    for sequence, row in enumerate(transactions, 1):
        if not isinstance(row, Mapping) or row.get("sequence") != sequence:
            raise PreflightError("plan transaction sequence is invalid")
        for key in (
            "action",
            "phase",
            "nonce",
            "callTarget",
            "calldataKeccak",
            "valueWei",
            "expectedAddress",
            "expectedRuntimeCodehash",
            "simulationStatus",
        ):
            if key not in row:
                raise PreflightError(f"plan transaction lacks {key}")
    steps = plan.get("lifecycleSteps")
    if steps != list(LIFECYCLE_ACTIONS):
        raise PreflightError("plan lifecycle is incomplete")
    budget = plan.get("budget")
    if not isinstance(budget, Mapping) or budget.get("recommendedFaucetWei") != ONE_FAUCET_CLAIM_WEI:
        raise PreflightError("plan has the wrong faucet recommendation")
    execution_upper_bound = budget.get("executionUpperBoundWei")
    if not isinstance(execution_upper_bound, int) or execution_upper_bound <= 0:
        raise PreflightError("plan has no execution budget")
    within_target = execution_upper_bound <= TARGET_EXECUTION_CEILING_WEI
    one_claim_enough = within_target and execution_upper_bound <= ONE_FAUCET_CLAIM_WEI
    if (
        budget.get("withinNineMillietherTarget") is not within_target
        or budget.get("oneFaucetClaimEnough") is not one_claim_enough
        or budget.get("reserveAfterExecutionUpperBoundWei")
        != max(0, ONE_FAUCET_CLAIM_WEI - execution_upper_bound)
    ):
        raise PreflightError("plan faucet budget conclusion is inconsistent")
    if one_claim_enough and plan.get("status") == "BLOCKED_GAS_BUDGET":
        raise PreflightError("plan incorrectly blocks an affordable gas budget")
    if not one_claim_enough and plan.get("status") != "BLOCKED_GAS_BUDGET":
        raise PreflightError("plan must block a gas budget above one faucet claim")
    lanes = plan.get("lanes")
    if not isinstance(lanes, Mapping) or set(lanes) != {"exactProduction", "testnetHarness"}:
        raise PreflightError("plan must isolate exact-production and harness lanes")
    exact = lanes.get("exactProduction")
    harness = lanes.get("testnetHarness")
    if (
        not isinstance(exact, Mapping)
        or exact.get("label") != "exact-production-bytecode"
        or exact.get("productionEquivalent") is not True
        or exact.get("minRaiseWei") != PRODUCTION_MIN_RAISE_WEI
        or exact.get("lifecycleCapitalBlocked") is not True
        or exact.get("lifecycleExecuted") is not False
    ):
        raise PreflightError("exact-production lane is mislabeled")
    if (
        not isinstance(harness, Mapping)
        or harness.get("label") != "testnet-harness-only"
        or harness.get("productionEquivalent") is not False
        or harness.get("lifecycleCapitalBlocked") is not False
        or harness.get("economics") != _harness_economics()
    ):
        raise PreflightError("testnet-harness lane is mislabeled")
    for lane_name, lane in (("exactProduction", exact), ("testnetHarness", harness)):
        contracts = lane.get("contracts")
        if not isinstance(contracts, Mapping) or set(contracts) != set(EXACT_PRODUCTION_CONTRACT_KEYS):
            raise PreflightError(f"{lane_name} does not enumerate exactly eight contracts")
    if plan.get("broadcastAuthorized") is not False:
        raise PreflightError("stored plan may never authorize broadcast")


def validate_broadcast_authorization(
    *,
    plan: Mapping[str, Any],
    broadcast: bool,
    confirmation: str,
    keystore: Path,
) -> Dict[str, Any]:
    validate_plan(plan)
    if not broadcast:
        raise BroadcastBlocked("broadcast flag was not explicitly supplied")
    if plan.get("chainId") == FORBIDDEN_MAINNET_CHAIN_ID:
        raise BroadcastBlocked("Mainnet 4663 is forbidden")
    if plan.get("chainId") != CHAIN_ID:
        raise BroadcastBlocked("broadcast chain must be 46630")
    if confirmation != BROADCAST_CONFIRMATION:
        raise BroadcastBlocked("exact confirmation phrase is required")
    binding = inspect_keystore(keystore, DEDICATED_DEPLOYER)
    if plan.get("status") != "READY_FOR_SEPARATE_BROADCAST_REVIEW" or plan.get("simulationEvidenceComplete") is not True:
        raise BroadcastBlocked("funding and complete simulation evidence are required")
    return {
        "chainId": CHAIN_ID,
        "deployer": binding.address,
        "signingMode": "interactive-local-keystore-only",
        "executorInstalled": False,
    }


def _atomic_write(path: Path, value: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary: Optional[Path] = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=path.parent,
            prefix=f".{path.name}.",
            suffix=".tmp",
            delete=False,
        ) as handle:
            temporary = Path(handle.name)
            json.dump(value, handle, sort_keys=True, indent=2)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
        temporary = None
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def _reject_secret_environment() -> None:
    present = sorted(name for name in SECRET_ENV_NAMES if os.environ.get(name))
    if present:
        raise PreflightError("credential-bearing environment variables are forbidden")


def _load_simulation(path: Optional[Path]) -> Optional[Mapping[str, Any]]:
    if path is None:
        return None
    try:
        raw = path.read_bytes()
    except OSError as exc:
        raise PreflightError("simulation receipt cannot be read") from exc
    return _strict_json_bytes(raw, "simulation receipt")


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--chain-id", type=int, required=True)
    parser.add_argument("--deployer", required=True)
    parser.add_argument("--keystore", type=Path, required=True)
    parser.add_argument("--rpc-url", default=CANONICAL_RPC)
    parser.add_argument("--explorer-url", default=CANONICAL_EXPLORER)
    parser.add_argument("--simulation-receipt", type=Path)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--broadcast", action="store_true")
    parser.add_argument("--confirmation", default="")
    args = parser.parse_args(argv)
    try:
        _reject_secret_environment()
        if args.chain_id == FORBIDDEN_MAINNET_CHAIN_ID:
            raise PreflightError("Mainnet 4663 is forbidden for this runner")
        if args.chain_id != CHAIN_ID:
            raise PreflightError("runner accepts only explicit chain-id 46630")
        transport = ReadOnlyHttpTransport(args.rpc_url)
        plan = build_plan(
            transport=transport,
            rpc_url=args.rpc_url,
            explorer_url=args.explorer_url,
            deployer=args.deployer,
            keystore=args.keystore,
            simulation_evidence=_load_simulation(args.simulation_receipt),
        )
        if args.output is not None:
            _atomic_write(args.output, plan)
        else:
            print(json.dumps(plan, sort_keys=True, indent=2))
        if args.broadcast:
            authorization = validate_broadcast_authorization(
                plan=plan,
                broadcast=True,
                confirmation=args.confirmation,
                keystore=args.keystore,
            )
            if authorization.get("executorInstalled") is not True:
                raise BroadcastBlocked("broadcast executor is intentionally not installed in the preparation runner")
        return 0
    except (PreflightError, BroadcastBlocked) as exc:
        print(f"BLOCKED: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
