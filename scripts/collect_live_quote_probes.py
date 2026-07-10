#!/usr/bin/env python3
"""Collect fail-closed, read-only live evidence from the public quote endpoint."""

from __future__ import annotations

import argparse
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import hashlib
import json
import math
import os
from pathlib import Path
import secrets
import sys
import tempfile
from typing import Any, Callable, Dict, Mapping, Optional, Sequence
import urllib.error
import urllib.request
from urllib.parse import urlparse

from json_schema import JsonSchemaError, load_json, validate_json_schema
from validate_public_deployment import (
    PublicDeploymentError,
    _reject_markers,
    _service_evidence_identity,
    _validate_probe_request,
    _validate_probe_response,
)


ROOT = Path(__file__).resolve().parent.parent
DEFAULT_SCHEMA = ROOT / "release" / "public-deployment-candidate.schema.json"
CANONICAL_ENDPOINT = "https://thememeetf.com/api/quote"
MAX_RESPONSE_BYTES = 1_000_000
MAX_QUOTE_AGE_MS = 15_000
DEFAULT_TIMEOUT_SECONDS = 15.0
BUY_MIN_WEI = 10**15
BUY_RANGE_WEI = 9 * 10**15
SELL_MIN_UNITS = 10**18
SELL_RANGE_UNITS = 9 * 10**18
MODE_SPECS = (
    ("finalizedBuy", "finalized-buy", "buy", 5, False),
    ("recoverySell", "recovery-sell", "sellToETH", 7, False),
    ("degradedSell", "degraded-sell", "sellToETH", None, True),
)


class CollectorError(ValueError):
    pass


@dataclass(frozen=True)
class HttpResponse:
    status: int
    headers: Mapping[str, str]
    body: bytes
    final_url: str


@dataclass(frozen=True)
class _CollectedProbe:
    mode: str
    slug: str
    request_raw: bytes
    response_raw: bytes
    observed_block: Mapping[str, Any]
    passed_at_utc: str


Transport = Callable[[str, bytes, Dict[str, str], float], HttpResponse]
RandomBytes = Callable[[int], bytes]
Clock = Callable[[], datetime]


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(
        self,
        req: urllib.request.Request,
        fp: Any,
        code: int,
        msg: str,
        headers: Any,
        newurl: str,
    ) -> None:
        return None


def _response_headers(headers: Any) -> Dict[str, str]:
    result: Dict[str, str] = {}
    for key in headers.keys():
        values = headers.get_all(key) or []
        result[str(key)] = ", ".join(str(value) for value in values)
    return result


def _read_bounded(response: Any) -> bytes:
    raw = response.read(MAX_RESPONSE_BYTES + 1)
    if not isinstance(raw, bytes) or len(raw) > MAX_RESPONSE_BYTES:
        raise CollectorError("quote response exceeds the closed one-megabyte limit")
    return raw


def default_transport(url: str, body: bytes, headers: Dict[str, str], timeout: float) -> HttpResponse:
    request = urllib.request.Request(url, data=body, headers=headers, method="POST")
    opener = urllib.request.build_opener(_NoRedirect())
    try:
        with opener.open(request, timeout=timeout) as response:
            return HttpResponse(
                status=int(response.status),
                headers=_response_headers(response.headers),
                body=_read_bounded(response),
                final_url=str(response.geturl()),
            )
    except urllib.error.HTTPError as exc:
        return HttpResponse(
            status=int(exc.code),
            headers=_response_headers(exc.headers),
            body=_read_bounded(exc),
            final_url=str(exc.geturl()),
        )
    except (OSError, urllib.error.URLError) as exc:
        raise CollectorError("quote endpoint request failed: {}".format(exc)) from exc


def _strict_object(pairs: Sequence[tuple[str, Any]]) -> Dict[str, Any]:
    result: Dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise CollectorError("quote response contains duplicate JSON key {}".format(key))
        result[key] = value
    return result


def _strict_json(raw: bytes, label: str) -> Any:
    try:
        text = raw.decode("utf-8")
        return json.loads(
            text,
            object_pairs_hook=_strict_object,
            parse_constant=lambda value: (_ for _ in ()).throw(
                CollectorError("{} contains non-finite {}".format(label, value))
            ),
        )
    except CollectorError:
        raise
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise CollectorError("{} is not strict UTF-8 JSON".format(label)) from exc


def _canonical(value: Any) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def _sha(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _require_mapping(value: Any, label: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise CollectorError("{} must be an object".format(label))
    return value


def _validate_receipt(receipt_path: Path, root: Path, schema_path: Optional[Path]) -> Mapping[str, Any]:
    try:
        receipt = load_json(receipt_path, "public deployment candidate")
        if not isinstance(receipt, Mapping):
            raise CollectorError("public deployment candidate must be an object")
        validate_json_schema(receipt, schema_path or root / "release" / DEFAULT_SCHEMA.name)
        _reject_markers(receipt, "public deployment candidate")
    except (JsonSchemaError, PublicDeploymentError) as exc:
        raise CollectorError("public deployment candidate is not launch-ready: {}".format(exc)) from exc

    quote = _require_mapping(receipt.get("quoteService"), "quoteService")
    evidence = _require_mapping(receipt.get("evidence"), "evidence")
    pool = _require_mapping(receipt.get("canonicalPoolKey"), "canonicalPoolKey")
    endpoint = quote.get("endpoint")
    parsed = urlparse(str(endpoint or ""))
    if (
        endpoint != CANONICAL_ENDPOINT
        or parsed.scheme != "https"
        or parsed.netloc != "thememeetf.com"
        or parsed.path != "/api/quote"
        or parsed.params
        or parsed.query
        or parsed.fragment
        or parsed.username is not None
        or parsed.password is not None
    ):
        raise CollectorError("quoteService.endpoint is not the exact canonical HTTPS endpoint")
    if quote.get("status") != "verified-live" or quote.get("serviceVersion") != receipt.get("gitCommit"):
        raise CollectorError("quote service status/version is not bound to the public receipt")

    try:
        identity_input = {
            "chainId": receipt.get("chainId"),
            "gitCommit": receipt.get("gitCommit"),
            "deploymentReceiptSha256": _require_mapping(
                evidence.get("deploymentReceipt"), "evidence.deploymentReceipt"
            ).get("sha256"),
            "buildInfoSha256": _require_mapping(evidence.get("buildInfo"), "evidence.buildInfo").get("sha256"),
            "canonicalCheckpointSha256": _require_mapping(
                evidence.get("canonicalCheckpoint"), "evidence.canonicalCheckpoint"
            ).get("sha256"),
            "sourceVerificationSha256": _require_mapping(
                evidence.get("sourceVerification"), "evidence.sourceVerification"
            ).get("sha256"),
            "endpoint": endpoint,
            "serviceVersion": quote.get("serviceVersion"),
            "serviceArtifactSha256": quote.get("serviceArtifactSha256"),
            "routeHash": receipt.get("routeHash"),
            "poolId": pool.get("poolId"),
            "underlyingInfrastructure": receipt.get("underlyingInfrastructure"),
            "gasPolicy": quote.get("gasPolicy"),
        }
        derived = _service_evidence_identity(identity_input)
    except (TypeError, ValueError) as exc:
        raise CollectorError("quote service identity inputs are malformed") from exc
    if quote.get("serviceIdentitySha256") != derived:
        raise CollectorError("quote service identity is not derived from the receipt's immutable inputs")
    return receipt


def _random_value(rng: RandomBytes, size: int, label: str) -> bytes:
    try:
        value = rng(size)
    except Exception as exc:
        raise CollectorError("{} randomness failed".format(label)) from exc
    if not isinstance(value, bytes) or len(value) != size:
        raise CollectorError("{} randomness must return exactly {} bytes".format(label, size))
    return value


def _random_account(rng: RandomBytes, used: set[str]) -> str:
    for _attempt in range(8):
        raw = _random_value(rng, 20, "account")
        candidate = "0x" + raw.hex()
        if any(raw) and candidate not in used:
            used.add(candidate)
            return candidate
    raise CollectorError("account randomness did not produce a distinct non-zero challenge")


def _random_amount(rng: RandomBytes, action: str) -> str:
    sample = int.from_bytes(_random_value(rng, 16, "amount"), "big")
    if action == "buy":
        return str(BUY_MIN_WEI + sample % BUY_RANGE_WEI)
    return str(SELL_MIN_UNITS + sample % SELL_RANGE_UNITS)


def _request(receipt: Mapping[str, Any], mode: str, action: str, state: Optional[int], degraded: bool, account: str, amount: str) -> Dict[str, Any]:
    quote = _require_mapping(receipt["quoteService"], "quoteService")
    pool = _require_mapping(receipt["canonicalPoolKey"], "canonicalPoolKey")
    request = {
        "schemaVersion": 1,
        "chainId": receipt["chainId"],
        "account": account,
        "action": action,
        "amountIn": amount,
        "genesisState": state,
        "degradedPoolExit": degraded,
        "poolId": pool["poolId"],
        "serviceVersion": quote["serviceVersion"],
        "serviceIdentitySha256": quote["serviceIdentitySha256"],
        "serviceArtifactSha256": quote["serviceArtifactSha256"],
    }
    if not degraded:
        request["routeHash"] = receipt["routeHash"]
    try:
        _validate_probe_request(request, public=receipt, mode=mode)
    except PublicDeploymentError as exc:
        raise CollectorError("generated quote challenge is invalid: {}".format(exc)) from exc
    return request


def _normalize_headers(value: Mapping[str, str]) -> Dict[str, str]:
    if not isinstance(value, Mapping):
        raise CollectorError("quote response headers are malformed")
    result: Dict[str, str] = {}
    for key, item in value.items():
        if not isinstance(key, str) or not isinstance(item, str):
            raise CollectorError("quote response headers are malformed")
        normalized = key.strip().lower()
        if not normalized:
            raise CollectorError("quote response headers are malformed")
        result[normalized] = ", ".join(part for part in (result.get(normalized), item) if part)
    return result


def _utc_and_microseconds(value: datetime) -> tuple[datetime, int]:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise CollectorError("local receipt clock must return a timezone-aware datetime")
    utc = value.astimezone(timezone.utc)
    epoch = datetime(1970, 1, 1, tzinfo=timezone.utc)
    elapsed = utc - epoch
    return utc, elapsed // timedelta(microseconds=1)


def _validate_http_response(
    response: HttpResponse,
    *,
    endpoint: str,
    receipt: Mapping[str, Any],
    request: Mapping[str, Any],
    received_at: datetime,
) -> tuple[Mapping[str, Any], Mapping[str, Any], str]:
    if not isinstance(response, HttpResponse):
        raise CollectorError("quote transport returned a malformed response")
    if not isinstance(response.status, int) or isinstance(response.status, bool) or response.status != 200:
        raise CollectorError("quote endpoint must return HTTP 200")
    if response.final_url != endpoint:
        raise CollectorError("quote response did not come from the exact receipt endpoint")
    if not isinstance(response.body, bytes) or len(response.body) > MAX_RESPONSE_BYTES:
        raise CollectorError("quote response body is malformed or too large")
    headers = _normalize_headers(response.headers)
    media_type = headers.get("content-type", "").split(";", 1)[0].strip().lower()
    if media_type != "application/json":
        raise CollectorError("quote endpoint Content-Type must be application/json")
    cache_directives = {part.strip().lower() for part in headers.get("cache-control", "").split(",") if part.strip()}
    if "no-store" not in cache_directives:
        raise CollectorError("quote endpoint response must include Cache-Control no-store")

    parsed = _strict_json(response.body, "quote response")
    if not isinstance(parsed, Mapping):
        raise CollectorError("quote response must be an object")
    quoted_at = parsed.get("quotedAtMs")
    if (
        not isinstance(quoted_at, int)
        or isinstance(quoted_at, bool)
        or quoted_at <= 0
        or quoted_at % 1_000 != 0
    ):
        raise CollectorError("quote response quotedAtMs must be a positive whole-second timestamp")
    block_number = parsed.get("blockNumber")
    block_hash = parsed.get("blockHash")
    if not isinstance(block_number, str) or not block_number.isdigit() or block_number.startswith("0"):
        raise CollectorError("quote response blockNumber is not a positive canonical decimal")
    if not isinstance(block_hash, str):
        raise CollectorError("quote response blockHash is malformed")
    observed = {
        "number": int(block_number),
        "hash": block_hash,
        "timestamp": quoted_at // 1_000,
    }
    try:
        _validate_probe_response(parsed, public=receipt, request=request, observed_block=observed)
    except PublicDeploymentError as exc:
        raise CollectorError("quote response identity or semantics are invalid: {}".format(exc)) from exc

    received_utc, received_us = _utc_and_microseconds(received_at)
    age_us = received_us - quoted_at * 1_000
    if age_us < 0:
        raise CollectorError("quote response timestamp is from the future and is not fresh")
    if age_us > MAX_QUOTE_AGE_MS * 1_000:
        raise CollectorError("quote response differs from local receipt time by more than 15 seconds")
    passed_at = received_utc.isoformat(timespec="milliseconds").replace("+00:00", "Z")
    return parsed, observed, passed_at


def _collect(
    receipt: Mapping[str, Any],
    *,
    transport: Transport,
    rng: RandomBytes,
    clock: Clock,
    timeout: float,
) -> list[_CollectedProbe]:
    endpoint = str(_require_mapping(receipt["quoteService"], "quoteService")["endpoint"])
    parsed_endpoint = urlparse(endpoint)
    origin = "{}://{}".format(parsed_endpoint.scheme, parsed_endpoint.netloc)
    headers = {
        "Accept": "application/json",
        "Cache-Control": "no-store",
        "Content-Type": "application/json",
        "Origin": origin,
        "Sec-Fetch-Site": "same-origin",
        # Do not expose a gate-specific marker that a selective endpoint could
        # special-case. The cryptographic challenge remains in account/amount.
        "User-Agent": "Mozilla/5.0",
    }
    used_accounts: set[str] = set()
    collected: list[_CollectedProbe] = []
    for mode, slug, action, state, degraded in MODE_SPECS:
        request = _request(
            receipt,
            mode,
            action,
            state,
            degraded,
            _random_account(rng, used_accounts),
            _random_amount(rng, action),
        )
        request_raw = _canonical(request)
        try:
            response = transport(endpoint, request_raw, dict(headers), timeout)
        except CollectorError:
            raise
        except Exception as exc:
            raise CollectorError("quote endpoint transport failed: {}".format(exc)) from exc
        received_at = clock()
        _parsed, observed, passed_at = _validate_http_response(
            response,
            endpoint=endpoint,
            receipt=receipt,
            request=request,
            received_at=received_at,
        )
        collected.append(
            _CollectedProbe(
                mode=mode,
                slug=slug,
                request_raw=request_raw,
                response_raw=response.body,
                observed_block=observed,
                passed_at_utc=passed_at,
            )
        )
    return collected


def _artifact_plan(root: Path, evidence_root: Path, collected: Sequence[_CollectedProbe]) -> tuple[Dict[str, Any], list[tuple[Path, bytes]]]:
    probes: Dict[str, Any] = {}
    artifacts: list[tuple[Path, bytes]] = []
    for item in collected:
        references: Dict[str, Dict[str, str]] = {}
        for kind, raw in (("request", item.request_raw), ("response", item.response_raw)):
            digest = _sha(raw)
            target = evidence_root / "quote-probe-{}-{}-{}.json".format(item.slug, kind, digest)
            references[kind] = {"path": target.relative_to(root).as_posix(), "sha256": digest}
            artifacts.append((target, raw))
        probes[item.mode] = {
            "status": "passed",
            "observedBlock": dict(item.observed_block),
            "request": references["request"],
            "response": references["response"],
            "passedAtUtc": item.passed_at_utc,
        }
    return probes, artifacts


def _write_artifacts(evidence_root: Path, artifacts: Sequence[tuple[Path, bytes]]) -> None:
    evidence_root.mkdir(parents=True, exist_ok=True)
    if evidence_root.is_symlink() or not evidence_root.is_dir():
        raise CollectorError("release evidence directory is missing or symlinked")
    staged: list[tuple[Path, Path]] = []
    published: list[Path] = []
    try:
        for target, raw in artifacts:
            if target.is_symlink():
                raise CollectorError("content-addressed evidence target is symlinked")
            if target.exists():
                if not target.is_file() or target.read_bytes() != raw:
                    raise CollectorError("content-addressed evidence target already contains different bytes")
                continue
            with tempfile.NamedTemporaryFile(
                mode="wb",
                prefix=".quote-probe-",
                suffix=".tmp",
                dir=evidence_root,
                delete=False,
            ) as handle:
                temporary = Path(handle.name)
                handle.write(raw)
                handle.flush()
                os.fsync(handle.fileno())
            os.chmod(temporary, 0o644)
            staged.append((temporary, target))
        for temporary, target in staged:
            if target.exists() or target.is_symlink():
                if target.is_symlink() or not target.is_file() or target.read_bytes() != temporary.read_bytes():
                    raise CollectorError("content-addressed evidence target changed during collection")
                temporary.unlink()
            else:
                try:
                    os.link(temporary, target)
                except FileExistsError:
                    if target.is_symlink() or not target.is_file() or target.read_bytes() != temporary.read_bytes():
                        raise CollectorError("content-addressed evidence target changed during collection")
                else:
                    published.append(target)
                temporary.unlink()
    except Exception:
        for target in reversed(published):
            target.unlink(missing_ok=True)
        raise
    finally:
        for temporary, _target in staged:
            if temporary.exists():
                temporary.unlink()


def collect_live_quote_probes(
    receipt_path: Path,
    *,
    repo_root: Path = ROOT,
    schema_path: Optional[Path] = None,
    transport: Optional[Transport] = None,
    rng: Optional[RandomBytes] = None,
    clock: Optional[Clock] = None,
    timeout: float = DEFAULT_TIMEOUT_SECONDS,
) -> Dict[str, Any]:
    if not isinstance(timeout, (int, float)) or isinstance(timeout, bool) or not math.isfinite(timeout) or timeout <= 0 or timeout > 60:
        raise CollectorError("quote timeout must be finite and within 0..60 seconds")
    root = repo_root.resolve()
    if not root.is_dir():
        raise CollectorError("repository root is not a directory")
    receipt = _validate_receipt(receipt_path, root, schema_path)
    collected = _collect(
        receipt,
        transport=transport or default_transport,
        rng=rng or secrets.token_bytes,
        clock=clock or (lambda: datetime.now(timezone.utc)),
        timeout=float(timeout),
    )
    evidence_root = root / "release" / "evidence" / str(receipt["chainId"]) / str(receipt["gitCommit"])
    resolved_parent = evidence_root.parent.resolve()
    if root != resolved_parent and root not in resolved_parent.parents:
        raise CollectorError("release evidence path escapes the repository")
    probes, artifacts = _artifact_plan(root, evidence_root, collected)
    _write_artifacts(evidence_root, artifacts)
    return probes


def main(
    argv: Optional[list[str]] = None,
    *,
    transport: Optional[Transport] = None,
    rng: Optional[RandomBytes] = None,
    clock: Optional[Clock] = None,
) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("receipt", type=Path)
    parser.add_argument("--repo-root", type=Path, default=ROOT)
    parser.add_argument("--schema", type=Path)
    parser.add_argument("--timeout", type=float, default=DEFAULT_TIMEOUT_SECONDS)
    args = parser.parse_args(argv)
    try:
        probes = collect_live_quote_probes(
            args.receipt,
            repo_root=args.repo_root,
            schema_path=args.schema,
            transport=transport,
            rng=rng,
            clock=clock,
            timeout=args.timeout,
        )
    except Exception as exc:
        print("live quote probe collection failed: {}".format(exc), file=sys.stderr)
        return 1
    print(json.dumps(probes, sort_keys=True, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
