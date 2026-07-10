"""Minute heartbeat accounting for the watchdog process."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Dict, Mapping, Optional

from .incidents import FailureObservation, IncidentLedger


def _parse(value: str) -> datetime:
    if not isinstance(value, str) or not value.endswith("Z"):
        raise ValueError("heartbeat timestamp must be UTC with Z suffix")
    return datetime.fromisoformat(value[:-1] + "+00:00")


class HeartbeatMonitor:
    def __init__(
        self,
        ledger: IncidentLedger,
        interval_seconds: int = 60,
        missed_threshold: int = 3,
        state: Optional[Mapping[str, Any]] = None,
    ) -> None:
        if interval_seconds <= 0 or missed_threshold <= 0:
            raise ValueError("heartbeat interval and threshold must be positive")
        if state is not None:
            if not isinstance(state, Mapping) or state.get("version") != 1:
                raise ValueError("heartbeat state must have version 1")
            if state.get("intervalSeconds") != interval_seconds:
                raise ValueError("heartbeat state interval does not match policy")
            if state.get("missedThreshold") != missed_threshold:
                raise ValueError("heartbeat state threshold does not match policy")
            persisted_last = state.get("lastHeartbeatAt")
            if persisted_last is not None:
                _parse(persisted_last)
        self.ledger = ledger
        self.interval_seconds = interval_seconds
        self.missed_threshold = missed_threshold
        self.last_heartbeat_at = (state or {}).get("lastHeartbeatAt")

    def to_dict(self) -> Dict[str, Any]:
        return {
            "version": 1,
            "intervalSeconds": self.interval_seconds,
            "missedThreshold": self.missed_threshold,
            "lastHeartbeatAt": self.last_heartbeat_at,
        }

    def record(self, observed_at: str, evidence_hash: str) -> None:
        observed = _parse(observed_at)
        if self.last_heartbeat_at is not None and observed < _parse(self.last_heartbeat_at):
            raise ValueError("heartbeat moved backwards in time")
        self.last_heartbeat_at = observed_at
        self.ledger.observe_recovery(
            observed_at=observed_at,
            gate="heartbeat",
            token="watchdog",
            route="minute",
            evidence_hash=evidence_hash,
        )

    def check(self, observed_at: str, evidence_hash: str) -> str:
        now = _parse(observed_at)
        if self.last_heartbeat_at is None:
            missed = self.missed_threshold
        else:
            delta = (now - _parse(self.last_heartbeat_at)).total_seconds()
            if delta < 0:
                raise ValueError("heartbeat health check moved backwards in time")
            missed = int(delta // self.interval_seconds)
        if missed < self.missed_threshold:
            return "healthy"
        self.ledger.observe_failure(
            FailureObservation(
                observed_at=observed_at,
                severity="critical",
                gate="heartbeat",
                token="watchdog",
                route="minute",
                evidence_hash=evidence_hash,
                detail="{} consecutive heartbeat intervals missed".format(missed),
                suggested_action=(
                    "Restore the watchdog process and investigate monitoring; "
                    "no transaction is generated."
                ),
            )
        )
        return "critical"
