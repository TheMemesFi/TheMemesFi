from __future__ import annotations

import unittest

from scanner.metf.admission import (
    MANDATORY_GATES,
    EvidenceOrigin,
    GateResult,
    GateStatus,
    decide_admission,
    evaluate_age,
    evaluate_authored_evidence,
    evaluate_holder_concentration,
    evaluate_lp_lock,
    evaluate_route_roundtrip,
    evaluate_trading_continuity,
    evaluate_twal,
)


EVIDENCE = "aa" * 32


def scanner_passes() -> dict[str, GateResult]:
    return {
        name: GateResult(
            name=name,
            status=GateStatus.PASS,
            detail="verified",
            evidence_sha256=(EVIDENCE,),
            origin=EvidenceOrigin.SCANNER_RPC,
        )
        for name in MANDATORY_GATES
    }


class AdmissionTruthTableTest(unittest.TestCase):
    def test_all_scanner_verified_gates_admit(self) -> None:
        decision = decide_admission(scanner_passes())
        self.assertTrue(decision.admitted)
        self.assertEqual(decision.blockers, ())

    def test_each_fail_unknown_or_missing_gate_blocks(self) -> None:
        for status in (GateStatus.FAIL, GateStatus.UNKNOWN):
            for name in MANDATORY_GATES:
                with self.subTest(status=status, gate=name):
                    gates = scanner_passes()
                    gates[name] = GateResult(name, status, "blocked")
                    decision = decide_admission(gates)
                    self.assertFalse(decision.admitted)
                    self.assertEqual(decision.blockers, (name,))

        gates = scanner_passes()
        del gates["lp_lock"]
        decision = decide_admission(gates)
        self.assertFalse(decision.admitted)
        self.assertEqual(decision.gates["lp_lock"].status, GateStatus.UNKNOWN)

    def test_pass_without_evidence_or_from_fixture_is_downgraded_to_unknown(self) -> None:
        for result in (
            GateResult(
                "lp_lock",
                GateStatus.PASS,
                "claimed without evidence",
                origin=EvidenceOrigin.SCANNER_RPC,
            ),
            GateResult(
                "lp_lock",
                GateStatus.PASS,
                "fixture",
                (EVIDENCE,),
                EvidenceOrigin.FIXTURE,
            ),
            GateResult("lp_lock", GateStatus.PASS, "authored", (EVIDENCE,)),
        ):
            with self.subTest(origin=result.origin):
                gates = scanner_passes()
                gates["lp_lock"] = result
                decision = decide_admission(gates)
                self.assertFalse(decision.admitted)
                self.assertEqual(decision.gates["lp_lock"].status, GateStatus.UNKNOWN)

    def test_authored_json_can_never_self_assert_a_pass(self) -> None:
        payload = {
            "analysisComplete": True,
            "bytecodeFrozen": True,
            "upgradeable": False,
            "mintAuthority": False,
            "blacklistAuthority": False,
            "pauseAuthority": False,
            "complete": True,
            "status": "pass",
        }
        for name in MANDATORY_GATES:
            with self.subTest(gate=name):
                result = evaluate_authored_evidence(name, payload)
                self.assertEqual(result.status, GateStatus.UNKNOWN)
                self.assertEqual(result.origin, EvidenceOrigin.AUTHORED)


class HolderConcentrationTest(unittest.TestCase):
    def test_duplicate_or_incomplete_holder_enumeration_is_unknown(self) -> None:
        duplicate = evaluate_holder_concentration(
            total_supply=1_000,
            max_share_bps=3_500,
            complete=True,
            holders=[
                {"address": "0x" + "11" * 20, "balance": 300, "isContract": False},
                {"address": "0x" + "11" * 20, "balance": 300, "isContract": False},
                {"address": "0x" + "22" * 20, "balance": 400, "isContract": False},
            ],
        )
        self.assertEqual(duplicate.status, GateStatus.UNKNOWN)

        incomplete = evaluate_holder_concentration(
            total_supply=1_000,
            max_share_bps=3_500,
            complete=True,
            holders=[
                {"address": "0x" + "11" * 20, "balance": 1, "isContract": False},
            ],
        )
        self.assertEqual(incomplete.status, GateStatus.UNKNOWN)

        self.assertEqual(
            evaluate_holder_concentration(1_000, [], 3_500, complete=False).status,
            GateStatus.UNKNOWN,
        )

    def test_excluded_pool_balance_is_removed_from_denominator(self) -> None:
        pool = {
            "address": "0x" + "33" * 20,
            "balance": 700,
            "isContract": True,
            "classification": "pool",
            "classificationVerified": True,
            "codehash": "0x" + "44" * 32,
            "classificationEvidenceSha256": "bb" * 32,
        }
        eoa = {"address": "0x" + "55" * 20, "balance": 300, "isContract": False}
        result = evaluate_holder_concentration(
            total_supply=1_000,
            holders=[pool, eoa],
            max_share_bps=3_500,
            complete=True,
        )
        self.assertEqual(result.status, GateStatus.FAIL)
        self.assertIn("10000 bps", result.detail)

    def test_unverified_contract_exclusion_is_unknown(self) -> None:
        result = evaluate_holder_concentration(
            total_supply=1_000,
            max_share_bps=3_500,
            complete=True,
            holders=[
                {
                    "address": "0x" + "33" * 20,
                    "balance": 700,
                    "isContract": True,
                    "classification": "pool",
                    "classificationVerified": False,
                    "codehash": "0x" + "44" * 32,
                    "classificationEvidenceSha256": "bb" * 32,
                },
                {"address": "0x" + "55" * 20, "balance": 300, "isContract": False},
            ],
        )
        self.assertEqual(result.status, GateStatus.UNKNOWN)


class LiquidityLockTest(unittest.TestCase):
    def test_nonfinite_or_unverified_lp_value_is_unknown(self) -> None:
        common = {
            "venue": "v3",
            "poolAddress": "0x" + "11" * 20,
            "positionId": 123,
            "owner": "0x000000000000000000000000000000000000dead",
            "ownerKind": "burn",
            "positionBelongsToPool": True,
            "ownershipVerified": True,
            "valuationVerified": True,
            "ownerEvidenceSha256": "aa" * 32,
            "positionEvidenceSha256": "bb" * 32,
            "valuationEvidenceSha256": "cc" * 32,
        }
        for value in (float("inf"), float("nan"), -1, 100_000.5):
            with self.subTest(value=value):
                position = dict(common, lockedUsdMicros=value)
                result = evaluate_lp_lock(
                    [position],
                    minimum_locked_usd_micros=100_000_000_000,
                    trusted_locker_codehashes=set(),
                    complete=True,
                )
                self.assertEqual(result.status, GateStatus.UNKNOWN)

        unverified = dict(common, lockedUsdMicros=100_000_000_000, ownershipVerified=False)
        self.assertEqual(
            evaluate_lp_lock(
                [unverified], 100_000_000_000, set(), complete=True
            ).status,
            GateStatus.UNKNOWN,
        )

    def test_verified_fixture_can_be_evaluated_but_never_launch_admits(self) -> None:
        position = {
            "venue": "v3",
            "poolAddress": "0x" + "11" * 20,
            "positionId": 123,
            "owner": "0x000000000000000000000000000000000000dead",
            "ownerKind": "burn",
            "lockedUsdMicros": 150_000_000_000,
            "positionBelongsToPool": True,
            "ownershipVerified": True,
            "valuationVerified": True,
            "ownerEvidenceSha256": "aa" * 32,
            "positionEvidenceSha256": "bb" * 32,
            "valuationEvidenceSha256": "cc" * 32,
        }
        result = evaluate_lp_lock(
            [position], 100_000_000_000, set(), complete=True
        )
        self.assertEqual(result.status, GateStatus.PASS)
        self.assertEqual(result.origin, EvidenceOrigin.FIXTURE)
        gates = scanner_passes()
        gates["lp_lock"] = result
        self.assertFalse(decide_admission(gates).admitted)

        lower_bound = evaluate_lp_lock(
            [position], 100_000_000_000, set(), complete=False
        )
        self.assertEqual(lower_bound.status, GateStatus.PASS)
        below = evaluate_lp_lock(
            [dict(position, lockedUsdMicros=99_999_999_999)],
            100_000_000_000,
            set(),
            complete=False,
        )
        self.assertEqual(below.status, GateStatus.UNKNOWN)

    def test_duplicate_or_unbound_lp_position_identity_is_unknown(self) -> None:
        position = {
            "venue": "v3",
            "poolAddress": "0x" + "11" * 20,
            "positionId": 987,
            "owner": "0x000000000000000000000000000000000000dead",
            "ownerKind": "burn",
            "lockedUsdMicros": 75_000_000_000,
            "positionBelongsToPool": True,
            "ownershipVerified": True,
            "valuationVerified": True,
            "ownerEvidenceSha256": "aa" * 32,
            "positionEvidenceSha256": "bb" * 32,
            "valuationEvidenceSha256": "cc" * 32,
        }
        duplicate = evaluate_lp_lock(
            [position, dict(position)],
            150_000_000_000,
            set(),
            complete=True,
        )
        self.assertEqual(duplicate.status, GateStatus.UNKNOWN)
        self.assertIn("duplicate", duplicate.detail.lower())

        unbound = dict(position)
        del unbound["positionId"]
        self.assertEqual(
            evaluate_lp_lock(
                [unbound], 75_000_000_000, set(), complete=True
            ).status,
            GateStatus.UNKNOWN,
        )

        v2_position = dict(position)
        v2_position["venue"] = "v2"
        del v2_position["positionId"]
        v2_position["lpTokenAddress"] = v2_position["poolAddress"]
        self.assertEqual(
            evaluate_lp_lock(
                [v2_position], 75_000_000_000, set(), complete=True
            ).status,
            GateStatus.PASS,
        )

    def test_complete_unlocked_positions_produce_fail_not_unknown(self) -> None:
        common = {
            "venue": "v2",
            "poolAddress": "0x" + "11" * 20,
            "lpTokenAddress": "0x" + "11" * 20,
            "positionBelongsToPool": True,
            "ownershipVerified": True,
            "valuationVerified": True,
            "ownerEvidenceSha256": "aa" * 32,
            "positionEvidenceSha256": "bb" * 32,
            "valuationEvidenceSha256": "cc" * 32,
            "lockVerified": False,
        }
        positions = [
            dict(
                common,
                owner="0x" + "22" * 20,
                ownerKind="eoa",
                lockedUsdMicros=140_000_000_000,
            ),
            dict(
                common,
                owner="0x" + "33" * 20,
                ownerKind="unlocked-contract",
                lockedUsdMicros=10_000_000_000,
            ),
        ]
        result = evaluate_lp_lock(
            positions, 1, set(), complete=True
        )
        self.assertEqual(result.status, GateStatus.FAIL)
        self.assertIn("verified locked value 0", result.detail)


class MarketEvidenceSemanticsTest(unittest.TestCase):
    def test_roundtrip_enforces_maximum_loss(self) -> None:
        result = evaluate_route_roundtrip(
            {
                "nativeInputWei": 10**18,
                "buySuccess": True,
                "buyTokenOut": 1_000,
                "transferSuccess": True,
                "sellSuccess": True,
                "nativeOutputWei": 1,
            },
            maximum_roundtrip_loss_bps=3_000,
        )
        self.assertEqual(result.status, GateStatus.FAIL)

    def test_twal_and_age_cannot_use_future_or_unbound_timestamps(self) -> None:
        twal = evaluate_twal(
            samples=[
                {"timestamp": 1_000, "liquidityUsdMicros": 200_000_000_000},
                {"timestamp": 87_400, "liquidityUsdMicros": 200_000_000_000},
            ],
            minimum_twal_usd_micros=150_000_000_000,
            minimum_observation_seconds=86_400,
            maximum_sample_gap_seconds=86_400,
            snapshot_timestamp=87_399,
            complete=True,
        )
        self.assertEqual(twal.status, GateStatus.UNKNOWN)

        age = evaluate_age(
            created_at_timestamp=1,
            snapshot_timestamp=9_999_999_999,
            expected_snapshot_timestamp=1_000_000,
            minimum_age_seconds=432_000,
            source_verified=True,
        )
        self.assertEqual(age.status, GateStatus.UNKNOWN)

    def test_continuity_requires_real_consecutive_dates_ending_at_snapshot(self) -> None:
        garbage = [
            {"date": value, "tradeCount": 1, "volumeUsdMicros": 1}
            for value in ("garbage", "1900", "2100", "x", "z")
        ]
        self.assertEqual(
            evaluate_trading_continuity(
                garbage, minimum_days=5, snapshot_date="2026-07-10", complete=True
            ).status,
            GateStatus.UNKNOWN,
        )

        gapped = [
            {"date": value, "tradeCount": 1, "volumeUsdMicros": 1}
            for value in ("2026-07-05", "2026-07-06", "2026-07-08", "2026-07-09", "2026-07-10")
        ]
        self.assertEqual(
            evaluate_trading_continuity(
                gapped, minimum_days=5, snapshot_date="2026-07-10", complete=True
            ).status,
            GateStatus.UNKNOWN,
        )

        consecutive = [
            {"date": value, "tradeCount": 1, "volumeUsdMicros": 1}
            for value in ("2026-07-06", "2026-07-07", "2026-07-08", "2026-07-09", "2026-07-10")
        ]
        result = evaluate_trading_continuity(
            consecutive, minimum_days=5, snapshot_date="2026-07-10", complete=True
        )
        self.assertEqual(result.status, GateStatus.PASS)
        self.assertEqual(result.origin, EvidenceOrigin.FIXTURE)


if __name__ == "__main__":
    unittest.main()
