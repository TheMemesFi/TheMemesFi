// SPDX-License-Identifier: MIT
pragma solidity 0.8.26;

import {ZapExecutionFixture} from "../mocks/ZapExecutionFixture.sol";
import {
    ZapRejectEthReceiver,
    ZapExecutionWETH,
    ZapExecutionV2Router,
    ZapExecutionV3Router
} from "../mocks/ZapExecutionMocks.sol";
import {ZapMockCode, ZapMockV2Factory, ZapMockV3Factory, ZapMockPool} from "../mocks/ZapRouteMocks.sol";
import {BasketVaultTestBase} from "./BasketVaultBootstrap.t.sol";
import {ZapRouter} from "../../src/ZapRouter.sol";
import {FeeCollector} from "../../src/FeeCollector.sol";
import {RouteTypes} from "../../src/libraries/RouteTypes.sol";

contract ZapRouterFeesTest is ZapExecutionFixture {
    function test_zapInChargesOnePercentExactlyOnce() public {
        uint256 gross = 10 ether;
        uint256 fee = gross * 100 / 10_000;
        uint256[5] memory splits = _equalSplits(gross - fee);

        vm.prank(user);
        uint256 shares = _surface().zapIn{value: gross}(splits, _zeros(), 0, receiver);

        assertEq(shares, (gross - fee) / 5);
        assertEq(metf.balanceOf(receiver), shares);
        assertEq(collector.totalProjectFeesReceived(), fee);
        assertEq(address(collector).balance, fee);
    }

    function test_seedBasketIsRestrictedEqualSplitAndProjectFeeFree() public {
        uint256 gross = 10 ether;
        uint256[5] memory vaultBefore;
        for (uint256 i; i < 5; ++i) {
            vaultBefore[i] = tokens[i].balanceOf(address(vault));
        }
        uint256[5] memory received = seed.executeSeed{value: gross}(address(zap), _zeros());

        for (uint256 i; i < 5; ++i) {
            assertEq(received[i], gross / 5);
            assertEq(tokens[i].balanceOf(address(seed)), gross / 5);
            assertEq(tokens[i].balanceOf(address(zap)), 0);
            assertEq(tokens[i].balanceOf(address(vault)), vaultBefore[i]);
        }
        assertEq(collector.totalProjectFeesReceived(), 0);
        assertEq(address(collector).balance, 0);

        vm.expectRevert();
        _surface().executeSeedBasket{value: gross}(_zeros());
    }

    function test_seedBasketRejectsUnequalSplitAndStaleAdverseMinimum() public {
        uint256 gross = 10 ether;
        vm.expectRevert();
        seed.executeSeed{value: gross + 1}(address(zap), _zeros());

        uint256[5] memory staleMinimum;
        staleMinimum[0] = gross / 5 + 1;
        vm.expectRevert();
        seed.executeSeed{value: gross}(address(zap), staleMinimum);
    }

    function test_genesisBuysExactlyEqualLegsDirectlyWithoutSecondFee() public {
        uint256 gross = 10 ether;
        uint256[5] memory received = genesis.executeGenesis{value: gross}(address(zap), _zeros());

        for (uint256 i; i < 5; ++i) {
            assertEq(received[i], gross / 5);
            assertEq(tokens[i].balanceOf(address(genesis)), gross / 5);
            assertEq(tokens[i].balanceOf(address(zap)), 0);
        }
        assertEq(collector.totalProjectFeesReceived(), 0);
        assertEq(address(collector).balance, 0);
    }

    function test_genesisRejectsUnauthorizedCallerAndUnequalWeiSplit() public {
        vm.expectRevert();
        _surface().executeGenesisBasket{value: 10 ether}(_zeros());

        vm.expectRevert();
        genesis.executeGenesis{value: 10 ether + 1}(address(zap), _zeros());
    }

    function test_zapOutChargesOnePercentOnAggregateOnce() public {
        uint256 shares = 10 ether;
        uint256 gross = shares * 5;
        uint256 fee = gross * 100 / 10_000;
        uint256[5] memory perLegMin;
        for (uint256 i; i < 5; ++i) {
            perLegMin[i] = shares;
        }

        vm.startPrank(user);
        metf.approve(address(zap), shares);
        uint256 ethOut = _surface().zapOut(shares, perLegMin, gross - fee, receiver);
        vm.stopPrank();

        assertEq(ethOut, gross - fee);
        assertEq(receiver.balance, gross - fee);
        assertEq(collector.totalProjectFeesReceived(), fee);
        assertEq(address(collector).balance, fee);
        assertEq(metf.balanceOf(user), 1_000 ether - shares);
    }

    function testFuzz_zapInUsesExactFloorFeeAndNetSplit(uint96 rawGross) public {
        uint256 gross = bound(uint256(rawGross), 10, 10 ether);
        uint256 fee = gross * 100 / 10_000;
        uint256 net = gross - fee;
        uint256[5] memory splits;
        uint256 base = net / 5;
        for (uint256 i; i < 5; ++i) {
            splits[i] = base;
        }
        splits[0] += net - base * 5;
        vm.deal(user, gross);

        vm.prank(user);
        _surface().zapIn{value: gross}(splits, _zeros(), 0, receiver);

        assertEq(collector.totalProjectFeesReceived(), fee);
        assertEq(address(collector).balance, fee);
    }

    function test_invalidZapInSplitRevertsBeforeFeeAccounting() public {
        uint256 gross = 10 ether;
        uint256 fee = gross / 100;
        uint256[5] memory splits = _equalSplits(gross - fee);
        splits[0] += 1;

        vm.prank(user);
        vm.expectRevert();
        _surface().zapIn{value: gross}(splits, _zeros(), 0, receiver);
        assertEq(collector.totalProjectFeesReceived(), 0);
        assertEq(address(collector).balance, 0);
    }

    function test_partialZapOutChargesFloorFeeOnlyOnSuccessfulAggregate() public {
        uint256 shares = 101;
        v2Router.setFailSell(address(tokens[0]), true);
        vm.startPrank(user);
        metf.approve(address(zap), shares);
        uint256 out = _surface().zapOut(shares, _zeros(), 0, receiver);
        vm.stopPrank();

        uint256 gross = shares * 4;
        uint256 fee = gross * 100 / 10_000;
        assertEq(out, gross - fee);
        assertEq(collector.totalProjectFeesReceived(), fee);
        assertEq(tokens[0].balanceOf(user), shares);
        assertEq(_surface().failedSaleUnits(user, address(tokens[0])), 0);
    }

    function test_vaultDeferredLegBelongsDirectlyToInitiator() public {
        uint256 shares = 10 ether;
        vault.setDeferredIndex(0);
        vm.startPrank(user);
        metf.approve(address(zap), shares);
        uint256 out = _surface().zapOut(shares, _zeros(), 0, receiver);
        vm.stopPrank();

        uint256 gross = shares * 4;
        assertEq(out, gross - gross / 100);
        assertEq(vault.recordedDeferred(user, address(tokens[0])), shares);
        assertEq(vault.recordedDeferred(address(zap), address(tokens[0])), 0);
        assertEq(_surface().failedSaleUnits(user, address(tokens[0])), 0);
    }

    function test_minTotalFailureRollsBackBurnSalesAndFee() public {
        uint256 shares = 10 ether;
        uint256 metfBefore = metf.balanceOf(user);
        uint256 vaultTokenBefore = tokens[0].balanceOf(address(vault));
        vm.startPrank(user);
        metf.approve(address(zap), shares);
        vm.expectRevert();
        _surface().zapOut(shares, _zeros(), type(uint256).max, receiver);
        vm.stopPrank();

        assertEq(metf.balanceOf(user), metfBefore);
        assertEq(tokens[0].balanceOf(address(vault)), vaultTokenBefore);
        assertEq(collector.totalProjectFeesReceived(), 0);
    }

    function test_failedEthReceiverRollsBackEntireZapOut() public {
        uint256 shares = 10 ether;
        ZapRejectEthReceiver rejecting = new ZapRejectEthReceiver();
        uint256 metfBefore = metf.balanceOf(user);
        vm.startPrank(user);
        metf.approve(address(zap), shares);
        vm.expectRevert();
        _surface().zapOut(shares, _zeros(), 0, address(rejecting));
        vm.stopPrank();

        assertEq(metf.balanceOf(user), metfBefore);
        assertEq(collector.totalProjectFeesReceived(), 0);
    }

    function test_forcedRouterBalancesAreNeverSweptAndAllowancesReturnToZero() public {
        uint256 forcedToken = 7 ether;
        uint256 forcedWeth = 11 ether;
        uint256 forcedEth = 13 ether;
        tokens[0].mint(address(zap), forcedToken);
        weth.mint(address(zap), forcedWeth);
        vm.deal(address(zap), forcedEth);
        uint256 shares = 10 ether;

        vm.startPrank(user);
        metf.approve(address(zap), shares);
        _surface().zapOut(shares, _zeros(), 0, receiver);
        vm.stopPrank();

        assertEq(tokens[0].balanceOf(address(zap)), forcedToken);
        assertEq(weth.balanceOf(address(zap)), forcedWeth);
        assertEq(address(zap).balance, forcedEth);
        for (uint256 i; i < 5; ++i) {
            assertEq(tokens[i].allowance(address(zap), address(vault)), 0);
            assertEq(tokens[i].allowance(address(zap), address(v2Router)), 0);
            assertEq(tokens[i].allowance(address(zap), address(v3Router)), 0);
        }
    }
}

contract ZapRouterRealVaultIntegrationTest is BasketVaultTestBase {
    ZapExecutionWETH internal zapWeth;
    ZapMockV2Factory internal zapV2Factory;
    ZapMockV3Factory internal zapV3Factory;
    ZapExecutionV2Router internal zapV2Router;
    ZapExecutionV3Router internal zapV3Router;
    FeeCollector internal zapCollector;
    ZapRouter internal realZap;
    ZapMockCode internal zapHook;
    RouteTypes.Route[5] internal realRoutes;

    function setUp() public override {
        super.setUp();
        _bootstrapDefault();
        zapWeth = new ZapExecutionWETH();
        zapV2Factory = new ZapMockV2Factory();
        zapV3Factory = new ZapMockV3Factory();
        zapV2Router = new ZapExecutionV2Router(address(zapV2Factory), address(zapWeth));
        zapV3Router = new ZapExecutionV3Router(address(zapV3Factory), address(zapWeth));
        zapCollector = new FeeCollector(address(0xFEE), address(this));
        zapHook = new ZapMockCode();

        for (uint256 i; i < 5; ++i) {
            if (i % 2 == 0) {
                ZapMockPool pool = new ZapMockPool(address(zapV2Factory), basketTokens[i], address(zapWeth), 0);
                zapV2Factory.setPair(basketTokens[i], address(zapWeth), address(pool));
                realRoutes[i] = RouteTypes.Route(RouteTypes.Venue.V2, address(pool), 0, address(pool).codehash);
            } else {
                uint24 fee = i == 1 ? 500 : 3000;
                ZapMockPool pool = new ZapMockPool(address(zapV3Factory), basketTokens[i], address(zapWeth), fee);
                zapV3Factory.setPool(basketTokens[i], address(zapWeth), fee, address(pool));
                realRoutes[i] = RouteTypes.Route(RouteTypes.Venue.V3, address(pool), fee, address(pool).codehash);
            }
        }

        ZapRouter.Config memory config = ZapRouter.Config({
            vault: address(vault),
            metf: address(metf),
            feeCollector: address(zapCollector),
            weth: address(zapWeth),
            v2Router: address(zapV2Router),
            v2Factory: address(zapV2Factory),
            v3Router: address(zapV3Router),
            v3Factory: address(zapV3Factory),
            genesisEscrow: address(genesisEndpoint),
            liquiditySeedEscrow: address(seedEscrowEndpoint),
            setupAuthority: address(this),
            vaultCodehash: address(vault).codehash,
            metfCodehash: address(metf).codehash,
            feeCollectorCodehash: address(zapCollector).codehash,
            wethCodehash: address(zapWeth).codehash,
            v2RouterCodehash: address(zapV2Router).codehash,
            v2FactoryCodehash: address(zapV2Factory).codehash,
            v3RouterCodehash: address(zapV3Router).codehash,
            v3FactoryCodehash: address(zapV3Factory).codehash,
            genesisEscrowCodehash: address(genesisEndpoint).codehash,
            liquiditySeedEscrowCodehash: address(seedEscrowEndpoint).codehash
        });
        realZap = new ZapRouter(config);
        zapCollector.configureSources(address(realZap), address(zapHook), address(genesisEndpoint));
        zapCollector.finalizeSources();
        for (uint8 i; i < 5; ++i) {
            realZap.setRoute(i, realRoutes[i]);
        }
        realZap.finalizeRoutes(realZap.computeRouteHash());
        vm.deal(address(zapV2Router), 10_000 ether);
        vm.deal(address(zapV3Router), 10_000 ether);
        vm.deal(alice, 100 ether);
    }

    function test_realVaultZapInOutRoundtripUsesActualUsedAmountsAndRedeemAbi() public {
        uint256 gross = 15 ether;
        uint256[5] memory splits = [uint256(0.99 ether), 1.98 ether, 2.97 ether, 3.96 ether, 4.95 ether];
        uint256[5] memory zeros;

        vm.prank(alice);
        uint256 shares = realZap.zapIn{value: gross}(splits, zeros, 1, alice);
        assertGt(shares, 0);
        assertEq(metf.balanceOf(alice), shares);

        vm.startPrank(alice);
        metf.approve(address(realZap), shares);
        uint256 out = realZap.zapOut(shares, zeros, 1, alice);
        vm.stopPrank();

        assertGt(out, 0);
        assertEq(metf.balanceOf(alice), 0);
        assertGt(zapCollector.totalProjectFeesReceived(), gross / 100);
        for (uint256 i; i < 5; ++i) {
            assertEq(coins[i].balanceOf(address(realZap)), 0);
        }
    }
}
