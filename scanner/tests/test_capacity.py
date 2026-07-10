from __future__ import annotations

import copy
import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock
import scanner.metf.capacity as capacity_module

from scanner.metf.capacity import (
    MIN_LAUNCH_ORDER_WEI,
    QUOTE_SIZES_WEI,
    CapacityPolicy,
    CapacityValidationError,
    _assemble_authenticated_capacity_receipt,
    _assemble_predeploy_operational_reserve,
    _strict_json,
    _validate_supply_split,
    build_capacity_receipt,
    calculate_configured_operational_reserve,
    calculate_genesis_policy,
    calculate_raise_bounds,
    capacity_receipt_digest,
    evaluate_quote_ladder,
    evaluate_twal_limits,
    validate_founder_gas_evidence,
)


HASH_A = "0x" + "11" * 32
HASH_B = "0x" + "22" * 32
HASH_C = "0x" + "33" * 32
HASH_D = "0x" + "44" * 32
GENESIS = "0x" + "55" * 20
ROUTE_HASH = "0x" + "66" * 32
SEED_HASH = "0x" + "77" * 32
POOL_ID = "0x" + "88" * 32
SYMBOLS = ("CASHCAT", "DIH", "ARROW", "MARIAN", "4663")
GENESIS_SUPPLY = 1_000_000_000 * 10**18
REHEARSAL_PRIVATE_KEY = 0x123456789ABCDEF


def _test_address(private_key: int) -> str:
    public = capacity_module._secp_mul(private_key, capacity_module.SECP256K1_G)
    if public is None:
        raise AssertionError("invalid fixture private key")
    encoded = public[0].to_bytes(32, "big") + public[1].to_bytes(32, "big")
    return "0x" + capacity_module.keccak256(encoded)[-20:].hex()


def _test_sign_digest(digest: str, private_key: int = REHEARSAL_PRIVATE_KEY) -> bytes:
    order = capacity_module.SECP256K1_N
    message = int(digest[2:], 16)
    seed = bytes.fromhex(digest[2:]) + private_key.to_bytes(32, "big")
    attempt = 0
    while True:
        nonce = int.from_bytes(hashlib.sha256(seed + attempt.to_bytes(4, "big")).digest(), "big") % order
        attempt += 1
        if nonce == 0:
            continue
        point = capacity_module._secp_mul(nonce, capacity_module.SECP256K1_G)
        if point is None or point[0] >= order:
            continue
        r = point[0]
        s = pow(nonce, -1, order) * (message + r * private_key) % order
        if s == 0:
            continue
        recovery = point[1] & 1
        if s > order // 2:
            s = order - s
            recovery ^= 1
        signature = r.to_bytes(32, "big") + s.to_bytes(32, "big") + bytes([27 + recovery])
        if capacity_module._recover_eip712_signer(digest, signature) != _test_address(private_key):
            raise AssertionError("fixture ECDSA recovery mismatch")
        return signature


def _policy_payload() -> dict:
    return {
        "schemaVersion": 1,
        "policyType": "metf.phase0.capacity-policy",
        "chainId": 4663,
        "basketSize": 5,
        "projectFeeBps": 100,
        "canonicalPoolLpFeePips": 3000,
        "maximumModeledPriceImpactBps": 200,
        "maximumTwalAllocationBps": 1000,
        "quoteSizesWei": [str(item) for item in QUOTE_SIZES_WEI],
        "minimumRecommendedOrderWei": str(MIN_LAUNCH_ORDER_WEI),
        "safetyMarginBps": 2500,
        "receiptFreshnessSeconds": 3600,
        "genesisTrancheCount": 10,
        "genesisCommitmentGranularityWei": "500",
        "tenTrancheCapGranularityWei": "5000",
        "binarySearchIterations": 64,
        "gasReserveMultiplierBps": 20000,
        "maximumTransactionExecutionGasUnits": "15000000",
    }


def _write_json(root: Path, relative: str, payload: dict) -> dict:
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    raw = (json.dumps(payload, sort_keys=True, separators=(",", ":")) + "\n").encode()
    path.write_bytes(raw)
    return {"file": relative, "sha256": hashlib.sha256(raw).hexdigest()}


def _quote(direction: str, notional: int, impact_bps: int = 100) -> dict:
    if direction == "BUY":
        input_amount = notional
        project_fee = notional // 100
        pool_input = input_amount - project_fee
        lp_fee = pool_input - pool_input * 997_000 // 1_000_000
        curve_input = pool_input - lp_fee
        reference = curve_input * 1_000
        actual = reference * (10_000 - impact_bps) // 10_000
        return {
            "direction": direction,
            "nativeNotionalWei": str(notional),
            "inputCurrency": "NATIVE",
            "inputAmount": str(input_amount),
            "poolSpecifiedInput": str(pool_input),
            "feeExclusiveCurveInput": str(curve_input),
            "outputCurrency": "METF",
            "grossOutputAmount": str(actual),
            "netOutputAmount": str(actual),
            "projectFeeNativeWei": str(project_fee),
            "lpFeeCurrency": "NATIVE",
            "lpFeeAmount": str(lp_fee),
            "feeExcludedReferenceOutput": str(reference),
            "actualOutputExcludingProjectFee": str(actual),
            "priceImpactBps": impact_bps,
        }
    input_amount = notional * 1_000
    pool_input = input_amount
    lp_fee = pool_input - pool_input * 997_000 // 1_000_000
    curve_input = pool_input - lp_fee
    reference = notional
    gross_output = reference * (10_000 - impact_bps) // 10_000
    project_fee = gross_output // 100
    return {
        "direction": direction,
        "nativeNotionalWei": str(notional),
        "inputCurrency": "METF",
        "inputAmount": str(input_amount),
        "poolSpecifiedInput": str(pool_input),
        "feeExclusiveCurveInput": str(curve_input),
        "outputCurrency": "NATIVE",
        "grossOutputAmount": str(gross_output),
        "netOutputAmount": str(gross_output - project_fee),
        "projectFeeNativeWei": str(project_fee),
        "lpFeeCurrency": "METF",
        "lpFeeAmount": str(lp_fee),
        "feeExcludedReferenceOutput": str(reference),
        "actualOutputExcludingProjectFee": str(gross_output),
        "priceImpactBps": impact_bps,
    }


class CapacityFixture:
    def __init__(self, root: Path, *, has_v2_routes: bool = True) -> None:
        self.root = root
        self.policy_payload = _policy_payload()
        self.policy = CapacityPolicy.parse(self.policy_payload)
        self.snapshot_block = 12_345
        self.snapshot_timestamp = 1_800_000_000
        self.basket = 1 * 10**18
        self.lp = 2 * 10**18
        script_dir = Path(__file__).resolve().parents[2] / "contracts" / "script"
        sys.path.insert(0, str(script_dir))
        try:
            import test_deployment_receipt as task10_tests

            validator = task10_tests.validate_receipt
            task10_tests.validate_receipt = lambda _receipt: None
            try:
                plan_fixture = task10_tests.DeploymentReceiptHelperTest()._full_receipt_fixture()
            finally:
                task10_tests.validate_receipt = validator
            plan_fixture["quoteService"] = {
                "status": "pending-task18",
                "endpoint": "",
                "serviceVersion": "",
                "evidenceSha256": "",
            }
            validator(plan_fixture)
        finally:
            sys.path.remove(str(script_dir))
        self.deployment = copy.deepcopy(plan_fixture)
        # Task10's compact unit fixture intentionally uses a one-byte runtime
        # without compiler immutable references. Task13 needs a structurally
        # real capacity-signer immutable to prove target/shadow runtime parity.
        fixture_signer = self.deployment["roles"]["capacitySigner"].lower()
        fixture_word = bytes(12) + bytes.fromhex(fixture_signer[2:])
        fixture_runtime = bytearray(b"\x60" * 160)
        fixture_offsets = (24, 96)
        for fixture_offset in fixture_offsets:
            fixture_runtime[fixture_offset : fixture_offset + 32] = fixture_word
        fixture_runtime_hash = "0x" + capacity_module.keccak256(bytes(fixture_runtime)).hex()
        fixture_attestation = self.deployment["buildAttestation"]["contracts"]["genesisEscrow"]
        fixture_attestation["runtimeBytecode"] = "0x" + bytes(fixture_runtime).hex()
        fixture_attestation["runtimeCodeLength"] = len(fixture_runtime)
        fixture_attestation["runtimeCodehash"] = fixture_runtime_hash
        fixture_attestation["immutableReferences"] = [
            {
                "astId": 1234,
                "start": fixture_offset,
                "length": 32,
                "value": "0x" + fixture_word.hex(),
            }
            for fixture_offset in fixture_offsets
        ]
        self.deployment["contracts"]["genesisEscrow"]["codehash"] = fixture_runtime_hash
        if not has_v2_routes:
            route = self.deployment["routes"][2]
            route.update(
                {
                    "venue": "v3",
                    "router": self.deployment["routeInfrastructure"]["v3Router"]["address"],
                    "factory": self.deployment["routeInfrastructure"]["v3Factory"]["address"],
                    "fee": 10_000,
                }
            )
        self.deployment["seedPolicy"] = {"basketEth": self.basket, "lpNativeBudget": self.lp}
        self.deployment["requiredFounderNotional"] = self.basket + self.lp
        self.deployment["genesisPolicy"] = {
            "minExecutableTranche": 10**16,
            "minRaise": 10**18,
            "maxRaise": 100 * 10**18,
            "perWalletCap": 5 * 10**17,
        }
        sys.path.insert(0, str(script_dir))
        try:
            from deployment_receipt import _derive_graph_hash, _transaction_rows

            self.deployment["graphHash"] = _derive_graph_hash(self.deployment)
            self.deployment["transactions"] = _transaction_rows(self.deployment)
        finally:
            sys.path.remove(str(script_dir))
        self.contracts = self.deployment["contracts"]
        self.route_hash = self.deployment["routeHash"]
        self.seed_hash = self.deployment["seedConfigHash"]
        self.pool_id = self.deployment["canonicalPoolKey"]["poolId"]
        self.route = {
            "manifestType": "metf.phase0.predeployment-route-candidate",
            "schemaVersion": 1,
            "chainId": 4663,
            "tokens": [
                {
                    **copy.deepcopy(token),
                    "route": {
                        key: value
                        for key, value in copy.deepcopy(self.deployment["routes"][index]).items()
                        if key not in {"index", "token"}
                    },
                }
                for index, token in enumerate(self.deployment["tokens"])
            ],
        }
        self.deployment_plan = copy.deepcopy(self.deployment)
        self.plan_reference = _write_json(
            root, "deployments/4663/deployment-plan.json", self.deployment_plan
        )
        self.shadow_deployment_plan = self._make_shadow_deployment_plan()
        self.shadow_plan_reference = _write_json(
            root,
            "deployments/4663/shadow-deployment-plan.json",
            self.shadow_deployment_plan,
        )
        self.build_info_reference = _write_json(
            root, "deployments/4663/deployment-build-info.json", {"fixture": True}
        )
        self.deployment["deploymentStatus"] = "untrusted-rpc-archive"
        self.references = {
            "capacityPolicy": _write_json(root, "config/capacity-policy.json", self.policy_payload),
            "routeCandidate": _write_json(root, "config/chains/4663.json", self.route),
            "deploymentReceipt": _write_json(root, "deployments/4663/deployment.json", self.deployment),
        }
        self.admission = {
            "receiptType": "metf.phase0.admission",
            "schemaVersion": 1,
            "launchable": True,
            "chainId": 4663,
            "snapshotBlock": self.snapshot_block,
            "snapshotBlockHash": HASH_C,
            "snapshotTimestamp": self.snapshot_timestamp,
            "routeHash": self.route_hash,
            "deploymentReceipt": {**self.references["deploymentReceipt"], "gitCommit": "a" * 40},
            "routeCandidateManifest": dict(self.references["routeCandidate"]),
            "inputConfig": {"file": "config/admission-input.json", "sha256": "a" * 64},
            "tokens": [
                {
                    "index": index,
                    "symbol": symbol,
                    "metrics": {
                        "twal24hNativeWei": str(100 * 10**18),
                        "twal24hUsdMicros": "250000000000",
                        "twalObservationSeconds": 86_400,
                        "twalSampleCount": 25,
                        "twalEvidenceSha256": ["{:064x}".format(index + 1)],
                    },
                    "gates": {
                        "minimum_twal": {
                            "status": "PASS",
                            "evidenceSha256": ["{:064x}".format(index + 1)],
                        }
                    },
                }
                for index, symbol in enumerate(SYMBOLS)
            ],
        }
        self.references["admissionReceipt"] = _write_json(root, "release/admission.json", self.admission)
        additional = 10_000_000 * 10**18
        position = 9_000_000 * 10**18
        lock_balance = additional + 1_000_000 - position
        capacities = [10, 12, 11, 13, 14]
        self.capacity_values = [value * 10**18 for value in capacities]
        self.simulation = {
            "receiptType": "metf.phase0.capacity-fork-simulation",
            "schemaVersion": 1,
            "status": "PASS",
            "source": "forge-persistent-mainnet-fork",
            "chainId": 4663,
            "snapshotBlock": self.snapshot_block,
            "snapshotBlockHash": HASH_C,
            "snapshotTimestamp": self.snapshot_timestamp,
            "observedHeadBlock": self.snapshot_block + 1,
            "observedHeadTimestamp": self.snapshot_timestamp + 10,
            "routeHash": self.route_hash,
            "seedConfigHash": self.seed_hash,
            "capacityPolicySha256": self.references["capacityPolicy"]["sha256"],
            "routeCandidateSha256": self.references["routeCandidate"]["sha256"],
            "deploymentReceiptSha256": self.references["deploymentReceipt"]["sha256"],
            "admissionReceiptSha256": self.references["admissionReceipt"]["sha256"],
            "persistentFork": True,
            "cleanGit": True,
            "trancheCount": 10,
            "binarySearchIterations": 64,
            "livePolicy": {
                "deploymentFactory": self.deployment["deploymentFactory"]["address"],
                "genesisEscrow": self.contracts["genesisEscrow"]["address"],
                "liquiditySeedEscrow": self.contracts["liquiditySeedEscrow"]["address"],
                "feeHook": self.contracts["feeHook"]["address"],
                "metf": self.contracts["metf"]["address"],
                "liquidityLock": self.contracts["liquidityLock"]["address"],
                "minExecutableTrancheWei": str(10**16),
                "minRaiseWei": str(10**18),
                "maxRaiseWei": str(100 * 10**18),
                "perWalletCapWei": str(5 * 10**17),
                "basketEthWei": str(self.basket),
                "lpNativeBudgetWei": str(self.lp),
                "requiredFounderNotionalWei": str(self.basket + self.lp),
                "routeHash": self.route_hash,
                "seedConfigHash": self.seed_hash,
                "projectFeeBps": 100,
                "lpFeePips": 3000,
                "canonicalPoolId": self.pool_id,
            },
            "legs": [
                {
                    "index": index,
                    "symbol": symbol,
                    "capacityNetRaiseWei": str(capacity * 10**18),
                    "capacityCandidatePassed": True,
                    "nextCandidateNetRaiseWei": str(capacity * 10**18 + 50),
                    "nextCandidatePassed": False,
                    "boundaryReason": "NEXT_CANDIDATE_FAILS_IMPACT",
                    "twal24hNativeWei": str(100 * 10**18),
                    "genesisLegInputWei": str(capacity * 10**18 // 5),
                    "founderLegInputWei": str(self.basket // 5),
                    "maxTrancheImpactBps": 199,
                    "founderLegImpactBps": 199,
                    "cumulativeImpactBps": 200,
                    "trancheCount": 10,
                    "binarySearchIterations": 64,
                    "twalEvidenceSha256": ["{:064x}".format(index + 1)],
                }
                for index, (symbol, capacity) in enumerate(zip(SYMBOLS, capacities))
            ],
            "quoteLadder": [
                _quote(direction, notional)
                for direction in ("BUY", "SELL")
                for notional in QUOTE_SIZES_WEI
            ],
            "maximumRecommendedOrders": {
                "searchCeilingNativeWei": str(MIN_LAUNCH_ORDER_WEI * 4),
                "buy": {
                    "lastPassNativeWei": str(MIN_LAUNCH_ORDER_WEI * 2),
                    "lastPassImpactBps": 200,
                    "lastPassCandidatePassed": True,
                    "nextCandidateNativeWei": str(MIN_LAUNCH_ORDER_WEI * 2 + 1),
                    "nextCandidateImpactBps": 201,
                    "nextCandidatePassed": False,
                    "boundaryReason": "NEXT_CANDIDATE_FAILS_IMPACT",
                },
                "sell": {
                    "lastPassNativeWei": str(MIN_LAUNCH_ORDER_WEI),
                    "lastPassImpactBps": 200,
                    "lastPassCandidatePassed": True,
                    "nextCandidateNativeWei": str(MIN_LAUNCH_ORDER_WEI + 1),
                    "nextCandidateImpactBps": 201,
                    "nextCandidatePassed": False,
                    "boundaryReason": "NEXT_CANDIDATE_FAILS_IMPACT",
                },
                "minimumBothDirectionsWei": str(MIN_LAUNCH_ORDER_WEI),
                "binarySearchIterations": 64,
            },
            "supplySplit": {
                "genesisSupply": str(GENESIS_SUPPLY),
                "additionalCoveredLpMint": str(additional),
                "finalLaunchSupply": str(GENESIS_SUPPLY + additional),
                "positionMetf": str(position),
                "lockBalanceMetf": str(lock_balance),
                "liquidFounderMetf": "0",
                "liveTotalSupply": str(GENESIS_SUPPLY + additional),
            },
            "reproduceCommand": "python3 -m scanner.metf.capacity --content-addressed-input release/capacity-request.json",
        }
        self.gas_evidence = self._gas_evidence()
        self.gas_evidence_reference = _write_json(
            root, "release/founder-gas-evidence.json", self.gas_evidence
        )
        predeploy_references = {
            "capacityPolicy": self.references["capacityPolicy"],
            "deploymentPlan": self.plan_reference,
            "shadowDeploymentPlan": self.shadow_plan_reference,
            "deploymentBuildInfo": self.build_info_reference,
            "founderGasEvidence": self.gas_evidence_reference,
        }
        self.predeploy_reserve = _assemble_predeploy_operational_reserve(
            {
                "requestType": "metf.phase0.predeploy-operational-reserve-request",
                "schemaVersion": 1,
                "chainId": 4663,
                "snapshot": {
                    "blockNumber": self.snapshot_block,
                    "blockHash": HASH_C,
                    "timestamp": self.snapshot_timestamp,
                    "finality": {
                        "tag": "finalized",
                        "blockNumber": self.snapshot_block,
                        "blockHash": HASH_C,
                    },
                },
                "expiresAt": str(self.snapshot_timestamp + 3_600),
                "policyIdentity": {
                    "schemaVersion": 1,
                    "policyType": "metf.phase0.capacity-policy",
                    "sha256": predeploy_references["capacityPolicy"]["sha256"],
                },
                "deploymentPlanIdentity": capacity_module._deployment_plan_identity(
                    self.deployment_plan
                ),
                "sourceReplayIdentity": capacity_module._source_replay_identity(
                    self.deployment_plan
                ),
                "toolchain": copy.deepcopy(capacity_module.PREDEPLOY_TOOLCHAIN),
                "references": predeploy_references,
            },
            deployment_plan=self.deployment_plan,
            shadow_deployment_plan=self.shadow_deployment_plan,
            founder_gas_evidence=self.gas_evidence,
            stateful_rehearsal_archive=self.stateful_rehearsal_archive,
            orbit_rpc_archive=self.orbit_rpc_archive,
            references=predeploy_references,
            policy=self.policy,
        )
        self.references["predeployOperationalReserve"] = _write_json(
            root, "release/predeploy-operational-reserve.json", self.predeploy_reserve
        )

    def _make_shadow_deployment_plan(self) -> dict:
        shadow = copy.deepcopy(self.deployment_plan)
        shadow_signer = _test_address(REHEARSAL_PRIVATE_KEY)
        shadow["roles"]["capacitySigner"] = shadow_signer

        target_entry = self.deployment_plan["buildAttestation"]["contracts"][
            "genesisEscrow"
        ]
        shadow_entry = shadow["buildAttestation"]["contracts"]["genesisEscrow"]
        target_signer = self.deployment_plan["roles"]["capacitySigner"].lower()
        target_word = bytes(12) + bytes.fromhex(target_signer[2:])
        shadow_word = bytes(12) + bytes.fromhex(shadow_signer[2:])
        shadow_runtime = bytearray(bytes.fromhex(target_entry["runtimeBytecode"][2:]))
        for reference in shadow_entry["immutableReferences"]:
            start = reference["start"]
            length = reference["length"]
            if length != 32 or shadow_runtime[start : start + length] != target_word:
                raise AssertionError("fixture compiler immutable does not bind capacity signer")
            shadow_runtime[start : start + length] = shadow_word
            reference["value"] = "0x" + shadow_word.hex()
        shadow_runtime_hash = "0x" + capacity_module.keccak256(bytes(shadow_runtime)).hex()
        shadow_entry["runtimeBytecode"] = "0x" + bytes(shadow_runtime).hex()
        shadow_entry["runtimeCodehash"] = shadow_runtime_hash

        shadow_initcode = b"fixture shadow init genesisEscrow"
        shadow_init_hash = "0x" + capacity_module.keccak256(shadow_initcode).hex()
        shadow_entry["initCodeHash"] = shadow_init_hash
        factory = bytes.fromhex(shadow["deploymentFactory"]["address"][2:])
        salt = bytes.fromhex(shadow_entry["deployment"]["salt"][2:])
        shadow_genesis = "0x" + capacity_module.keccak256(
            b"\xff" + factory + salt + bytes.fromhex(shadow_init_hash[2:])
        )[-20:].hex()
        shadow["contracts"]["genesisEscrow"]["address"] = shadow_genesis
        shadow["contracts"]["genesisEscrow"]["codehash"] = shadow_runtime_hash
        shadow["contracts"]["genesisEscrow"]["explorerUrl"] = (
            shadow["explorerBaseUrl"] + "/address/" + shadow_genesis
        )
        script_dir = Path(__file__).resolve().parents[2] / "contracts" / "script"
        sys.path.insert(0, str(script_dir))
        try:
            from deployment_receipt import (
                EXPECTED_DEPLOYMENTS,
                FACTORY_DEPLOYMENT_ORDER,
                _derive_graph_hash,
                _fold_deployment_digest,
                _transaction_rows,
            )

            digest = "0x" + "00" * 32
            for count, key in enumerate(FACTORY_DEPLOYMENT_ORDER, 1):
                _kind, _salt_label, nonce, kind_number = EXPECTED_DEPLOYMENTS[key]
                section = "libraries" if key in shadow["libraries"] else "contracts"
                binding = shadow[section][key]
                entry = shadow["buildAttestation"]["contracts"][key]
                digest = _fold_deployment_digest(
                    digest,
                    kind_number,
                    count,
                    binding["address"],
                    entry["deployment"]["salt"],
                    entry["initCodeHash"],
                    nonce,
                )
            shadow["deploymentDigest"] = digest
            shadow["graphHash"] = _derive_graph_hash(shadow)
            shadow["transactions"] = _transaction_rows(shadow)
        finally:
            sys.path.remove(str(script_dir))
        return shadow

    def _deployment_call(self, receipt: dict, expected: object, index: int) -> tuple[bytes, str]:
        factory = receipt["deploymentFactory"]["address"].lower()
        if index == 0:
            return b"fixture factory init", "0x" + "00" * 20
        if expected.method not in {"deployCreate", "deployCreate2"}:
            return expected.input_bytes, factory

        candidates = (
            "fixture init {}".format(expected.artifact).encode(),
            "fixture shadow init {}".format(expected.artifact).encode(),
        )
        initcode = next(
            (
                candidate
                for candidate in candidates
                if "0x" + capacity_module.keccak256(candidate).hex()
                == expected.init_code_hash.lower()
            ),
            None,
        )
        if initcode is None:
            raise AssertionError("fixture initcode does not match Task10 attestation")
        padded = initcode + bytes((-len(initcode)) % 32)
        if expected.method == "deployCreate":
            calldata = (
                capacity_module._selector("deployCreate(bytes,address)")
                + (64).to_bytes(32, "big")
                + bytes(12)
                + bytes.fromhex(expected.expected_address[2:])
                + len(initcode).to_bytes(32, "big")
                + padded
            )
        else:
            calldata = (
                capacity_module._selector("deployCreate2(bytes,bytes32,address)")
                + (96).to_bytes(32, "big")
                + bytes.fromhex(expected.salt[2:])
                + bytes(12)
                + bytes.fromhex(expected.expected_address[2:])
                + len(initcode).to_bytes(32, "big")
                + padded
            )
        return calldata, factory

    def _gas_evidence(self) -> dict:
        script_dir = Path(__file__).resolve().parents[2] / "contracts" / "script"
        sys.path.insert(0, str(script_dir))
        try:
            from deployment_receipt import _derive_transaction_plan

            plan = _derive_transaction_plan(self.deployment_plan)
        finally:
            sys.path.remove(str(script_dir))
        signer = self.deployment_plan["deploymentIntent"]["signer"].lower()
        roles = {key: value.lower() for key, value in self.deployment_plan["roles"].items()}
        start_nonce = self.deployment_plan["deploymentIntent"]["nonce"]
        payers = {
            "deploymentSigner": {"address": signer, "startNonce": str(start_nonce)},
            "operational": {"address": signer, "startNonce": str(start_nonce + 24)},
            "founder": {"address": roles["founder"], "startNonce": "7"},
            "opener": {"address": roles["opener"], "startNonce": "11"},
            "keeper": {"address": roles["keeper"], "startNonce": "13"},
        }
        shadow_contracts = self.shadow_deployment_plan["contracts"]
        genesis = shadow_contracts["genesisEscrow"]["address"].lower()
        seed = shadow_contracts["liquiditySeedEscrow"]["address"].lower()
        transactions = []
        for index, expected in enumerate(plan):
            calldata, to = self._deployment_call(self.deployment_plan, expected, index)
            transactions.append(
                self._gas_tx(
                    index + 1,
                    "DEPLOYMENT",
                    expected.action,
                    signer,
                    start_nonce + index,
                    to,
                    index == 0,
                    0,
                    calldata,
                    calldata,
                    "EXACT",
                )
            )

        lifecycle = capacity_module._expected_lifecycle_actions(
            any(route["venue"] == "v2" for route in self.deployment_plan["routes"])
        )
        capacity_cap = calculate_raise_bounds(
            self.capacity_values,
            self.deployment_plan["genesisPolicy"]["minExecutableTranche"],
            self.deployment_plan["genesisPolicy"]["maxRaise"],
            self.policy.cap_granularity_wei,
        )["executableCapWei"]
        shadow_signer = _test_address(REHEARSAL_PRIVATE_KEY)
        self.shadow_signer = shadow_signer
        payer_counts = {role: 0 for role in payers}
        for offset, (action, target_role, length, mode, payer_role) in enumerate(lifecycle):
            selector = capacity_module._lifecycle_selector(action)
            if action in {"lifecycle:open", "lifecycle:commit"}:
                authorization_data = {
                    "chainId": "4663",
                    "genesis": genesis,
                    "routesHash": self.route_hash.lower(),
                    "seedConfigHash": self.seed_hash.lower(),
                    "snapshotBlock": str(self.snapshot_block),
                    "snapshotTimestamp": str(self.snapshot_timestamp),
                    "cap": str(capacity_cap),
                    "founderNotional": str(self.basket + self.lp),
                    "expiresAt": str(self.snapshot_timestamp + 3600),
                    "nonce": str(8 if action == "lifecycle:commit" else 7),
                }
                head = b"".join(
                    (
                        (4_663).to_bytes(32, "big"),
                        bytes(12) + bytes.fromhex(genesis[2:]),
                        bytes.fromhex(self.route_hash[2:]),
                        bytes.fromhex(self.seed_hash[2:]),
                        self.snapshot_block.to_bytes(32, "big"),
                        self.snapshot_timestamp.to_bytes(32, "big"),
                        capacity_cap.to_bytes(32, "big"),
                        (self.basket + self.lp).to_bytes(32, "big"),
                        (self.snapshot_timestamp + 3600).to_bytes(32, "big"),
                        (8 if action == "lifecycle:commit" else 7).to_bytes(32, "big"),
                        (11 * 32).to_bytes(32, "big"),
                        (65).to_bytes(32, "big"),
                    )
                )
                signature = _test_sign_digest(capacity_receipt_digest(authorization_data))
                pricing_signature = hashlib.shake_256((action + " pricing").encode()).digest(65)
                calldata = selector + head + signature + bytes(31)
                pricing_head = b"".join(
                    (
                        hashlib.shake_256((action + " receipt pricing").encode()).digest(10 * 32),
                        (11 * 32).to_bytes(32, "big"),
                        (65).to_bytes(32, "big"),
                    )
                )
                pricing_calldata = selector + pricing_head + pricing_signature + bytes(31)
            elif mode == "EXACT":
                calldata = selector
                pricing_calldata = calldata
            else:
                calldata = selector + hashlib.shake_256((action + " actual").encode()).digest(length - 4)
                pricing_calldata = selector + hashlib.shake_256((action + " pricing").encode()).digest(
                    length - 4
                )
            payer = payers[payer_role]
            nonce = int(payer["startNonce"]) + payer_counts[payer_role]
            payer_counts[payer_role] += 1
            transactions.append(
                self._gas_tx(
                    25 + offset,
                    "LIFECYCLE",
                    action,
                    payer["address"],
                    nonce,
                    genesis if target_role == "genesis" else seed,
                    False,
                    self.basket + self.lp if action == "lifecycle:fund" else 0,
                    calldata,
                    pricing_calldata,
                    mode,
                )
            )

        from scanner.metf.capacity_gas import _build_shadow_lifecycle_binding

        self.shadow_lifecycle_binding = _build_shadow_lifecycle_binding(
            self.deployment_plan,
            self.shadow_deployment_plan,
            self.plan_reference["sha256"],
            self.shadow_plan_reference["sha256"],
            transactions,
        )

        pricing = {
            "rpcUrl": "https://rpc.mainnet.chain.robinhood.com",
            "nodeInterface": "0x00000000000000000000000000000000000000c8",
            "pricingBlockTag": "finalized",
            "ethGasPriceWei": "60000000",
            "blockBaseFeePerGasWei": "58000000",
            "configuredL2GasPriceWei": "60000000",
            "nodeInterfaceBaseFeeWei": "59000000",
            "l1BaseFeeEstimateWei": "0",
            "pricingBlockNumber": self.snapshot_block + 2,
            "pricingBlockHash": HASH_D,
            "pricingBlockTimestamp": self.snapshot_timestamp + 20,
        }
        rehearsal = self._rehearsal_archive(transactions, payers)
        orbit = self._orbit_archive(transactions, payers, pricing)
        self.stateful_rehearsal_archive = rehearsal
        self.orbit_rpc_archive = orbit
        rehearsal_reference = _write_json(
            self.root, "release/evidence/founder-gas-rehearsal-rpc.json", rehearsal
        )
        orbit_reference = _write_json(
            self.root, "release/evidence/founder-gas-orbit-rpc.json", orbit
        )
        return {
            "evidenceType": "metf.phase0.configured-operational-gas-evidence",
            "schemaVersion": 1,
            "status": "PASS",
            "source": "exact-target-deployment-plus-gas-only-shadow-lifecycle-and-pinned-orbit-rpc",
            "chainId": 4663,
            "lifecycleChainId": 4_663,
            "shadowLifecycleBinding": copy.deepcopy(self.shadow_lifecycle_binding),
            "snapshotBlock": self.snapshot_block,
            "snapshotBlockHash": HASH_C,
            "snapshotTimestamp": self.snapshot_timestamp,
            "deploymentReceiptSha256": self.plan_reference["sha256"],
            "payers": payers,
            "deploymentTransactionCount": 24,
            "lifecycleTransactionCount": len(lifecycle),
            "transactionCount": len(transactions),
            "pricing": pricing,
            "transactions": transactions,
            "statefulRehearsalArchive": rehearsal_reference,
            "orbitRpcArchive": orbit_reference,
            "reproduceCommand": "./scripts/rehearse-founder-gas.sh",
        }

    @staticmethod
    def _rpc_record(sequence: int, method: str, params: list, result: object) -> dict:
        request = json.dumps(
            {"jsonrpc": "2.0", "id": sequence, "method": method, "params": params},
            sort_keys=True,
            separators=(",", ":"),
        )
        response = json.dumps(
            {"jsonrpc": "2.0", "id": sequence, "result": result},
            sort_keys=True,
            separators=(",", ":"),
        )
        return {
            "sequence": sequence,
            "method": method,
            "params": params,
            "requestJson": request,
            "requestSha256": hashlib.sha256(request.encode()).hexdigest(),
            "responseJson": response,
            "responseSha256": hashlib.sha256(response.encode()).hexdigest(),
        }

    @classmethod
    def _rlp(cls, value: object) -> bytes:
        if isinstance(value, int):
            raw = b"" if value == 0 else value.to_bytes((value.bit_length() + 7) // 8, "big")
            return cls._rlp(raw)
        if isinstance(value, bytes):
            if len(value) == 1 and value[0] < 0x80:
                return value
            if len(value) <= 55:
                return bytes((0x80 + len(value),)) + value
            encoded_length = len(value).to_bytes((len(value).bit_length() + 7) // 8, "big")
            return bytes((0xB7 + len(encoded_length),)) + encoded_length + value
        if isinstance(value, list):
            payload = b"".join(cls._rlp(item) for item in value)
            if len(payload) <= 55:
                return bytes((0xC0 + len(payload),)) + payload
            encoded_length = len(payload).to_bytes((len(payload).bit_length() + 7) // 8, "big")
            return bytes((0xF7 + len(encoded_length),)) + encoded_length + payload
        raise AssertionError("unsupported fixture RLP value")

    @classmethod
    def _impersonated_raw_transaction(cls, call: dict, gas_limit: int) -> str:
        to = b"" if "to" not in call else bytes.fromhex(call["to"][2:])
        fields = [
            4_663,
            int(call["nonce"], 16),
            0,
            1,
            gas_limit,
            to,
            int(call["value"], 16),
            bytes.fromhex(call["data"][2:]),
            [],
            0,
            0,
            0,
        ]
        return "0x02" + cls._rlp(fields).hex()

    def _deployment_rpc_records(
        self,
        receipt: dict,
        *,
        domain: str,
        evidence_rows: list[dict] | None,
    ) -> tuple[list[dict], int, str]:
        script_dir = Path(__file__).resolve().parents[2] / "contracts" / "script"
        sys.path.insert(0, str(script_dir))
        try:
            from deployment_receipt import _derive_transaction_plan

            plan = _derive_transaction_plan(receipt)
        finally:
            sys.path.remove(str(script_dir))
        records = [self._rpc_record(1, "eth_chainId", [], hex(4663))]
        signer = receipt["deploymentIntent"]["signer"].lower()
        nonce = receipt["deploymentIntent"]["nonce"]
        previous_block = receipt["routeCandidate"]["snapshotBlock"]
        previous_hash = receipt["routeCandidate"]["snapshotBlockHash"].lower()
        for index, expected in enumerate(plan):
            row = evidence_rows[index] if evidence_rows is not None else None
            if row is not None:
                call = capacity_module._rpc_tx_object(row)
                estimate = int(row["ethEstimateGasUnits"])
                replay = int(row["l2ReplayGasUnits"])
            else:
                calldata, target = self._deployment_call(receipt, expected, index)
                call = {
                    "from": signer,
                    "data": "0x" + calldata.hex(),
                    "value": "0x0",
                    "nonce": hex(nonce + index),
                }
                if index != 0:
                    call["to"] = target
                estimate = 120_000 + index
                replay = estimate - 1_000

            sequence = len(records) + 1
            estimate_record = self._rpc_record(
                sequence, "eth_estimateGas", [call], hex(estimate)
            )
            tx_hash = "0x" + hashlib.sha256(
                "{}:tx:{}".format(domain, index).encode()
            ).hexdigest()
            send_record = self._rpc_record(
                sequence + 1, "eth_sendTransaction", [call], tx_hash
            )
            block_number = previous_block + 1
            block_hash = "0x" + hashlib.sha256(
                "{}:block:{}".format(domain, index).encode()
            ).hexdigest()
            receipt_result = {
                "transactionHash": tx_hash,
                "status": "0x1",
                "gasUsed": hex(replay),
                "blockNumber": hex(block_number),
                "blockHash": block_hash,
                "from": call["from"],
                "to": call.get("to"),
            }
            receipt_record = self._rpc_record(
                sequence + 2,
                "eth_getTransactionReceipt",
                [tx_hash],
                receipt_result,
            )
            raw = self._impersonated_raw_transaction(call, estimate * 2)
            raw_record = self._rpc_record(
                sequence + 3, "eth_getRawTransactionByHash", [tx_hash], raw
            )
            transaction_result = {
                "hash": tx_hash,
                "from": call["from"],
                "to": call.get("to"),
                "input": call["data"],
                "value": call["value"],
                "nonce": call["nonce"],
                "chainId": hex(4663),
                "type": "0x2",
                "blockHash": block_hash,
                "blockNumber": hex(block_number),
                "transactionIndex": "0x0",
            }
            transaction_record = self._rpc_record(
                sequence + 4,
                "eth_getTransactionByHash",
                [tx_hash],
                transaction_result,
            )
            block_result = {
                "hash": block_hash,
                "parentHash": previous_hash,
                "number": hex(block_number),
                "transactions": [tx_hash],
                "gasUsed": hex(replay),
            }
            block_record = self._rpc_record(
                sequence + 5,
                "eth_getBlockByHash",
                [block_hash, False],
                block_result,
            )
            records.extend(
                (
                    estimate_record,
                    send_record,
                    receipt_record,
                    raw_record,
                    transaction_record,
                    block_record,
                )
            )
            if row is not None:
                row["estimateGasEvidenceSha256"] = estimate_record["responseSha256"]
                row["rehearsalEvidenceSha256"] = receipt_record["responseSha256"]
            previous_block = block_number
            previous_hash = block_hash
        return records, previous_block, previous_hash

    def _shadow_setup_records(self, transactions: list[dict], payers: dict) -> list[dict]:
        records: list[dict] = []

        def setup(method: str, params: list, result: object, marker: int) -> None:
            record = self._rpc_record(len(records) + 1, method, params, result)
            record["plannedTransactionsCompleted"] = marker
            records.append(record)

        deployer = self.shadow_deployment_plan["deploymentIntent"]["signer"]
        genesis = self.shadow_deployment_plan["contracts"]["genesisEscrow"][
            "address"
        ].lower()
        setup("anvil_impersonateAccount", [deployer], None, 0)
        setup("anvil_setBalance", [deployer, hex(10**21)], None, 0)
        payer_order = []
        for role in ("deploymentSigner", "operational", "founder", "opener", "keeper"):
            address = payers[role]["address"]
            if address not in payer_order:
                payer_order.append(address)
        for address in payer_order:
            setup("anvil_impersonateAccount", [address], None, 24)
            setup("anvil_setBalance", [address, hex(10**21)], None, 24)

        policy = self.shadow_deployment_plan["genesisPolicy"]
        remaining = policy["minRaise"]
        for index, depositor in enumerate(("0x" + "a1" * 20, "0x" + "b2" * 20)):
            if remaining == 0:
                break
            amount = min(remaining, policy["perWalletCap"])
            amount -= amount % 500
            deposit_tx = {
                "from": depositor,
                "to": genesis,
                "data": "0x",
                "value": hex(amount),
                "nonce": hex(index),
            }
            tx_hash = "0x" + hashlib.sha256(
                "shadow-deposit:{}".format(index).encode()
            ).hexdigest()
            setup("eth_sendTransaction", [deposit_tx], tx_hash, 26)
            setup(
                "eth_getTransactionReceipt",
                [tx_hash],
                {
                    "transactionHash": tx_hash,
                    "status": "0x1",
                    "from": depositor,
                    "to": genesis,
                },
                26,
            )
            remaining -= amount
        if remaining != 0:
            raise AssertionError("fixture shadow deposits do not fill minRaise")

        has_v2 = any(
            route["venue"] == "v2" for route in self.shadow_deployment_plan["routes"]
        )
        timestamp = self.snapshot_timestamp + 100
        for marker in ([26, 27, 28] if has_v2 else [26]):
            setup("evm_setNextBlockTimestamp", [timestamp], None, marker)
            setup("evm_mine", [], None, marker)
            timestamp += 100
        for index in range(10):
            marker = next(
                tx["sequence"]
                for tx in transactions
                if tx["action"] == "lifecycle:commitTranche:{}".format(index)
            )
            setup("anvil_mine", ["0x32"], None, marker)
            setup("evm_setNextBlockTimestamp", [timestamp], None, marker)
            setup("evm_mine", [], None, marker)
            timestamp += 100
        return records

    def _rehearsal_archive(self, transactions: list[dict], payers: dict) -> dict:
        target_records, _, _ = self._deployment_rpc_records(
            self.deployment_plan,
            domain="target",
            evidence_rows=transactions[:24],
        )
        shadow_records, previous_block, previous_hash = self._deployment_rpc_records(
            self.shadow_deployment_plan,
            domain="shadow",
            evidence_rows=None,
        )
        for tx in transactions[24:]:
            call = capacity_module._rpc_tx_object(tx)
            estimate = int(tx["ethEstimateGasUnits"])
            sequence = len(shadow_records) + 1
            estimate_record = self._rpc_record(
                sequence, "eth_estimateGas", [call], hex(estimate)
            )
            tx_hash = "0x" + hashlib.sha256(
                "shadow-lifecycle:{}".format(tx["sequence"]).encode()
            ).hexdigest()
            send_record = self._rpc_record(
                sequence + 1,
                "eth_sendTransaction",
                [{**call, "gas": hex(estimate * 2)}],
                tx_hash,
            )
            previous_block += 1
            previous_hash = "0x" + hashlib.sha256(
                "shadow-lifecycle-block:{}".format(tx["sequence"]).encode()
            ).hexdigest()
            receipt_record = self._rpc_record(
                sequence + 2,
                "eth_getTransactionReceipt",
                [tx_hash],
                {
                    "transactionHash": tx_hash,
                    "status": "0x1",
                    "gasUsed": hex(int(tx["l2ReplayGasUnits"])),
                    "blockNumber": hex(previous_block),
                    "blockHash": previous_hash,
                    "from": tx["from"],
                    "to": tx["to"],
                },
            )
            tx["estimateGasEvidenceSha256"] = estimate_record["responseSha256"]
            tx["rehearsalEvidenceSha256"] = receipt_record["responseSha256"]
            shadow_records.extend((estimate_record, send_record, receipt_record))

        target_setup = []
        deployer = self.deployment_plan["deploymentIntent"]["signer"]
        for method, params in (
            ("anvil_impersonateAccount", [deployer]),
            ("anvil_setBalance", [deployer, hex(10**21)]),
        ):
            record = self._rpc_record(len(target_setup) + 1, method, params, None)
            record["plannedTransactionsCompleted"] = 0
            target_setup.append(record)
        return {
            "archiveType": "metf.phase0.stateful-operational-gas-rehearsal-rpc",
            "schemaVersion": 1,
            "status": "PASS",
            "source": "exact-target-deployment-plus-gas-only-shadow-lifecycle-rpc",
            "chainId": 4663,
            "lifecycleChainId": 4_663,
            "targetDeploymentReceiptSha256": self.plan_reference["sha256"],
            "shadowDeploymentReceiptSha256": self.shadow_plan_reference["sha256"],
            "targetDeploymentTransactionCount": 24,
            "lifecycleTransactionCount": len(transactions) - 24,
            "shadowLifecycleBinding": copy.deepcopy(self.shadow_lifecycle_binding),
            "targetDeployment": {
                "setupRecords": target_setup,
                "records": target_records,
            },
            "shadowLifecycle": {
                "setupRecords": self._shadow_setup_records(transactions, payers),
                "records": shadow_records,
            },
        }

    def _orbit_archive(self, transactions: list[dict], payers: dict, pricing: dict) -> dict:
        records = [self._rpc_record(1, "eth_chainId", [], hex(4663))]
        records.append(
            self._rpc_record(
                2,
                "eth_getBlockByNumber",
                ["finalized", False],
                {
                    "number": hex(pricing["pricingBlockNumber"]),
                    "hash": pricing["pricingBlockHash"],
                    "timestamp": hex(pricing["pricingBlockTimestamp"]),
                    "baseFeePerGas": hex(int(pricing["blockBaseFeePerGasWei"])),
                },
            )
        )
        records.append(self._rpc_record(3, "eth_gasPrice", [], hex(int(pricing["ethGasPriceWei"]))))
        sequence = 4
        for role in ("deploymentSigner", "founder", "opener", "keeper"):
            records.append(
                self._rpc_record(
                    sequence,
                    "eth_getTransactionCount",
                    [payers[role]["address"], {"blockHash": pricing["pricingBlockHash"]}],
                    hex(int(payers[role]["startNonce"])),
                )
            )
            sequence += 1
        for tx in transactions:
            pricing_tx = dict(tx)
            if tx["phase"] == "LIFECYCLE":
                for key in ("genesisEscrow", "liquiditySeedEscrow"):
                    shadow_address = self.shadow_deployment_plan["contracts"][key][
                        "address"
                    ].lower()
                    if tx["to"].lower() == shadow_address:
                        pricing_tx["to"] = self.deployment_plan["contracts"][key][
                            "address"
                        ].lower()
            call = {
                "from": tx["from"],
                "to": "0x00000000000000000000000000000000000000c8",
                "data": capacity_module._node_interface_l1_calldata(pricing_tx),
                "value": hex(int(tx["valueWei"])),
            }
            tuple_result = b"".join(
                (
                    int(tx["posterGasUnits"]).to_bytes(32, "big"),
                    int(pricing["nodeInterfaceBaseFeeWei"]).to_bytes(32, "big"),
                    int(pricing["l1BaseFeeEstimateWei"]).to_bytes(32, "big"),
                )
            )
            record = self._rpc_record(
                sequence,
                "eth_call",
                [call, {"blockHash": pricing["pricingBlockHash"]}],
                "0x" + tuple_result.hex(),
            )
            sequence += 1
            tx["posterEvidenceSha256"] = record["responseSha256"]
            records.append(record)
        return {
            "archiveType": "metf.phase0.orbit-operational-gas-pricing-rpc",
            "schemaVersion": 1,
            "status": "PASS",
            "source": "robinhood-mainnet-node-interface",
            "chainId": 4663,
            "rpcUrl": "https://rpc.mainnet.chain.robinhood.com",
            "transactionCount": len(transactions),
            "records": records,
        }

    @staticmethod
    def _gas_tx(
        sequence: int,
        phase: str,
        action: str,
        founder: str,
        nonce: int,
        to: str,
        creation: bool,
        value: int,
        calldata: bytes,
        pricing_calldata: bytes,
        mode: str,
    ) -> dict:
        replay = 100_000 + sequence
        estimate = 110_000 + sequence
        return {
            "sequence": sequence,
            "phase": phase,
            "action": action,
            "from": founder,
            "nonce": str(nonce),
            "to": to,
            "contractCreation": creation,
            "valueWei": str(value),
            "calldata": "0x" + calldata.hex(),
            "pricingCalldata": "0x" + pricing_calldata.hex(),
            "calldataMode": mode,
            "calldataSha256": hashlib.sha256(calldata).hexdigest(),
            "pricingCalldataSha256": hashlib.sha256(pricing_calldata).hexdigest(),
            "l2ReplayGasUnits": str(replay),
            "ethEstimateGasUnits": str(estimate),
            "budgetedL2ExecutionGasUnits": str(max(replay, estimate)),
            "posterGasUnits": "0",
            "rehearsalEvidenceSha256": "0" * 64,
            "estimateGasEvidenceSha256": "0" * 64,
            "posterEvidenceSha256": "0" * 64,
        }

    def request(self) -> dict:
        return {
            "chainId": 4663,
            "snapshotBlock": self.snapshot_block,
            "snapshotBlockHash": HASH_C,
            "snapshotTimestamp": self.snapshot_timestamp,
            "nonce": 7,
            "references": copy.deepcopy(self.references),
        }

    def assemble(self) -> dict:
        return _assemble_authenticated_capacity_receipt(
            self.request(),
            route_candidate=self.route,
            deployment_receipt=self.deployment,
            admission_receipt=self.admission,
            fork_simulation=self.simulation,
            predeploy_operational_reserve=self.predeploy_reserve,
            gas_deployment_plan=self.deployment_plan,
            gas_shadow_deployment_plan=self.shadow_deployment_plan,
            founder_gas_evidence=self.gas_evidence,
            stateful_rehearsal_archive=self.stateful_rehearsal_archive,
            orbit_rpc_archive=self.orbit_rpc_archive,
            references=self.references,
            policy=self.policy,
        )


class PolicyAndFormulaTest(unittest.TestCase):
    def test_policy_is_strict_and_phase_zero_values_are_not_tunable(self) -> None:
        policy = CapacityPolicy.parse(_policy_payload())
        self.assertEqual(policy.quote_sizes_wei, QUOTE_SIZES_WEI)
        for field, value in (
            ("projectFeeBps", 99),
            ("canonicalPoolLpFeePips", 30),
            ("genesisTrancheCount", 11),
            ("tenTrancheCapGranularityWei", "10000"),
            ("binarySearchIterations", 63),
            ("gasReserveMultiplierBps", 30_000),
            ("maximumTransactionExecutionGasUnits", "14999999"),
        ):
            mutated = _policy_payload()
            mutated[field] = value
            with self.subTest(field=field), self.assertRaises(CapacityValidationError):
                CapacityPolicy.parse(mutated)
        extra = _policy_payload()
        extra["authoredPass"] = True
        with self.assertRaises(CapacityValidationError):
            CapacityPolicy.parse(extra)
        self.assertNotIn("_assemble_authenticated_capacity_receipt", capacity_module.__all__)

    def test_genesis_constructor_formula_uses_ceil_and_both_alignments(self) -> None:
        exact = calculate_genesis_policy(99, 10**18)
        self.assertEqual(exact["minExecutableTrancheWei"], 100)
        self.assertEqual(exact["minRaiseWei"], 10**18)
        self.assertEqual(exact["perWalletCapWei"], 10**17)

        above_floor = calculate_genesis_policy(99 * 10**15 + 1, 20 * 10**18)
        aligned = 99 * 10**15 + 5
        expected_required = ((aligned * 1_000 + 98) // 99 + 499) // 500 * 500
        self.assertEqual(above_floor["minExecutableTrancheWei"], aligned)
        self.assertEqual(above_floor["minRaiseWei"], expected_required)
        self.assertGreater(expected_required, 10 * aligned)
        self.assertEqual(above_floor["perWalletCapWei"], 5 * 10**17)

    def test_raise_bounds_convert_net_to_gross_and_align_ten_tranches(self) -> None:
        result = calculate_raise_bounds(
            [990 * 10**15, 2 * 10**18, 3 * 10**18, 4 * 10**18, 5 * 10**18],
            1,
            2 * 10**18,
        )
        self.assertEqual(result["weakestCapacityNetRaiseWei"], 990 * 10**15)
        self.assertEqual(result["rawCapacityMaxRaiseWei"], 1 * 10**18)
        self.assertEqual(result["executableCapWei"], 1 * 10**18)
        self.assertEqual((result["executableCapWei"] * 99 // 100) % 50, 0)
        with self.assertRaisesRegex(CapacityValidationError, "500-wei"):
            calculate_genesis_policy(1, 2 * 10**18 + 1)
        with self.assertRaisesRegex(CapacityValidationError, "500-wei"):
            calculate_raise_bounds([2 * 10**18] * 5, 1, 2 * 10**18 + 1)

    def test_twal_limit_includes_genesis_and_founder_without_ceil_drift(self) -> None:
        twal = [100 * 10**18] * 5
        at_limit = evaluate_twal_limits(49 * 10**18, 1 * 10**18, twal)
        self.assertTrue(at_limit["passed"])
        self.assertTrue(all(item["allocationWei"] == 10 * 10**18 for item in at_limit["legs"]))
        with self.assertRaises(CapacityValidationError):
            evaluate_twal_limits(49 * 10**18 + 1, 1 * 10**18, twal)

    def test_configured_operational_reserve_separates_l2_poster_and_margin(self) -> None:
        budget = calculate_configured_operational_reserve(
            4_000,
            8_000,
            101,
            7,
            3,
            5,
            deployment_transaction_count=24,
            lifecycle_transaction_count=26,
            gas_reserve_multiplier_bps=20_000,
            safety_margin_bps=2_500,
        )
        self.assertEqual(budget["l2ExecutionReserveWei"], 303)
        self.assertEqual(budget["l1PosterReserveWei"], 35)
        self.assertEqual(budget["configuredGasReserveWei"], 676)
        self.assertEqual(budget["subtotalWei"], 12_676)
        self.assertEqual(budget["safetyMarginWei"], 3_169)
        self.assertEqual(budget["seedEscrowPrefundWei"], 12_000)
        self.assertEqual(budget["walletReserveWei"], 3_845)


class QuoteLadderTest(unittest.TestCase):
    def setUp(self) -> None:
        self.policy = CapacityPolicy.parse(_policy_payload())
        self.ladder = [
            _quote(direction, notional)
            for direction in ("BUY", "SELL")
            for notional in QUOTE_SIZES_WEI
        ]
        self.maximums = {
            "searchCeilingNativeWei": str(MIN_LAUNCH_ORDER_WEI * 4),
            "buy": {
                "lastPassNativeWei": str(MIN_LAUNCH_ORDER_WEI * 2),
                "lastPassImpactBps": 200,
                "lastPassCandidatePassed": True,
                "nextCandidateNativeWei": str(MIN_LAUNCH_ORDER_WEI * 2 + 1),
                "nextCandidateImpactBps": 201,
                "nextCandidatePassed": False,
                "boundaryReason": "NEXT_CANDIDATE_FAILS_IMPACT",
            },
            "sell": {
                "lastPassNativeWei": str(MIN_LAUNCH_ORDER_WEI),
                "lastPassImpactBps": 200,
                "lastPassCandidatePassed": True,
                "nextCandidateNativeWei": str(MIN_LAUNCH_ORDER_WEI + 1),
                "nextCandidateImpactBps": 201,
                "nextCandidatePassed": False,
                "boundaryReason": "NEXT_CANDIDATE_FAILS_IMPACT",
            },
            "minimumBothDirectionsWei": str(MIN_LAUNCH_ORDER_WEI),
            "binarySearchIterations": 64,
        }

    def test_six_direction_and_unit_correct_points_pass(self) -> None:
        result = evaluate_quote_ladder(self.ladder, self.maximums, self.policy)
        self.assertTrue(result["passed"])
        self.assertEqual(len(result["quotes"]), 6)
        sell = next(item for item in result["quotes"] if item["direction"] == "SELL")
        self.assertEqual(sell["lpFeeCurrency"], "METF")
        self.assertEqual(sell["projectFeeNativeWei"], str(int(sell["grossOutputAmount"]) // 100))

    def test_sell_project_fee_must_use_gross_eth_output_not_nominal(self) -> None:
        ladder = copy.deepcopy(self.ladder)
        sell = next(item for item in ladder if item["direction"] == "SELL")
        sell["projectFeeNativeWei"] = str(int(sell["nativeNotionalWei"]) // 100)
        with self.assertRaisesRegex(CapacityValidationError, "SELL project fee"):
            evaluate_quote_ladder(ladder, self.maximums, self.policy)

    def test_lp_fee_must_be_measured_in_directional_input_units(self) -> None:
        ladder = copy.deepcopy(self.ladder)
        buy = next(item for item in ladder if item["direction"] == "BUY")
        buy["lpFeeAmount"] = str(int(buy["nativeNotionalWei"]) * 30 // 10_000)
        with self.assertRaisesRegex(CapacityValidationError, "LP fee"):
            evaluate_quote_ladder(ladder, self.maximums, self.policy)
        ladder = copy.deepcopy(self.ladder)
        sell = next(item for item in ladder if item["direction"] == "SELL")
        sell["lpFeeCurrency"] = "NATIVE"
        with self.assertRaisesRegex(CapacityValidationError, "currencies"):
            evaluate_quote_ladder(ladder, self.maximums, self.policy)

    def test_missing_point_authored_impact_and_wrong_binary_minimum_fail(self) -> None:
        with self.assertRaises(CapacityValidationError):
            evaluate_quote_ladder(self.ladder[:-1], self.maximums, self.policy)
        ladder = copy.deepcopy(self.ladder)
        ladder[0]["priceImpactBps"] = 0
        with self.assertRaises(CapacityValidationError):
            evaluate_quote_ladder(ladder, self.maximums, self.policy)
        maximums = dict(self.maximums)
        maximums["minimumBothDirectionsWei"] = maximums["buy"]["lastPassNativeWei"]
        with self.assertRaises(CapacityValidationError):
            evaluate_quote_ladder(self.ladder, maximums, self.policy)

    def test_buy_and_sell_require_adjacent_fail_or_exact_hard_ceiling(self) -> None:
        for path, value in (
            (("buy", "nextCandidateNativeWei"), str(MIN_LAUNCH_ORDER_WEI * 2 + 2)),
            (("sell", "nextCandidateImpactBps"), 200),
            (("buy", "lastPassCandidatePassed"), False),
        ):
            maximums = copy.deepcopy(self.maximums)
            maximums[path[0]][path[1]] = value
            with self.subTest(path=path), self.assertRaises(CapacityValidationError):
                evaluate_quote_ladder(self.ladder, maximums, self.policy)

        hard = copy.deepcopy(self.maximums)
        hard["buy"] = {
            "lastPassNativeWei": hard["searchCeilingNativeWei"],
            "lastPassImpactBps": 150,
            "lastPassCandidatePassed": True,
            "nextCandidateNativeWei": "0",
            "nextCandidateImpactBps": 0,
            "nextCandidatePassed": False,
            "boundaryReason": "LP_NATIVE_HALF_CEILING",
        }
        hard["minimumBothDirectionsWei"] = hard["sell"]["lastPassNativeWei"]
        self.assertTrue(evaluate_quote_ladder(self.ladder, hard, self.policy)["passed"])


class ShadowLifecycleSchemaContractTest(unittest.TestCase):
    def test_schemas_bind_shadow_plan_lifecycle_and_conservative_l2_price(self) -> None:
        schema_dir = Path(__file__).resolve().parents[1] / "schema"
        capacity_schema = json.loads(
            (schema_dir / "capacity-receipt.schema.json").read_text()
        )
        predeploy_schema = json.loads(
            (schema_dir / "predeploy-operational-reserve.schema.json").read_text()
        )
        request_schema = json.loads(
            (schema_dir / "predeploy-operational-reserve-request.schema.json").read_text()
        )

        gas_evidence = capacity_schema["$defs"]["gasEvidence"]
        self.assertIn("shadowLifecycleBinding", gas_evidence["required"])
        self.assertNotIn("rehearsalSignerSubstitution", gas_evidence["required"])
        self.assertEqual(
            gas_evidence["properties"]["shadowLifecycleBinding"]["$ref"],
            "#/$defs/shadowLifecycleBinding",
        )
        gas_pricing = capacity_schema["$defs"]["gasPricing"]
        self.assertIn("configuredL2GasPriceWei", gas_pricing["required"])
        self.assertEqual(
            gas_pricing["properties"]["configuredL2GasPriceWei"]["$ref"],
            "#/$defs/positiveUintString",
        )

        bindings = predeploy_schema["properties"]["bindings"]
        self.assertIn("shadowDeploymentPlan", bindings["required"])
        self.assertEqual(
            bindings["properties"]["shadowDeploymentPlan"]["$ref"],
            "capacity-receipt.schema.json#/$defs/artifact",
        )
        self.assertIn("finality", predeploy_schema["properties"]["snapshot"]["required"])
        self.assertEqual(
            request_schema["properties"]["requestType"]["const"],
            "metf.phase0.predeploy-operational-reserve-request",
        )
        self.assertEqual(request_schema["properties"]["chainId"]["const"], 4663)
        self.assertIn("expiresAt", request_schema["required"])


class ReceiptTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.fixture = CapacityFixture(self.root)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_current_task10_evidence_stays_unsigned_but_eip712_encoding_is_exact(self) -> None:
        receipt = self.fixture.assemble()
        self.assertFalse(receipt["launchable"])
        self.assertEqual(receipt["status"], "UNKNOWN")
        self.assertIn("task18_live_finalization_evidence_required", receipt["blockers"])
        self.assertIsNone(receipt["receiptData"])
        self.assertIsNone(receipt["typedData"])
        self.assertIsNone(receipt["eip712Digest"])
        self.assertEqual(receipt["weakestLeg"]["symbol"], "CASHCAT")
        data = {
            "chainId": "4663",
            "genesis": self.fixture.contracts["genesisEscrow"]["address"].lower(),
            "routesHash": self.fixture.route_hash.lower(),
            "seedConfigHash": self.fixture.seed_hash.lower(),
            "snapshotBlock": str(self.fixture.snapshot_block),
            "snapshotTimestamp": str(self.fixture.snapshot_timestamp),
            "cap": receipt["raise"]["executableCapWei"],
            "founderNotional": str(self.fixture.basket + self.fixture.lp),
            "expiresAt": str(self.fixture.snapshot_timestamp + 3_600),
            "nonce": "7",
        }
        digest = capacity_receipt_digest(data)
        typed_data = capacity_module._typed_data(data, digest)
        self.assertEqual(typed_data["primaryType"], "CapacityReceiptData")
        uint_fields = (
            "chainId",
            "snapshotBlock",
            "snapshotTimestamp",
            "cap",
            "founderNotional",
            "expiresAt",
            "nonce",
        )
        self.assertTrue(all(isinstance(data[field], str) for field in uint_fields))
        self.assertEqual(typed_data["domain"]["chainId"], "4663")
        self.assertEqual(typed_data["message"], data)
        self.assertEqual(int(data["cap"]) % 500, 0)
        capacity_module._crosscheck_digest_with_viem(
            Path(__file__).resolve().parents[2], typed_data, digest
        )
        encoded = json.dumps(typed_data).lower()
        self.assertNotIn("privatekey", encoded)
        self.assertNotIn('"signature"', encoded)

    def test_source_final_task10_dry_run_is_the_predeployment_budget_input(self) -> None:
        receipt = self.fixture.predeploy_reserve
        self.assertFalse(receipt["launchable"])
        self.assertEqual(receipt["status"], "PREDEPLOY_ONLY")
        self.assertIsNone(receipt["typedData"])
        self.assertIsNone(receipt["eip712Digest"])
        self.assertEqual(
            receipt["gasEvidence"]["classification"],
            "configured-validated-operational-reserve-not-global-minimum",
        )
        self.assertEqual(
            receipt["bindings"]["shadowDeploymentPlan"],
            self.fixture.shadow_plan_reference,
        )
        shadow_binding = receipt["gasEvidence"]["shadowLifecycleBinding"]
        self.assertEqual(
            shadow_binding["scope"],
            "gas-only-shadow-lifecycle-not-production-security-proof",
        )
        self.assertNotEqual(
            shadow_binding["targetDeploymentReceiptSha256"],
            shadow_binding["shadowDeploymentReceiptSha256"],
        )
        self.assertNotEqual(
            shadow_binding["targetGraphHash"], shadow_binding["shadowGraphHash"]
        )
        self.assertNotEqual(
            shadow_binding["targetCapacitySigner"],
            shadow_binding["shadowCapacitySigner"],
        )
        pricing = receipt["gasEvidence"]["pricing"]
        self.assertEqual(
            int(pricing["configuredL2GasPriceWei"]),
            max(
                int(pricing["ethGasPriceWei"]),
                int(pricing["blockBaseFeePerGasWei"]),
            ),
        )
        archive = self.fixture.stateful_rehearsal_archive
        self.assertEqual(len(archive["targetDeployment"]["records"]), 145)
        self.assertEqual(
            len(archive["shadowLifecycle"]["records"]),
            145 + 3 * receipt["gasEvidence"]["lifecycleTransactionCount"],
        )
        setup_methods = {
            record["method"]
            for section in ("targetDeployment", "shadowLifecycle")
            for record in archive[section]["setupRecords"]
        }
        self.assertNotIn("anvil_setCode", setup_methods)
        self.assertNotIn("anvil_setStorageAt", setup_methods)
        reserve = receipt["configuredValidatedOperationalReserve"]
        self.assertEqual(reserve["deploymentTransactionCount"], "24")
        self.assertEqual(reserve["lifecycleTransactionCount"], "26")
        self.assertEqual(reserve["totalTransactionCount"], "50")
        self.assertNotIn("minimum", " ".join(reserve).lower())
        distribution = reserve["walletDistribution"]
        self.assertEqual(
            {row["payerRole"] for row in distribution},
            {"deploymentSigner", "operational", "founder", "opener", "keeper"},
        )
        self.assertEqual(
            sum(int(row["safetyMarginWei"]) for row in distribution),
            int(reserve["safetyMarginWei"]),
        )
        self.assertEqual(
            sum(int(row["walletReserveWei"]) for row in distribution),
            int(reserve["walletReserveWei"]),
        )
        self.assertEqual(
            int(reserve["seedEscrowPrefundWei"]),
            int(reserve["founderBasketNotionalWei"]) + int(reserve["lpNativeBudgetWei"]),
        )

    def test_all_v3_plan_omits_reverting_checkpoints_and_uses_24_lifecycle_txs(self) -> None:
        fixture = CapacityFixture(self.root / "all-v3", has_v2_routes=False)
        receipt = fixture.assemble()
        self.assertFalse(receipt["launchable"])
        self.assertIn("task18_live_finalization_evidence_required", receipt["blockers"])
        self.assertEqual(receipt["gasEvidence"]["lifecycleTransactionCount"], 24)
        self.assertEqual(receipt["gasEvidence"]["transactionCount"], 48)
        actions = {tx["action"] for tx in receipt["gasEvidence"]["transactions"]}
        self.assertNotIn("lifecycle:checkpointV2Start", actions)
        self.assertNotIn("lifecycle:checkpointV2End", actions)

    def test_task10_valid_fixture_enforces_unique_roles_separate_from_deployer(self) -> None:
        script_dir = Path(__file__).resolve().parents[2] / "contracts" / "script"
        sys.path.insert(0, str(script_dir))
        try:
            import test_deployment_receipt as task10_tests

            validate_receipt = task10_tests.validate_receipt
            task10_tests.validate_receipt = lambda _receipt: None
            try:
                receipt = task10_tests.DeploymentReceiptHelperTest()._full_receipt_fixture()
            finally:
                task10_tests.validate_receipt = validate_receipt
            receipt["quoteService"] = {
                "status": "pending-task18",
                "endpoint": "",
                "serviceVersion": "",
                "evidenceSha256": "",
            }
            validate_receipt(receipt)
        finally:
            sys.path.remove(str(script_dir))
        signer = receipt["deploymentIntent"]["signer"].lower()
        role_addresses = {value.lower() for value in receipt["roles"].values()}
        self.assertEqual(len(role_addresses), 6)
        self.assertNotIn(signer, role_addresses)

    def test_gas_plan_requires_exact_calldata_nonce_counts_and_rpc_components(self) -> None:
        mutations = (
            ("nonce", lambda evidence: evidence["transactions"][12].__setitem__("nonce", "999")),
            (
                "calldata",
                lambda evidence: evidence["transactions"][30].__setitem__(
                    "calldata", evidence["transactions"][30]["calldata"] + "00"
                ),
            ),
            (
                "estimate",
                lambda evidence: evidence["transactions"][0].__setitem__(
                    "budgetedL2ExecutionGasUnits", "1"
                ),
            ),
            (
                "count",
                lambda evidence: evidence.__setitem__("lifecycleTransactionCount", 25),
            ),
            (
                "snapshot",
                lambda evidence: evidence["pricing"].__setitem__("pricingBlockHash", HASH_A),
            ),
        )
        for label, mutate in mutations:
            fixture = CapacityFixture(self.root / label)
            mutate(fixture.gas_evidence)
            receipt = fixture.assemble()
            with self.subTest(label=label):
                self.assertFalse(receipt["launchable"])
                self.assertIn("predeploy_operational_reserve_invalid", receipt["blockers"])
                self.assertIsNone(receipt["typedData"])

    def test_raw_rehearsal_and_orbit_archives_are_replayed_not_hash_claims(self) -> None:
        fixture = CapacityFixture(self.root / "rehearsal-raw")
        target_records = fixture.stateful_rehearsal_archive["targetDeployment"]["records"]
        response = json.loads(target_records[1]["responseJson"])
        response["result"] = "0x1"
        target_records[1]["responseJson"] = json.dumps(
            response, sort_keys=True, separators=(",", ":")
        )
        receipt = fixture.assemble()
        self.assertFalse(receipt["launchable"])
        self.assertIn("predeploy_operational_reserve_invalid", receipt["blockers"])

        fixture = CapacityFixture(self.root / "orbit-raw")
        poster = fixture.orbit_rpc_archive["records"][-1]
        raw = json.loads(poster["responseJson"])
        raw["result"] = "0x" + "00" * 96
        poster["responseJson"] = json.dumps(raw, sort_keys=True, separators=(",", ":"))
        poster["responseSha256"] = hashlib.sha256(poster["responseJson"].encode()).hexdigest()
        receipt = fixture.assemble()
        self.assertFalse(receipt["launchable"])
        self.assertIn("predeploy_operational_reserve_invalid", receipt["blockers"])

    def test_missing_gas_rehearsal_is_unknown_without_typed_data(self) -> None:
        references = copy.deepcopy(self.fixture.references)
        references.pop("predeployOperationalReserve")
        receipt = _assemble_authenticated_capacity_receipt(
            self.fixture.request(),
            route_candidate=self.fixture.route,
            deployment_receipt=self.fixture.deployment,
            admission_receipt=self.fixture.admission,
            fork_simulation=self.fixture.simulation,
            predeploy_operational_reserve=None,
            gas_deployment_plan=None,
            gas_shadow_deployment_plan=None,
            founder_gas_evidence=None,
            stateful_rehearsal_archive=None,
            orbit_rpc_archive=None,
            references=references,
            policy=self.fixture.policy,
        )
        self.assertFalse(receipt["launchable"])
        self.assertIn("predeploy_operational_reserve_missing", receipt["blockers"])
        self.assertIsNone(receipt["typedData"])

    def test_every_current_task10_status_requires_separate_task18_finalization(self) -> None:
        for status in ("dry-run", "local-rehearsal", "untrusted-rpc-archive"):
            with self.subTest(status=status):
                self.fixture.deployment["deploymentStatus"] = status
                receipt = self.fixture.assemble()
                self.assertFalse(receipt["launchable"])
                self.assertIn("task18_live_finalization_evidence_required", receipt["blockers"])
                self.assertIsNone(receipt["receiptData"])
                self.assertIsNone(receipt["typedData"])
                self.assertIsNone(receipt["eip712Digest"])

    def test_task10_validation_requires_fresh_build_info_replay_not_status_string(self) -> None:
        self.assertEqual(
            capacity_module._validate_task10(Path("receipt.json"), self.root, None),
            "task10_validator_runtime_unavailable",
        )
        completed = mock.Mock(returncode=0)
        hostile = {
            "FOUNDRY_SOLC": "/attacker/solc",
            "NODE_OPTIONS": "--require=/attacker/hook.js",
            "GIT_CONFIG_GLOBAL": "/attacker/gitconfig",
            "PYTHONPATH": "/attacker/python",
        }
        with mock.patch.dict(os.environ, hostile, clear=False), mock.patch.object(
            capacity_module.subprocess, "run", return_value=completed
        ) as run:
            self.assertIsNone(
                capacity_module._validate_task10(
                    Path("receipt.json"), self.root, Path("build-info.json")
                )
            )
        command = run.call_args.args[0]
        environment = run.call_args.kwargs["env"]
        self.assertIn("--build-info", command)
        self.assertEqual(command[command.index("--build-info") + 1], "build-info.json")
        for key, hostile_value in hostile.items():
            self.assertNotEqual(environment.get(key), hostile_value)
        self.assertEqual(environment["GIT_CONFIG_GLOBAL"], os.devnull)

    def test_postdeploy_receipt_rejects_rebound_source_replay_identity(self) -> None:
        self.fixture.predeploy_reserve["sourceReplayIdentity"]["attestationSha256"] = "0" * 64
        receipt = self.fixture.assemble()
        self.assertFalse(receipt["launchable"])
        self.assertIn("predeploy_operational_reserve_invalid", receipt["blockers"])
        self.assertIsNone(receipt["typedData"])

    def test_digest_matches_exact_solidity_vector_and_every_field_binds(self) -> None:
        data = {
            "chainId": "4663",
            "genesis": GENESIS,
            "routesHash": ROUTE_HASH,
            "seedConfigHash": SEED_HASH,
            "snapshotBlock": "12345",
            "snapshotTimestamp": "1800000000",
            "cap": str(10 * 10**18),
            "founderNotional": str(3 * 10**18),
            "expiresAt": "1800003600",
            "nonce": "7",
        }
        expected = "0x7e008c1508c642c3c992685cf3f48d262d8624a1905185972fe002b8ab7ab855"
        self.assertEqual(capacity_receipt_digest(data), expected)
        noncanonical = dict(data)
        noncanonical["nonce"] = 7
        with self.assertRaisesRegex(CapacityValidationError, "decimal string"):
            capacity_receipt_digest(noncanonical)
        for field in data:
            changed = dict(data)
            if field == "genesis":
                changed[field] = "0x" + "99" * 20
            elif field in ("routesHash", "seedConfigHash"):
                changed[field] = "0x" + "99" * 32
            else:
                changed[field] = str(int(changed[field]) + 1)
            with self.subTest(field=field):
                self.assertNotEqual(capacity_receipt_digest(changed), expected)

    def test_supply_identity_is_exact_not_only_inequality(self) -> None:
        blockers: list[str] = []
        normalized = _validate_supply_split(self.fixture.simulation["supplySplit"], blockers)
        self.assertEqual(blockers, [])
        self.assertEqual(
            int(normalized["additionalCoveredLpMint"]) + 1_000_000,
            int(normalized["positionMetf"]) + int(normalized["lockBalanceMetf"]),
        )
        self.fixture.simulation["supplySplit"]["lockBalanceMetf"] = str(
            int(self.fixture.simulation["supplySplit"]["lockBalanceMetf"]) + 1
        )
        receipt = self.fixture.assemble()
        self.assertFalse(receipt["launchable"])
        self.assertIn("covered_seed_supply_identity_mismatch", receipt["blockers"])
        self.assertIsNone(receipt["typedData"])

    def test_live_immutable_policy_mutation_blocks_digest(self) -> None:
        for field, value in (
            ("projectFeeBps", 99),
            ("minRaiseWei", str(10**18 + 500)),
            ("basketEthWei", str(self.fixture.basket + 5)),
            ("deploymentFactory", "0x" + "99" * 20),
        ):
            fixture = CapacityFixture(self.root / field)
            fixture.simulation["livePolicy"][field] = value
            receipt = fixture.assemble()
            with self.subTest(field=field):
                self.assertFalse(receipt["launchable"])
                self.assertIsNone(receipt["eip712Digest"])
                self.assertTrue(any("live_" in blocker for blocker in receipt["blockers"]))

    def test_each_leg_requires_a_pass_and_exact_search_boundary_proof(self) -> None:
        mutations = (
            ("capacityCandidatePassed", False),
            ("nextCandidatePassed", True),
            ("nextCandidateNetRaiseWei", str(10 * 10**18 + 100)),
            ("boundaryReason", "TWAL_CEILING"),
        )
        for field, value in mutations:
            fixture = CapacityFixture(self.root / field)
            fixture.simulation["legs"][0][field] = value
            with self.subTest(field=field), self.assertRaises(CapacityValidationError):
                fixture.assemble()

    def test_old_or_wrong_snapshot_and_any_artifact_rebinding_block(self) -> None:
        self.fixture.simulation["observedHeadTimestamp"] = self.fixture.snapshot_timestamp + 3_601
        stale = self.fixture.assemble()
        self.assertFalse(stale["launchable"])
        self.assertIn("snapshot_older_than_one_hour_at_simulation", stale["blockers"])
        fixture = CapacityFixture(self.root / "hash")
        fixture.simulation["capacityPolicySha256"] = "00" * 32
        rebound = fixture.assemble()
        self.assertFalse(rebound["launchable"])
        self.assertIn("fork_policy_artifact_mismatch", rebound["blockers"])

    def test_task12_numeric_twal_and_exact_gate_evidence_are_mandatory(self) -> None:
        for mutation in ("null", "evidence", "status", "order"):
            fixture = CapacityFixture(self.root / mutation)
            metrics = fixture.admission["tokens"][0]["metrics"]
            gate = fixture.admission["tokens"][0]["gates"]["minimum_twal"]
            if mutation == "null":
                metrics["twal24hNativeWei"] = None
            elif mutation == "evidence":
                gate["evidenceSha256"] = ["f" * 64]
            elif mutation == "status":
                gate["status"] = "UNKNOWN"
            else:
                metrics["twalEvidenceSha256"] = ["f" * 64, "0" * 63 + "1"]
                gate["evidenceSha256"] = list(metrics["twalEvidenceSha256"])
            with self.subTest(mutation=mutation), self.assertRaises(CapacityValidationError):
                fixture.assemble()

    def test_authored_fork_pass_digest_gas_and_supply_are_forbidden_request_fields(self) -> None:
        for field in ("forkSimulation", "digest", "gasReserveWei", "supplySplit", "privateKey", "signature"):
            request = self.fixture.request()
            request[field] = {} if field in ("forkSimulation", "supplySplit") else "x"
            with self.subTest(field=field), self.assertRaises(CapacityValidationError):
                build_capacity_receipt(request, repo_root=self.root)

    def test_rehashed_fake_task10_11_12_claims_remain_unknown_without_typed_data(self) -> None:
        receipt = build_capacity_receipt(self.fixture.request(), repo_root=self.root)
        self.assertFalse(receipt["launchable"])
        self.assertIn("task10_semantics_invalid", receipt["blockers"])
        self.assertIn("task11_semantics_invalid", receipt["blockers"])
        self.assertIn("task12_semantics_invalid", receipt["blockers"])
        self.assertIsNone(receipt["typedData"])
        self.assertIsNone(receipt["eip712Digest"])

    def test_policy_hash_duplicate_json_path_escape_and_symlink_are_rejected(self) -> None:
        request = self.fixture.request()
        request["references"]["capacityPolicy"]["sha256"] = "00" * 32
        with self.assertRaisesRegex(CapacityValidationError, "sha256 mismatch"):
            build_capacity_receipt(request, repo_root=self.root)

        policy_path = self.root / self.fixture.references["capacityPolicy"]["file"]
        raw = b'{"schemaVersion":1,"schemaVersion":1}\n'
        policy_path.write_bytes(raw)
        request = self.fixture.request()
        request["references"]["capacityPolicy"]["sha256"] = hashlib.sha256(raw).hexdigest()
        with self.assertRaisesRegex(CapacityValidationError, "duplicate key"):
            build_capacity_receipt(request, repo_root=self.root)

        request = self.fixture.request()
        request["references"]["capacityPolicy"]["file"] = "../outside.json"
        with self.assertRaisesRegex(CapacityValidationError, "unsafe"):
            build_capacity_receipt(request, repo_root=self.root)

    def test_strict_json_rejects_nonfinite_and_duplicate_keys(self) -> None:
        with self.assertRaises(CapacityValidationError):
            _strict_json(b'{"x":NaN}', "fixture")
        with self.assertRaises(CapacityValidationError):
            _strict_json(b'{"x":1,"x":2}', "fixture")

    def test_every_schema_object_is_closed_to_extra_fields(self) -> None:
        schema_dir = Path(__file__).resolve().parents[1] / "schema"
        schemas = {
            filename: json.loads((schema_dir / filename).read_text())
            for filename in (
                "capacity-receipt.schema.json",
                "predeploy-operational-reserve.schema.json",
                "predeploy-operational-reserve-request.schema.json",
            )
        }
        for filename in (
            "capacity-receipt.schema.json",
            "predeploy-operational-reserve.schema.json",
            "predeploy-operational-reserve-request.schema.json",
        ):
            with self.subTest(schema=filename):
                schema = schemas[filename]
                open_objects: list[str] = []

                def walk(value: object, path: str) -> None:
                    if isinstance(value, dict):
                        if value.get("type") == "object" and value.get("additionalProperties") is not False:
                            open_objects.append(path)
                        for key, item in value.items():
                            walk(item, path + "/" + key)
                    elif isinstance(value, list):
                        for index, item in enumerate(value):
                            walk(item, path + "/" + str(index))

                walk(schema, "#")
                self.assertEqual(open_objects, [])

    def test_capacity_schemas_resolve_every_reference_offline_from_repo(self) -> None:
        schema_dir = Path(__file__).resolve().parents[1] / "schema"
        schemas = {
            filename: json.loads((schema_dir / filename).read_text())
            for filename in (
                "capacity-receipt.schema.json",
                "predeploy-operational-reserve.schema.json",
                "predeploy-operational-reserve-request.schema.json",
            )
        }

        def resolve(document: object, pointer: str) -> object:
            value = document
            for encoded in pointer.removeprefix("/").split("/") if pointer else ():
                token = encoded.replace("~1", "/").replace("~0", "~")
                self.assertIsInstance(value, dict)
                value = value[token]
            return value

        def walk(value: object, filename: str) -> None:
            if isinstance(value, dict):
                reference = value.get("$ref")
                if reference is not None:
                    self.assertIsInstance(reference, str)
                    self.assertNotIn("://", reference)
                    target_file, separator, pointer = reference.partition("#")
                    target = schemas[target_file or filename]
                    if separator:
                        resolve(target, pointer)
                for child in value.values():
                    walk(child, filename)
            elif isinstance(value, list):
                for child in value:
                    walk(child, filename)

        for filename, schema in schemas.items():
            with self.subTest(schema=filename):
                self.assertEqual(schema["$id"], filename)
                walk(schema, filename)


if __name__ == "__main__":
    unittest.main()
