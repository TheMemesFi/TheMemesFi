// SPDX-License-Identifier: MIT
pragma solidity 0.8.26;

import {Script} from "forge-std/Script.sol";
import {Currency} from "@uniswap/v4-core/src/types/Currency.sol";
import {IHooks} from "@uniswap/v4-core/src/interfaces/IHooks.sol";
import {PoolKey} from "@uniswap/v4-core/src/types/PoolKey.sol";
import {PoolId, PoolIdLibrary} from "@uniswap/v4-core/src/types/PoolId.sol";
import {IERC20} from "@openzeppelin/contracts/token/ERC20/IERC20.sol";
import {IERC20Metadata} from "@openzeppelin/contracts/token/ERC20/extensions/IERC20Metadata.sol";
import {Math} from "@openzeppelin/contracts/utils/math/Math.sol";

import {METF} from "../src/METF.sol";
import {BasketVault} from "../src/BasketVault.sol";
import {ZapRouter} from "../src/ZapRouter.sol";
import {FeeCollector} from "../src/FeeCollector.sol";
import {FeeHook} from "../src/FeeHook.sol";
import {GenesisEscrow} from "../src/GenesisEscrow.sol";
import {LiquiditySeedEscrow} from "../src/LiquiditySeedEscrow.sol";
import {LiquidityLock} from "../src/LiquidityLock.sol";
import {RouteTypes} from "../src/libraries/RouteTypes.sol";
import {SystemDeploymentFactory, DeploymentAddress} from "../src/deployment/SystemDeploymentFactory.sol";

interface IDeploymentPositionManager {
    function poolManager() external view returns (address);
    function permit2() external view returns (address);
}

/// @notice Pure verifier for compiler-declared link/immutable reference patches.
///         It accepts data, never an authored `verified` assertion.
contract BuildAttestationVerifier {
    struct Patch {
        uint32 start;
        bytes value;
    }

    error EmptyTemplate();
    error EmptyPatch();
    error PatchOutOfBounds();
    error PatchOrderOrOverlap();
    error RuntimeLengthMismatch();
    error RuntimeHashMismatch();
    error RuntimeBytesMismatch();

    function reconstructAndVerify(
        bytes calldata compilerRuntimeTemplate,
        Patch[] calldata linkPatches,
        Patch[] calldata immutablePatches,
        bytes calldata deployedRuntime,
        bytes32 expectedRuntimeCodehash
    ) external pure returns (bytes32 runtimeCodehash) {
        if (compilerRuntimeTemplate.length == 0) revert EmptyTemplate();
        if (compilerRuntimeTemplate.length != deployedRuntime.length) revert RuntimeLengthMismatch();
        bytes memory reconstructed = compilerRuntimeTemplate;
        bool[] memory occupied = new bool[](reconstructed.length);
        _apply(reconstructed, occupied, linkPatches);
        _apply(reconstructed, occupied, immutablePatches);
        runtimeCodehash = keccak256(reconstructed);
        if (runtimeCodehash != expectedRuntimeCodehash) revert RuntimeHashMismatch();
        if (keccak256(deployedRuntime) != runtimeCodehash) revert RuntimeBytesMismatch();
    }

    function _apply(bytes memory target, bool[] memory occupied, Patch[] calldata patches) private pure {
        uint256 previousEnd;
        for (uint256 i; i < patches.length; ++i) {
            uint256 start = patches[i].start;
            uint256 length = patches[i].value.length;
            if (length == 0) revert EmptyPatch();
            if (start < previousEnd) revert PatchOrderOrOverlap();
            if (start + length > target.length) revert PatchOutOfBounds();
            for (uint256 j; j < length; ++j) {
                if (occupied[start + j]) revert PatchOrderOrOverlap();
                occupied[start + j] = true;
                target[start + j] = patches[i].value[j];
            }
            previousEnd = start + length;
        }
    }
}

/// @notice Re-verifies a deployed receipt against live state. Read-only; no call path
///         can configure, open, fund, initialize or otherwise mutate the system.
contract VerifyDeployment is Script {
    using PoolIdLibrary for PoolKey;

    uint160 private constant REQUIRED_HOOK_FLAGS = 0x20cc;
    uint160 private constant ALL_HOOK_FLAGS = (1 << 14) - 1;
    bytes32 private constant SALT_GENESIS_SYSTEM_VALIDATION = keccak256("mETF.v1.GenesisSystemValidation");
    bytes32 private constant SALT_GENESIS_VERIFICATION = keccak256("mETF.v1.GenesisVerification");
    bytes32 private constant SALT_LIQUIDITY_SEED_VALIDATION = keccak256("mETF.v1.LiquiditySeedValidation");
    bytes32 private constant SALT_GENESIS_ESCROW = keccak256("mETF.v1.GenesisEscrow");
    bytes32 private constant SALT_LIQUIDITY_SEED_ESCROW = keccak256("mETF.v1.LiquiditySeedEscrow");
    error InvalidReceipt();
    error WrongChain();
    error CodehashMismatch();
    error GraphMismatch();
    error HookPermissionMismatch(uint160 actual);

    struct ReceiptContracts {
        address metf;
        address basketVault;
        address zapRouter;
        address feeCollector;
        address feeHook;
        address genesisEscrow;
        address liquiditySeedEscrow;
        address liquidityLock;
    }

    struct ReceiptLibraries {
        address genesisSystemValidation;
        address genesisVerification;
        address liquiditySeedValidation;
    }

    struct ReceiptRoles {
        address guardian;
        address feeRecipient;
        address opener;
        address keeper;
        address capacitySigner;
        address founder;
    }

    struct SeedDomain {
        bytes32 configHash;
        uint256 basketEth;
        uint256 lpNativeBudget;
        uint256 requiredFounderNotional;
    }

    struct GenesisPolicyDomain {
        uint256 minExecutableTranche;
        uint256 minRaise;
        uint256 maxRaise;
        uint256 perWalletCap;
    }

    function verify(string calldata receiptPath) external view returns (bytes32 graphDigest) {
        return _verify(receiptPath, false);
    }

    /// @notice Test-only bridge for the in-process dry-run before Python has replayed solc.
    ///         Release tooling must call `verify`, which rejects captured-core receipts.
    function verifyCapturedCore(string calldata receiptPath) external view returns (bytes32 graphDigest) {
        return _verify(receiptPath, true);
    }

    function _verify(string memory receiptPath, bool allowCapturedCore) internal view returns (bytes32 graphDigest) {
        string memory raw = vm.readFile(receiptPath);
        uint256 chainId = vm.parseJsonUint(raw, ".chainId");
        if (chainId != block.chainid) revert WrongChain();
        if (
            keccak256(bytes(vm.parseJsonString(raw, ".receiptType"))) != keccak256("metf.phase0.deployment")
                || vm.parseJsonUint(raw, ".schemaVersion") != 1
        ) revert InvalidReceipt();
        bytes32 deploymentStatus = keccak256(bytes(vm.parseJsonString(raw, ".deploymentStatus")));
        bytes32 attestationStatus = keccak256(bytes(vm.parseJsonString(raw, ".buildAttestation.status")));
        bool dryRun = deploymentStatus == keccak256("dry-run");
        bool localRehearsal = deploymentStatus == keccak256("local-rehearsal");
        bool untrustedRpc = deploymentStatus == keccak256("untrusted-rpc-archive");
        bool reconstructedPreview = attestationStatus == keccak256("reconstructed-preview");
        bool reconstructedFinal = attestationStatus == keccak256("reconstructed-final");
        if (
            (dryRun
                    && !reconstructedPreview
                    && !reconstructedFinal
                    && !(allowCapturedCore && attestationStatus == keccak256("core-runtime-captured")))
                || (localRehearsal && !reconstructedPreview && !reconstructedFinal)
                || (untrustedRpc && !reconstructedFinal) || (!dryRun && !localRehearsal && !untrustedRpc)
        ) revert InvalidReceipt();
        if (allowCapturedCore && !dryRun) revert InvalidReceipt();
        ReceiptContracts memory c = ReceiptContracts({
            metf: vm.parseJsonAddress(raw, ".contracts.metf.address"),
            basketVault: vm.parseJsonAddress(raw, ".contracts.basketVault.address"),
            zapRouter: vm.parseJsonAddress(raw, ".contracts.zapRouter.address"),
            feeCollector: vm.parseJsonAddress(raw, ".contracts.feeCollector.address"),
            feeHook: vm.parseJsonAddress(raw, ".contracts.feeHook.address"),
            genesisEscrow: vm.parseJsonAddress(raw, ".contracts.genesisEscrow.address"),
            liquiditySeedEscrow: vm.parseJsonAddress(raw, ".contracts.liquiditySeedEscrow.address"),
            liquidityLock: vm.parseJsonAddress(raw, ".contracts.liquidityLock.address")
        });
        ReceiptLibraries memory libraries_ = ReceiptLibraries({
            genesisSystemValidation: vm.parseJsonAddress(raw, ".libraries.genesisSystemValidation.address"),
            genesisVerification: vm.parseJsonAddress(raw, ".libraries.genesisVerification.address"),
            liquiditySeedValidation: vm.parseJsonAddress(raw, ".libraries.liquiditySeedValidation.address")
        });
        ReceiptRoles memory roles = ReceiptRoles({
            guardian: vm.parseJsonAddress(raw, ".roles.guardian"),
            feeRecipient: vm.parseJsonAddress(raw, ".roles.feeRecipient"),
            opener: vm.parseJsonAddress(raw, ".roles.opener"),
            keeper: vm.parseJsonAddress(raw, ".roles.keeper"),
            capacitySigner: vm.parseJsonAddress(raw, ".roles.capacitySigner"),
            founder: vm.parseJsonAddress(raw, ".roles.founder")
        });
        bytes32 routeHash = vm.parseJsonBytes32(raw, ".routeHash");
        SeedDomain memory seed = SeedDomain({
            configHash: vm.parseJsonBytes32(raw, ".seedConfigHash"),
            basketEth: vm.parseJsonUint(raw, ".seedPolicy.basketEth"),
            lpNativeBudget: vm.parseJsonUint(raw, ".seedPolicy.lpNativeBudget"),
            requiredFounderNotional: vm.parseJsonUint(raw, ".requiredFounderNotional")
        });
        GenesisPolicyDomain memory genesisPolicy = GenesisPolicyDomain({
            minExecutableTranche: vm.parseJsonUint(raw, ".genesisPolicy.minExecutableTranche"),
            minRaise: vm.parseJsonUint(raw, ".genesisPolicy.minRaise"),
            maxRaise: vm.parseJsonUint(raw, ".genesisPolicy.maxRaise"),
            perWalletCap: vm.parseJsonUint(raw, ".genesisPolicy.perWalletCap")
        });
        if (
            seed.configHash == bytes32(0) || seed.basketEth == 0 || seed.basketEth % 5 != 0 || seed.lpNativeBudget == 0
                || seed.lpNativeBudget > uint256(uint128(type(int128).max))
                || seed.requiredFounderNotional < seed.basketEth
                || seed.requiredFounderNotional - seed.basketEth != seed.lpNativeBudget
        ) revert InvalidReceipt();
        if (
            genesisPolicy.minExecutableTranche == 0 || genesisPolicy.minExecutableTranche % 5 != 0
                || genesisPolicy.minRaise
                    != Math.max(
                        1 ether,
                        _alignUp(Math.mulDiv(genesisPolicy.minExecutableTranche, 1_000, 99, Math.Rounding.Ceil), 500)
                    ) || genesisPolicy.maxRaise < genesisPolicy.minRaise || genesisPolicy.maxRaise % 500 != 0
                || genesisPolicy.perWalletCap != _alignDown(Math.min(0.5 ether, genesisPolicy.maxRaise / 10), 500)
                || genesisPolicy.perWalletCap == 0
        ) revert InvalidReceipt();
        bytes32 graphHash = vm.parseJsonBytes32(raw, ".graphHash");
        bytes32 systemCommitment = vm.parseJsonBytes32(raw, ".systemCommitment");
        bytes32 hookSalt = vm.parseJsonBytes32(raw, ".hookSalt");
        uint256 deploymentCount = vm.parseJsonUint(raw, ".deploymentCount");
        bytes32 deploymentDigest = vm.parseJsonBytes32(raw, ".deploymentDigest");
        bytes32 poolId = vm.parseJsonBytes32(raw, ".canonicalPoolKey.poolId");
        address factory = vm.parseJsonAddress(raw, ".deploymentFactory.address");
        address signer = vm.parseJsonAddress(raw, ".deploymentIntent.signer");
        uint256 signerNonce = vm.parseJsonUint(raw, ".deploymentIntent.nonce");
        address predictedFactory = vm.parseJsonAddress(raw, ".deploymentIntent.predictedFactory");
        bytes32 factoryInitCodeHash = vm.parseJsonBytes32(raw, ".deploymentIntent.factoryInitCodeHash");
        bytes32 attestedFactoryInitCodeHash =
            vm.parseJsonBytes32(raw, ".buildAttestation.contracts.deploymentFactory.initCodeHash");
        bytes memory attestedFactoryArgs =
            vm.parseJsonBytes(raw, ".buildAttestation.contracts.deploymentFactory.constructorArgs");
        if (
            signerNonce > type(uint64).max || predictedFactory != factory
                || DeploymentAddress.computeCreate(signer, signerNonce) != factory
                || factoryInitCodeHash != attestedFactoryInitCodeHash
                || keccak256(attestedFactoryArgs) != keccak256(abi.encode(signer))
        ) revert InvalidReceipt();
        _requireRoleDomain(roles, c, libraries_, factory, signer, raw);
        _requireRuntime(raw, ".deploymentFactory", factory);
        _requireRuntime(raw, ".contracts.metf", c.metf);
        _requireRuntime(raw, ".contracts.basketVault", c.basketVault);
        _requireRuntime(raw, ".contracts.zapRouter", c.zapRouter);
        _requireRuntime(raw, ".contracts.feeCollector", c.feeCollector);
        _requireRuntime(raw, ".contracts.feeHook", c.feeHook);
        _requireRuntime(raw, ".contracts.genesisEscrow", c.genesisEscrow);
        _requireRuntime(raw, ".contracts.liquiditySeedEscrow", c.liquiditySeedEscrow);
        _requireRuntime(raw, ".contracts.liquidityLock", c.liquidityLock);
        _requireRuntime(raw, ".libraries.genesisSystemValidation", libraries_.genesisSystemValidation);
        _requireRuntime(raw, ".libraries.genesisVerification", libraries_.genesisVerification);
        _requireRuntime(raw, ".libraries.liquiditySeedValidation", libraries_.liquiditySeedValidation);
        _requireRuntime(
            raw, ".infrastructure.poolManager", vm.parseJsonAddress(raw, ".infrastructure.poolManager.address")
        );
        _requireRuntime(
            raw, ".infrastructure.positionManager", vm.parseJsonAddress(raw, ".infrastructure.positionManager.address")
        );
        _requireRuntime(
            raw, ".infrastructure.universalRouter", vm.parseJsonAddress(raw, ".infrastructure.universalRouter.address")
        );
        _requireRuntime(raw, ".infrastructure.quoter", vm.parseJsonAddress(raw, ".infrastructure.quoter.address"));
        _requireRuntime(raw, ".infrastructure.permit2", vm.parseJsonAddress(raw, ".infrastructure.permit2.address"));
        _requireRuntime(raw, ".routeInfrastructure.weth", vm.parseJsonAddress(raw, ".routeInfrastructure.weth.address"));
        _requireRuntime(
            raw, ".routeInfrastructure.v2Router", vm.parseJsonAddress(raw, ".routeInfrastructure.v2Router.address")
        );
        _requireRuntime(
            raw, ".routeInfrastructure.v2Factory", vm.parseJsonAddress(raw, ".routeInfrastructure.v2Factory.address")
        );
        _requireRuntime(
            raw, ".routeInfrastructure.v3Router", vm.parseJsonAddress(raw, ".routeInfrastructure.v3Router.address")
        );
        _requireRuntime(
            raw, ".routeInfrastructure.v3Factory", vm.parseJsonAddress(raw, ".routeInfrastructure.v3Factory.address")
        );
        _requireRuntime(raw, ".routeCandidate.stateView", vm.parseJsonAddress(raw, ".routeCandidate.stateView.address"));
        bytes32 expectedCandidateType = chainId == 4_663
            ? keccak256("metf.phase0.predeployment-route-candidate")
            : keccak256("metf.phase0.synthetic-testnet-route-candidate");
        if (
            keccak256(bytes(vm.parseJsonString(raw, ".routeCandidate.manifestType"))) != expectedCandidateType
                || vm.parseJsonBytes32(raw, ".routeCandidate.manifestSha256") == bytes32(0)
                || vm.parseJsonUint(raw, ".routeCandidate.snapshotBlock") == 0
                || vm.parseJsonBytes32(raw, ".routeCandidate.snapshotBlockHash") == bytes32(0)
        ) revert InvalidReceipt();
        _requireBlockContext(
            !dryRun,
            chainId,
            keccak256(bytes(vm.parseJsonString(raw, ".blockContext.kind"))),
            vm.parseJsonUint(raw, ".blockContext.number"),
            vm.parseJsonBytes32(raw, ".blockContext.hash"),
            vm.parseJsonUint(raw, ".routeCandidate.snapshotBlock"),
            vm.parseJsonBytes32(raw, ".routeCandidate.snapshotBlockHash")
        );
        bytes32 derivedDeploymentDigest =
            _requireDeploymentDerivations(raw, c, libraries_, factory, hookSalt, deploymentCount);
        if (derivedDeploymentDigest != deploymentDigest) revert InvalidReceipt();
        _requireGraph(
            raw,
            c,
            libraries_,
            roles,
            routeHash,
            seed,
            genesisPolicy,
            poolId,
            systemCommitment,
            hookSalt,
            factory,
            graphHash,
            deploymentCount,
            deploymentDigest
        );
        graphDigest = keccak256(
            abi.encode(
                chainId,
                c,
                libraries_,
                roles,
                routeHash,
                seed,
                genesisPolicy,
                poolId,
                signer,
                signerNonce,
                factory,
                graphHash,
                deploymentDigest
            )
        );
    }

    function requireHookPermissions(address hook) external pure {
        uint160 actual = uint160(hook) & ALL_HOOK_FLAGS;
        if (actual != REQUIRED_HOOK_FLAGS) revert HookPermissionMismatch(actual);
    }

    /// @notice Exposes the receipt block-domain rule for regression tests and release tooling.
    function requireBlockContext(
        bool hasEvidence,
        uint256 chainId,
        bytes32 contextKind,
        uint256 contextNumber,
        bytes32 contextHash,
        uint256 snapshotNumber,
        bytes32 snapshotHash
    ) external pure {
        _requireBlockContext(
            hasEvidence, chainId, contextKind, contextNumber, contextHash, snapshotNumber, snapshotHash
        );
    }

    function _requireBlockContext(
        bool hasEvidence,
        uint256 chainId,
        bytes32 contextKind,
        uint256 contextNumber,
        bytes32 contextHash,
        uint256 snapshotNumber,
        bytes32 snapshotHash
    ) private pure {
        if (snapshotNumber == 0 || snapshotHash == bytes32(0) || contextNumber == 0 || contextHash == bytes32(0)) {
            revert InvalidReceipt();
        }
        if (!hasEvidence) {
            if (
                contextKind != keccak256("simulation")
                    || (chainId == 4_663 && (contextNumber != snapshotNumber || contextHash != snapshotHash))
            ) revert InvalidReceipt();
        } else if (contextKind != keccak256("finalization") || contextNumber <= snapshotNumber) {
            revert InvalidReceipt();
        }
    }

    function _requireRuntime(string memory raw, string memory prefix, address target) internal view {
        if (target == address(0) || target.code.length == 0) revert InvalidReceipt();
        bytes32 expected = vm.parseJsonBytes32(raw, string.concat(prefix, ".codehash"));
        if (expected == bytes32(0) || target.codehash != expected) revert CodehashMismatch();
    }

    function _requireRoleDomain(
        ReceiptRoles memory roles,
        ReceiptContracts memory c,
        ReceiptLibraries memory libraries_,
        address factory,
        address signer,
        string memory raw
    ) internal view {
        address[40] memory nodes;
        uint256 cursor;
        nodes[cursor++] = signer;
        nodes[cursor++] = factory;
        nodes[cursor++] = libraries_.genesisSystemValidation;
        nodes[cursor++] = libraries_.genesisVerification;
        nodes[cursor++] = libraries_.liquiditySeedValidation;
        nodes[cursor++] = c.metf;
        nodes[cursor++] = c.basketVault;
        nodes[cursor++] = c.zapRouter;
        nodes[cursor++] = c.feeCollector;
        nodes[cursor++] = c.feeHook;
        nodes[cursor++] = c.genesisEscrow;
        nodes[cursor++] = c.liquiditySeedEscrow;
        nodes[cursor++] = c.liquidityLock;
        nodes[cursor++] = vm.parseJsonAddress(raw, ".routeInfrastructure.weth.address");
        nodes[cursor++] = vm.parseJsonAddress(raw, ".routeInfrastructure.v2Router.address");
        nodes[cursor++] = vm.parseJsonAddress(raw, ".routeInfrastructure.v2Factory.address");
        nodes[cursor++] = vm.parseJsonAddress(raw, ".routeInfrastructure.v3Router.address");
        nodes[cursor++] = vm.parseJsonAddress(raw, ".routeInfrastructure.v3Factory.address");
        nodes[cursor++] = vm.parseJsonAddress(raw, ".infrastructure.poolManager.address");
        nodes[cursor++] = vm.parseJsonAddress(raw, ".infrastructure.positionManager.address");
        nodes[cursor++] = vm.parseJsonAddress(raw, ".infrastructure.universalRouter.address");
        nodes[cursor++] = vm.parseJsonAddress(raw, ".infrastructure.quoter.address");
        nodes[cursor++] = vm.parseJsonAddress(raw, ".infrastructure.permit2.address");
        nodes[cursor++] = vm.parseJsonAddress(raw, ".routeCandidate.stateView.address");
        for (uint256 i; i < 5; ++i) {
            nodes[cursor++] = vm.parseJsonAddress(raw, string.concat(".tokens[", vm.toString(i), "].address"));
        }
        for (uint256 i; i < 5; ++i) {
            nodes[cursor++] = vm.parseJsonAddress(raw, string.concat(".routes[", vm.toString(i), "].pool"));
        }
        nodes[cursor++] = roles.guardian;
        nodes[cursor++] = roles.feeRecipient;
        nodes[cursor++] = roles.opener;
        nodes[cursor++] = roles.keeper;
        nodes[cursor++] = roles.capacitySigner;
        nodes[cursor++] = roles.founder;
        if (cursor != nodes.length) revert InvalidReceipt();
        for (uint256 i; i < nodes.length; ++i) {
            if (nodes[i] == address(0)) revert InvalidReceipt();
            for (uint256 j; j < i; ++j) {
                if (nodes[i] == nodes[j]) revert InvalidReceipt();
            }
        }
        if (block.chainid == 4_663) {
            address[6] memory roleNodes =
                [roles.guardian, roles.feeRecipient, roles.opener, roles.keeper, roles.capacitySigner, roles.founder];
            for (uint256 i; i < roleNodes.length; ++i) {
                if (roleNodes[i].code.length != 0 || _isMainnetSentinel(roleNodes[i])) revert InvalidReceipt();
            }
            if (signer.code.length != 0 || _isMainnetSentinel(signer)) revert InvalidReceipt();
        }
    }

    function _isMainnetSentinel(address candidate) private pure returns (bool) {
        uint160 value = uint160(candidate);
        return value <= 0xffff || candidate == address(0xDEC1000000000000000000000000000000004663)
            || candidate == address(0x000000000000000000000000000000000000dEaD)
            || candidate == address(0x1111111111111111111111111111111111111111)
            || candidate == address(0x2222222222222222222222222222222222222222);
    }

    function _requireDeploymentDerivations(
        string memory raw,
        ReceiptContracts memory c,
        ReceiptLibraries memory libraries_,
        address factory,
        bytes32 hookSalt,
        uint256 claimedCount
    ) internal view returns (bytes32 digest) {
        if (claimedCount != 10) revert InvalidReceipt();
        _requireArtifact(
            raw,
            "deploymentFactory",
            "src/deployment/SystemDeploymentFactory.sol",
            "SystemDeploymentFactory",
            "EOA_CREATE",
            bytes32(0),
            vm.parseJsonUint(raw, ".deploymentIntent.nonce"),
            factory
        );

        digest = _requireFactoryChild(
            raw,
            digest,
            1,
            "genesisSystemValidation",
            "src/libraries/GenesisSystemValidation.sol",
            "GenesisSystemValidation",
            2,
            SALT_GENESIS_SYSTEM_VALIDATION,
            0,
            factory,
            libraries_.genesisSystemValidation
        );
        digest = _requireFactoryChild(
            raw,
            digest,
            2,
            "genesisVerification",
            "src/libraries/GenesisVerification.sol",
            "GenesisVerification",
            2,
            SALT_GENESIS_VERIFICATION,
            0,
            factory,
            libraries_.genesisVerification
        );
        digest = _requireFactoryChild(
            raw,
            digest,
            3,
            "liquiditySeedValidation",
            "src/libraries/LiquiditySeedValidation.sol",
            "LiquiditySeedValidation",
            2,
            SALT_LIQUIDITY_SEED_VALIDATION,
            0,
            factory,
            libraries_.liquiditySeedValidation
        );
        digest = _requireFactoryChild(
            raw,
            digest,
            4,
            "genesisEscrow",
            "src/GenesisEscrow.sol",
            "GenesisEscrow",
            2,
            SALT_GENESIS_ESCROW,
            0,
            factory,
            c.genesisEscrow
        );
        digest = _requireFactoryChild(
            raw,
            digest,
            5,
            "liquiditySeedEscrow",
            "src/LiquiditySeedEscrow.sol",
            "LiquiditySeedEscrow",
            2,
            SALT_LIQUIDITY_SEED_ESCROW,
            0,
            factory,
            c.liquiditySeedEscrow
        );
        digest = _requireFactoryChild(raw, digest, 6, "metf", "src/METF.sol", "METF", 1, bytes32(0), 6, factory, c.metf);
        digest = _requireFactoryChild(
            raw,
            digest,
            7,
            "basketVault",
            "src/BasketVault.sol",
            "BasketVault",
            1,
            bytes32(0),
            7,
            factory,
            c.basketVault
        );
        digest = _requireFactoryChild(
            raw,
            digest,
            8,
            "feeCollector",
            "src/FeeCollector.sol",
            "FeeCollector",
            1,
            bytes32(0),
            8,
            factory,
            c.feeCollector
        );
        digest = _requireFactoryChild(
            raw, digest, 9, "zapRouter", "src/ZapRouter.sol", "ZapRouter", 1, bytes32(0), 9, factory, c.zapRouter
        );
        digest = _requireFactoryChild(
            raw, digest, 10, "feeHook", "src/FeeHook.sol", "FeeHook", 2, hookSalt, 0, factory, c.feeHook
        );
        _requireArtifact(
            raw,
            "liquidityLock",
            "src/LiquidityLock.sol",
            "LiquidityLock",
            "CREATE_FROM_SEED",
            bytes32(0),
            1,
            c.liquidityLock
        );
        if (DeploymentAddress.computeCreate(c.liquiditySeedEscrow, 1) != c.liquidityLock) {
            revert InvalidReceipt();
        }
    }

    function _requireFactoryChild(
        string memory raw,
        bytes32 previousDigest,
        uint64 count,
        string memory key,
        string memory sourcePath,
        string memory contractName,
        uint8 kind,
        bytes32 salt,
        uint64 createNonce,
        address factory,
        address target
    ) private view returns (bytes32 nextDigest) {
        string memory kindText = kind == 1 ? "CREATE" : "CREATE2";
        bytes32 initCodeHash = _requireArtifact(raw, key, sourcePath, contractName, kindText, salt, createNonce, target);
        address predicted = kind == 1
            ? DeploymentAddress.computeCreate(factory, createNonce)
            : DeploymentAddress.computeCreate2(factory, salt, initCodeHash);
        if (predicted != target) revert InvalidReceipt();
        nextDigest = keccak256(
            abi.encodePacked(
                previousDigest, bytes1(kind), bytes8(count), target, salt, initCodeHash, bytes8(createNonce)
            )
        );
    }

    function _requireArtifact(
        string memory raw,
        string memory key,
        string memory sourcePath,
        string memory contractName,
        string memory deploymentKind,
        bytes32 salt,
        uint256 nonce,
        address target
    ) private view returns (bytes32 initCodeHash) {
        string memory prefix = string.concat(".buildAttestation.contracts.", key);
        if (
            keccak256(bytes(vm.parseJsonString(raw, string.concat(prefix, ".sourcePath"))))
                    != keccak256(bytes(sourcePath))
                || keccak256(bytes(vm.parseJsonString(raw, string.concat(prefix, ".contractName"))))
                    != keccak256(bytes(contractName))
                || keccak256(bytes(vm.parseJsonString(raw, string.concat(prefix, ".deployment.kind"))))
                    != keccak256(bytes(deploymentKind))
                || vm.parseJsonBytes32(raw, string.concat(prefix, ".deployment.salt")) != salt
                || vm.parseJsonUint(raw, string.concat(prefix, ".deployment.nonce")) != nonce
        ) revert InvalidReceipt();
        initCodeHash = vm.parseJsonBytes32(raw, string.concat(prefix, ".initCodeHash"));
        bytes32 runtimeCodehash = vm.parseJsonBytes32(raw, string.concat(prefix, ".runtimeCodehash"));
        bytes memory runtime;
        if (keccak256(bytes(vm.parseJsonString(raw, ".buildAttestation.status"))) == keccak256("core-runtime-captured"))
        {
            string memory runtimeFile = vm.parseJsonString(raw, string.concat(prefix, ".runtimeFile"));
            runtime = vm.readFileBinary(runtimeFile);
            if (sha256(runtime) != vm.parseJsonBytes32(raw, string.concat(prefix, ".runtimeFileSha256"))) {
                revert InvalidReceipt();
            }
        } else {
            runtime = vm.parseJsonBytes(raw, string.concat(prefix, ".runtimeBytecode"));
        }
        if (
            initCodeHash == bytes32(0) || runtimeCodehash == bytes32(0) || target.codehash != runtimeCodehash
                || keccak256(runtime) != runtimeCodehash
        ) revert InvalidReceipt();
    }

    function _alignUp(uint256 value, uint256 unit) private pure returns (uint256) {
        uint256 remainder = value % unit;
        return remainder == 0 ? value : value + (unit - remainder);
    }

    function _alignDown(uint256 value, uint256 unit) private pure returns (uint256) {
        return value - (value % unit);
    }

    function _requireGraph(
        string memory raw,
        ReceiptContracts memory c,
        ReceiptLibraries memory libraries_,
        ReceiptRoles memory roles,
        bytes32 routeHash,
        SeedDomain memory seed,
        GenesisPolicyDomain memory genesisPolicy,
        bytes32 poolId,
        bytes32 systemCommitment,
        bytes32 hookSalt,
        address factory,
        bytes32 graphHash,
        uint256 deploymentCount,
        bytes32 deploymentDigest
    ) internal view {
        address poolManager = vm.parseJsonAddress(raw, ".infrastructure.poolManager.address");
        address positionManager = vm.parseJsonAddress(raw, ".infrastructure.positionManager.address");
        address permit2 = vm.parseJsonAddress(raw, ".infrastructure.permit2.address");
        address weth = vm.parseJsonAddress(raw, ".routeInfrastructure.weth.address");
        address v2Router = vm.parseJsonAddress(raw, ".routeInfrastructure.v2Router.address");
        address v2Factory = vm.parseJsonAddress(raw, ".routeInfrastructure.v2Factory.address");
        address v3Router = vm.parseJsonAddress(raw, ".routeInfrastructure.v3Router.address");
        address v3Factory = vm.parseJsonAddress(raw, ".routeInfrastructure.v3Factory.address");
        SystemDeploymentFactory deploymentFactory = SystemDeploymentFactory(factory);
        if (
            deploymentCount != 10 || deploymentCount > type(uint64).max
                || deploymentFactory.deploymentCount() != deploymentCount
                || deploymentFactory.deploymentDigest() != deploymentDigest
                || BasketVault(c.basketVault).systemCommitment() != systemCommitment
                || METF(c.metf).vault() != c.basketVault || address(BasketVault(c.basketVault).metf()) != c.metf
                || !BasketVault(c.basketVault).configured() || BasketVault(c.basketVault).guardian() != roles.guardian
                || BasketVault(c.basketVault).genesisEscrow() != c.genesisEscrow
                || BasketVault(c.basketVault).liquiditySeedEscrow() != c.liquiditySeedEscrow
                || BasketVault(c.basketVault).liquidityLock() != c.liquidityLock
                || BasketVault(c.basketVault).setupAuthority() != address(0)
                || ZapRouter(payable(c.zapRouter)).setupAuthority() != address(0)
                || GenesisEscrow(payable(c.genesisEscrow)).setupAuthority() != address(0)
                || LiquiditySeedEscrow(payable(c.liquiditySeedEscrow)).setupAuthority() != address(0)
                || FeeCollector(payable(c.feeCollector)).setupAuthority() != address(0)
                || !FeeCollector(payable(c.feeCollector)).sourcesFinalized()
                || FeeCollector(payable(c.feeCollector)).recipient() != roles.feeRecipient
                || FeeCollector(payable(c.feeCollector)).sourceMode(c.zapRouter) != FeeCollector.FeeSourceMode.Payable
                || FeeCollector(payable(c.feeCollector)).sourceMode(c.feeHook) != FeeCollector.FeeSourceMode.AccountOnly
                || FeeCollector(payable(c.feeCollector)).sourceMode(c.genesisEscrow)
                    != FeeCollector.FeeSourceMode.Payable || !ZapRouter(payable(c.zapRouter)).routesFinalized()
                || ZapRouter(payable(c.zapRouter)).routeHash() != routeHash
                || !LiquiditySeedEscrow(payable(c.liquiditySeedEscrow)).seedConfigCommitted()
                || !LiquiditySeedEscrow(payable(c.liquiditySeedEscrow)).systemConfigured()
                || LiquiditySeedEscrow(payable(c.liquiditySeedEscrow)).founder() != roles.founder
                || address(LiquiditySeedEscrow(payable(c.liquiditySeedEscrow)).positionManager()) != positionManager
                || LiquiditySeedEscrow(payable(c.liquiditySeedEscrow)).seedConfigHash() != seed.configHash
                || LiquiditySeedEscrow(payable(c.liquiditySeedEscrow)).basketEth() != seed.basketEth
                || LiquiditySeedEscrow(payable(c.liquiditySeedEscrow)).lpNativeBudget() != seed.lpNativeBudget
                || LiquiditySeedEscrow(payable(c.liquiditySeedEscrow)).requiredFounderNotional()
                    != seed.requiredFounderNotional
                || LiquiditySeedEscrow(payable(c.liquiditySeedEscrow)).feeHook() != c.feeHook
                || LiquiditySeedEscrow(payable(c.liquiditySeedEscrow)).routesHash() != routeHash
                || !GenesisEscrow(payable(c.genesisEscrow)).systemConfigured()
                || GenesisEscrow(payable(c.genesisEscrow)).opener() != roles.opener
                || GenesisEscrow(payable(c.genesisEscrow)).keeper() != roles.keeper
                || GenesisEscrow(payable(c.genesisEscrow)).capacitySigner() != roles.capacitySigner
                || GenesisEscrow(payable(c.genesisEscrow)).founder() != roles.founder
                || GenesisEscrow(payable(c.genesisEscrow)).feeCollector() != c.feeCollector
                || GenesisEscrow(payable(c.genesisEscrow)).positionManager() != positionManager
                || GenesisEscrow(payable(c.genesisEscrow)).routeHash() != routeHash
                || GenesisEscrow(payable(c.genesisEscrow)).expectedSeedConfigHash() != seed.configHash
                || GenesisEscrow(payable(c.genesisEscrow)).requiredFounderNotional() != seed.requiredFounderNotional
                || GenesisEscrow(payable(c.genesisEscrow)).minExecutableTranche() != genesisPolicy.minExecutableTranche
                || GenesisEscrow(payable(c.genesisEscrow)).minRaise() != genesisPolicy.minRaise
                || GenesisEscrow(payable(c.genesisEscrow)).maxRaise() != genesisPolicy.maxRaise
                || GenesisEscrow(payable(c.genesisEscrow)).perWalletCap() != genesisPolicy.perWalletCap
                || PoolId.unwrap(FeeHook(c.feeHook).canonicalPoolId()) != poolId
                || FeeHook(c.feeHook).initializer() != c.liquiditySeedEscrow
                || address(FeeHook(c.feeHook).feeCollector()) != c.feeCollector
                || FeeHook(c.feeHook).guardian() != roles.guardian || FeeHook(c.feeHook).projectFeeBps() != 100
                || Currency.unwrap(FeeHook(c.feeHook).metfCurrency()) != c.metf
                || address(FeeHook(c.feeHook).poolManager()) != poolManager
                || address(LiquiditySeedEscrow(payable(c.liquiditySeedEscrow)).lock()) != c.liquidityLock
                || LiquidityLock(c.liquidityLock).seedEscrow() != c.liquiditySeedEscrow
                || LiquidityLock(c.liquidityLock).positionManager() != positionManager
                || IDeploymentPositionManager(positionManager).poolManager() != poolManager
                || IDeploymentPositionManager(positionManager).permit2() != permit2
                || ZapRouter(payable(c.zapRouter)).weth() != weth
                || ZapRouter(payable(c.zapRouter)).v2Router() != v2Router
                || ZapRouter(payable(c.zapRouter)).v2Factory() != v2Factory
                || ZapRouter(payable(c.zapRouter)).v3Router() != v3Router
                || ZapRouter(payable(c.zapRouter)).v3Factory() != v3Factory
        ) revert GraphMismatch();
        uint160 flags = uint160(c.feeHook) & ALL_HOOK_FLAGS;
        if (flags != REQUIRED_HOOK_FLAGS) revert HookPermissionMismatch(flags);
        PoolKey memory canonicalKey = PoolKey({
            currency0: Currency.wrap(address(0)),
            currency1: Currency.wrap(c.metf),
            fee: 3_000,
            tickSpacing: 60,
            hooks: IHooks(c.feeHook)
        });
        if (PoolId.unwrap(canonicalKey.toId()) != poolId) revert GraphMismatch();
        address[5] memory vaultBasket = BasketVault(c.basketVault).basket();
        address[5] memory zapBasket = ZapRouter(payable(c.zapRouter)).basket();
        for (uint256 i; i < 5; ++i) {
            (RouteTypes.Venue venue, address pool,, bytes32 poolCodehash) = ZapRouter(payable(c.zapRouter)).routes(i);
            string memory prefix = string.concat(".routes[", vm.toString(i), "]");
            string memory venueText = vm.parseJsonString(raw, string.concat(prefix, ".venue"));
            bytes32 venueHash = keccak256(bytes(venueText));
            RouteTypes.Venue expectedVenue;
            if (venueHash == keccak256("v2")) expectedVenue = RouteTypes.Venue.V2;
            else if (venueHash == keccak256("v3")) expectedVenue = RouteTypes.Venue.V3;
            else revert InvalidReceipt();
            address expectedToken = vm.parseJsonAddress(raw, string.concat(prefix, ".token"));
            address expectedPool = vm.parseJsonAddress(raw, string.concat(prefix, ".pool"));
            uint256 rawExpectedFee = vm.parseJsonUint(raw, string.concat(prefix, ".fee"));
            if (
                rawExpectedFee >= 1_000_000 || (expectedVenue == RouteTypes.Venue.V2 && rawExpectedFee != 0)
                    || (expectedVenue == RouteTypes.Venue.V3 && rawExpectedFee == 0)
            ) revert InvalidReceipt();
            uint24 expectedFee = uint24(rawExpectedFee);
            bytes32 expectedPoolHash = vm.parseJsonBytes32(raw, string.concat(prefix, ".poolCodehash"));
            address expectedRouter = vm.parseJsonAddress(raw, string.concat(prefix, ".router"));
            address expectedFactory = vm.parseJsonAddress(raw, string.concat(prefix, ".factory"));
            address venueRouter = expectedVenue == RouteTypes.Venue.V2 ? v2Router : v3Router;
            address venueFactory = expectedVenue == RouteTypes.Venue.V2 ? v2Factory : v3Factory;
            string memory tokenPrefix = string.concat(".tokens[", vm.toString(i), "]");
            (,, uint24 actualFee,) = ZapRouter(payable(c.zapRouter)).routes(i);
            if (
                vm.parseJsonUint(raw, string.concat(prefix, ".index")) != i || venue == RouteTypes.Venue.None
                    || venue != expectedVenue || pool != expectedPool || actualFee != expectedFee
                    || poolCodehash != expectedPoolHash || pool.codehash != poolCodehash
                    || expectedRouter != venueRouter || expectedFactory != venueFactory
                    || vaultBasket[i] != expectedToken || zapBasket[i] != expectedToken
                    || vm.parseJsonUint(raw, string.concat(tokenPrefix, ".index")) != i
                    || vm.parseJsonAddress(raw, string.concat(tokenPrefix, ".address")) != expectedToken
                    || vm.parseJsonBytes32(raw, string.concat(tokenPrefix, ".tokenCodehash")) != expectedToken.codehash
                    || vm.parseJsonUint(raw, string.concat(tokenPrefix, ".decimals"))
                        != IERC20Metadata(expectedToken).decimals()
                    || vm.parseJsonUint(raw, string.concat(tokenPrefix, ".totalSupply"))
                        != IERC20(expectedToken).totalSupply()
            ) {
                revert GraphMismatch();
            }
        }

        bytes32 candidateCommitment = keccak256(
            abi.encode(
                vm.parseJsonBytes32(raw, ".routeCandidate.manifestSha256"),
                vm.parseJsonUint(raw, ".routeCandidate.snapshotBlock"),
                vm.parseJsonBytes32(raw, ".routeCandidate.snapshotBlockHash")
            )
        );
        bytes32 expectedGraphHash = keccak256(
            abi.encode(
                block.chainid,
                factory,
                libraries_,
                c,
                routeHash,
                seed.configHash,
                seed.basketEth,
                seed.lpNativeBudget,
                seed.requiredFounderNotional,
                genesisPolicy.minExecutableTranche,
                genesisPolicy.minRaise,
                genesisPolicy.maxRaise,
                genesisPolicy.perWalletCap,
                systemCommitment,
                poolId,
                hookSalt,
                deploymentCount,
                deploymentDigest,
                roles,
                candidateCommitment
            )
        );
        if (
            expectedGraphHash != graphHash || !deploymentFactory.deploymentSealed()
                || deploymentFactory.controller() != address(0) || deploymentFactory.sealedGraphHash() != graphHash
        ) revert GraphMismatch();
    }
}
