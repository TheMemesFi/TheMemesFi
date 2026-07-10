// SPDX-License-Identifier: MIT
pragma solidity 0.8.26;

import {Test} from "forge-std/Test.sol";
import {Hooks} from "@uniswap/v4-core/src/libraries/Hooks.sol";

import {DeploySystem} from "../../script/DeploySystem.s.sol";
import {SystemDeploymentFactory, DeploymentAddress} from "../../src/deployment/SystemDeploymentFactory.sol";
import {VerifyDeployment, BuildAttestationVerifier} from "../../script/VerifyDeployment.s.sol";
import {METF} from "../../src/METF.sol";
import {BasketVault} from "../../src/BasketVault.sol";
import {ZapRouter} from "../../src/ZapRouter.sol";
import {FeeCollector} from "../../src/FeeCollector.sol";
import {GenesisEscrow} from "../../src/GenesisEscrow.sol";
import {LiquiditySeedEscrow} from "../../src/LiquiditySeedEscrow.sol";
import {RouteTypes} from "../../src/libraries/RouteTypes.sol";

contract DeploymentGraphIntegrationTest is Test {
    DeploySystem private deployer;
    VerifyDeployment private verifier;
    BuildAttestationVerifier private attestationVerifier;
    DeploySystemValidationHarness private validationHarness;

    function setUp() public {
        vm.chainId(46_630);
        deployer = new DeploySystem();
        verifier = new VerifyDeployment();
        attestationVerifier = new BuildAttestationVerifier();
        validationHarness = new DeploySystemValidationHarness();
    }

    function test_dryRunDeploysExactClosedEightContractGraph() public {
        DeploySystem.Result memory result = deployer.dryRun(46_630);
        DeploySystem.Contracts memory c = result.contracts_;

        assertEq(METF(c.metf).vault(), c.basketVault);
        assertEq(address(BasketVault(c.basketVault).metf()), c.metf);
        assertEq(BasketVault(c.basketVault).genesisEscrow(), c.genesisEscrow);
        assertEq(BasketVault(c.basketVault).liquiditySeedEscrow(), c.liquiditySeedEscrow);
        assertEq(BasketVault(c.basketVault).liquidityLock(), c.liquidityLock);
        assertEq(ZapRouter(payable(c.zapRouter)).routeHash(), result.routeHash);
        assertTrue(ZapRouter(payable(c.zapRouter)).routesFinalized());
        assertTrue(FeeCollector(payable(c.feeCollector)).sourcesFinalized());
        assertEq(GenesisEscrow(payable(c.genesisEscrow)).expectedSeedConfigHash(), result.seedConfigHash);
        assertEq(LiquiditySeedEscrow(payable(c.liquiditySeedEscrow)).seedConfigHash(), result.seedConfigHash);
        assertEq(LiquiditySeedEscrow(payable(c.liquiditySeedEscrow)).basketEth(), 1 ether);
        assertEq(LiquiditySeedEscrow(payable(c.liquiditySeedEscrow)).lpNativeBudget(), 1 ether);
        assertEq(LiquiditySeedEscrow(payable(c.liquiditySeedEscrow)).requiredFounderNotional(), 2 ether);
        assertEq(GenesisEscrow(payable(c.genesisEscrow)).requiredFounderNotional(), 2 ether);

        assertEq(BasketVault(c.basketVault).setupAuthority(), address(0));
        assertEq(ZapRouter(payable(c.zapRouter)).setupAuthority(), address(0));
        assertEq(FeeCollector(payable(c.feeCollector)).setupAuthority(), address(0));
        assertEq(GenesisEscrow(payable(c.genesisEscrow)).setupAuthority(), address(0));
        assertEq(LiquiditySeedEscrow(payable(c.liquiditySeedEscrow)).setupAuthority(), address(0));

        SystemDeploymentFactory factory = SystemDeploymentFactory(result.deploymentFactory);
        assertEq(
            result.deploymentFactory,
            DeploymentAddress.computeCreate(result.deploymentSigner, result.deploymentSignerNonce)
        );
        assertTrue(factory.deploymentSealed());
        assertEq(factory.controller(), address(0));
        assertEq(factory.sealedGraphHash(), result.graphHash);
        assertEq(factory.deploymentCount(), 10);
        assertEq(factory.deploymentDigest(), result.deploymentDigest);
        assertNotEq(result.deploymentDigest, bytes32(0));
        assertEq(uint160(c.feeHook) & deployer.ALL_HOOK_FLAGS(), deployer.REQUIRED_HOOK_FLAGS());

        address[8] memory projects = [
            c.metf,
            c.basketVault,
            c.zapRouter,
            c.feeCollector,
            c.feeHook,
            c.genesisEscrow,
            c.liquiditySeedEscrow,
            c.liquidityLock
        ];
        for (uint256 i; i < projects.length; ++i) {
            assertGt(projects[i].code.length, 0);
            for (uint256 j; j < i; ++j) {
                assertNotEq(projects[i], projects[j]);
            }
        }
        assertGt(result.libraries.genesisSystemValidation.code.length, 0);
        assertGt(result.libraries.genesisVerification.code.length, 0);
        assertGt(result.libraries.liquiditySeedValidation.code.length, 0);
    }

    function test_setupAndRoutesCannotBeChangedAfterClosure() public {
        DeploySystem.Result memory result = deployer.dryRun(46_630);
        DeploySystem.Contracts memory c = result.contracts_;

        vm.expectRevert();
        ZapRouter(payable(c.zapRouter)).finalizeRoutes(result.routeHash);
        vm.expectRevert();
        FeeCollector(payable(c.feeCollector)).finalizeSources();
        vm.expectRevert();
        BasketVault(c.basketVault).configureSystem(c.metf, c.genesisEscrow, c.liquidityLock);
        vm.expectRevert();
        LiquiditySeedEscrow(payable(c.liquiditySeedEscrow)).configureSystem();
    }

    function test_writtenCoreReceiptReverifiesCompleteLiveGraph() public {
        string memory path = "../deployments/.tmp/live-verifier-core.json";
        vm.createDir("../deployments/.tmp", true);
        DeploySystem.Result memory result = deployer.dryRunAndWrite(46_630, path);
        string memory raw = vm.readFile(path);
        assertEq(vm.parseJsonBytes32(raw, ".seedConfigHash"), result.seedConfigHash);
        assertEq(vm.parseJsonUint(raw, ".seedPolicy.basketEth"), 1 ether);
        assertEq(vm.parseJsonUint(raw, ".seedPolicy.lpNativeBudget"), 1 ether);
        assertEq(vm.parseJsonUint(raw, ".requiredFounderNotional"), 2 ether);
        assertEq(vm.parseJsonUint(raw, ".genesisPolicy.minExecutableTranche"), 0.01 ether);
        assertEq(vm.parseJsonUint(raw, ".genesisPolicy.minRaise"), 1 ether);
        assertEq(vm.parseJsonUint(raw, ".genesisPolicy.maxRaise"), 10 ether);
        assertEq(vm.parseJsonUint(raw, ".genesisPolicy.perWalletCap"), 0.5 ether);
        vm.expectRevert(VerifyDeployment.InvalidReceipt.selector);
        verifier.verify(path);
        bytes32 digest = verifier.verifyCapturedCore(path);
        assertNotEq(digest, bytes32(0));
        assertEq(SystemDeploymentFactory(result.deploymentFactory).sealedGraphHash(), result.graphHash);

        vm.writeJson(vm.toString(bytes32(0)), path, ".deploymentDigest");
        vm.expectRevert(VerifyDeployment.InvalidReceipt.selector);
        verifier.verifyCapturedCore(path);
        vm.writeFile(path, raw);

        vm.writeJson(string.concat('"', vm.toString(address(0xA11CE)), '"'), path, ".roles.guardian");
        vm.expectRevert(VerifyDeployment.GraphMismatch.selector);
        verifier.verifyCapturedCore(path);
        vm.writeFile(path, raw);

        vm.writeJson('"src/FeeCollector.sol"', path, ".buildAttestation.contracts.metf.sourcePath");
        vm.expectRevert(VerifyDeployment.InvalidReceipt.selector);
        verifier.verifyCapturedCore(path);
        vm.writeFile(path, raw);

        vm.writeJson("2000000000000000001", path, ".requiredFounderNotional");
        vm.expectRevert(VerifyDeployment.InvalidReceipt.selector);
        verifier.verifyCapturedCore(path);
        vm.removeFile(path);
    }

    function test_candidateVenueAndFeeParsingIsClosedDomain() public {
        assertEq(uint8(validationHarness.parseCandidateVenueAndFee("v2", 0)), uint8(RouteTypes.Venue.V2));
        assertEq(uint8(validationHarness.parseCandidateVenueAndFee("v3", 10_000)), uint8(RouteTypes.Venue.V3));
        vm.expectRevert(DeploySystem.InvalidConfig.selector);
        validationHarness.parseCandidateVenueAndFee("V3", 10_000);
        vm.expectRevert(DeploySystem.InvalidConfig.selector);
        validationHarness.parseCandidateVenueAndFee("unknown", 10_000);
        vm.expectRevert(DeploySystem.InvalidConfig.selector);
        validationHarness.parseCandidateVenueAndFee("v2", 1);
        vm.expectRevert(DeploySystem.InvalidConfig.selector);
        validationHarness.parseCandidateVenueAndFee("v3", uint256(type(uint24).max) + 1);
    }

    function test_configRejectsRoleAndDomainCollisions() public {
        vm.expectRevert(DeploySystem.InvalidConfig.selector);
        validationHarness.rejectDuplicateRoles();
        vm.expectRevert(DeploySystem.InvalidConfig.selector);
        validationHarness.rejectTokenInfrastructureCollision();
        vm.expectRevert(DeploySystem.InvalidConfig.selector);
        validationHarness.rejectMaxRaiseBelowDerivedMinimum();
        assertTrue(validationHarness.isMainnetSentinel(address(0x1001)));
        assertTrue(validationHarness.isMainnetSentinel(address(0xDEC1000000000000000000000000000000004663)));
    }

    function test_requiredHookFlagsContainExactlyFiveApprovedBits() public view {
        uint160 expected = Hooks.BEFORE_INITIALIZE_FLAG | Hooks.BEFORE_SWAP_FLAG | Hooks.AFTER_SWAP_FLAG
            | Hooks.BEFORE_SWAP_RETURNS_DELTA_FLAG | Hooks.AFTER_SWAP_RETURNS_DELTA_FLAG;
        assertEq(expected, 0x20cc);
        assertEq(deployer.REQUIRED_HOOK_FLAGS(), expected);
    }

    function test_createAddressDerivationMatchesEvmAcrossNonceBoundaries() public view {
        address signer = address(0xBEEF);
        uint256[10] memory nonces = [
            uint256(0), 1, 127, 128, 255, 256, 65_535, 65_536, uint256(type(uint32).max) + 1, uint256(type(uint64).max)
        ];
        for (uint256 i; i < nonces.length; ++i) {
            assertEq(DeploymentAddress.computeCreate(signer, nonces[i]), vm.computeCreateAddress(signer, nonces[i]));
        }
    }

    function test_wrongHookPermissionBitFailsVerifier() public {
        uint160 wrong = deployer.REQUIRED_HOOK_FLAGS() ^ Hooks.AFTER_SWAP_FLAG;
        address wrongHook = address(uint160(0x1234_0000) | wrong);
        vm.expectRevert(abi.encodeWithSelector(VerifyDeployment.HookPermissionMismatch.selector, wrong));
        verifier.requireHookPermissions(wrongHook);
    }

    function test_previewSnapshotAndFinalizationBlockAreSeparateDomains() public {
        bytes32 snapshotHash = keccak256("snapshot");
        verifier.requireBlockContext(false, 4_663, keccak256("simulation"), 100, snapshotHash, 100, snapshotHash);
        verifier.requireBlockContext(
            true, 4_663, keccak256("finalization"), 200, keccak256("finalization"), 100, snapshotHash
        );
        vm.expectRevert(VerifyDeployment.InvalidReceipt.selector);
        verifier.requireBlockContext(true, 4_663, keccak256("finalization"), 100, snapshotHash, 100, snapshotHash);
        vm.expectRevert(VerifyDeployment.InvalidReceipt.selector);
        verifier.requireBlockContext(false, 4_663, keccak256("simulation"), 101, keccak256("later"), 100, snapshotHash);
    }

    function test_attestationReconstructionRejectsTamperedLibraryPatch() public {
        bytes memory template = new bytes(22);
        template[0] = 0x60;
        template[21] = 0x55;
        BuildAttestationVerifier.Patch[] memory links = new BuildAttestationVerifier.Patch[](1);
        links[0] = BuildAttestationVerifier.Patch({start: 1, value: abi.encodePacked(address(0xBEEF))});
        BuildAttestationVerifier.Patch[] memory immutables = new BuildAttestationVerifier.Patch[](0);
        bytes memory runtime = abi.encodePacked(hex"60", bytes20(address(0xBEEF)), hex"55");
        bytes32 expected = keccak256(runtime);
        assertEq(attestationVerifier.reconstructAndVerify(template, links, immutables, runtime, expected), expected);

        links[0].value = abi.encodePacked(address(0xCAFE));
        vm.expectRevert(BuildAttestationVerifier.RuntimeHashMismatch.selector);
        attestationVerifier.reconstructAndVerify(template, links, immutables, runtime, expected);
    }

    function test_attestationReconstructionRejectsTamperedImmutablePatch() public {
        bytes memory template = hex"60000000000000000000000000000000000000000000000000000000000000000055";
        BuildAttestationVerifier.Patch[] memory links = new BuildAttestationVerifier.Patch[](0);
        BuildAttestationVerifier.Patch[] memory immutables = new BuildAttestationVerifier.Patch[](1);
        immutables[0] = BuildAttestationVerifier.Patch({start: 1, value: abi.encode(uint256(7))});
        bytes memory runtime = abi.encodePacked(hex"60", abi.encode(uint256(7)), hex"55");
        bytes32 expected = keccak256(runtime);
        assertEq(attestationVerifier.reconstructAndVerify(template, links, immutables, runtime, expected), expected);

        immutables[0].value = abi.encode(uint256(8));
        vm.expectRevert(BuildAttestationVerifier.RuntimeHashMismatch.selector);
        attestationVerifier.reconstructAndVerify(template, links, immutables, runtime, expected);
    }

    function test_attestationRejectsOverlappingDeclaredReferences() public {
        bytes memory template = new bytes(64);
        bytes memory runtime = new bytes(64);
        BuildAttestationVerifier.Patch[] memory links = new BuildAttestationVerifier.Patch[](1);
        BuildAttestationVerifier.Patch[] memory immutables = new BuildAttestationVerifier.Patch[](1);
        links[0] = BuildAttestationVerifier.Patch({start: 10, value: new bytes(20)});
        immutables[0] = BuildAttestationVerifier.Patch({start: 20, value: new bytes(32)});
        vm.expectRevert(BuildAttestationVerifier.PatchOrderOrOverlap.selector);
        attestationVerifier.reconstructAndVerify(template, links, immutables, runtime, keccak256(runtime));
    }
}

contract DeploySystemValidationHarness is DeploySystem {
    function parseCandidateVenueAndFee(string memory venue, uint256 fee) external pure returns (RouteTypes.Venue) {
        return _parseCandidateVenueAndFee(venue, fee);
    }

    function rejectDuplicateRoles() external {
        DeploymentConfig memory config = _deployDryRunDependencies();
        config.roles.feeRecipient = config.roles.guardian;
        _validateConfig(config);
    }

    function rejectTokenInfrastructureCollision() external {
        DeploymentConfig memory config = _deployDryRunDependencies();
        config.basket[0] = config.infrastructure.weth;
        _validateConfig(config);
    }

    function rejectMaxRaiseBelowDerivedMinimum() external {
        DeploymentConfig memory config = _deployDryRunDependencies();
        config.policy.maxRaise = 0.5 ether;
        _validateConfig(config);
    }

    function isMainnetSentinel(address candidate) external pure returns (bool) {
        return _isMainnetSentinel(candidate);
    }
}
