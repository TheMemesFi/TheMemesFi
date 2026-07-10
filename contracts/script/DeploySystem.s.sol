// SPDX-License-Identifier: MIT
pragma solidity 0.8.26;

import {Script, console2} from "forge-std/Script.sol";
import {IERC20} from "@openzeppelin/contracts/token/ERC20/IERC20.sol";
import {IERC20Metadata} from "@openzeppelin/contracts/token/ERC20/extensions/IERC20Metadata.sol";
import {ERC20} from "@openzeppelin/contracts/token/ERC20/ERC20.sol";
import {Math} from "@openzeppelin/contracts/utils/math/Math.sol";
import {Hooks} from "@uniswap/v4-core/src/libraries/Hooks.sol";
import {Currency} from "@uniswap/v4-core/src/types/Currency.sol";
import {IPoolManager} from "@uniswap/v4-core/src/interfaces/IPoolManager.sol";
import {IHooks} from "@uniswap/v4-core/src/interfaces/IHooks.sol";
import {PoolKey} from "@uniswap/v4-core/src/types/PoolKey.sol";
import {PoolId, PoolIdLibrary} from "@uniswap/v4-core/src/types/PoolId.sol";
import {HookMiner} from "@uniswap/v4-periphery/test/shared/HookMiner.sol";

import {METF} from "../src/METF.sol";
import {BasketVault} from "../src/BasketVault.sol";
import {ZapRouter} from "../src/ZapRouter.sol";
import {FeeCollector} from "../src/FeeCollector.sol";
import {FeeHook} from "../src/FeeHook.sol";
import {GenesisEscrow} from "../src/GenesisEscrow.sol";
import {LiquiditySeedEscrow} from "../src/LiquiditySeedEscrow.sol";
import {LiquidityLock} from "../src/LiquidityLock.sol";
import {RouteTypes} from "../src/libraries/RouteTypes.sol";
import {GenesisSystemValidation} from "../src/libraries/GenesisSystemValidation.sol";
import {GenesisVerification} from "../src/libraries/GenesisVerification.sol";
import {LiquiditySeedValidation} from "../src/libraries/LiquiditySeedValidation.sol";
import {SystemDeploymentFactory, DeploymentAddress} from "../src/deployment/SystemDeploymentFactory.sol";

library DeploymentBytecode {
    error MissingLinkReference();
    error UnexpectedLinkReferenceCount(uint256 expected, uint256 actual);

    function replaceLinkedAddress(bytes memory code, address compilerLink, address deployedLink, uint256 expectedCount)
        internal
        pure
        returns (bytes memory patched)
    {
        patched = code;
        bytes20 needle = bytes20(compilerLink);
        bytes20 replacement = bytes20(deployedLink);
        uint256 count;
        if (code.length >= 20) {
            for (uint256 i; i <= code.length - 20; ++i) {
                bool matches = true;
                for (uint256 j; j < 20; ++j) {
                    if (code[i + j] != needle[j]) {
                        matches = false;
                        break;
                    }
                }
                if (!matches) continue;
                for (uint256 j; j < 20; ++j) {
                    code[i + j] = replacement[j];
                }
                ++count;
                i += 19;
            }
        }
        if (count == 0) revert MissingLinkReference();
        if (expectedCount != 0 && count != expectedCount) {
            revert UnexpectedLinkReferenceCount(expectedCount, count);
        }
    }
}

/// @notice Deploys and closes the exact Phase-0 graph. This contract is a script helper,
///         not a persistent authority and never calls a broadcaster by itself.
contract DeploySystem is Script {
    using PoolIdLibrary for PoolKey;

    uint160 public constant REQUIRED_HOOK_FLAGS = Hooks.BEFORE_INITIALIZE_FLAG | Hooks.BEFORE_SWAP_FLAG
        | Hooks.AFTER_SWAP_FLAG | Hooks.BEFORE_SWAP_RETURNS_DELTA_FLAG | Hooks.AFTER_SWAP_RETURNS_DELTA_FLAG;
    uint160 public constant ALL_HOOK_FLAGS = (1 << 14) - 1;
    bytes32 internal constant SYSTEM_COMMITMENT_TYPEHASH = keccak256(
        "SystemCommitment(uint256 chainId,address vault,address metf,bytes32 metfCodehash,address genesisEscrow,bytes32 genesisEscrowCodehash,address liquidityLock,bytes32 liquidityLockCodehash,address positionManager,bytes32 positionManagerCodehash,address liquiditySeedEscrow,bytes32 liquiditySeedEscrowCodehash)"
    );

    bytes32 internal constant SALT_GENESIS_SYSTEM_VALIDATION = keccak256("mETF.v1.GenesisSystemValidation");
    bytes32 internal constant SALT_GENESIS_VERIFICATION = keccak256("mETF.v1.GenesisVerification");
    bytes32 internal constant SALT_LIQUIDITY_SEED_VALIDATION = keccak256("mETF.v1.LiquiditySeedValidation");
    bytes32 internal constant SALT_GENESIS_ESCROW = keccak256("mETF.v1.GenesisEscrow");
    bytes32 internal constant SALT_LIQUIDITY_SEED_ESCROW = keccak256("mETF.v1.LiquiditySeedEscrow");

    struct Infrastructure {
        address weth;
        address v2Router;
        address v2Factory;
        address v3Router;
        address v3Factory;
        address poolManager;
        address positionManager;
        address universalRouter;
        address quoter;
        address permit2;
    }

    struct Roles {
        address guardian;
        address feeRecipient;
        address opener;
        address keeper;
        address capacitySigner;
        address founder;
    }

    struct GenesisPolicy {
        uint256 minExecutableTranche;
        uint256 maxRaise;
        uint256 basketEth;
        uint256 lpNativeBudget;
    }

    struct CandidateFacts {
        bytes32 manifestSha256;
        uint256 snapshotBlock;
        bytes32 snapshotBlockHash;
        address stateView;
        bytes32 stateViewCodehash;
        bytes32[10] infrastructureCodehashes;
        bytes32[5] tokenCodehashes;
        uint8[5] tokenDecimals;
        uint256[5] tokenTotalSupplies;
    }

    struct DeploymentConfig {
        address[5] basket;
        RouteTypes.Route[5] routes;
        Infrastructure infrastructure;
        Roles roles;
        GenesisPolicy policy;
        CandidateFacts candidate;
    }

    struct Libraries {
        address genesisSystemValidation;
        address genesisVerification;
        address liquiditySeedValidation;
    }

    struct Contracts {
        address metf;
        address basketVault;
        address zapRouter;
        address feeCollector;
        address feeHook;
        address genesisEscrow;
        address liquiditySeedEscrow;
        address liquidityLock;
    }

    struct Result {
        address deploymentSigner;
        uint64 deploymentSignerNonce;
        address deploymentFactory;
        Libraries libraries;
        Contracts contracts_;
        bytes32 routeHash;
        bytes32 seedConfigHash;
        bytes32 systemCommitment;
        bytes32 canonicalPoolId;
        bytes32 graphHash;
        bytes32 hookSalt;
        uint64 deploymentCount;
        bytes32 deploymentDigest;
    }

    error WrongChain(uint256 expected, uint256 actual);
    error InvalidConfig();
    error CodehashMismatch();
    error HookPermissionMismatch(uint160 actual);
    error GraphVerificationFailed();

    /// @notice Local/fork simulation entrypoint. It never starts a broadcast.
    function dryRun(uint256 chainId) external returns (Result memory result) {
        (, result) = _dryRun(chainId);
    }

    /// @notice Writes a non-admissible core receipt. `deployment_receipt.py attest`
    ///         must rebuild Source A and add compiler references before schema validation.
    function dryRunAndWrite(uint256 chainId, string calldata coreReceiptPath) external returns (Result memory result) {
        (DeploymentConfig memory config, Result memory deployed) = _dryRun(chainId);
        result = deployed;
        _writeRuntimeFiles(result, coreReceiptPath);
        vm.writeJson(_coreReceiptJson(config, result, coreReceiptPath), coreReceiptPath);
    }

    function _dryRun(uint256 chainId) internal returns (DeploymentConfig memory config, Result memory result) {
        if (chainId != 46_630 && chainId != 4_663) revert InvalidConfig();
        if (block.chainid != chainId) vm.chainId(chainId);

        if (chainId == 46_630) {
            config = _deployDryRunDependencies();
        } else {
            config = _loadMainnetCandidate();
        }
        address controller = chainId == 4_663
            ? vm.envAddress("DEPLOYMENT_CONTROLLER")
            : vm.envOr("DEPLOYMENT_CONTROLLER", address(0xDEC1000000000000000000000000000000004663));
        uint256 nonce = chainId == 4_663 ? vm.envUint("DEPLOYMENT_NONCE") : vm.envOr("DEPLOYMENT_NONCE", uint256(0));
        if (controller == address(0) || nonce > type(uint64).max) revert InvalidConfig();
        if (chainId == 4_663) {
            if (controller.code.length != 0 || vm.getNonce(controller) != nonce || _isMainnetSentinel(controller)) {
                revert InvalidConfig();
            }
        } else {
            vm.setNonce(controller, uint64(nonce));
        }
        vm.startPrank(controller);
        bytes memory factoryInit = abi.encodePacked(_creation("deploymentFactory"), abi.encode(controller));
        address deployedFactory;
        assembly ("memory-safe") {
            deployedFactory := create(0, add(factoryInit, 0x20), mload(factoryInit))
        }
        if (deployedFactory == address(0)) revert GraphVerificationFailed();
        SystemDeploymentFactory factory = SystemDeploymentFactory(deployedFactory);
        address predictedFactory = DeploymentAddress.computeCreate(controller, nonce);
        if (address(factory) != predictedFactory) revert GraphVerificationFailed();
        result = deployAndFinalize(factory, config, controller, uint64(nonce));
        vm.stopPrank();
        _logResult(result);
    }

    function deployAndFinalize(
        SystemDeploymentFactory factory,
        DeploymentConfig memory config,
        address deploymentSigner,
        uint64 deploymentSignerNonce
    ) public returns (Result memory result) {
        _validateConfig(config);
        result.deploymentSigner = deploymentSigner;
        result.deploymentSignerNonce = deploymentSignerNonce;
        if (
            deploymentSigner == address(0) || factory.controller() != deploymentSigner
                || DeploymentAddress.computeCreate(deploymentSigner, deploymentSignerNonce) != address(factory)
        ) revert InvalidConfig();
        address[6] memory configuredRoles = [
            config.roles.guardian,
            config.roles.feeRecipient,
            config.roles.opener,
            config.roles.keeper,
            config.roles.capacitySigner,
            config.roles.founder
        ];
        for (uint256 i; i < configuredRoles.length; ++i) {
            if (configuredRoles[i] == address(factory)) revert InvalidConfig();
        }
        result.deploymentFactory = address(factory);

        result.libraries = _deployLibraries(factory);
        (result.contracts_.genesisEscrow, result.contracts_.liquiditySeedEscrow, result.contracts_.liquidityLock) =
            _deployEscrows(factory, config, result.libraries);

        // Five CREATE2 calls above advance the factory nonce from 1 to 6. METF is
        // intentionally created first and immutably points at the next CREATE address.
        // This is the finite, testable solution to the Vault<->METF/codehash cycle.
        address predictedMetf = DeploymentAddress.computeCreate(address(factory), 6);
        address predictedVault = DeploymentAddress.computeCreate(address(factory), 7);
        bytes memory metfInit = abi.encodePacked(_creation("metf"), abi.encode("Meme ETF", "mETF", predictedVault));
        result.contracts_.metf = factory.deployCreate(metfInit, predictedMetf);

        result.systemCommitment = _systemCommitment(
            predictedVault,
            result.contracts_.metf,
            result.contracts_.genesisEscrow,
            result.contracts_.liquidityLock,
            config.infrastructure.positionManager,
            result.contracts_.liquiditySeedEscrow
        );
        bytes memory vaultInit = abi.encodePacked(
            _creation("basketVault"),
            abi.encode(config.basket, config.roles.guardian, address(factory), result.systemCommitment)
        );
        result.contracts_.basketVault = factory.deployCreate(vaultInit, predictedVault);

        bytes memory collectorInit =
            abi.encodePacked(_creation("feeCollector"), abi.encode(config.roles.feeRecipient, address(factory)));
        result.contracts_.feeCollector =
            factory.deployCreate(collectorInit, DeploymentAddress.computeCreate(address(factory), 8));
        if (FeeCollector(payable(result.contracts_.feeCollector)).setupAuthority() != address(factory)) {
            revert GraphVerificationFailed();
        }

        result.contracts_.zapRouter = _deployZap(factory, config, result.contracts_);
        (result.contracts_.feeHook, result.hookSalt) = _deployHook(factory, config, result.contracts_);

        for (uint8 i; i < 5; ++i) {
            factory.execute(result.contracts_.zapRouter, abi.encodeCall(ZapRouter.setRoute, (i, config.routes[i])));
        }
        result.routeHash = ZapRouter(payable(result.contracts_.zapRouter)).computeRouteHash();

        result.seedConfigHash = _commitSeed(factory, config, result.contracts_, result.routeHash);
        _configureGenesis(factory, config, result.contracts_, result.routeHash, result.seedConfigHash);
        factory.execute(
            result.contracts_.basketVault,
            abi.encodeCall(
                BasketVault.configureSystem,
                (result.contracts_.metf, result.contracts_.genesisEscrow, result.contracts_.liquidityLock)
            )
        );
        factory.execute(result.contracts_.liquiditySeedEscrow, abi.encodeCall(LiquiditySeedEscrow.configureSystem, ()));
        factory.execute(
            result.contracts_.feeCollector,
            abi.encodeCall(
                FeeCollector.configureSources,
                (result.contracts_.zapRouter, result.contracts_.feeHook, result.contracts_.genesisEscrow)
            )
        );
        factory.execute(result.contracts_.feeCollector, abi.encodeCall(FeeCollector.finalizeSources, ()));
        factory.execute(result.contracts_.zapRouter, abi.encodeCall(ZapRouter.finalizeRoutes, (result.routeHash)));

        result.canonicalPoolId = PoolId.unwrap(FeeHook(result.contracts_.feeHook).canonicalPoolId());
        result.deploymentCount = factory.deploymentCount();
        result.deploymentDigest = factory.deploymentDigest();
        _validateClosedDomain(config, result);
        result.graphHash = _verifyAndHash(config, result);
        factory.seal(result.graphHash);
        if (
            !factory.deploymentSealed() || factory.controller() != address(0)
                || factory.sealedGraphHash() != result.graphHash
        ) {
            revert GraphVerificationFailed();
        }
    }

    function _deployLibraries(SystemDeploymentFactory factory) internal returns (Libraries memory libraries_) {
        bytes memory genesisSystemInit = _creation("genesisSystemValidation");
        libraries_.genesisSystemValidation = _deployCreate2(factory, genesisSystemInit, SALT_GENESIS_SYSTEM_VALIDATION);
        bytes memory genesisVerificationInit = _creation("genesisVerification");
        libraries_.genesisVerification = _deployCreate2(factory, genesisVerificationInit, SALT_GENESIS_VERIFICATION);
        bytes memory seedValidationInit = _creation("liquiditySeedValidation");
        libraries_.liquiditySeedValidation = _deployCreate2(factory, seedValidationInit, SALT_LIQUIDITY_SEED_VALIDATION);
    }

    function _deployEscrows(
        SystemDeploymentFactory factory,
        DeploymentConfig memory config,
        Libraries memory libraries_
    ) internal returns (address genesis, address seed, address lock) {
        bytes memory genesisCreation = _creation("genesisEscrow");
        genesisCreation = DeploymentBytecode.replaceLinkedAddress(
            genesisCreation,
            _linkSentinel("src/libraries/GenesisSystemValidation.sol:GenesisSystemValidation"),
            libraries_.genesisSystemValidation,
            0
        );
        genesisCreation = DeploymentBytecode.replaceLinkedAddress(
            genesisCreation,
            _linkSentinel("src/libraries/GenesisVerification.sol:GenesisVerification"),
            libraries_.genesisVerification,
            0
        );
        bytes memory genesisInit = abi.encodePacked(
            genesisCreation,
            abi.encode(
                address(factory),
                config.roles.opener,
                config.roles.keeper,
                config.roles.capacitySigner,
                config.roles.founder,
                config.policy.minExecutableTranche,
                config.policy.maxRaise
            )
        );
        genesis = _deployCreate2(factory, genesisInit, SALT_GENESIS_ESCROW);

        bytes memory seedCreation = _creation("liquiditySeedEscrow");
        seedCreation = DeploymentBytecode.replaceLinkedAddress(
            seedCreation,
            _linkSentinel("src/libraries/LiquiditySeedValidation.sol:LiquiditySeedValidation"),
            libraries_.liquiditySeedValidation,
            0
        );
        bytes memory seedInit = abi.encodePacked(
            seedCreation, abi.encode(address(factory), config.roles.founder, config.infrastructure.positionManager)
        );
        seed = _deployCreate2(factory, seedInit, SALT_LIQUIDITY_SEED_ESCROW);
        lock = address(LiquiditySeedEscrow(payable(seed)).lock());
    }

    function _deployZap(SystemDeploymentFactory factory, DeploymentConfig memory config, Contracts memory contracts_)
        internal
        returns (address zap)
    {
        ZapRouter.Config memory zapConfig = _zapConfig(config, contracts_, address(factory));
        bytes memory initCode = abi.encodePacked(_creation("zapRouter"), abi.encode(zapConfig));
        address expected = DeploymentAddress.computeCreate(address(factory), 9);
        zap = factory.deployCreate(initCode, expected);
    }

    function _zapConfig(DeploymentConfig memory config, Contracts memory contracts_, address setupAuthority)
        internal
        view
        returns (ZapRouter.Config memory zapConfig)
    {
        zapConfig = ZapRouter.Config({
            vault: contracts_.basketVault,
            metf: contracts_.metf,
            feeCollector: contracts_.feeCollector,
            weth: config.infrastructure.weth,
            v2Router: config.infrastructure.v2Router,
            v2Factory: config.infrastructure.v2Factory,
            v3Router: config.infrastructure.v3Router,
            v3Factory: config.infrastructure.v3Factory,
            genesisEscrow: contracts_.genesisEscrow,
            liquiditySeedEscrow: contracts_.liquiditySeedEscrow,
            setupAuthority: setupAuthority,
            vaultCodehash: contracts_.basketVault.codehash,
            metfCodehash: contracts_.metf.codehash,
            feeCollectorCodehash: contracts_.feeCollector.codehash,
            wethCodehash: config.infrastructure.weth.codehash,
            v2RouterCodehash: config.infrastructure.v2Router.codehash,
            v2FactoryCodehash: config.infrastructure.v2Factory.codehash,
            v3RouterCodehash: config.infrastructure.v3Router.codehash,
            v3FactoryCodehash: config.infrastructure.v3Factory.codehash,
            genesisEscrowCodehash: contracts_.genesisEscrow.codehash,
            liquiditySeedEscrowCodehash: contracts_.liquiditySeedEscrow.codehash
        });
    }

    function _deployHook(SystemDeploymentFactory factory, DeploymentConfig memory config, Contracts memory contracts_)
        internal
        returns (address hook, bytes32 salt)
    {
        bytes memory args = abi.encode(
            IPoolManager(config.infrastructure.poolManager),
            Currency.wrap(contracts_.metf),
            FeeCollector(payable(contracts_.feeCollector)),
            contracts_.liquiditySeedEscrow,
            config.roles.guardian
        );
        bytes memory hookCreation = _creation("feeHook");
        (address expected, bytes32 minedSalt) =
            HookMiner.find(address(factory), REQUIRED_HOOK_FLAGS, hookCreation, args);
        hook = factory.deployCreate2(abi.encodePacked(hookCreation, args), minedSalt, expected);
        salt = minedSalt;
        uint160 actualFlags = uint160(hook) & ALL_HOOK_FLAGS;
        if (actualFlags != REQUIRED_HOOK_FLAGS) revert HookPermissionMismatch(actualFlags);
    }

    function _commitSeed(
        SystemDeploymentFactory factory,
        DeploymentConfig memory config,
        Contracts memory contracts_,
        bytes32 routeHash
    ) internal returns (bytes32 seedConfigHash) {
        LiquiditySeedEscrow.SystemConfig memory system = LiquiditySeedEscrow.SystemConfig({
            genesisEscrow: contracts_.genesisEscrow,
            vault: contracts_.basketVault,
            metf: contracts_.metf,
            zap: contracts_.zapRouter,
            feeHook: contracts_.feeHook,
            genesisEscrowCodehash: contracts_.genesisEscrow.codehash,
            vaultCodehash: contracts_.basketVault.codehash,
            metfCodehash: contracts_.metf.codehash,
            zapCodehash: contracts_.zapRouter.codehash,
            feeHookCodehash: contracts_.feeHook.codehash,
            routesHash: routeHash
        });
        LiquiditySeedEscrow.SeedPolicy memory policy = LiquiditySeedEscrow.SeedPolicy({
            basketEth: config.policy.basketEth, lpNativeBudget: config.policy.lpNativeBudget
        });
        factory.execute(
            contracts_.liquiditySeedEscrow, abi.encodeCall(LiquiditySeedEscrow.commitSeedConfig, (system, policy))
        );
        seedConfigHash = LiquiditySeedEscrow(payable(contracts_.liquiditySeedEscrow)).seedConfigHash();
    }

    function _configureGenesis(
        SystemDeploymentFactory factory,
        DeploymentConfig memory config,
        Contracts memory contracts_,
        bytes32 routeHash,
        bytes32 seedConfigHash
    ) internal {
        GenesisSystemValidation.SystemConfig memory system = GenesisSystemValidation.SystemConfig({
            vault: contracts_.basketVault,
            metf: contracts_.metf,
            zap: contracts_.zapRouter,
            feeCollector: contracts_.feeCollector,
            hook: contracts_.feeHook,
            liquiditySeedEscrow: contracts_.liquiditySeedEscrow,
            liquidityLock: contracts_.liquidityLock,
            positionManager: config.infrastructure.positionManager,
            vaultCodehash: contracts_.basketVault.codehash,
            metfCodehash: contracts_.metf.codehash,
            zapCodehash: contracts_.zapRouter.codehash,
            feeCollectorCodehash: contracts_.feeCollector.codehash,
            hookCodehash: contracts_.feeHook.codehash,
            liquiditySeedEscrowCodehash: contracts_.liquiditySeedEscrow.codehash,
            liquidityLockCodehash: contracts_.liquidityLock.codehash,
            positionManagerCodehash: config.infrastructure.positionManager.codehash,
            routesHash: routeHash,
            seedConfigHash: seedConfigHash
        });
        factory.execute(contracts_.genesisEscrow, abi.encodeCall(GenesisEscrow.configureSystem, (system)));
    }

    function _validateClosedDomain(DeploymentConfig memory config, Result memory result) internal view {
        if (
            result.deploymentCount != 10 || result.deploymentDigest == bytes32(0)
                || result.contracts_.liquidityLock
                    != DeploymentAddress.computeCreate(result.contracts_.liquiditySeedEscrow, 1)
        ) revert GraphVerificationFailed();

        address[40] memory nodes;
        uint256 cursor;
        nodes[cursor++] = result.deploymentSigner;
        nodes[cursor++] = result.deploymentFactory;
        nodes[cursor++] = result.libraries.genesisSystemValidation;
        nodes[cursor++] = result.libraries.genesisVerification;
        nodes[cursor++] = result.libraries.liquiditySeedValidation;
        Contracts memory c = result.contracts_;
        nodes[cursor++] = c.metf;
        nodes[cursor++] = c.basketVault;
        nodes[cursor++] = c.zapRouter;
        nodes[cursor++] = c.feeCollector;
        nodes[cursor++] = c.feeHook;
        nodes[cursor++] = c.genesisEscrow;
        nodes[cursor++] = c.liquiditySeedEscrow;
        nodes[cursor++] = c.liquidityLock;
        Infrastructure memory infrastructure = config.infrastructure;
        nodes[cursor++] = infrastructure.weth;
        nodes[cursor++] = infrastructure.v2Router;
        nodes[cursor++] = infrastructure.v2Factory;
        nodes[cursor++] = infrastructure.v3Router;
        nodes[cursor++] = infrastructure.v3Factory;
        nodes[cursor++] = infrastructure.poolManager;
        nodes[cursor++] = infrastructure.positionManager;
        nodes[cursor++] = infrastructure.universalRouter;
        nodes[cursor++] = infrastructure.quoter;
        nodes[cursor++] = infrastructure.permit2;
        nodes[cursor++] = config.candidate.stateView;
        for (uint256 i; i < 5; ++i) {
            nodes[cursor++] = config.basket[i];
        }
        for (uint256 i; i < 5; ++i) {
            nodes[cursor++] = config.routes[i].pool;
        }
        nodes[cursor++] = config.roles.guardian;
        nodes[cursor++] = config.roles.feeRecipient;
        nodes[cursor++] = config.roles.opener;
        nodes[cursor++] = config.roles.keeper;
        nodes[cursor++] = config.roles.capacitySigner;
        nodes[cursor++] = config.roles.founder;
        if (cursor != nodes.length) revert GraphVerificationFailed();
        for (uint256 i; i < nodes.length; ++i) {
            if (nodes[i] == address(0)) revert GraphVerificationFailed();
            for (uint256 j; j < i; ++j) {
                if (nodes[i] == nodes[j]) revert GraphVerificationFailed();
            }
        }
    }

    function _verifyAndHash(DeploymentConfig memory config, Result memory result) internal view returns (bytes32) {
        Contracts memory c = result.contracts_;
        SystemDeploymentFactory deploymentFactory = SystemDeploymentFactory(result.deploymentFactory);
        if (
            deploymentFactory.deploymentCount() != result.deploymentCount
                || deploymentFactory.deploymentDigest() != result.deploymentDigest
                || METF(c.metf).vault() != c.basketVault || BasketVault(c.basketVault).metf() != METF(c.metf)
                || !BasketVault(c.basketVault).configured()
                || BasketVault(c.basketVault).guardian() != config.roles.guardian
                || BasketVault(c.basketVault).genesisEscrow() != c.genesisEscrow
                || BasketVault(c.basketVault).liquiditySeedEscrow() != c.liquiditySeedEscrow
                || BasketVault(c.basketVault).liquidityLock() != c.liquidityLock
                || BasketVault(c.basketVault).setupAuthority() != address(0)
                || ZapRouter(payable(c.zapRouter)).setupAuthority() != address(0)
                || GenesisEscrow(payable(c.genesisEscrow)).setupAuthority() != address(0)
                || LiquiditySeedEscrow(payable(c.liquiditySeedEscrow)).setupAuthority() != address(0)
                || FeeCollector(payable(c.feeCollector)).setupAuthority() != address(0)
                || !FeeCollector(payable(c.feeCollector)).sourcesFinalized()
                || FeeCollector(payable(c.feeCollector)).recipient() != config.roles.feeRecipient
                || FeeCollector(payable(c.feeCollector)).sourceMode(c.zapRouter) != FeeCollector.FeeSourceMode.Payable
                || FeeCollector(payable(c.feeCollector)).sourceMode(c.feeHook) != FeeCollector.FeeSourceMode.AccountOnly
                || FeeCollector(payable(c.feeCollector)).sourceMode(c.genesisEscrow)
                    != FeeCollector.FeeSourceMode.Payable || !ZapRouter(payable(c.zapRouter)).routesFinalized()
                || ZapRouter(payable(c.zapRouter)).routeHash() != result.routeHash
                || ZapRouter(payable(c.zapRouter)).feeCollector() != c.feeCollector
                || ZapRouter(payable(c.zapRouter)).weth() != config.infrastructure.weth
                || ZapRouter(payable(c.zapRouter)).v2Router() != config.infrastructure.v2Router
                || ZapRouter(payable(c.zapRouter)).v2Factory() != config.infrastructure.v2Factory
                || ZapRouter(payable(c.zapRouter)).v3Router() != config.infrastructure.v3Router
                || ZapRouter(payable(c.zapRouter)).v3Factory() != config.infrastructure.v3Factory
                || LiquiditySeedEscrow(payable(c.liquiditySeedEscrow)).seedConfigHash() != result.seedConfigHash
                || !LiquiditySeedEscrow(payable(c.liquiditySeedEscrow)).seedConfigCommitted()
                || !LiquiditySeedEscrow(payable(c.liquiditySeedEscrow)).systemConfigured()
                || LiquiditySeedEscrow(payable(c.liquiditySeedEscrow)).founder() != config.roles.founder
                || address(LiquiditySeedEscrow(payable(c.liquiditySeedEscrow)).positionManager())
                    != config.infrastructure.positionManager
                || LiquiditySeedEscrow(payable(c.liquiditySeedEscrow)).basketEth() != config.policy.basketEth
                || LiquiditySeedEscrow(payable(c.liquiditySeedEscrow)).lpNativeBudget() != config.policy.lpNativeBudget
                || LiquiditySeedEscrow(payable(c.liquiditySeedEscrow)).requiredFounderNotional()
                    != config.policy.basketEth + config.policy.lpNativeBudget
                || LiquiditySeedEscrow(payable(c.liquiditySeedEscrow)).genesisEscrow() != c.genesisEscrow
                || LiquiditySeedEscrow(payable(c.liquiditySeedEscrow)).vault() != c.basketVault
                || LiquiditySeedEscrow(payable(c.liquiditySeedEscrow)).metf() != c.metf
                || LiquiditySeedEscrow(payable(c.liquiditySeedEscrow)).zap() != c.zapRouter
                || LiquiditySeedEscrow(payable(c.liquiditySeedEscrow)).feeHook() != c.feeHook
                || LiquiditySeedEscrow(payable(c.liquiditySeedEscrow)).routesHash() != result.routeHash
                || LiquiditySeedEscrow(payable(c.liquiditySeedEscrow)).lock() != LiquidityLock(c.liquidityLock)
                || GenesisEscrow(payable(c.genesisEscrow)).liquiditySeedEscrow() != c.liquiditySeedEscrow
                || !GenesisEscrow(payable(c.genesisEscrow)).systemConfigured()
                || GenesisEscrow(payable(c.genesisEscrow)).opener() != config.roles.opener
                || GenesisEscrow(payable(c.genesisEscrow)).keeper() != config.roles.keeper
                || GenesisEscrow(payable(c.genesisEscrow)).capacitySigner() != config.roles.capacitySigner
                || GenesisEscrow(payable(c.genesisEscrow)).founder() != config.roles.founder
                || GenesisEscrow(payable(c.genesisEscrow)).feeCollector() != c.feeCollector
                || GenesisEscrow(payable(c.genesisEscrow)).positionManager() != config.infrastructure.positionManager
                || GenesisEscrow(payable(c.genesisEscrow)).routeHash() != result.routeHash
                || GenesisEscrow(payable(c.genesisEscrow)).liquidityLock() != c.liquidityLock
                || GenesisEscrow(payable(c.genesisEscrow)).expectedSeedConfigHash() != result.seedConfigHash
                || GenesisEscrow(payable(c.genesisEscrow)).requiredFounderNotional()
                    != config.policy.basketEth + config.policy.lpNativeBudget
                || GenesisEscrow(payable(c.genesisEscrow)).minExecutableTranche() == 0
                || GenesisEscrow(payable(c.genesisEscrow)).minRaise() == 0
                || GenesisEscrow(payable(c.genesisEscrow)).maxRaise() != config.policy.maxRaise
                || GenesisEscrow(payable(c.genesisEscrow)).perWalletCap() == 0
                || FeeHook(c.feeHook).initializer() != c.liquiditySeedEscrow
                || address(FeeHook(c.feeHook).feeCollector()) != c.feeCollector
                || FeeHook(c.feeHook).guardian() != config.roles.guardian || FeeHook(c.feeHook).projectFeeBps() != 100
                || Currency.unwrap(FeeHook(c.feeHook).metfCurrency()) != c.metf
                || address(FeeHook(c.feeHook).poolManager()) != config.infrastructure.poolManager
        ) revert GraphVerificationFailed();

        for (uint256 i; i < 5; ++i) {
            (RouteTypes.Venue venue, address pool, uint24 fee, bytes32 poolCodehash) =
                ZapRouter(payable(c.zapRouter)).routes(i);
            if (
                venue != config.routes[i].venue || pool != config.routes[i].pool || fee != config.routes[i].fee
                    || poolCodehash != config.routes[i].poolCodehash || pool.codehash != poolCodehash
            ) revert GraphVerificationFailed();
        }

        return keccak256(
            abi.encode(
                block.chainid,
                result.deploymentFactory,
                result.libraries,
                c,
                result.routeHash,
                result.seedConfigHash,
                config.policy.basketEth,
                config.policy.lpNativeBudget,
                config.policy.basketEth + config.policy.lpNativeBudget,
                GenesisEscrow(payable(c.genesisEscrow)).minExecutableTranche(),
                GenesisEscrow(payable(c.genesisEscrow)).minRaise(),
                GenesisEscrow(payable(c.genesisEscrow)).maxRaise(),
                GenesisEscrow(payable(c.genesisEscrow)).perWalletCap(),
                result.systemCommitment,
                result.canonicalPoolId,
                result.hookSalt,
                result.deploymentCount,
                result.deploymentDigest,
                config.roles,
                keccak256(
                    abi.encode(
                        config.candidate.manifestSha256,
                        config.candidate.snapshotBlock,
                        config.candidate.snapshotBlockHash
                    )
                )
            )
        );
    }

    function _systemCommitment(
        address vault,
        address metf,
        address genesis,
        address lock,
        address positionManager,
        address seed
    ) internal view returns (bytes32) {
        return keccak256(
            abi.encode(
                SYSTEM_COMMITMENT_TYPEHASH,
                block.chainid,
                vault,
                metf,
                metf.codehash,
                genesis,
                genesis.codehash,
                lock,
                lock.codehash,
                positionManager,
                positionManager.codehash,
                seed,
                seed.codehash
            )
        );
    }

    function _deployCreate2(SystemDeploymentFactory factory, bytes memory initCode, bytes32 salt)
        internal
        returns (address deployed)
    {
        address predicted = DeploymentAddress.computeCreate2(address(factory), salt, keccak256(initCode));
        deployed = factory.deployCreate2(initCode, salt, predicted);
        if (deployed.code.length == 0) revert CodehashMismatch();
    }

    function _validateConfig(DeploymentConfig memory config) internal view {
        uint256 alignedTranche = config.policy.minExecutableTranche;
        uint256 requiredRaise =
            alignedTranche == 0 ? 0 : _alignUp(Math.mulDiv(alignedTranche, 1_000, 99, Math.Rounding.Ceil), 500);
        uint256 derivedMinRaise = Math.max(1 ether, requiredRaise);
        if (
            config.roles.guardian == address(0) || config.roles.feeRecipient == address(0)
                || config.roles.opener == address(0) || config.roles.keeper == address(0)
                || config.roles.capacitySigner == address(0) || config.roles.founder == address(0)
                || config.policy.minExecutableTranche == 0 || config.policy.minExecutableTranche % 5 != 0
                || config.policy.maxRaise < derivedMinRaise || config.policy.maxRaise % 500 != 0
                || config.policy.basketEth == 0 || config.policy.basketEth % 5 != 0 || config.policy.lpNativeBudget == 0
                || config.policy.lpNativeBudget > uint256(uint128(type(int128).max))
                || config.candidate.manifestSha256 == bytes32(0) || config.candidate.snapshotBlock == 0
                || config.candidate.snapshotBlockHash == bytes32(0) || config.candidate.stateView == address(0)
                || config.candidate.stateView.codehash != config.candidate.stateViewCodehash
        ) revert InvalidConfig();
        address[6] memory roles = [
            config.roles.guardian,
            config.roles.feeRecipient,
            config.roles.opener,
            config.roles.keeper,
            config.roles.capacitySigner,
            config.roles.founder
        ];
        address[10] memory infra = [
            config.infrastructure.weth,
            config.infrastructure.v2Router,
            config.infrastructure.v2Factory,
            config.infrastructure.v3Router,
            config.infrastructure.v3Factory,
            config.infrastructure.poolManager,
            config.infrastructure.positionManager,
            config.infrastructure.universalRouter,
            config.infrastructure.quoter,
            config.infrastructure.permit2
        ];
        for (uint256 i; i < infra.length; ++i) {
            if (
                infra[i] == address(0) || infra[i].code.length == 0
                    || infra[i].codehash != config.candidate.infrastructureCodehashes[i]
            ) revert InvalidConfig();
            for (uint256 j; j < i; ++j) {
                if (infra[i] == infra[j]) revert InvalidConfig();
            }
        }
        for (uint256 i; i < roles.length; ++i) {
            if (block.chainid == 4_663 && (roles[i].code.length != 0 || _isMainnetSentinel(roles[i]))) {
                revert InvalidConfig();
            }
            if (roles[i] == config.candidate.stateView) revert InvalidConfig();
            for (uint256 j; j < i; ++j) {
                if (roles[i] == roles[j]) revert InvalidConfig();
            }
            for (uint256 j; j < infra.length; ++j) {
                if (roles[i] == infra[j]) revert InvalidConfig();
            }
        }
        for (uint256 i; i < 5; ++i) {
            if (
                config.basket[i] == address(0) || config.basket[i].code.length == 0
                    || config.routes[i].pool == address(0) || config.routes[i].pool.code.length == 0
                    || config.routes[i].pool.codehash != config.routes[i].poolCodehash
                    || config.basket[i].codehash != config.candidate.tokenCodehashes[i]
                    || IERC20Metadata(config.basket[i]).decimals() != config.candidate.tokenDecimals[i]
                    || IERC20(config.basket[i]).totalSupply() != config.candidate.tokenTotalSupplies[i]
                    || config.routes[i].venue == RouteTypes.Venue.None
                    || (config.routes[i].venue == RouteTypes.Venue.V2 && config.routes[i].fee != 0)
                    || (config.routes[i].venue == RouteTypes.Venue.V3
                        && (config.routes[i].fee == 0 || config.routes[i].fee >= 1_000_000))
            ) revert InvalidConfig();
            for (uint256 j; j < roles.length; ++j) {
                if (config.basket[i] == roles[j] || config.routes[i].pool == roles[j]) revert InvalidConfig();
            }
            for (uint256 j; j < infra.length; ++j) {
                if (config.basket[i] == infra[j] || config.routes[i].pool == infra[j]) revert InvalidConfig();
            }
            if (
                config.basket[i] == config.candidate.stateView || config.routes[i].pool == config.candidate.stateView
                    || config.basket[i] == config.routes[i].pool
            ) revert InvalidConfig();
            for (uint256 j; j < i; ++j) {
                if (
                    config.basket[i] == config.basket[j] || config.routes[i].pool == config.routes[j].pool
                        || config.basket[i] == config.routes[j].pool || config.routes[i].pool == config.basket[j]
                ) {
                    revert InvalidConfig();
                }
            }
        }
    }

    function _alignUp(uint256 value, uint256 unit) internal pure returns (uint256) {
        uint256 remainder = value % unit;
        return remainder == 0 ? value : value + (unit - remainder);
    }

    function _isMainnetSentinel(address candidate) internal pure returns (bool) {
        uint160 value = uint160(candidate);
        return value <= 0xffff || candidate == address(0xDEC1000000000000000000000000000000004663)
            || candidate == address(0x000000000000000000000000000000000000dEaD)
            || candidate == address(0x1111111111111111111111111111111111111111)
            || candidate == address(0x2222222222222222222222222222222222222222);
    }

    function _loadMainnetCandidate() internal returns (DeploymentConfig memory config) {
        if (block.chainid != 4_663) revert WrongChain(4_663, block.chainid);
        string memory candidatePath = "../config/chains/4663.json";
        string memory raw = vm.readFile(candidatePath);
        if (
            vm.parseJsonUint(raw, ".schemaVersion") != 1 || vm.parseJsonUint(raw, ".chainId") != 4_663
                || keccak256(bytes(vm.parseJsonString(raw, ".manifestType")))
                    != keccak256("metf.phase0.predeployment-route-candidate")
                || keccak256(bytes(vm.parseJsonString(raw, ".chainName"))) != keccak256("Robinhood Chain")
                || keccak256(bytes(vm.parseJsonString(raw, ".rpcUrl")))
                    != keccak256("https://rpc.mainnet.chain.robinhood.com")
                || keccak256(bytes(vm.parseJsonString(raw, ".admissionStatus"))) != keccak256("pending")
                || keccak256(bytes(vm.parseJsonString(raw, ".routeHashStatus")))
                    != keccak256("pending-task10-deployment-graph")
                || keccak256(bytes(vm.parseJsonString(raw, ".automatedForkGate"))) != keccak256("passed")
                || vm.parseJsonUint(raw, ".forkTest.passed") != 5 || vm.parseJsonUint(raw, ".forkTest.failed") != 0
                || vm.parseJsonUint(raw, ".forkTest.skipped") != 0
        ) revert InvalidConfig();
        config.candidate.manifestSha256 = sha256(vm.readFileBinary(candidatePath));
        config.candidate.snapshotBlock = vm.parseJsonUint(raw, ".snapshot.blockNumber");
        config.candidate.snapshotBlockHash = vm.parseJsonBytes32(raw, ".snapshot.blockHash");
        if (
            config.candidate.snapshotBlock == 0 || config.candidate.snapshotBlockHash == bytes32(0)
                || block.number != config.candidate.snapshotBlock
        ) revert InvalidConfig();
        vm.roll(config.candidate.snapshotBlock + 1);
        if (blockhash(config.candidate.snapshotBlock) != config.candidate.snapshotBlockHash) revert InvalidConfig();
        config.infrastructure = Infrastructure({
            weth: vm.parseJsonAddress(raw, ".infrastructure.weth.address"),
            v2Router: vm.parseJsonAddress(raw, ".infrastructure.v2.router"),
            v2Factory: vm.parseJsonAddress(raw, ".infrastructure.v2.factory"),
            v3Router: vm.parseJsonAddress(raw, ".infrastructure.v3.router"),
            v3Factory: vm.parseJsonAddress(raw, ".infrastructure.v3.factory"),
            poolManager: vm.parseJsonAddress(raw, ".infrastructure.v4.poolManager"),
            positionManager: vm.parseJsonAddress(raw, ".infrastructure.v4.positionManager"),
            universalRouter: vm.parseJsonAddress(raw, ".infrastructure.v4.universalRouter"),
            quoter: vm.parseJsonAddress(raw, ".infrastructure.v4.quoter"),
            permit2: vm.parseJsonAddress(raw, ".infrastructure.v4.permit2")
        });
        config.candidate.stateView = vm.parseJsonAddress(raw, ".infrastructure.v4.stateView");
        config.candidate.stateViewCodehash = vm.parseJsonBytes32(raw, ".infrastructure.v4.stateViewCodehash");
        config.candidate.infrastructureCodehashes = [
            vm.parseJsonBytes32(raw, ".infrastructure.weth.codehash"),
            vm.parseJsonBytes32(raw, ".infrastructure.v2.routerCodehash"),
            vm.parseJsonBytes32(raw, ".infrastructure.v2.factoryCodehash"),
            vm.parseJsonBytes32(raw, ".infrastructure.v3.routerCodehash"),
            vm.parseJsonBytes32(raw, ".infrastructure.v3.factoryCodehash"),
            vm.parseJsonBytes32(raw, ".infrastructure.v4.poolManagerCodehash"),
            vm.parseJsonBytes32(raw, ".infrastructure.v4.positionManagerCodehash"),
            vm.parseJsonBytes32(raw, ".infrastructure.v4.universalRouterCodehash"),
            vm.parseJsonBytes32(raw, ".infrastructure.v4.quoterCodehash"),
            vm.parseJsonBytes32(raw, ".infrastructure.v4.permit2Codehash")
        ];
        string[5] memory expectedSymbols = [string("CASHCAT"), "DIH", "ARROW", "MARIAN", "4663"];
        for (uint256 i; i < 5; ++i) {
            string memory prefix = string.concat(".tokens[", vm.toString(i), "]");
            config.basket[i] = vm.parseJsonAddress(raw, string.concat(prefix, ".address"));
            string memory venue = vm.parseJsonString(raw, string.concat(prefix, ".route.venue"));
            uint256 rawFee = vm.parseJsonUint(raw, string.concat(prefix, ".route.fee"));
            RouteTypes.Venue routeVenue = _parseCandidateVenueAndFee(venue, rawFee);
            if (
                vm.parseJsonUint(raw, string.concat(prefix, ".index")) != i
                    || keccak256(bytes(vm.parseJsonString(raw, string.concat(prefix, ".symbol"))))
                        != keccak256(bytes(expectedSymbols[i]))
            ) revert InvalidConfig();
            address routePool = vm.parseJsonAddress(raw, string.concat(prefix, ".route.pool"));
            address routeRouter = vm.parseJsonAddress(raw, string.concat(prefix, ".route.router"));
            address routeFactory = vm.parseJsonAddress(raw, string.concat(prefix, ".route.factory"));
            address expectedRouter =
                routeVenue == RouteTypes.Venue.V2 ? config.infrastructure.v2Router : config.infrastructure.v3Router;
            address expectedFactory =
                routeVenue == RouteTypes.Venue.V2 ? config.infrastructure.v2Factory : config.infrastructure.v3Factory;
            if (
                routeRouter != expectedRouter || routeFactory != expectedFactory
                    || vm.parseJsonAddress(raw, string.concat(prefix, ".pool")) != routePool
                    || vm.parseJsonAddress(raw, string.concat(prefix, ".router")) != routeRouter
            ) revert InvalidConfig();
            uint256 rawDecimals = vm.parseJsonUint(raw, string.concat(prefix, ".decimals"));
            if (rawDecimals > 36) revert InvalidConfig();
            config.candidate.tokenDecimals[i] = uint8(rawDecimals);
            config.candidate.tokenTotalSupplies[i] =
                vm.parseUint(vm.parseJsonString(raw, string.concat(prefix, ".totalSupply")));
            config.candidate.tokenCodehashes[i] = vm.parseJsonBytes32(raw, string.concat(prefix, ".tokenCodehash"));
            config.routes[i] = RouteTypes.Route({
                venue: routeVenue,
                pool: routePool,
                fee: uint24(rawFee),
                poolCodehash: vm.parseJsonBytes32(raw, string.concat(prefix, ".route.poolCodehash"))
            });
        }
        config.roles = _rolesFromEnvironment();
        config.policy = _policyFromEnvironment();
    }

    function _parseCandidateVenueAndFee(string memory venue, uint256 fee)
        internal
        pure
        returns (RouteTypes.Venue parsed)
    {
        bytes32 venueHash = keccak256(bytes(venue));
        if (venueHash == keccak256("v2")) {
            if (fee != 0) revert InvalidConfig();
            return RouteTypes.Venue.V2;
        }
        if (venueHash == keccak256("v3")) {
            if (fee == 0 || fee >= 1_000_000) revert InvalidConfig();
            return RouteTypes.Venue.V3;
        }
        revert InvalidConfig();
    }

    function _rolesFromEnvironment() internal view returns (Roles memory roles) {
        if (block.chainid == 4_663) {
            return Roles({
                guardian: vm.envAddress("GUARDIAN"),
                feeRecipient: vm.envAddress("FEE_RECIPIENT"),
                opener: vm.envAddress("GENESIS_OPENER"),
                keeper: vm.envAddress("GENESIS_KEEPER"),
                capacitySigner: vm.envAddress("CAPACITY_SIGNER"),
                founder: vm.envAddress("FOUNDER")
            });
        }
        roles = Roles({
            guardian: vm.envOr("GUARDIAN", address(0x1001)),
            feeRecipient: vm.envOr("FEE_RECIPIENT", address(0x1002)),
            opener: vm.envOr("GENESIS_OPENER", address(0x1003)),
            keeper: vm.envOr("GENESIS_KEEPER", address(0x1004)),
            capacitySigner: vm.envOr("CAPACITY_SIGNER", address(0x1005)),
            founder: vm.envOr("FOUNDER", address(0x1006))
        });
    }

    function _policyFromEnvironment() internal view returns (GenesisPolicy memory policy) {
        if (block.chainid == 4_663) {
            return GenesisPolicy({
                minExecutableTranche: vm.envUint("MIN_EXECUTABLE_TRANCHE"),
                maxRaise: vm.envUint("MAX_RAISE"),
                basketEth: vm.envUint("SEED_BASKET_ETH"),
                lpNativeBudget: vm.envUint("LP_NATIVE_BUDGET")
            });
        }
        policy = GenesisPolicy({
            minExecutableTranche: vm.envOr("MIN_EXECUTABLE_TRANCHE", uint256(0.01 ether)),
            maxRaise: vm.envOr("MAX_RAISE", uint256(10 ether)),
            basketEth: vm.envOr("SEED_BASKET_ETH", uint256(1 ether)),
            lpNativeBudget: vm.envOr("LP_NATIVE_BUDGET", uint256(1 ether))
        });
    }

    function _deployDryRunDependencies() internal returns (DeploymentConfig memory config) {
        DryCode weth = new DryCode();
        DryV2Factory v2Factory = new DryV2Factory();
        DryV3Factory v3Factory = new DryV3Factory();
        DryV2Router v2Router = new DryV2Router(address(v2Factory), address(weth));
        DryV3Router v3Router = new DryV3Router(address(v3Factory), address(weth));
        DryCode poolManager = new DryCode();
        DryCode permit2 = new DryCode();
        DryPositionManager positionManager = new DryPositionManager(address(poolManager), address(permit2));
        DryCode universalRouter = new DryCode();
        DryCode quoter = new DryCode();
        DryCode stateView = new DryCode();
        config.infrastructure = Infrastructure({
            weth: address(weth),
            v2Router: address(v2Router),
            v2Factory: address(v2Factory),
            v3Router: address(v3Router),
            v3Factory: address(v3Factory),
            poolManager: address(poolManager),
            positionManager: address(positionManager),
            universalRouter: address(universalRouter),
            quoter: address(quoter),
            permit2: address(permit2)
        });
        config.candidate.manifestSha256 = sha256("metf.phase0.synthetic-testnet-route-candidate");
        config.candidate.snapshotBlock = block.number;
        config.candidate.snapshotBlockHash = keccak256(abi.encode(block.chainid, block.number, "task10-dry-run"));
        config.candidate.stateView = address(stateView);
        config.candidate.stateViewCodehash = address(stateView).codehash;
        config.candidate.infrastructureCodehashes = [
            address(weth).codehash,
            address(v2Router).codehash,
            address(v2Factory).codehash,
            address(v3Router).codehash,
            address(v3Factory).codehash,
            address(poolManager).codehash,
            address(positionManager).codehash,
            address(universalRouter).codehash,
            address(quoter).codehash,
            address(permit2).codehash
        ];
        for (uint256 i; i < 5; ++i) {
            DryToken token = new DryToken(string.concat("Dry ", vm.toString(i)), string.concat("D", vm.toString(i)));
            DryPool pool = new DryPool(address(v3Factory), address(weth), address(token), 3_000);
            v3Factory.setPool(address(token), address(weth), 3_000, address(pool));
            config.basket[i] = address(token);
            config.routes[i] = RouteTypes.Route(RouteTypes.Venue.V3, address(pool), 3_000, address(pool).codehash);
            config.candidate.tokenCodehashes[i] = address(token).codehash;
            config.candidate.tokenDecimals[i] = token.decimals();
            config.candidate.tokenTotalSupplies[i] = token.totalSupply();
        }
        config.roles = _rolesFromEnvironment();
        config.policy = _policyFromEnvironment();
    }

    function _logResult(Result memory result) internal view {
        console2.log("mETF deployment dry-run; no transaction broadcast");
        console2.log("chainId", block.chainid);
        console2.log("factory", result.deploymentFactory);
        console2.log("METF", result.contracts_.metf);
        console2.log("BasketVault", result.contracts_.basketVault);
        console2.log("ZapRouter", result.contracts_.zapRouter);
        console2.log("FeeCollector", result.contracts_.feeCollector);
        console2.log("FeeHook", result.contracts_.feeHook);
        console2.log("GenesisEscrow", result.contracts_.genesisEscrow);
        console2.log("LiquiditySeedEscrow", result.contracts_.liquiditySeedEscrow);
        console2.log("LiquidityLock", result.contracts_.liquidityLock);
        console2.logBytes32(result.routeHash);
        console2.logBytes32(result.graphHash);
    }

    function _writeRuntimeFiles(Result memory result, string memory prefix) internal {
        _writeRuntime(prefix, "deploymentFactory", result.deploymentFactory);
        _writeRuntime(prefix, "genesisSystemValidation", result.libraries.genesisSystemValidation);
        _writeRuntime(prefix, "genesisVerification", result.libraries.genesisVerification);
        _writeRuntime(prefix, "liquiditySeedValidation", result.libraries.liquiditySeedValidation);
        Contracts memory c = result.contracts_;
        _writeRuntime(prefix, "metf", c.metf);
        _writeRuntime(prefix, "basketVault", c.basketVault);
        _writeRuntime(prefix, "zapRouter", c.zapRouter);
        _writeRuntime(prefix, "feeCollector", c.feeCollector);
        _writeRuntime(prefix, "feeHook", c.feeHook);
        _writeRuntime(prefix, "genesisEscrow", c.genesisEscrow);
        _writeRuntime(prefix, "liquiditySeedEscrow", c.liquiditySeedEscrow);
        _writeRuntime(prefix, "liquidityLock", c.liquidityLock);
    }

    function _writeRuntime(string memory prefix, string memory key, address target) private {
        vm.writeFileBinary(string.concat(prefix, ".", key, ".runtime"), target.code);
    }

    function _coreReceiptJson(DeploymentConfig memory config, Result memory result, string memory runtimePrefix)
        internal
        view
        returns (string memory)
    {
        string memory zeroCommit = "0000000000000000000000000000000000000000";
        string memory sourceCommit = vm.envOr("SOURCE_COMMIT", zeroCommit);
        string memory contractsTree = vm.envOr("SOURCE_CONTRACTS_TREE", zeroCommit);
        bytes32 dependencySha = sha256(vm.readFileBinary("../dependencies.lock.json"));
        bytes32 foundrySha = sha256(vm.readFileBinary("foundry.toml"));
        string memory bytecodeManifestPath =
            vm.envOr("TASK10_BYTECODE_MANIFEST", string("../deployments/bytecode/task10-standard.json"));
        bytes32 bytecodeManifestSha = sha256(vm.readFileBinary(bytecodeManifestPath));
        uint256 receiptBlockNumber = block.chainid == 4_663 ? config.candidate.snapshotBlock : block.number;
        bytes32 receiptBlockHash = block.chainid == 4_663
            ? config.candidate.snapshotBlockHash
            : keccak256(abi.encode(result.graphHash, block.number, "task10-synthetic-testnet"));
        string memory network = block.chainid == 4_663 ? "Robinhood Chain" : "Robinhood Chain Testnet Dry Run";
        string memory explorer = block.chainid == 4_663
            ? "https://robinhoodchain.blockscout.com"
            : "https://explorer.testnet.chain.robinhood.com";

        return string.concat(
            "{",
            '"receiptType":"metf.phase0.deployment",',
            '"schemaVersion":1,',
            '"deploymentStatus":"dry-run",',
            '"chainId":',
            vm.toString(block.chainid),
            ",",
            '"networkName":"',
            network,
            '",',
            '"gitCommit":"',
            sourceCommit,
            '",',
            '"sourceManifest":{"gitCommit":"',
            sourceCommit,
            '","contractsTree":"',
            contractsTree,
            '","dependenciesLockSha256":"',
            _strip0x(vm.toString(dependencySha)),
            '","foundryTomlSha256":"',
            _strip0x(vm.toString(foundrySha)),
            '","bytecodeManifestSha256":"',
            _strip0x(vm.toString(bytecodeManifestSha)),
            '","routeCandidateSha256":"',
            _strip0x(vm.toString(config.candidate.manifestSha256)),
            '"},',
            '"compiler":{"version":"0.8.26","evmVersion":"cancun","optimizer":{"enabled":true,"runs":200},"viaIR":false},',
            '"blockContext":{"kind":"simulation","number":',
            vm.toString(receiptBlockNumber),
            ',"hash":"',
            vm.toString(receiptBlockHash),
            '","timestamp":',
            vm.toString(block.timestamp),
            "},",
            '"deploymentFactory":',
            _binding(result.deploymentFactory, explorer),
            ",",
            '"deploymentIntent":',
            _deploymentIntentJson(result),
            ",",
            '"contracts":',
            _contractsJson(result.contracts_, explorer),
            ",",
            '"libraries":',
            _librariesJson(result.libraries, explorer),
            ",",
            '"tokens":',
            _tokensJson(config),
            ",",
            '"routes":',
            _routesJson(config),
            ",",
            '"routeInfrastructure":',
            _routeInfrastructureJson(config.infrastructure, explorer),
            ",",
            '"routeCandidate":',
            _routeCandidateJson(config, explorer),
            ",",
            '"routeHash":"',
            vm.toString(result.routeHash),
            '",',
            '"seedConfigHash":"',
            vm.toString(result.seedConfigHash),
            '",',
            '"seedPolicy":',
            _seedPolicyJson(result),
            ",",
            '"requiredFounderNotional":',
            vm.toString(LiquiditySeedEscrow(payable(result.contracts_.liquiditySeedEscrow)).requiredFounderNotional()),
            ",",
            '"genesisPolicy":',
            _genesisPolicyJson(result),
            ",",
            '"systemCommitment":"',
            vm.toString(result.systemCommitment),
            '","hookSalt":"',
            vm.toString(result.hookSalt),
            '","deploymentCount":',
            vm.toString(result.deploymentCount),
            ',"deploymentDigest":"',
            vm.toString(result.deploymentDigest),
            '",',
            '"graphHash":"',
            vm.toString(result.graphHash),
            '",',
            '"canonicalPoolKey":',
            _poolKeyJson(result),
            ",",
            '"infrastructure":',
            _infrastructureJson(config.infrastructure, explorer),
            ",",
            '"roles":',
            _rolesJson(config.roles),
            ",",
            '"transactions":',
            _transactionsJson(),
            ",",
            '"buildAttestation":',
            _coreAttestationJson(config, result, runtimePrefix),
            ",",
            '"quoteService":{"status":"pending-task18","endpoint":"","serviceVersion":"","evidenceSha256":""},',
            '"explorerBaseUrl":"',
            explorer,
            '"',
            "}"
        );
    }

    function _contractsJson(Contracts memory c, string memory explorer) internal view returns (string memory) {
        return string.concat(
            "{",
            '"metf":',
            _binding(c.metf, explorer),
            ",",
            '"basketVault":',
            _binding(c.basketVault, explorer),
            ",",
            '"zapRouter":',
            _binding(c.zapRouter, explorer),
            ",",
            '"feeCollector":',
            _binding(c.feeCollector, explorer),
            ",",
            '"feeHook":',
            _binding(c.feeHook, explorer),
            ",",
            '"genesisEscrow":',
            _binding(c.genesisEscrow, explorer),
            ",",
            '"liquiditySeedEscrow":',
            _binding(c.liquiditySeedEscrow, explorer),
            ",",
            '"liquidityLock":',
            _binding(c.liquidityLock, explorer),
            "}"
        );
    }

    function _deploymentIntentJson(Result memory result) internal view returns (string memory) {
        bytes memory factoryArgs = abi.encode(result.deploymentSigner);
        bytes32 initCodeHash = keccak256(abi.encodePacked(_creation("deploymentFactory"), factoryArgs));
        return string.concat(
            '{"signer":"',
            vm.toString(result.deploymentSigner),
            '","nonce":',
            vm.toString(result.deploymentSignerNonce),
            ',"predictedFactory":"',
            vm.toString(DeploymentAddress.computeCreate(result.deploymentSigner, result.deploymentSignerNonce)),
            '","factoryInitCodeHash":"',
            vm.toString(initCodeHash),
            '"}'
        );
    }

    function _seedPolicyJson(Result memory result) internal view returns (string memory) {
        LiquiditySeedEscrow seed = LiquiditySeedEscrow(payable(result.contracts_.liquiditySeedEscrow));
        if (seed.seedConfigHash() != result.seedConfigHash) revert GraphVerificationFailed();
        return string.concat(
            '{"basketEth":',
            vm.toString(seed.basketEth()),
            ',"lpNativeBudget":',
            vm.toString(seed.lpNativeBudget()),
            "}"
        );
    }

    function _genesisPolicyJson(Result memory result) internal view returns (string memory) {
        GenesisEscrow genesis = GenesisEscrow(payable(result.contracts_.genesisEscrow));
        return string.concat(
            '{"minExecutableTranche":',
            vm.toString(genesis.minExecutableTranche()),
            ',"minRaise":',
            vm.toString(genesis.minRaise()),
            ',"maxRaise":',
            vm.toString(genesis.maxRaise()),
            ',"perWalletCap":',
            vm.toString(genesis.perWalletCap()),
            "}"
        );
    }

    function _librariesJson(Libraries memory l, string memory explorer) internal view returns (string memory) {
        return string.concat(
            "{",
            '"genesisSystemValidation":',
            _binding(l.genesisSystemValidation, explorer),
            ",",
            '"genesisVerification":',
            _binding(l.genesisVerification, explorer),
            ",",
            '"liquiditySeedValidation":',
            _binding(l.liquiditySeedValidation, explorer),
            "}"
        );
    }

    function _binding(address target, string memory explorer) internal view returns (string memory) {
        return string.concat(
            '{"address":"',
            vm.toString(target),
            '","codehash":"',
            vm.toString(target.codehash),
            '","deploymentTx":"0x0000000000000000000000000000000000000000000000000000000000000000",',
            '"explorerUrl":"',
            explorer,
            "/address/",
            vm.toString(target),
            '","sourceVerificationStatus":"pending-task18"}'
        );
    }

    function _tokensJson(DeploymentConfig memory config) internal view returns (string memory json) {
        string[5] memory symbols = [string("CASHCAT"), "DIH", "ARROW", "MARIAN", "4663"];
        json = "[";
        for (uint256 i; i < 5; ++i) {
            uint8 decimals = IERC20Metadata(config.basket[i]).decimals();
            json = string.concat(
                json,
                i == 0 ? "" : ",",
                '{"index":',
                vm.toString(i),
                ',"symbol":"',
                symbols[i],
                '","address":"',
                vm.toString(config.basket[i]),
                '","decimals":',
                vm.toString(decimals),
                ',"totalSupply":',
                vm.toString(IERC20(config.basket[i]).totalSupply()),
                ',"tokenCodehash":"',
                vm.toString(config.basket[i].codehash),
                '"',
                "}"
            );
        }
        json = string.concat(json, "]");
    }

    function _poolKeyJson(Result memory result) internal view returns (string memory) {
        return string.concat(
            '{"currency0":"0x0000000000000000000000000000000000000000","currency1":"',
            vm.toString(result.contracts_.metf),
            '","fee":3000,"tickSpacing":60,"hooks":"',
            vm.toString(result.contracts_.feeHook),
            '","poolId":"',
            vm.toString(result.canonicalPoolId),
            '"}'
        );
    }

    function _routesJson(DeploymentConfig memory config) internal view returns (string memory json) {
        json = "[";
        for (uint256 i; i < 5; ++i) {
            RouteTypes.Route memory route = config.routes[i];
            string memory venue = route.venue == RouteTypes.Venue.V2 ? "v2" : "v3";
            address router =
                route.venue == RouteTypes.Venue.V2 ? config.infrastructure.v2Router : config.infrastructure.v3Router;
            address factory =
                route.venue == RouteTypes.Venue.V2 ? config.infrastructure.v2Factory : config.infrastructure.v3Factory;
            json = string.concat(
                json,
                i == 0 ? "" : ",",
                '{"index":',
                vm.toString(i),
                ',"token":"',
                vm.toString(config.basket[i]),
                '","venue":"',
                venue,
                '","router":"',
                vm.toString(router),
                '","factory":"',
                vm.toString(factory),
                '","pool":"',
                vm.toString(route.pool),
                '","fee":',
                vm.toString(route.fee),
                ',"poolCodehash":"',
                vm.toString(route.poolCodehash),
                '"}'
            );
        }
        json = string.concat(json, "]");
    }

    function _routeCandidateJson(DeploymentConfig memory config, string memory explorer)
        internal
        view
        returns (string memory)
    {
        string memory manifestType = block.chainid == 4_663
            ? "metf.phase0.predeployment-route-candidate"
            : "metf.phase0.synthetic-testnet-route-candidate";
        return string.concat(
            '{"manifestType":"',
            manifestType,
            '","manifestSha256":"',
            vm.toString(config.candidate.manifestSha256),
            '","snapshotBlock":',
            vm.toString(config.candidate.snapshotBlock),
            ',"snapshotBlockHash":"',
            vm.toString(config.candidate.snapshotBlockHash),
            '","stateView":',
            _binding(config.candidate.stateView, explorer),
            "}"
        );
    }

    function _routeInfrastructureJson(Infrastructure memory i, string memory explorer)
        internal
        view
        returns (string memory)
    {
        return string.concat(
            '{"weth":',
            _binding(i.weth, explorer),
            ',"v2Router":',
            _binding(i.v2Router, explorer),
            ',"v2Factory":',
            _binding(i.v2Factory, explorer),
            ',"v3Router":',
            _binding(i.v3Router, explorer),
            ',"v3Factory":',
            _binding(i.v3Factory, explorer),
            "}"
        );
    }

    function _infrastructureJson(Infrastructure memory i, string memory explorer)
        internal
        view
        returns (string memory)
    {
        return string.concat(
            "{",
            '"poolManager":',
            _binding(i.poolManager, explorer),
            ",",
            '"positionManager":',
            _binding(i.positionManager, explorer),
            ",",
            '"universalRouter":',
            _binding(i.universalRouter, explorer),
            ",",
            '"quoter":',
            _binding(i.quoter, explorer),
            ",",
            '"permit2":',
            _binding(i.permit2, explorer),
            "}"
        );
    }

    function _rolesJson(Roles memory r) internal view returns (string memory) {
        return string.concat(
            '{"guardian":"',
            vm.toString(r.guardian),
            '","feeRecipient":"',
            vm.toString(r.feeRecipient),
            '","opener":"',
            vm.toString(r.opener),
            '","keeper":"',
            vm.toString(r.keeper),
            '","capacitySigner":"',
            vm.toString(r.capacitySigner),
            '","founder":"',
            vm.toString(r.founder),
            '"}'
        );
    }

    function _transactionsJson() internal pure returns (string memory) {
        // Core receipts are intentionally non-admissible. Python derives the exact
        // 24-transaction ABI plan from the attested graph instead of trusting authored flags.
        return "[]";
    }

    function _coreAttestationJson(DeploymentConfig memory config, Result memory result, string memory runtimePrefix)
        internal
        view
        returns (string memory)
    {
        Contracts memory c = result.contracts_;
        Libraries memory l = result.libraries;
        ZapRouter.Config memory zapConfig = _zapConfig(config, c, result.deploymentFactory);
        bytes memory genesisCreation = _linkedGenesisCreation(l);
        bytes memory genesisArgs = abi.encode(
            result.deploymentFactory,
            config.roles.opener,
            config.roles.keeper,
            config.roles.capacitySigner,
            config.roles.founder,
            config.policy.minExecutableTranche,
            config.policy.maxRaise
        );
        bytes memory seedCreation = _linkedSeedCreation(l);
        bytes memory seedArgs =
            abi.encode(result.deploymentFactory, config.roles.founder, config.infrastructure.positionManager);
        bytes memory hookArgs = abi.encode(
            IPoolManager(config.infrastructure.poolManager),
            Currency.wrap(c.metf),
            FeeCollector(payable(c.feeCollector)),
            c.liquiditySeedEscrow,
            config.roles.guardian
        );
        string memory entries = string.concat(
            '"deploymentFactory":',
            _artifactJson(
                runtimePrefix,
                "deploymentFactory",
                "src/deployment/SystemDeploymentFactory.sol",
                "SystemDeploymentFactory",
                _creation("deploymentFactory"),
                abi.encode(result.deploymentSigner),
                result.deploymentFactory,
                "EOA_CREATE",
                bytes32(0),
                result.deploymentSignerNonce,
                "{}"
            ),
            ',"genesisSystemValidation":',
            _artifactJson(
                runtimePrefix,
                "genesisSystemValidation",
                "src/libraries/GenesisSystemValidation.sol",
                "GenesisSystemValidation",
                _creation("genesisSystemValidation"),
                bytes(""),
                l.genesisSystemValidation,
                "CREATE2",
                SALT_GENESIS_SYSTEM_VALIDATION,
                0,
                "{}"
            ),
            ',"genesisVerification":',
            _artifactJson(
                runtimePrefix,
                "genesisVerification",
                "src/libraries/GenesisVerification.sol",
                "GenesisVerification",
                _creation("genesisVerification"),
                bytes(""),
                l.genesisVerification,
                "CREATE2",
                SALT_GENESIS_VERIFICATION,
                0,
                "{}"
            ),
            ',"liquiditySeedValidation":',
            _artifactJson(
                runtimePrefix,
                "liquiditySeedValidation",
                "src/libraries/LiquiditySeedValidation.sol",
                "LiquiditySeedValidation",
                _creation("liquiditySeedValidation"),
                bytes(""),
                l.liquiditySeedValidation,
                "CREATE2",
                SALT_LIQUIDITY_SEED_VALIDATION,
                0,
                "{}"
            )
        );
        entries = string.concat(
            entries,
            _projectAttestationEntries(
                config, result, runtimePrefix, genesisCreation, genesisArgs, seedCreation, seedArgs, hookArgs, zapConfig
            )
        );
        return string.concat(
            '{"format":"metf.solc-standard-json-replay-v1","status":"core-runtime-captured",',
            '"contracts":{',
            entries,
            "}}"
        );
    }

    function _projectAttestationEntries(
        DeploymentConfig memory config,
        Result memory result,
        string memory runtimePrefix,
        bytes memory genesisCreation,
        bytes memory genesisArgs,
        bytes memory seedCreation,
        bytes memory seedArgs,
        bytes memory hookArgs,
        ZapRouter.Config memory zapConfig
    ) internal view returns (string memory entries) {
        Contracts memory c = result.contracts_;
        string memory genesisLinks = string.concat(
            '{"src/libraries/GenesisSystemValidation.sol:GenesisSystemValidation":"',
            vm.toString(result.libraries.genesisSystemValidation),
            '","src/libraries/GenesisVerification.sol:GenesisVerification":"',
            vm.toString(result.libraries.genesisVerification),
            '"}'
        );
        string memory seedLinks = string.concat(
            '{"src/libraries/LiquiditySeedValidation.sol:LiquiditySeedValidation":"',
            vm.toString(result.libraries.liquiditySeedValidation),
            '"}'
        );
        entries = string.concat(
            ',"genesisEscrow":',
            _artifactJson(
                runtimePrefix,
                "genesisEscrow",
                "src/GenesisEscrow.sol",
                "GenesisEscrow",
                genesisCreation,
                genesisArgs,
                c.genesisEscrow,
                "CREATE2",
                SALT_GENESIS_ESCROW,
                0,
                genesisLinks
            ),
            ',"liquiditySeedEscrow":',
            _artifactJson(
                runtimePrefix,
                "liquiditySeedEscrow",
                "src/LiquiditySeedEscrow.sol",
                "LiquiditySeedEscrow",
                seedCreation,
                seedArgs,
                c.liquiditySeedEscrow,
                "CREATE2",
                SALT_LIQUIDITY_SEED_ESCROW,
                0,
                seedLinks
            ),
            ',"metf":',
            _artifactJson(
                runtimePrefix,
                "metf",
                "src/METF.sol",
                "METF",
                _creation("metf"),
                abi.encode("Meme ETF", "mETF", c.basketVault),
                c.metf,
                "CREATE",
                bytes32(0),
                6,
                "{}"
            ),
            ',"basketVault":',
            _artifactJson(
                runtimePrefix,
                "basketVault",
                "src/BasketVault.sol",
                "BasketVault",
                _creation("basketVault"),
                abi.encode(config.basket, config.roles.guardian, result.deploymentFactory, result.systemCommitment),
                c.basketVault,
                "CREATE",
                bytes32(0),
                7,
                "{}"
            )
        );
        entries = string.concat(
            entries,
            ',"feeCollector":',
            _artifactJson(
                runtimePrefix,
                "feeCollector",
                "src/FeeCollector.sol",
                "FeeCollector",
                _creation("feeCollector"),
                abi.encode(config.roles.feeRecipient, result.deploymentFactory),
                c.feeCollector,
                "CREATE",
                bytes32(0),
                8,
                "{}"
            ),
            ',"zapRouter":',
            _artifactJson(
                runtimePrefix,
                "zapRouter",
                "src/ZapRouter.sol",
                "ZapRouter",
                _creation("zapRouter"),
                abi.encode(zapConfig),
                c.zapRouter,
                "CREATE",
                bytes32(0),
                9,
                "{}"
            ),
            ',"feeHook":',
            _artifactJson(
                runtimePrefix,
                "feeHook",
                "src/FeeHook.sol",
                "FeeHook",
                _creation("feeHook"),
                hookArgs,
                c.feeHook,
                "CREATE2",
                result.hookSalt,
                0,
                "{}"
            ),
            ',"liquidityLock":',
            _artifactJson(
                runtimePrefix,
                "liquidityLock",
                "src/LiquidityLock.sol",
                "LiquidityLock",
                _creation("liquidityLock"),
                abi.encode(config.infrastructure.positionManager, c.liquiditySeedEscrow),
                c.liquidityLock,
                "CREATE_FROM_SEED",
                bytes32(0),
                1,
                "{}"
            )
        );
    }

    function _artifactJson(
        string memory runtimePrefix,
        string memory artifactKey,
        string memory sourcePath,
        string memory contractName,
        bytes memory creationCode,
        bytes memory constructorArgs,
        address deployed,
        string memory deploymentKind,
        bytes32 salt,
        uint256 nonce,
        string memory linksJson
    ) internal view returns (string memory) {
        return string.concat(
            '{"sourcePath":"',
            sourcePath,
            '","contractName":"',
            contractName,
            '","constructorArgs":"',
            vm.toString(constructorArgs),
            '","creationCodeKeccak256":"',
            vm.toString(keccak256(creationCode)),
            '","initCodeHash":"',
            vm.toString(keccak256(abi.encodePacked(creationCode, constructorArgs))),
            '","runtimeCodehash":"',
            vm.toString(deployed.codehash),
            '","runtimeFile":"',
            string.concat(runtimePrefix, ".", artifactKey, ".runtime"),
            '","runtimeFileSha256":"',
            vm.toString(sha256(deployed.code)),
            '","links":',
            linksJson,
            ',"deployment":{"kind":"',
            deploymentKind,
            '","salt":"',
            vm.toString(salt),
            '","nonce":',
            vm.toString(nonce),
            "}}"
        );
    }

    function _linkedGenesisCreation(Libraries memory libraries_) internal view returns (bytes memory creation) {
        creation = DeploymentBytecode.replaceLinkedAddress(
            _creation("genesisEscrow"),
            _linkSentinel("src/libraries/GenesisSystemValidation.sol:GenesisSystemValidation"),
            libraries_.genesisSystemValidation,
            0
        );
        creation = DeploymentBytecode.replaceLinkedAddress(
            creation,
            _linkSentinel("src/libraries/GenesisVerification.sol:GenesisVerification"),
            libraries_.genesisVerification,
            0
        );
    }

    function _linkedSeedCreation(Libraries memory libraries_) internal view returns (bytes memory creation) {
        creation = DeploymentBytecode.replaceLinkedAddress(
            _creation("liquiditySeedEscrow"),
            _linkSentinel("src/libraries/LiquiditySeedValidation.sol:LiquiditySeedValidation"),
            libraries_.liquiditySeedValidation,
            0
        );
    }

    function _strip0x(string memory value) internal pure returns (string memory stripped) {
        bytes memory input = bytes(value);
        if (input.length < 2) return value;
        bytes memory output = new bytes(input.length - 2);
        for (uint256 i; i < output.length; ++i) {
            output[i] = input[i + 2];
        }
        stripped = string(output);
    }

    function _creation(string memory key) internal view returns (bytes memory creationCode) {
        string memory manifestPath =
            vm.envOr("TASK10_BYTECODE_MANIFEST", string("../deployments/bytecode/task10-standard.json"));
        string memory raw = vm.readFile(manifestPath);
        if (
            keccak256(bytes(vm.parseJsonString(raw, ".manifestType")))
                    != keccak256("metf.phase0.standard-creation-bytecode")
                || vm.parseJsonUint(raw, ".schemaVersion") != 1 || vm.parseJsonBool(raw, ".compilerSettings.viaIR")
                || keccak256(bytes(vm.parseJsonString(raw, ".compilerSettings.evmVersion"))) != keccak256("cancun")
                || vm.parseJsonUint(raw, ".compilerSettings.optimizer.runs") != 200
                || !vm.parseJsonBool(raw, ".compilerSettings.optimizer.enabled")
        ) revert InvalidConfig();
        creationCode = vm.parseJsonBytes(raw, string.concat(".contracts.", key, ".creationCode"));
        if (creationCode.length == 0) revert InvalidConfig();
    }

    function _linkSentinel(string memory fullyQualifiedLibrary) internal pure returns (address) {
        return address(uint160(uint256(keccak256(bytes(fullyQualifiedLibrary)))));
    }
}

// Local-only dependencies used by dryRun(46630). They are never selected for 4663.
contract DryCode {}

contract DryToken is ERC20 {
    constructor(string memory name_, string memory symbol_) ERC20(name_, symbol_) {
        _mint(msg.sender, 1_000_000_000 ether);
    }
}

contract DryV2Router {
    address public immutable factory;
    address public immutable WETH;

    constructor(address factory_, address weth_) {
        factory = factory_;
        WETH = weth_;
    }
}

contract DryV3Router {
    address public immutable factory;
    address public immutable WETH9;

    constructor(address factory_, address weth_) {
        factory = factory_;
        WETH9 = weth_;
    }
}

contract DryV2Factory {
    mapping(address => mapping(address => address)) public getPair;

    function setPair(address a, address b, address pool) external {
        getPair[a][b] = pool;
        getPair[b][a] = pool;
    }
}

contract DryV3Factory {
    mapping(bytes32 => address) private _pool;

    function setPool(address a, address b, uint24 fee, address pool) external {
        _pool[keccak256(abi.encode(a, b, fee))] = pool;
        _pool[keccak256(abi.encode(b, a, fee))] = pool;
    }

    function getPool(address a, address b, uint24 fee) external view returns (address) {
        return _pool[keccak256(abi.encode(a, b, fee))];
    }

    function feeAmountTickSpacing(uint24 fee) external pure returns (int24) {
        return fee == 0 ? int24(0) : int24(60);
    }
}

contract DryPool {
    address public immutable factory;
    address public immutable token0;
    address public immutable token1;
    uint24 public immutable fee;

    constructor(address factory_, address token0_, address token1_, uint24 fee_) {
        factory = factory_;
        token0 = token0_;
        token1 = token1_;
        fee = fee_;
    }
}

contract DryPositionManager {
    address public immutable poolManager;
    address public immutable permit2;

    constructor(address poolManager_, address permit2_) {
        poolManager = poolManager_;
        permit2 = permit2_;
    }
}
