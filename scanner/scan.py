#!/usr/bin/env python3
"""mETF coin scanner — off-chain automation of MASTERPLAN.md §5 ("Etagen"/layers).

Implements the five-layer criteria catalog as far as it is measurable off-chain today:

  Layer 1  Discovery      — all GeckoTerminal pools on Robinhood Chain (chainId 4663)
                            + top ERC-20s by holder count from Blockscout. Binding.
  Layer 2  Hard gates     — binary, ALL must pass. Binding.
                            (honeypot sell-sim + holder concentration now real via RPC; fork-sim + LP-NFT-lock remain TODO)
  Layer 3  Ranking        — percentile score over expensive-to-fake signals. Binding.
                            (3-week momentum is COMPUTED once >= ~14 days of price history exists;
                             history is persisted each run to state/price-history.json)
  Layer 4  Social signals — DexScreener profile (website/socials). ADVISORY ONLY:
                            never enters the score, shown as a flag. Cheap signals may
                            brake, never accelerate (MASTERPLAN §5).
  Layer 5  Tripwires      — 24/7 monitoring is out of scope for a batch scanner;
                            documented in README.md.

No external dependencies — Python 3.9+ stdlib only (urllib).
Usage:  python3 scan.py
Output: reports/scan-<ISO-date>.json + reports/scan-<ISO-date>.md (also printed to stdout).
"""
from __future__ import annotations

import json
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

# --------------------------------------------------------------------------- config

CHAIN_ID = 4663
RPC_URL = "https://rpc.mainnet.chain.robinhood.com"
GT_POOLS_URL = "https://api.geckoterminal.com/api/v2/networks/robinhood/pools"
BLOCKSCOUT_TOKENS_URL = "https://robinhoodchain.blockscout.com/api/v2/tokens"
BLOCKSCOUT_BASE = "https://robinhoodchain.blockscout.com/api/v2"
DEXSCREENER_TOKEN_URL = "https://api.dexscreener.com/latest/dex/tokens/{address}"

# Uniswap v3 on Robinhood Chain (verified 2026-07-09, developers.uniswap.org).
QUOTER_V2 = "0x33e885ed0ec9bf04ecfb19341582aadcb4c8a9e7"
WETH = "0x0bd7d308f8e1639fab988df18a8011f41eacad73"
V3_FEE_TIERS = [10000, 3000, 500, 100]  # 1% / 0.3% / 0.05% / 0.01%
# QuoterV2.quoteExactInputSingle((address,address,uint256,uint24,uint160)) selector.
SEL_QUOTE_EXACT_IN_SINGLE = "0xc6a5026a"
HONEYPOT_PROBE_WEI = 10 ** 16          # 0.01 ETH-equivalent probe size
HONEYPOT_MAX_ROUNDTRIP_LOSS = 0.30     # > 30% round-trip loss => high-tax flag
# Burn/dead sinks that count as "locked away" supply.
BURN_ADDRESSES = {
    "0x0000000000000000000000000000000000000000",
    "0x000000000000000000000000000000000000dead",
}
GATE_MAX_TOP_HOLDER_SHARE = 0.35       # single non-pool EOA holding > 35% => concentration FLAG

USER_AGENT = "mETF-scanner/0.1 (research; contact via github)"
MIN_CALL_SPACING_S = 1.25   # be gentle: >= 1.2 s between any two HTTP calls
# GeckoTerminal free tier is ~30 calls/min — needs wider spacing than the default.
HOST_CALL_SPACING_S = {"api.geckoterminal.com": 2.6}
HTTP_RETRIES = 5

GT_MAX_PAGES = 10           # GeckoTerminal free tier caps /pools at page 10
BLOCKSCOUT_MAX_PAGES = 6    # 6 x 50 tokens sorted by holders desc is plenty for 4663

# Layer-2 hard gates — launch-calibrated thresholds (Phase 0, chain is young).
GATE_MIN_LIQUIDITY_USD = 150_000.0
GATE_MIN_FDV_USD = 1_000_000.0
GATE_MIN_POOL_AGE_DAYS = 5.0
GATE_MAX_VOL_LIQ_RATIO = 25.0    # wash-trading plausibility filter
GATE_MIN_HOLDERS = 500

# Obvious infra / bridged-stablecoin / tokenized-stock tokens — never basket members.
INFRA_SYMBOLS = {"WETH", "USDG", "USDE", "USDC", "USDT", "DAI", "WBTC", "CBBTC", "WSTETH", "WEETH"}
INFRA_NAME_SUBSTRINGS = ["robinhood token"]  # tokenized stocks: "<Company> • Robinhood Token"

# Nativeness (Phase 0 = native Robinhood-Chain memes only, MASTERPLAN §5 founder decision).
# The gates are mechanical, so bridged platform/L1 tokens can pass them. Full provenance
# detection needs a bridge-contract registry for chain 4663 (none public yet — TODO), so
# for now this is a curated denylist of known non-native tokens + well-known multichain
# project symbols. A hit is a NON-NATIVE flag that removes the token from the basket TOP-5
# recommendation (but it still appears in the report, clearly marked).
NON_NATIVE_ADDRS = {
    "0xc6911796042b15d7fa4f6cde69e245ddcd3d9c31",  # VIRTUAL — Virtuals Protocol (Base/ETH native)
}
NON_NATIVE_SYMBOLS = {"VIRTUAL", "AERO", "BRETT", "TOSHI", "DEGEN", "MOG", "SPX", "PEPE", "SHIB", "DOGE", "WIF", "BONK"}

# ERC-173 owner() and legacy getOwner() selectors for the ownership check.
SEL_OWNER = "0x8da5cb5b"
SEL_GET_OWNER = "0x893d20e8"

# Current Phase-0 basket (MASTERPLAN §5, founder decision 2026-07-09) — the report
# diffs the scanner's TOP 5 against this snapshot so weekly ops sees drift.
CURRENT_BASKET: dict[str, str] = {
    "0x020bfc650a365f8bb26819deaabf3e21291018b4": "CASHCAT",
    "0x17bb0c898254406b1ea2e8e99b0c263e26c9e4a4": "DIH",
    "0xf2915d1e3c1b0c769d0c756ec43f1c1f6c99cd03": "ARROW",
    "0x01637b14b7378b99de75a64d50656d98488d9a4d": "MARIAN",
    "0xd4052415613b34af236024b895574c467f65b6dd": "4663",
}

SCANNER_DIR = Path(__file__).resolve().parent
REPORTS_DIR = SCANNER_DIR / "reports"
STATE_DIR = SCANNER_DIR / "state"
PRICE_HISTORY_FILE = STATE_DIR / "price-history.json"

# ---------------------------------------------------------------------- http helpers

_last_http_ts: float = 0.0


def log(msg: str) -> None:
    """Progress goes to stderr so stdout stays clean for the markdown report."""
    print(msg, file=sys.stderr, flush=True)


def _throttle(url: str) -> None:
    global _last_http_ts
    host = urllib.parse.urlsplit(url).hostname or ""
    spacing = HOST_CALL_SPACING_S.get(host, MIN_CALL_SPACING_S)
    wait = spacing - (time.time() - _last_http_ts)
    if wait > 0:
        time.sleep(wait)
    _last_http_ts = time.time()


def http_json(url: str, post_body: Optional[Any] = None, timeout: float = 30.0) -> Any:
    """GET (or POST if post_body given) a JSON document, rate-limited, with 429/5xx backoff."""
    for attempt in range(HTTP_RETRIES):
        _throttle(url)
        data = json.dumps(post_body).encode() if post_body is not None else None
        req = urllib.request.Request(
            url,
            data=data,
            headers={
                "User-Agent": USER_AGENT,
                "Accept": "application/json",
                "Content-Type": "application/json",
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return json.load(resp)
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return None
            if e.code == 429 or e.code >= 500:
                retry_after = e.headers.get("Retry-After") if e.headers else None
                header_s = float(retry_after) if (retry_after or "").isdigit() else 0.0
                # Some APIs send Retry-After: 0 while still throttling — enforce a real backoff.
                backoff = max(header_s, 15.0 * (attempt + 1))
                log(f"    HTTP {e.code} — backing off {backoff:.0f}s ({url.split('?')[0]})")
                time.sleep(backoff)
                continue
            raise
        except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
            backoff = 5.0 * (attempt + 1)
            log(f"    network error {e} — retrying in {backoff:.0f}s")
            time.sleep(backoff)
    raise RuntimeError(f"giving up after {HTTP_RETRIES} attempts: {url}")


def rpc_batch(calls: list[dict]) -> list[Any]:
    """JSON-RPC batch against the Robinhood Chain mainnet RPC. Returns results by id order."""
    payload = [
        {"jsonrpc": "2.0", "id": i, "method": c["method"], "params": c["params"]}
        for i, c in enumerate(calls)
    ]
    resp = http_json(RPC_URL, post_body=payload)
    by_id = {r.get("id"): r for r in resp}
    return [by_id.get(i) for i in range(len(calls))]


# ------------------------------------------------------------------- token registry

def new_token(addr: str) -> dict:
    return {
        "address": addr,                 # lowercase 0x...
        "symbol": None,
        "name": None,
        "sources": [],                   # ["geckoterminal", "blockscout"]
        "pools": [],                     # per-pool dicts (address, dex, created_at, reserve, vol24h, is_base)
        "price_usd": None,
        "fdv_usd": None,
        "market_cap_usd": None,
        "holders": None,
        "liquidity_usd": 0.0,            # aggregate over all pools the token sits in
        "vol24h_usd": 0.0,
        "oldest_pool_age_days": None,
        "vol_liq_ratio": None,
        "gates": {},                     # gate name -> {"pass": bool|None, "detail": str}
        "gate_fails": [],                # human-readable (German) fail reasons
        "flags": [],                     # advisory warnings (never binding)
        "onchain": {},                   # bytecode/owner check results
        "native": None,                  # True/False/None (None = presumed, unverified)
        "social": None,                  # layer 4 (advisory)
        "score": None,
        "score_parts": None,
    }


def get_token(universe: dict[str, dict], addr: str) -> dict:
    addr = addr.lower()
    if addr not in universe:
        universe[addr] = new_token(addr)
    return universe[addr]


# ----------------------------------------------------------------- layer 1: discovery

def discover_geckoterminal(universe: dict[str, dict]) -> None:
    """Paginate every pool GeckoTerminal knows on network 'robinhood'; dedupe by token."""
    log("[Layer 1] GeckoTerminal: scanning all Robinhood-Chain pools ...")
    now = datetime.now(timezone.utc)
    seen_pools: set[str] = set()
    for page in range(1, GT_MAX_PAGES + 1):
        doc = http_json(f"{GT_POOLS_URL}?page={page}&include=base_token,quote_token")
        pools = (doc or {}).get("data") or []
        if not pools:
            break
        token_meta: dict[str, dict] = {}
        for inc in (doc.get("included") or []):
            if inc.get("type") == "token":
                token_meta[inc["id"]] = inc.get("attributes") or {}
        log(f"    page {page}: {len(pools)} pools")
        for pool in pools:
            attrs = pool.get("attributes") or {}
            pool_addr = (attrs.get("address") or "").lower()
            if not pool_addr or pool_addr in seen_pools:
                continue
            seen_pools.add(pool_addr)
            rel = pool.get("relationships") or {}
            base_id = (((rel.get("base_token") or {}).get("data")) or {}).get("id")
            quote_id = (((rel.get("quote_token") or {}).get("data")) or {}).get("id")
            reserve = _f(attrs.get("reserve_in_usd")) or 0.0
            vol24 = _f((attrs.get("volume_usd") or {}).get("h24")) or 0.0
            created = _parse_ts(attrs.get("pool_created_at"))
            age_days = (now - created).total_seconds() / 86400.0 if created else None
            dex = (((rel.get("dex") or {}).get("data")) or {}).get("id")

            for role, tok_id in (("base", base_id), ("quote", quote_id)):
                if not tok_id:
                    continue
                meta = token_meta.get(tok_id, {})
                addr = (meta.get("address") or tok_id.split("_", 1)[-1]).lower()
                tok = get_token(universe, addr)
                if "geckoterminal" not in tok["sources"]:
                    tok["sources"].append("geckoterminal")
                tok["symbol"] = tok["symbol"] or meta.get("symbol")
                tok["name"] = tok["name"] or meta.get("name")
                tok["pools"].append({
                    "address": pool_addr,
                    "name": attrs.get("name"),
                    "dex": dex,
                    "role": role,
                    "reserve_usd": reserve,
                    "vol24h_usd": vol24,
                    "created_at": attrs.get("pool_created_at"),
                    "age_days": round(age_days, 2) if age_days is not None else None,
                })
                # Price/FDV only make sense from pools where the token is the base.
                if role == "base":
                    if tok["price_usd"] is None:
                        tok["price_usd"] = _f(attrs.get("base_token_price_usd"))
                    if tok["fdv_usd"] is None:
                        tok["fdv_usd"] = _f(attrs.get("fdv_usd"))
                    if tok["market_cap_usd"] is None:
                        tok["market_cap_usd"] = _f(attrs.get("market_cap_usd"))
        if len(pools) < 20:  # GT pages hold 20 pools; a short page is the last one
            break
    log(f"    -> {len(seen_pools)} pools, {len(universe)} unique tokens so far")


def discover_blockscout(universe: dict[str, dict]) -> None:
    """Top ERC-20s by holder count from Blockscout; fills holder counts, adds tokens
    that have many holders but (maybe) no indexed DEX pool yet."""
    log("[Layer 1] Blockscout: top ERC-20s by holders ...")
    params: dict[str, Any] = {"type": "ERC-20", "sort": "holders_count", "order": "desc"}
    added = 0
    for page in range(1, BLOCKSCOUT_MAX_PAGES + 1):
        url = f"{BLOCKSCOUT_TOKENS_URL}?{urllib.parse.urlencode(params)}"
        doc = http_json(url)
        items = (doc or {}).get("items") or []
        if not items:
            break
        min_holders_on_page = None
        for it in items:
            addr = (it.get("address_hash") or it.get("address") or "").lower()
            if not addr:
                continue
            holders = _i(it.get("holders_count"))
            min_holders_on_page = holders
            tok = get_token(universe, addr)
            if "blockscout" not in tok["sources"]:
                tok["sources"].append("blockscout")
                added += 1
            tok["symbol"] = tok["symbol"] or it.get("symbol")
            tok["name"] = tok["name"] or it.get("name")
            tok["holders"] = holders
        log(f"    page {page}: {len(items)} tokens (min holders on page: {min_holders_on_page})")
        # Sorted desc — once we are below the holder gate there is nothing left to find.
        if min_holders_on_page is not None and min_holders_on_page < GATE_MIN_HOLDERS:
            break
        nxt = doc.get("next_page_params") or {}
        if not nxt:
            break
        # Blockscout wants the cursor params verbatim — booleans lowercase and null as the
        # literal string "null" (dropping null keys silently resets to page 1!) — plus filter.
        params = {k: ("null" if v is None else str(v).lower() if isinstance(v, bool) else v)
                  for k, v in nxt.items()}
        params["type"] = "ERC-20"
    log(f"    -> universe now {len(universe)} tokens ({added} blockscout entries merged)")


def fetch_holders_single(addr: str) -> Optional[int]:
    """Fallback: per-token holder count for GT-discovered tokens missing from the top list."""
    doc = http_json(f"{BLOCKSCOUT_TOKENS_URL}/{addr}")
    if not doc:
        return None
    return _i(doc.get("holders_count"))


# --------------------------------------------------------------- layer 2: hard gates

def aggregate_metrics(tok: dict) -> None:
    liq = sum(p["reserve_usd"] for p in tok["pools"])
    vol = sum(p["vol24h_usd"] for p in tok["pools"])
    ages = [p["age_days"] for p in tok["pools"] if p["age_days"] is not None]
    tok["liquidity_usd"] = round(liq, 2)
    tok["vol24h_usd"] = round(vol, 2)
    tok["oldest_pool_age_days"] = round(max(ages), 2) if ages else None
    tok["vol_liq_ratio"] = round(vol / liq, 2) if liq > 0 else None


def _gate(tok: dict, name: str, ok: Optional[bool], detail: str) -> bool:
    """Record a gate result. ok=None means 'not evaluated' (e.g. skipped after earlier fail)."""
    tok["gates"][name] = {"pass": ok, "detail": detail}
    if ok is False:
        tok["gate_fails"].append(detail)
    return bool(ok)


def is_infra_or_stock(tok: dict) -> bool:
    sym = (tok["symbol"] or "").upper()
    name = (tok["name"] or "").lower()
    if sym in INFRA_SYMBOLS:
        return True
    return any(s in name for s in INFRA_NAME_SUBSTRINGS)


def apply_cheap_gates(tok: dict) -> bool:
    """Gates that need no extra API call. Returns True if all pass."""
    ok = True
    if is_infra_or_stock(tok):
        ok = _gate(tok, "infra_stock", False,
                   f"Infra-/Aktien-Token ({tok['symbol']}) — kein Meme, ausgeschlossen") and ok
    else:
        _gate(tok, "infra_stock", True, "kein Infra-/Aktien-Token")

    if not tok["pools"]:
        ok = _gate(tok, "has_pool", False, "kein DEX-Pool auf GeckoTerminal gefunden") and ok
        # No pool => the liquidity-family gates cannot pass either; skip the noise.
        for g in ("liquidity", "fdv", "pool_age", "vol_liq_ratio"):
            _gate(tok, g, None, "nicht bewertet (kein Pool)")
        return False
    _gate(tok, "has_pool", True, f"{len(tok['pools'])} Pool(s)")

    liq = tok["liquidity_usd"]
    ok = _gate(tok, "liquidity", liq >= GATE_MIN_LIQUIDITY_USD,
               f"Liquidität {_usd(liq)} {'>=' if liq >= GATE_MIN_LIQUIDITY_USD else '<'} {_usd(GATE_MIN_LIQUIDITY_USD)}") and ok

    fdv = tok["fdv_usd"] if tok["fdv_usd"] is not None else tok["market_cap_usd"]
    if fdv is None:
        ok = _gate(tok, "fdv", False, "FDV unbekannt (keine Preisdaten)") and ok
    else:
        ok = _gate(tok, "fdv", fdv >= GATE_MIN_FDV_USD,
                   f"FDV {_usd(fdv)} {'>=' if fdv >= GATE_MIN_FDV_USD else '<'} {_usd(GATE_MIN_FDV_USD)}") and ok

    age = tok["oldest_pool_age_days"]
    if age is None:
        ok = _gate(tok, "pool_age", False, "Pool-Alter unbekannt") and ok
    else:
        ok = _gate(tok, "pool_age", age >= GATE_MIN_POOL_AGE_DAYS,
                   f"Pool-Alter {age:.1f}d {'>=' if age >= GATE_MIN_POOL_AGE_DAYS else '<'} {GATE_MIN_POOL_AGE_DAYS:.0f}d") and ok

    ratio = tok["vol_liq_ratio"]
    if ratio is None:
        ok = _gate(tok, "vol_liq_ratio", False, "Volumen/Liquidität nicht berechenbar") and ok
    else:
        ok = _gate(tok, "vol_liq_ratio", ratio <= GATE_MAX_VOL_LIQ_RATIO,
                   f"Vol24h/Liq {_ratio(ratio)} {'<=' if ratio <= GATE_MAX_VOL_LIQ_RATIO else '>'} {GATE_MAX_VOL_LIQ_RATIO:.0f} (Wash-Trading-Filter)") and ok
    return ok


def apply_holders_gate(tok: dict) -> bool:
    h = tok["holders"]
    if h is None:
        h = fetch_holders_single(tok["address"])
        tok["holders"] = h
    if h is None:
        return _gate(tok, "holders", False, "Holder-Zahl nicht ermittelbar (Blockscout)")
    return _gate(tok, "holders", h >= GATE_MIN_HOLDERS,
                 f"{h} Holder {'>=' if h >= GATE_MIN_HOLDERS else '<'} {GATE_MIN_HOLDERS}")


def apply_onchain_gates(tok: dict) -> bool:
    """eth_getCode + owner()/getOwner() via JSON-RPC. Bytecode is binding; an existing
    owner is a FLAG (warn + manual review), not an automatic rejection — see README."""
    addr = tok["address"]
    results = rpc_batch([
        {"method": "eth_getCode", "params": [addr, "latest"]},
        {"method": "eth_call", "params": [{"to": addr, "data": SEL_OWNER}, "latest"]},
        {"method": "eth_call", "params": [{"to": addr, "data": SEL_GET_OWNER}, "latest"]},
    ])
    code_res, owner_res, get_owner_res = results

    code = (code_res or {}).get("result") or "0x"
    bytecode_ok = len(code) > 2
    tok["onchain"]["bytecode"] = {"exists": bytecode_ok, "size_bytes": max(0, (len(code) - 2) // 2)}
    ok = _gate(tok, "bytecode", bytecode_ok,
               "Bytecode vorhanden" if bytecode_ok else "KEIN Bytecode an der Adresse — kein Contract!")

    owner = _decode_owner(owner_res) or _decode_owner(get_owner_res)
    if owner is None:
        tok["onchain"]["owner"] = {"status": "ownerless", "address": None,
                                   "detail": "owner()/getOwner() revertet oder liefert 0x0"}
        _gate(tok, "owner", True, "ownerless (owner() revertet oder Zero-Address)")
    else:
        tok["onchain"]["owner"] = {"status": "OWNED", "address": owner,
                                   "detail": f"owner() liefert {owner}"}
        _gate(tok, "owner", True, f"FLAG: Owner vorhanden ({owner[:10]}…) — manueller Review nötig")
        tok["flags"].append(f"Owner nicht renounced: {owner}")

    honeypot_simulation(tok)
    lp_lock_check(tok)
    return ok


def _decode_owner(rpc_result: Optional[dict]) -> Optional[str]:
    """Returns the owner address if the call succeeded with a non-zero address, else None."""
    if not rpc_result or rpc_result.get("error") is not None:
        return None  # revert => treated as ownerless
    res = rpc_result.get("result") or "0x"
    if len(res) < 42:
        return None
    try:
        val = int(res, 16)
    except ValueError:
        return None
    if val == 0:
        return None
    return "0x" + res[-40:]


def _encode_quote_call(token_in: str, token_out: str, amount_in: int, fee: int) -> str:
    """ABI-encode QuoterV2.quoteExactInputSingle(params). params is a struct passed
    inline as 5 head words (all value/static types), so no offset/tail is needed."""
    def word(hexval: str) -> str:
        return hexval.lower().replace("0x", "").rjust(64, "0")
    data = SEL_QUOTE_EXACT_IN_SINGLE
    data += word(token_in[-40:])
    data += word(token_out[-40:])
    data += word(f"{amount_in:x}")
    data += word(f"{fee:x}")
    data += word("0")  # sqrtPriceLimitX96 = 0 (no limit)
    return data


def _quote(token_in: str, token_out: str, amount_in: int, fee: int) -> Optional[int]:
    """Returns amountOut for a single-hop quote, or None if the quote reverts
    (no pool at this tier, or the swap path is blocked). QuoterV2 returns normally."""
    call = {"method": "eth_call",
            "params": [{"to": QUOTER_V2, "data": _encode_quote_call(token_in, token_out, amount_in, fee)}, "latest"]}
    res = rpc_batch([call])[0]
    if not res or res.get("error") is not None:
        return None
    out = res.get("result") or "0x"
    if len(out) < 66:
        return None
    try:
        amount_out = int(out[2:66], 16)  # first return word = amountOut
    except ValueError:
        return None
    return amount_out or None


def _total_supply(addr: str) -> Optional[int]:
    """ERC-20 totalSupply() via eth_call. None if it reverts / no data."""
    call = {"method": "eth_call", "params": [{"to": addr, "data": "0x18160ddd"}, "latest"]}
    res = rpc_batch([call])[0]
    if not res or res.get("error") is not None:
        return None
    out = res.get("result") or "0x"
    if len(out) < 3:
        return None
    try:
        val = int(out, 16)
    except ValueError:
        return None
    return val or None


def honeypot_simulation(tok: dict) -> None:
    """MASTERPLAN §5 gate 'Honeypot-Sim': simulate a BUY then a SELL via QuoterV2 over
    plain RPC. The buy direction (WETH->token) always worked (that's how holders got in);
    the SELL direction (token->WETH) is where honeypots bite — transfer-blocking and
    sell-disabled tokens make the sell quote revert. We find the fee tier that prices the
    buy, then quote the sell of exactly what the buy would yield, and compute round-trip
    loss. Sell-revert => strong honeypot FLAG; loss beyond ~2x the pool fee => high-tax FLAG.

    Limits (documented): a quoter path exercises the pool's swap + token transfer callback,
    so it catches the common transfer-gating honeypots, but NOT tax logic that only triggers
    on real EOA transfers with state changes. A fork-based buy->approve->sell with a funded
    wallet remains the deeper follow-up; this is the RPC-only subset and it is binding for
    the sell-revert case."""
    addr = tok["address"]
    buy_out = None
    used_fee = None
    for fee in V3_FEE_TIERS:
        buy_out = _quote(WETH, addr, HONEYPOT_PROBE_WEI, fee)
        if buy_out:
            used_fee = fee
            break
    if not buy_out:
        # No v3 quote at any tier (token may trade on v2 only) — cannot RPC-simulate here.
        tok["gates"]["honeypot_sim"] = {"pass": None,
            "detail": "kein v3-Quote (evtl. nur v2) — RPC-Sim nicht möglich"}
        return

    sell_out = _quote(addr, WETH, buy_out, used_fee)
    if sell_out is None:
        tok["gates"]["honeypot_sim"] = {"pass": False,
            "detail": f"VERKAUF revertet bei {used_fee/10000:.2f}% — Honeypot-Verdacht"}
        _gate(tok, "honeypot_sim", False, f"Honeypot: Verkauf revertet (Fee-Tier {used_fee/10000:.2f}%)")
        tok["flags"].append("Honeypot-Verdacht: Verkauf-Simulation revertet")
        return

    loss = 1.0 - (sell_out / HONEYPOT_PROBE_WEI)
    detail = f"Roundtrip-Verlust {loss*100:.1f}% (Kauf+Verkauf @ {used_fee/10000:.2f}%)"
    if loss > HONEYPOT_MAX_ROUNDTRIP_LOSS:
        # High round-trip LOSS is NOT auto-reject: on thin/fragmented v3 liquidity the
        # quoter overstates loss (verified false positive: ARROW read 38.9% here but is
        # clean under the fork probe). So flag + require confirmation via the fork test
        # (contracts/test/fork/Task12CandidatesFork.t.sol) before any basket decision.
        # This remains candidate-only; only an Admission receipt can bind launch status.
        # Only a SELL REVERT (above) is a hard reject.
        tok["gates"]["honeypot_sim"] = {"pass": None,
            "detail": detail + " — FLAG: Fork-Probe zur Bestätigung nötig (kann Fehlalarm bei dünner v3-Liquidität sein)"}
        _gate(tok, "honeypot_sim", None, f"Hoher Roundtrip-Verlust {loss*100:.1f}% — Fork-Probe nötig (kein Auto-Reject)")
        tok["flags"].append(
            f"Hoher Roundtrip-Verlust {loss*100:.1f}% (Quoter) — mit dem candidate-only "
            "Task12CandidatesFork.t.sol prüfen; "
            f"kann Fehlalarm bei dünner/fragmentierter v3-Liquidität sein")
    else:
        tok["gates"]["honeypot_sim"] = {"pass": True, "detail": detail}
        _gate(tok, "honeypot_sim", True, detail)


def lp_lock_check(tok: dict) -> None:
    """MASTERPLAN §5 gate 'Halter-Klumpen' + LP-Lock (best effort via Blockscout holders).
    Fetches the token's top holders and computes: burned/dead supply share (counts as
    locked away) and the largest single NON-pool, NON-contract holder share. A single EOA
    over 35% is a concentration FLAG.

    Limits (documented): true v3/v4 LP-lock verification needs the position NFT owner +
    a curated locker-contract registry for chain 4663 (none public yet); pool contracts are
    detected heuristically (is a holder a known pool address from our pool list) and by the
    Blockscout is_contract flag. Concentration is the measurable, binding part today."""
    addr = tok["address"]
    pool_addrs = {p["address"].lower() for p in tok["pools"]}
    try:
        doc = http_json(f"{BLOCKSCOUT_BASE}/tokens/{addr}/holders")
    except Exception as e:  # noqa: BLE001 — network hiccup shouldn't kill the scan
        tok["gates"]["lp_lock"] = {"pass": None, "detail": f"Holder-Abruf fehlgeschlagen ({e})"}
        return

    items = (doc or {}).get("items") or []
    if not items:
        tok["gates"]["lp_lock"] = {"pass": None, "detail": "keine Holder-Daten"}
        return

    # Normalise against the REAL on-chain total supply (not just the top-holder page),
    # so shares mean "% of all tokens", not "% of the top slice".
    supply = _total_supply(addr)
    page_total = 0.0
    burned = 0.0
    top_eoa_share = 0.0
    top_eoa_addr = None
    parsed = []
    for h in items:
        try:
            val = float(h.get("value") or 0)
        except (TypeError, ValueError):
            val = 0.0
        haddr = ((h.get("address") or {}).get("hash") or "").lower()
        is_contract = bool((h.get("address") or {}).get("is_contract"))
        parsed.append((haddr, val, is_contract))
        page_total += val
    denom = float(supply) if supply else (page_total if page_total > 0 else 1.0)
    for haddr, val, is_contract in parsed:
        share = val / denom
        if haddr in BURN_ADDRESSES:
            burned += share
        elif haddr in pool_addrs or is_contract:
            continue  # pool / locker / router liquidity — not a concentration risk
        else:
            if share > top_eoa_share:
                top_eoa_share = share
                top_eoa_addr = haddr

    slice_note = "" if supply else " (Top-Slice — kein totalSupply)"
    detail = f"größter EOA-Holder {top_eoa_share*100:.1f}%{slice_note}, burned {burned*100:.1f}%"
    tok["onchain"]["holders_top"] = {"top_eoa": top_eoa_addr, "top_eoa_share": round(top_eoa_share, 4),
                                     "burned_share": round(burned, 4), "supply_known": bool(supply)}
    if top_eoa_share > GATE_MAX_TOP_HOLDER_SHARE:
        tok["gates"]["lp_lock"] = {"pass": False, "detail": detail + " — Klumpenrisiko"}
        _gate(tok, "concentration", False, f"Halter-Klumpen: 1 EOA hält {top_eoa_share*100:.1f}%")
        tok["flags"].append(f"Konzentration: größter EOA {top_eoa_share*100:.1f}% ({(top_eoa_addr or '')[:10]}…)")
    else:
        tok["gates"]["lp_lock"] = {"pass": True, "detail": detail}
        _gate(tok, "concentration", True, detail)


# ------------------------------------------------------------------ layer 3: ranking

def percentile(values: list[float], v: float) -> float:
    """Fraction of the field at or below v (mean rank for ties). Range (0, 1]."""
    if not values:
        return 0.0
    less = sum(1 for x in values if x < v)
    equal = sum(1 for x in values if x == v)
    return (less + 0.5 * equal) / len(values)


# Momentum (MASTERPLAN §5: 3-Wochen-Lookback, Liu/Tsyvinski/Wu). Winsorized at ±100%
# so a freshly-eligible token cannot dominate on a launch-spike ('Neulinge saturieren').
MOMENTUM_LOOKBACK_DAYS = 21.0
MOMENTUM_MIN_DAYS = 14.0   # accept the nearest snapshot between 14 and 35 days old
MOMENTUM_MAX_DAYS = 35.0
MOMENTUM_WINSOR = 1.0      # cap |ln(now/past)| at 1.0


def _price_at_lookback(history: dict, addr: str, now: datetime) -> Optional[float]:
    """The token's price from the stored snapshot closest to ~21 days ago (within the
    14–35 day window). None if no snapshot in range carries a price for this token."""
    best_price = None
    best_gap = None
    for run in (history.get("runs") or []):
        ts = run.get("ts")
        if not ts:
            continue
        try:
            when = datetime.fromisoformat(ts.replace("Z", "+00:00"))
        except ValueError:
            continue
        age_days = (now - when).total_seconds() / 86400.0
        if age_days < MOMENTUM_MIN_DAYS or age_days > MOMENTUM_MAX_DAYS:
            continue
        entry = (run.get("prices") or {}).get(addr)
        price = entry.get("price_usd") if entry else None
        if price is None or price <= 0:
            continue
        gap = abs(age_days - MOMENTUM_LOOKBACK_DAYS)
        if best_gap is None or gap < best_gap:
            best_gap = gap
            best_price = float(price)
    return best_price


def _compute_momentum(survivors: list[dict]) -> bool:
    """Attach a winsorized 21-day log-return to each survivor as tok['_momentum'].
    Returns True only if EVERY survivor has a valid lookback price — otherwise momentum
    is left off entirely so the score weighting stays internally consistent this run."""
    history = load_price_history()
    now = datetime.now(timezone.utc)
    values = []
    for t in survivors:
        past = _price_at_lookback(history, t["address"], now)
        cur = t.get("price_usd")
        if past is None or cur is None or cur <= 0:
            t["_momentum"] = None
            continue
        import math
        m = math.log(cur / past)
        m = max(-MOMENTUM_WINSOR, min(MOMENTUM_WINSOR, m))
        t["_momentum"] = m
        values.append(m)
    return len(values) == len(survivors) and len(survivors) > 0


def rank_survivors(survivors: list[dict]) -> None:
    """Percentile score over expensive-to-fake signals. volume_consistency =
    min(vol24h, 2*liquidity) — volume beyond 2x the pool depth earns no extra credit
    (anti wash-trading, MASTERPLAN 'bereinigtes Stetigkeits-Volumen').

    Weighting depends on whether 3-week momentum is available (needs >= ~14 days of
    persisted price history):
      - momentum available:  0.35*mom + 0.30*liq + 0.15*holders + 0.20*volcons
        (mirrors MASTERPLAN §5, momentum is the top expensive-to-fake signal with alpha)
      - not yet available:   0.40*liq + 0.30*holders + 0.30*volcons  (weights sum to 1.0)

    NOTE (MASTERPLAN §5): with a small survivor universe, percentile ranking is noisy
    ('Mini-Universum macht Perzentil-Ranking zu Rauschen') — scores are only meaningful
    relative to this run's field."""
    if not survivors:
        return
    have_momentum = _compute_momentum(survivors)

    liqs = [t["liquidity_usd"] for t in survivors]
    holders = [float(t["holders"] or 0) for t in survivors]
    volcons = [min(t["vol24h_usd"], 2.0 * t["liquidity_usd"]) for t in survivors]
    moms = [t.get("_momentum") for t in survivors] if have_momentum else []

    for t in survivors:
        vc = min(t["vol24h_usd"], 2.0 * t["liquidity_usd"])
        pct_liq = percentile(liqs, t["liquidity_usd"])
        pct_hold = percentile(holders, float(t["holders"] or 0))
        pct_vc = percentile(volcons, vc)
        parts = {
            "pct_liquidity": round(pct_liq, 4),
            "pct_holders": round(pct_hold, 4),
            "pct_volume_consistency": round(pct_vc, 4),
            "volume_consistency_usd": round(vc, 2),
            "momentum": None,
            "pct_momentum": None,
        }
        if have_momentum:
            m = t["_momentum"]
            pct_mom = percentile(moms, m)
            parts["momentum"] = round(m, 4)
            parts["pct_momentum"] = round(pct_mom, 4)
            score = 0.35 * pct_mom + 0.30 * pct_liq + 0.15 * pct_hold + 0.20 * pct_vc
        else:
            score = 0.40 * pct_liq + 0.30 * pct_hold + 0.30 * pct_vc
        t["score_parts"] = parts
        t["score"] = round(score, 4)
    survivors.sort(key=lambda t: (t["score"], t["liquidity_usd"]), reverse=True)


def load_price_history() -> dict:
    """Read the persisted price-history file (or an empty shell if none / unreadable)."""
    if PRICE_HISTORY_FILE.exists():
        try:
            return json.loads(PRICE_HISTORY_FILE.read_text())
        except (json.JSONDecodeError, OSError):
            pass
    return {"runs": []}


def persist_price_history(universe: dict[str, dict], run_ts: str) -> None:
    """Append this run's prices so future runs can compute 3-week momentum (Layer 3 TODO)."""
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    history: dict[str, Any] = {"runs": []}
    if PRICE_HISTORY_FILE.exists():
        try:
            history = json.loads(PRICE_HISTORY_FILE.read_text())
        except (json.JSONDecodeError, OSError):
            log("    warning: price-history.json unreadable, starting fresh")
    prices = {
        a: {"symbol": t["symbol"], "price_usd": t["price_usd"]}
        for a, t in universe.items()
        if t["price_usd"] is not None
    }
    history.setdefault("runs", []).append({"ts": run_ts, "prices": prices})
    PRICE_HISTORY_FILE.write_text(json.dumps(history, indent=1))
    log(f"[State] {len(prices)} Preise persistiert -> {PRICE_HISTORY_FILE.name} "
        f"({len(history['runs'])} Läufe insgesamt; Momentum ab ~21 Tagen Historie berechenbar)")


# ------------------------------------------------------- layer 4: social (advisory)

def fetch_social(tok: dict) -> None:
    """DexScreener token profile: websites/socials. ADVISORY ONLY — never scored.
    Rationale (MASTERPLAN §5): cheap, purchasable signals may brake, never accelerate."""
    doc = http_json(DEXSCREENER_TOKEN_URL.format(address=tok["address"]))
    pairs = (doc or {}).get("pairs") or []
    websites: list[str] = []
    socials: list[str] = []
    for p in pairs:
        if (p.get("chainId") or "").lower() != "robinhood":
            continue
        info = p.get("info") or {}
        for w in info.get("websites") or []:
            u = w.get("url")
            if u and u not in websites:
                websites.append(u)
        for s in info.get("socials") or []:
            u = s.get("url")
            if u and u not in socials:
                socials.append(u)
    tok["social"] = {
        "has_socials": bool(websites or socials),
        "websites": websites,
        "socials": socials,
        "note": "NUR beratend (Etage 4) — geht NIE in den Score ein",
    }
    if not (websites or socials):
        tok["flags"].append("Kein DexScreener-Profil (Website/Socials) — beratender Hinweis, nicht bindend")


def nativeness_check(tok: dict) -> None:
    """Phase 0 is native-Robinhood-Chain-memes only. Flags known non-native tokens
    (bridged platform/L1 tokens that pass the mechanical gates). Curated for now —
    true bridge-provenance detection needs a bridge-contract registry for 4663.
    A non-native hit removes the token from the basket TOP-5 recommendation."""
    addr = (tok["address"] or "").lower()
    sym = (tok["symbol"] or "").upper()
    if addr in NON_NATIVE_ADDRS or sym in NON_NATIVE_SYMBOLS:
        tok["native"] = False
        tok["flags"].append(
            f"NICHT-NATIV: '{sym}' ist ein bekanntes Multichain-/Bridged-Projekt — "
            f"Phase-0-Korb ist native-only, daher aus TOP-5-Empfehlung ausgeschlossen"
        )
    else:
        # Not on the denylist. We cannot cryptographically prove nativeness without a
        # bridge registry, so this is 'presumed native, unverified provenance'.
        tok["native"] = None


# ------------------------------------------------------------------------- reporting

def _f(x: Any) -> Optional[float]:
    try:
        return float(x) if x is not None else None
    except (TypeError, ValueError):
        return None


def _i(x: Any) -> Optional[int]:
    try:
        return int(x) if x is not None else None
    except (TypeError, ValueError):
        return None


def _parse_ts(s: Optional[str]) -> Optional[datetime]:
    if not s:
        return None
    try:
        return datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        return None


def _usd(x: Optional[float]) -> str:
    if x is None:
        return "n/a"
    if x >= 1_000_000:
        return f"${x / 1_000_000:.1f}M"
    if x >= 1_000:
        return f"${x / 1_000:.0f}k"
    return f"${x:.0f}"


def _ratio(x: Optional[float]) -> str:
    """Broken/empty pools (reserve ~ 0) produce astronomically large ratios — cap the display."""
    if x is None:
        return "n/a"
    return f"{x:.1f}" if x <= 999 else ">999"


def render_markdown(run_ts: str, universe: dict[str, dict], survivors: list[dict],
                    rejected: list[dict]) -> str:
    # Basket recommendation excludes known non-native tokens (Phase 0 native-only).
    native = [t for t in survivors if t.get("native") is not False]
    non_native = [t for t in survivors if t.get("native") is False]
    top5 = native[:5]
    lines: list[str] = []
    a = lines.append
    a(f"# mETF Discovery-Report — {run_ts[:10]}")
    a("")
    a("> **NON-BINDING / NICHT LAUNCHFÄHIG:** Dieser `latest`-Report ist nur Discovery. "
      "Ein Admission-Receipt entsteht ausschließlich über den expliziten `admission`-Befehl.")
    a("")
    a(f"Chain: Robinhood Chain (4663) · Lauf: {run_ts} · Universum: {len(universe)} Token "
      f"· Gates bestanden: {len(survivors)} · abgelehnt: {len(rejected)}")
    a("")
    a(f"Harte Gates (Etage 2, alle Pflicht): Liquidität ≥ {_usd(GATE_MIN_LIQUIDITY_USD)} · "
      f"FDV ≥ {_usd(GATE_MIN_FDV_USD)} · Pool-Alter ≥ {GATE_MIN_POOL_AGE_DAYS:.0f}d · "
      f"Vol24h/Liq ≤ {GATE_MAX_VOL_LIQ_RATIO:.0f} · Holder ≥ {GATE_MIN_HOLDERS} · "
      f"kein Infra-/Aktien-Token · Bytecode vorhanden · Honeypot-Verkaufssim · "
      f"Halter-Konzentration ≤ {GATE_MAX_TOP_HOLDER_SHARE*100:.0f}%. "
      f"Owner-Check & Nativeness = Flagge; Fork-Honeypot & LP-NFT-Lock = TODO (siehe README).")
    a("")
    a("## TOP 5 (Etage 3 — Score-Ranking, native-only für den Korb)")
    a("")
    a("| # | Symbol | Score | Liquidität | FDV | Holder | Vol 24h | Vol/Liq | Alter | Owner | Socials | Adresse |")
    a("|---|--------|-------|-----------|-----|--------|---------|---------|-------|-------|---------|---------|")
    for i, t in enumerate(top5, 1):
        owner_s = "renounced" if (t["onchain"].get("owner") or {}).get("status") == "ownerless" else "⚠️ OWNED"
        soc = "ja" if (t["social"] or {}).get("has_socials") else "nein"
        age = t["oldest_pool_age_days"]
        a(f"| {i} | **{t['symbol']}** | {t['score']:.3f} | {_usd(t['liquidity_usd'])} | "
          f"{_usd(t['fdv_usd'] or t['market_cap_usd'])} | {t['holders']} | {_usd(t['vol24h_usd'])} | "
          f"{_ratio(t['vol_liq_ratio'])} | {age:.1f}d | {owner_s} | {soc} | `{t['address']}` |")
    a("")
    if len(native) > 5:
        a(f"Weitere native Überlebende (Rang 6–{len(native)}): "
          + ", ".join(f"{t['symbol']} ({t['score']:.3f})" for t in native[5:]))
        a("")
    if non_native:
        a("**Aus der Korb-Empfehlung ausgeschlossen (nicht-nativ, Phase 0 = native-only):** "
          + ", ".join(f"{t['symbol']}" for t in non_native))
        a("")

    # Diff against the current Phase-0 basket
    a("## Abgleich mit aktuellem Phase-0-Korb")
    a("")
    top5_addrs = {t["address"] for t in top5}
    for addr, sym in CURRENT_BASKET.items():
        t = universe.get(addr)
        if addr in top5_addrs:
            rank = next(i for i, x in enumerate(top5, 1) if x["address"] == addr)
            a(f"- ✅ **{sym}** — im Scanner-TOP-5 (Rang {rank})")
        elif t and not t["gate_fails"]:
            rank = next((i for i, x in enumerate(survivors, 1) if x["address"] == addr), None)
            a(f"- ⚠️ **{sym}** — besteht alle Gates, aber nur Rang {rank} (nicht TOP 5)")
        elif t:
            a(f"- ❌ **{sym}** — scheitert aktuell an Gates: {'; '.join(t['gate_fails'])}")
        else:
            a(f"- ❌ **{sym}** — im Scan nicht gefunden!")
    new_entries = [t for t in top5 if t["address"] not in CURRENT_BASKET]
    if new_entries:
        a(f"- 🆕 Neu im TOP 5 (nicht im Korb): " + ", ".join(t["symbol"] for t in new_entries))
    a("")
    a("> Phase 0 = fester Korb, KEINE automatische Rotation (MASTERPLAN §5). Dieser Abgleich")
    a("> ist reine Information für den Wochen-Report; Korb-Änderungen sind Founder-Entscheidungen.")
    a("")

    # Flags on survivors (advisory)
    flagged = [t for t in survivors if t["flags"]]
    if flagged:
        a("## Flaggen (beratend, NICHT bindend)")
        a("")
        for t in flagged:
            for fl in t["flags"]:
                a(f"- **{t['symbol']}**: {fl}")
        a("")

    # Rejected tokens with per-gate reasons
    a("## Abgelehnte Token (Etage 2 — Grund pro Gate)")
    a("")
    a("| Symbol | Holder | Liquidität | Ablehnungsgründe |")
    a("|--------|--------|-----------|------------------|")
    rejected_sorted = sorted(rejected, key=lambda t: (t["liquidity_usd"], t["holders"] or 0), reverse=True)
    for t in rejected_sorted:
        sym = t["symbol"] or t["address"][:10]
        reasons = "; ".join(t["gate_fails"]) or "—"
        a(f"| {sym} | {t['holders'] if t['holders'] is not None else 'n/a'} | "
          f"{_usd(t['liquidity_usd']) if t['pools'] else '—'} | {reasons} |")
    a("")
    a("## Offene Prüfungen (TODO, vor Launch-Entscheidung manuell abdecken)")
    a("")
    a("- **Honeypot-Simulation** (bindend, sobald implementiert): Kauf→Verkauf-Roundtrip per Trace-API simulieren.")
    a("- **LP-Lock-Check** (bindend, sobald implementiert): LP-Holder klassifizieren (Burn/Locker/EOA), Mindest-Lock-Wert.")
    a("- **Momentum** (Etage 3): 3-Wochen-TWAP — Preishistorie wird ab jetzt in `state/price-history.json` gesammelt.")
    a("- **Etage 5 Tripwires**: 24/7-Monitoring ist kein Batch-Job — separater Watchdog-Prozess (siehe README).")
    a("- **Holder-Klumpen-Deckel**: Top-Holder-Konzentration (Contracts/Locker/Pools rausrechnen) — braucht Holder-Listen-Analyse.")
    a("")
    a("*Automatisch erzeugt von `scanner/scan.py`. Etage 4 (Socials) ist rein beratend und geht nie in den Score ein.*")
    return "\n".join(lines)


# ------------------------------------------------------------------------------ main

def legacy_main() -> int:
    run_dt = datetime.now(timezone.utc)
    run_ts = run_dt.strftime("%Y-%m-%dT%H:%M:%SZ")
    iso_date = run_dt.date().isoformat()
    log(f"mETF NON-BINDING discovery — {run_ts} — chain {CHAIN_ID}")

    # Layer 1 — discovery
    universe: dict[str, dict] = {}
    discover_geckoterminal(universe)
    discover_blockscout(universe)

    # Layer 2 — hard gates (cheap ones first to save API calls)
    log("[Layer 2] hard gates ...")
    survivors: list[dict] = []
    rejected: list[dict] = []
    cheap_pass: list[dict] = []
    for tok in universe.values():
        aggregate_metrics(tok)
        if apply_cheap_gates(tok):
            cheap_pass.append(tok)
        else:
            # Record holder gate from already-known data (no extra API call for losers).
            if tok["holders"] is not None:
                _gate(tok, "holders", tok["holders"] >= GATE_MIN_HOLDERS,
                      f"{tok['holders']} Holder {'>=' if tok['holders'] >= GATE_MIN_HOLDERS else '<'} {GATE_MIN_HOLDERS}")
            else:
                tok["gates"]["holders"] = {"pass": None, "detail": "nicht abgefragt (bereits an billigen Gates gescheitert)"}
            rejected.append(tok)
    log(f"    cheap gates: {len(cheap_pass)}/{len(universe)} weiter")

    for tok in cheap_pass:
        log(f"    deep checks: {tok['symbol']} ({tok['address'][:10]}…)")
        ok = apply_holders_gate(tok)
        ok = apply_onchain_gates(tok) and ok
        (survivors if ok else rejected).append(tok)
    log(f"    hard gates passed: {len(survivors)}")

    # Layer 3 — ranking
    log("[Layer 3] ranking ...")
    rank_survivors(survivors)

    # Layer 4 — social signals (advisory) + nativeness (Phase-0 native-only)
    log("[Layer 4] social signals (advisory) + nativeness ...")
    for tok in survivors:
        fetch_social(tok)
        nativeness_check(tok)

    # Basket TOP-5 recommendation excludes known non-native tokens (Phase 0 native-only).
    native_survivors = [t for t in survivors if t.get("native") is not False]

    # State for future momentum computation
    persist_price_history(universe, run_ts)

    # Output
    REPORTS_DIR.mkdir(parents=True, exist_ok=True)
    report = {
        "report_type": "metf.discovery.non-binding",
        "binding": False,
        "launchable": False,
        "run_ts": run_ts,
        "chain_id": CHAIN_ID,
        "thresholds": {
            "min_liquidity_usd": GATE_MIN_LIQUIDITY_USD,
            "min_fdv_usd": GATE_MIN_FDV_USD,
            "min_pool_age_days": GATE_MIN_POOL_AGE_DAYS,
            "max_vol_liq_ratio": GATE_MAX_VOL_LIQ_RATIO,
            "min_holders": GATE_MIN_HOLDERS,
        },
        "universe_size": len(universe),
        "survivors": [t["address"] for t in survivors],
        "top5": [t["address"] for t in native_survivors[:5]],
        "top5_excludes_non_native": [t["address"] for t in survivors if t.get("native") is False],
        "current_basket": CURRENT_BASKET,
        "tokens": universe,
    }
    json_path = REPORTS_DIR / f"scan-{iso_date}.json"
    json_path.write_text(json.dumps(report, indent=1, ensure_ascii=False))
    md = render_markdown(run_ts, universe, survivors, rejected)
    md_path = REPORTS_DIR / f"scan-{iso_date}.md"
    md_path.write_text(md)
    log(f"[Output] {json_path}")
    log(f"[Output] {md_path}")
    print(md)
    return 0


def main(argv: Optional[list[str]] = None) -> int:
    """Require an explicit launch admission or non-binding discovery command."""
    args = list(sys.argv[1:] if argv is None else argv)
    if args and args[0] == "admission":
        try:
            from scanner.metf.cli import main as admission_main
        except ModuleNotFoundError:
            # When this file is executed directly, its directory (not the repo
            # root) is on sys.path, so the local namespace is simply ``metf``.
            from metf.cli import main as admission_main
        return admission_main(args[1:])
    if args == ["discovery"]:
        return legacy_main()
    print(
        "usage: python3 scanner/scan.py {admission --chain ... | discovery}",
        file=sys.stderr,
    )
    return 2


if __name__ == "__main__":
    sys.exit(main())
