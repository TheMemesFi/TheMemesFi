"""Independent rebuilds for foreign-token and LP-locker source bundles.

Block-explorer verification metadata is an input, never a verdict.  This module
reconstructs standard-json, invokes a SHA-256-pinned native solc binary and
compares the resulting runtime (with only compiler-declared immutable spans
masked) to stateRoot-bound live bytecode supplied by the admission scanner.
"""

from __future__ import annotations

from dataclasses import dataclass
import base64
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import stat
import subprocess
import tempfile
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple
import urllib.request

from .rpc import keccak256_hex


SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
HEX_RE = re.compile(r"^[0-9a-fA-F]*$")


class SourceRebuildError(RuntimeError):
    pass


@dataclass(frozen=True)
class CompilerBinding:
    version: str
    url: str
    sha256: str


@dataclass(frozen=True)
class RebuildResult:
    target_path: str
    target_contract: str
    runtime_matches: bool
    exact_runtime_matches: bool
    compiler_sha256: str
    standard_input_sha256: str
    compiler_output_sha256: str
    immutable_spans: Tuple[Tuple[int, int], ...]
    immutable_values: Mapping[str, str]
    abi: Tuple[Mapping[str, Any], ...]
    storage_layout: Mapping[str, Any]
    asts: Mapping[str, Any]


@dataclass(frozen=True)
class OwnerAuthorityProfile:
    owner_slot: str
    owner_offset: int
    guarded_mutators: Tuple[str, ...]


@dataclass(frozen=True)
class AlternateAuthorityProfile:
    """A non-owner address role that can mutate token transfer economics.

    Detection of one of these roles can prove a hard FAIL when its
    compiler-derived storage field is non-zero.  It is deliberately never used
    as sufficient evidence for PASS: unfamiliar/custom authority paths still
    fail closed as UNKNOWN.
    """

    role: str
    slot: str
    offset: int
    mutators: Tuple[str, ...]


def strict_json(raw: bytes, label: str) -> Any:
    def reject_constant(value: str) -> None:
        raise SourceRebuildError("{} contains non-finite {}".format(label, value))

    def reject_duplicates(pairs: Sequence[Tuple[str, Any]]) -> Dict[str, Any]:
        result: Dict[str, Any] = {}
        for key, value in pairs:
            if key in result:
                raise SourceRebuildError(
                    "{} contains duplicate key {}".format(label, key)
                )
            result[key] = value
        return result

    try:
        return json.loads(
            raw,
            parse_constant=reject_constant,
            object_pairs_hook=reject_duplicates,
        )
    except (UnicodeDecodeError, ValueError) as exc:
        if isinstance(exc, SourceRebuildError):
            raise
        raise SourceRebuildError("{} is not strict JSON".format(label)) from exc


def _object(value: Any, label: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise SourceRebuildError("{} must be an object".format(label))
    return value


def compiler_binding(lock_path: Path, version: str) -> CompilerBinding:
    lock = _object(strict_json(lock_path.read_bytes(), "compiler lock"), "compiler lock")
    if set(lock) != {"schemaVersion", "compilers"} or lock.get("schemaVersion") != 1:
        raise SourceRebuildError("unsupported compiler lock schema")
    machine = platform.machine().lower()
    system = platform.system().lower()
    if system == "linux" and machine in ("x86_64", "amd64"):
        platform_key = "linux-x86_64"
    elif system == "darwin" and machine in ("arm64", "aarch64"):
        platform_key = "darwin-arm64-rosetta"
    else:
        raise SourceRebuildError(
            "foreign compiler is not pinned for {} {}".format(system, machine)
        )
    versions = _object(lock.get("compilers"), "compiler lock compilers")
    record = _object(versions.get(version), "compiler version {}".format(version))
    binary = _object(record.get(platform_key), "compiler platform {}".format(platform_key))
    if set(binary) != {"url", "sha256"}:
        raise SourceRebuildError("compiler binding fields are not exact")
    url = binary.get("url")
    digest = str(binary.get("sha256") or "").lower()
    if not isinstance(url, str) or not url.startswith("https://") or SHA256_RE.fullmatch(digest) is None:
        raise SourceRebuildError("compiler binding is malformed")
    return CompilerBinding(version, url, digest)


def ensure_compiler(binding: CompilerBinding, cache_directory: Path) -> Path:
    if cache_directory.is_symlink():
        raise SourceRebuildError("compiler cache directory must not be a symlink")
    cache_directory.mkdir(parents=True, exist_ok=True)
    destination = cache_directory / (binding.version.replace("/", "_") + "-" + binding.sha256[:12])
    if destination.is_symlink():
        raise SourceRebuildError("cached compiler must not be a symlink")
    if not destination.exists():
        try:
            request = urllib.request.Request(
                binding.url,
                headers={"User-Agent": "metf-admission-scanner/1"},
            )
            with urllib.request.urlopen(request, timeout=60) as response:
                raw = response.read()
        except Exception as exc:
            raise SourceRebuildError("pinned compiler download failed") from exc
        if hashlib.sha256(raw).hexdigest() != binding.sha256:
            raise SourceRebuildError("downloaded compiler SHA-256 mismatch")
        temporary_name = None
        try:
            with tempfile.NamedTemporaryFile(
                dir=str(cache_directory), prefix=".solc-", delete=False
            ) as temporary:
                temporary_name = temporary.name
                temporary.write(raw)
                temporary.flush()
                os.fsync(temporary.fileno())
            temporary_path = Path(str(temporary_name))
            temporary_path.chmod(temporary_path.stat().st_mode | stat.S_IXUSR)
            os.replace(str(temporary_path), str(destination))
        finally:
            if temporary_name is not None:
                Path(str(temporary_name)).unlink(missing_ok=True)
    raw = destination.read_bytes()
    if hashlib.sha256(raw).hexdigest() != binding.sha256:
        raise SourceRebuildError("cached compiler SHA-256 mismatch")
    version = subprocess.run(
        [str(destination), "--version"],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=False,
    )
    expected_version = binding.version[1:] if binding.version.startswith("v") else binding.version
    if version.returncode != 0 or expected_version.encode() not in version.stdout:
        raise SourceRebuildError("cached compiler --version contradicts lock binding")
    return destination


def fetch_blockscout_source(address: str) -> Tuple[str, bytes]:
    url = (
        "https://robinhoodchain.blockscout.com/api"
        "?module=contract&action=getsourcecode&address={}".format(address)
    )
    request = urllib.request.Request(
        url, headers={"User-Agent": "metf-admission-scanner/1"}
    )
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            raw = response.read()
    except Exception as exc:
        raise SourceRebuildError("Blockscout source fetch failed") from exc
    # Parse immediately so HTML/error bodies never enter a semantic path.
    source_compiler_version(raw, expected_address=address)
    return url, raw


def _normalize_blockscout_payload(
    payload: Mapping[str, Any], *, expected_address: Optional[str] = None
) -> Mapping[str, Any]:
    """Normalize Blockscout v2 or its legacy Etherscan-compatible response.

    Robinhood Chain currently serves some verified contracts only through the
    legacy endpoint.  The envelope is still treated as untrusted source input:
    exactly one successful result is required and, when supplied, its address
    must match the scanner-bound candidate address.
    """

    if "result" not in payload:
        return payload
    if set(payload) != {"status", "message", "result"}:
        raise SourceRebuildError("legacy Blockscout response fields are not exact")
    if payload.get("status") != "1" or payload.get("message") != "OK":
        raise SourceRebuildError("legacy Blockscout source lookup was unsuccessful")
    results = payload.get("result")
    if not isinstance(results, list) or len(results) != 1:
        raise SourceRebuildError("legacy Blockscout response must contain one contract")
    record = _object(results[0], "legacy Blockscout contract")
    if expected_address is not None:
        observed = str(record.get("Address") or "").lower()
        if observed != expected_address.lower():
            raise SourceRebuildError("legacy Blockscout address does not match candidate")
    source_code = record.get("SourceCode")
    if not isinstance(source_code, str) or not source_code.strip():
        raise SourceRebuildError("legacy Blockscout contract is not source verified")
    additional = record.get("AdditionalSources")
    if not isinstance(additional, list):
        raise SourceRebuildError("legacy Blockscout additional sources are malformed")
    normalized_additional = []
    for item in additional:
        source = _object(item, "legacy Blockscout additional source")
        if set(source) not in (
            {"FileName", "SourceCode"},
            {"Filename", "SourceCode"},
        ):
            raise SourceRebuildError("legacy additional source fields are not exact")
        normalized_additional.append(
            {
                "file_path": source.get("FileName") or source.get("Filename"),
                "source_code": source.get("SourceCode"),
            }
        )
    return {
        "is_fully_verified": True,
        "is_partially_verified": False,
        "compiler_version": record.get("CompilerVersion"),
        "file_path": record.get("FileName"),
        "name": record.get("ContractName"),
        "source_code": source_code,
        "additional_sources": normalized_additional,
        "compiler_settings": record.get("CompilerSettings"),
    }


def blockscout_standard_input(payload: Mapping[str, Any]) -> Tuple[bytes, str, str]:
    if payload.get("is_fully_verified") is not True or payload.get("is_partially_verified") is True:
        raise SourceRebuildError("foreign source is not fully explorer-verified")
    compiler_version = payload.get("compiler_version")
    main_path = payload.get("file_path")
    contract_name = payload.get("name")
    if not all(isinstance(value, str) and value for value in (compiler_version, main_path, contract_name)):
        raise SourceRebuildError("foreign source identity is incomplete")
    sources: Dict[str, Dict[str, str]] = {}

    def add_source(path: Any, content: Any) -> None:
        if not isinstance(path, str) or not path or not isinstance(content, str):
            raise SourceRebuildError("foreign source file is malformed")
        if path in sources:
            raise SourceRebuildError("foreign source paths are duplicated")
        sources[path] = {"content": content}

    add_source(main_path, payload.get("source_code"))
    additional = payload.get("additional_sources")
    if not isinstance(additional, list):
        raise SourceRebuildError("foreign additional_sources is not an array")
    for item in additional:
        source = _object(item, "additional source")
        add_source(source.get("file_path"), source.get("source_code"))

    settings = dict(_object(payload.get("compiler_settings"), "compiler settings"))
    settings["outputSelection"] = {
        "*": {"": ["ast"], "*": ["abi", "evm.deployedBytecode", "storageLayout"]}
    }
    standard_input = {
        "language": "Solidity",
        "sources": sources,
        "settings": settings,
    }
    raw = json.dumps(
        standard_input, sort_keys=True, separators=(",", ":")
    ).encode()
    return raw, str(main_path), str(contract_name)


def source_compiler_version(
    explorer_payload_raw: bytes, *, expected_address: Optional[str] = None
) -> str:
    payload = _normalize_blockscout_payload(
        _object(
            strict_json(explorer_payload_raw, "Blockscout source response"),
            "Blockscout source response",
        ),
        expected_address=expected_address,
    )
    version = payload.get("compiler_version")
    if not isinstance(version, str) or not version:
        raise SourceRebuildError("foreign source compiler version is missing")
    return version


def source_rebuild_archive(
    *,
    address: str,
    explorer_url: str,
    explorer_payload_raw: bytes,
    live_runtime_hex: str,
    compiler_version: str,
    result: RebuildResult,
    runtime_evidence_sha256: Sequence[str],
    semantic_kind: str,
    semantic_parameters: Mapping[str, Any],
) -> bytes:
    if semantic_kind not in {
        "token-admin",
        "permanent-lp-locker",
        "safe-proxy",
        "safe-singleton",
    }:
        raise SourceRebuildError("foreign source semantic kind is unsupported")
    if len(runtime_evidence_sha256) != 2 or len(set(runtime_evidence_sha256)) != 2:
        raise SourceRebuildError("foreign source runtime evidence must contain code and proof")
    payload = {
        "kind": "foreign-source-rebuild-v1",
        "address": address.lower(),
        "explorerUrl": explorer_url,
        "explorerResponseBase64": base64.b64encode(explorer_payload_raw).decode("ascii"),
        "explorerResponseSha256": hashlib.sha256(explorer_payload_raw).hexdigest(),
        "liveRuntimeHex": live_runtime_hex.lower(),
        "liveRuntimeCodehash": keccak256_hex(live_runtime_hex).lower(),
        "compilerVersion": compiler_version,
        "compilerSha256": result.compiler_sha256,
        "targetPath": result.target_path,
        "targetContract": result.target_contract,
        "standardInputSha256": result.standard_input_sha256,
        "compilerOutputSha256": result.compiler_output_sha256,
        "runtimeMatches": result.runtime_matches,
        "exactRuntimeMatches": result.exact_runtime_matches,
        "immutableSpans": [list(item) for item in result.immutable_spans],
        "immutableValues": dict(result.immutable_values),
        "runtimeEvidenceSha256": [str(item).lower() for item in runtime_evidence_sha256],
        "semanticKind": semantic_kind,
        "semanticParameters": dict(semantic_parameters),
    }
    return (
        json.dumps(payload, sort_keys=True, indent=2, separators=(",", ": "))
        + "\n"
    ).encode()


def _hex_bytes(value: Any, label: str) -> bytes:
    if not isinstance(value, str) or len(value) % 2 or HEX_RE.fullmatch(value) is None:
        raise SourceRebuildError("{} is malformed hex".format(label))
    return bytes.fromhex(value)


def _immutable_spans(value: Any, runtime_length: int) -> Tuple[Tuple[int, int], ...]:
    references = _object(value or {}, "immutable references")
    spans: List[Tuple[int, int]] = []
    for entries in references.values():
        if not isinstance(entries, list):
            raise SourceRebuildError("immutable reference list is malformed")
        for entry in entries:
            item = _object(entry, "immutable reference")
            if set(item) != {"start", "length"}:
                raise SourceRebuildError("immutable reference fields are not exact")
            start = item.get("start")
            length = item.get("length")
            if (
                isinstance(start, bool)
                or not isinstance(start, int)
                or isinstance(length, bool)
                or not isinstance(length, int)
                or start < 0
                or length <= 0
                or start + length > runtime_length
            ):
                raise SourceRebuildError("immutable reference span is invalid")
            spans.append((start, length))
    spans.sort()
    for previous, current in zip(spans, spans[1:]):
        if previous[0] + previous[1] > current[0]:
            raise SourceRebuildError("immutable reference spans overlap")
    return tuple(spans)


def _mask(raw: bytes, spans: Iterable[Tuple[int, int]]) -> bytes:
    result = bytearray(raw)
    for start, length in spans:
        result[start : start + length] = b"\x00" * length
    return bytes(result)


def rebuild_foreign_source(
    *,
    explorer_payload_raw: bytes,
    live_runtime_hex: str,
    compiler: Path,
    expected_compiler_sha256: str,
    expected_address: Optional[str] = None,
) -> RebuildResult:
    payload = _normalize_blockscout_payload(_object(
        strict_json(explorer_payload_raw, "Blockscout source response"),
        "Blockscout source response",
    ), expected_address=expected_address)
    standard_input, main_path, contract_name = blockscout_standard_input(payload)
    compiler_raw = compiler.read_bytes()
    compiler_digest = hashlib.sha256(compiler_raw).hexdigest()
    if compiler_digest != expected_compiler_sha256:
        raise SourceRebuildError("active foreign compiler SHA-256 mismatch")
    process = subprocess.run(
        [str(compiler), "--standard-json"],
        input=standard_input,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=False,
    )
    if process.returncode != 0:
        raise SourceRebuildError("foreign solc process failed")
    output = _object(strict_json(process.stdout, "foreign solc output"), "foreign solc output")
    errors = output.get("errors") or []
    if not isinstance(errors, list) or any(
        isinstance(item, Mapping) and item.get("severity") == "error" for item in errors
    ):
        raise SourceRebuildError("foreign solc reported compilation errors")
    contracts = _object(output.get("contracts"), "compiled contracts")
    by_path = _object(contracts.get(main_path), "compiled main source")
    contract = _object(by_path.get(contract_name), "compiled target contract")
    evm = _object(contract.get("evm"), "compiled evm")
    deployed = _object(evm.get("deployedBytecode"), "compiled deployed bytecode")
    if _object(deployed.get("linkReferences") or {}, "link references"):
        raise SourceRebuildError("linked foreign runtime is unsupported without exact library binding")
    compiled_runtime = _hex_bytes(deployed.get("object"), "compiled runtime")
    live_runtime = _hex_bytes(
        live_runtime_hex[2:] if isinstance(live_runtime_hex, str) and live_runtime_hex.startswith("0x") else live_runtime_hex,
        "live runtime",
    )
    if len(compiled_runtime) != len(live_runtime):
        runtime_matches = False
        spans: Tuple[Tuple[int, int], ...] = ()
    else:
        spans = _immutable_spans(deployed.get("immutableReferences"), len(compiled_runtime))
        runtime_matches = _mask(compiled_runtime, spans) == _mask(live_runtime, spans)
    sources = _object(output.get("sources"), "compiled sources")
    asts = {
        path: _object(value, "compiled source record").get("ast")
        for path, value in sources.items()
    }
    abi = contract.get("abi")
    storage_layout = contract.get("storageLayout")
    if not isinstance(abi, list) or not isinstance(storage_layout, Mapping):
        raise SourceRebuildError("foreign compiler output lacks ABI/storage layout")
    immutable_names: Dict[str, str] = {}
    for ast in asts.values():
        for node in _walk(ast):
            if (
                node.get("nodeType") == "VariableDeclaration"
                and node.get("stateVariable") is True
                and node.get("mutability") == "immutable"
                and isinstance(node.get("id"), int)
                and isinstance(node.get("name"), str)
            ):
                immutable_names[str(node["id"])] = node["name"]
    immutable_values: Dict[str, str] = {}
    references = _object(
        deployed.get("immutableReferences") or {}, "immutable references"
    )
    for ast_id, entries in references.items():
        name = immutable_names.get(str(ast_id))
        if name is None or name in immutable_values or not isinstance(entries, list):
            raise SourceRebuildError("immutable reference cannot be bound to one source variable")
        chunks = []
        for entry in entries:
            item = _object(entry, "immutable reference")
            start = item.get("start")
            length = item.get("length")
            if not isinstance(start, int) or not isinstance(length, int):
                raise SourceRebuildError("immutable reference span is malformed")
            chunks.append(live_runtime[start : start + length])
        if not chunks or any(chunk != chunks[0] for chunk in chunks[1:]):
            raise SourceRebuildError("live immutable occurrences are inconsistent")
        immutable_values[name] = "0x" + chunks[0].hex()
    return RebuildResult(
        target_path=main_path,
        target_contract=contract_name,
        runtime_matches=runtime_matches,
        exact_runtime_matches=compiled_runtime == live_runtime,
        compiler_sha256=compiler_digest,
        standard_input_sha256=hashlib.sha256(standard_input).hexdigest(),
        compiler_output_sha256=hashlib.sha256(process.stdout).hexdigest(),
        immutable_spans=spans,
        immutable_values=immutable_values,
        abi=tuple(abi),
        storage_layout=storage_layout,
        asts=asts,
    )


def _walk(value: Any) -> Iterable[Mapping[str, Any]]:
    if isinstance(value, Mapping):
        yield value
        for child in value.values():
            yield from _walk(child)
    elif isinstance(value, list):
        for child in value:
            yield from _walk(child)


def verify_permanent_lp_locker_semantics(
    result: RebuildResult, *, expected_immutables: Mapping[str, str]
) -> bool:
    """Fail-closed semantic profile for the minimal immutable LpLocker shape."""

    if not result.runtime_matches:
        return False
    normalized_expected = {
        name: value.lower() for name, value in expected_immutables.items()
    }
    if result.immutable_values != normalized_expected or set(normalized_expected) != {
        "positionManager",
        "feeRecipient",
    }:
        return False
    mutators = {
        str(item.get("name"))
        for item in result.abi
        if item.get("type") == "function"
        and item.get("stateMutability") not in ("view", "pure")
    }
    if mutators != {"collectFees", "onERC721Received"}:
        return False
    forbidden_members = {
        "approve",
        "burn",
        "call",
        "callcode",
        "decreaseLiquidity",
        "delegatecall",
        "execute",
        "multicall",
        "safeTransferFrom",
        "selfdestruct",
        "setApprovalForAll",
        "transferFrom",
    }
    state_names = set()
    saw_collect = False
    for ast in result.asts.values():
        for node in _walk(ast):
            node_type = node.get("nodeType")
            if node_type in ("InlineAssembly", "YulFunctionCall", "NewExpression"):
                return False
            if node_type == "FunctionCall":
                expression = node.get("expression")
                if (
                    isinstance(expression, Mapping)
                    and expression.get("nodeType") == "Identifier"
                    and expression.get("name") in {"selfdestruct", "suicide"}
                ):
                    return False
            if node_type == "MemberAccess":
                member = node.get("memberName")
                if member in forbidden_members:
                    return False
                if member == "collect":
                    saw_collect = True
            if node_type == "VariableDeclaration" and node.get("stateVariable") is True:
                state_names.add(str(node.get("name")))
    return saw_collect and state_names == {"positionManager", "feeRecipient", "tokenId"}


def _modifier_name(value: Any) -> str:
    if not isinstance(value, Mapping):
        return ""
    modifier_name = value.get("modifierName")
    if not isinstance(modifier_name, Mapping):
        return ""
    if isinstance(modifier_name.get("name"), str):
        return str(modifier_name["name"])
    path = modifier_name.get("pathNode")
    if isinstance(path, Mapping) and isinstance(path.get("name"), str):
        return str(path["name"])
    return ""


def verify_owner_guarded_token_semantics(
    result: RebuildResult,
) -> Optional[OwnerAuthorityProfile]:
    """Recognize ERC-20s whose every nonstandard mutator is ``onlyOwner``.

    This is only the source half of the admin gate.  PASS additionally requires
    a stateRoot-bound proof that the compiler-derived owner slot is zero and a
    live route replay proving transfers are untaxed/unblocked at the snapshot.
    """

    if not result.runtime_matches:
        return None
    storage = result.storage_layout.get("storage")
    if not isinstance(storage, list):
        return None
    owners = [
        item
        for item in storage
        if isinstance(item, Mapping) and item.get("label") == "_owner"
    ]
    if len(owners) != 1:
        return None
    owner = owners[0]
    slot = owner.get("slot")
    offset = owner.get("offset")
    if (
        not isinstance(slot, str)
        or not slot.isdigit()
        or isinstance(offset, bool)
        or not isinstance(offset, int)
        or offset != 0
    ):
        return None

    standard_mutators = {
        "approve",
        "decreaseAllowance",
        "increaseAllowance",
        "permit",
        "transfer",
        "transferFrom",
    }
    abi_mutators = {
        str(item.get("name"))
        for item in result.abi
        if item.get("type") == "function"
        and item.get("stateMutability") not in ("view", "pure")
    }
    if not {"approve", "transfer", "transferFrom"}.issubset(abi_mutators):
        return None
    if abi_mutators & {"mint", "burn", "pause", "blacklist", "upgradeTo", "upgradeToAndCall"}:
        return None

    definitions: Dict[str, List[Mapping[str, Any]]] = {}
    for ast in result.asts.values():
        for node in _walk(ast):
            if (
                node.get("nodeType") == "FunctionDefinition"
                and node.get("implemented") is True
                and node.get("visibility") in ("public", "external")
                and isinstance(node.get("name"), str)
            ):
                definitions.setdefault(str(node["name"]), []).append(node)
    guarded = []
    for name in sorted(abi_mutators - standard_mutators):
        candidates = definitions.get(name, [])
        if not candidates:
            return None
        for function in candidates:
            modifiers = function.get("modifiers")
            if not isinstance(modifiers, list) or "onlyOwner" not in {
                _modifier_name(modifier) for modifier in modifiers
            }:
                return None
        guarded.append(name)
    return OwnerAuthorityProfile(
        owner_slot="0x" + int(slot).to_bytes(32, "big").hex(),
        owner_offset=offset,
        guarded_mutators=tuple(guarded),
    )


def detect_alternate_token_authorities(
    result: RebuildResult,
) -> Tuple[AlternateAuthorityProfile, ...]:
    """Find explicit non-owner address roles guarding external mutators.

    This recognizes conventional modifiers such as ``onlyTaxWallet`` and
    ``onlyOwnerOrTaxWallet`` and binds ``taxWallet`` to the compiler storage
    layout.  Because the result is only a negative proof primitive, a missed or
    exotic role cannot accidentally promote a token to PASS.
    """

    if not result.runtime_matches:
        return ()
    storage = result.storage_layout.get("storage")
    if not isinstance(storage, list):
        return ()
    address_fields: Dict[str, Mapping[str, Any]] = {}
    for item in storage:
        if (
            isinstance(item, Mapping)
            and isinstance(item.get("label"), str)
            and item.get("type") == "t_address"
        ):
            address_fields[str(item["label"])] = item

    standard_mutators = {
        "approve",
        "burn",
        "burnFrom",
        "decreaseAllowance",
        "increaseAllowance",
        "permit",
        "renounceOwnership",
        "transfer",
        "transferFrom",
        "transferOwnership",
    }
    by_role: Dict[str, set[str]] = {}
    for ast in result.asts.values():
        for node in _walk(ast):
            if (
                node.get("nodeType") != "FunctionDefinition"
                or node.get("implemented") is not True
                or node.get("visibility") not in ("public", "external")
                or not isinstance(node.get("name"), str)
                or node.get("name") in standard_mutators
            ):
                continue
            modifiers = node.get("modifiers")
            if not isinstance(modifiers, list):
                continue
            names = {_modifier_name(modifier) for modifier in modifiers}
            for modifier_name in names:
                if not modifier_name.startswith("only"):
                    continue
                # onlyOwnerOrTaxWallet -> Owner, TaxWallet.  Owner is handled
                # by the positive owner-guard profile; every other explicit
                # role remains independently live until its slot is zero.
                for suffix in modifier_name[4:].split("Or"):
                    if not suffix or suffix == "Owner":
                        continue
                    role = suffix[0].lower() + suffix[1:]
                    if role in address_fields:
                        by_role.setdefault(role, set()).add(str(node["name"]))

    profiles = []
    for role in sorted(by_role):
        field = address_fields[role]
        slot = field.get("slot")
        offset = field.get("offset")
        if (
            not isinstance(slot, str)
            or not slot.isdigit()
            or isinstance(offset, bool)
            or not isinstance(offset, int)
            or offset < 0
            or offset > 12
        ):
            continue
        profiles.append(
            AlternateAuthorityProfile(
                role=role,
                slot="0x" + int(slot).to_bytes(32, "big").hex(),
                offset=offset,
                mutators=tuple(sorted(by_role[role])),
            )
        )
    return tuple(profiles)


def verify_safe_130_movable_semantics(
    proxy: RebuildResult, singleton: RebuildResult
) -> bool:
    """Recognize the exact independently rebuilt Safe 1.3.0 source bundle.

    This is a negative LP-lock classifier: an initialized Safe can move its LP
    token after threshold owner authorization and is therefore not a permanent
    locker.  The live singleton, owner chain and threshold still require
    separate stateRoot proofs.
    """

    canonical_input = "c79dc68e8e8cdd50a359a4ddfae685c15e96546357902e307ae07fbf8fd55ad0"
    canonical_output = "ab324e26d4d4075720da874af6fc1ea73323327e8da00ea4dccf16daf0965465"
    canonical_compilers = {
        "a6a8f9f9388c5fcd9222474e00270242c832e936b0f5257c20374d27ee5bd1ab",
        "bd69ea85427bf2f4da74cb426ad951dd78db9dfdd01d791208eccc2d4958a6bb",
    }
    if any(
        not item.runtime_matches
        or not item.exact_runtime_matches
        or item.standard_input_sha256 != canonical_input
        or item.compiler_output_sha256 != canonical_output
        or item.compiler_sha256 not in canonical_compilers
        for item in (proxy, singleton)
    ):
        return False
    if proxy.target_contract != "SafeProxy" or singleton.target_contract != "SafeL2":
        return False
    storage = singleton.storage_layout.get("storage")
    if not isinstance(storage, list):
        return False
    required_storage = {
        ("singleton", "0", 0, "t_address"),
        ("owners", "2", 0, "t_mapping(t_address,t_address)"),
        ("ownerCount", "3", 0, "t_uint256"),
        ("threshold", "4", 0, "t_uint256"),
    }
    observed_storage = {
        (
            item.get("label"),
            item.get("slot"),
            item.get("offset"),
            item.get("type"),
        )
        for item in storage
        if isinstance(item, Mapping)
    }
    if not required_storage.issubset(observed_storage):
        return False
    exec_entries = [
        item
        for item in singleton.abi
        if item.get("type") == "function" and item.get("name") == "execTransaction"
    ]
    if len(exec_entries) != 1:
        return False
    return [item.get("type") for item in exec_entries[0].get("inputs") or []] == [
        "address",
        "uint256",
        "bytes",
        "uint8",
        "uint256",
        "uint256",
        "uint256",
        "address",
        "address",
        "bytes",
    ]
