#!/usr/bin/env python3
"""Validate the durable Founder release and risk acceptance.

Live market evidence and transaction authorization intentionally live in
separate, short-lived phase plans.  This validator therefore never requires a
Capacity receipt and never expires an otherwise valid risk acceptance.
"""

from __future__ import annotations

import argparse
import base64
import binascii
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time
from typing import Any, Mapping, Optional, Sequence

from hermetic_env import closed_environment
from json_schema import JsonSchemaError, load_json, validate_json_schema


ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
DEFAULT_SCHEMA = ROOT / "config" / "founder-input.schema.json"
ADMISSION_SCHEMA = ROOT / "scanner" / "schema" / "admission-receipt.schema.json"
CAPACITY_SCHEMA = ROOT / "scanner" / "schema" / "capacity-receipt.schema.json"
DEPLOYMENT_SCHEMA = ROOT / "deployments" / "schema.json"
FOUNDER_ACCEPTANCE_DOMAIN = b"mETF Phase-0 Durable Founder Release Acceptance v2"
EXPECTED_CAST_VERSION = "1.7.1"
EXPECTED_FOUNDRY_COMMIT = "4072e48705af9d93e3c0f6e29e93b5e9a40caed8"
CANONICAL_REPOSITORY = "https://github.com/thememeetf/meme-etf"
ROLE_NAMES = (
    "deployer",
    "opener",
    "keeper",
    "capacitySigner",
    "guardian",
    "feeRecipient",
    "founder",
)
DEPLOYMENT_ROLE_NAMES = (
    "guardian",
    "feeRecipient",
    "opener",
    "keeper",
    "capacitySigner",
    "founder",
)
EVIDENCE_PATH_RE = re.compile(
    r"^release/evidence/(4663|46630)/([0-9a-f]{40})/(?!.*(?:^|/)\.\.(?:/|$)).+$"
)


class FounderInputError(ValueError):
    pass


def _mapping(value: Any, label: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise FounderInputError("{} must be an object".format(label))
    return value


def _file_sha256(path: Path, label: str) -> str:
    if path.is_symlink() or not path.is_file():
        raise FounderInputError("{} is missing or symlinked".format(label))
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _utc(value: Any, label: str) -> int:
    if not isinstance(value, str):
        raise FounderInputError("{} must be UTC text".format(label))
    try:
        parsed = datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except ValueError as exc:
        raise FounderInputError("{} is not exact UTC".format(label)) from exc
    if parsed.strftime("%Y-%m-%dT%H:%M:%SZ") != value:
        raise FounderInputError("{} is not canonical UTC".format(label))
    return int(parsed.timestamp())


def _same_address(left: Any, right: Any) -> bool:
    return isinstance(left, str) and isinstance(right, str) and left.lower() == right.lower()


def _canonical_bytes(value: Any) -> bytes:
    return json.dumps(
        value,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    ).encode("utf-8")


def _reject_sentinels(value: Any, label: str = "manifest") -> None:
    """Production artifacts must not contain documentation placeholders."""

    if isinstance(value, Mapping):
        for key, child in value.items():
            _reject_sentinels(child, "{}.{}".format(label, key))
        return
    if isinstance(value, list):
        for index, child in enumerate(value):
            _reject_sentinels(child, "{}[{}]".format(label, index))
        return
    if isinstance(value, str):
        lowered = value.lower()
        if ".invalid" in lowered or "replace_with" in lowered or lowered.startswith("replace_"):
            raise FounderInputError("{} contains an example sentinel".format(label))


def founder_acceptance_digest(manifest: Mapping[str, Any]) -> str:
    """Hash the entire handoff, excluding only its digest and signature bytes."""

    if not isinstance(manifest, Mapping):
        raise FounderInputError("Founder manifest must be an object")
    risk_value = manifest.get("riskAcceptance")
    if not isinstance(risk_value, Mapping):
        raise FounderInputError("riskAcceptance must be an object")
    risk = dict(risk_value)
    risk.pop("digest", None)
    risk.pop("signature", None)
    unsigned = dict(manifest)
    unsigned["riskAcceptance"] = risk
    canonical = _canonical_bytes(unsigned)
    return "0x" + hashlib.sha256(
        FOUNDER_ACCEPTANCE_DOMAIN + b"\x00" + canonical
    ).hexdigest()


def verify_eip191_signature(
    *, address: Any, digest: Any, signature: Any, label: str
) -> None:
    cast = shutil.which("cast")
    if cast is None:
        raise FounderInputError("pinned cast executable is unavailable")
    try:
        identity = subprocess.run(
            [cast, "--version"],
            check=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            env=closed_environment(),
        ).stdout
    except (OSError, subprocess.CalledProcessError) as exc:
        raise FounderInputError("cannot verify pinned cast identity") from exc
    if (
        "cast Version: {}".format(EXPECTED_CAST_VERSION) not in identity
        or "Commit SHA: {}".format(EXPECTED_FOUNDRY_COMMIT) not in identity
    ):
        raise FounderInputError("cast does not match the pinned Foundry release")
    try:
        result = subprocess.run(
            [
                cast,
                "wallet",
                "verify",
                "--address",
                str(address),
                str(digest),
                str(signature),
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            env=closed_environment(),
        )
    except OSError as exc:
        raise FounderInputError("{} signature verification failed".format(label)) from exc
    if result.returncode != 0:
        raise FounderInputError("{} signature is invalid".format(label))


def _verify_founder_signature(manifest: Mapping[str, Any], roles: Mapping[str, Any]) -> None:
    risk = _mapping(manifest.get("riskAcceptance"), "riskAcceptance")
    if risk.get("signatureType") != "EIP-191":
        raise FounderInputError("Founder acceptance must use EIP-191")
    expected_digest = founder_acceptance_digest(manifest)
    if risk.get("digest") != expected_digest:
        raise FounderInputError("Founder acceptance digest mismatch")
    verify_eip191_signature(
        address=roles.get("founder"),
        digest=expected_digest,
        signature=risk.get("signature"),
        label="Founder acceptance",
    )


def _validate_admission_receipt(
    receipt: Mapping[str, Any], *, receipt_path: Path, repo_root: Path
) -> None:
    try:
        validate_json_schema(receipt, ADMISSION_SCHEMA)
    except JsonSchemaError as exc:
        raise FounderInputError("admission receipt schema: {}".format(exc)) from exc
    try:
        from scanner.metf.receipt import ReceiptValidationError, validate_receipt_semantics
    except ImportError as exc:
        raise FounderInputError("admission receipt validator is unavailable") from exc
    try:
        validate_receipt_semantics(
            receipt,
            evidence_root=receipt_path.resolve().parent,
            repo_root=repo_root.resolve(),
        )
    except (OSError, ReceiptValidationError, ValueError) as exc:
        raise FounderInputError("admission receipt semantics: {}".format(exc)) from exc
    if receipt.get("launchable") is not True or receipt.get("chainId") != 4663:
        raise FounderInputError("admission receipt is not a launchable Mainnet PASS")


def _validate_capacity_receipt(receipt: Mapping[str, Any], *, repo_root: Path) -> None:
    try:
        validate_json_schema(receipt, CAPACITY_SCHEMA)
    except JsonSchemaError as exc:
        raise FounderInputError("capacity receipt schema: {}".format(exc)) from exc
    if (
        receipt.get("receiptType") != "metf.phase0.capacity"
        or receipt.get("schemaVersion") != 1
        or receipt.get("launchable") is not True
        or receipt.get("status") != "PASS"
        or receipt.get("blockers") != []
        or receipt.get("chainId") != 4663
    ):
        raise FounderInputError("capacity receipt is not a launchable Mainnet PASS")
    try:
        from scanner.metf.capacity import (
            CapacityValidationError,
            _typed_data,
            build_capacity_receipt,
            capacity_receipt_digest,
        )
        from validate_predeploy_capacity import (
            PredeployValidationError,
            _reserve_formula,
        )
    except ImportError as exc:
        raise FounderInputError("capacity receipt validator is unavailable") from exc
    try:
        receipt_data = _mapping(receipt.get("receiptData"), "capacity receiptData")
        digest = capacity_receipt_digest(receipt_data)
        if receipt.get("eip712Digest") != digest:
            raise FounderInputError("capacity EIP-712 digest mismatch")
        if receipt.get("typedData") != _typed_data(receipt_data, digest):
            raise FounderInputError("capacity typed-data projection mismatch")
        _reserve_formula(receipt)
        snapshot = _mapping(receipt.get("snapshot"), "capacity snapshot")
        rebuilt = build_capacity_receipt(
            {
                "chainId": receipt.get("chainId"),
                "snapshotBlock": snapshot.get("blockNumber"),
                "snapshotBlockHash": snapshot.get("blockHash"),
                "snapshotTimestamp": snapshot.get("timestamp"),
                "nonce": int(str(receipt_data.get("nonce"))),
                "references": dict(_mapping(receipt.get("bindings"), "capacity bindings")),
            },
            repo_root=repo_root.resolve(),
        )
        if rebuilt != receipt:
            raise FounderInputError("capacity receipt does not match a fresh authenticated rebuild")
    except FounderInputError:
        raise
    except (CapacityValidationError, PredeployValidationError, KeyError, OSError, TypeError, ValueError) as exc:
        raise FounderInputError("capacity receipt semantics: {}".format(exc)) from exc


def _validate_release_manifest_evidence(
    receipt: Mapping[str, Any], *, receipt_path: Path, repo_root: Path
) -> None:
    """Run the canonical release validator, including browser evidence.

    A parallel, reduced Founder-only implementation previously drifted from the
    actual release gate.  The Founder path now deliberately calls the one full
    validator used by release generation.  Its logs root is the directory that
    contains the externally generated manifest.
    """

    try:
        from validate_manifest import ManifestError, validate_manifest

        validate_manifest(
            receipt,
            repo_root.resolve(),
            (repo_root.resolve() / "release" / "manifest.schema.json"),
            receipt_path.resolve().parent,
        )
    except ImportError as exc:
        raise FounderInputError("release manifest validator is unavailable") from exc
    except (ManifestError, OSError, ValueError) as exc:
        raise FounderInputError("release manifest full validation: {}".format(exc)) from exc


def _git(repo_root: Path, *arguments: str) -> bytes:
    result = subprocess.run(
        ["git", *arguments],
        cwd=str(repo_root.resolve()),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=closed_environment(),
    )
    if result.returncode != 0:
        raise FounderInputError("Founder release Git evidence is unavailable")
    return result.stdout


def _git_tree(repo_root: Path, commit: str) -> str:
    return _git(repo_root, "rev-parse", "{}^{{tree}}".format(commit)).decode("ascii").strip()


def _verify_source_archive_boundary(
    release_input: Mapping[str, Any],
    release_manifest: Mapping[str, Any],
    *,
    repo_root: Path,
) -> None:
    source = str(release_input.get("sourceCommit"))
    archive = str(release_input.get("evidenceArchiveCommit"))
    if source == archive:
        raise FounderInputError("source commit A and evidence archive commit B must differ")
    ancestor = subprocess.run(
        ["git", "merge-base", "--is-ancestor", source, archive],
        cwd=str(repo_root.resolve()),
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        env=closed_environment(),
    )
    if ancestor.returncode != 0:
        raise FounderInputError("source commit A is not an ancestor of evidence archive commit B")
    if (
        _git_tree(repo_root, source) != release_input.get("sourceTree")
        or _git_tree(repo_root, archive) != release_input.get("evidenceArchiveTree")
    ):
        raise FounderInputError("Founder release commit/tree binding mismatch")

    raw = _git(repo_root, "diff", "--name-status", "-z", source, archive)
    fields = raw.split(b"\x00")
    index = 0
    changed = []
    while index < len(fields) and fields[index]:
        status = fields[index].decode("ascii")
        index += 1
        path_count = 2 if status.startswith(("R", "C")) else 1
        paths = []
        for _ in range(path_count):
            if index >= len(fields) or not fields[index]:
                raise FounderInputError("source/archive Git diff is malformed")
            paths.append(fields[index].decode("utf-8"))
            index += 1
        changed.extend(paths)
    if not changed:
        raise FounderInputError("evidence archive commit B contains no evidence change")
    for relative in changed:
        match = EVIDENCE_PATH_RE.fullmatch(relative)
        if match is None or match.group(1) != "4663" or match.group(2) != source:
            raise FounderInputError(
                "non-evidence source changed between commit A and archive B: {}".format(relative)
            )

    subject = _mapping(release_manifest.get("subject"), "release subject")
    evidence = release_manifest.get("evidence")
    final_commit = str(subject.get("commit"))
    if (
        release_manifest.get("manifestType") != "metf.phase0.release-verification"
        or subject.get("clean") is not True
        or subject.get("tree") != release_input.get("evidenceArchiveTree")
        or not isinstance(evidence, list)
        or not evidence
    ):
        raise FounderInputError("release manifest does not bind evidence archive commit B")
    final_ancestor = subprocess.run(
        ["git", "merge-base", "--is-ancestor", archive, final_commit],
        cwd=str(repo_root.resolve()),
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        env=closed_environment(),
    )
    if final_ancestor.returncode != 0 or _git_tree(repo_root, final_commit) != _git_tree(
        repo_root, archive
    ):
        raise FounderInputError(
            "release manifest subject must be archive B or a tree-identical descendant"
        )

    by_path = {
        str(_mapping(item, "release archived evidence").get("path")): _mapping(
            item, "release archived evidence"
        )
        for item in evidence
    }
    changed_paths = set(changed)
    changed_hashes = {}
    for relative in sorted(changed_paths):
        binding = by_path.get(relative)
        if binding is None:
            raise FounderInputError("new A-to-B evidence is absent from release manifest")
        if binding.get("testedCommit") != source or binding.get("archiveCommit") != archive:
            raise FounderInputError("new release evidence does not bind source A to archive B")
        changed_hashes[relative] = hashlib.sha256(
            _git(repo_root, "show", "{}:{}".format(archive, relative))
        ).hexdigest()

    # Historical evidence already present in A keeps its own tested/archive
    # ancestry.  The canonical manifest validator above verifies it fully; it
    # must not be rewritten to pretend it was produced by this release.
    run_evidence = release_manifest.get("runEvidence")
    if not isinstance(run_evidence, list) or not run_evidence:
        raise FounderInputError("release runtime evidence inventory is missing")
    for item in run_evidence:
        runtime = _mapping(item, "release runtime evidence")
        runtime_path = str(runtime.get("path"))
        if (
            not runtime_path
            or runtime_path.startswith("/")
            or "\\" in runtime_path
            or any(part in ("", ".", "..") for part in runtime_path.split("/"))
        ):
            raise FounderInputError("release runtime evidence path is not canonical")
        archived_path = "release/evidence/4663/{}/release-run/{}".format(
            source, runtime_path
        )
        if changed_hashes.get(archived_path) != runtime.get("sha256"):
            raise FounderInputError(
                "current release runtime evidence is not archived as an A-to-B blob"
            )


def _verify_release_tag(
    *,
    repo_root: Path,
    tag: str,
    source_commit: str,
    tag_signer: Mapping[str, Any],
    expected_tag_object: str,
    test_tag_trust_fixture: Optional[Mapping[str, Any]] = None,
) -> None:
    reference = "refs/tags/{}".format(tag)
    if _git(repo_root, "cat-file", "-t", reference).decode("ascii").strip() != "tag":
        raise FounderInputError("release tag must be annotated")
    target = _git(repo_root, "rev-parse", "{}^{{commit}}".format(reference)).decode("ascii").strip()
    if target != source_commit:
        raise FounderInputError("release tag does not point to source commit A")
    tag_object = _git(repo_root, "rev-parse", reference).decode("ascii").strip()
    if tag_object != expected_tag_object:
        raise FounderInputError("release tag object does not match the Founder manifest")

    if test_tag_trust_fixture is not None:
        if repo_root.resolve() == ROOT.resolve():
            raise FounderInputError("test tag trust fixtures are forbidden for the production repository")
        fixture = _mapping(test_tag_trust_fixture, "test tag trust fixture")
        tag_bytes = _git(repo_root, "cat-file", "tag", tag_object)
        if set(fixture) != {
            "fixtureType",
            "schemaVersion",
            "tag",
            "targetCommit",
            "tagObject",
            "tagObjectSha256",
            "tagSigner",
            "remoteRef",
            "remoteRefCommit",
            "remoteTagObject",
        } or fixture != {
            "fixtureType": "metf.test-only.annotated-tag-trust",
            "schemaVersion": 1,
            "tag": tag,
            "targetCommit": source_commit,
            "tagObject": tag_object,
            "tagObjectSha256": hashlib.sha256(tag_bytes).hexdigest(),
            "tagSigner": dict(tag_signer),
            "remoteRef": "refs/heads/main",
            "remoteRefCommit": fixture.get("remoteRefCommit"),
            "remoteTagObject": tag_object,
        }:
            raise FounderInputError("test tag trust fixture is invalid")
        return

    if set(tag_signer) != {"format", "principal", "fingerprint", "publicKey"}:
        raise FounderInputError("release tag signer policy is not closed")
    if tag_signer.get("format") != "ssh":
        raise FounderInputError("release tag signer must use SSH signing")
    principal = str(tag_signer.get("principal"))
    public_key = str(tag_signer.get("publicKey"))
    key_parts = public_key.split()
    if len(key_parts) < 2:
        raise FounderInputError("release tag SSH public key is malformed")
    try:
        key_blob = base64.b64decode(key_parts[1], validate=True)
    except (ValueError, binascii.Error) as exc:
        raise FounderInputError("release tag SSH public key is malformed") from exc
    computed_fingerprint = "SHA256:" + base64.b64encode(
        hashlib.sha256(key_blob).digest()
    ).decode("ascii").rstrip("=")
    if computed_fingerprint != tag_signer.get("fingerprint"):
        raise FounderInputError("release tag signer fingerprint mismatch")
    with tempfile.TemporaryDirectory(prefix="metf-tag-trust-") as temporary:
        temporary_root = Path(temporary)
        key_file = temporary_root / "release-key.pub"
        allowed_signers = temporary_root / "allowed_signers"
        key_file.write_text(public_key + "\n", encoding="utf-8")
        allowed_signers.write_text("{} {}\n".format(principal, public_key), encoding="utf-8")
        verified = subprocess.run(
            [
                "git",
                "-c",
                "gpg.format=ssh",
                "-c",
                "gpg.ssh.allowedSignersFile={}".format(allowed_signers),
                "verify-tag",
                "--raw",
                tag,
            ],
            cwd=str(repo_root.resolve()),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=closed_environment(),
        )
        if verified.returncode != 0:
            raise FounderInputError("release tag is not signed by the allowlisted SSH principal")


def _verify_remote_release(
    release_input: Mapping[str, Any],
    release_manifest: Mapping[str, Any],
    *,
    repo_root: Path,
    test_tag_trust_fixture: Optional[Mapping[str, Any]] = None,
) -> None:
    """Fetch the public refs into an isolated bare repo and bind their objects."""

    remote_ref = str(release_input.get("remoteRef"))
    remote_commit = str(release_input.get("remoteRefCommit"))
    tag = str(release_input.get("tag"))
    tag_object = str(release_input.get("remoteTagObject"))
    source = str(release_input.get("sourceCommit"))
    subject = _mapping(release_manifest.get("subject"), "release subject")
    if remote_ref != "refs/heads/main" or remote_commit != subject.get("commit"):
        raise FounderInputError("remote main ref does not bind the final release subject")
    if test_tag_trust_fixture is not None:
        fixture = _mapping(test_tag_trust_fixture, "test tag trust fixture")
        if (
            fixture.get("remoteRef") != remote_ref
            or fixture.get("remoteRefCommit") != remote_commit
            or fixture.get("remoteTagObject") != tag_object
        ):
            raise FounderInputError("test remote-ref trust fixture is invalid")
        return

    with tempfile.TemporaryDirectory(prefix="metf-remote-fetch-") as temporary:
        bare = Path(temporary) / "remote-check.git"
        initialized = subprocess.run(
            ["git", "init", "--bare", "--quiet", str(bare)],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=closed_environment(),
        )
        if initialized.returncode != 0:
            raise FounderInputError("cannot initialize isolated remote verification repository")
        fetched = subprocess.run(
            [
                "git",
                "-C",
                str(bare),
                "fetch",
                "--quiet",
                "--no-tags",
                CANONICAL_REPOSITORY,
                "+{}:refs/heads/main".format(remote_ref),
                "+refs/tags/{}:refs/tags/{}".format(tag, tag),
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=closed_environment(),
        )
        if fetched.returncode != 0:
            raise FounderInputError("canonical public remote refs could not be fetched")

        def fetched_oid(reference_value: str) -> str:
            result = subprocess.run(
                ["git", "-C", str(bare), "rev-parse", reference_value],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                env=closed_environment(),
            )
            if result.returncode != 0:
                raise FounderInputError("fetched remote ref is unavailable")
            return result.stdout.strip()

        if (
            fetched_oid("refs/heads/main") != remote_commit
            or fetched_oid("refs/tags/{}".format(tag)) != tag_object
            or fetched_oid("refs/tags/{}^{{commit}}".format(tag)) != source
        ):
            raise FounderInputError("fetched public refs differ from the Founder release binding")


def _validate_deployment_receipt(
    receipt: Mapping[str, Any], *, require_dry_run: bool = True
) -> None:
    try:
        validate_json_schema(receipt, DEPLOYMENT_SCHEMA)
    except JsonSchemaError as exc:
        raise FounderInputError("deployment receipt schema: {}".format(exc)) from exc
    try:
        script_path = str(ROOT / "contracts" / "script")
        if script_path not in sys.path:
            sys.path.insert(0, script_path)
        from deployment_receipt import ReceiptError, validate_receipt

        validate_receipt(receipt)
    except (ImportError, OSError) as exc:
        raise FounderInputError("deployment receipt validator is unavailable") from exc
    except (ReceiptError, ValueError) as exc:
        raise FounderInputError("deployment receipt semantics: {}".format(exc)) from exc
    if (
        receipt.get("receiptType") != "metf.phase0.deployment"
        or receipt.get("schemaVersion") != 1
        or receipt.get("chainId") != 4663
    ):
        raise FounderInputError("deployment receipt is not a Mainnet phase-zero receipt")
    if require_dry_run and receipt.get("deploymentStatus") != "dry-run":
        raise FounderInputError("Founder deployment intent must be the Mainnet dry-run receipt")


def _bind_roles_to_deployment(
    roles: Mapping[str, Any], deployment_receipt: Mapping[str, Any]
) -> None:
    intent = _mapping(deployment_receipt.get("deploymentIntent"), "deployment intent")
    deployed_roles = _mapping(deployment_receipt.get("roles"), "deployment roles")
    if not _same_address(intent.get("signer"), roles.get("deployer")):
        raise FounderInputError("Founder role deployer does not match deployment receipt")
    for role in DEPLOYMENT_ROLE_NAMES:
        if not _same_address(deployed_roles.get(role), roles.get(role)):
            raise FounderInputError("Founder role {} does not match deployment receipt".format(role))


def validate_founder_input(
    manifest: Mapping[str, Any],
    *,
    schema_path: Path = DEFAULT_SCHEMA,
    deployment_receipt_path: Path,
    release_manifest_path: Path,
    repo_root: Path = ROOT,
    test_tag_trust_fixture: Optional[Mapping[str, Any]] = None,
    now: Optional[int] = None,
) -> None:
    """Reject any durable acceptance not bound to one immutable release intent."""

    try:
        validate_json_schema(manifest, schema_path)
    except JsonSchemaError as exc:
        raise FounderInputError(str(exc)) from exc
    _reject_sentinels(manifest)

    roles = _mapping(manifest.get("roles"), "roles")
    if set(roles) != set(ROLE_NAMES):
        raise FounderInputError("Founder roles must contain exactly the canonical seven roles")
    if _same_address(roles.get("guardian"), roles.get("feeRecipient")):
        raise FounderInputError("guardian and feeRecipient must be different addresses")
    keeper = roles.get("keeper")
    if any(name != "keeper" and _same_address(keeper, address) for name, address in roles.items()):
        raise FounderInputError("keeper must be a separate hot-key address")

    beneficiary = _mapping(manifest.get("feeBeneficiary"), "feeBeneficiary")
    if not _same_address(beneficiary.get("feeRecipient"), roles.get("feeRecipient")):
        raise FounderInputError("FeeBeneficiary must bind the immutable feeRecipient")
    risk = _mapping(manifest.get("riskAcceptance"), "riskAcceptance")
    if not _same_address(risk.get("signer"), roles.get("founder")):
        raise FounderInputError("risk signer must be the configured Founder address")
    current = int(time.time()) if now is None else int(now)
    if _utc(risk.get("signedAt"), "riskAcceptance.signedAt") > current:
        raise FounderInputError("risk acceptance is future-dated")

    distribution = _mapping(manifest.get("distribution"), "distribution")
    if set(distribution.get("targetRegions", [])) & set(distribution.get("excludedRegions", [])):
        raise FounderInputError("target and excluded distribution regions overlap")

    release_sha = _file_sha256(release_manifest_path, "release manifest")
    deployment_sha = _file_sha256(deployment_receipt_path, "deployment intent receipt")
    release_manifest = _mapping(
        load_json(release_manifest_path, "release manifest"), "release manifest"
    )
    deployment_receipt = _mapping(
        load_json(deployment_receipt_path, "deployment intent receipt"),
        "deployment intent receipt",
    )
    release_input = _mapping(manifest.get("release"), "release")
    deployment_input = _mapping(manifest.get("deployment"), "deployment")
    if release_input.get("releaseManifestSha256") != release_sha:
        raise FounderInputError("Founder manifest release receipt hash mismatch")
    if deployment_input.get("intentReceiptSha256") != deployment_sha:
        raise FounderInputError("Founder manifest deployment receipt hash mismatch")

    _validate_release_manifest_evidence(
        release_manifest,
        receipt_path=release_manifest_path,
        repo_root=repo_root,
    )
    _validate_deployment_receipt(deployment_receipt)
    _verify_source_archive_boundary(
        release_input,
        release_manifest,
        repo_root=repo_root,
    )
    _verify_release_tag(
        repo_root=repo_root,
        tag=str(release_input.get("tag")),
        source_commit=str(release_input.get("sourceCommit")),
        tag_signer=_mapping(release_input.get("tagSigner"), "release tag signer"),
        expected_tag_object=str(release_input.get("remoteTagObject")),
        test_tag_trust_fixture=test_tag_trust_fixture,
    )

    if release_input.get("repository") != CANONICAL_REPOSITORY:
        raise FounderInputError("Founder release repository is not canonical")
    remote = _git(repo_root, "config", "--local", "--get", "remote.origin.url").decode(
        "utf-8"
    ).strip()
    normalized_remote = remote[:-4] if remote.endswith(".git") else remote
    if normalized_remote != CANONICAL_REPOSITORY:
        raise FounderInputError("Git origin is not the canonical public repository")
    _verify_remote_release(
        release_input,
        release_manifest,
        repo_root=repo_root,
        test_tag_trust_fixture=test_tag_trust_fixture,
    )

    source_commit = release_input.get("sourceCommit")
    if (
        deployment_receipt.get("gitCommit") != source_commit
        or _mapping(deployment_receipt.get("sourceManifest"), "deployment source").get("gitCommit")
        != source_commit
    ):
        raise FounderInputError("deployment receipt does not bind source commit A")
    _bind_roles_to_deployment(roles, deployment_receipt)
    _verify_founder_signature(manifest, roles)


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--schema", type=Path, default=DEFAULT_SCHEMA)
    parser.add_argument("--deployment-receipt", type=Path, required=True)
    parser.add_argument("--release-manifest", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        manifest = load_json(args.manifest, "Founder input manifest")
        validate_founder_input(
            _mapping(manifest, "Founder input manifest"),
            schema_path=args.schema,
            deployment_receipt_path=args.deployment_receipt,
            release_manifest_path=args.release_manifest,
        )
    except (FounderInputError, JsonSchemaError, OSError, ValueError) as exc:
        print("Founder input validation failed: {}".format(exc), file=sys.stderr)
        return 1
    print(json.dumps({"status": "PASS", "manifest": str(args.manifest)}, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
