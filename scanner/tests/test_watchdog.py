from __future__ import annotations

import json
import tempfile
import threading
import unittest
from pathlib import Path

from scanner.metf.heartbeat import HeartbeatMonitor
from scanner.metf.incidents import FailureObservation, IncidentLedger
from scanner.watch import (
    GateObservation,
    RuntimeStore,
    WatchdogEngine,
    _find_canonical_pool,
    heartbeat_worker,
    health_exit_code,
    structured_honeypot_probe,
)


EVIDENCE_A = "aa" * 32
EVIDENCE_B = "bb" * 32


class IncidentLifecycleTest(unittest.TestCase):
    def test_repeated_failure_updates_one_open_incident(self) -> None:
        ledger = IncidentLedger()
        first = ledger.observe_failure(
            FailureObservation(
                observed_at="2026-07-10T00:00:00Z",
                severity="critical",
                gate="honeypot",
                token="0x" + "11" * 20,
                route="v3:10000",
                evidence_hash=EVIDENCE_A,
                detail="sell reverted",
            )
        )
        second = ledger.observe_failure(
            FailureObservation(
                observed_at="2026-07-10T00:01:00Z",
                severity="critical",
                gate="honeypot",
                token="0x" + "11" * 20,
                route="v3:10000",
                evidence_hash=EVIDENCE_B,
                detail="sell still reverted",
            )
        )
        self.assertEqual(second["incidentId"], first["incidentId"])
        self.assertEqual(second["openedAt"], "2026-07-10T00:00:00Z")
        self.assertEqual(second["lastSeenAt"], "2026-07-10T00:01:00Z")
        self.assertEqual(second["occurrences"], 2)
        self.assertEqual(second["evidenceHash"], EVIDENCE_B)
        self.assertIsNone(second["resolvedAt"])
        self.assertEqual(len(ledger.incidents), 1)

    def test_recovery_resolves_and_recurrence_opens_new_generation(self) -> None:
        ledger = IncidentLedger()
        observation = FailureObservation(
            observed_at="2026-07-10T00:00:00Z",
            severity="critical",
            gate="route_health",
            token="0x" + "22" * 20,
            route="v2:0xpool",
            evidence_hash=EVIDENCE_A,
            detail="unknown route",
        )
        first = ledger.observe_failure(observation)
        resolved = ledger.observe_recovery(
            observed_at="2026-07-10T00:02:00Z",
            gate=observation.gate,
            token=observation.token,
            route=observation.route,
            evidence_hash=EVIDENCE_B,
        )
        self.assertEqual(resolved["resolvedAt"], "2026-07-10T00:02:00Z")

        recurrence = ledger.observe_failure(
            FailureObservation(
                observed_at="2026-07-10T00:03:00Z",
                severity="critical",
                gate=observation.gate,
                token=observation.token,
                route=observation.route,
                evidence_hash=EVIDENCE_A,
                detail="unknown again",
            )
        )
        self.assertNotEqual(recurrence["incidentId"], first["incidentId"])
        self.assertEqual(recurrence["generation"], 2)
        self.assertEqual(len(ledger.incidents), 2)

    def test_roundtrip_json_state_is_stable(self) -> None:
        ledger = IncidentLedger()
        ledger.observe_failure(
            FailureObservation(
                observed_at="2026-07-10T00:00:00Z",
                severity="warning",
                gate="liquidity",
                token="0x" + "33" * 20,
                route="v2:0xpool",
                evidence_hash=EVIDENCE_A,
                detail="low",
            )
        )
        encoded = json.dumps(ledger.to_dict(), sort_keys=True)
        restored = IncidentLedger.from_dict(json.loads(encoded))
        self.assertEqual(restored.to_dict(), ledger.to_dict())

    def test_corrupt_persisted_identity_fails_closed(self) -> None:
        ledger = IncidentLedger()
        ledger.observe_failure(
            FailureObservation(
                observed_at="2026-07-10T00:00:00Z",
                severity="warning",
                gate="liquidity",
                token="0x" + "33" * 20,
                route="v2:0xpool",
                evidence_hash=EVIDENCE_A,
                detail="low",
            )
        )
        state = ledger.to_dict()
        state["incidents"][0]["incidentId"] = "00" * 32
        with self.assertRaisesRegex(ValueError, "incidentId"):
            IncidentLedger.from_dict(state)


class HeartbeatTest(unittest.TestCase):
    def test_three_missing_intervals_open_one_critical_incident(self) -> None:
        ledger = IncidentLedger()
        monitor = HeartbeatMonitor(ledger, interval_seconds=60, missed_threshold=3)
        monitor.record("2026-07-10T00:00:00Z", EVIDENCE_A)
        self.assertEqual(monitor.check("2026-07-10T00:02:59Z", EVIDENCE_B), "healthy")
        self.assertEqual(monitor.check("2026-07-10T00:03:00Z", EVIDENCE_B), "critical")
        self.assertEqual(len(ledger.open_incidents()), 1)
        incident = ledger.open_incidents()[0]
        self.assertEqual(incident["gate"], "heartbeat")
        self.assertEqual(incident["severity"], "critical")

        monitor.check("2026-07-10T00:04:00Z", EVIDENCE_B)
        self.assertEqual(len(ledger.open_incidents()), 1)
        self.assertEqual(ledger.open_incidents()[0]["incidentId"], incident["incidentId"])

    def test_restored_heartbeat_resolves_incident(self) -> None:
        ledger = IncidentLedger()
        monitor = HeartbeatMonitor(ledger, interval_seconds=60, missed_threshold=3)
        monitor.record("2026-07-10T00:00:00Z", EVIDENCE_A)
        monitor.check("2026-07-10T00:03:00Z", EVIDENCE_B)
        monitor.record("2026-07-10T00:03:01Z", EVIDENCE_A)
        self.assertEqual(len(ledger.open_incidents()), 0)
        self.assertIsNotNone(ledger.incidents[0]["resolvedAt"])

    def test_corrupt_persisted_heartbeat_state_fails_closed(self) -> None:
        with self.assertRaisesRegex(ValueError, "heartbeat state"):
            HeartbeatMonitor(
                IncidentLedger(),
                state={
                    "version": 2,
                    "intervalSeconds": 60,
                    "missedThreshold": 3,
                    "lastHeartbeatAt": None,
                },
            )


class WatchdogEngineTest(unittest.TestCase):
    def test_unknown_route_unknown_honeypot_and_high_loss_all_alert(self) -> None:
        ledger = IncidentLedger()
        engine = WatchdogEngine(ledger, maximum_roundtrip_loss_bps=3_000)
        observations = [
            GateObservation(
                gate="route_health",
                token="0x" + "11" * 20,
                route="v2:0xpool",
                status="unknown",
                detail="RPC unavailable",
                evidence_hash=EVIDENCE_A,
            ),
            GateObservation(
                gate="honeypot",
                token="0x" + "22" * 20,
                route="v3:10000",
                status="unknown",
                detail="sell result unknown",
                evidence_hash=EVIDENCE_A,
            ),
            GateObservation(
                gate="honeypot",
                token="0x" + "33" * 20,
                route="v3:10000",
                status="pass",
                detail="roundtrip completed",
                evidence_hash=EVIDENCE_B,
                roundtrip_loss_bps=3_001,
            ),
        ]
        engine.process("2026-07-10T00:00:00Z", observations)
        self.assertEqual(len(ledger.open_incidents()), 3)
        self.assertTrue(all(item["severity"] == "critical" for item in ledger.open_incidents()))
        self.assertTrue(
            all("pauseMints" in item["suggestedAction"] for item in ledger.open_incidents())
        )

    def test_passing_observation_resolves_matching_incident(self) -> None:
        ledger = IncidentLedger()
        engine = WatchdogEngine(ledger)
        failing = GateObservation(
            gate="route_health",
            token="0x" + "11" * 20,
            route="v2:0xpool",
            status="fail",
            detail="pool unavailable",
            evidence_hash=EVIDENCE_A,
        )
        engine.process("2026-07-10T00:00:00Z", [failing])
        engine.process(
            "2026-07-10T00:01:00Z",
            [
                GateObservation(
                    gate=failing.gate,
                    token=failing.token,
                    route=failing.route,
                    status="pass",
                    detail="healthy",
                    evidence_hash=EVIDENCE_B,
                )
            ],
        )
        self.assertEqual(ledger.open_incidents(), [])

    def test_route_configuration_appearance_uses_same_stable_incident_identity(self) -> None:
        ledger = IncidentLedger()
        engine = WatchdogEngine(ledger)
        token = "0x" + "11" * 20
        stable_route = "phase0:" + token
        engine.process(
            "2026-07-10T00:00:00Z",
            [
                GateObservation(
                    gate="route_health",
                    token=token,
                    route=stable_route,
                    status="unknown",
                    detail="canonical route unconfigured",
                    evidence_hash=EVIDENCE_A,
                )
            ],
        )
        engine.process(
            "2026-07-10T00:01:00Z",
            [
                GateObservation(
                    gate="route_health",
                    token=token,
                    route=stable_route,
                    status="pass",
                    detail="configured route observed: v3:0xpool",
                    evidence_hash=EVIDENCE_B,
                )
            ],
        )
        self.assertEqual(ledger.open_incidents(), [])

    def test_health_exit_is_nonzero_after_loop_exceptions_miss_three_heartbeats(self) -> None:
        ledger = IncidentLedger()
        monitor = HeartbeatMonitor(ledger, interval_seconds=60, missed_threshold=3)
        monitor.record("2026-07-10T00:00:00Z", EVIDENCE_A)
        # A failed loop deliberately records no heartbeat.
        self.assertEqual(health_exit_code(ledger, monitor, "2026-07-10T00:03:00Z"), 1)

    def test_structured_honeypot_loss_does_not_depend_on_display_text(self) -> None:
        weth = "0x" + "aa" * 20
        token = "0x" + "bb" * 20

        def quote(token_in: str, token_out: str, amount: int, fee: int):
            if token_in == weth and token_out == token:
                return 1_000
            if token_in == token and token_out == weth:
                return 6_000
            return None

        result = structured_honeypot_probe(
            token,
            route="v3:10000",
            quote=quote,
            weth=weth,
            fee_tiers=(10_000,),
            probe_wei=10_000,
        )
        self.assertEqual(result.status, "pass")
        self.assertEqual(result.roundtrip_loss_bps, 4_000)
        self.assertNotIn("Roundtrip-Verlust", result.detail)

    def test_non_v3_canonical_route_is_unknown_not_probed_on_another_pool(self) -> None:
        calls = []

        def quote(token_in: str, token_out: str, amount: int, fee: int):
            calls.append((token_in, token_out, amount, fee))
            return 1

        result = structured_honeypot_probe(
            "0x" + "bb" * 20,
            route="v2:0xpool",
            venue="v2",
            quote=quote,
        )
        self.assertEqual(result.status, "unknown")
        self.assertEqual(calls, [])

    def test_only_exact_canonical_pool_can_recover_route_health(self) -> None:
        token = "0x" + "11" * 20
        canonical = "0x" + "22" * 20
        pairs = [
            {
                "chainId": "robinhood",
                "pairAddress": canonical,
                "baseToken": {"address": token},
                "liquidity": {"usd": 10_000},
            },
            {
                "chainId": "robinhood",
                "pairAddress": "0x" + "33" * 20,
                "baseToken": {"address": token},
                "liquidity": {"usd": 10_000_000},
            },
        ]
        selected = _find_canonical_pool(pairs, token, canonical)
        self.assertEqual(selected["pool"], canonical)
        self.assertEqual(selected["liquidityUsd"], 10_000)
        self.assertIsNone(_find_canonical_pool(pairs, token, "0x" + "44" * 20))


class RuntimeConcurrencyTest(unittest.TestCase):
    def test_locked_single_state_prevents_concurrent_lost_updates(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            store = RuntimeStore(Path(temp) / "runtime.json")
            observation = FailureObservation(
                observed_at="2026-07-10T00:00:00Z",
                severity="critical",
                gate="honeypot",
                token="0x" + "11" * 20,
                route="phase0:test",
                evidence_hash=EVIDENCE_A,
                detail="failed",
            )

            def writer() -> None:
                for _ in range(20):
                    store.update(lambda ledger, monitor: ledger.observe_failure(observation))

            threads = [threading.Thread(target=writer), threading.Thread(target=writer)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()

            state = store.read()
            self.assertEqual(state["revision"], 40)
            self.assertEqual(state["incidents"]["incidents"][0]["occurrences"], 40)

    def test_heartbeat_worker_uses_its_own_fixed_schedule(self) -> None:
        emissions = []

        class FakeStop:
            stopped = False

            def is_set(self) -> bool:
                return self.stopped

            def wait(self, delay: float) -> bool:
                self.stopped = len(emissions) >= 3
                return self.stopped

        heartbeat_worker(
            FakeStop(),
            emit=lambda: emissions.append("beat"),
            interval_seconds=60,
            monotonic=lambda: 0.0,
        )
        self.assertEqual(emissions, ["beat", "beat", "beat"])


class IncidentSchemaTest(unittest.TestCase):
    def test_schema_requires_lifecycle_and_evidence_fields(self) -> None:
        schema = json.loads(
            (Path(__file__).resolve().parents[1] / "schema" / "incident.schema.json").read_text()
        )
        self.assertTrue(
            {
                "incidentId",
                "generation",
                "openedAt",
                "lastSeenAt",
                "resolvedAt",
                "severity",
                "gate",
                "token",
                "route",
                "evidenceHash",
            }.issubset(schema["required"])
        )


if __name__ == "__main__":
    unittest.main()
