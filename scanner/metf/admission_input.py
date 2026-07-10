"""Strict deployment-bound admission input loading.

Task-11 route candidates are intentionally not admission inputs.  A launch scan
requires a content-addressed Task-10 deployment receipt and cross-checks its
complete contract graph against the content-addressed route candidate.
"""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
import re
import subprocess
from typing import Any, Dict, Mapping, Optional, Sequence, Tuple
from urllib.parse import urlparse


BASKET_4663: Tuple[Tuple[str, str], ...] = (
    ("CASHCAT", "0x020bfc650a365f8bb26819deaabf3e21291018b4"),
    ("DIH", "0x17bb0c898254406b1ea2e8e99b0c263e26c9e4a4"),
    ("ARROW", "0xf2915d1e3c1b0c769d0c756ec43f1c1f6c99cd03"),
    ("MARIAN", "0x01637b14b7378b99de75a64d50656d98488d9a4d"),
    ("4663", "0xd4052415613b34af236024b895574c467f65b6dd"),
)
CANONICAL_USD_REFERENCE_POOL_ADDRESS_4663 = (
    "0x69bfaf19c9f377bb306a89aed9f6b07e2c1a8d9a"
)
CANONICAL_USD_REFERENCE_POOL_CODEHASH_4663 = (
    "0x74a16c3b1b4ac8903c54a9edad666d4c87512cb78ed0723538acd84d1b56c5b5"
)
CANONICAL_USD_REFERENCE_STABLE_ADDRESS_4663 = (
    "0x5fc5360d0400a0fd4f2af552add042d716f1d168"
)
CANONICAL_USD_REFERENCE_STABLE_CODEHASH_4663 = (
    "0x864cc9ad53b338b82da1f7cab85ab0b3d5c8861acb422b6fec63cf36234f36a6"
)
CANONICAL_USD_REFERENCE_STABLE_IMPLEMENTATION_ADDRESS_4663 = (
    "0x68184c449e1a8f34fa18d289737129fd27b66f8f"
)
CANONICAL_USD_REFERENCE_STABLE_IMPLEMENTATION_CODEHASH_4663 = (
    "0x3a551ac5c744af57e68a1d1431ac403c0f516ffd7d224a75746aee11fc4f3baf"
)
CANONICAL_USD_REFERENCE_WETH_ADDRESS_4663 = (
    "0x0bd7d308f8e1639fab988df18a8011f41eacad73"
)
CANONICAL_USD_REFERENCE_WETH_CODEHASH_4663 = (
    "0x5706be52f64875fee65a2cec0d80e47a23d8793cbe85d214b48445e2d05f5353"
)
CANONICAL_USD_REFERENCE_FACTORY_ADDRESS_4663 = (
    "0x1f7d7550b1b028f7571e69a784071f0205fd2efa"
)
CANONICAL_USD_REFERENCE_FACTORY_CODEHASH_4663 = (
    "0xec72b1abd1f2faee020cfea9c646bd8994f9fb389054f6e574f103a895091739"
)
CANONICAL_USD_REFERENCE_FEE_4663 = 500
CANONICAL_USD_REFERENCE_STABLE_DECIMALS_4663 = 6
MINIMUM_USD_REFERENCE_STABLE_RESERVE_RAW_4663 = 1_000_000_000_000
MINIMUM_USD_REFERENCE_ACTIVE_LIQUIDITY_4663 = 1_000_000_000_000_000_000
PROJECT_CONTRACT_KEYS = (
    "metf",
    "basketVault",
    "zapRouter",
    "feeCollector",
    "feeHook",
    "genesisEscrow",
    "liquiditySeedEscrow",
    "liquidityLock",
)
LIBRARY_KEYS = (
    "genesisSystemValidation",
    "genesisVerification",
    "liquiditySeedValidation",
)
INFRASTRUCTURE_KEYS = (
    "poolManager",
    "positionManager",
    "universalRouter",
    "quoter",
    "permit2",
)
POLICY_KEYS = (
    "maximumRoundtripLossBps",
    "maxHolderShareBps",
    "minimumLockedUsdMicros",
    "minimumTwalUsdMicros",
    "minimumTwalObservationSeconds",
    "maximumTwalSampleGapSeconds",
    "minimumAgeSeconds",
    "minimumContinuityDays",
    "minimumUsdReferenceStableReserveRaw",
    "minimumUsdReferenceActiveLiquidity",
    "trustedLockerCodehashes",
)
ADDRESS_RE = re.compile(r"^0x[0-9a-fA-F]{40}$")
HASH_RE = re.compile(r"^0x[0-9a-fA-F]{64}$")
SHA_RE = re.compile(r"^[0-9a-fA-F]{64}$")
COMMIT_RE = re.compile(r"^[0-9a-f]{40}$")
OBJECT_ID_RE = re.compile(r"^[0-9a-f]{40,64}$")
ZERO_ADDRESS = "0x" + "00" * 20
ZERO_HASH = "0x" + "00" * 32


class InputValidationError(ValueError):
    pass


@dataclass(frozen=True)
class GitSourceFacts:
    contracts_tree: str
    dependencies_lock_sha256: str
    foundry_toml_sha256: str


@dataclass(frozen=True)
class DeploymentSourceManifest:
    git_commit: str
    contracts_tree: str
    dependencies_lock_sha256: str
    foundry_toml_sha256: str


@dataclass(frozen=True)
class GitProvenance:
    commit: str
    clean: bool
    tracked_file_sha256: Mapping[str, str]
    available_ancestor_commits: Tuple[str, ...]
    source_facts: Mapping[str, GitSourceFacts]


@dataclass(frozen=True)
class ArtifactReference:
    file: str
    sha256: str
    git_commit: str = ""


@dataclass(frozen=True)
class ContractBinding:
    address: str
    codehash: str


@dataclass(frozen=True)
class VenueInfrastructureBinding:
    router: ContractBinding
    factory: ContractBinding


@dataclass(frozen=True)
class UsdPriceSourceBinding:
    pool: ContractBinding
    stable_token: ContractBinding
    stable_implementation: ContractBinding
    weth: ContractBinding
    factory: ContractBinding
    fee: int


@dataclass(frozen=True)
class V3PositionHint:
    token_index: int
    custodian: str
    position_id: int


@dataclass(frozen=True)
class CollectorInfrastructure:
    v3_position_manager: ContractBinding
    usd_price_source: UsdPriceSourceBinding
    lp_custodians: Tuple[ContractBinding, ...]
    v3_positions: Tuple[V3PositionHint, ...]


@dataclass(frozen=True)
class TokenBinding:
    index: int
    symbol: str
    address: str
    decimals: int
    token_codehash: str
    venue: str
    pool: str
    pool_codehash: str
    router: str
    router_codehash: str
    factory: str
    factory_codehash: str
    fee: int


@dataclass(frozen=True)
class AdmissionPolicy:
    maximum_roundtrip_loss_bps: int
    max_holder_share_bps: int
    minimum_locked_usd_micros: int
    minimum_twal_usd_micros: int
    minimum_twal_observation_seconds: int
    maximum_twal_sample_gap_seconds: int
    minimum_age_seconds: int
    minimum_continuity_days: int
    minimum_usd_reference_stable_reserve_raw: int
    minimum_usd_reference_active_liquidity: int
    trusted_locker_codehashes: Tuple[str, ...]


@dataclass(frozen=True)
class AdmissionInput:
    path: Path
    input_sha256: str
    chain_id: int
    rpc_url: str
    deployment_receipt: ArtifactReference
    route_candidate_manifest: ArtifactReference
    route_hash: str
    seed_config_hash: str
    required_founder_notional: int
    deployment_factory: ContractBinding
    project_contracts: Mapping[str, ContractBinding]
    libraries: Mapping[str, ContractBinding]
    infrastructure: Mapping[str, ContractBinding]
    weth: ContractBinding
    venue_infrastructure: Mapping[str, VenueInfrastructureBinding]
    collector_infrastructure: CollectorInfrastructure
    tokens: Tuple[TokenBinding, ...]
    policy: AdmissionPolicy
    deployment_source_manifest: DeploymentSourceManifest
    deployment_git_commit: str
    evidence_git_commit: str


def _strict_json(raw: bytes, label: str) -> Any:
    def reject_constant(value: str) -> None:
        raise InputValidationError("{} contains non-finite {}".format(label, value))

    def reject_duplicate_keys(pairs: Sequence[Tuple[str, Any]]) -> Dict[str, Any]:
        value: Dict[str, Any] = {}
        for key, item in pairs:
            if key in value:
                raise InputValidationError(
                    "{} contains duplicate key {}".format(label, key)
                )
            value[key] = item
        return value

    try:
        return json.loads(
            raw,
            parse_constant=reject_constant,
            object_pairs_hook=reject_duplicate_keys,
        )
    except (UnicodeDecodeError, ValueError) as exc:
        if isinstance(exc, InputValidationError):
            raise
        raise InputValidationError("{} is not valid JSON".format(label)) from exc


def _object(value: Any, label: str) -> Dict[str, Any]:
    if not isinstance(value, dict):
        raise InputValidationError("{} must be an object".format(label))
    return value


def _exact_keys(value: Mapping[str, Any], expected: Sequence[str], label: str) -> None:
    if set(value) != set(expected):
        raise InputValidationError(
            "{} must contain exact fields: {}".format(label, ", ".join(expected))
        )


def _address(value: Any, label: str, allow_zero: bool = False) -> str:
    if not isinstance(value, str) or ADDRESS_RE.fullmatch(value) is None:
        raise InputValidationError("{} must be a 20-byte address".format(label))
    normalized = value.lower()
    if not allow_zero and normalized == ZERO_ADDRESS:
        raise InputValidationError("{} must be non-zero".format(label))
    return normalized


def _hash(value: Any, label: str, nonzero: bool = True) -> str:
    if not isinstance(value, str) or HASH_RE.fullmatch(value) is None:
        raise InputValidationError("{} must be a 32-byte hash".format(label))
    normalized = value.lower()
    if nonzero and normalized == ZERO_HASH:
        raise InputValidationError("{} must be a non-zero codehash".format(label))
    return normalized


def _integer(value: Any, label: str, minimum: int = 0, maximum: Optional[int] = None) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
        raise InputValidationError("{} must be an integer >= {}".format(label, minimum))
    if maximum is not None and value > maximum:
        raise InputValidationError("{} exceeds {}".format(label, maximum))
    return value


def _sha256(value: Any, label: str) -> str:
    if not isinstance(value, str) or SHA_RE.fullmatch(value) is None:
        raise InputValidationError("{} must be SHA-256 hex".format(label))
    return value.lower()


def _relative_artifact(repo_root: Path, value: Mapping[str, Any], label: str) -> Tuple[ArtifactReference, Path]:
    file_name = value.get("file")
    digest = _sha256(value.get("sha256"), "{}.sha256".format(label))
    if not isinstance(file_name, str) or not file_name:
        raise InputValidationError("{}.file is required".format(label))
    relative = Path(file_name)
    if relative.is_absolute() or ".." in relative.parts:
        raise InputValidationError("{}.file must stay inside the repository".format(label))
    candidate = (repo_root / relative).resolve()
    try:
        candidate.relative_to(repo_root.resolve())
    except ValueError as exc:
        raise InputValidationError("{}.file escapes the repository".format(label)) from exc
    if not candidate.is_file():
        human = label.replace("Receipt", " receipt").replace("Manifest", " manifest").lower()
        raise InputValidationError("{} file is missing".format(human))
    raw = candidate.read_bytes()
    if hashlib.sha256(raw).hexdigest() != digest:
        raise InputValidationError("{} content hash mismatch".format(label))
    commit = str(value.get("gitCommit") or "")
    return ArtifactReference(relative.as_posix(), digest, commit), candidate


def _run_git(repo_root: Path, args: Sequence[str]) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", "-C", str(repo_root), *args],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=False,
    )


def _git_blob_sha256(repo_root: Path, revision_path: str) -> Optional[str]:
    blob = _run_git(repo_root, ["show", revision_path])
    if blob.returncode != 0:
        return None
    return hashlib.sha256(blob.stdout).hexdigest()


def _production_provenance(
    repo_root: Path, paths: Sequence[Path], deployment_commit: str
) -> GitProvenance:
    head = _run_git(repo_root, ["rev-parse", "HEAD"])
    if head.returncode != 0:
        raise InputValidationError("cannot resolve Git commit")
    commit = head.stdout.decode().strip()
    status = _run_git(repo_root, ["status", "--porcelain=v1", "--untracked-files=all"])
    if status.returncode != 0:
        raise InputValidationError("cannot verify clean Git state")
    tracked: Dict[str, str] = {}
    for path in paths:
        relative = path.resolve().relative_to(repo_root.resolve()).as_posix()
        check = _run_git(repo_root, ["ls-files", "--error-unmatch", "--", relative])
        if check.returncode != 0:
            continue
        blob = _run_git(repo_root, ["show", "{}:{}".format(commit, relative)])
        if blob.returncode == 0:
            tracked[relative] = hashlib.sha256(blob.stdout).hexdigest()
    available_ancestors = []
    source_facts: Dict[str, GitSourceFacts] = {}
    commit_exists = _run_git(repo_root, ["cat-file", "-e", "{}^{{commit}}".format(deployment_commit)])
    is_ancestor = _run_git(repo_root, ["merge-base", "--is-ancestor", deployment_commit, commit])
    if commit_exists.returncode == 0 and is_ancestor.returncode == 0:
        available_ancestors.append(deployment_commit)
        tree = _run_git(repo_root, ["rev-parse", "{}:contracts".format(deployment_commit)])
        dependencies_hash = _git_blob_sha256(
            repo_root, "{}:dependencies.lock.json".format(deployment_commit)
        )
        foundry_hash = _git_blob_sha256(
            repo_root, "{}:contracts/foundry.toml".format(deployment_commit)
        )
        if tree.returncode == 0 and dependencies_hash and foundry_hash:
            source_facts[deployment_commit] = GitSourceFacts(
                tree.stdout.decode().strip(), dependencies_hash, foundry_hash
            )
    return GitProvenance(
        commit,
        status.stdout == b"",
        tracked,
        tuple(available_ancestors),
        source_facts,
    )


def _verify_provenance(
    provenance: GitProvenance,
    repo_root: Path,
    paths: Sequence[Path],
    deployment_commit: str,
    source_manifest: DeploymentSourceManifest,
) -> None:
    if provenance.clean is not True:
        raise InputValidationError("launch admission requires a clean Git worktree")
    if not COMMIT_RE.fullmatch(provenance.commit):
        raise InputValidationError("Git provenance commit is malformed")
    if deployment_commit not in provenance.available_ancestor_commits:
        raise InputValidationError(
            "deployment gitCommit must be available and an ancestor of the scanner/evidence commit"
        )
    facts = provenance.source_facts.get(deployment_commit)
    if facts is None or (
        facts.contracts_tree != source_manifest.contracts_tree
        or facts.dependencies_lock_sha256 != source_manifest.dependencies_lock_sha256
        or facts.foundry_toml_sha256 != source_manifest.foundry_toml_sha256
    ):
        raise InputValidationError("deployment sourceManifest does not match Git commit A")
    for path in paths:
        relative = path.resolve().relative_to(repo_root.resolve()).as_posix()
        expected_hash = provenance.tracked_file_sha256.get(relative)
        actual_hash = hashlib.sha256(path.read_bytes()).hexdigest()
        if expected_hash is None:
            raise InputValidationError(
                "{} must be tracked at scanner/evidence commit B".format(relative)
            )
        if expected_hash.lower() != actual_hash:
            raise InputValidationError("{} differs from the tracked Git blob".format(relative))


def _parse_source_manifest(
    payload: Any, deployment_commit: str
) -> DeploymentSourceManifest:
    value = _object(payload, "sourceManifest")
    _exact_keys(
        value,
        (
            "gitCommit",
            "contractsTree",
            "dependenciesLockSha256",
            "foundryTomlSha256",
        ),
        "sourceManifest",
    )
    if value.get("gitCommit") != deployment_commit:
        raise InputValidationError("sourceManifest.gitCommit must equal deployment gitCommit")
    contracts_tree = value.get("contractsTree")
    if not isinstance(contracts_tree, str) or OBJECT_ID_RE.fullmatch(contracts_tree) is None:
        raise InputValidationError("sourceManifest.contractsTree must be a Git object id")
    return DeploymentSourceManifest(
        git_commit=deployment_commit,
        contracts_tree=contracts_tree,
        dependencies_lock_sha256=_sha256(
            value.get("dependenciesLockSha256"), "sourceManifest.dependenciesLockSha256"
        ),
        foundry_toml_sha256=_sha256(
            value.get("foundryTomlSha256"), "sourceManifest.foundryTomlSha256"
        ),
    )


def _parse_contract_set(
    payload: Any,
    expected_keys: Sequence[str],
    label: str,
    *,
    receipt_metadata: bool = False,
) -> Dict[str, ContractBinding]:
    values = _object(payload, label)
    _exact_keys(values, expected_keys, label)
    result: Dict[str, ContractBinding] = {}
    seen = set()
    for key in expected_keys:
        item = _object(values[key], "{}.{}".format(label, key))
        expected_item_fields = (
            ("address", "codehash", "deploymentTx", "sourceVerificationUrl")
            if receipt_metadata
            else ("address", "codehash")
        )
        _exact_keys(item, expected_item_fields, "{}.{}".format(label, key))
        contract_address = _address(item.get("address"), "{}.{}.address".format(label, key))
        codehash = _hash(item.get("codehash"), "{}.{}.codehash".format(label, key))
        if receipt_metadata:
            _hash(item.get("deploymentTx"), "{}.{}.deploymentTx".format(label, key))
            source_url = item.get("sourceVerificationUrl")
            if not isinstance(source_url, str) or urlparse(source_url).scheme != "https":
                raise InputValidationError(
                    "{}.{}.sourceVerificationUrl must be HTTPS".format(label, key)
                )
        if contract_address in seen:
            raise InputValidationError("{} addresses must be unique".format(label))
        seen.add(contract_address)
        result[key] = ContractBinding(contract_address, codehash)
    return result


def _parse_contract_binding(payload: Any, label: str) -> ContractBinding:
    value = _object(payload, label)
    return ContractBinding(
        _address(value.get("address"), "{}.address".format(label)),
        _hash(value.get("codehash"), "{}.codehash".format(label)),
    )


def _parse_exact_contract_binding(payload: Any, label: str) -> ContractBinding:
    value = _object(payload, label)
    _exact_keys(value, ("address", "codehash"), label)
    return _parse_contract_binding(value, label)


def _require_globally_unique_addresses(
    bindings: Sequence[Tuple[str, ContractBinding]], label: str
) -> None:
    owners: Dict[str, str] = {}
    for name, binding in bindings:
        previous = owners.get(binding.address)
        if previous is not None:
            raise InputValidationError(
                "{} must be globally unique ({} collides with {})".format(
                    label, name, previous
                )
            )
        owners[binding.address] = name


def _parse_candidate_infrastructure(
    payload: Any,
    deployment_infrastructure: Mapping[str, ContractBinding],
    deployment_system_addresses: Sequence[str],
) -> Tuple[ContractBinding, Dict[str, VenueInfrastructureBinding]]:
    values = _object(payload, "route candidate infrastructure")
    _exact_keys(values, ("weth", "v2", "v3", "v4"), "route candidate infrastructure")

    weth_value = _object(values["weth"], "route candidate infrastructure.weth")
    _exact_keys(
        weth_value,
        ("address", "codehash"),
        "route candidate infrastructure.weth",
    )
    weth = ContractBinding(
        _address(weth_value.get("address"), "route candidate infrastructure.weth.address"),
        _hash(weth_value.get("codehash"), "route candidate infrastructure.weth.codehash"),
    )

    venues: Dict[str, VenueInfrastructureBinding] = {}
    for venue in ("v2", "v3"):
        venue_value = _object(
            values[venue], "route candidate infrastructure.{}".format(venue)
        )
        _exact_keys(
            venue_value,
            ("router", "routerCodehash", "factory", "factoryCodehash"),
            "route candidate infrastructure.{}".format(venue),
        )
        venues[venue] = VenueInfrastructureBinding(
            router=ContractBinding(
                _address(
                    venue_value.get("router"),
                    "route candidate infrastructure.{}.router".format(venue),
                ),
                _hash(
                    venue_value.get("routerCodehash"),
                    "route candidate infrastructure.{}.routerCodehash".format(venue),
                ),
            ),
            factory=ContractBinding(
                _address(
                    venue_value.get("factory"),
                    "route candidate infrastructure.{}.factory".format(venue),
                ),
                _hash(
                    venue_value.get("factoryCodehash"),
                    "route candidate infrastructure.{}.factoryCodehash".format(venue),
                ),
            ),
        )

    v4 = _object(values["v4"], "route candidate infrastructure.v4")
    for key, binding in deployment_infrastructure.items():
        candidate_address = _address(
            v4.get(key), "route candidate infrastructure.v4.{}".format(key)
        )
        candidate_codehash = _hash(
            v4.get("{}Codehash".format(key)),
            "route candidate infrastructure.v4.{}Codehash".format(key),
        )
        if candidate_address != binding.address or candidate_codehash != binding.codehash:
            raise InputValidationError(
                "route candidate infrastructure.v4 does not match deployment infrastructure"
            )

    route_nodes = [
        ("weth", weth),
        ("v2.router", venues["v2"].router),
        ("v2.factory", venues["v2"].factory),
        ("v3.router", venues["v3"].router),
        ("v3.factory", venues["v3"].factory),
    ]
    _require_globally_unique_addresses(
        route_nodes, "route candidate infrastructure addresses"
    )
    if set(deployment_system_addresses) & {binding.address for _, binding in route_nodes}:
        raise InputValidationError(
            "route candidate infrastructure must not collide with deployment system nodes"
        )
    return weth, venues


def _parse_policy(payload: Any) -> AdmissionPolicy:
    value = _object(payload, "policy")
    _exact_keys(value, POLICY_KEYS, "policy")
    trusted = value["trustedLockerCodehashes"]
    if not isinstance(trusted, list):
        raise InputValidationError("policy.trustedLockerCodehashes must be an array")
    trusted_hashes = tuple(_hash(item, "trusted locker codehash") for item in trusted)
    policy = AdmissionPolicy(
        maximum_roundtrip_loss_bps=_integer(value["maximumRoundtripLossBps"], "maximumRoundtripLossBps", 0, 9_999),
        max_holder_share_bps=_integer(value["maxHolderShareBps"], "maxHolderShareBps", 1, 10_000),
        minimum_locked_usd_micros=_integer(value["minimumLockedUsdMicros"], "minimumLockedUsdMicros", 1),
        minimum_twal_usd_micros=_integer(value["minimumTwalUsdMicros"], "minimumTwalUsdMicros", 1),
        minimum_twal_observation_seconds=_integer(value["minimumTwalObservationSeconds"], "minimumTwalObservationSeconds", 1),
        maximum_twal_sample_gap_seconds=_integer(value["maximumTwalSampleGapSeconds"], "maximumTwalSampleGapSeconds", 1),
        minimum_age_seconds=_integer(value["minimumAgeSeconds"], "minimumAgeSeconds", 1),
        minimum_continuity_days=_integer(value["minimumContinuityDays"], "minimumContinuityDays", 1),
        minimum_usd_reference_stable_reserve_raw=_integer(
            value["minimumUsdReferenceStableReserveRaw"],
            "minimumUsdReferenceStableReserveRaw",
            1,
        ),
        minimum_usd_reference_active_liquidity=_integer(
            value["minimumUsdReferenceActiveLiquidity"],
            "minimumUsdReferenceActiveLiquidity",
            1,
        ),
        trusted_locker_codehashes=trusted_hashes,
    )
    if (
        policy.minimum_usd_reference_stable_reserve_raw
        != MINIMUM_USD_REFERENCE_STABLE_RESERVE_RAW_4663
        or policy.minimum_usd_reference_active_liquidity
        != MINIMUM_USD_REFERENCE_ACTIVE_LIQUIDITY_4663
    ):
        raise InputValidationError(
            "policy canonical USD reference depth must use the pinned thresholds"
        )
    return policy


def load_admission_input(
    path: Path,
    *,
    repo_root: Path,
    expected_chain_id: int,
    provenance: Optional[GitProvenance] = None,
) -> AdmissionInput:
    path = path.resolve()
    repo_root = repo_root.resolve()
    try:
        path.relative_to(repo_root)
    except ValueError as exc:
        raise InputValidationError("admission input must be inside the repository") from exc
    if not path.is_file():
        raise InputValidationError("admission input file is missing")
    raw_input = path.read_bytes()
    payload = _object(_strict_json(raw_input, "admission input"), "admission input")
    if payload.get("manifestType") != "metf.phase0.deployment-bound-admission-input":
        raise InputValidationError("a deployment-bound admission input is required")
    _exact_keys(
        payload,
        (
            "schemaVersion",
            "manifestType",
            "chainId",
            "rpcUrl",
            "deploymentReceipt",
            "routeCandidateManifest",
            "collectorInfrastructure",
            "policy",
        ),
        "admission input",
    )
    if payload.get("schemaVersion") != 1:
        raise InputValidationError("unsupported admission input schema")
    chain_id = _integer(payload.get("chainId"), "chainId", 1)
    if chain_id != expected_chain_id:
        raise InputValidationError("admission input chainId mismatch")
    rpc_url = payload.get("rpcUrl")
    if not isinstance(rpc_url, str) or urlparse(rpc_url).scheme != "https":
        raise InputValidationError("rpcUrl must be HTTPS")

    collector_value = _object(
        payload.get("collectorInfrastructure"), "collectorInfrastructure"
    )
    _exact_keys(
        collector_value,
        ("v3PositionManager", "usdPriceSource", "lpCustodians", "v3Positions"),
        "collectorInfrastructure",
    )
    v3_position_manager = _parse_exact_contract_binding(
        collector_value.get("v3PositionManager"),
        "collectorInfrastructure.v3PositionManager",
    )
    price_value = _object(
        collector_value.get("usdPriceSource"),
        "collectorInfrastructure.usdPriceSource",
    )
    _exact_keys(
        price_value,
        (
            "pool",
            "stableToken",
            "stableImplementation",
            "weth",
            "factory",
            "fee",
        ),
        "collectorInfrastructure.usdPriceSource",
    )
    usd_price_source = UsdPriceSourceBinding(
        pool=_parse_exact_contract_binding(
            price_value.get("pool"), "collectorInfrastructure.usdPriceSource.pool"
        ),
        stable_token=_parse_exact_contract_binding(
            price_value.get("stableToken"),
            "collectorInfrastructure.usdPriceSource.stableToken",
        ),
        stable_implementation=_parse_exact_contract_binding(
            price_value.get("stableImplementation"),
            "collectorInfrastructure.usdPriceSource.stableImplementation",
        ),
        weth=_parse_exact_contract_binding(
            price_value.get("weth"),
            "collectorInfrastructure.usdPriceSource.weth",
        ),
        factory=_parse_exact_contract_binding(
            price_value.get("factory"),
            "collectorInfrastructure.usdPriceSource.factory",
        ),
        fee=_integer(
            price_value.get("fee"),
            "collectorInfrastructure.usdPriceSource.fee",
            1,
            (1 << 24) - 1,
        ),
    )
    canonical_reference_bindings = (
        (
            "pool",
            usd_price_source.pool,
            CANONICAL_USD_REFERENCE_POOL_ADDRESS_4663,
            CANONICAL_USD_REFERENCE_POOL_CODEHASH_4663,
        ),
        (
            "stableToken",
            usd_price_source.stable_token,
            CANONICAL_USD_REFERENCE_STABLE_ADDRESS_4663,
            CANONICAL_USD_REFERENCE_STABLE_CODEHASH_4663,
        ),
        (
            "stableImplementation",
            usd_price_source.stable_implementation,
            CANONICAL_USD_REFERENCE_STABLE_IMPLEMENTATION_ADDRESS_4663,
            CANONICAL_USD_REFERENCE_STABLE_IMPLEMENTATION_CODEHASH_4663,
        ),
        (
            "weth",
            usd_price_source.weth,
            CANONICAL_USD_REFERENCE_WETH_ADDRESS_4663,
            CANONICAL_USD_REFERENCE_WETH_CODEHASH_4663,
        ),
        (
            "factory",
            usd_price_source.factory,
            CANONICAL_USD_REFERENCE_FACTORY_ADDRESS_4663,
            CANONICAL_USD_REFERENCE_FACTORY_CODEHASH_4663,
        ),
    )
    if any(
        binding.address != expected_address
        or binding.codehash != expected_codehash
        for _name, binding, expected_address, expected_codehash
        in canonical_reference_bindings
    ) or usd_price_source.fee != CANONICAL_USD_REFERENCE_FEE_4663:
        raise InputValidationError(
            "collectorInfrastructure canonical USD reference identity is required"
        )
    custodian_values = collector_value.get("lpCustodians")
    if not isinstance(custodian_values, list) or not custodian_values:
        raise InputValidationError(
            "collectorInfrastructure.lpCustodians must be non-empty"
        )
    lp_custodians = tuple(
        _parse_exact_contract_binding(
            item, "collectorInfrastructure.lpCustodians[{}]".format(index)
        )
        for index, item in enumerate(custodian_values)
    )
    position_values = collector_value.get("v3Positions")
    if not isinstance(position_values, list) or not position_values:
        raise InputValidationError(
            "collectorInfrastructure.v3Positions must be non-empty"
        )
    v3_positions_list = []
    for index, item_value in enumerate(position_values):
        item = _object(item_value, "v3Positions[{}]".format(index))
        _exact_keys(
            item,
            ("tokenIndex", "custodian", "positionId"),
            "v3Positions[{}]".format(index),
        )
        v3_positions_list.append(
            V3PositionHint(
                token_index=_integer(
                    item.get("tokenIndex"), "v3Positions.tokenIndex", 0, 4
                ),
                custodian=_address(
                    item.get("custodian"), "v3Positions.custodian"
                ),
                position_id=_integer(
                    item.get("positionId"), "v3Positions.positionId", 0
                ),
            )
        )
    v3_positions = tuple(v3_positions_list)
    collector_infrastructure = CollectorInfrastructure(
        v3_position_manager=v3_position_manager,
        usd_price_source=usd_price_source,
        lp_custodians=lp_custodians,
        v3_positions=v3_positions,
    )

    deployment_value = _object(payload.get("deploymentReceipt"), "deploymentReceipt")
    _exact_keys(deployment_value, ("file", "sha256", "gitCommit"), "deploymentReceipt")
    deployment_ref, deployment_path = _relative_artifact(
        repo_root, deployment_value, "deploymentReceipt"
    )
    route_value = _object(payload.get("routeCandidateManifest"), "routeCandidateManifest")
    _exact_keys(route_value, ("file", "sha256"), "routeCandidateManifest")
    route_ref, route_path = _relative_artifact(repo_root, route_value, "routeCandidateManifest")

    declared_commit = deployment_ref.git_commit
    if not COMMIT_RE.fullmatch(declared_commit):
        raise InputValidationError("deploymentReceipt.gitCommit is malformed")
    deployment = _object(
        _strict_json(deployment_path.read_bytes(), "deployment receipt"), "deployment receipt"
    )
    if deployment.get("receiptType") != "metf.phase0.deployment" or deployment.get("schemaVersion") != 1:
        raise InputValidationError("unsupported deployment receipt schema")
    if deployment.get("chainId") != chain_id:
        raise InputValidationError("deployment receipt chainId mismatch")
    if deployment.get("gitCommit") != declared_commit:
        raise InputValidationError("deployment receipt gitCommit mismatch")
    source_manifest = _parse_source_manifest(
        deployment.get("sourceManifest"), declared_commit
    )
    checked_provenance = provenance or _production_provenance(
        repo_root, (path, deployment_path, route_path), declared_commit
    )
    _verify_provenance(
        checked_provenance,
        repo_root,
        (path, deployment_path, route_path),
        declared_commit,
        source_manifest,
    )
    compiler = _object(deployment.get("compiler"), "deployment compiler")
    if compiler.get("version") != "0.8.26" or compiler.get("evmVersion") != "cancun":
        raise InputValidationError("deployment compiler must be Solidity 0.8.26 / Cancun")

    deployment_factory_value = _object(
        deployment.get("deploymentFactory"), "deploymentFactory"
    )
    _exact_keys(
        deployment_factory_value,
        ("address", "codehash", "deploymentTx", "sourceVerificationUrl"),
        "deploymentFactory",
    )
    _hash(deployment_factory_value.get("deploymentTx"), "deploymentFactory.deploymentTx")
    deployment_factory_source = deployment_factory_value.get("sourceVerificationUrl")
    if (
        not isinstance(deployment_factory_source, str)
        or urlparse(deployment_factory_source).scheme != "https"
    ):
        raise InputValidationError("deploymentFactory.sourceVerificationUrl must be HTTPS")
    deployment_factory = _parse_contract_binding(
        deployment_factory_value, "deploymentFactory"
    )
    projects = _parse_contract_set(
        deployment.get("contracts"),
        PROJECT_CONTRACT_KEYS,
        "contracts",
        receipt_metadata=True,
    )
    libraries = _parse_contract_set(deployment.get("libraries"), LIBRARY_KEYS, "libraries")
    infrastructure = _parse_contract_set(
        deployment.get("infrastructure"), INFRASTRUCTURE_KEYS, "infrastructure"
    )
    deployment_system_bindings = [
        ("deploymentFactory", deployment_factory),
        *(("contracts.{}".format(key), value) for key, value in projects.items()),
        *(("libraries.{}".format(key), value) for key, value in libraries.items()),
        *(("infrastructure.{}".format(key), value) for key, value in infrastructure.items()),
    ]
    _require_globally_unique_addresses(
        deployment_system_bindings,
        "project, library and v4 infrastructure addresses",
    )
    deployment_system_addresses = tuple(
        binding.address for _, binding in deployment_system_bindings
    )
    route_hash = _hash(deployment.get("routeHash"), "routeHash")
    if route_hash == ZERO_HASH:
        raise InputValidationError("routeHash must be non-zero")
    seed_config_hash = _hash(
        deployment.get("seedConfigHash"), "seedConfigHash"
    )
    if seed_config_hash == ZERO_HASH:
        raise InputValidationError("seedConfigHash must be non-zero")
    required_founder_notional = _integer(
        deployment.get("requiredFounderNotional"),
        "requiredFounderNotional",
        2,
    )

    deployment_tokens = deployment.get("tokens")
    if not isinstance(deployment_tokens, list) or len(deployment_tokens) != 5:
        raise InputValidationError("deployment receipt must contain exactly five basket tokens")
    parsed_deployment_tokens = []
    for index, item_value in enumerate(deployment_tokens):
        item = _object(item_value, "deployment token {}".format(index))
        expected_symbol, expected_address = BASKET_4663[index]
        if item.get("symbol") != expected_symbol:
            raise InputValidationError("basket order must be CASHCAT, DIH, ARROW, MARIAN, 4663")
        token_address = _address(item.get("address"), "deployment token address")
        if chain_id == 4663 and token_address != expected_address:
            raise InputValidationError("basket address does not match the approved mainnet basket")
        decimals = _integer(item.get("decimals"), "token decimals", 0, 36)
        parsed_deployment_tokens.append((expected_symbol, token_address, decimals))
    if len({item[1] for item in parsed_deployment_tokens}) != 5:
        raise InputValidationError("basket token addresses must be unique")

    canonical = _object(deployment.get("canonicalPoolKey"), "canonicalPoolKey")
    if (
        _address(canonical.get("currency0"), "canonicalPoolKey.currency0", allow_zero=True) != ZERO_ADDRESS
        or _address(canonical.get("currency1"), "canonicalPoolKey.currency1") != projects["metf"].address
        or _integer(canonical.get("fee"), "canonicalPoolKey.fee") != 3000
        or _integer(canonical.get("tickSpacing"), "canonicalPoolKey.tickSpacing") != 60
        or _address(canonical.get("hooks"), "canonicalPoolKey.hooks") != projects["feeHook"].address
    ):
        raise InputValidationError("canonicalPoolKey does not bind native ETH/mETF/FeeHook")

    route_manifest = _object(
        _strict_json(route_path.read_bytes(), "route candidate manifest"),
        "route candidate manifest",
    )
    if route_manifest.get("manifestType") != "metf.phase0.predeployment-route-candidate":
        raise InputValidationError("route candidate manifest type mismatch")
    if route_manifest.get("chainId") != chain_id:
        raise InputValidationError("route candidate chainId mismatch")
    route_tokens = route_manifest.get("tokens")
    if not isinstance(route_tokens, list) or len(route_tokens) != 5:
        raise InputValidationError("route candidate must contain exactly five routes")
    weth, venue_infrastructure = _parse_candidate_infrastructure(
        route_manifest.get("infrastructure"),
        infrastructure,
        deployment_system_addresses,
    )

    tokens = []
    for index, item_value in enumerate(route_tokens):
        item = _object(item_value, "route token {}".format(index))
        symbol, token_address, decimals = parsed_deployment_tokens[index]
        if item.get("index") != index or item.get("symbol") != symbol:
            raise InputValidationError("route candidate basket order mismatch")
        candidate_address = _address(item.get("address"), "route candidate token address")
        if candidate_address != token_address:
            raise InputValidationError("route candidate basket address mismatch")
        if _integer(item.get("decimals"), "route token decimals", 0, 36) != decimals:
            raise InputValidationError("route candidate token decimals mismatch")
        token_codehash = _hash(item.get("tokenCodehash"), "route token codehash")
        route = _object(item.get("route"), "route {}".format(index))
        venue = route.get("venue")
        if venue not in ("v2", "v3"):
            raise InputValidationError("route venue must be v2 or v3")
        pool = _address(route.get("pool"), "route pool")
        router = _address(route.get("router"), "route router")
        if pool != _address(item.get("pool"), "token pool") or router != _address(item.get("router"), "token router"):
            raise InputValidationError("route candidate top-level pool/router mismatch")
        pool_codehash = _hash(route.get("poolCodehash"), "route pool codehash")
        factory = _address(route.get("factory"), "route factory")
        expected_venue = venue_infrastructure[venue]
        if router != expected_venue.router.address or factory != expected_venue.factory.address:
            raise InputValidationError(
                "route does not match top-level {} infrastructure".format(venue)
            )
        route_router_hash = route.get("routerCodehash")
        if route_router_hash is not None and _hash(
            route_router_hash, "route router codehash"
        ) != expected_venue.router.codehash:
            raise InputValidationError(
                "route router codehash does not match top-level infrastructure"
            )
        route_factory_hash = route.get("factoryCodehash")
        if route_factory_hash is not None and _hash(
            route_factory_hash, "route factory codehash"
        ) != expected_venue.factory.codehash:
            raise InputValidationError(
                "route factory codehash does not match top-level infrastructure"
            )
        router_codehash = expected_venue.router.codehash
        factory_codehash = expected_venue.factory.codehash
        fee = _integer(route.get("fee"), "route fee", 0, (1 << 24) - 1)
        if (venue == "v2" and fee != 0) or (venue == "v3" and fee <= 0):
            raise InputValidationError("route fee does not match venue")
        tokens.append(
            TokenBinding(
                index,
                symbol,
                token_address,
                decimals,
                token_codehash,
                venue,
                pool,
                pool_codehash,
                router,
                router_codehash,
                factory,
                factory_codehash,
                fee,
            )
        )

    token_addresses = {token.address for token in tokens}
    pool_addresses = [token.pool for token in tokens]
    if len(token_addresses) != 5:
        raise InputValidationError("basket token addresses must be unique")
    if len(set(pool_addresses)) != 5:
        raise InputValidationError("route pool addresses must be unique")
    if token_addresses & set(pool_addresses):
        raise InputValidationError("token and pool addresses must be disjoint")
    system_nodes = set(deployment_system_addresses)
    system_nodes.add(weth.address)
    for venue_binding in venue_infrastructure.values():
        system_nodes.add(venue_binding.router.address)
        system_nodes.add(venue_binding.factory.address)
    if (token_addresses | set(pool_addresses)) & system_nodes:
        raise InputValidationError("token/pool addresses must not collide with system nodes")
    collector_bindings = (
        v3_position_manager,
        usd_price_source.pool,
        usd_price_source.stable_token,
        usd_price_source.stable_implementation,
        *lp_custodians,
    )
    collector_addresses = [binding.address for binding in collector_bindings]
    if len(set(collector_addresses)) != len(collector_addresses):
        raise InputValidationError("collector infrastructure addresses must be unique")
    if set(collector_addresses) & (
        system_nodes | token_addresses | set(pool_addresses)
    ):
        raise InputValidationError(
            "collector infrastructure must not collide with system/token/pool nodes"
        )
    custodian_addresses = {binding.address for binding in lp_custodians}
    if (
        len({hint.token_index for hint in v3_positions}) != len(v3_positions)
        or any(hint.custodian not in custodian_addresses for hint in v3_positions)
        or {hint.token_index for hint in v3_positions}
        != {token.index for token in tokens if token.venue == "v3"}
    ):
        raise InputValidationError(
            "v3 position hints must uniquely cover every v3 route and bind a custodian"
        )

    return AdmissionInput(
        path=path,
        input_sha256=hashlib.sha256(raw_input).hexdigest(),
        chain_id=chain_id,
        rpc_url=rpc_url,
        deployment_receipt=deployment_ref,
        route_candidate_manifest=route_ref,
        route_hash=route_hash,
        seed_config_hash=seed_config_hash,
        required_founder_notional=required_founder_notional,
        deployment_factory=deployment_factory,
        project_contracts=projects,
        libraries=libraries,
        infrastructure=infrastructure,
        weth=weth,
        venue_infrastructure=venue_infrastructure,
        collector_infrastructure=collector_infrastructure,
        tokens=tuple(tokens),
        policy=_parse_policy(payload.get("policy")),
        deployment_source_manifest=source_manifest,
        deployment_git_commit=declared_commit,
        evidence_git_commit=checked_provenance.commit,
    )
