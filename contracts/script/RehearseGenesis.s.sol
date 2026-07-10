// SPDX-License-Identifier: MIT
pragma solidity 0.8.26;

import {IERC20} from "@openzeppelin/contracts/token/ERC20/IERC20.sol";
import {Math} from "@openzeppelin/contracts/utils/math/Math.sol";
import {PoolId} from "@uniswap/v4-core/src/types/PoolId.sol";
import {PoolIdLibrary} from "@uniswap/v4-core/src/types/PoolId.sol";
import {PoolKey} from "@uniswap/v4-core/src/types/PoolKey.sol";

import {DeploySystem, DryCode} from "./DeploySystem.s.sol";
import {SystemDeploymentFactory, DeploymentAddress} from "../src/deployment/SystemDeploymentFactory.sol";
import {BasketVault} from "../src/BasketVault.sol";
import {CapacityReceipt} from "../src/libraries/CapacityReceipt.sol";
import {FeeCollector} from "../src/FeeCollector.sol";
import {FeeHook} from "../src/FeeHook.sol";
import {GenesisEscrow} from "../src/GenesisEscrow.sol";
import {LiquidityLock} from "../src/LiquidityLock.sol";
import {LiquiditySeedEscrow} from "../src/LiquiditySeedEscrow.sol";
import {METF} from "../src/METF.sol";
import {RouteTypes} from "../src/libraries/RouteTypes.sol";
import {GenesisV2PoolMock, GenesisV3PoolMock} from "../test/mocks/GenesisSystemMocks.sol";
import {MockSeedPermit2, MockSeedPoolManager, MockV4PositionManager} from "../test/mocks/MockV4PositionManager.sol";
import {
    ZapExecutionToken,
    ZapExecutionV2Router,
    ZapExecutionV3Router,
    ZapExecutionWETH
} from "../test/mocks/ZapExecutionMocks.sol";
import {ZapMockV2Factory, ZapMockV3Factory} from "../test/mocks/ZapRouteMocks.sol";

/// @notice Full local Phase-0 lifecycle rehearsal. This script never opens a
///         broadcast context and all external infrastructure is deliberately
///         controlled, testnet-only code from the existing integration suite.
contract RehearseGenesis is DeploySystem {
    using PoolIdLibrary for PoolKey;

    uint256 private constant CONTROLLER_KEY = 0xC011EC7;
    uint256 private constant CAPACITY_SIGNER_KEY = 0xA11CE;
    uint256 private constant GUARDIAN_KEY = 0x600D;
    uint256 private constant FEE_RECIPIENT_KEY = 0xFEE;
    uint256 private constant OPENER_KEY = 0x0A11;
    uint256 private constant KEEPER_KEY = 0xB0B0;
    uint256 private constant FOUNDER_KEY = 0xF012;
    uint256 private constant PARTICIPANT_A_KEY = 0xA11C;
    uint256 private constant PARTICIPANT_B_KEY = 0xB0B;
    uint256 private constant ZAP_USER_KEY = 0xCA401;

    uint256 private constant TESTNET_CHAIN_ID = 46_630;
    uint256 private constant MIN_EXECUTABLE_TRANCHE = 0.01 ether;
    uint256 private constant MAX_RAISE = 10 ether;
    uint256 private constant SEED_BASKET_ETH = 1 ether;
    uint256 private constant LP_NATIVE_BUDGET = 1 ether;
    uint256 private constant REHEARSAL_CAP = 1 ether;
    uint256 private constant PARTICIPANT_DEPOSIT = 0.5 ether;
    uint256 private constant WITHDRAWAL_AND_TOP_UP = 0.1 ether;
    uint256 private constant ZAP_BUY_GROSS = 0.1 ether;
    uint256 private constant GENESIS_TOTAL_SUPPLY = 1_000_000_000e18;
    uint256 private constant LOCKED_BOOTSTRAP_BASE_UNITS = 1_000_000;

    bytes32 private constant PINNED_MANIFEST_SHA256 =
        0x698fb916f39a03f5b7fe4d0e98dd18b7e5e22e490ca9fd853ae3256a6fc0df16;
    string private constant PINNED_COMPILER_IDENTITY = "0.8.26+commit.8a97fa7a";
    string private constant PINNED_COMPILER_INPUT_SHA256 =
        "9eb3c7345715060de75986f2d670edb206d6989efa6f181636b6fe39e08513a7";
    string private constant PINNED_COMPILER_OUTPUT_SHA256 =
        "ce2d34cec42994add0c472ea5af3b97a81cb660010d09e1edfb9c26dac46faa5";
    string private constant PINNED_PROJECT_SOURCES_SHA256 =
        "f3d8873654286ac140b989254bfeda720cf58e1c77f0a1955c38016aebafc2f0";
    string private constant PINNED_INPUT_SOURCES_SHA256 =
        "59196a22a021f615d7b44cf4815185e9d7b87623092b9520e2e9224d005c2463";
    string private constant PINNED_DEPENDENCY_SOURCES_SHA256 =
        "9ab5e8b0e1a12bf309609a4df975c4fb2474a7af47ecb1dc104bb75324da78ef";
    string private constant PINNED_DEPENDENCIES_LOCK_SHA256 =
        "4df1209cdbd1a20a28a9d2d156ee89ecd205ac669c10504576df813a3257039d";
    string private constant PINNED_FOUNDRY_TOML_SHA256 =
        "3808dc18be9b2a9e5db0931fb2ae46767519ff6b01db4bd14c948c34194665a8";

    struct BytecodeIdentity {
        bytes32 manifestSha256;
        string compilerIdentity;
        string compilerInputSha256;
        string compilerOutputSha256;
        string projectSourcesSha256;
        string inputSourcesSha256;
        string dependencySourcesSha256;
        string dependenciesLockSha256;
        string foundryTomlSha256;
    }

    struct LifecycleResult {
        uint256 tokenId;
        uint256 claimedMetf;
        uint256 zapBuyShares;
        uint256 zapSellEth;
        uint256[5] inKindPaid;
        uint256 uniqueDepositorCount;
        uint256 depositTransactions;
        uint256 withdrawalTransactions;
        uint256 v2RouteCount;
        uint256 v3RouteCount;
        uint256 v2StartTimestamp;
        uint256 v2EndTimestamp;
        uint256 observedEnd;
        uint256 genesisSupply;
        uint256 seedMint;
        uint256 finalLaunchSupply;
        uint256 lockedBootstrapBaseUnits;
        uint256 lockedMetfAtLaunch;
        uint256 lpMetfAtLaunch;
        uint256 genesisEscrowMetfAtLaunch;
        uint256 poolManagerMetfAtLaunch;
        uint256 seedEscrowMetfAtLaunch;
        uint256 liquidFounderMetfAtLaunch;
        uint256 directRedeemShares;
        uint256 supplyAfterParticipantPaths;
        uint256 participantAStartEth;
        uint256 participantAWithdrawalReceived;
        uint256 participantAEthAfterDepositCycle;
        uint256 genesisTrackedEthAfterDeposits;
        uint256 genesisActualEthAfterDeposits;
        uint256 genesisTrackedEthFinal;
        uint256 genesisActualEthFinal;
        uint256 zapEthFinal;
        uint256 zapWethFinal;
        uint256 seedTrackedEthFinal;
        uint256 seedActualEthFinal;
        uint256 genesisFee;
        uint256 zapBuyFee;
        uint256 zapSellFee;
        uint256 expectedTotalFees;
        uint256 collectorCounter;
        uint256 collectorRecordedUnflushed;
        uint256 collectorBalance;
        uint256 liquidity;
        uint256 lpNative;
        uint256[5] vaultAccounted;
        uint256[5] vaultActual;
        uint256[5] vaultDeferred;
        uint256[5] zapTokenResiduals;
        uint256[5] genesisTokenResiduals;
        uint256[5] seedTokenResiduals;
        bool setupErased;
        bool nftPermanentlyLocked;
        bool feeCountedOnce;
        bool vaultAccountingExact;
    }

    error RehearsalInvariant(bytes32 invariantName);

    /// @dev Local-only entrypoint. There is intentionally no broadcast function.
    function dryRunAndWrite(string calldata receiptPath) external {
        vm.chainId(TESTNET_CHAIN_ID);
        vm.warp(1_800_000_000);
        vm.roll(1_000_000);

        BytecodeIdentity memory identity = _pinAndVerifyBytecodeManifest();
        DeploymentConfig memory config = _controlledTestnetConfig();
        Result memory deployed = _deployExactProductionGraph(config);
        LifecycleResult memory lifecycle = _runLifecycle(config, deployed);

        _requireInvariant(lifecycle.setupErased, "setup-erased");
        _requireInvariant(lifecycle.nftPermanentlyLocked, "nft-locked");
        _requireInvariant(lifecycle.feeCountedOnce, "fee-once");
        _requireInvariant(lifecycle.vaultAccountingExact, "vault-accounting");
        _requireInvariant(deployed.graphHash != bytes32(0), "graph-hash");
        _requireInvariant(_verifiedProductionContractCount(deployed) == 8, "eight-contracts");

        vm.writeJson(_receiptJson(identity, deployed, lifecycle), receiptPath);
    }

    function _pinAndVerifyBytecodeManifest() internal returns (BytecodeIdentity memory identity) {
        string memory canonicalPath = string.concat(vm.projectRoot(), "/../deployments/bytecode/task10-standard.json");
        vm.setEnv("TASK10_BYTECODE_MANIFEST", canonicalPath);
        string memory raw = vm.readFile(canonicalPath);

        identity.manifestSha256 = sha256(bytes(raw));
        identity.compilerIdentity = vm.parseJsonString(raw, ".compilerIdentity");
        identity.compilerInputSha256 = vm.parseJsonString(raw, ".compilerInputSha256");
        identity.compilerOutputSha256 = vm.parseJsonString(raw, ".compilerOutputSha256");
        identity.projectSourcesSha256 = vm.parseJsonString(raw, ".sourceBinding.projectSourcesSha256");
        identity.inputSourcesSha256 = vm.parseJsonString(raw, ".sourceBinding.inputSourcesSha256");
        identity.dependencySourcesSha256 = vm.parseJsonString(raw, ".sourceBinding.dependencySourcesSha256");
        identity.dependenciesLockSha256 = vm.parseJsonString(raw, ".sourceBinding.dependenciesLockSha256");
        identity.foundryTomlSha256 = vm.parseJsonString(raw, ".sourceBinding.foundryTomlSha256");

        _requireInvariant(identity.manifestSha256 == PINNED_MANIFEST_SHA256, "manifest-sha");
        _requireString(identity.compilerIdentity, PINNED_COMPILER_IDENTITY, "compiler-identity");
        _requireString(identity.compilerInputSha256, PINNED_COMPILER_INPUT_SHA256, "compiler-input");
        _requireString(identity.compilerOutputSha256, PINNED_COMPILER_OUTPUT_SHA256, "compiler-output");
        _requireString(identity.projectSourcesSha256, PINNED_PROJECT_SOURCES_SHA256, "project-sources");
        _requireString(identity.inputSourcesSha256, PINNED_INPUT_SOURCES_SHA256, "input-sources");
        _requireString(identity.dependencySourcesSha256, PINNED_DEPENDENCY_SOURCES_SHA256, "dependency-sources");
        _requireString(identity.dependenciesLockSha256, PINNED_DEPENDENCIES_LOCK_SHA256, "dependency-lock");
        _requireString(identity.foundryTomlSha256, PINNED_FOUNDRY_TOML_SHA256, "foundry-toml");
    }

    function _controlledTestnetConfig() internal returns (DeploymentConfig memory config) {
        ZapExecutionWETH weth = new ZapExecutionWETH();
        ZapMockV2Factory v2Factory = new ZapMockV2Factory();
        ZapMockV3Factory v3Factory = new ZapMockV3Factory();
        ZapExecutionV2Router v2Router = new ZapExecutionV2Router(address(v2Factory), address(weth));
        ZapExecutionV3Router v3Router = new ZapExecutionV3Router(address(v3Factory), address(weth));
        MockSeedPoolManager poolManager = new MockSeedPoolManager();
        MockSeedPermit2 permit2 = new MockSeedPermit2();
        MockV4PositionManager positionManager = new MockV4PositionManager(poolManager, permit2);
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
        config.candidate.manifestSha256 = sha256("metf.phase0.controlled-testnet-only-lifecycle");
        config.candidate.snapshotBlock = block.number;
        config.candidate.snapshotBlockHash = keccak256(abi.encode(block.chainid, block.number, "task18-local"));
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
            ZapExecutionToken token = new ZapExecutionToken(
                string.concat("Controlled Basket ", vm.toString(i)), string.concat("CB", vm.toString(i))
            );
            config.basket[i] = address(token);
            if (i < 2) {
                GenesisV2PoolMock pool = new GenesisV2PoolMock(address(weth), address(token), address(v2Factory));
                v2Factory.setPair(address(token), address(weth), address(pool));
                config.routes[i] = RouteTypes.Route(RouteTypes.Venue.V2, address(pool), 0, address(pool).codehash);
            } else {
                GenesisV3PoolMock pool = new GenesisV3PoolMock(address(weth), address(token), address(v3Factory));
                v3Factory.setPool(address(token), address(weth), 3_000, address(pool));
                config.routes[i] = RouteTypes.Route(RouteTypes.Venue.V3, address(pool), 3_000, address(pool).codehash);
            }
            config.candidate.tokenCodehashes[i] = address(token).codehash;
            config.candidate.tokenDecimals[i] = token.decimals();
            config.candidate.tokenTotalSupplies[i] = token.totalSupply();
        }

        config.roles = Roles({
            guardian: vm.addr(GUARDIAN_KEY),
            feeRecipient: vm.addr(FEE_RECIPIENT_KEY),
            opener: vm.addr(OPENER_KEY),
            keeper: vm.addr(KEEPER_KEY),
            capacitySigner: vm.addr(CAPACITY_SIGNER_KEY),
            founder: vm.addr(FOUNDER_KEY)
        });
        config.policy = GenesisPolicy({
            minExecutableTranche: MIN_EXECUTABLE_TRANCHE,
            maxRaise: MAX_RAISE,
            basketEth: SEED_BASKET_ETH,
            lpNativeBudget: LP_NATIVE_BUDGET
        });
    }

    function _deployExactProductionGraph(DeploymentConfig memory config) internal returns (Result memory result) {
        address controller = vm.addr(CONTROLLER_KEY);
        uint64 controllerNonce = 0;
        vm.setNonce(controller, controllerNonce);
        vm.startPrank(controller);

        bytes memory initCode = abi.encodePacked(_creation("deploymentFactory"), abi.encode(controller));
        address deployedFactory;
        assembly ("memory-safe") {
            deployedFactory := create(0, add(initCode, 0x20), mload(initCode))
        }
        _requireInvariant(deployedFactory != address(0), "factory-deploy");
        _requireInvariant(
            deployedFactory == DeploymentAddress.computeCreate(controller, controllerNonce), "factory-address"
        );
        result = deployAndFinalize(SystemDeploymentFactory(deployedFactory), config, controller, controllerNonce);
        vm.stopPrank();
    }

    function _runLifecycle(DeploymentConfig memory config, Result memory deployed)
        internal
        returns (LifecycleResult memory lifecycle)
    {
        GenesisEscrow genesis = GenesisEscrow(payable(deployed.contracts_.genesisEscrow));
        LiquiditySeedEscrow seed = LiquiditySeedEscrow(payable(deployed.contracts_.liquiditySeedEscrow));
        BasketVault vault = BasketVault(deployed.contracts_.basketVault);
        METF metf = METF(deployed.contracts_.metf);
        FeeCollector collector = FeeCollector(payable(deployed.contracts_.feeCollector));

        for (uint256 i; i < 5; ++i) {
            if (config.routes[i].venue == RouteTypes.Venue.V2) ++lifecycle.v2RouteCount;
            if (config.routes[i].venue == RouteTypes.Venue.V3) ++lifecycle.v3RouteCount;
        }
        _requireInvariant(lifecycle.v2RouteCount == 2 && lifecycle.v3RouteCount == 3, "mixed-routes");
        lifecycle.setupErased = _setupIsErased(deployed);
        _fundFounder(config, seed);
        _openDepositWithdrawAndTopUp(config, genesis, deployed, lifecycle);
        _checkpointAndCommit(genesis, deployed, lifecycle);
        _executeExactlyTenTranches(config, genesis, deployed);
        _snapshotBootstrapSupply(deployed, lifecycle);

        lifecycle.tokenId = seed.seedAndLockAndFinalize();
        lifecycle.nftPermanentlyLocked = _liquidityIsCanonicalAndLocked(config, deployed, lifecycle.tokenId);
        _requireInvariant(uint256(genesis.state()) == uint256(GenesisEscrow.State.Finalized), "finalized");
        _snapshotLaunchSupply(config, deployed, lifecycle);

        uint256 genesisFee = collector.totalProjectFeesReceived();
        _requireInvariant(genesisFee == genesis.reservedFee(), "genesis-fee");
        lifecycle.genesisFee = genesisFee;
        _exerciseParticipantPaths(config, deployed, lifecycle);
        _snapshotFinalAccounting(config, deployed, lifecycle);

        _requireInvariant(vault.bootstrapped(), "vault-bootstrap");
        _requireInvariant(metf.totalSupply() > 0, "metf-supply");
        _requireInvariant(genesis.trancheNonce() == 10, "ten-tranches");
    }

    function _fundFounder(DeploymentConfig memory config, LiquiditySeedEscrow seed) internal {
        uint256 required = seed.requiredFounderNotional();
        _requireInvariant(required == SEED_BASKET_ETH + LP_NATIVE_BUDGET, "founder-notional");
        vm.deal(config.roles.founder, required);
        vm.prank(config.roles.founder);
        seed.fund{value: required}();
        _requireInvariant(seed.prefundedETH() == required, "founder-prefund");
    }

    function _openDepositWithdrawAndTopUp(
        DeploymentConfig memory config,
        GenesisEscrow genesis,
        Result memory deployed,
        LifecycleResult memory lifecycle
    ) internal {
        CapacityReceipt.CapacityReceiptData memory opening = _capacityReceipt(genesis, deployed, 1);
        vm.prank(config.roles.opener);
        genesis.open(opening, _sign(opening));
        _requireInvariant(uint256(genesis.state()) == uint256(GenesisEscrow.State.Open), "genesis-open");

        address participantA = vm.addr(PARTICIPANT_A_KEY);
        address participantB = vm.addr(PARTICIPANT_B_KEY);
        vm.deal(participantA, 2 ether);
        vm.deal(participantB, 2 ether);
        lifecycle.participantAStartEth = participantA.balance;
        lifecycle.uniqueDepositorCount = 2;

        vm.prank(participantA);
        genesis.deposit{value: PARTICIPANT_DEPOSIT}();
        vm.prank(participantB);
        genesis.deposit{value: PARTICIPANT_DEPOSIT}();
        lifecycle.depositTransactions = 2;

        uint256 participantBeforeWithdrawal = participantA.balance;
        vm.prank(participantA);
        genesis.withdraw(WITHDRAWAL_AND_TOP_UP);
        lifecycle.participantAWithdrawalReceived = participantA.balance - participantBeforeWithdrawal;
        lifecycle.withdrawalTransactions = 1;
        vm.prank(participantA);
        genesis.deposit{value: WITHDRAWAL_AND_TOP_UP}();
        ++lifecycle.depositTransactions;
        lifecycle.participantAEthAfterDepositCycle = participantA.balance;
        lifecycle.genesisTrackedEthAfterDeposits = genesis.trackedEthBalance();
        lifecycle.genesisActualEthAfterDeposits = address(genesis).balance;

        _requireInvariant(genesis.totalCommittedETH() == REHEARSAL_CAP, "net-min-raise");
        _requireInvariant(genesis.totalCommittedETH() >= genesis.minRaise(), "minimum-raise");
        _requireInvariant(genesis.userCommittedETH(participantA) == PARTICIPANT_DEPOSIT, "participant-a");
        _requireInvariant(genesis.userCommittedETH(participantB) == PARTICIPANT_DEPOSIT, "participant-b");
        _requireInvariant(lifecycle.participantAStartEth == 2 ether, "participant-a-start-eth");
        _requireInvariant(lifecycle.participantAWithdrawalReceived == WITHDRAWAL_AND_TOP_UP, "withdrawal-received");
        _requireInvariant(
            lifecycle.participantAEthAfterDepositCycle == 2 ether - PARTICIPANT_DEPOSIT, "participant-a-final-eth"
        );
        _requireInvariant(
            lifecycle.genesisTrackedEthAfterDeposits == REHEARSAL_CAP
                && lifecycle.genesisActualEthAfterDeposits == REHEARSAL_CAP,
            "deposit-eth-accounting"
        );
    }

    function _checkpointAndCommit(GenesisEscrow genesis, Result memory deployed, LifecycleResult memory lifecycle)
        internal
    {
        uint256 end = genesis.windowEnd();
        vm.warp(end - 3_600);
        genesis.checkpointV2Start();
        vm.warp(end);
        genesis.checkpointV2End();
        lifecycle.v2StartTimestamp = genesis.v2StartTimestamp();
        lifecycle.v2EndTimestamp = genesis.v2EndTimestamp();

        CapacityReceipt.CapacityReceiptData memory closing = _capacityReceipt(genesis, deployed, 2);
        genesis.commit(closing, _sign(closing));
        lifecycle.observedEnd = genesis.observedEnd();
        _requireInvariant(uint256(genesis.state()) == uint256(GenesisEscrow.State.Committed), "genesis-commit");
        _requireInvariant(genesis.basketBudget() == 0.99 ether, "basket-budget");
        _requireInvariant(genesis.reservedFee() == 0.01 ether, "reserved-fee");
        _requireInvariant(
            lifecycle.v2StartTimestamp == end - 3_600 && lifecycle.v2EndTimestamp == end
                && lifecycle.observedEnd == end,
            "v2-checkpoints"
        );
    }

    function _executeExactlyTenTranches(DeploymentConfig memory config, GenesisEscrow genesis, Result memory deployed)
        internal
    {
        uint256 budget = genesis.basketBudget();
        _requireInvariant(budget % 10 == 0, "tranche-division");
        uint256 tranche = budget / 10;
        _requireInvariant(tranche >= genesis.minExecutableTranche() && tranche % 5 == 0, "tranche-size");

        for (uint256 i; i < 10; ++i) {
            uint256[5] memory minOut = _trancheMinimums(genesis, tranche);
            bytes32 salt = keccak256(abi.encode("task18-tranche", i));
            bytes32 commitment = keccak256(
                abi.encode(
                    block.chainid,
                    deployed.contracts_.genesisEscrow,
                    deployed.routeHash,
                    genesis.trancheNonce(),
                    genesis.totalExecutedETH(),
                    tranche,
                    minOut,
                    salt
                )
            );
            vm.prank(config.roles.keeper);
            genesis.commitTranche(commitment);
            vm.roll(genesis.pendingTrancheBlock() + 50);

            uint256 earliest = genesis.lastSuccessfulTrancheAt() + 12 minutes;
            if (i == 9) earliest = Math.max(earliest, genesis.firstSuccessfulTrancheAt() + 2 hours);
            if (block.timestamp < earliest) vm.warp(earliest);
            vm.prank(config.roles.keeper);
            genesis.executeTranche(tranche, minOut, salt);
        }

        _requireInvariant(genesis.trancheNonce() == 10, "tranche-count");
        _requireInvariant(genesis.totalExecutedETH() == budget, "tranche-total");
        _requireInvariant(
            uint256(genesis.state()) == uint256(GenesisEscrow.State.LiquidityPending), "liquidity-pending"
        );
    }

    function _trancheMinimums(GenesisEscrow genesis, uint256 amount) internal view returns (uint256[5] memory minOut) {
        uint256 leg = amount / 5;
        for (uint256 i; i < 5; ++i) {
            minOut[i] = Math.mulDiv(leg, genesis.referenceRateX18(i) * 97, 1e20);
        }
    }

    function _capacityReceipt(GenesisEscrow genesis, Result memory deployed, uint256 nonce)
        internal
        view
        returns (CapacityReceipt.CapacityReceiptData memory receipt)
    {
        receipt = CapacityReceipt.CapacityReceiptData({
            chainId: block.chainid,
            genesis: address(genesis),
            routesHash: deployed.routeHash,
            seedConfigHash: deployed.seedConfigHash,
            snapshotBlock: block.number,
            snapshotTimestamp: block.timestamp,
            cap: REHEARSAL_CAP,
            founderNotional: SEED_BASKET_ETH + LP_NATIVE_BUDGET,
            expiresAt: block.timestamp + 1 hours,
            nonce: nonce
        });
    }

    function _sign(CapacityReceipt.CapacityReceiptData memory receipt) internal pure returns (bytes memory signature) {
        (uint8 v, bytes32 r, bytes32 s) = vm.sign(CAPACITY_SIGNER_KEY, CapacityReceipt.digest(receipt));
        signature = abi.encodePacked(r, s, v);
    }

    function _snapshotBootstrapSupply(Result memory deployed, LifecycleResult memory lifecycle) internal view {
        METF metf = METF(deployed.contracts_.metf);
        lifecycle.genesisSupply = metf.totalSupply();
        lifecycle.lockedBootstrapBaseUnits = metf.balanceOf(deployed.contracts_.liquidityLock);
        _requireInvariant(lifecycle.genesisSupply == GENESIS_TOTAL_SUPPLY, "genesis-supply");
        _requireInvariant(lifecycle.lockedBootstrapBaseUnits == LOCKED_BOOTSTRAP_BASE_UNITS, "bootstrap-lock-balance");
    }

    function _snapshotLaunchSupply(
        DeploymentConfig memory config,
        Result memory deployed,
        LifecycleResult memory lifecycle
    ) internal view {
        METF metf = METF(deployed.contracts_.metf);
        LiquiditySeedEscrow seed = LiquiditySeedEscrow(payable(deployed.contracts_.liquiditySeedEscrow));
        lifecycle.finalLaunchSupply = metf.totalSupply();
        _requireInvariant(lifecycle.finalLaunchSupply > lifecycle.genesisSupply, "final-launch-supply");
        lifecycle.seedMint = lifecycle.finalLaunchSupply - lifecycle.genesisSupply;
        lifecycle.lockedMetfAtLaunch = metf.balanceOf(deployed.contracts_.liquidityLock);
        lifecycle.lpMetfAtLaunch = seed.lpMetf();
        lifecycle.genesisEscrowMetfAtLaunch = metf.balanceOf(deployed.contracts_.genesisEscrow);
        lifecycle.poolManagerMetfAtLaunch = metf.balanceOf(config.infrastructure.poolManager);
        lifecycle.seedEscrowMetfAtLaunch = metf.balanceOf(deployed.contracts_.liquiditySeedEscrow);
        lifecycle.liquidFounderMetfAtLaunch = metf.balanceOf(config.roles.founder);
        lifecycle.liquidity = seed.liquidity();
        lifecycle.lpNative = seed.lpNative();

        _requireInvariant(lifecycle.seedMint > 0 && lifecycle.lpMetfAtLaunch > 0, "seed-mint");
        _requireInvariant(lifecycle.lockedMetfAtLaunch >= lifecycle.lockedBootstrapBaseUnits, "launch-lock-balance");
        _requireInvariant(lifecycle.poolManagerMetfAtLaunch == lifecycle.lpMetfAtLaunch, "pool-metf");
        _requireInvariant(
            lifecycle.seedEscrowMetfAtLaunch == 0 && lifecycle.liquidFounderMetfAtLaunch == 0, "no-liquid-founder-metf"
        );
        _requireInvariant(
            lifecycle.genesisEscrowMetfAtLaunch + lifecycle.lockedMetfAtLaunch + lifecycle.poolManagerMetfAtLaunch
                == lifecycle.finalLaunchSupply,
            "launch-supply-conservation"
        );
        _requireInvariant(
            lifecycle.seedMint
                == lifecycle.lpMetfAtLaunch + lifecycle.lockedMetfAtLaunch - lifecycle.lockedBootstrapBaseUnits,
            "seed-supply-conservation"
        );
    }

    function _exerciseParticipantPaths(
        DeploymentConfig memory config,
        Result memory deployed,
        LifecycleResult memory lifecycle
    ) internal {
        GenesisEscrow genesis = GenesisEscrow(payable(deployed.contracts_.genesisEscrow));
        METF metf = METF(deployed.contracts_.metf);
        BasketVault vault = BasketVault(deployed.contracts_.basketVault);
        FeeCollector collector = FeeCollector(payable(deployed.contracts_.feeCollector));
        address participantA = vm.addr(PARTICIPANT_A_KEY);
        address zapUser = vm.addr(ZAP_USER_KEY);

        vm.prank(participantA);
        lifecycle.claimedMetf = genesis.claimMETF(participantA);
        _requireInvariant(
            lifecycle.claimedMetf > 0 && metf.balanceOf(participantA) == lifecycle.claimedMetf, "participant-claim"
        );

        vm.deal(zapUser, 2 ether);
        vm.deal(config.infrastructure.v2Router, 100 ether);
        vm.deal(config.infrastructure.v3Router, 100 ether);
        uint256 buyFeeBefore = collector.totalProjectFeesReceived();
        uint256[5] memory splits;
        uint256[5] memory minOut;
        uint256 netBuy = ZAP_BUY_GROSS - (ZAP_BUY_GROSS / 100);
        for (uint256 i; i < 5; ++i) {
            splits[i] = netBuy / 5;
            minOut[i] = (splits[i] * 97) / 100;
        }
        vm.prank(zapUser);
        lifecycle.zapBuyShares = _zap(deployed).zapIn{value: ZAP_BUY_GROSS}(splits, minOut, 1, zapUser);
        _requireInvariant(lifecycle.zapBuyShares > 0 && metf.balanceOf(zapUser) == lifecycle.zapBuyShares, "zap-buy");
        lifecycle.zapBuyFee = collector.totalProjectFeesReceived() - buyFeeBefore;
        _requireInvariant(lifecycle.zapBuyFee == ZAP_BUY_GROSS / 100, "zap-buy-fee");

        uint256[5] memory expectedSaleLegs = vault.previewRedeem(lifecycle.zapBuyShares);
        uint256 grossSale;
        for (uint256 i; i < 5; ++i) {
            grossSale += expectedSaleLegs[i];
        }
        _requireInvariant(grossSale > 0, "zap-sell-gross");
        uint256 sellFeeBefore = collector.totalProjectFeesReceived();
        vm.prank(zapUser);
        metf.approve(deployed.contracts_.zapRouter, lifecycle.zapBuyShares);
        uint256[5] memory zeroMinimums;
        vm.prank(zapUser);
        lifecycle.zapSellEth = _zap(deployed).zapOut(lifecycle.zapBuyShares, zeroMinimums, 1, zapUser);
        lifecycle.zapSellFee = collector.totalProjectFeesReceived() - sellFeeBefore;
        _requireInvariant(lifecycle.zapSellFee == grossSale / 100, "zap-sell-fee");
        _requireInvariant(lifecycle.zapSellEth == grossSale - lifecycle.zapSellFee, "zap-sell");
        _requireInvariant(metf.balanceOf(zapUser) == 0, "zap-roundtrip-balance");

        lifecycle.directRedeemShares = lifecycle.claimedMetf / 1_000;
        _requireInvariant(lifecycle.directRedeemShares > 0, "direct-shares");
        uint256[5] memory participantBalancesBefore;
        for (uint256 i; i < 5; ++i) {
            participantBalancesBefore[i] = IERC20(config.basket[i]).balanceOf(participantA);
        }
        uint256[5] memory deferred;
        vm.prank(participantA);
        (lifecycle.inKindPaid, deferred) =
            vault.redeem(lifecycle.directRedeemShares, zeroMinimums, participantA, participantA);
        for (uint256 i; i < 5; ++i) {
            _requireInvariant(
                lifecycle.inKindPaid[i] > 0 && deferred[i] == 0
                    && IERC20(config.basket[i]).balanceOf(participantA)
                        == participantBalancesBefore[i] + lifecycle.inKindPaid[i],
                "in-kind-paid"
            );
        }
        lifecycle.supplyAfterParticipantPaths = metf.totalSupply();
        _requireInvariant(
            lifecycle.supplyAfterParticipantPaths == lifecycle.finalLaunchSupply - lifecycle.directRedeemShares,
            "participant-supply-delta"
        );
        _requireInvariant(
            metf.balanceOf(participantA) == lifecycle.claimedMetf - lifecycle.directRedeemShares,
            "participant-metf-delta"
        );

        lifecycle.expectedTotalFees = lifecycle.genesisFee + lifecycle.zapBuyFee + lifecycle.zapSellFee;
        lifecycle.collectorCounter = collector.totalProjectFeesReceived();
        lifecycle.collectorRecordedUnflushed = collector.recordedUnflushedFees();
        lifecycle.collectorBalance = address(collector).balance;
        lifecycle.feeCountedOnce = lifecycle.collectorCounter == lifecycle.expectedTotalFees
            && lifecycle.collectorRecordedUnflushed == lifecycle.expectedTotalFees
            && lifecycle.collectorBalance == lifecycle.expectedTotalFees;
    }

    function _zap(Result memory deployed) internal pure returns (ZapRouterLike zap) {
        zap = ZapRouterLike(payable(deployed.contracts_.zapRouter));
    }

    function _setupIsErased(Result memory deployed) internal view returns (bool) {
        Contracts memory contracts_ = deployed.contracts_;
        return SystemDeploymentFactory(deployed.deploymentFactory).controller() == address(0)
            && SystemDeploymentFactory(deployed.deploymentFactory).deploymentSealed()
            && BasketVault(contracts_.basketVault).setupAuthority() == address(0)
            && ZapRouterLike(payable(contracts_.zapRouter)).setupAuthority() == address(0)
            && FeeCollector(payable(contracts_.feeCollector)).setupAuthority() == address(0)
            && GenesisEscrow(payable(contracts_.genesisEscrow)).setupAuthority() == address(0)
            && LiquiditySeedEscrow(payable(contracts_.liquiditySeedEscrow)).setupAuthority() == address(0)
            && contracts_.metf.code.length != 0 && contracts_.feeHook.code.length != 0
            && contracts_.liquidityLock.code.length != 0;
    }

    function _liquidityIsCanonicalAndLocked(DeploymentConfig memory config, Result memory deployed, uint256 tokenId)
        internal
        view
        returns (bool)
    {
        MockSeedPoolManager manager = MockSeedPoolManager(payable(config.infrastructure.poolManager));
        MockV4PositionManager positionManager = MockV4PositionManager(payable(config.infrastructure.positionManager));
        LiquidityLock lock = LiquidityLock(deployed.contracts_.liquidityLock);
        PoolKey memory initializedKey = manager.initializedKey();
        PoolId canonical = FeeHook(deployed.contracts_.feeHook).canonicalPoolId();
        return tokenId > 0 && manager.initialized() && PoolId.unwrap(initializedKey.toId()) == PoolId.unwrap(canonical)
            && positionManager.getPositionLiquidity(tokenId) > 0 && positionManager.ownerOf(tokenId) == address(lock)
            && lock.lockedTokenId() == tokenId && lock.positionManager() == address(positionManager)
            && lock.seedEscrow() == deployed.contracts_.liquiditySeedEscrow;
    }

    function _snapshotFinalAccounting(
        DeploymentConfig memory config,
        Result memory deployed,
        LifecycleResult memory lifecycle
    ) internal view {
        BasketVault vault = BasketVault(deployed.contracts_.basketVault);
        GenesisEscrow genesis = GenesisEscrow(payable(deployed.contracts_.genesisEscrow));
        LiquiditySeedEscrow seed = LiquiditySeedEscrow(payable(deployed.contracts_.liquiditySeedEscrow));
        lifecycle.vaultAccountingExact = true;
        for (uint256 i; i < 5; ++i) {
            address token = config.basket[i];
            lifecycle.vaultAccounted[i] = vault.accountedBalance(token);
            lifecycle.vaultActual[i] = IERC20(token).balanceOf(address(vault));
            lifecycle.vaultDeferred[i] = vault.totalDeferredUnits(token);
            lifecycle.zapTokenResiduals[i] = IERC20(token).balanceOf(deployed.contracts_.zapRouter);
            lifecycle.genesisTokenResiduals[i] = IERC20(token).balanceOf(deployed.contracts_.genesisEscrow);
            lifecycle.seedTokenResiduals[i] = IERC20(token).balanceOf(deployed.contracts_.liquiditySeedEscrow);
            lifecycle.vaultAccountingExact = lifecycle.vaultAccountingExact
                && lifecycle.vaultAccounted[i] == lifecycle.vaultActual[i] && lifecycle.vaultDeferred[i] == 0
                && lifecycle.zapTokenResiduals[i] == 0 && lifecycle.genesisTokenResiduals[i] == 0
                && lifecycle.seedTokenResiduals[i] == 0;
        }
        lifecycle.genesisTrackedEthFinal = genesis.trackedEthBalance();
        lifecycle.genesisActualEthFinal = address(genesis).balance;
        lifecycle.zapEthFinal = deployed.contracts_.zapRouter.balance;
        lifecycle.zapWethFinal = IERC20(config.infrastructure.weth).balanceOf(deployed.contracts_.zapRouter);
        lifecycle.seedTrackedEthFinal = seed.prefundedETH();
        lifecycle.seedActualEthFinal = address(seed).balance;
        lifecycle.vaultAccountingExact = lifecycle.vaultAccountingExact && lifecycle.genesisTrackedEthFinal == 0
            && lifecycle.genesisActualEthFinal == 0 && lifecycle.zapEthFinal == 0 && lifecycle.zapWethFinal == 0
            && lifecycle.seedTrackedEthFinal == lifecycle.seedActualEthFinal;
    }

    function _receiptJson(BytecodeIdentity memory identity, Result memory deployed, LifecycleResult memory lifecycle)
        internal
        view
        returns (string memory)
    {
        return string.concat(
            '{"receiptType":"metf.phase0.local-lifecycle-rehearsal",',
            '"schemaVersion":2,"chainId":46630,"status":"PASS","broadcast":false,',
            '"infrastructureLabel":"controlled-testnet-only","source":',
            _sourceJson(identity),
            ',"deployment":',
            _deploymentJson(deployed, lifecycle),
            ',"routes":',
            _routesJson(lifecycle),
            ',"lifecycle":',
            _lifecycleJson(lifecycle),
            ',"liquidity":',
            _liquidityJson(lifecycle),
            ',"supply":',
            _supplyJson(lifecycle),
            ',"participant":',
            _participantJson(lifecycle),
            ',"fees":',
            _feesJson(lifecycle),
            ',"accounting":',
            _accountingJson(lifecycle),
            ',"invariants":{"feeCountedOnce":',
            _boolJson(lifecycle.feeCountedOnce),
            ',"vaultAccountingExact":',
            _boolJson(lifecycle.vaultAccountingExact),
            "}}"
        );
    }

    function _sourceJson(BytecodeIdentity memory identity) internal pure returns (string memory) {
        return string.concat(
            '{"bytecodeManifestSha256":"',
            _strip0x(vm.toString(identity.manifestSha256)),
            '","compilerIdentity":"',
            identity.compilerIdentity,
            '","compilerInputSha256":"',
            identity.compilerInputSha256,
            '","compilerOutputSha256":"',
            identity.compilerOutputSha256,
            '","projectSourcesSha256":"',
            identity.projectSourcesSha256,
            '","inputSourcesSha256":"',
            identity.inputSourcesSha256,
            '","dependencySourcesSha256":"',
            identity.dependencySourcesSha256,
            '","dependenciesLockSha256":"',
            identity.dependenciesLockSha256,
            '","foundryTomlSha256":"',
            identity.foundryTomlSha256,
            '"}'
        );
    }

    function _deploymentJson(Result memory deployed, LifecycleResult memory lifecycle)
        internal
        view
        returns (string memory)
    {
        string memory librariesJson = string.concat(
            '{"genesisSystemValidation":',
            _nodeJson(deployed.libraries.genesisSystemValidation),
            ',"genesisVerification":',
            _nodeJson(deployed.libraries.genesisVerification),
            ',"liquiditySeedValidation":',
            _nodeJson(deployed.libraries.liquiditySeedValidation),
            "}"
        );
        Contracts memory c = deployed.contracts_;
        string memory contractsJson = string.concat(
            '{"metf":',
            _nodeJson(c.metf),
            ',"basketVault":',
            _nodeJson(c.basketVault),
            ',"zapRouter":',
            _nodeJson(c.zapRouter),
            ',"feeCollector":',
            _nodeJson(c.feeCollector),
            ',"feeHook":',
            _nodeJson(c.feeHook),
            ',"genesisEscrow":',
            _nodeJson(c.genesisEscrow),
            ',"liquiditySeedEscrow":',
            _nodeJson(c.liquiditySeedEscrow),
            ',"liquidityLock":',
            _nodeJson(c.liquidityLock),
            "}"
        );
        return string.concat(
            '{"graphHash":"',
            vm.toString(deployed.graphHash),
            '","contractCount":',
            vm.toString(_verifiedProductionContractCount(deployed)),
            ',"libraryCount":3,"setupErased":',
            _boolJson(lifecycle.setupErased),
            ',"deploymentFactory":',
            _nodeJson(deployed.deploymentFactory),
            ',"libraries":',
            librariesJson,
            ',"contracts":',
            contractsJson,
            "}"
        );
    }

    function _routesJson(LifecycleResult memory lifecycle) internal pure returns (string memory) {
        return string.concat(
            '{"v2Count":',
            vm.toString(lifecycle.v2RouteCount),
            ',"v3Count":',
            vm.toString(lifecycle.v3RouteCount),
            ',"v2StartTimestamp":',
            vm.toString(lifecycle.v2StartTimestamp),
            ',"v2EndTimestamp":',
            vm.toString(lifecycle.v2EndTimestamp),
            ',"observedEnd":',
            vm.toString(lifecycle.observedEnd),
            "}"
        );
    }

    function _lifecycleJson(LifecycleResult memory lifecycle) internal pure returns (string memory) {
        return string.concat(
            '{"finalState":"Finalized","trancheCount":10,"uniqueDepositorCount":',
            vm.toString(lifecycle.uniqueDepositorCount),
            ',"depositTransactionCount":',
            vm.toString(lifecycle.depositTransactions),
            ',"withdrawalTransactionCount":',
            vm.toString(lifecycle.withdrawalTransactions),
            ',"netCommitted":',
            vm.toString(REHEARSAL_CAP),
            "}"
        );
    }

    function _liquidityJson(LifecycleResult memory lifecycle) internal pure returns (string memory) {
        return string.concat(
            '{"nftPermanentlyLocked":',
            _boolJson(lifecycle.nftPermanentlyLocked),
            ',"tokenId":',
            vm.toString(lifecycle.tokenId),
            ',"liquidity":',
            vm.toString(lifecycle.liquidity),
            ',"lpNative":',
            vm.toString(lifecycle.lpNative),
            "}"
        );
    }

    function _supplyJson(LifecycleResult memory lifecycle) internal pure returns (string memory) {
        string memory first = string.concat(
            '{"genesisSupply":',
            vm.toString(lifecycle.genesisSupply),
            ',"seedMint":',
            vm.toString(lifecycle.seedMint),
            ',"finalLaunchSupply":',
            vm.toString(lifecycle.finalLaunchSupply),
            ',"lockedBootstrapBaseUnits":',
            vm.toString(lifecycle.lockedBootstrapBaseUnits),
            ',"lockedMetfAtLaunch":',
            vm.toString(lifecycle.lockedMetfAtLaunch),
            ',"lpMetfAtLaunch":',
            vm.toString(lifecycle.lpMetfAtLaunch)
        );
        return string.concat(
            first,
            ',"genesisEscrowMetfAtLaunch":',
            vm.toString(lifecycle.genesisEscrowMetfAtLaunch),
            ',"poolManagerMetfAtLaunch":',
            vm.toString(lifecycle.poolManagerMetfAtLaunch),
            ',"seedEscrowMetfAtLaunch":',
            vm.toString(lifecycle.seedEscrowMetfAtLaunch),
            ',"liquidFounderMetfAtLaunch":',
            vm.toString(lifecycle.liquidFounderMetfAtLaunch),
            ',"directRedeemShares":',
            vm.toString(lifecycle.directRedeemShares),
            ',"supplyAfterParticipantPaths":',
            vm.toString(lifecycle.supplyAfterParticipantPaths),
            "}"
        );
    }

    function _participantJson(LifecycleResult memory lifecycle) internal pure returns (string memory) {
        return string.concat(
            '{"claimedMetf":',
            vm.toString(lifecycle.claimedMetf),
            ',"zapBuyShares":',
            vm.toString(lifecycle.zapBuyShares),
            ',"zapSellEth":',
            vm.toString(lifecycle.zapSellEth),
            ',"inKindPaid":',
            _uintArrayJson(lifecycle.inKindPaid),
            "}"
        );
    }

    function _feesJson(LifecycleResult memory lifecycle) internal pure returns (string memory) {
        return string.concat(
            '{"genesis":',
            vm.toString(lifecycle.genesisFee),
            ',"zapBuy":',
            vm.toString(lifecycle.zapBuyFee),
            ',"zapSell":',
            vm.toString(lifecycle.zapSellFee),
            ',"expectedTotal":',
            vm.toString(lifecycle.expectedTotalFees),
            ',"collectorCounter":',
            vm.toString(lifecycle.collectorCounter),
            ',"collectorRecordedUnflushed":',
            vm.toString(lifecycle.collectorRecordedUnflushed),
            ',"collectorBalance":',
            vm.toString(lifecycle.collectorBalance),
            "}"
        );
    }

    function _accountingJson(LifecycleResult memory lifecycle) internal pure returns (string memory) {
        string memory ethJson = string.concat(
            '{"participantAStartEth":',
            vm.toString(lifecycle.participantAStartEth),
            ',"participantAWithdrawalReceived":',
            vm.toString(lifecycle.participantAWithdrawalReceived),
            ',"participantAEthAfterDepositCycle":',
            vm.toString(lifecycle.participantAEthAfterDepositCycle),
            ',"genesisTrackedEthAfterDeposits":',
            vm.toString(lifecycle.genesisTrackedEthAfterDeposits),
            ',"genesisActualEthAfterDeposits":',
            vm.toString(lifecycle.genesisActualEthAfterDeposits),
            ',"genesisTrackedEthFinal":',
            vm.toString(lifecycle.genesisTrackedEthFinal),
            ',"genesisActualEthFinal":',
            vm.toString(lifecycle.genesisActualEthFinal),
            ',"zapEthFinal":',
            vm.toString(lifecycle.zapEthFinal),
            ',"zapWethFinal":',
            vm.toString(lifecycle.zapWethFinal),
            ',"seedTrackedEthFinal":',
            vm.toString(lifecycle.seedTrackedEthFinal),
            ',"seedActualEthFinal":',
            vm.toString(lifecycle.seedActualEthFinal)
        );
        return string.concat(
            ethJson,
            ',"vaultAccounted":',
            _uintArrayJson(lifecycle.vaultAccounted),
            ',"vaultActual":',
            _uintArrayJson(lifecycle.vaultActual),
            ',"vaultDeferred":',
            _uintArrayJson(lifecycle.vaultDeferred),
            ',"zapTokenResiduals":',
            _uintArrayJson(lifecycle.zapTokenResiduals),
            ',"genesisTokenResiduals":',
            _uintArrayJson(lifecycle.genesisTokenResiduals),
            ',"seedTokenResiduals":',
            _uintArrayJson(lifecycle.seedTokenResiduals),
            "}"
        );
    }

    function _nodeJson(address node) internal view returns (string memory) {
        return
            string.concat('{"address":"', vm.toString(node), '","runtimeCodehash":"', vm.toString(node.codehash), '"}');
    }

    function _verifiedProductionContractCount(Result memory deployed) internal view returns (uint256 count) {
        Contracts memory c = deployed.contracts_;
        address[8] memory nodes = [
            c.metf,
            c.basketVault,
            c.zapRouter,
            c.feeCollector,
            c.feeHook,
            c.genesisEscrow,
            c.liquiditySeedEscrow,
            c.liquidityLock
        ];
        for (uint256 i; i < nodes.length; ++i) {
            if (nodes[i].code.length == 0) return 0;
            for (uint256 j; j < i; ++j) {
                if (nodes[i] == nodes[j]) return 0;
            }
            ++count;
        }
    }

    function _uintArrayJson(uint256[5] memory values) internal pure returns (string memory json) {
        json = "[";
        for (uint256 i; i < 5; ++i) {
            json = string.concat(json, i == 0 ? "" : ",", vm.toString(values[i]));
        }
        json = string.concat(json, "]");
    }

    function _requireInvariant(bool condition, bytes32 invariantName) internal pure {
        if (!condition) revert RehearsalInvariant(invariantName);
    }

    function _requireString(string memory actual, string memory expected, bytes32 invariantName) internal pure {
        _requireInvariant(keccak256(bytes(actual)) == keccak256(bytes(expected)), invariantName);
    }

    function _boolJson(bool value) internal pure returns (string memory) {
        return value ? "true" : "false";
    }
}

interface ZapRouterLike {
    function setupAuthority() external view returns (address);
    function zapIn(uint256[5] calldata ethSplits, uint256[5] calldata minTokenOut, uint256 minShares, address receiver)
        external
        payable
        returns (uint256 shares);
    function zapOut(uint256 shares, uint256[5] calldata minEthPerLeg, uint256 minTotalEth, address receiver)
        external
        returns (uint256 ethOut);
}
