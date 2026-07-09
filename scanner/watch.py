#!/usr/bin/env python3
"""mETF Layer-5 watchdog — 24/7 tripwire monitoring of the current basket coins.

MASTERPLAN §5 Layer 5: "24/7-Tripwires -> Kauf-Freeze". This is DETECTION ONLY. It holds
no keys and writes nothing on-chain. When a tripwire fires it (a) logs a loud ALERT,
(b) appends it to state/alerts.jsonl, and (c) prints the RECOMMENDED ACTION — a
buy-freeze/quarantine that OPS executes via the multisig (see docs/OPS-RUNBOOK.md).
Keeping it detection-only is deliberate: the protocol has no operator money-path, and the
watchdog must not either.

Tripwires (per basket coin):
  T1 Honeypot   — the QuoterV2 sell-simulation now fails or shows an excessive tax.
  T2 Liquidity  — deepest Robinhood pool liquidity dropped > DROP_PCT vs. last check,
                  or fell below LIQ_FLOOR_USD absolute.
  T3 Price      — |price change| since last check exceeds PRICE_MOVE_PCT (informational
                  for downside; violent up-moves are also flagged for context).

Reuses scan.py's honeypot_simulation over the live chain. Metrics come from DexScreener.

Usage:
  python3 watch.py            # single pass (good for cron every N minutes)
  python3 watch.py --loop 300 # run forever, checking every 300s
"""
from __future__ import annotations

import json
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

import scan  # reuse gate functions, HTTP helpers, constants

# ------------------------------------------------------------------------- config

# The live basket to guard. Mirrors scan.CURRENT_BASKET (Phase-0 founder decision).
BASKET = dict(scan.CURRENT_BASKET)

DROP_PCT = 0.40          # liquidity down > 40% since last check -> tripwire
LIQ_FLOOR_USD = 100_000  # absolute liquidity floor
PRICE_MOVE_PCT = 0.50    # |price move| > 50% since last check -> flag

WATCH_STATE_FILE = scan.STATE_DIR / "watch-state.json"
ALERTS_FILE = scan.STATE_DIR / "alerts.jsonl"


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def load_state() -> dict:
    if WATCH_STATE_FILE.exists():
        try:
            return json.loads(WATCH_STATE_FILE.read_text())
        except (json.JSONDecodeError, OSError):
            pass
    return {"coins": {}}


def save_state(state: dict) -> None:
    scan.STATE_DIR.mkdir(parents=True, exist_ok=True)
    WATCH_STATE_FILE.write_text(json.dumps(state, indent=1))


def record_alert(alert: dict) -> None:
    scan.STATE_DIR.mkdir(parents=True, exist_ok=True)
    with ALERTS_FILE.open("a") as fh:
        fh.write(json.dumps(alert) + "\n")


def deepest_robinhood_pool(addr: str) -> Optional[dict]:
    """Deepest Robinhood-chain pool for a token via DexScreener: {price, liquidity}."""
    doc = scan.http_json(scan.DEXSCREENER_TOKEN_URL.format(address=addr))
    pairs = (doc or {}).get("pairs") or []
    best = None
    for p in pairs:
        if (p.get("chainId") or "").lower() != "robinhood":
            continue
        # token must be the base token of the pair (we're pricing IT, not the quote)
        base = ((p.get("baseToken") or {}).get("address") or "").lower()
        if base != addr.lower():
            continue
        liq = float((p.get("liquidity") or {}).get("usd") or 0)
        if best is None or liq > best["liquidity"]:
            best = {
                "liquidity": liq,
                "price": float(p.get("priceUsd") or 0) or None,
            }
    return best


def check_coin(sym: str, addr: str, prev: dict) -> tuple[list[dict], dict]:
    """Returns (alerts, new_metrics) for one basket coin."""
    alerts: list[dict] = []
    metrics = deepest_robinhood_pool(addr)
    if metrics is None:
        alerts.append(_alert(sym, addr, "T2_LIQUIDITY", "critical",
                             "Kein Robinhood-Pool mehr auffindbar (Liquidität evtl. abgezogen)"))
        return alerts, {"liquidity": 0.0, "price": None, "ts": now_iso()}

    liq = metrics["liquidity"]
    price = metrics["price"]

    # T1 Honeypot — reuse the scanner's live sell-simulation
    tok = scan.new_token(addr)
    tok["symbol"] = sym
    scan.honeypot_simulation(tok)
    hp = tok["gates"].get("honeypot_sim") or {}
    if hp.get("pass") is False:
        alerts.append(_alert(sym, addr, "T1_HONEYPOT", "critical",
                             f"Honeypot-Sim FAIL: {hp.get('detail')}"))

    # T2 Liquidity
    if liq < LIQ_FLOOR_USD:
        alerts.append(_alert(sym, addr, "T2_LIQUIDITY", "critical",
                             f"Liquidität {scan._usd(liq)} unter Floor {scan._usd(LIQ_FLOOR_USD)}"))
    prev_liq = prev.get("liquidity")
    if prev_liq and prev_liq > 0 and liq < prev_liq * (1 - DROP_PCT):
        drop = (1 - liq / prev_liq) * 100
        alerts.append(_alert(sym, addr, "T2_LIQUIDITY", "critical",
                             f"Liquidität -{drop:.0f}% seit letztem Check "
                             f"({scan._usd(prev_liq)} -> {scan._usd(liq)})"))

    # T3 Price move
    prev_price = prev.get("price")
    if prev_price and price and prev_price > 0:
        move = (price / prev_price) - 1
        if abs(move) > PRICE_MOVE_PCT:
            sev = "warning" if move > 0 else "critical"
            alerts.append(_alert(sym, addr, "T3_PRICE", sev,
                                 f"Preis {move*100:+.0f}% seit letztem Check"))

    return alerts, {"liquidity": liq, "price": price, "ts": now_iso()}


def _alert(sym: str, addr: str, kind: str, severity: str, detail: str) -> dict:
    return {"ts": now_iso(), "symbol": sym, "address": addr, "tripwire": kind,
            "severity": severity, "detail": detail,
            "recommended_action": f"Kauf-Freeze prüfen: vault.setQuarantine({addr}, true) via Multisig"}


def run_once() -> int:
    state = load_state()
    coins_state = state.setdefault("coins", {})
    total_alerts = 0
    print(f"# mETF Watchdog — {now_iso()}", file=sys.stderr)
    for addr, sym in BASKET.items():
        prev = coins_state.get(addr, {})
        alerts, metrics = check_coin(sym, addr, prev)
        coins_state[addr] = metrics
        status = "OK" if not alerts else f"{len(alerts)} ALERT(S)"
        print(f"  {sym:9} liq={scan._usd(metrics['liquidity']):>8}  {status}", file=sys.stderr)
        for a in alerts:
            total_alerts += 1
            record_alert(a)
            print(f"    🚨 [{a['severity'].upper()}] {a['tripwire']}: {a['detail']}", file=sys.stderr)
            print(f"       → {a['recommended_action']}", file=sys.stderr)
    state["last_run"] = now_iso()
    save_state(state)
    if total_alerts == 0:
        print("  alle Korb-Coins ruhig — kein Tripwire.", file=sys.stderr)
    else:
        print(f"  {total_alerts} Tripwire(s) — siehe {ALERTS_FILE.name} und OPS-RUNBOOK.", file=sys.stderr)
    return total_alerts


def main(argv: list[str]) -> int:
    if len(argv) >= 3 and argv[1] == "--loop":
        interval = int(argv[2])
        print(f"Watchdog-Loop: alle {interval}s (Strg-C zum Beenden)", file=sys.stderr)
        while True:
            try:
                run_once()
            except Exception as e:  # noqa: BLE001 — a hiccup must not kill the watchdog
                print(f"  Fehler in diesem Durchlauf (ignoriert): {e}", file=sys.stderr)
            time.sleep(interval)
    run_once()
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
