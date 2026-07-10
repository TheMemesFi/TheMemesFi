from __future__ import annotations

from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timedelta, timezone
import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import patch

from collect_live_quote_probes import (
    CollectorError,
    HttpResponse,
    collect_live_quote_probes,
    main,
)


ROOT = Path(__file__).resolve().parents[1]
SCHEMA = ROOT / "release" / "public-deployment-candidate.schema.json"
CHAIN_ID = 46630
COMMIT = "a" * 40
ENDPOINT = "https://thememeetf.com/api/quote"
ORIGIN = "https://thememeetf.com"
EXPLORER = "https://explorer.testnet.chain.robinhood.com"
RECEIVED_TIMESTAMP = 1_800_000_005
QUOTED_TIMESTAMP = RECEIVED_TIMESTAMP - 5
MODES = ("finalizedBuy", "recoverySell", "degradedSell")


def address(number: int) -> str:
    return "0x{:040x}".format(number)


def hash32(number: int) -> str:
    return "0x{:064x}".format(number)


def sha256(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def canonical(value: object) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def service_identity(receipt: dict) -> str:
    payload = {
        "format": "metf.quote-service-identity-v1",
        "chainId": receipt["chainId"],
        "gitCommit": receipt["gitCommit"],
        "deploymentReceiptSha256": receipt["evidence"]["deploymentReceipt"]["sha256"],
        "buildInfoSha256": receipt["evidence"]["buildInfo"]["sha256"],
        "canonicalCheckpointSha256": receipt["evidence"]["canonicalCheckpoint"]["sha256"],
        "sourceVerificationSha256": receipt["evidence"]["sourceVerification"]["sha256"],
        "endpoint": receipt["quoteService"]["endpoint"],
        "serviceVersion": receipt["quoteService"]["serviceVersion"],
        "serviceArtifactSha256": receipt["quoteService"]["serviceArtifactSha256"],
        "routeHash": receipt["routeHash"],
        "poolId": receipt["canonicalPoolKey"]["poolId"],
        "underlyingInfrastructure": receipt["underlyingInfrastructure"],
        "gasPolicy": receipt["quoteService"]["gasPolicy"],
    }
    return sha256(canonical(payload))


def public_receipt() -> dict:
    project_names = (
        "metf",
        "basketVault",
        "zapRouter",
        "feeCollector",
        "feeHook",
        "genesisEscrow",
        "liquiditySeedEscrow",
        "liquidityLock",
    )
    contracts = {
        name: {
            "address": address(index + 1),
            "codehash": hash32(index + 1),
            "deploymentTx": hash32(index + 101),
            "sourceVerificationUrl": "{}/address/{}?tab=contract".format(EXPLORER, address(index + 1)),
            "sourceVerificationStatus": "verified",
        }
        for index, name in enumerate(project_names)
    }
    symbols = ("CASHCAT", "DIH", "ARROW", "MARIAN", "4663")
    tokens = [
        {
            "index": index,
            "symbol": symbol,
            "address": address(20 + index),
            "decimals": 18,
            "codehash": hash32(20 + index),
        }
        for index, symbol in enumerate(symbols)
    ]
    underlying_names = ("weth", "v2Router", "v2Factory", "v3Router", "v3Factory", "v3QuoterV2")
    underlying = {
        name: {"address": address(50 + index), "codehash": hash32(50 + index)}
        for index, name in enumerate(underlying_names)
    }
    routes = []
    for index, token in enumerate(tokens):
        venue = "v2" if index % 2 == 0 else "v3"
        routes.append(
            {
                "index": index,
                "token": token["address"],
                "venue": venue,
                "router": underlying["v2Router" if venue == "v2" else "v3Router"]["address"],
                "factory": underlying["v2Factory" if venue == "v2" else "v3Factory"]["address"],
                "pool": address(30 + index),
                "fee": 0 if venue == "v2" else 3000,
                "poolCodehash": hash32(30 + index),
            }
        )
    prefix = "release/evidence/{}/{}".format(CHAIN_ID, COMMIT)
    receipt = {
        "receiptType": "metf.phase0.public-deployment-candidate",
        "schemaVersion": 1,
        "status": "launch-candidate",
        "chainId": CHAIN_ID,
        "networkName": "Robinhood Chain Testnet",
        "gitCommit": COMMIT,
        "compiler": {"version": "0.8.26", "evmVersion": "cancun"},
        "deploymentBlock": {"number": 100, "hash": hash32(100), "timestamp": 1_800_000_000},
        "contracts": contracts,
        "tokens": tokens,
        "routes": routes,
        "routeHash": hash32(90),
        "canonicalPoolKey": {
            "currency0": address(0),
            "currency1": contracts["metf"]["address"],
            "fee": 3000,
            "tickSpacing": 60,
            "hooks": contracts["feeHook"]["address"],
            "poolId": hash32(91),
        },
        "infrastructure": {
            name: {"address": address(40 + index), "codehash": hash32(40 + index)}
            for index, name in enumerate(("poolManager", "positionManager", "universalRouter", "quoter", "permit2"))
        },
        "underlyingInfrastructure": underlying,
        "quoteService": {
            "status": "verified-live",
            "endpoint": ENDPOINT,
            "serviceVersion": COMMIT,
            "serviceArtifactSha256": "b" * 64,
            "serviceIdentitySha256": "c" * 64,
            "gasPolicy": {
                "poolRouterOverhead": 280_000,
                "zapInBase": 850_000,
                "zapOutBase": 1_300_000,
                "v2Leg": 180_000,
            },
        },
        "evidence": {
            "deploymentReceipt": {"path": prefix + "/deployment.json", "sha256": "d" * 64},
            "buildInfo": {"path": prefix + "/build-info.json", "sha256": "e" * 64},
            "canonicalCheckpoint": {"path": prefix + "/canonical-checkpoint.json", "sha256": "1" * 64},
            "sourceVerification": {"path": prefix + "/source-verification.json", "sha256": "f" * 64},
            "quoteService": {"path": prefix + "/quote-service.json", "sha256": "9" * 64},
        },
        "explorerBaseUrl": EXPLORER,
    }
    receipt["quoteService"]["serviceIdentitySha256"] = service_identity(receipt)
    return receipt


def distribute(total: int) -> list[str]:
    parts = [total // 5] * 5
    for index in range(total % 5):
        parts[index] += 1
    return [str(value) for value in parts]


def costs(project_fee: int) -> dict:
    return {
        "projectFee": str(project_fee),
        "lpFee": "0",
        "underlyingFees": "0",
        "priceImpact": "0",
        "gas": "0",
        "total": str(project_fee),
    }


def route(request: dict, name: str) -> dict:
    amount_in = int(request["amountIn"])
    if request["action"] == "buy":
        expected = 950_000 if name == "pool" else 940_000
        project_fee = amount_in // 100
    else:
        expected = 990_000
        project_fee = 10_000
    minimum = expected * 9_700 // 10_000
    if name == "pool":
        execution = {
            "kind": "pool",
            "amountIn": request["amountIn"],
            "amountOutMinimum": str(minimum),
            "value": request["amountIn"] if request["action"] == "buy" else "0",
        }
    elif request["action"] == "buy":
        execution = {
            "kind": "zapIn",
            "ethSplits": distribute(amount_in - project_fee),
            "minTokenOut": ["1", "1", "1", "1", "1"],
            "expectedTokenRefunds": ["0", "0", "0", "0", "0"],
            "minShares": str(minimum),
            "value": request["amountIn"],
        }
    else:
        execution = {
            "kind": "zapOut",
            "shares": request["amountIn"],
            "minEthPerLeg": ["1", "1", "1", "1", "1"],
            "minTotalEth": str(minimum),
        }
    return {
        "route": name,
        "complete": True,
        "expectedOutput": str(expected),
        "minimumOutput": str(minimum),
        "costs": costs(project_fee),
        "failureBehavior": "The complete route fails closed below its minimum.",
        "execution": execution,
    }


def quote_response(request: dict, call_index: int, quoted_timestamp: int = QUOTED_TIMESTAMP) -> dict:
    degraded = request["degradedPoolExit"] is True
    recovery = request["genesisState"] == 7
    names = ("pool",) if degraded else ("zap",) if recovery else ("pool", "zap")
    response = {
        "schemaVersion": 1,
        "chainId": request["chainId"],
        "serviceVersion": request["serviceVersion"],
        "serviceIdentitySha256": request["serviceIdentitySha256"],
        "serviceArtifactSha256": request["serviceArtifactSha256"],
        "action": request["action"],
        "amountIn": request["amountIn"],
        "poolId": request["poolId"],
        "quotedAtMs": quoted_timestamp * 1_000,
        "blockNumber": str(900 + call_index),
        "blockHash": hash32(900 + call_index),
        "routes": [route(request, name) for name in names],
        "market": None,
    }
    if not degraded:
        response["routeHash"] = request["routeHash"]
    if not degraded and not recovery:
        response["market"] = {
            "indicativeNav": "100",
            "executableEthExit": "96",
            "executableEthExitIncludesProjectFee": True,
            "poolMarketPrice": "101",
            "premiumDiscountBps": 100,
            "basket": [
                {
                    "symbol": symbol,
                    "amountPerMetf": str(index + 1),
                    "startWeightBps": 2000,
                    "currentWeightBps": 2000,
                }
                for index, symbol in enumerate(("CASHCAT", "DIH", "ARROW", "MARIAN", "4663"))
            ],
        }
    return response


class CounterRng:
    def __init__(self) -> None:
        self.calls = 0

    def __call__(self, size: int) -> bytes:
        self.calls += 1
        return self.calls.to_bytes(size, "big")


class LiveTransport:
    def __init__(
        self,
        *,
        status: int = 200,
        cache_control: str = "no-store, max-age=0",
        content_type: str = "application/json; charset=utf-8",
        final_url: str = ENDPOINT,
        identity_drift: bool = False,
        quoted_timestamp: int = QUOTED_TIMESTAMP,
    ) -> None:
        self.status = status
        self.cache_control = cache_control
        self.content_type = content_type
        self.final_url = final_url
        self.identity_drift = identity_drift
        self.quoted_timestamp = quoted_timestamp
        self.calls: list[dict] = []

    def __call__(self, url: str, body: bytes, headers: dict[str, str], timeout: float) -> HttpResponse:
        request = json.loads(body.decode("utf-8"))
        response = quote_response(request, len(self.calls), self.quoted_timestamp)
        if self.identity_drift:
            response["serviceIdentitySha256"] = "0" * 64
        response_body = canonical(response)
        self.calls.append(
            {
                "url": url,
                "body": body,
                "headers": dict(headers),
                "timeout": timeout,
                "request": request,
                "response": response,
                "responseBody": response_body,
            }
        )
        return HttpResponse(
            status=self.status,
            headers={"Cache-Control": self.cache_control, "Content-Type": self.content_type},
            body=response_body,
            final_url=self.final_url,
        )


def fixed_clock() -> datetime:
    return datetime.fromtimestamp(RECEIVED_TIMESTAMP, tz=timezone.utc)


class LiveQuoteProbeCollectorTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        (self.root / "release").mkdir(parents=True)
        shutil.copyfile(SCHEMA, self.root / "release" / SCHEMA.name)
        shutil.copyfile(
            ROOT / "release" / "public-deployment.schema.json",
            self.root / "release" / "public-deployment.schema.json",
        )
        self.receipt = public_receipt()
        self.receipt_path = self.root / "public.json"
        self._save_receipt()

    def tearDown(self) -> None:
        self.temporary.cleanup()

    def _save_receipt(self) -> None:
        self.receipt_path.write_bytes(canonical(self.receipt))

    @property
    def evidence_root(self) -> Path:
        return self.root / "release" / "evidence" / str(CHAIN_ID) / COMMIT

    def test_collects_three_real_challenges_and_content_addresses_exact_wire_bodies(self) -> None:
        transport = LiveTransport()
        rng = CounterRng()

        probes = collect_live_quote_probes(
            self.receipt_path,
            repo_root=self.root,
            transport=transport,
            rng=rng,
            clock=fixed_clock,
            timeout=12.5,
        )

        self.assertEqual(tuple(probes), MODES)
        self.assertEqual(len(transport.calls), 3)
        self.assertEqual(rng.calls, 6)
        accounts = {call["request"]["account"] for call in transport.calls}
        amounts = {call["request"]["amountIn"] for call in transport.calls}
        self.assertEqual(len(accounts), 3)
        self.assertEqual(len(amounts), 3)
        for call in transport.calls:
            self.assertEqual(call["url"], ENDPOINT)
            self.assertEqual(call["timeout"], 12.5)
            self.assertEqual(call["headers"]["Origin"], ORIGIN)
            self.assertEqual(call["headers"]["Sec-Fetch-Site"], "same-origin")
            self.assertEqual(call["headers"]["Content-Type"], "application/json")
            self.assertEqual(call["headers"]["Accept"], "application/json")
            self.assertEqual(call["headers"]["Cache-Control"], "no-store")

        self.assertNotIn("routeHash", transport.calls[2]["request"])
        self.assertNotIn("routeHash", transport.calls[2]["response"])
        self.assertEqual(len(list(self.evidence_root.iterdir())), 6)
        for index, mode in enumerate(MODES):
            probe = probes[mode]
            self.assertEqual(set(probe), {"status", "observedBlock", "request", "response", "passedAtUtc"})
            self.assertEqual(probe["status"], "passed")
            self.assertEqual(probe["passedAtUtc"], "2027-01-15T08:00:05.000Z")
            self.assertEqual(probe["observedBlock"]["number"], 900 + index)
            self.assertEqual(probe["observedBlock"]["hash"], hash32(900 + index))
            self.assertEqual(probe["observedBlock"]["timestamp"], QUOTED_TIMESTAMP)
            for kind, wire_body in (
                ("request", transport.calls[index]["body"]),
                ("response", transport.calls[index]["responseBody"]),
            ):
                reference = probe[kind]
                path = self.root / reference["path"]
                self.assertTrue(path.is_file())
                self.assertEqual(path.read_bytes(), wire_body)
                self.assertEqual(reference["sha256"], sha256(wire_body))
                self.assertIn(reference["sha256"], path.name)

    def test_rejects_http_redirect_cache_or_content_type_drift_before_writing(self) -> None:
        cases = (
            (LiveTransport(status=503), "HTTP 200"),
            (LiveTransport(cache_control="max-age=0"), "no-store"),
            (LiveTransport(content_type="text/html"), "Content-Type"),
            (LiveTransport(final_url="https://www.thememeetf.com/api/quote"), "endpoint"),
        )
        for transport, message in cases:
            with self.subTest(message=message):
                with self.assertRaisesRegex(CollectorError, message):
                    collect_live_quote_probes(
                        self.receipt_path,
                        repo_root=self.root,
                        transport=transport,
                        rng=CounterRng(),
                        clock=fixed_clock,
                    )
                self.assertFalse(self.evidence_root.exists())

    def test_rejects_response_identity_or_freshness_drift_before_writing(self) -> None:
        cases = (
            (LiveTransport(identity_drift=True), "identity|differs from request"),
            (LiveTransport(quoted_timestamp=RECEIVED_TIMESTAMP - 16), "15 seconds|fresh"),
            (LiveTransport(quoted_timestamp=RECEIVED_TIMESTAMP + 1), "future|fresh"),
        )
        for transport, message in cases:
            with self.subTest(message=message):
                with self.assertRaisesRegex(CollectorError, message):
                    collect_live_quote_probes(
                        self.receipt_path,
                        repo_root=self.root,
                        transport=transport,
                        rng=CounterRng(),
                        clock=fixed_clock,
                    )
                self.assertFalse(self.evidence_root.exists())

    def test_rejects_even_one_microsecond_beyond_the_exact_fifteen_second_limit(self) -> None:
        def late_clock() -> datetime:
            return datetime.fromtimestamp(QUOTED_TIMESTAMP + 15, tz=timezone.utc) + timedelta(microseconds=1)

        with self.assertRaisesRegex(CollectorError, "15 seconds"):
            collect_live_quote_probes(
                self.receipt_path,
                repo_root=self.root,
                transport=LiveTransport(),
                rng=CounterRng(),
                clock=late_clock,
            )
        self.assertFalse(self.evidence_root.exists())

    def test_rejects_a_receipt_with_an_underived_service_identity_without_network_io(self) -> None:
        self.receipt["quoteService"]["serviceIdentitySha256"] = "f" * 64
        self._save_receipt()
        transport = LiveTransport()
        with self.assertRaisesRegex(CollectorError, "derived"):
            collect_live_quote_probes(
                self.receipt_path,
                repo_root=self.root,
                transport=transport,
                rng=CounterRng(),
                clock=fixed_clock,
            )
        self.assertEqual(transport.calls, [])
        self.assertFalse(self.evidence_root.exists())

    def test_cli_returns_one_without_traceback_or_partial_evidence(self) -> None:
        stderr = io.StringIO()
        stdout = io.StringIO()
        with redirect_stderr(stderr), redirect_stdout(stdout):
            status = main(
                [str(self.receipt_path), "--repo-root", str(self.root)],
                transport=LiveTransport(status=503),
                rng=CounterRng(),
                clock=fixed_clock,
            )
        self.assertEqual(status, 1)
        self.assertEqual(stdout.getvalue(), "")
        self.assertIn("live quote probe collection failed", stderr.getvalue())
        self.assertNotIn("Traceback", stderr.getvalue())
        self.assertFalse(self.evidence_root.exists())

    def test_rolls_back_already_published_files_if_atomic_commit_fails(self) -> None:
        real_link = os.link
        calls = 0

        def fail_second(source: object, target: object) -> None:
            nonlocal calls
            calls += 1
            if calls == 2:
                raise OSError("simulated commit failure")
            real_link(source, target)

        with patch("collect_live_quote_probes.os.link", side_effect=fail_second):
            with self.assertRaisesRegex(OSError, "simulated"):
                collect_live_quote_probes(
                    self.receipt_path,
                    repo_root=self.root,
                    transport=LiveTransport(),
                    rng=CounterRng(),
                    clock=fixed_clock,
                )
        self.assertTrue(self.evidence_root.is_dir())
        self.assertEqual(list(self.evidence_root.iterdir()), [])


if __name__ == "__main__":
    unittest.main()
