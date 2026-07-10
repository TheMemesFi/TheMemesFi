"""Convergent, fail-closed EVM abstract interpretation.

The admission scanner only needs a small proof surface: complete CFG
reachability, dispatcher attribution, persistent writes, and external-call
targets/selectors.  This module deliberately over-approximates every branch
and joins states at ``(pc, stack-height, entry-selector)``.  Values are finite
sets of constants/provenance expressions; an overflow becomes TOP and can
never be used as a jump target or external-call fact.

Memory is byte-accurate for concrete addresses.  That is slightly stronger
than an aligned-word model and is important for Solidity ABI buffers, whose
arguments are commonly written at ``base + 4``.  Dynamic-address writes taint
the whole memory state; a later external call then fails closed.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, FrozenSet, Iterable, List, Mapping, Optional, Sequence, Set, Tuple

from .evm_semantics import (
    Analysis,
    CallSite,
    EvmSemanticsError,
    FORBIDDEN,
    Instruction,
    Symbol,
    UINT256,
    _binary,
    _dispatcher,
    _runtime_bytes,
    _ternary,
    _unary,
    const,
    const_value,
    decode,
)


MAX_VALUE_ALTERNATIVES = 32
MAX_SYMBOL_NODES = 96


@dataclass(frozen=True)
class AbstractValue:
    """A finite may-set. ``values is None`` is TOP/unknown."""

    values: Optional[FrozenSet[Symbol]]

    @classmethod
    def top(cls) -> "AbstractValue":
        return cls(None)

    @classmethod
    def one(cls, value: Symbol) -> "AbstractValue":
        return cls(frozenset((value,)))

    @classmethod
    def constant(cls, value: int) -> "AbstractValue":
        return cls.one(const(value))

    @property
    def is_top(self) -> bool:
        return self.values is None


TOP = AbstractValue.top()


def _symbol_nodes(value: Symbol) -> int:
    total = 1
    pending = list(value.args)
    while pending:
        item = pending.pop()
        if isinstance(item, Symbol):
            total += 1
            if total > MAX_SYMBOL_NODES:
                return total
            pending.extend(item.args)
    return total


def _finite(values: Iterable[Symbol]) -> AbstractValue:
    result: Set[Symbol] = set()
    for value in values:
        if value.kind == "unknown" or _symbol_nodes(value) > MAX_SYMBOL_NODES:
            return TOP
        result.add(value)
        if len(result) > MAX_VALUE_ALTERNATIVES:
            return TOP
    return AbstractValue(frozenset(result))


def _join_value(left: AbstractValue, right: AbstractValue) -> AbstractValue:
    if left.is_top or right.is_top:
        return TOP
    assert left.values is not None and right.values is not None
    return _finite((*left.values, *right.values))


def _single_constant(value: AbstractValue) -> Optional[int]:
    if value.values is None or len(value.values) != 1:
        return None
    return const_value(next(iter(value.values)))


def _constant_set(value: AbstractValue) -> Optional[Set[int]]:
    if value.values is None:
        return None
    result: Set[int] = set()
    for item in value.values:
        number = const_value(item)
        if number is None:
            return None
        result.add(number)
    return result


def _lift_unary(name: str, value: AbstractValue) -> AbstractValue:
    if value.values is None:
        return TOP
    return _finite(_unary(name, item) for item in value.values)


def _binary_symbol(name: str, first: Symbol, second: Symbol) -> Symbol:
    # A selector-specialised calldata word is intentionally opaque except for
    # the compiler's canonical SHR(224, calldataload(0)).
    if (
        name == "SHR"
        and const_value(first) == 224
        and second.kind == "calldata_word0"
    ):
        return const(int(second.args[0]))
    if name == "EQ" and first == second:
        return const(1)
    if name == "SUB" and first == second:
        return const(0)
    return _binary(name, first, second)


def _lift_binary(
    name: str, first: AbstractValue, second: AbstractValue
) -> AbstractValue:
    if first.values is None or second.values is None:
        # TOP can still be annihilated by a few EVM identities.
        first_number = _single_constant(first)
        second_number = _single_constant(second)
        if name in ("AND", "MUL") and (first_number == 0 or second_number == 0):
            return AbstractValue.constant(0)
        return TOP
    if len(first.values) * len(second.values) > MAX_VALUE_ALTERNATIVES:
        return TOP
    return _finite(
        _binary_symbol(name, a, b)
        for a in first.values
        for b in second.values
    )


def _lift_ternary(name: str, values: Sequence[AbstractValue]) -> AbstractValue:
    if any(value.values is None for value in values):
        return TOP
    assert all(value.values is not None for value in values)
    count = 1
    for value in values:
        assert value.values is not None
        count *= len(value.values)
    if count > MAX_VALUE_ALTERNATIVES:
        return TOP
    result: List[Symbol] = []
    assert values[0].values is not None
    assert values[1].values is not None
    assert values[2].values is not None
    for first in values[0].values:
        for second in values[1].values:
            for third in values[2].values:
                result.append(_ternary(name, (first, second, third)))
    return _finite(result)


def _byte_of(value: Symbol, index: int) -> Symbol:
    number = const_value(value)
    if number is not None:
        return const((number >> (248 - 8 * index)) & 0xFF)
    return Symbol("byteof", (value, index))


@dataclass
class AbstractState:
    pc: int
    stack: List[AbstractValue]
    memory: Dict[int, AbstractValue]
    memory_tainted: bool
    entry_selector: int
    bounds: Dict[Symbol, Tuple[int, int]]
    last_call: Optional[int]

    def clone(self, pc: int) -> "AbstractState":
        return AbstractState(
            pc,
            list(self.stack),
            dict(self.memory),
            self.memory_tainted,
            self.entry_selector,
            dict(self.bounds),
            self.last_call,
        )


def _pop(state: AbstractState, count: int = 1) -> List[AbstractValue]:
    if len(state.stack) < count:
        raise EvmSemanticsError(
            "abstract stack underflow at pc 0x{:x}".format(state.pc)
        )
    return [state.stack.pop() for _ in range(count)]


def _join_state(old: AbstractState, new: AbstractState) -> Tuple[AbstractState, bool]:
    if (
        old.pc != new.pc
        or old.entry_selector != new.entry_selector
        or len(old.stack) != len(new.stack)
    ):
        raise EvmSemanticsError("abstract state join key mismatch")
    stack = [_join_value(a, b) for a, b in zip(old.stack, new.stack)]
    memory: Dict[int, AbstractValue] = {}
    for address in set(old.memory) | set(new.memory):
        # Missing on one incoming path is deliberately UNKNOWN.  This avoids
        # treating a path-local ABI write as if it were globally established.
        if address not in old.memory or address not in new.memory:
            memory[address] = TOP
        else:
            memory[address] = _join_value(old.memory[address], new.memory[address])
    tainted = old.memory_tainted or new.memory_tainted
    bounds: Dict[Symbol, Tuple[int, int]] = {}
    for symbol in set(old.bounds) & set(new.bounds):
        left = old.bounds[symbol]
        right = new.bounds[symbol]
        combined = (min(left[0], right[0]), max(left[1], right[1]))
        if combined != (0, UINT256 - 1):
            bounds[symbol] = combined
    last_call = old.last_call if old.last_call == new.last_call else None
    merged = AbstractState(
        old.pc,
        stack,
        memory,
        tainted,
        old.entry_selector,
        bounds,
        last_call,
    )
    changed = (
        merged.stack != old.stack
        or merged.memory != old.memory
        or merged.memory_tainted != old.memory_tainted
        or merged.bounds != old.bounds
        or merged.last_call != old.last_call
    )
    return merged, changed


def _write_word(state: AbstractState, offset: AbstractValue, value: AbstractValue) -> None:
    address = _single_constant(offset)
    if address is None:
        state.memory_tainted = True
        return
    if value.values is None:
        byte_values = [TOP] * 32
    else:
        byte_values = [
            _finite(_byte_of(item, index) for item in value.values)
            for index in range(32)
        ]
    for index, byte in enumerate(byte_values):
        state.memory[address + index] = byte


def _write_byte(state: AbstractState, offset: AbstractValue, value: AbstractValue) -> None:
    address = _single_constant(offset)
    if address is None:
        state.memory_tainted = True
        return
    if value.values is None:
        state.memory[address] = TOP
    else:
        state.memory[address] = _finite(_byte_of(item, 31) for item in value.values)


def _load_word(state: AbstractState, offset: AbstractValue) -> AbstractValue:
    address = _single_constant(offset)
    if address is None or state.memory_tainted:
        return TOP
    bytes_ = [state.memory.get(address + index) for index in range(32)]
    if any(value is None or value.values is None for value in bytes_):
        return TOP
    assert all(value is not None and value.values is not None for value in bytes_)
    singleton = [next(iter(value.values)) if len(value.values) == 1 else None for value in bytes_]  # type: ignore[union-attr]
    if any(value is None for value in singleton):
        return TOP
    concrete = [const_value(value) for value in singleton]  # type: ignore[arg-type]
    if all(value is not None for value in concrete):
        number = 0
        for byte in concrete:
            number = (number << 8) | int(byte)
        return AbstractValue.constant(number)
    first = singleton[0]
    if (
        isinstance(first, Symbol)
        and first.kind == "byteof"
        and all(
            isinstance(value, Symbol)
            and value.kind == "byteof"
            and value.args[0] == first.args[0]
            and value.args[1] == index
            for index, value in enumerate(singleton)
        )
    ):
        return AbstractValue.one(first.args[0])
    return TOP


def _read_selectors(state: AbstractState, offset: AbstractValue, size: int) -> Set[int]:
    address = _single_constant(offset)
    if address is None or size < 4 or state.memory_tainted:
        raise EvmSemanticsError(
            "external-call memory is dynamic or tainted at pc 0x{:x}".format(state.pc)
        )
    byte_options: List[Set[int]] = []
    for index in range(4):
        byte = state.memory.get(address + index)
        numbers = _constant_set(byte) if byte is not None else None
        if numbers is None or not numbers or any(number > 0xFF for number in numbers):
            raise EvmSemanticsError(
                "external-call selector byte is UNKNOWN at pc 0x{:x}".format(state.pc)
            )
        byte_options.append(numbers)
    selectors = {0}
    for numbers in byte_options:
        selectors = {
            (prefix << 8) | number
            for prefix in selectors
            for number in numbers
        }
        if len(selectors) > MAX_VALUE_ALTERNATIVES:
            raise EvmSemanticsError(
                "external-call selector alternatives overflow at pc 0x{:x}".format(
                    state.pc
                )
            )
    return selectors


_BOOLEAN_SYMBOLS = {
    "callsuccess",
    "eq",
    "lt",
    "gt",
    "slt",
    "sgt",
    "iszero",
    "truthy",
}


def _interval(
    value: Symbol,
    bounds: Mapping[Symbol, Tuple[int, int]],
    *,
    depth: int = 0,
) -> Optional[Tuple[int, int]]:
    if depth > 32:
        return None
    number = const_value(value)
    if number is not None:
        return (number, number)
    if value in bounds:
        return bounds[value]
    if value.kind == "returndatasize":
        return (0, UINT256 - 1)
    if len(value.args) != 2 or not all(
        isinstance(argument, Symbol) for argument in value.args
    ):
        return None
    first = _interval(value.args[0], bounds, depth=depth + 1)
    second = _interval(value.args[1], bounds, depth=depth + 1)
    if first is None or second is None:
        return None
    if value.kind == "add":
        lower = first[0] + second[0]
        upper = first[1] + second[1]
        return (lower, upper) if upper < UINT256 else None
    if value.kind == "sub":
        if first[0] < second[1]:
            return None
        return (first[0] - second[1], first[1] - second[0])
    if value.kind == "and":
        first_number = const_value(value.args[0])
        second_number = const_value(value.args[1])
        mask = first_number if first_number is not None else second_number
        operand = second if first_number is not None else first
        if mask == UINT256 - 32:
            return (max(0, operand[0] - 31), operand[1])
        if mask is not None:
            return (0, min(mask, operand[1]))
    return None


def _resolve_predicate(
    value: AbstractValue, bounds: Mapping[Symbol, Tuple[int, int]]
) -> AbstractValue:
    if value.values is None:
        return value
    resolved: List[Symbol] = []
    for predicate in value.values:
        if predicate.kind == "iszero" and len(predicate.args) == 1 and isinstance(predicate.args[0], Symbol):
            interval = _interval(predicate.args[0], bounds)
            if interval is not None and interval[0] > 0:
                resolved.append(const(0))
                continue
            if interval == (0, 0):
                resolved.append(const(1))
                continue
        if predicate.kind in ("lt", "gt", "slt", "sgt") and len(predicate.args) == 2:
            left, right = predicate.args
            if isinstance(left, Symbol) and isinstance(right, Symbol):
                first = _interval(left, bounds)
                second = _interval(right, bounds)
                if first is not None and second is not None:
                    comparison_kind = predicate.kind
                    if predicate.kind in ("slt", "sgt"):
                        sign_bit = 1 << 255

                        def signed_region(
                            interval: Tuple[int, int]
                        ) -> Optional[Tuple[int, int]]:
                            if interval[1] < sign_bit:
                                return interval
                            if interval[0] >= sign_bit:
                                return (
                                    interval[0] - UINT256,
                                    interval[1] - UINT256,
                                )
                            return None

                        signed_first = signed_region(first)
                        signed_second = signed_region(second)
                        if signed_first is None or signed_second is None:
                            resolved.append(predicate)
                            continue
                        first, second = signed_first, signed_second
                        comparison_kind = "lt" if predicate.kind == "slt" else "gt"
                    if comparison_kind == "lt":
                        if first[1] < second[0]:
                            resolved.append(const(1))
                            continue
                        if first[0] >= second[1]:
                            resolved.append(const(0))
                            continue
                    else:
                        if first[0] > second[1]:
                            resolved.append(const(1))
                            continue
                        if first[1] <= second[0]:
                            resolved.append(const(0))
                            continue
        resolved.append(predicate)
    return _finite(resolved)


def _tighten_bound(
    state: AbstractState,
    symbol: Symbol,
    lower: int,
    upper: int,
) -> None:
    old = state.bounds.get(symbol, (0, UINT256 - 1))
    state.bounds[symbol] = (max(old[0], lower), min(old[1], upper))


def _refine_comparison(
    state: AbstractState, predicate: Symbol, *, truthy: bool
) -> None:
    if predicate.kind not in ("lt", "gt") or len(predicate.args) != 2:
        return
    left, right = predicate.args
    if not isinstance(left, Symbol) or not isinstance(right, Symbol):
        return
    left_number = const_value(left)
    right_number = const_value(right)
    if left_number is not None and right.kind == "returndatasize":
        if predicate.kind == "gt":
            if truthy and left_number > 0:
                _tighten_bound(state, right, 0, left_number - 1)
            elif not truthy:
                _tighten_bound(state, right, left_number, UINT256 - 1)
        elif predicate.kind == "lt":
            if truthy:
                _tighten_bound(state, right, left_number + 1, UINT256 - 1)
            elif not truthy:
                _tighten_bound(state, right, 0, left_number)
    elif right_number is not None and left.kind == "returndatasize":
        if predicate.kind == "lt":
            if truthy and right_number > 0:
                _tighten_bound(state, left, 0, right_number - 1)
            elif not truthy:
                _tighten_bound(state, left, right_number, UINT256 - 1)
        elif predicate.kind == "gt":
            if truthy:
                _tighten_bound(state, left, right_number + 1, UINT256 - 1)
            elif not truthy:
                _tighten_bound(state, left, 0, right_number)


def _replace_symbol(value: Symbol, needle: Symbol, replacement: Symbol) -> Symbol:
    if value == needle:
        return replacement
    changed = False
    args: List[object] = []
    for argument in value.args:
        if isinstance(argument, Symbol):
            updated = _replace_symbol(argument, needle, replacement)
            changed = changed or updated != argument
            args.append(updated)
        else:
            args.append(argument)
    return Symbol(value.kind, tuple(args)) if changed else value


def _replace_abstract(
    value: AbstractValue, needle: Symbol, replacement: Symbol
) -> AbstractValue:
    if value.values is None:
        return value
    return _finite(
        _replace_symbol(item, needle, replacement) for item in value.values
    )


def _refine_condition(
    state: AbstractState, condition: AbstractValue, *, truthy: bool
) -> None:
    """Propagate a branch fact through duplicated boolean stack values.

    Solidity commonly emits ``DUP; ISZERO; JUMPI; ...; JUMPI`` around a call.
    Without carrying the first branch fact, the second JUMPI invents an
    impossible call-failed-but-continued path.  EVM comparisons and call
    success flags are booleans, so replacing the duplicated predicate by 0/1
    is exact, not an optimistic assumption.
    """

    if condition.values is None or len(condition.values) != 1:
        return
    predicate = next(iter(condition.values))
    comparison = predicate
    comparison_truth = truthy
    if (
        predicate.kind == "iszero"
        and len(predicate.args) == 1
        and isinstance(predicate.args[0], Symbol)
    ):
        comparison = predicate.args[0]
        comparison_truth = not truthy
    _refine_comparison(state, comparison, truthy=comparison_truth)
    facts: List[Tuple[Symbol, Symbol]] = []
    if predicate.kind in _BOOLEAN_SYMBOLS:
        facts.append((predicate, const(1 if truthy else 0)))
    if (
        predicate.kind == "iszero"
        and len(predicate.args) == 1
        and isinstance(predicate.args[0], Symbol)
        and predicate.args[0].kind in _BOOLEAN_SYMBOLS
    ):
        inner = predicate.args[0]
        facts.append((inner, const(0 if truthy else 1)))
    for needle, replacement in facts:
        state.stack = [
            _replace_abstract(value, needle, replacement) for value in state.stack
        ]
        state.memory = {
            address: _replace_abstract(value, needle, replacement)
            for address, value in state.memory.items()
        }


def _write_call_output(
    state: AbstractState, pc: int, offset: AbstractValue, size: int
) -> None:
    address = _single_constant(offset)
    if address is None:
        state.memory_tainted = True
        return
    for relative in range(0, size, 32):
        word_size = min(32, size - relative)
        source = Symbol("callreturn", (const(pc), const(relative)))
        for index in range(word_size):
            state.memory[address + relative + index] = AbstractValue.one(
                _byte_of(source, index)
            )


@dataclass(frozen=True)
class EntryResult:
    reachable: Tuple[int, ...]
    edges: Tuple[Tuple[int, int], ...]
    calls: Tuple[CallSite, ...]
    storage_writes: Tuple[int, ...]
    external_call_pcs: Tuple[int, ...]


def analyze_entry_fixpoint(
    runtime_hex: str,
    *,
    entry_selector: int,
    entry_destination: Optional[int],
    calldata_selector: Optional[int] = None,
    track_memory: bool = True,
    maximum_updates: int = 1_000_000,
) -> EntryResult:
    instructions = decode(runtime_hex)
    by_pc = {instruction.pc: instruction for instruction in instructions}
    jump_destinations = {
        instruction.pc for instruction in instructions if instruction.name == "JUMPDEST"
    }
    initial_selector = (
        calldata_selector
        if calldata_selector is not None
        else entry_selector
        if entry_selector >= 0
        else None
    )
    if initial_selector is None or not 0 <= initial_selector <= 0xFFFFFFFF:
        raise EvmSemanticsError("concrete calldata selector is required")
    if entry_selector >= 0 and entry_destination not in jump_destinations:
        raise EvmSemanticsError("dispatcher destination is not JUMPDEST")

    # Solidity internal functions pass their return PC on the EVM stack.  A
    # small bounded context made only from finite JUMPDEST constants prevents
    # unrelated helper invocations (for example four different ABI fields)
    # from losing their return/data correlation.  This is still a finite
    # fixpoint domain; arbitrary data values are *not* added to the key.
    def context_key(state: AbstractState) -> Tuple[Tuple[int, ...], ...]:
        context: List[Tuple[int, ...]] = []
        for value in state.stack:
            constants = _constant_set(value)
            if constants and constants.issubset(jump_destinations):
                context.append(tuple(sorted(constants)))
            else:
                context.append(())
        return tuple(context)

    states: Dict[Tuple[object, ...], AbstractState] = {}
    pending: List[Tuple[object, ...]] = []

    def enqueue(state: AbstractState) -> None:
        key = (
            state.pc,
            len(state.stack),
            state.entry_selector,
            context_key(state),
            tuple(
                sorted(
                    (symbol.render(), lower, upper)
                    for symbol, (lower, upper) in state.bounds.items()
                )
            ),
            state.last_call,
        )
        previous = states.get(key)
        if previous is None:
            states[key] = state
            pending.append(key)
            return
        merged, changed = _join_state(previous, state)
        if changed:
            states[key] = merged
            pending.append(key)

    enqueue(AbstractState(0, [], {}, False, entry_selector, {}, None))
    reachable: Set[int] = set()
    edges: Set[Tuple[int, int]] = set()
    calls: Dict[Tuple[object, ...], CallSite] = {}
    external_call_pcs: Set[int] = set()
    writes: Set[int] = set()
    updates = 0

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

    while pending:
        key = pending.pop()
        original = states[key]
        state = original.clone(original.pc)
        updates += 1
        if updates > maximum_updates:
            raise EvmSemanticsError("abstract fixpoint update limit exceeded")
        instruction = by_pc.get(state.pc)
        if instruction is None:
            raise EvmSemanticsError("abstract CFG entered PUSH immediate data")
        reachable.add(state.pc)
        name = instruction.name
        next_pc = instruction.next_pc

        if name.startswith("PUSH"):
            state.stack.append(
                AbstractValue.constant(
                    0 if name == "PUSH0" else int.from_bytes(instruction.immediate, "big")
                )
            )
        elif name.startswith("DUP"):
            depth = int(name[3:])
            if len(state.stack) < depth:
                raise EvmSemanticsError("abstract DUP underflow")
            state.stack.append(state.stack[-depth])
        elif name.startswith("SWAP"):
            depth = int(name[4:])
            if len(state.stack) <= depth:
                raise EvmSemanticsError("abstract SWAP underflow")
            state.stack[-1], state.stack[-1 - depth] = (
                state.stack[-1 - depth], state.stack[-1]
            )
        elif name == "POP":
            _pop(state)
        elif name == "JUMPDEST":
            pass
        elif name in binary:
            first, second = _pop(state, 2)
            state.stack.append(_lift_binary(name, first, second))
        elif name in ("ADDMOD", "MULMOD"):
            state.stack.append(_lift_ternary(name, _pop(state, 3)))
        elif name in ("ISZERO", "NOT"):
            state.stack.append(_lift_unary(name, _pop(state)[0]))
        elif name == "SIGNEXTEND":
            first, second = _pop(state, 2)
            state.stack.append(_lift_binary(name, first, second))
        elif name == "KECCAK256":
            offset, size = _pop(state, 2)
            if offset.values is None or size.values is None:
                state.stack.append(TOP)
            else:
                state.stack.append(
                    _finite(
                        Symbol("keccak", (a, b))
                        for a in offset.values
                        for b in size.values
                    )
                )
        elif name in zero_arg:
            if name == "RETURNDATASIZE":
                if state.last_call is None:
                    state.stack.append(AbstractValue.constant(0))
                else:
                    state.stack.append(
                        AbstractValue.one(
                            Symbol("returndatasize", (state.last_call,))
                        )
                    )
            else:
                state.stack.append(AbstractValue.one(Symbol(name.lower())))
        elif name == "PC":
            state.stack.append(AbstractValue.constant(instruction.pc))
        elif name == "CALLDATALOAD":
            offset = _pop(state)[0]
            if _single_constant(offset) == 0:
                state.stack.append(
                    AbstractValue.one(Symbol("calldata_word0", (initial_selector,)))
                )
            else:
                state.stack.append(TOP)
        elif name in ("BALANCE", "EXTCODESIZE", "EXTCODEHASH", "BLOCKHASH", "BLOBHASH"):
            argument = _pop(state)[0]
            if argument.values is None:
                state.stack.append(TOP)
            else:
                state.stack.append(
                    _finite(Symbol(name.lower(), (item,)) for item in argument.values)
                )
        elif name == "MLOAD":
            load_offset = _pop(state)[0]
            loaded_value = _load_word(state, load_offset) if track_memory else TOP
            state.stack.append(loaded_value)
        elif name == "MSTORE":
            offset, value = _pop(state, 2)
            if track_memory:
                _write_word(state, offset, value)
        elif name == "MSTORE8":
            offset, value = _pop(state, 2)
            if track_memory:
                _write_byte(state, offset, value)
        elif name == "SLOAD":
            slot = _pop(state)[0]
            if slot.values is None:
                state.stack.append(TOP)
            else:
                state.stack.append(
                    _finite(Symbol("sload", (item,)) for item in slot.values)
                )
        elif name == "SSTORE":
            _pop(state, 2)
            writes.add(instruction.pc)
        elif name == "TLOAD":
            _pop(state)
            state.stack.append(TOP)
        elif name == "TSTORE":
            _pop(state, 2)
        elif name == "RETURNDATACOPY":
            memory_offset, return_offset, size = _pop(state, 3)
            address = _single_constant(memory_offset)
            return_start = _single_constant(return_offset)
            length = _single_constant(size)
            if address is None or return_start is None or length is None:
                if track_memory:
                    state.memory_tainted = True
            elif track_memory:
                for index in range(length):
                    state.memory[address + index] = AbstractValue.one(
                        Symbol("returndata_byte", (return_start + index,))
                    )
        elif name == "MCOPY":
            destination, source, length = _pop(state, 3)
            dst = _single_constant(destination)
            src = _single_constant(source)
            size = _single_constant(length)
            if dst is None or src is None or size is None:
                if track_memory:
                    state.memory_tainted = True
            elif track_memory:
                copied = {
                    dst + index: state.memory.get(src + index, TOP)
                    for index in range(size)
                }
                state.memory.update(copied)
        elif name.startswith("LOG"):
            _pop(state, 2 + int(name[3:]))
        elif name in ("CALL", "STATICCALL"):
            external_call_pcs.add(instruction.pc)
            if track_memory and state.memory_tainted:
                raise EvmSemanticsError(
                    "tainted memory reaches external call at pc 0x{:x}".format(state.pc)
                )
            if name == "CALL":
                gas, target, value, input_offset, input_size, output_offset, output_size = _pop(state, 7)
                if track_memory and _constant_set(value) != {0}:
                    raise EvmSemanticsError(
                        "CALL value is not provably zero at pc 0x{:x}".format(state.pc)
                    )
            else:
                gas, target, input_offset, input_size, output_offset, output_size = _pop(state, 6)
            del gas
            if not track_memory:
                state.last_call = instruction.pc
                state.stack.append(
                    AbstractValue.one(Symbol("callsuccess", (const(instruction.pc),)))
                )
                # The surface pass intentionally proves only reachability.
                # Full value/memory semantics are rerun for every entry that
                # reaches an external call.
                if next_pc not in by_pc:
                    raise EvmSemanticsError("abstract CFG falls off runtime")
                edges.add((state.pc, next_pc))
                state.pc = next_pc
                enqueue(state)
                continue
            in_size_values = _constant_set(input_size)
            out_size_values = _constant_set(output_size)
            if (
                in_size_values is None
                or len(in_size_values) != 1
                or out_size_values is None
                or len(out_size_values) != 1
                or _single_constant(input_offset) is None
                or _single_constant(output_offset) is None
            ):
                raise EvmSemanticsError(
                    "external-call range is UNKNOWN at pc 0x{:x}".format(state.pc)
                )
            in_size = next(iter(in_size_values))
            out_size = next(iter(out_size_values))
            selectors = _read_selectors(state, input_offset, in_size)
            if target.values is None:
                raise EvmSemanticsError(
                    "external-call target is TOP at pc 0x{:x}".format(state.pc)
                )
            for target_value in target.values:
                for selector in selectors:
                    call = CallSite(
                        instruction.pc,
                        name,
                        target_value,
                        selector,
                        const(int(_single_constant(input_offset))),
                        in_size,
                        const(int(_single_constant(output_offset))),
                        out_size,
                        (entry_selector,) if entry_selector >= 0 else (),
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
            _write_call_output(state, instruction.pc, output_offset, out_size)
            state.last_call = instruction.pc
            state.stack.append(
                AbstractValue.one(Symbol("callsuccess", (const(instruction.pc),)))
            )
        elif name == "JUMP":
            targets = _constant_set(_pop(state)[0])
            if not targets or not targets.issubset(jump_destinations):
                raise EvmSemanticsError(
                    "abstract JUMP target is not a finite JUMPDEST set at pc 0x{:x}".format(state.pc)
                )
            for target in targets:
                edges.add((state.pc, target))
                enqueue(state.clone(target))
            continue
        elif name == "JUMPI":
            target_value, condition = _pop(state, 2)
            resolved_condition = _resolve_predicate(condition, state.bounds)
            targets = _constant_set(target_value)
            if not targets or not targets.issubset(jump_destinations):
                raise EvmSemanticsError(
                    "abstract JUMPI target is not a finite JUMPDEST set at pc 0x{:x}".format(state.pc)
                )
            conditions = _constant_set(resolved_condition)
            may_jump = conditions is None or any(value != 0 for value in conditions)
            may_fall = conditions is None or 0 in conditions
            if may_jump:
                for target in targets:
                    edges.add((state.pc, target))
                    target_state = state.clone(target)
                    _refine_condition(target_state, condition, truthy=True)
                    enqueue(target_state)
            if may_fall:
                edges.add((state.pc, next_pc))
                fall_state = state.clone(next_pc)
                _refine_condition(fall_state, condition, truthy=False)
                enqueue(fall_state)
            continue
        elif name in terminal:
            if name in ("RETURN", "REVERT"):
                _pop(state, 2)
            elif name == "SELFDESTRUCT":
                _pop(state)
            continue
        elif name in FORBIDDEN:
            # Full-runtime validation rejects this independently.  No
            # successor is needed for an already-invalid proof.
            continue
        else:
            raise EvmSemanticsError(
                "abstract interpreter has no {} semantics at pc 0x{:x}".format(
                    name, state.pc
                )
            )

        if next_pc not in by_pc:
            raise EvmSemanticsError("abstract CFG falls off runtime")
        edges.add((state.pc, next_pc))
        state.pc = next_pc
        enqueue(state)

    if entry_destination is not None and entry_destination not in reachable:
        raise EvmSemanticsError(
            "specialised calldata selector did not reach its dispatcher entry"
        )
    return EntryResult(
        tuple(sorted(reachable)),
        tuple(sorted(edges)),
        tuple(
            sorted(
                calls.values(),
                key=lambda item: (item.pc, item.opcode, item.target.render()),
            )
        ),
        tuple(sorted(writes)),
        tuple(sorted(external_call_pcs)),
    )


def analyze_all_entries_fixpoint(runtime_hex: str) -> Analysis:
    instructions = decode(runtime_hex)
    dispatcher = _dispatcher(instructions)
    results: List[Tuple[int, EntryResult]] = []
    for selector, destination in sorted(dispatcher.items()):
        surface = analyze_entry_fixpoint(
            runtime_hex,
            entry_selector=selector,
            entry_destination=destination,
            track_memory=False,
        )
        result = (
            analyze_entry_fixpoint(
                runtime_hex,
                entry_selector=selector,
                entry_destination=destination,
                track_memory=True,
            )
            if surface.external_call_pcs
            else surface
        )
        results.append((selector, result))
    # A selector outside the dispatcher proves the fallback path as well.
    fallback_selector = next(
        value for value in range(0x100000000) if value not in dispatcher
    )
    fallback_surface = analyze_entry_fixpoint(
        runtime_hex,
        entry_selector=-1,
        entry_destination=None,
        calldata_selector=fallback_selector,
        track_memory=False,
    )
    results.append(
        (-1, (
            analyze_entry_fixpoint(
                runtime_hex,
                entry_selector=-1,
                entry_destination=None,
                calldata_selector=fallback_selector,
                track_memory=True,
            )
            if fallback_surface.external_call_pcs
            else fallback_surface
        ))
    )

    reachable: Set[int] = set()
    edges: Set[Tuple[int, int]] = set()
    calls: Dict[Tuple[object, ...], CallSite] = {}
    writes: Dict[int, Set[int]] = {}
    for selector, result in results:
        reachable.update(result.reachable)
        edges.update(result.edges)
        for call in result.calls:
            calls[
                (
                    call.pc,
                    call.opcode,
                    call.target.render(),
                    call.selector,
                    call.entry_selectors,
                )
            ] = call
        if selector >= 0 and result.storage_writes:
            writes.setdefault(selector, set()).update(result.storage_writes)

    decoded_call_sites = {
        instruction.pc
        for instruction in instructions
        if instruction.name in ("CALL", "STATICCALL")
    }
    reached_call_sites = {call.pc for call in calls.values()}
    if reached_call_sites != decoded_call_sites:
        raise EvmSemanticsError(
            "not every decoded external-call opcode has a proven entry path"
        )
    decoded_writes = {
        instruction.pc for instruction in instructions if instruction.name == "SSTORE"
    }
    reached_writes = {pc for pcs in writes.values() for pc in pcs}
    if reached_writes != decoded_writes:
        raise EvmSemanticsError(
            "not every decoded SSTORE opcode has a proven dispatcher entry"
        )
    forbidden = tuple(
        sorted(
            (instruction.pc, instruction.name)
            for instruction in instructions
            if instruction.name in FORBIDDEN
        )
    )
    executable, _metadata = _runtime_bytes(runtime_hex)
    return Analysis(
        runtime_length=len(executable),
        instruction_count=len(instructions),
        reachable_pcs=tuple(sorted(reachable)),
        resolved_jump_edges=tuple(sorted(edges)),
        dispatcher=dict(sorted(dispatcher.items())),
        calls=tuple(
            sorted(
                calls.values(),
                key=lambda item: (
                    item.pc,
                    item.opcode,
                    item.target.render(),
                    item.entry_selectors,
                ),
            )
        ),
        forbidden_reachable=forbidden,
        storage_writes={
            selector: tuple(sorted(pcs)) for selector, pcs in sorted(writes.items())
        },
    )
