"""Fail-closed static semantics for small, immutable EVM runtimes.

This is intentionally not a decompiler.  It decodes every reachable opcode,
symbolically executes stack/memory flow, resolves every reachable jump, and
records the exact calldata selector and symbolic target of each external call.
Anything dynamic that the analyzer cannot prove is rejected instead of being
treated as safe.
"""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import re
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Set, Tuple

from .rpc import keccak256, keccak256_hex


UINT256 = 1 << 256


class EvmSemanticsError(ValueError):
    pass


@dataclass(frozen=True)
class Instruction:
    pc: int
    opcode: int
    name: str
    immediate: bytes = b""

    @property
    def next_pc(self) -> int:
        return self.pc + 1 + len(self.immediate)


@dataclass(frozen=True)
class Symbol:
    kind: str
    args: Tuple[Any, ...] = ()

    def render(self) -> str:
        if self.kind == "const":
            return "0x{:x}".format(self.args[0])
        if not self.args:
            return self.kind
        return "{}({})".format(
            self.kind,
            ",".join(
                item.render() if isinstance(item, Symbol) else str(item)
                for item in self.args
            ),
        )


UNKNOWN = Symbol("unknown")


def const(value: int) -> Symbol:
    return Symbol("const", (value % UINT256,))


def const_value(value: Symbol) -> Optional[int]:
    return int(value.args[0]) if value.kind == "const" else None


@dataclass(frozen=True)
class CallSite:
    pc: int
    opcode: str
    target: Symbol
    selector: int
    input_offset: Symbol
    input_size: int
    output_offset: Symbol
    output_size: int
    entry_selectors: Tuple[int, ...] = ()


@dataclass(frozen=True)
class Analysis:
    runtime_length: int
    instruction_count: int
    reachable_pcs: Tuple[int, ...]
    resolved_jump_edges: Tuple[Tuple[int, int], ...]
    dispatcher: Mapping[int, int]
    calls: Tuple[CallSite, ...]
    forbidden_reachable: Tuple[Tuple[int, str], ...]
    storage_writes: Mapping[int, Tuple[int, ...]]


OPCODE_NAMES: Dict[int, str] = {
    0x00: "STOP",
    0x01: "ADD",
    0x02: "MUL",
    0x03: "SUB",
    0x04: "DIV",
    0x05: "SDIV",
    0x06: "MOD",
    0x07: "SMOD",
    0x08: "ADDMOD",
    0x09: "MULMOD",
    0x0A: "EXP",
    0x0B: "SIGNEXTEND",
    0x10: "LT",
    0x11: "GT",
    0x12: "SLT",
    0x13: "SGT",
    0x14: "EQ",
    0x15: "ISZERO",
    0x16: "AND",
    0x17: "OR",
    0x18: "XOR",
    0x19: "NOT",
    0x1A: "BYTE",
    0x1B: "SHL",
    0x1C: "SHR",
    0x1D: "SAR",
    0x20: "KECCAK256",
    0x30: "ADDRESS",
    0x31: "BALANCE",
    0x32: "ORIGIN",
    0x33: "CALLER",
    0x34: "CALLVALUE",
    0x35: "CALLDATALOAD",
    0x36: "CALLDATASIZE",
    0x37: "CALLDATACOPY",
    0x38: "CODESIZE",
    0x39: "CODECOPY",
    0x3A: "GASPRICE",
    0x3B: "EXTCODESIZE",
    0x3C: "EXTCODECOPY",
    0x3D: "RETURNDATASIZE",
    0x3E: "RETURNDATACOPY",
    0x3F: "EXTCODEHASH",
    0x40: "BLOCKHASH",
    0x41: "COINBASE",
    0x42: "TIMESTAMP",
    0x43: "NUMBER",
    0x44: "PREVRANDAO",
    0x45: "GASLIMIT",
    0x46: "CHAINID",
    0x47: "SELFBALANCE",
    0x48: "BASEFEE",
    0x49: "BLOBHASH",
    0x4A: "BLOBBASEFEE",
    0x50: "POP",
    0x51: "MLOAD",
    0x52: "MSTORE",
    0x53: "MSTORE8",
    0x54: "SLOAD",
    0x55: "SSTORE",
    0x56: "JUMP",
    0x57: "JUMPI",
    0x58: "PC",
    0x59: "MSIZE",
    0x5A: "GAS",
    0x5B: "JUMPDEST",
    0x5C: "TLOAD",
    0x5D: "TSTORE",
    0x5E: "MCOPY",
    0x5F: "PUSH0",
    0xF0: "CREATE",
    0xF1: "CALL",
    0xF2: "CALLCODE",
    0xF3: "RETURN",
    0xF4: "DELEGATECALL",
    0xF5: "CREATE2",
    0xFA: "STATICCALL",
    0xFD: "REVERT",
    0xFE: "INVALID",
    0xFF: "SELFDESTRUCT",
}


FORBIDDEN = {
    "CALLCODE",
    "DELEGATECALL",
    "CREATE",
    "CREATE2",
    "SELFDESTRUCT",
    "CALLDATACOPY",
    "CODECOPY",
    "EXTCODECOPY",
}


NOXA_FRONTEND_URL = "https://fun.noxa.fi/assets/index-D55FF8Zq.js"
NOXA_FRONTEND_SHA256 = (
    "fc00836d58ee4e5a08a1bab68e8f5949e137eadd0fec78526a245f5317180411"
)
NOXA_LOCKER_CODEHASH = (
    "0x1cb00fd9946bc7db326a141b737c2e42262091c00025913c0ab58208381a2f1f"
)
NOXA_SOLC_METADATA = bytes.fromhex("a164736f6c634300081e")


def function_selector(signature: str) -> int:
    return int.from_bytes(keccak256(signature.encode())[:4], "big")


NOXA_LOCKER_SIGNATURES = (
    "collectFees(address)",
    "deployerTokens(address,uint256)",
    "factory()",
    "feeCollectors(address)",
    "feeRedirects(address)",
    "getLaunchedToken(address)",
    "initialize(address)",
    "lockPosition(address)",
    "onERC721Received(address,address,uint256,bytes)",
    "owner()",
    "protocolFeeRecipient()",
    "protocolFeeShare()",
    "renounceOwnership()",
    "setFeeCollector(address,bool)",
    "setFeeRedirect(address,address)",
    "setProtocolFeeRecipient(address)",
    "setProtocolFeeShare(uint256)",
    "transferOwnership(address)",
)

NOXA_TOKEN_DISPATCHERS = {
    int(value, 16)
    for value in (
        "06fdde03", "0861ac61", "089fe6aa", "095ea7b3", "12f16a07",
        "18160ddd", "23b872dd", "313ce567", "3de35b79", "536dac9b",
        "53cd512a", "665a11ca", "66a88d96", "70a08231", "7284e416",
        "791b98bc", "8036d590", "8c0b5e22", "95d89b41", "a9059cbb",
        "aa4bde28", "abb1dc44", "b8d8fbb4", "baed0765", "d00efb2f",
        "d5f39488", "dd62ed3e", "fb7f21eb", "ff8ea3e5",
    )
}


def _balanced_slice(raw: str, start: int, opening: str, closing: str) -> str:
    if start >= len(raw) or raw[start] != opening:
        raise EvmSemanticsError("frontend ABI opening delimiter is missing")
    depth = 0
    quote = ""
    escaped = False
    for index in range(start, len(raw)):
        character = raw[index]
        if quote:
            if escaped:
                escaped = False
            elif character == "\\":
                escaped = True
            elif character == quote:
                quote = ""
            continue
        if character in ("\"", "'"):
            quote = character
        elif character == opening:
            depth += 1
        elif character == closing:
            depth -= 1
            if depth == 0:
                return raw[start : index + 1]
    raise EvmSemanticsError("frontend ABI delimiter is unbalanced")


def _top_level_objects(array_source: str) -> Tuple[str, ...]:
    objects: List[str] = []
    index = 1
    while index < len(array_source) - 1:
        if array_source[index] in ", \n\r\t":
            index += 1
            continue
        if array_source[index] != "{":
            raise EvmSemanticsError("frontend ABI contains a non-object entry")
        item = _balanced_slice(array_source, index, "{", "}")
        objects.append(item)
        index += len(item)
    return tuple(objects)


def extract_noxa_locker_signatures(frontend_raw: bytes) -> Tuple[str, ...]:
    if hashlib.sha256(frontend_raw).hexdigest() != NOXA_FRONTEND_SHA256:
        raise EvmSemanticsError("NOXA frontend asset SHA-256 is not pinned")
    try:
        source = frontend_raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise EvmSemanticsError("NOXA frontend asset is not UTF-8") from exc
    marker = '_i=[{type:"constructor"'
    marker_index = source.find(marker)
    if marker_index < 0 or source.find(marker, marker_index + 1) >= 0:
        raise EvmSemanticsError("NOXA locker ABI marker is missing or duplicated")
    array_start = marker_index + len("_i=")
    array_source = _balanced_slice(source, array_start, "[", "]")
    signatures: List[str] = []
    for item in _top_level_objects(array_source):
        if not item.startswith('{type:"function"'):
            continue
        name_match = re.search(r'(?:^|[,\{])name:"([A-Za-z0-9_]+)"', item)
        inputs_marker = "inputs:["
        inputs_index = item.find(inputs_marker)
        if name_match is None or inputs_index < 0:
            raise EvmSemanticsError("NOXA locker function ABI is malformed")
        inputs = _balanced_slice(
            item, inputs_index + len("inputs:"), "[", "]"
        )
        types = re.findall(r'(?:^|[,\{])type:"([^\"]+)"', inputs)
        if any(value.startswith("tuple") for value in types):
            raise EvmSemanticsError("NOXA locker input tuple is unsupported")
        signatures.append("{}({})".format(name_match.group(1), ",".join(types)))
    if len(signatures) != len(set(signatures)):
        raise EvmSemanticsError("NOXA locker frontend ABI is duplicated")
    return tuple(sorted(signatures))


def _require_complete_executable(
    runtime_hex: str, analysis: Analysis
) -> None:
    instructions = decode(runtime_hex)
    unreachable = [
        instruction
        for instruction in instructions
        if instruction.pc not in set(analysis.reachable_pcs)
    ]
    unsafe_unreachable = [
        instruction
        for instruction in unreachable
        if instruction.name in FORBIDDEN
        or instruction.name in ("CALL", "STATICCALL", "SSTORE", "TSTORE")
    ]
    if unsafe_unreachable:
        raise EvmSemanticsError(
            "runtime contains an unproven external-call/storage/forbidden opcode"
        )


def analyze_all_entries(runtime_hex: str) -> Analysis:
    # Imported lazily to keep the shared instruction/value definitions in this
    # module without a module-import cycle.
    from .abstract_evm import analyze_all_entries_fixpoint

    return analyze_all_entries_fixpoint(runtime_hex)


def verify_noxa_locker_runtime(
    runtime_hex: str, frontend_raw: bytes
) -> Analysis:
    if keccak256_hex(runtime_hex).lower() != NOXA_LOCKER_CODEHASH:
        raise EvmSemanticsError("NOXA locker runtime codehash is not registered")
    _executable, metadata = _runtime_bytes(runtime_hex)
    if metadata != NOXA_SOLC_METADATA:
        raise EvmSemanticsError("NOXA locker compiler metadata is not solc 0.8.30")
    frontend_signatures = extract_noxa_locker_signatures(frontend_raw)
    if frontend_signatures != tuple(sorted(NOXA_LOCKER_SIGNATURES)):
        raise EvmSemanticsError("NOXA frontend locker ABI changed")
    analysis = analyze_all_entries(runtime_hex)
    _require_complete_executable(runtime_hex, analysis)
    expected_dispatcher = {
        function_selector(signature) for signature in NOXA_LOCKER_SIGNATURES
    }
    if set(analysis.dispatcher) != expected_dispatcher:
        raise EvmSemanticsError("NOXA runtime dispatcher contradicts frontend ABI")
    if analysis.forbidden_reachable:
        raise EvmSemanticsError("NOXA locker contains a forbidden reachable opcode")

    calls_by_pc: Dict[int, List[CallSite]] = {}
    for call in analysis.calls:
        calls_by_pc.setdefault(call.pc, []).append(call)
    expected_calls = {
        0x3D7: ("STATICCALL", 0x3CF28B5A),
        0x4A0: ("CALL", 0xFC6F7865),
        0x4DD: ("STATICCALL", 0x99FBAB88),
        0x5F8: ("CALL", 0xA9059CBB),
        0x63E: ("CALL", 0xA9059CBB),
        0x709: ("CALL", 0xA9059CBB),
        0x747: ("CALL", 0xA9059CBB),
        0xB17: ("STATICCALL", 0x3CF28B5A),
        0xB97: ("STATICCALL", 0x6352211E),
        0xE03: ("STATICCALL", 0x3CF28B5A),
        0xF52: ("STATICCALL", 0x3CF28B5A),
    }
    if set(calls_by_pc) != set(expected_calls):
        raise EvmSemanticsError("NOXA locker external-call sites changed")
    for pc, variants in calls_by_pc.items():
        opcode, selector = expected_calls[pc]
        if any(
            call.opcode != opcode or call.selector != selector
            for call in variants
        ):
            raise EvmSemanticsError("NOXA external-call selector is not fixed")

    rendered = {
        pc: {call.target.render() for call in variants}
        for pc, variants in calls_by_pc.items()
    }
    factory_targets = {0x3D7, 0xB17, 0xE03, 0xF52}
    if any(
        not all("sload(0x4)" in target for target in rendered[pc])
        for pc in factory_targets
    ):
        raise EvmSemanticsError("NOXA factory call target is not storage-slot 4")
    if not any("callreturn(0x3d7,0x60)" in value for value in rendered[0x4A0]):
        raise EvmSemanticsError("NOXA collect target is not factory-returned positionManager")
    if not any("callreturn(0x3d7,0x60)" in value for value in rendered[0x4DD]):
        raise EvmSemanticsError("NOXA positions target is not factory-returned positionManager")
    if not any("callreturn(0xb17,0x60)" in value for value in rendered[0xB97]):
        raise EvmSemanticsError("NOXA ownerOf target is not factory-returned positionManager")
    token_targets = {
        0x5F8: "callreturn(0x4dd,0x60)",
        0x63E: "callreturn(0x4dd,0x60)",
        0x709: "callreturn(0x4dd,0x40)",
        0x747: "callreturn(0x4dd,0x40)",
    }
    for pc, provenance in token_targets.items():
        targets = rendered[pc]
        if not any(provenance in value for value in targets) or any(
            value != "0x0" and provenance not in value for value in targets
        ):
            raise EvmSemanticsError(
                "NOXA ERC20 transfer target is not positions.token0/token1"
            )
    return analysis


def verify_noxa_token_runtime(
    runtime_hex: str, *, expected_codehash: str, expected_v3_factory: str
) -> Analysis:
    if keccak256_hex(runtime_hex).lower() != expected_codehash.lower():
        raise EvmSemanticsError("NOXA token runtime codehash binding is wrong")
    _executable, metadata = _runtime_bytes(runtime_hex)
    if metadata != NOXA_SOLC_METADATA:
        raise EvmSemanticsError("NOXA token compiler metadata is not solc 0.8.30")
    analysis = analyze_all_entries(runtime_hex)
    _require_complete_executable(runtime_hex, analysis)
    if set(analysis.dispatcher) != NOXA_TOKEN_DISPATCHERS:
        raise EvmSemanticsError("NOXA token dispatcher changed")
    if analysis.forbidden_reachable:
        raise EvmSemanticsError("NOXA token contains a forbidden reachable opcode")
    allowed_writers = {
        function_selector("approve(address,uint256)"),
        function_selector("transferFrom(address,address,uint256)"),
        function_selector("transfer(address,uint256)"),
    }
    if set(analysis.storage_writes) != allowed_writers:
        raise EvmSemanticsError("NOXA token exposes a non-ERC20 storage mutator")
    if any(call.opcode != "STATICCALL" or call.selector != 0x1698EE82 for call in analysis.calls):
        raise EvmSemanticsError("NOXA token external-call surface changed")
    expected_target = int(expected_v3_factory, 16)
    if any(const_value(call.target) != expected_target for call in analysis.calls):
        raise EvmSemanticsError("NOXA token getPool target is not the bound v3 factory")
    return analysis


def _runtime_bytes(runtime_hex: str) -> Tuple[bytes, bytes]:
    if not isinstance(runtime_hex, str) or not runtime_hex.startswith("0x"):
        raise EvmSemanticsError("runtime must be 0x-prefixed")
    try:
        raw = bytes.fromhex(runtime_hex[2:])
    except ValueError as exc:
        raise EvmSemanticsError("runtime is malformed hex") from exc
    if len(raw) >= 12:
        metadata_length = int.from_bytes(raw[-2:], "big")
        metadata_start = len(raw) - 2 - metadata_length
        metadata = raw[metadata_start:-2]
        # Solidity's minimal no-bytecode-hash trailer is the canonical CBOR map
        # {"solc": <3-byte version>}.  It is data, not executable bytecode.
        if (
            metadata_length == 10
            and metadata.startswith(bytes.fromhex("a164736f6c6343"))
            and len(metadata) == 10
            and metadata_start > 0
            and raw[metadata_start - 1] == 0xFE
        ):
            return raw[:metadata_start], metadata
    return raw, b""


def decode(runtime_hex: str) -> Tuple[Instruction, ...]:
    raw, _metadata = _runtime_bytes(runtime_hex)
    instructions: List[Instruction] = []
    pc = 0
    while pc < len(raw):
        opcode = raw[pc]
        if 0x60 <= opcode <= 0x7F:
            width = opcode - 0x5F
            end = pc + 1 + width
            if end > len(raw):
                raise EvmSemanticsError("truncated PUSH at pc {}".format(pc))
            instructions.append(
                Instruction(pc, opcode, "PUSH{}".format(width), raw[pc + 1 : end])
            )
            pc = end
            continue
        if 0x80 <= opcode <= 0x8F:
            name = "DUP{}".format(opcode - 0x7F)
        elif 0x90 <= opcode <= 0x9F:
            name = "SWAP{}".format(opcode - 0x8F)
        elif 0xA0 <= opcode <= 0xA4:
            name = "LOG{}".format(opcode - 0xA0)
        else:
            name = OPCODE_NAMES.get(opcode)
            if name is None:
                raise EvmSemanticsError(
                    "unsupported opcode 0x{:02x} at pc {}".format(opcode, pc)
                )
        instructions.append(Instruction(pc, opcode, name))
        pc += 1
    return tuple(instructions)


def _dispatcher(instructions: Sequence[Instruction]) -> Dict[int, int]:
    candidates: List[Tuple[int, int, int]] = []
    for index in range(len(instructions) - 3):
        push_selector = instructions[index]
        eq = instructions[index + 1]
        push_destination = instructions[index + 2]
        jumpi = instructions[index + 3]
        if (
            push_selector.name == "PUSH4"
            and eq.name == "EQ"
            and push_destination.name.startswith("PUSH")
            and jumpi.name == "JUMPI"
        ):
            candidates.append(
                (
                    int.from_bytes(push_selector.immediate, "big"),
                    int.from_bytes(push_destination.immediate, "big"),
                    jumpi.pc,
                )
            )
    if not candidates:
        raise EvmSemanticsError("runtime has no canonical selector dispatcher")

    # Solidity's external dispatcher is a prefix: every selector comparison
    # precedes the first function entry.  PUSH4/EQ/PUSH/JUMPI can also occur in
    # a function body and must never be mistaken for another external entry.
    # The lowest destination is the first function entry for the canonical
    # linear dispatcher emitted by the pinned compiler.
    first_entry = min(destination for _selector, destination, _pc in candidates)
    result: Dict[int, int] = {}
    for selector, destination, jump_pc in candidates:
        if jump_pc >= first_entry:
            continue
        if selector in result:
            raise EvmSemanticsError("dispatcher selector is duplicated")
        result[selector] = destination
    if not result:
        raise EvmSemanticsError("runtime has no prefix selector dispatcher")
    return result


def _signed(value: int) -> int:
    return value - UINT256 if value & (1 << 255) else value


def _symbol(kind: str, *args: Symbol) -> Symbol:
    if len(args) == 1 and kind in ("AND", "OR", "XOR"):
        return args[0]
    return Symbol(kind.lower(), tuple(args))


def _binary(name: str, first: Symbol, second: Symbol) -> Symbol:
    a = const_value(first)
    b = const_value(second)
    if a is not None and b is not None:
        if name == "ADD":
            return const(a + b)
        if name == "MUL":
            return const(a * b)
        if name == "SUB":
            return const(a - b)
        if name == "DIV":
            return const(0 if b == 0 else a // b)
        if name == "SDIV":
            if b == 0:
                return const(0)
            dividend, divisor = _signed(a), _signed(b)
            quotient = abs(dividend) // abs(divisor)
            return const(-quotient if (dividend < 0) != (divisor < 0) else quotient)
        if name == "MOD":
            return const(0 if b == 0 else a % b)
        if name == "SMOD":
            if b == 0:
                return const(0)
            av, bv = _signed(a), abs(_signed(b))
            return const(((-1 if av < 0 else 1) * (abs(av) % bv)))
        if name == "EXP":
            return const(pow(a, b, UINT256))
        if name == "LT":
            return const(int(a < b))
        if name == "GT":
            return const(int(a > b))
        if name == "SLT":
            return const(int(_signed(a) < _signed(b)))
        if name == "SGT":
            return const(int(_signed(a) > _signed(b)))
        if name == "EQ":
            return const(int(a == b))
        if name == "AND":
            return const(a & b)
        if name == "OR":
            return const(a | b)
        if name == "XOR":
            return const(a ^ b)
        if name == "BYTE":
            return const(0 if a >= 32 else (b >> (248 - 8 * a)) & 0xFF)
        if name == "SHL":
            return const(0 if a >= 256 else b << a)
        if name == "SHR":
            return const(0 if a >= 256 else b >> a)
        if name == "SAR":
            return const((-1 if _signed(b) < 0 else 0) if a >= 256 else _signed(b) >> a)
    if name == "AND":
        if a == UINT256 - 1:
            return second
        if b == UINT256 - 1:
            return first
        if a == 0 or b == 0:
            return const(0)
    if name == "OR":
        if a == 0:
            return second
        if b == 0:
            return first
    if name == "XOR":
        if a == 0:
            return second
        if b == 0:
            return first
    if name in ("ADD", "SUB") and b == 0:
        return first
    if name == "SUB" and first.kind == "add" and len(first.args) == 2:
        left, right = first.args
        if left == second:
            return right
        if right == second:
            return left
    if name == "MUL" and (a == 0 or b == 0):
        return const(0)
    if name == "MUL" and a == 1:
        return second
    if name == "MUL" and b == 1:
        return first
    return _symbol(name, first, second)


def _unary(name: str, value: Symbol) -> Symbol:
    number = const_value(value)
    if number is not None:
        if name == "ISZERO":
            return const(int(number == 0))
        if name == "NOT":
            return const(UINT256 - 1 - number)
    if name == "ISZERO" and value.kind == "iszero":
        return Symbol("truthy", value.args)
    return _symbol(name, value)


def _matches_dispatch_condition(condition: Symbol, selector: int) -> bool:
    if condition.kind != "eq" or len(condition.args) != 2:
        return False
    for constant, candidate in (
        (condition.args[0], condition.args[1]),
        (condition.args[1], condition.args[0]),
    ):
        if const_value(constant) != selector:
            continue
        if candidate.kind != "shr" or len(candidate.args) != 2:
            continue
        shift, loaded = candidate.args
        if const_value(shift) != 224 or not isinstance(loaded, Symbol):
            continue
        if loaded.kind != "calldataload" or len(loaded.args) != 1:
            continue
        if const_value(loaded.args[0]) == 0:
            return True
    return False


def _ternary(name: str, values: Sequence[Symbol]) -> Symbol:
    numbers = [const_value(value) for value in values]
    if all(value is not None for value in numbers):
        a, b, modulus = (int(value) for value in numbers)
        if modulus == 0:
            return const(0)
        return const((a + b) % modulus if name == "ADDMOD" else (a * b) % modulus)
    return Symbol(name.lower(), tuple(values))


@dataclass
class _State:
    pc: int
    stack: List[Symbol]
    memory: Dict[Any, Symbol]
    entry_selectors: frozenset[int] = frozenset()

    def clone(self, pc: int) -> "_State":
        return _State(
            pc,
            list(self.stack),
            dict(self.memory),
            self.entry_selectors,
        )


def _pop(state: _State, count: int = 1) -> List[Symbol]:
    if len(state.stack) < count:
        raise EvmSemanticsError("stack underflow at pc {}".format(state.pc))
    return [state.stack.pop() for _ in range(count)]


def _memory_selector(memory: Mapping[Any, Symbol], offset: Symbol, size: int) -> int:
    if size < 4:
        raise EvmSemanticsError("external call calldata is shorter than a selector")
    number_offset = const_value(offset)
    value = memory.get(number_offset if number_offset is not None else offset)
    number = const_value(value) if value is not None else None
    if number is None:
        raise EvmSemanticsError(
            "external call selector is unresolved at memory {}".format(offset.render())
        )
    return (number >> 224) & 0xFFFFFFFF


def _state_key(
    state: _State,
    jump_destinations: Set[int],
    instruction: Optional[Instruction] = None,
) -> Tuple[Any, ...]:
    del jump_destinations
    # States which have already reached a terminal opcode cannot influence
    # any later observable behaviour.  Keeping their complete (often very
    # large) symbolic memory in the key creates a path-explosion without
    # increasing precision.  Terminal operands are deliberately not part of
    # this reachability/call-surface proof: stack validity is checked before
    # termination below, while return/revert bytes cannot affect a later call.
    if instruction is not None:
        if instruction.name in ("STOP", "INVALID"):
            return (state.pc, instruction.name)
        if instruction.name in ("RETURN", "REVERT", "SELFDESTRUCT"):
            return (state.pc, instruction.name)
    memory = tuple(
        sorted(
            (
                offset.render() if isinstance(offset, Symbol) else "0x{:x}".format(offset),
                value,
            )
            for offset, value in state.memory.items()
        )
    )
    return (
        state.pc,
        tuple(state.stack),
        memory,
        tuple(sorted(state.entry_selectors)),
    )


def analyze(
    runtime_hex: str,
    *,
    maximum_states: int = 250_000,
    allowed_entry: Optional[int] = None,
) -> Analysis:
    instructions = decode(runtime_hex)
    by_pc = {instruction.pc: instruction for instruction in instructions}
    jump_destinations = {
        instruction.pc for instruction in instructions if instruction.name == "JUMPDEST"
    }
    dispatcher = _dispatcher(instructions)
    if (
        allowed_entry is not None
        and allowed_entry != -1
        and allowed_entry not in dispatcher
    ):
        raise EvmSemanticsError("requested dispatcher entry is absent")
    destination_selectors = {
        destination: selector for selector, destination in dispatcher.items()
    }
    for destination in dispatcher.values():
        if destination not in by_pc or by_pc[destination].name != "JUMPDEST":
            raise EvmSemanticsError("dispatcher destination is not JUMPDEST")

    queue: List[_State] = [_State(0, [], {})]
    seen: Set[Tuple[Any, ...]] = set()
    reachable: Set[int] = set()
    edges: Set[Tuple[int, int]] = set()
    calls: Dict[Tuple[Any, ...], CallSite] = {}
    forbidden: Set[Tuple[int, str]] = set()
    storage_writes: Dict[int, Set[int]] = {}
    validated_dispatch: Set[int] = set()
    states = 0
    pc_counts: Dict[int, int] = {}

    terminal = {"STOP", "RETURN", "REVERT", "INVALID", "SELFDESTRUCT"}
    binary = {
        "ADD", "MUL", "SUB", "DIV", "SDIV", "MOD", "SMOD", "EXP",
        "LT", "GT", "SLT", "SGT", "EQ", "AND", "OR", "XOR", "BYTE",
        "SHL", "SHR", "SAR",
    }
    zero_arg = {
        "ADDRESS", "ORIGIN", "CALLER", "CALLVALUE", "CALLDATASIZE",
        "CODESIZE", "GASPRICE", "RETURNDATASIZE", "COINBASE", "TIMESTAMP",
        "NUMBER", "PREVRANDAO", "GASLIMIT", "CHAINID", "SELFBALANCE",
        "BASEFEE", "BLOBBASEFEE", "MSIZE", "GAS",
    }

    while queue:
        state = queue.pop()
        instruction = by_pc.get(state.pc)
        key = _state_key(state, jump_destinations, instruction)
        if key in seen:
            continue
        seen.add(key)
        states += 1
        pc_counts[state.pc] = pc_counts.get(state.pc, 0) + 1
        if states > maximum_states:
            hottest = sorted(pc_counts.items(), key=lambda item: item[1], reverse=True)[:5]
            raise EvmSemanticsError(
                "symbolic state limit exceeded; hottest={}".format(hottest)
            )
        if instruction is None:
            raise EvmSemanticsError("control flow entered PUSH immediate data")
        reachable.add(instruction.pc)
        name = instruction.name
        if name in FORBIDDEN:
            forbidden.add((instruction.pc, name))

        next_pc = instruction.next_pc
        if name.startswith("PUSH"):
            state.stack.append(
                const(0 if name == "PUSH0" else int.from_bytes(instruction.immediate, "big"))
            )
        elif name.startswith("DUP"):
            depth = int(name[3:])
            if len(state.stack) < depth:
                raise EvmSemanticsError("DUP stack underflow at pc {}".format(state.pc))
            state.stack.append(state.stack[-depth])
        elif name.startswith("SWAP"):
            depth = int(name[4:])
            if len(state.stack) <= depth:
                raise EvmSemanticsError("SWAP stack underflow at pc {}".format(state.pc))
            state.stack[-1], state.stack[-1 - depth] = (
                state.stack[-1 - depth], state.stack[-1]
            )
        elif name == "POP":
            _pop(state)
        elif name == "JUMPDEST":
            pass
        elif name in binary:
            first, second = _pop(state, 2)
            state.stack.append(_binary(name, first, second))
        elif name in ("ADDMOD", "MULMOD"):
            state.stack.append(_ternary(name, _pop(state, 3)))
        elif name in ("ISZERO", "NOT"):
            state.stack.append(_unary(name, _pop(state)[0]))
        elif name == "SIGNEXTEND":
            first, second = _pop(state, 2)
            state.stack.append(_binary(name, first, second))
        elif name == "KECCAK256":
            offset, size = _pop(state, 2)
            state.stack.append(Symbol("keccak", (offset, size)))
        elif name in zero_arg:
            state.stack.append(Symbol(name.lower()))
        elif name == "PC":
            state.stack.append(const(instruction.pc))
        elif name == "CALLDATALOAD":
            state.stack.append(Symbol("calldataload", (_pop(state)[0],)))
        elif name == "BALANCE":
            state.stack.append(Symbol("balance", (_pop(state)[0],)))
        elif name == "EXTCODESIZE":
            state.stack.append(Symbol("extcodesize", (_pop(state)[0],)))
        elif name == "EXTCODEHASH":
            state.stack.append(Symbol("extcodehash", (_pop(state)[0],)))
        elif name == "BLOCKHASH":
            state.stack.append(Symbol("blockhash", (_pop(state)[0],)))
        elif name == "BLOBHASH":
            state.stack.append(Symbol("blobhash", (_pop(state)[0],)))
        elif name == "MLOAD":
            offset_symbol = _pop(state)[0]
            offset = const_value(offset_symbol)
            state.stack.append(
                state.memory.get(
                    offset if offset is not None else offset_symbol,
                    Symbol("mload", (offset_symbol,)),
                )
            )
        elif name == "MSTORE":
            offset_symbol, value = _pop(state, 2)
            offset = const_value(offset_symbol)
            state.memory[offset if offset is not None else offset_symbol] = value
        elif name == "MSTORE8":
            offset_symbol, value = _pop(state, 2)
            offset = const_value(offset_symbol)
            number = const_value(value)
            if number is None:
                raise EvmSemanticsError("dynamic MSTORE8 at pc {}".format(state.pc))
            state.memory[offset if offset is not None else offset_symbol] = const(
                (number & 0xFF) << 248
            )
        elif name == "SLOAD":
            state.stack.append(Symbol("sload", (_pop(state)[0],)))
        elif name == "SSTORE":
            _pop(state, 2)
            if not state.entry_selectors:
                raise EvmSemanticsError(
                    "reachable SSTORE is not attributed to a dispatcher entry"
                )
            for selector in state.entry_selectors:
                storage_writes.setdefault(selector, set()).add(instruction.pc)
        elif name == "TLOAD":
            state.stack.append(Symbol("tload", (_pop(state)[0],)))
        elif name == "TSTORE":
            _pop(state, 2)
        elif name == "RETURNDATACOPY":
            memory_offset, return_offset, size_symbol = _pop(state, 3)
            memory_number = const_value(memory_offset)
            size = const_value(size_symbol)
            if memory_number is None or size is None:
                # Conservatively forget memory. If execution continues to a
                # later external call, its selector must be reconstructed by
                # subsequent writes or that call will fail closed.
                state.memory = {}
                state.memory[
                    Symbol("returndata_range", (memory_offset, size_symbol))
                ] = UNKNOWN
                size = 0
                memory_number = 0
            for offset in range(memory_number, memory_number + size, 32):
                state.memory[offset] = Symbol(
                    "returndata", (return_offset, const(offset - memory_number))
                )
        elif name == "MCOPY":
            destination, source, length = _pop(state, 3)
            dst, src, size = map(const_value, (destination, source, length))
            if dst is None or src is None or size is None:
                raise EvmSemanticsError("dynamic MCOPY at pc {}".format(state.pc))
            copied = {
                dst + offset: state.memory.get(src + offset, UNKNOWN)
                for offset in range(0, size, 32)
            }
            state.memory.update(copied)
        elif name.startswith("LOG"):
            _pop(state, 2 + int(name[3:]))
        elif name in ("CALL", "STATICCALL"):
            if name == "CALL":
                gas, target, _value, input_offset, input_size, output_offset, output_size = _pop(state, 7)
            else:
                gas, target, input_offset, input_size, output_offset, output_size = _pop(state, 6)
            del gas
            in_offset = const_value(input_offset)
            in_size = const_value(input_size)
            out_offset = const_value(output_offset)
            out_size = const_value(output_size)
            if in_size is None or out_size is None:
                raise EvmSemanticsError(
                    "external call memory range is unresolved at pc {}: in={} size={} out={} outsize={}".format(
                        state.pc,
                        input_offset.render(),
                        input_size.render(),
                        output_offset.render(),
                        output_size.render(),
                    )
                )
            input_base = const(int(in_offset)) if in_offset is not None else input_offset
            output_base = const(int(out_offset)) if out_offset is not None else output_offset
            selector = _memory_selector(state.memory, input_base, int(in_size))
            call = CallSite(
                instruction.pc,
                name,
                target,
                selector,
                input_base,
                int(in_size),
                output_base,
                int(out_size),
                tuple(sorted(state.entry_selectors)),
            )
            calls[
                (
                    call.pc,
                    call.opcode,
                    call.target.render(),
                    call.selector,
                    call.entry_selectors,
                )
            ] = call
            for offset in range(0, int(out_size), 32):
                memory_key_symbol = (
                    output_base
                    if offset == 0
                    else _binary("ADD", output_base, const(offset))
                )
                memory_key_number = const_value(memory_key_symbol)
                state.memory[
                    memory_key_number
                    if memory_key_number is not None
                    else memory_key_symbol
                ] = Symbol("callreturn", (const(instruction.pc), const(offset)))
            state.stack.append(Symbol("callsuccess", (const(instruction.pc),)))
        elif name == "JUMP":
            target = const_value(_pop(state)[0])
            if target is None or target not in by_pc or by_pc[target].name != "JUMPDEST":
                raise EvmSemanticsError("unresolved JUMP at pc {}".format(state.pc))
            edges.add((state.pc, target))
            queue.append(state.clone(target))
            continue
        elif name == "JUMPI":
            target_symbol, condition = _pop(state, 2)
            target = const_value(target_symbol)
            if target is None or target not in by_pc or by_pc[target].name != "JUMPDEST":
                raise EvmSemanticsError("unresolved JUMPI at pc {}".format(state.pc))
            condition_value = const_value(condition)
            dispatcher_selector = destination_selectors.get(target)
            canonical_dispatch = (
                dispatcher_selector is not None
                and not state.entry_selectors
                and _matches_dispatch_condition(condition, dispatcher_selector)
            )
            if canonical_dispatch:
                validated_dispatch.add(dispatcher_selector)
                if allowed_entry is not None:
                    if dispatcher_selector == allowed_entry:
                        target_state = state.clone(target)
                        target_state.entry_selectors = frozenset(
                            (dispatcher_selector,)
                        )
                        edges.add((state.pc, target))
                        queue.append(target_state)
                        continue
                    edges.add((state.pc, next_pc))
                    queue.append(state.clone(next_pc))
                    continue
            if condition_value != 0:
                edges.add((state.pc, target))
                target_state = state.clone(target)
                if canonical_dispatch:
                    target_state.entry_selectors = frozenset(
                        (dispatcher_selector,)
                    )
                queue.append(target_state)
            if condition_value is None or condition_value == 0:
                edges.add((state.pc, next_pc))
                queue.append(state.clone(next_pc))
            continue
        elif name in terminal:
            if name in ("RETURN", "REVERT"):
                _pop(state, 2)
            elif name == "SELFDESTRUCT":
                _pop(state)
            continue
        elif name in FORBIDDEN:
            # The precise stack effect is deliberately irrelevant: any
            # reachable occurrence invalidates the proof.
            continue
        else:
            raise EvmSemanticsError(
                "unhandled opcode {} at pc {}".format(name, state.pc)
            )

        if next_pc not in by_pc:
            raise EvmSemanticsError("control flow falls off runtime at pc {}".format(state.pc))
        edges.add((state.pc, next_pc))
        state.pc = next_pc
        queue.append(state)

    expected_selectors = (
        set()
        if allowed_entry == -1
        else {allowed_entry}
        if allowed_entry is not None
        else set(dispatcher)
    )
    expected_destinations = {dispatcher[item] for item in expected_selectors}
    reached_destinations = expected_destinations & reachable
    if reached_destinations != expected_destinations:
        raise EvmSemanticsError("not every dispatcher function is reachable")
    if not expected_selectors.issubset(validated_dispatch):
        raise EvmSemanticsError(
            "dispatcher PUSH4 sequence is not calldata-selector constrained"
        )
    return Analysis(
        runtime_length=(len(runtime_hex) - 2) // 2,
        instruction_count=len(instructions),
        reachable_pcs=tuple(sorted(reachable)),
        resolved_jump_edges=tuple(sorted(edges)),
        dispatcher=dict(sorted(dispatcher.items())),
        calls=tuple(sorted(calls.values(), key=lambda item: (item.pc, item.opcode, item.target.render()))),
        forbidden_reachable=tuple(sorted(forbidden)),
        storage_writes={
            selector: tuple(sorted(pcs))
            for selector, pcs in sorted(storage_writes.items())
        },
    )
