#!/usr/bin/env python3
"""Rebuild and validate the fresh content-addressed predeploy reserve proof."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
import time
from typing import Any, Dict, Mapping, Optional

from json_schema import JsonSchemaError, load_json, validate_json_schema


ROOT = Path(__file__).resolve().parent.parent
REQUEST_SCHEMA = ROOT / "scanner" / "schema" / "predeploy-operational-reserve-request.schema.json"
RECEIPT_SCHEMA = ROOT / "scanner" / "schema" / "predeploy-operational-reserve.schema.json"
REQUEST_PATH = ROOT / "release" / "predeploy-reserve-request.json"


class PredeployValidationError(ValueError):
    pass


def validate_predeploy_envelope(request: Mapping[str, Any]) -> None:
    try:
        from scanner.metf.capacity import CapacityValidationError, _parse_predeploy_request

        _parse_predeploy_request(request)
    except (CapacityValidationError, KeyError, TypeError, ValueError) as exc:
        raise PredeployValidationError(str(exc)) from exc


def validate_receipt_freshness(receipt: Mapping[str, Any], *, now: int) -> None:
    if receipt.get("chainId") != 4663:
        raise PredeployValidationError("predeploy receipt must target chain 4663")
    snapshot = receipt.get("snapshot")
    policy = receipt.get("policy")
    if not isinstance(snapshot, Mapping) or not isinstance(policy, Mapping):
        raise PredeployValidationError("predeploy snapshot or policy is missing")
    finality = snapshot.get("finality")
    if not isinstance(finality, Mapping) or finality.get("tag") != "finalized":
        raise PredeployValidationError("predeploy snapshot is not finalized")
    block_number = snapshot.get("blockNumber")
    block_hash = snapshot.get("blockHash")
    if finality.get("blockNumber") != block_number or finality.get("blockHash") != block_hash:
        raise PredeployValidationError("predeploy finalized identity differs from the snapshot")
    timestamp = snapshot.get("timestamp")
    expires_raw = receipt.get("expiresAt")
    freshness = policy.get("receiptFreshnessSeconds")
    if (
        not isinstance(timestamp, int)
        or isinstance(timestamp, bool)
        or not isinstance(expires_raw, str)
        or not expires_raw.isdigit()
        or freshness != 3_600
    ):
        raise PredeployValidationError("predeploy freshness fields are malformed")
    expires_at = int(expires_raw)
    if expires_at != timestamp + freshness:
        raise PredeployValidationError("predeploy expiry does not match the one-hour policy")
    if now < timestamp:
        raise PredeployValidationError("predeploy snapshot timestamp is in the future")
    if now > expires_at:
        raise PredeployValidationError("predeploy reserve has expired")


def _reserve_formula(receipt: Mapping[str, Any]) -> None:
    from scanner.metf.capacity import calculate_configured_operational_reserve

    reserve = receipt.get("configuredValidatedOperationalReserve")
    gas = receipt.get("gasEvidence")
    if not isinstance(reserve, Mapping) or not isinstance(gas, Mapping):
        raise PredeployValidationError("predeploy reserve or gas evidence is missing")
    pricing = gas.get("pricing")
    transactions = gas.get("transactions")
    if not isinstance(pricing, Mapping) or not isinstance(transactions, list):
        raise PredeployValidationError("predeploy gas pricing or transactions are missing")
    deployment_count = gas.get("deploymentTransactionCount")
    lifecycle_count = gas.get("lifecycleTransactionCount")
    transaction_count = gas.get("transactionCount")
    if (
        deployment_count != 24
        or lifecycle_count not in (24, 26)
        or transaction_count != deployment_count + lifecycle_count
        or len(transactions) != transaction_count
        or pricing.get("pricingBlockTag") != "finalized"
    ):
        raise PredeployValidationError("predeploy target plus shadow gas plan is incomplete")
    expected = calculate_configured_operational_reserve(
        int(str(reserve.get("founderBasketNotionalWei"))),
        int(str(reserve.get("lpNativeBudgetWei"))),
        int(str(reserve.get("l2ExecutionGasUnits"))),
        int(str(reserve.get("l1PosterGasUnits"))),
        int(str(pricing.get("configuredL2GasPriceWei"))),
        int(str(pricing.get("nodeInterfaceBaseFeeWei"))),
        deployment_transaction_count=deployment_count,
        lifecycle_transaction_count=lifecycle_count,
        gas_reserve_multiplier_bps=20_000,
        safety_margin_bps=2_500,
    )
    for key, value in expected.items():
        if str(reserve.get(key)) != str(value):
            raise PredeployValidationError("predeploy reserve formula mismatch at {}".format(key))
    distribution = reserve.get("walletDistribution")
    if not isinstance(distribution, list) or len(distribution) != 5:
        raise PredeployValidationError("predeploy wallet reserve distribution is incomplete")
    if sum(int(str(item.get("walletReserveWei"))) for item in distribution if isinstance(item, Mapping)) != expected[
        "walletReserveWei"
    ]:
        raise PredeployValidationError("predeploy wallet reserve distribution does not close")


def validate_predeploy_capacity(
    request_path: Path = REQUEST_PATH,
    *,
    repo_root: Path = ROOT,
    now: Optional[int] = None,
) -> Dict[str, Any]:
    root = repo_root.resolve()
    path = request_path.resolve()
    expected_path = root / "release" / "predeploy-reserve-request.json"
    if path != expected_path:
        raise PredeployValidationError("production predeploy request path is not canonical")
    request = load_json(path, "predeploy reserve request")
    if not isinstance(request, Mapping):
        raise PredeployValidationError("predeploy reserve request must be an object")
    validate_json_schema(request, root / "scanner" / "schema" / REQUEST_SCHEMA.name)
    validate_predeploy_envelope(request)

    try:
        from scanner.metf.capacity import CapacityValidationError, build_predeploy_operational_reserve

        receipt = build_predeploy_operational_reserve(request, repo_root=root)
    except (CapacityValidationError, OSError, ValueError) as exc:
        raise PredeployValidationError(str(exc)) from exc
    validate_json_schema(receipt, root / "scanner" / "schema" / RECEIPT_SCHEMA.name)
    if (
        receipt.get("receiptType") != "metf.phase0.predeploy-operational-reserve"
        or receipt.get("schemaVersion") != 1
        or receipt.get("status") != "PREDEPLOY_ONLY"
        or receipt.get("launchable") is not False
        or receipt.get("blockers") != ["live_finalized_graph_and_admission_not_yet_verified"]
        or receipt.get("typedData") is not None
        or receipt.get("eip712Digest") is not None
        or receipt.get("bindings") != request.get("references")
        or receipt.get("deploymentPlanIdentity") != request.get("deploymentPlanIdentity")
        or receipt.get("sourceReplayIdentity") != request.get("sourceReplayIdentity")
        or receipt.get("toolchain") != request.get("toolchain")
    ):
        raise PredeployValidationError("canonical predeploy receipt identity is incomplete")
    validate_receipt_freshness(receipt, now=int(time.time()) if now is None else now)
    _reserve_formula(receipt)
    return dict(receipt)


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--request", type=Path, default=REQUEST_PATH)
    parser.add_argument("--repo-root", type=Path, default=ROOT)
    args = parser.parse_args(argv)
    try:
        receipt = validate_predeploy_capacity(args.request, repo_root=args.repo_root)
    except (PredeployValidationError, JsonSchemaError, OSError, ValueError) as exc:
        print("predeploy capacity validation failed: {}".format(exc), file=sys.stderr)
        return 1
    print(
        json.dumps(
            {
                "status": "PASS",
                "receiptType": receipt["receiptType"],
                "snapshot": receipt["snapshot"],
                "expiresAt": receipt["expiresAt"],
                "configuredValidatedOperationalReserveWei": receipt[
                    "configuredValidatedOperationalReserve"
                ]["configuredValidatedOperationalReserveWei"],
            },
            sort_keys=True,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
