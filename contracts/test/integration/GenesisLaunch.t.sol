// SPDX-License-Identifier: MIT
pragma solidity 0.8.26;

import {GenesisTestBase, IGenesisEscrow} from "../mocks/GenesisTestBase.sol";
import {GenesisEscrow} from "../../src/GenesisEscrow.sol";
import {CapacityReceipt} from "../../src/libraries/CapacityReceipt.sol";
import {GenesisSystemValidation} from "../../src/libraries/GenesisSystemValidation.sol";
import {BasketVault} from "../../src/BasketVault.sol";
import {METF} from "../../src/METF.sol";
import {ZapRouter} from "../../src/ZapRouter.sol";
import {FeeCollector} from "../../src/FeeCollector.sol";
import {RouteTypes} from "../../src/libraries/RouteTypes.sol";
import {Test} from "forge-std/Test.sol";
import {
    GenesisZapMock,
    GenesisV3PoolMock,
    GenesisCreate2Factory,
    GenesisRealVaultFactory,
    GenesisSeedMock,
    GenesisLockMock,
    GenesisPositionManagerMock,
    GenesisHookMock
} from "../mocks/GenesisSystemMocks.sol";
import {ZapMockV2Factory, ZapMockV3Factory} from "../mocks/ZapRouteMocks.sol";
import {
    ZapExecutionToken,
    ZapExecutionWETH,
    ZapExecutionV2Router,
    ZapExecutionV3Router
} from "../mocks/ZapExecutionMocks.sol";

contract GenesisLaunchIntegrationTest is GenesisTestBase {
    function test_create2GenesisAddressIsKnownBeforeAnyCyclicGraphContractExists() public {
        GenesisCreate2Factory factory = new GenesisCreate2Factory();
        bytes32 salt = keccak256("genesis-independent");
        bytes memory initCode = abi.encodePacked(
            type(GenesisEscrow).creationCode,
            abi.encode(
                address(0x1001),
                address(0x1002),
                address(0x1003),
                address(0x1004),
                address(0x1005),
                MIN_EXECUTABLE,
                MAX_RAISE
            )
        );
        address predicted = vm.computeCreate2Address(salt, keccak256(initCode), address(factory));

        address deployed = factory.deploy(initCode, salt);

        assertEq(deployed, predicted);
        assertEq(IGenesisEscrow(deployed).maxRaise(), MAX_RAISE);
    }

    function test_authenticatedLiveFounderPrefundFailureEntersRefundButBadSignatureCannot() public {
        _configureAndOpen();
        _depositMinimum();
        vm.warp(genesis.windowEnd());
        seed.setPrefundedETH(FOUNDER_NOTIONAL - 1);
        CapacityReceipt.CapacityReceiptData memory receipt = _receipt(genesis.activeCap(), FOUNDER_NOTIONAL);

        vm.expectRevert();
        genesis.commit(receipt, hex"bad0");
        assertEq(uint256(genesis.state()), uint256(IGenesisEscrow.State.Open));
        assertFalse(genesis.usedReceiptNonce(receipt.nonce));

        genesis.commit(receipt, _sign(receipt));
        assertEq(uint256(genesis.state()), uint256(IGenesisEscrow.State.Refund));
        assertTrue(genesis.usedReceiptNonce(receipt.nonce));
    }

    function test_lastTrancheAndBootstrapAreAtomicOnVaultFailure() public {
        _configureAndOpen();
        _depositMinimum();
        _commitGenesis();
        _executeUntilFinalRemainder();
        uint256 remaining = genesis.basketBudget() - genesis.totalExecutedETH();
        uint256[5] memory minOut = _minimumOut(remaining);
        bytes32 salt = keccak256("atomic-bootstrap");
        bytes32 commitment = _trancheCommitment(remaining, minOut, salt);
        vm.prank(keeper);
        genesis.commitTranche(commitment);
        vm.roll(genesis.pendingTrancheBlock() + 50);
        vm.warp(genesis.firstSuccessfulTrancheAt() + 2 hours);
        uint256 beforeExecuted = genesis.totalExecutedETH();
        uint256 beforeTracked = genesis.trackedEthBalance();
        vault.setFailBootstrap(true);

        vm.prank(keeper);
        vm.expectRevert();
        genesis.executeTranche(remaining, minOut, salt);

        assertEq(genesis.totalExecutedETH(), beforeExecuted);
        assertEq(genesis.trackedEthBalance(), beforeTracked);
        assertEq(uint256(genesis.state()), uint256(IGenesisEscrow.State.Executing));
        assertFalse(vault.bootstrapped());
        vault.setFailBootstrap(false);
        vm.prank(keeper);
        genesis.executeTranche(remaining, minOut, salt);
        assertEq(uint256(genesis.state()), uint256(IGenesisEscrow.State.LiquidityPending));
    }

    function test_nftOwnershipAndFeeCounterFinalizeAtomicallyExactlyOnce() public {
        _configureAndOpen();
        _depositMinimum();
        _commitGenesis();
        _executeAllTranches();
        uint256 tokenId = 91;
        lock.setLockedTokenId(tokenId);
        positionManager.setOwner(tokenId, founder);

        vm.expectRevert();
        seed.callFinalize(tokenId);
        assertEq(uint256(genesis.state()), uint256(IGenesisEscrow.State.LiquidityPending));
        assertEq(collector.totalProjectFeesReceived(), 0);

        positionManager.setOwner(tokenId, address(lock));
        collector.setFailRecord(true);
        vm.expectRevert();
        seed.callFinalize(tokenId);
        assertEq(collector.totalProjectFeesReceived(), 0);
        assertEq(uint256(genesis.state()), uint256(IGenesisEscrow.State.LiquidityPending));

        collector.setFailRecord(false);
        seed.callFinalize(tokenId);
        assertEq(collector.totalProjectFeesReceived(), genesis.reservedFee());
        assertEq(uint256(genesis.state()), uint256(IGenesisEscrow.State.Finalized));
        vm.expectRevert();
        seed.callFinalize(tokenId);
    }

    function test_runtimeStaysBelowEip170WithMeaningfulMargin() public view {
        assertLt(address(genesis).code.length, 23_500);
        assertLt(address(genesis).code.length, 24_576);
    }

    function _executeUntilFinalRemainder() internal {
        uint256 budget = genesis.basketBudget();
        uint256 max = budget / 10;
        max -= max % 5;
        while (budget - genesis.totalExecutedETH() > max) {
            uint256[5] memory minOut = _minimumOut(max);
            bytes32 salt = bytes32(genesis.trancheNonce() + 1);
            bytes32 commitment = _trancheCommitment(max, minOut, salt);
            vm.prank(keeper);
            genesis.commitTranche(commitment);
            vm.roll(genesis.pendingTrancheBlock() + 50);
            uint256 earliest = genesis.lastSuccessfulTrancheAt() + 12 minutes;
            if (vm.getBlockTimestamp() < earliest) vm.warp(earliest);
            vm.prank(keeper);
            genesis.executeTranche(max, minOut, salt);
        }
    }
}

contract GenesisV2CheckpointIntegrationTest is GenesisTestBase {
    GenesisV3PoolMock internal mixedV3;

    function setUp() public override {
        super.setUp();
        genesis = _deployGenesis(setupAuthority, opener, keeper, capacitySigner, founder, MIN_EXECUTABLE, MAX_RAISE);
        _deploySystem(GenesisZapMock.Venue.V2);
        mixedV3 = new GenesisV3PoolMock(address(weth), address(assets[4]), address(0xF300));
        zap.setRoute(4, GenesisZapMock.Venue.V3, address(mixedV3));
    }

    function test_globalV2WindowsKeepLatestEligibleAndPinMixedV3ToSharedObservedEnd() public {
        _configureAndOpen();
        _depositMinimum();
        uint256 end = genesis.windowEnd();

        vm.warp(end - 3_601);
        vm.expectRevert(GenesisEscrow.InvalidTime.selector);
        genesis.checkpointV2Start();
        vm.warp(end - 3_600);
        genesis.checkpointV2Start();
        assertEq(uint256(genesis.state()), uint256(IGenesisEscrow.State.Open));
        vm.warp(end - 2_100);
        genesis.checkpointV2Start();
        assertEq(genesis.v2StartTimestamp(), end - 2_100);
        vm.warp(end - 2_099);
        vm.expectRevert(GenesisEscrow.InvalidTime.selector);
        genesis.checkpointV2Start();

        vm.warp(end - 301);
        vm.expectRevert(GenesisEscrow.InvalidTime.selector);
        genesis.checkpointV2End();
        vm.warp(end - 300);
        genesis.checkpointV2End();
        vm.warp(end);
        genesis.checkpointV2End();
        assertEq(genesis.v2EndTimestamp(), end);
        assertEq(uint256(genesis.state()), uint256(IGenesisEscrow.State.Open));

        vm.warp(end + 60);
        mixedV3.setExpectedWindow(1_860, 60);
        CapacityReceipt.CapacityReceiptData memory receipt = _receipt(genesis.activeCap(), FOUNDER_NOTIONAL);
        genesis.commit(receipt, _sign(receipt));

        assertEq(genesis.observedEnd(), end);
        for (uint256 i; i < 5; ++i) {
            assertEq(genesis.referenceRateX18(i), 1e18);
        }
        vm.expectRevert(GenesisEscrow.WrongState.selector);
        genesis.checkpointV2End();
    }

    function test_missingAnyRequiredV2ObservationObjectivelyEntersRefundWithoutTokenQueries() public {
        _configureAndOpen();
        _depositMinimum();
        vm.warp(genesis.windowEnd());

        genesis.enterRefund();

        assertEq(uint256(genesis.state()), uint256(IGenesisEscrow.State.Refund));
        for (uint256 i; i < 6; ++i) {
            assertEq(genesis.refundRemainingUnits(i), genesis.totalCommittedETH());
        }
    }
}

contract GenesisRealVaultZapIntegrationTest is Test {
    uint256 private constant SIGNER_KEY = 0xA11CE;
    bytes32 private constant SEED_HASH = keccak256("real-vault-zap-seed");
    uint256 private constant FOUNDER_NOTIONAL = 2 ether;
    address private setup = address(0x5100);
    address private opener = address(0x0A11);
    address private keeper = address(0xB0B0);
    address private founder = address(0xF012);
    address private guardian = address(0x600D);
    address private alice = address(0xA11C);
    address private bob = address(0xB0B);

    GenesisEscrow private genesis;
    BasketVault private realVault;
    METF private realMetf;
    ZapRouter private realZap;
    FeeCollector private realCollector;
    GenesisSeedMock private realSeed;
    GenesisLockMock private realLock;
    GenesisPositionManagerMock private realPositionManager;
    GenesisHookMock private realHook;
    ZapExecutionWETH private realWeth;
    ZapMockV2Factory private v2Factory;
    ZapMockV3Factory private v3Factory;
    ZapExecutionV2Router private v2Router;
    ZapExecutionV3Router private v3Router;
    address[5] private basket;
    RouteTypes.Route[5] private routes;

    function setUp() public {
        vm.chainId(46_630);
        vm.warp(1_800_000_000);
        vm.roll(1_000_000);
        vm.deal(alice, 10 ether);
        vm.deal(bob, 10 ether);
        vm.deal(founder, 20 ether);
        genesis = new GenesisEscrow(setup, opener, keeper, vm.addr(SIGNER_KEY), founder, 0.01 ether, 20 ether);

        realPositionManager = new GenesisPositionManagerMock();
        realSeed = new GenesisSeedMock(founder, address(realPositionManager));
        realSeed.setSeedConfigHash(SEED_HASH);
        realSeed.setRequiredFounderNotional(FOUNDER_NOTIONAL);
        realLock = new GenesisLockMock(address(realPositionManager), address(realSeed));
        realSeed.setLock(address(realLock));
        for (uint256 i; i < 5; ++i) {
            ZapExecutionToken token =
                new ZapExecutionToken(string.concat("Real", vm.toString(i)), string.concat("R", vm.toString(i)));
            basket[i] = address(token);
        }

        GenesisRealVaultFactory deploymentFactory = new GenesisRealVaultFactory();
        address predictedVault = vm.computeCreateAddress(address(deploymentFactory), 1);
        address predictedMetf = vm.computeCreateAddress(address(deploymentFactory), 2);
        METF metfCodeProbe = new METF("Meme ETF", "mETF", predictedVault);
        bytes32 commitment = _vaultCommitment(predictedVault, predictedMetf, address(metfCodeProbe).codehash);
        (realVault, realMetf) = deploymentFactory.deploy(basket, guardian, address(this), commitment);
        assertEq(address(realVault), predictedVault);
        assertEq(address(realMetf), predictedMetf);

        realWeth = new ZapExecutionWETH();
        v2Factory = new ZapMockV2Factory();
        v3Factory = new ZapMockV3Factory();
        v2Router = new ZapExecutionV2Router(address(v2Factory), address(realWeth));
        v3Router = new ZapExecutionV3Router(address(v3Factory), address(realWeth));
        realCollector = new FeeCollector(address(0xFEE), address(this));
        for (uint256 i; i < 5; ++i) {
            GenesisV3PoolMock pool = new GenesisV3PoolMock(address(realWeth), basket[i], address(v3Factory));
            v3Factory.setPool(basket[i], address(realWeth), 3_000, address(pool));
            routes[i] = RouteTypes.Route(RouteTypes.Venue.V3, address(pool), 3_000, address(pool).codehash);
        }

        ZapRouter.Config memory zapConfig = ZapRouter.Config({
            vault: address(realVault),
            metf: address(realMetf),
            feeCollector: address(realCollector),
            weth: address(realWeth),
            v2Router: address(v2Router),
            v2Factory: address(v2Factory),
            v3Router: address(v3Router),
            v3Factory: address(v3Factory),
            genesisEscrow: address(genesis),
            liquiditySeedEscrow: address(realSeed),
            setupAuthority: address(this),
            vaultCodehash: address(realVault).codehash,
            metfCodehash: address(realMetf).codehash,
            feeCollectorCodehash: address(realCollector).codehash,
            wethCodehash: address(realWeth).codehash,
            v2RouterCodehash: address(v2Router).codehash,
            v2FactoryCodehash: address(v2Factory).codehash,
            v3RouterCodehash: address(v3Router).codehash,
            v3FactoryCodehash: address(v3Factory).codehash,
            genesisEscrowCodehash: address(genesis).codehash,
            liquiditySeedEscrowCodehash: address(realSeed).codehash
        });
        realZap = new ZapRouter(zapConfig);
        realHook = new GenesisHookMock(address(realCollector), address(realMetf));
        for (uint8 i; i < 5; ++i) {
            realZap.setRoute(i, routes[i]);
        }
        _configureRealGraph();
    }

    function test_realVaultAndRealZapExecuteAllFiveLegsAndBootstrapExactlyOnce() public {
        _openRealGenesis();
        vm.prank(alice);
        genesis.deposit{value: 0.5 ether}();
        vm.prank(bob);
        genesis.deposit{value: 0.5 ether}();
        vm.warp(genesis.windowEnd());
        CapacityReceipt.CapacityReceiptData memory commitReceipt = _realReceipt(2);
        genesis.commit(commitReceipt, _signReal(commitReceipt));
        _executeRealTranches();

        assertEq(uint256(genesis.state()), uint256(GenesisEscrow.State.LiquidityPending));
        assertTrue(realVault.bootstrapped());
        assertEq(realMetf.totalSupply(), 1_000_000_000e18);
        assertEq(realMetf.balanceOf(address(genesis)), 1_000_000_000e18 - 1_000_000);
        for (uint256 i; i < 5; ++i) {
            assertGt(ZapExecutionToken(basket[i]).balanceOf(address(realVault)), 0);
            assertEq(ZapExecutionToken(basket[i]).balanceOf(address(genesis)), 0);
        }
    }

    function _configureRealGraph() private {
        bytes32 routesHash = realZap.computeRouteHash();
        GenesisSystemValidation.SystemConfig memory config = GenesisSystemValidation.SystemConfig({
            vault: address(realVault),
            metf: address(realMetf),
            zap: address(realZap),
            feeCollector: address(realCollector),
            hook: address(realHook),
            liquiditySeedEscrow: address(realSeed),
            liquidityLock: address(realLock),
            positionManager: address(realPositionManager),
            vaultCodehash: address(realVault).codehash,
            metfCodehash: address(realMetf).codehash,
            zapCodehash: address(realZap).codehash,
            feeCollectorCodehash: address(realCollector).codehash,
            hookCodehash: address(realHook).codehash,
            liquiditySeedEscrowCodehash: address(realSeed).codehash,
            liquidityLockCodehash: address(realLock).codehash,
            positionManagerCodehash: address(realPositionManager).codehash,
            routesHash: routesHash,
            seedConfigHash: SEED_HASH
        });
        vm.prank(setup);
        genesis.configureSystem(config);
        realSeed.configure(address(realVault), address(realMetf), address(realZap), address(genesis));
        realVault.configureSystem(address(realMetf), address(genesis), address(realLock));
        realCollector.configureSources(address(realZap), address(realHook), address(genesis));
        realCollector.finalizeSources();
        realZap.finalizeRoutes(routesHash);
        vm.prank(founder);
        realSeed.fund{value: 10 ether}();
        vm.deal(address(v2Router), 100 ether);
        vm.deal(address(v3Router), 100 ether);
    }

    function _openRealGenesis() private {
        CapacityReceipt.CapacityReceiptData memory receipt = _realReceipt(1);
        vm.prank(opener);
        genesis.open(receipt, _signReal(receipt));
    }

    function _executeRealTranches() private {
        uint256 max = genesis.basketBudget() / 10;
        max -= max % 5;
        while (genesis.state() != GenesisEscrow.State.LiquidityPending) {
            uint256 remaining = genesis.basketBudget() - genesis.totalExecutedETH();
            uint256 amount = remaining < max ? remaining : max;
            uint256[5] memory minOut;
            uint256 leg = amount / 5;
            for (uint256 i; i < 5; ++i) {
                minOut[i] = (leg * 97) / 100;
            }
            bytes32 salt = bytes32(genesis.trancheNonce() + 1);
            bytes32 trancheHash = keccak256(
                abi.encode(
                    block.chainid,
                    address(genesis),
                    realZap.routeHash(),
                    genesis.trancheNonce(),
                    genesis.totalExecutedETH(),
                    amount,
                    minOut,
                    salt
                )
            );
            vm.prank(keeper);
            genesis.commitTranche(trancheHash);
            vm.roll(genesis.pendingTrancheBlock() + 50);
            uint256 earliest = genesis.lastSuccessfulTrancheAt() + 12 minutes;
            if (genesis.firstSuccessfulTrancheAt() != 0 && amount == remaining) {
                earliest = _max(earliest, genesis.firstSuccessfulTrancheAt() + 2 hours);
            }
            if (vm.getBlockTimestamp() < earliest) vm.warp(earliest);
            vm.prank(keeper);
            genesis.executeTranche(amount, minOut, salt);
        }
    }

    function _realReceipt(uint256 nonce) private view returns (CapacityReceipt.CapacityReceiptData memory receipt) {
        uint256 snapshotBlock = vm.getBlockNumber();
        uint256 snapshotTimestamp = vm.getBlockTimestamp();
        receipt = CapacityReceipt.CapacityReceiptData({
            chainId: block.chainid,
            genesis: address(genesis),
            routesHash: realZap.computeRouteHash(),
            seedConfigHash: SEED_HASH,
            snapshotBlock: snapshotBlock,
            snapshotTimestamp: snapshotTimestamp,
            cap: 20 ether,
            founderNotional: FOUNDER_NOTIONAL,
            expiresAt: snapshotTimestamp + 1 hours,
            nonce: nonce
        });
    }

    function _signReal(CapacityReceipt.CapacityReceiptData memory receipt)
        private
        view
        returns (bytes memory signature)
    {
        (uint8 v, bytes32 r, bytes32 s) = vm.sign(SIGNER_KEY, CapacityReceipt.digest(receipt));
        signature = abi.encodePacked(r, s, v);
    }

    function _vaultCommitment(address vault_, address metf_, bytes32 metfHash) private view returns (bytes32) {
        return keccak256(
            abi.encode(
                keccak256(
                    "SystemCommitment(uint256 chainId,address vault,address metf,bytes32 metfCodehash,address genesisEscrow,bytes32 genesisEscrowCodehash,address liquidityLock,bytes32 liquidityLockCodehash,address positionManager,bytes32 positionManagerCodehash,address liquiditySeedEscrow,bytes32 liquiditySeedEscrowCodehash)"
                ),
                block.chainid,
                vault_,
                metf_,
                metfHash,
                address(genesis),
                address(genesis).codehash,
                address(realLock),
                address(realLock).codehash,
                address(realPositionManager),
                address(realPositionManager).codehash,
                address(realSeed),
                address(realSeed).codehash
            )
        );
    }

    function _max(uint256 a, uint256 b) private pure returns (uint256) {
        return a > b ? a : b;
    }
}
