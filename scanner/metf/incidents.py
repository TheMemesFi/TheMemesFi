"""Stable, append-only incident lifecycle for the detection-only watchdog."""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Dict, List, Mapping, Optional


SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
SEVERITY_RANK = {"info": 0, "warning": 1, "critical": 2}
DEFAULT_SUGGESTED_ACTION = (
    "Human Guardian should consider pauseMints after review; no transaction is generated."
)


def _parse_timestamp(value: str) -> datetime:
    if not isinstance(value, str) or not value.endswith("Z"):
        raise ValueError("timestamp must be UTC with Z suffix")
    try:
        return datetime.fromisoformat(value[:-1] + "+00:00")
    except ValueError as exc:
        raise ValueError("invalid UTC timestamp") from exc


def _validate_evidence_hash(value: str) -> str:
    normalized = str(value).lower()
    if not SHA256_RE.fullmatch(normalized):
        raise ValueError("evidence hash must be lowercase SHA-256 hex")
    return normalized


def incident_fingerprint(gate: str, token: str, route: str) -> str:
    identity = "\0".join((gate.strip(), token.lower().strip(), route.lower().strip()))
    if not gate.strip():
        raise ValueError("gate is required")
    return hashlib.sha256(identity.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class FailureObservation:
    observed_at: str
    severity: str
    gate: str
    token: str
    route: str
    evidence_hash: str
    detail: str
    suggested_action: str = DEFAULT_SUGGESTED_ACTION


class IncidentLedger:
    def __init__(self, incidents: Optional[List[Dict[str, Any]]] = None) -> None:
        self.incidents: List[Dict[str, Any]] = list(incidents or [])

    @classmethod
    def from_dict(cls, payload: Mapping[str, Any]) -> "IncidentLedger":
        if not isinstance(payload, Mapping) or payload.get("version") != 1:
            raise ValueError("incident state must have version 1")
        incidents = payload.get("incidents")
        if not isinstance(incidents, list):
            raise ValueError("incident state must contain an incidents list")
        validated = []
        for item in incidents:
            if not isinstance(item, Mapping):
                raise ValueError("incident entries must be objects")
            incident = dict(item)
            cls._validate_persisted_incident(incident)
            validated.append(incident)
        ledger = cls(validated)
        return ledger

    @staticmethod
    def _validate_persisted_incident(incident: Mapping[str, Any]) -> None:
        gate = incident.get("gate")
        token = incident.get("token")
        route = incident.get("route")
        if not all(isinstance(value, str) for value in (gate, token, route)):
            raise ValueError("persisted incident identity fields are malformed")
        fingerprint = incident_fingerprint(gate, token, route)
        if incident.get("fingerprint") != fingerprint:
            raise ValueError("persisted incident fingerprint is invalid")
        generation = incident.get("generation")
        if not isinstance(generation, int) or isinstance(generation, bool) or generation <= 0:
            raise ValueError("persisted incident generation is invalid")
        expected_id = hashlib.sha256(
            "{}:{}".format(fingerprint, generation).encode("utf-8")
        ).hexdigest()
        if incident.get("incidentId") != expected_id:
            raise ValueError("persisted incidentId is invalid")
        opened = _parse_timestamp(incident.get("openedAt"))
        last_seen = _parse_timestamp(incident.get("lastSeenAt"))
        if last_seen < opened:
            raise ValueError("persisted incident timestamps are invalid")
        resolved_at = incident.get("resolvedAt")
        if resolved_at is not None and _parse_timestamp(resolved_at) < last_seen:
            raise ValueError("persisted incident resolution is invalid")
        if incident.get("severity") not in SEVERITY_RANK:
            raise ValueError("persisted incident severity is invalid")
        _validate_evidence_hash(incident.get("evidenceHash"))
        occurrences = incident.get("occurrences")
        if not isinstance(occurrences, int) or isinstance(occurrences, bool) or occurrences <= 0:
            raise ValueError("persisted incident occurrences are invalid")
        if not isinstance(incident.get("detail"), str) or not incident.get("detail"):
            raise ValueError("persisted incident detail is invalid")
        if not isinstance(incident.get("suggestedAction"), str) or not incident.get("suggestedAction"):
            raise ValueError("persisted incident suggested action is invalid")

    def to_dict(self) -> Dict[str, Any]:
        return {"version": 1, "incidents": self.incidents}

    def open_incidents(self) -> List[Dict[str, Any]]:
        return [incident for incident in self.incidents if incident.get("resolvedAt") is None]

    def _open_for_fingerprint(self, fingerprint: str) -> Optional[Dict[str, Any]]:
        for incident in reversed(self.incidents):
            if incident.get("fingerprint") == fingerprint and incident.get("resolvedAt") is None:
                return incident
        return None

    def observe_failure(self, observation: FailureObservation) -> Dict[str, Any]:
        observed_time = _parse_timestamp(observation.observed_at)
        if observation.severity not in SEVERITY_RANK:
            raise ValueError("unknown incident severity")
        evidence_hash = _validate_evidence_hash(observation.evidence_hash)
        if not observation.detail:
            raise ValueError("incident detail is required")
        fingerprint = incident_fingerprint(observation.gate, observation.token, observation.route)
        existing = self._open_for_fingerprint(fingerprint)
        if existing is not None:
            if observed_time < _parse_timestamp(existing["lastSeenAt"]):
                raise ValueError("incident observation moved backwards in time")
            existing["lastSeenAt"] = observation.observed_at
            existing["occurrences"] += 1
            existing["evidenceHash"] = evidence_hash
            existing["detail"] = observation.detail
            if SEVERITY_RANK[observation.severity] > SEVERITY_RANK[existing["severity"]]:
                existing["severity"] = observation.severity
            existing["suggestedAction"] = observation.suggested_action
            return existing

        generation = 1 + max(
            (
                int(incident.get("generation", 0))
                for incident in self.incidents
                if incident.get("fingerprint") == fingerprint
            ),
            default=0,
        )
        incident_id = hashlib.sha256(
            "{}:{}".format(fingerprint, generation).encode("utf-8")
        ).hexdigest()
        incident = {
            "incidentId": incident_id,
            "fingerprint": fingerprint,
            "generation": generation,
            "openedAt": observation.observed_at,
            "lastSeenAt": observation.observed_at,
            "resolvedAt": None,
            "severity": observation.severity,
            "gate": observation.gate,
            "token": observation.token.lower(),
            "route": observation.route,
            "evidenceHash": evidence_hash,
            "detail": observation.detail,
            "occurrences": 1,
            "suggestedAction": observation.suggested_action,
        }
        self.incidents.append(incident)
        return incident

    def observe_recovery(
        self,
        *,
        observed_at: str,
        gate: str,
        token: str,
        route: str,
        evidence_hash: str,
    ) -> Optional[Dict[str, Any]]:
        observed_time = _parse_timestamp(observed_at)
        fingerprint = incident_fingerprint(gate, token, route)
        existing = self._open_for_fingerprint(fingerprint)
        if existing is None:
            return None
        if observed_time < _parse_timestamp(existing["lastSeenAt"]):
            raise ValueError("incident recovery moved backwards in time")
        existing["lastSeenAt"] = observed_at
        existing["resolvedAt"] = observed_at
        existing["evidenceHash"] = _validate_evidence_hash(evidence_hash)
        return existing
