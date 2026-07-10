#!/usr/bin/env python3
"""Detection-only mETF watchdog with stable incidents and minute heartbeats.

This process never accepts keys, signs messages, or submits transactions. It
only records evidence-backed incidents and suggests that a human Guardian
consider ``pauseMints`` after review.
"""

from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
import os
import sys
import tempfile
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

try:
    from scanner import scan as legacy_scan
    from scanner.metf.heartbeat import HeartbeatMonitor
    from scanner.metf.incidents import FailureObservation, IncidentLedger
except ModuleNotFoundError:  # direct execution from scanner/
    import scan as legacy_scan
    from metf.heartbeat import HeartbeatMonitor
    from metf.incidents import FailureObservation, IncidentLedger


BASKET = dict(legacy_scan.CURRENT_BASKET)
STATE_DIRECTORY = legacy_scan.STATE_DIR
RUNTIME_FILE = STATE_DIRECTORY / "watch-runtime.json"
ROUTE_CONFIG_FILE = Path(__file__).resolve().parents[1] / "config" / "chains" / "4663.json"
LIQUIDITY_FLOOR_USD = 100_000.0
MAXIMUM_ROUNDTRIP_LOSS_BPS = 3_000


def now_utc() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def evidence_hash(payload: Any) -> str:
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


@dataclass(frozen=True)
class GateObservation:
    gate: str
    token: str
    route: str
    status: str
    detail: str
    evidence_hash: str
    severity: str = "critical"
    roundtrip_loss_bps: Optional[int] = None


class WatchdogEngine:
    def __init__(
        self,
        ledger: IncidentLedger,
        maximum_roundtrip_loss_bps: int = MAXIMUM_ROUNDTRIP_LOSS_BPS,
    ) -> None:
        if maximum_roundtrip_loss_bps < 0:
            raise ValueError("roundtrip loss threshold must be non-negative")
        self.ledger = ledger
        self.maximum_roundtrip_loss_bps = maximum_roundtrip_loss_bps

    def process(self, observed_at: str, observations: Iterable[GateObservation]) -> None:
        for observation in observations:
            if observation.status not in ("pass", "fail", "unknown"):
                raise ValueError("unknown watchdog gate status")
            high_loss = (
                observation.roundtrip_loss_bps is not None
                and observation.roundtrip_loss_bps > self.maximum_roundtrip_loss_bps
            )
            if observation.status == "pass" and not high_loss:
                self.ledger.observe_recovery(
                    observed_at=observed_at,
                    gate=observation.gate,
                    token=observation.token,
                    route=observation.route,
                    evidence_hash=observation.evidence_hash,
                )
                continue
            detail = observation.detail
            if high_loss:
                detail = "{}; roundtrip loss {} bps exceeds {} bps".format(
                    detail,
                    observation.roundtrip_loss_bps,
                    self.maximum_roundtrip_loss_bps,
                )
            self.ledger.observe_failure(
                FailureObservation(
                    observed_at=observed_at,
                    severity="critical" if observation.status == "unknown" or high_loss else observation.severity,
                    gate=observation.gate,
                    token=observation.token,
                    route=observation.route,
                    evidence_hash=observation.evidence_hash,
                    detail=detail,
                )
            )


class RuntimeStore:
    """One flock-guarded state file so loop and health cannot lose updates."""

    def __init__(self, path: Path = RUNTIME_FILE) -> None:
        self.path = path
        self.lock_path = path.with_suffix(path.suffix + ".lock")

    @staticmethod
    def _default() -> Dict[str, Any]:
        return {
            "version": 1,
            "revision": 0,
            "incidents": {"version": 1, "incidents": []},
            "heartbeat": {
                "version": 1,
                "intervalSeconds": 60,
                "missedThreshold": 3,
                "lastHeartbeatAt": None,
            },
        }

    def _read_unlocked(self) -> Dict[str, Any]:
        try:
            payload = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return self._default()
        if not isinstance(payload, dict) or payload.get("version") != 1:
            raise ValueError("watchdog runtime state must have version 1")
        revision = payload.get("revision")
        if not isinstance(revision, int) or isinstance(revision, bool) or revision < 0:
            raise ValueError("watchdog runtime revision is invalid")
        IncidentLedger.from_dict(payload.get("incidents"))
        HeartbeatMonitor(
            IncidentLedger(),
            state=payload.get("heartbeat"),
        )
        return payload

    def _write_unlocked(self, payload: Mapping[str, Any]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        descriptor, temporary_name = tempfile.mkstemp(
            prefix=self.path.name + ".", suffix=".tmp", dir=str(self.path.parent)
        )
        try:
            with os.fdopen(descriptor, "w", encoding="utf-8") as temporary:
                temporary.write(json.dumps(payload, sort_keys=True, indent=2) + "\n")
                temporary.flush()
                os.fsync(temporary.fileno())
            os.replace(temporary_name, self.path)
        finally:
            try:
                os.unlink(temporary_name)
            except FileNotFoundError:
                pass

    def read(self) -> Dict[str, Any]:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.lock_path.open("a+") as lock:
            fcntl.flock(lock.fileno(), fcntl.LOCK_SH)
            try:
                return self._read_unlocked()
            finally:
                fcntl.flock(lock.fileno(), fcntl.LOCK_UN)

    def update(self, mutation: Callable[[IncidentLedger, HeartbeatMonitor], Any]) -> Any:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.lock_path.open("a+") as lock:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
            try:
                payload = self._read_unlocked()
                ledger = IncidentLedger.from_dict(payload["incidents"])
                monitor = HeartbeatMonitor(ledger, state=payload["heartbeat"])
                result = mutation(ledger, monitor)
                next_payload = {
                    "version": 1,
                    "revision": payload["revision"] + 1,
                    "incidents": ledger.to_dict(),
                    "heartbeat": monitor.to_dict(),
                }
                self._write_unlocked(next_payload)
                return result
            finally:
                fcntl.flock(lock.fileno(), fcntl.LOCK_UN)


def _load_canonical_routes(path: Path = ROUTE_CONFIG_FILE) -> Dict[str, Dict[str, Any]]:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        return {}
    tokens = payload.get("tokens") if isinstance(payload, dict) else None
    if not isinstance(tokens, list):
        return {}
    routes: Dict[str, Dict[str, Any]] = {}
    for item in tokens:
        if not isinstance(item, dict):
            continue
        token = str(item.get("address") or "").lower()
        route = item.get("route") if isinstance(item.get("route"), dict) else item
        pool = str(route.get("pool") or "").lower()
        raw_venue = str(route.get("venue") or "unknown").lower()
        venue = "v3" if raw_venue in ("3", "v3") else "v2" if raw_venue in ("2", "v2") else "unknown"
        raw_fee = route.get("fee")
        fee = raw_fee if isinstance(raw_fee, int) and not isinstance(raw_fee, bool) else 0
        if len(token) == 42 and len(pool) == 42:
            routes[token] = {"pool": pool, "venue": venue, "fee": fee}
    return routes


def _find_canonical_pool(
    pairs: Sequence[Mapping[str, Any]], token: str, canonical_pool: str
) -> Optional[Dict[str, Any]]:
    for pair in pairs:
        if str(pair.get("chainId") or "").lower() != "robinhood":
            continue
        if str((pair.get("baseToken") or {}).get("address") or "").lower() != token.lower():
            continue
        pool = str(pair.get("pairAddress") or "").lower()
        if pool != canonical_pool.lower():
            continue
        return {
            "pool": pool,
            "dex": str(pair.get("dexId") or "unknown"),
            "liquidityUsd": float((pair.get("liquidity") or {}).get("usd") or 0),
        }
    return None


def structured_honeypot_probe(
    token: str,
    *,
    route: str,
    venue: str = "v3",
    quote: Callable[[str, str, int, int], Optional[int]] = legacy_scan._quote,
    weth: str = legacy_scan.WETH,
    fee_tiers: Sequence[int] = tuple(legacy_scan.V3_FEE_TIERS),
    probe_wei: int = legacy_scan.HONEYPOT_PROBE_WEI,
) -> GateObservation:
    if venue.lower() != "v3" or not fee_tiers or any(fee <= 0 for fee in fee_tiers):
        payload = {"token": token, "venue": venue, "route": route}
        return GateObservation(
            gate="honeypot",
            token=token,
            route=route,
            status="unknown",
            detail="canonical route has no supported structured v3 quote probe",
            evidence_hash=evidence_hash(payload),
        )
    buy_out = None
    used_fee = None
    for fee in fee_tiers:
        buy_out = quote(weth, token, probe_wei, fee)
        if buy_out is not None and buy_out > 0:
            used_fee = fee
            break
    if buy_out is None or buy_out <= 0 or used_fee is None:
        payload = {"token": token, "probeWei": probe_wei, "buyOut": buy_out, "fee": used_fee}
        return GateObservation(
            gate="honeypot",
            token=token,
            route=route,
            status="unknown",
            detail="no executable structured buy quote",
            evidence_hash=evidence_hash(payload),
        )
    sell_out = quote(token, weth, buy_out, used_fee)
    payload = {
        "token": token,
        "probeWei": probe_wei,
        "buyOut": buy_out,
        "sellOut": sell_out,
        "fee": used_fee,
    }
    if sell_out is None:
        return GateObservation(
            gate="honeypot",
            token=token,
            route=route,
            status="fail",
            detail="structured sell quote reverted",
            evidence_hash=evidence_hash(payload),
        )
    loss_bps = 10_000 - (int(sell_out) * 10_000 // probe_wei)
    return GateObservation(
        gate="honeypot",
        token=token,
        route=route,
        status="pass",
        detail="structured buy and sell quotes completed",
        evidence_hash=evidence_hash(payload),
        roundtrip_loss_bps=loss_bps,
    )


def live_observations() -> List[GateObservation]:
    observations: List[GateObservation] = []
    canonical_routes = _load_canonical_routes()
    for token, symbol in BASKET.items():
        canonical = canonical_routes.get(token.lower())
        # Incident identity must survive configuration appearing/disappearing;
        # the exact configured/observed route remains in evidence and detail.
        route_key = "phase0:{}".format(token.lower())
        document = legacy_scan.http_json(legacy_scan.DEXSCREENER_TOKEN_URL.format(address=token))
        pairs = (document or {}).get("pairs") or []
        pool = (
            _find_canonical_pool(pairs, token, canonical["pool"])
            if canonical is not None
            else None
        )
        if canonical is None:
            payload = {"symbol": symbol, "token": token, "canonicalRoute": None}
            observations.append(
                GateObservation(
                    gate="route_health",
                    token=token,
                    route=route_key,
                    status="unknown",
                    detail="canonical Phase-0 route is not configured for {}".format(token.lower()),
                    evidence_hash=evidence_hash(payload),
                )
            )
        elif pool is None:
            payload = {"symbol": symbol, "token": token, "pool": None}
            observations.append(
                GateObservation(
                    gate="route_health",
                    token=token,
                    route=route_key,
                    status="unknown",
                    detail="configured route {}:{} could not be observed".format(
                        canonical["venue"], canonical["pool"]
                    ),
                    evidence_hash=evidence_hash(payload),
                )
            )
        else:
            observed_route = "{}:{}".format(pool["dex"], pool["pool"])
            observations.append(
                GateObservation(
                    gate="route_health",
                    token=token,
                    route=route_key,
                    status="pass",
                    detail="configured route observed: {}".format(observed_route),
                    evidence_hash=evidence_hash(pool),
                )
            )
            liquidity_status = "pass" if pool["liquidityUsd"] >= LIQUIDITY_FLOOR_USD else "fail"
            observations.append(
                GateObservation(
                    gate="liquidity",
                    token=token,
                    route=route_key,
                    status=liquidity_status,
                    detail="liquidity {:.2f} USD; floor {:.2f} USD".format(
                        pool["liquidityUsd"], LIQUIDITY_FLOOR_USD
                    ),
                    evidence_hash=evidence_hash(pool),
                )
            )

        observations.append(
            structured_honeypot_probe(
                token,
                route=route_key,
                venue=canonical["venue"] if canonical is not None else "unknown",
                fee_tiers=(canonical["fee"],) if canonical is not None else (),
            )
        )
    return observations


def run_once(
    probe: Callable[[], List[GateObservation]] = live_observations,
    observed_at: Optional[str] = None,
    store: Optional[RuntimeStore] = None,
    record_heartbeat: bool = True,
) -> int:
    runtime = store or RuntimeStore()
    timestamp = observed_at or now_utc()
    try:
        observations = probe()
    except Exception as exc:
        print("watchdog probe failed: {}".format(exc), file=sys.stderr)
        def record_failure(ledger: IncidentLedger, monitor: HeartbeatMonitor) -> None:
            ledger.observe_failure(
                FailureObservation(
                    observed_at=timestamp,
                    severity="critical",
                    gate="watchdog_loop",
                    token="watchdog",
                    route="probe",
                    evidence_hash=evidence_hash({"error": str(exc)}),
                    detail="watchdog probe failed: {}".format(exc),
                    suggested_action="Restore the watchdog probe; no transaction is generated.",
                )
            )
        runtime.update(record_failure)
        return 1

    def apply_success(ledger: IncidentLedger, monitor: HeartbeatMonitor) -> int:
        ledger.observe_recovery(
            observed_at=timestamp,
            gate="watchdog_loop",
            token="watchdog",
            route="probe",
            evidence_hash=evidence_hash({"observedAt": timestamp, "probe": "success"}),
        )
        WatchdogEngine(ledger).process(timestamp, observations)
        if record_heartbeat:
            monitor.record(timestamp, evidence_hash({"observedAt": timestamp, "count": len(observations)}))
        return 1 if any(item["severity"] == "critical" for item in ledger.open_incidents()) else 0

    return int(runtime.update(apply_success))


def health_exit_code(
    ledger: IncidentLedger,
    monitor: HeartbeatMonitor,
    observed_at: Optional[str] = None,
) -> int:
    timestamp = observed_at or now_utc()
    monitor.check(timestamp, evidence_hash({"healthCheckedAt": timestamp}))
    return 1 if any(item["severity"] == "critical" for item in ledger.open_incidents()) else 0


def health(observed_at: Optional[str] = None) -> int:
    runtime = RuntimeStore()
    return int(runtime.update(lambda ledger, monitor: health_exit_code(ledger, monitor, observed_at)))


def heartbeat_worker(
    stop_event: Any,
    emit: Callable[[], None],
    interval_seconds: int = 60,
    monotonic: Callable[[], float] = time.monotonic,
) -> None:
    next_deadline = monotonic()
    while not stop_event.is_set():
        emit()
        next_deadline += interval_seconds
        stop_event.wait(max(0.0, next_deadline - monotonic()))


def _record_runtime_heartbeat(store: RuntimeStore) -> None:
    timestamp = now_utc()
    store.update(
        lambda ledger, monitor: monitor.record(
            timestamp, evidence_hash({"observedAt": timestamp, "source": "loop-heartbeat"})
        )
    )


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Detection-only mETF watchdog")
    subcommands = parser.add_subparsers(dest="command", required=True)
    subcommands.add_parser("run-once")
    loop_parser = subcommands.add_parser("loop")
    loop_parser.add_argument("--interval", type=int, default=60)
    subcommands.add_parser("health")
    args = parser.parse_args(argv)

    if args.command == "run-once":
        return run_once()
    if args.command == "health":
        return health()
    if args.interval != 60:
        parser.error("the production heartbeat interval is fixed at 60 seconds")
    store = RuntimeStore()
    stop_event = threading.Event()
    heartbeat_thread = threading.Thread(
        target=heartbeat_worker,
        args=(stop_event, lambda: _record_runtime_heartbeat(store)),
        kwargs={"interval_seconds": 60},
        daemon=True,
        name="metf-watchdog-heartbeat",
    )
    heartbeat_thread.start()
    next_probe = time.monotonic()
    try:
        while True:
            run_once(store=store, record_heartbeat=False)
            next_probe += 60
            stop_event.wait(max(0.0, next_probe - time.monotonic()))
    finally:
        stop_event.set()
        heartbeat_thread.join(timeout=5)


if __name__ == "__main__":
    raise SystemExit(main())
