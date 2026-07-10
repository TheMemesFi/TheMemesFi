from __future__ import annotations

import unittest
from pathlib import Path
from typing import Optional
from unittest.mock import patch

from scanner.metf.abstract_evm import (
    AbstractValue,
    _resolve_predicate,
    analyze_all_entries_fixpoint,
)
from scanner.metf.evm_semantics import (
    EvmSemanticsError,
    NOXA_LOCKER_CODEHASH,
    NOXA_LOCKER_SIGNATURES,
    Symbol,
    UINT256,
    _binary,
    _dispatcher,
    const,
    const_value,
    decode,
    verify_noxa_locker_runtime,
    verify_noxa_token_runtime,
)


FIXTURES = Path(__file__).parent / "fixtures"
NOXA_V3_FACTORY = "0x1f7d7550b1b028f7571e69a784071f0205fd2efa"
JUGGERNAUT_CODEHASH = (
    "0xba58e03f943d3f67997c9e4623880836b57a04fac6cdef039c8750b451be7ac0"
)


class Assembler:
    def __init__(self) -> None:
        self.code = bytearray()
        self.labels: dict[str, int] = {}
        self.fixups: list[tuple[int, str]] = []

    def op(self, opcode: int) -> "Assembler":
        self.code.append(opcode)
        return self

    def push(self, value: int, width: Optional[int] = None) -> "Assembler":
        if value == 0 and width is None:
            return self.op(0x5F)
        if width is None:
            width = max(1, (value.bit_length() + 7) // 8)
        self.code.append(0x5F + width)
        self.code.extend(value.to_bytes(width, "big"))
        return self

    def label(self, name: str) -> "Assembler":
        self.labels[name] = len(self.code)
        return self.op(0x5B)

    def destination(self, name: str) -> "Assembler":
        self.code.append(0x61)  # PUSH2
        self.fixups.append((len(self.code), name))
        self.code.extend(b"\x00\x00")
        return self

    def finish(self) -> str:
        for offset, label in self.fixups:
            self.code[offset : offset + 2] = self.labels[label].to_bytes(2, "big")
        return "0x" + self.code.hex()


def dispatcher_prefix(assembler: Assembler, selector: int, entry: str = "entry") -> None:
    assembler.push(0).op(0x35).push(0xE0).op(0x1C)
    assembler.push(selector, 4).op(0x14).destination(entry).op(0x57)
    assembler.push(0).push(0).op(0xFD)


def store_selector(assembler: Assembler, selector: int) -> None:
    assembler.push(selector, 4).push(0xE0).op(0x1B).push(0).op(0x52)


def staticcall_with_target_on_stack(assembler: Assembler) -> None:
    # Transform [target] into [outSize, outOffset, inSize, inOffset, target, gas].
    assembler.push(0).op(0x90)
    assembler.push(0).op(0x90)
    assembler.push(4).op(0x90)
    assembler.push(0).op(0x90)
    assembler.op(0x5A).op(0xFA).op(0x50).op(0x00)


class EvmSemanticsTests(unittest.TestCase):
    def test_pinned_noxa_locker_has_only_the_proven_call_and_write_surface(self) -> None:
        runtime = (FIXTURES / "noxa-lp-locker-runtime.hex").read_text().strip()
        with patch(
            "scanner.metf.evm_semantics.extract_noxa_locker_signatures",
            return_value=tuple(sorted(NOXA_LOCKER_SIGNATURES)),
        ):
            analysis = verify_noxa_locker_runtime(runtime, b"pinned-frontend-fixture")

        self.assertEqual(NOXA_LOCKER_CODEHASH, "0x1cb00fd9946bc7db326a141b737c2e42262091c00025913c0ab58208381a2f1f")
        self.assertEqual(len(analysis.dispatcher), 18)
        self.assertEqual(len(analysis.calls), 11)
        self.assertEqual(analysis.forbidden_reachable, ())
        self.assertEqual(
            set(analysis.storage_writes),
            {
                0x715018A6,  # renounceOwnership()
                0xF2FDE38B,  # transferOwnership(address)
                0xE521CB92,  # setProtocolFeeRecipient(address)
                0xC4D66DE8,  # initialize(address)
                0x4D133A6D,  # setFeeRedirect(address,address)
                0xF742919B,  # setProtocolFeeShare(uint256)
                0x72D852ED,  # lockPosition(address)
                0x9A4A3B90,  # setFeeCollector(address,bool)
                0xA480CA79,  # collectFees(address)
            },
        )

    def test_pinned_noxa_token_has_only_erc20_writers_and_bound_factory_reads(self) -> None:
        runtime = (FIXTURES / "noxa-juggernaut-runtime.hex").read_text().strip()

        analysis = verify_noxa_token_runtime(
            runtime,
            expected_codehash=JUGGERNAUT_CODEHASH,
            expected_v3_factory=NOXA_V3_FACTORY,
        )

        self.assertEqual(len(analysis.dispatcher), 29)
        self.assertEqual(len(analysis.calls), 3)
        self.assertEqual(analysis.forbidden_reachable, ())
        self.assertEqual(
            set(analysis.storage_writes),
            {0x095EA7B3, 0x23B872DD, 0xA9059CBB},
        )

    def test_selector_zero_is_not_reused_for_fallback(self) -> None:
        assembler = Assembler()
        dispatcher_prefix(assembler, 0)
        assembler.label("entry")
        store_selector(assembler, 0x12345678)
        assembler.push(0x1111111111111111111111111111111111111111, 20)
        staticcall_with_target_on_stack(assembler)

        analysis = analyze_all_entries_fixpoint(assembler.finish())

        self.assertEqual(set(analysis.dispatcher), {0})
        self.assertEqual(len(analysis.calls), 1)
        self.assertEqual(analysis.calls[0].entry_selectors, (0,))

    def test_internal_push4_compare_is_not_dispatcher(self) -> None:
        external_selector = 0x11223344
        internal_constant = 0x55667788
        assembler = Assembler()
        dispatcher_prefix(assembler, external_selector)
        assembler.label("entry")
        assembler.push(0).push(internal_constant, 4).op(0x14)
        assembler.destination("internal").op(0x57).op(0x00)
        assembler.label("internal").op(0x00)
        runtime = assembler.finish()

        self.assertEqual(_dispatcher(decode(runtime)), {external_selector: assembler.labels["entry"]})

    def test_unaligned_overwrite_cannot_hide_call_selector(self) -> None:
        assembler = Assembler()
        dispatcher_prefix(assembler, 0x01020304)
        assembler.label("entry")
        store_selector(assembler, 0xAABBCCDD)
        # Unknown calldata word overwrites bytes 1..32, including selector bytes.
        assembler.push(4).op(0x35).push(1).op(0x52)
        assembler.push(0x2222222222222222222222222222222222222222, 20)
        staticcall_with_target_on_stack(assembler)

        with self.assertRaisesRegex(EvmSemanticsError, "selector byte is UNKNOWN"):
            analyze_all_entries_fixpoint(assembler.finish())

    def test_join_preserves_all_target_and_selector_alternatives(self) -> None:
        selector_a = 0xA0A0A0A0
        selector_b = 0xB0B0B0B0
        target_a = 0x1111111111111111111111111111111111111111
        target_b = 0x2222222222222222222222222222222222222222
        assembler = Assembler()
        dispatcher_prefix(assembler, 0x01020304)
        assembler.label("entry").op(0x34).destination("path_a").op(0x57)
        store_selector(assembler, selector_b)
        assembler.push(target_b, 20).destination("join").op(0x56)
        assembler.label("path_a")
        store_selector(assembler, selector_a)
        assembler.push(target_a, 20)
        assembler.label("join")
        staticcall_with_target_on_stack(assembler)

        analysis = analyze_all_entries_fixpoint(assembler.finish())
        calls = analysis.calls

        self.assertTrue(
            {selector_a, selector_b}.issubset({call.selector for call in calls})
        )
        self.assertEqual(
            {const_value(call.target) for call in calls},
            {target_a, target_b},
        )
        # Pointwise joins deliberately over-approximate the two correlations.
        self.assertGreaterEqual(len(calls), 4)

    def test_signed_predicate_crossing_sign_bit_stays_unknown(self) -> None:
        value = Symbol("x")
        predicate = AbstractValue.one(Symbol("slt", (value, const(0))))

        resolved = _resolve_predicate(predicate, {value: (0, UINT256 - 1)})

        self.assertEqual(resolved, predicate)

    def test_sdiv_never_uses_float(self) -> None:
        signed_dividend = -(1 << 255) + 123
        encoded = signed_dividend % UINT256
        result = _binary("SDIV", const(encoded), const(3))
        expected = -(abs(signed_dividend) // 3)
        self.assertEqual(const_value(result), expected % UINT256)


if __name__ == "__main__":
    unittest.main()
