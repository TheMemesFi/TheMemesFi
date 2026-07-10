from __future__ import annotations

import hashlib
import json
import subprocess
import tempfile
import unittest
from pathlib import Path

from scanner.metf.admission_input import (
    BASKET_4663,
    InputValidationError,
    load_admission_input,
)
from scanner.tests.helpers import (
    AdmissionInputFixture,
    DEPLOYMENT_COMMIT,
    EVIDENCE_COMMIT,
    ROUTE_HASH,
    address,
    hash32,
)


class DeploymentBoundAdmissionInputTest(unittest.TestCase):
    def test_all_authoritative_json_artifacts_reject_duplicate_keys(self) -> None:
        for artifact in ("input", "deployment", "route"):
            with self.subTest(artifact=artifact), tempfile.TemporaryDirectory() as temp:
                fixture = AdmissionInputFixture(Path(temp))
                if artifact == "input":
                    path = fixture.config_path
                    duplicate = '  "schemaVersion": 1,\n'
                elif artifact == "deployment":
                    path = fixture.deployment_path
                    duplicate = '  "receiptType": "metf.phase0.deployment",\n'
                else:
                    path = fixture.route_path
                    duplicate = (
                        '  "manifestType": '
                        '"metf.phase0.predeployment-route-candidate",\n'
                    )
                raw = path.read_text()
                path.write_text("{\n" + duplicate + raw[2:])
                if artifact == "deployment":
                    fixture.input_payload["deploymentReceipt"]["sha256"] = hashlib.sha256(
                        path.read_bytes()
                    ).hexdigest()
                    fixture.rewrite_input_only()
                elif artifact == "route":
                    fixture.input_payload["routeCandidateManifest"]["sha256"] = hashlib.sha256(
                        path.read_bytes()
                    ).hexdigest()
                    fixture.rewrite_input_only()
                with self.assertRaisesRegex(InputValidationError, "duplicate key"):
                    load_admission_input(
                        fixture.config_path,
                        repo_root=fixture.root,
                        expected_chain_id=4663,
                        provenance=fixture.provenance(),
                    )

    def test_real_git_flow_deploys_from_a_and_tracks_evidence_in_clean_descendant_b(self) -> None:
        def git(root: Path, *args: str) -> bytes:
            result = subprocess.run(
                ["git", "-C", str(root), *args],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                check=False,
            )
            self.assertEqual(result.returncode, 0, result.stderr.decode())
            return result.stdout

        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            git(root, "init", "-q")
            git(root, "config", "user.email", "test@example.invalid")
            git(root, "config", "user.name", "Task12 Test")
            (root / "contracts").mkdir()
            (root / "contracts" / "foundry.toml").write_text("[profile.default]\nsolc = '0.8.26'\n")
            (root / "contracts" / "Source.sol").write_text("// source A\n")
            (root / "dependencies.lock.json").write_text("{}\n")
            git(root, "add", "contracts", "dependencies.lock.json")
            git(root, "commit", "-q", "-m", "source A")
            commit_a = git(root, "rev-parse", "HEAD").decode().strip()
            contracts_tree = git(root, "rev-parse", "{}:contracts".format(commit_a)).decode().strip()
            dependencies_hash = hashlib.sha256(
                git(root, "show", "{}:dependencies.lock.json".format(commit_a))
            ).hexdigest()
            foundry_hash = hashlib.sha256(
                git(root, "show", "{}:contracts/foundry.toml".format(commit_a))
            ).hexdigest()

            fixture = AdmissionInputFixture(root)
            fixture.deployment_payload["gitCommit"] = commit_a
            fixture.deployment_payload["sourceManifest"] = {
                "gitCommit": commit_a,
                "contractsTree": contracts_tree,
                "dependenciesLockSha256": dependencies_hash,
                "foundryTomlSha256": foundry_hash,
            }
            deployment_raw = AdmissionInputFixture._write_json(
                fixture.deployment_path, fixture.deployment_payload
            )
            fixture.input_payload["deploymentReceipt"]["gitCommit"] = commit_a
            fixture.input_payload["deploymentReceipt"]["sha256"] = hashlib.sha256(
                deployment_raw
            ).hexdigest()
            fixture.rewrite_input_only()
            git(root, "add", "config", "deployments")
            git(root, "commit", "-q", "-m", "evidence B")
            commit_b = git(root, "rev-parse", "HEAD").decode().strip()

            loaded = load_admission_input(
                fixture.config_path,
                repo_root=root,
                expected_chain_id=4663,
            )
            self.assertEqual(loaded.deployment_git_commit, commit_a)
            self.assertEqual(loaded.evidence_git_commit, commit_b)
            self.assertNotEqual(commit_a, commit_b)

            fixture.config_path.write_bytes(fixture.config_path.read_bytes() + b" \n")
            with self.assertRaisesRegex(InputValidationError, "clean Git"):
                load_admission_input(
                    fixture.config_path,
                    repo_root=root,
                    expected_chain_id=4663,
                )

    def test_accepts_the_real_task11_route_candidate_shape_when_task10_is_bound(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            fixture = AdmissionInputFixture(Path(temp))
            real_candidate = json.loads(
                (
                    Path(__file__).resolve().parents[2]
                    / "config"
                    / "chains"
                    / "4663.json"
                ).read_text()
            )
            fixture.route_payload = real_candidate
            route_raw = AdmissionInputFixture._write_json(fixture.route_path, real_candidate)
            candidate_v4 = real_candidate["infrastructure"]["v4"]
            for key in fixture.deployment_payload["infrastructure"]:
                fixture.deployment_payload["infrastructure"][key] = {
                    "address": candidate_v4[key],
                    "codehash": candidate_v4["{}Codehash".format(key)],
                }
            deployment_raw = AdmissionInputFixture._write_json(
                fixture.deployment_path, fixture.deployment_payload
            )
            fixture.input_payload["routeCandidateManifest"]["sha256"] = hashlib.sha256(
                route_raw
            ).hexdigest()
            fixture.input_payload["deploymentReceipt"]["sha256"] = hashlib.sha256(
                deployment_raw
            ).hexdigest()
            fixture.rewrite_input_only()
            loaded = load_admission_input(
                fixture.config_path,
                repo_root=fixture.root,
                expected_chain_id=4663,
                provenance=fixture.provenance(),
            )
            self.assertEqual([token.venue for token in loaded.tokens], ["v3", "v3", "v2", "v3", "v3"])
            self.assertTrue(all(token.router_codehash != "0x" + "00" * 32 for token in loaded.tokens))

    def test_accepts_content_addressed_task10_receipt_and_task11_routes(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            fixture = AdmissionInputFixture(Path(temp))
            loaded = load_admission_input(
                fixture.config_path,
                repo_root=fixture.root,
                expected_chain_id=4663,
                provenance=fixture.provenance(),
            )
            self.assertEqual(loaded.route_hash, ROUTE_HASH)
            self.assertEqual(loaded.deployment_git_commit, DEPLOYMENT_COMMIT)
            self.assertEqual(loaded.evidence_git_commit, EVIDENCE_COMMIT)
            self.assertEqual(
                tuple((token.symbol, token.address) for token in loaded.tokens),
                BASKET_4663,
            )
            self.assertEqual(len(loaded.project_contracts), 8)
            self.assertEqual(len(loaded.infrastructure), 5)
            self.assertEqual(
                set(loaded.libraries),
                {
                    "genesisSystemValidation",
                    "genesisVerification",
                    "liquiditySeedValidation",
                },
            )
            self.assertEqual(
                loaded.libraries["liquiditySeedValidation"].address,
                fixture.library_address,
            )

    def test_runtime_loader_rejects_extra_contract_binding_fields(self) -> None:
        input_attacks = (
            ("v3-position-manager", lambda fixture: fixture.input_payload["collectorInfrastructure"]["v3PositionManager"]),
            ("lp-custodian", lambda fixture: fixture.input_payload["collectorInfrastructure"]["lpCustodians"][0]),
        )
        for name, select in input_attacks:
            with self.subTest(name=name), tempfile.TemporaryDirectory() as temp:
                fixture = AdmissionInputFixture(Path(temp))
                select(fixture)["attackerControlled"] = True
                fixture.rewrite_input_only()
                with self.assertRaisesRegex(InputValidationError, "exact fields"):
                    load_admission_input(
                        fixture.config_path,
                        repo_root=fixture.root,
                        expected_chain_id=4663,
                        provenance=fixture.provenance(),
                    )

        deployment_attacks = (
            ("factory", lambda fixture: fixture.deployment_payload["deploymentFactory"]),
            ("contract", lambda fixture: fixture.deployment_payload["contracts"]["metf"]),
            ("library", lambda fixture: fixture.deployment_payload["libraries"]["genesisVerification"]),
            ("infrastructure", lambda fixture: fixture.deployment_payload["infrastructure"]["poolManager"]),
        )
        for name, select in deployment_attacks:
            with self.subTest(name=name), tempfile.TemporaryDirectory() as temp:
                fixture = AdmissionInputFixture(Path(temp))
                select(fixture)["attackerControlled"] = True
                deployment_raw = AdmissionInputFixture._write_json(
                    fixture.deployment_path, fixture.deployment_payload
                )
                fixture.input_payload["deploymentReceipt"]["sha256"] = hashlib.sha256(
                    deployment_raw
                ).hexdigest()
                fixture.rewrite_input_only()
                with self.assertRaisesRegex(InputValidationError, "exact fields"):
                    load_admission_input(
                        fixture.config_path,
                        repo_root=fixture.root,
                        expected_chain_id=4663,
                        provenance=fixture.provenance(),
                    )

    def test_predeployment_candidate_is_never_an_admission_input(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            fixture = AdmissionInputFixture(Path(temp))
            with self.assertRaisesRegex(InputValidationError, "deployment-bound"):
                load_admission_input(
                    fixture.route_path,
                    repo_root=fixture.root,
                    expected_chain_id=4663,
                    provenance=fixture.provenance(),
                )

    def test_missing_task10_receipt_fails_clearly_and_never_synthesizes_route_hash(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            fixture = AdmissionInputFixture(Path(temp))
            fixture.deployment_path.unlink()
            with self.assertRaisesRegex(InputValidationError, "deployment receipt.*missing"):
                load_admission_input(
                    fixture.config_path,
                    repo_root=fixture.root,
                    expected_chain_id=4663,
                    provenance=fixture.provenance(
                        omit=fixture.deployment_path.relative_to(fixture.root).as_posix()
                    ),
                )

    def test_requires_nonzero_route_hash_and_exact_five_ordered_mainnet_tokens(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            fixture = AdmissionInputFixture(Path(temp))

            fixture.deployment_payload["routeHash"] = "0x" + "00" * 32
            deployment_raw = AdmissionInputFixture._write_json(
                fixture.deployment_path, fixture.deployment_payload
            )
            fixture.input_payload["deploymentReceipt"]["sha256"] = hashlib.sha256(
                deployment_raw
            ).hexdigest()
            fixture.rewrite_input_only()
            with self.assertRaisesRegex(InputValidationError, "routeHash.*non-zero"):
                load_admission_input(
                    fixture.config_path,
                    repo_root=fixture.root,
                    expected_chain_id=4663,
                    provenance=fixture.provenance(),
                )

        for mutation, pattern in (("one", "exactly five"), ("reorder", "basket order"), ("substitute", "basket address")):
            with self.subTest(mutation=mutation), tempfile.TemporaryDirectory() as temp:
                fixture = AdmissionInputFixture(Path(temp))
                if mutation == "one":
                    fixture.deployment_payload["tokens"] = fixture.deployment_payload["tokens"][:1]
                elif mutation == "reorder":
                    fixture.deployment_payload["tokens"][0], fixture.deployment_payload["tokens"][1] = (
                        fixture.deployment_payload["tokens"][1],
                        fixture.deployment_payload["tokens"][0],
                    )
                else:
                    fixture.deployment_payload["tokens"][0]["address"] = "0x" + "99" * 20
                deployment_raw = AdmissionInputFixture._write_json(
                    fixture.deployment_path, fixture.deployment_payload
                )
                fixture.input_payload["deploymentReceipt"]["sha256"] = hashlib.sha256(
                    deployment_raw
                ).hexdigest()
                fixture.rewrite_input_only()
                with self.assertRaisesRegex(InputValidationError, pattern):
                    load_admission_input(
                        fixture.config_path,
                        repo_root=fixture.root,
                        expected_chain_id=4663,
                        provenance=fixture.provenance(),
                    )

    def test_cross_checks_route_candidate_and_all_deployment_codehash_sets(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            fixture = AdmissionInputFixture(Path(temp))
            fixture.route_payload["tokens"][0]["address"] = "0x" + "99" * 20
            route_raw = AdmissionInputFixture._write_json(fixture.route_path, fixture.route_payload)
            fixture.input_payload["routeCandidateManifest"]["sha256"] = hashlib.sha256(route_raw).hexdigest()
            fixture.rewrite_input_only()
            with self.assertRaisesRegex(InputValidationError, "route candidate.*basket"):
                load_admission_input(
                    fixture.config_path,
                    repo_root=fixture.root,
                    expected_chain_id=4663,
                    provenance=fixture.provenance(),
                )

        for section, key in (
            ("contracts", "feeHook"),
            ("libraries", "liquiditySeedValidation"),
            ("infrastructure", "permit2"),
        ):
            with self.subTest(section=section), tempfile.TemporaryDirectory() as temp:
                fixture = AdmissionInputFixture(Path(temp))
                fixture.deployment_payload[section][key]["codehash"] = "0x" + "00" * 32
                deployment_raw = AdmissionInputFixture._write_json(
                    fixture.deployment_path, fixture.deployment_payload
                )
                fixture.input_payload["deploymentReceipt"]["sha256"] = hashlib.sha256(
                    deployment_raw
                ).hexdigest()
                fixture.rewrite_input_only()
                with self.assertRaisesRegex(InputValidationError, "non-zero codehash"):
                    load_admission_input(
                        fixture.config_path,
                        repo_root=fixture.root,
                        expected_chain_id=4663,
                        provenance=fixture.provenance(),
                    )

    def test_route_records_must_match_top_level_venue_and_v4_infrastructure(self) -> None:
        for mutation in (
            "router",
            "factory",
            "routerCodehash",
            "factoryCodehash",
            "v4",
            "v4Codehash",
        ):
            with self.subTest(mutation=mutation), tempfile.TemporaryDirectory() as temp:
                fixture = AdmissionInputFixture(Path(temp))
                first = fixture.route_payload["tokens"][0]
                if mutation == "router":
                    first["router"] = address(0x990)
                    first["route"]["router"] = address(0x990)
                elif mutation == "factory":
                    first["route"]["factory"] = address(0x990)
                elif mutation == "routerCodehash":
                    first["route"]["routerCodehash"] = hash32(0x77)
                elif mutation == "factoryCodehash":
                    first["route"]["factoryCodehash"] = hash32(0x77)
                elif mutation == "v4":
                    fixture.route_payload["infrastructure"]["v4"]["permit2"] = address(0x991)
                else:
                    fixture.route_payload["infrastructure"]["v4"][
                        "permit2Codehash"
                    ] = hash32(0x77)
                route_raw = AdmissionInputFixture._write_json(
                    fixture.route_path, fixture.route_payload
                )
                fixture.input_payload["routeCandidateManifest"]["sha256"] = hashlib.sha256(
                    route_raw
                ).hexdigest()
                fixture.rewrite_input_only()
                with self.assertRaisesRegex(InputValidationError, "infrastructure"):
                    load_admission_input(
                        fixture.config_path,
                        repo_root=fixture.root,
                        expected_chain_id=4663,
                        provenance=fixture.provenance(),
                    )

    def test_project_library_and_v4_addresses_are_globally_unique(self) -> None:
        for collision in ("project-library", "project-v4", "v4-project"):
            with self.subTest(collision=collision), tempfile.TemporaryDirectory() as temp:
                fixture = AdmissionInputFixture(Path(temp))
                if collision == "project-library":
                    fixture.deployment_payload["libraries"]["liquiditySeedValidation"][
                        "address"
                    ] = fixture.project_addresses["metf"]
                elif collision == "project-v4":
                    fixture.deployment_payload["infrastructure"]["permit2"][
                        "address"
                    ] = fixture.project_addresses["metf"]
                else:
                    fixture.deployment_payload["contracts"]["feeCollector"][
                        "address"
                    ] = fixture.infrastructure_addresses["poolManager"]
                deployment_raw = AdmissionInputFixture._write_json(
                    fixture.deployment_path, fixture.deployment_payload
                )
                fixture.input_payload["deploymentReceipt"]["sha256"] = hashlib.sha256(
                    deployment_raw
                ).hexdigest()
                fixture.rewrite_input_only()
                with self.assertRaisesRegex(InputValidationError, "globally unique"):
                    load_admission_input(
                        fixture.config_path,
                        repo_root=fixture.root,
                        expected_chain_id=4663,
                        provenance=fixture.provenance(),
                    )

    def test_pool_addresses_are_unique_and_cannot_collide_with_system_or_tokens(self) -> None:
        for collision in ("pool-pool", "pool-system", "pool-token"):
            with self.subTest(collision=collision), tempfile.TemporaryDirectory() as temp:
                fixture = AdmissionInputFixture(Path(temp))
                first = fixture.route_payload["tokens"][0]
                second = fixture.route_payload["tokens"][1]
                if collision == "pool-pool":
                    second["pool"] = first["pool"]
                    second["route"]["pool"] = first["route"]["pool"]
                    pattern = "pool addresses must be unique"
                elif collision == "pool-system":
                    first["pool"] = fixture.project_addresses["metf"]
                    first["route"]["pool"] = fixture.project_addresses["metf"]
                    pattern = "system nodes"
                else:
                    first["pool"] = BASKET_4663[1][1]
                    first["route"]["pool"] = BASKET_4663[1][1]
                    pattern = "token and pool"
                route_raw = AdmissionInputFixture._write_json(
                    fixture.route_path, fixture.route_payload
                )
                fixture.input_payload["routeCandidateManifest"]["sha256"] = hashlib.sha256(
                    route_raw
                ).hexdigest()
                fixture.rewrite_input_only()
                with self.assertRaisesRegex(InputValidationError, pattern):
                    load_admission_input(
                        fixture.config_path,
                        repo_root=fixture.root,
                        expected_chain_id=4663,
                        provenance=fixture.provenance(),
                    )

    def test_rejects_dirty_untracked_or_wrong_commit_provenance(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            fixture = AdmissionInputFixture(Path(temp))
            with self.assertRaisesRegex(InputValidationError, "clean Git"):
                load_admission_input(
                    fixture.config_path,
                    repo_root=fixture.root,
                    expected_chain_id=4663,
                    provenance=fixture.provenance(clean=False),
                )

            config_relative = fixture.config_path.relative_to(fixture.root).as_posix()
            with self.assertRaisesRegex(InputValidationError, "tracked"):
                load_admission_input(
                    fixture.config_path,
                    repo_root=fixture.root,
                    expected_chain_id=4663,
                    provenance=fixture.provenance(omit=config_relative),
                )

            fixture.input_payload["deploymentReceipt"]["gitCommit"] = "b" * 40
            fixture.rewrite_input_only()
            with self.assertRaisesRegex(InputValidationError, "gitCommit"):
                load_admission_input(
                    fixture.config_path,
                    repo_root=fixture.root,
                    expected_chain_id=4663,
                    provenance=fixture.provenance(),
                )

    def test_requires_deployment_commit_a_to_be_available_ancestor_of_evidence_commit_b(self) -> None:
        from scanner.metf.admission_input import GitProvenance

        with tempfile.TemporaryDirectory() as temp:
            fixture = AdmissionInputFixture(Path(temp))
            base = fixture.provenance()
            unavailable = GitProvenance(
                commit=EVIDENCE_COMMIT,
                clean=True,
                tracked_file_sha256=base.tracked_file_sha256,
                available_ancestor_commits=(),
                source_facts=base.source_facts,
            )
            with self.assertRaisesRegex(InputValidationError, "ancestor"):
                load_admission_input(
                    fixture.config_path,
                    repo_root=fixture.root,
                    expected_chain_id=4663,
                    provenance=unavailable,
                )

    def test_rejects_any_artifact_rewrite_after_evidence_commit_b(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            fixture = AdmissionInputFixture(Path(temp))
            provenance_at_b = fixture.provenance()
            fixture.input_payload["policy"]["minimumContinuityDays"] = 6
            fixture.rewrite_input_only()
            with self.assertRaisesRegex(InputValidationError, "tracked Git blob"):
                load_admission_input(
                    fixture.config_path,
                    repo_root=fixture.root,
                    expected_chain_id=4663,
                    provenance=provenance_at_b,
                )

    def test_verifies_deployment_source_manifest_against_git_commit_a(self) -> None:
        for field, value in (
            ("contractsTree", "d" * 40),
            ("dependenciesLockSha256", "33" * 32),
            ("foundryTomlSha256", "44" * 32),
        ):
            with self.subTest(field=field), tempfile.TemporaryDirectory() as temp:
                fixture = AdmissionInputFixture(Path(temp))
                fixture.deployment_payload["sourceManifest"][field] = value
                deployment_raw = AdmissionInputFixture._write_json(
                    fixture.deployment_path, fixture.deployment_payload
                )
                fixture.input_payload["deploymentReceipt"]["sha256"] = hashlib.sha256(
                    deployment_raw
                ).hexdigest()
                fixture.rewrite_input_only()
                with self.assertRaisesRegex(InputValidationError, "sourceManifest"):
                    load_admission_input(
                        fixture.config_path,
                        repo_root=fixture.root,
                        expected_chain_id=4663,
                        provenance=fixture.provenance(),
                    )

    def test_schema_declares_only_content_addressed_deployment_bound_input(self) -> None:
        schema = json.loads(
            (Path(__file__).resolve().parents[1] / "schema" / "admission-input.schema.json").read_text()
        )
        self.assertEqual(
            schema["properties"]["manifestType"]["const"],
            "metf.phase0.deployment-bound-admission-input",
        )
        self.assertTrue(
            {"deploymentReceipt", "routeCandidateManifest", "policy"}.issubset(
                set(schema["required"])
            )
        )

    def test_usd_reference_is_canonical_and_has_no_author_supplied_decimals(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            fixture = AdmissionInputFixture(Path(temp))
            source = fixture.input_payload["collectorInfrastructure"][
                "usdPriceSource"
            ]
            self.assertNotIn("stableDecimals", source)
            loaded = load_admission_input(
                fixture.config_path,
                repo_root=fixture.root,
                expected_chain_id=4663,
                provenance=fixture.provenance(),
            )
            self.assertEqual(
                loaded.collector_infrastructure.usd_price_source.pool.address,
                "0x69bfaf19c9f377bb306a89aed9f6b07e2c1a8d9a",
            )
            self.assertEqual(loaded.collector_infrastructure.usd_price_source.fee, 500)

    def test_usd_reference_substitution_and_depth_inflation_are_rejected(self) -> None:
        attacks = (
            ("pool", "address", address(0xDEAD)),
            ("pool", "codehash", hash32(0xAD)),
            ("stableToken", "address", address(0xBEEF)),
            ("stableImplementation", "address", address(0xBEE0)),
            ("factory", "address", address(0xCAFE)),
            ("weth", "address", address(0xF00D)),
        )
        for binding, field, value in attacks:
            with self.subTest(binding=binding, field=field), tempfile.TemporaryDirectory() as temp:
                fixture = AdmissionInputFixture(Path(temp))
                fixture.input_payload["collectorInfrastructure"]["usdPriceSource"][
                    binding
                ][field] = value
                fixture.rewrite_input_only()
                with self.assertRaisesRegex(InputValidationError, "canonical USD reference"):
                    load_admission_input(
                        fixture.config_path,
                        repo_root=fixture.root,
                        expected_chain_id=4663,
                        provenance=fixture.provenance(),
                    )

        for policy_field, forged_value in (
            ("minimumUsdReferenceStableReserveRaw", 1),
            ("minimumUsdReferenceActiveLiquidity", 1),
        ):
            with self.subTest(policy_field=policy_field), tempfile.TemporaryDirectory() as temp:
                fixture = AdmissionInputFixture(Path(temp))
                fixture.input_payload["policy"][policy_field] = forged_value
                fixture.rewrite_input_only()
                with self.assertRaisesRegex(InputValidationError, "canonical USD reference"):
                    load_admission_input(
                        fixture.config_path,
                        repo_root=fixture.root,
                        expected_chain_id=4663,
                        provenance=fixture.provenance(),
                    )

    def test_schema_pins_complete_usd_reference_identity_and_depth(self) -> None:
        schema = json.loads(
            (Path(__file__).resolve().parents[1] / "schema" / "admission-input.schema.json").read_text()
        )
        source = schema["properties"]["collectorInfrastructure"]["properties"][
            "usdPriceSource"
        ]
        self.assertNotIn("stableDecimals", source["properties"])
        self.assertEqual(source["properties"]["fee"]["const"], 500)
        self.assertEqual(
            source["properties"]["pool"]["properties"]["address"]["const"],
            "0x69bfaf19c9f377bb306a89aed9f6b07e2c1a8d9a",
        )
        policy = schema["properties"]["policy"]["properties"]
        self.assertEqual(
            policy["minimumUsdReferenceStableReserveRaw"]["const"],
            1_000_000_000_000,
        )
        self.assertEqual(
            policy["minimumUsdReferenceActiveLiquidity"]["const"],
            1_000_000_000_000_000_000,
        )


if __name__ == "__main__":
    unittest.main()
