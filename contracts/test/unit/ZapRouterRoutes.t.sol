// SPDX-License-Identifier: MIT
pragma solidity 0.8.26;

import {Test} from "forge-std/Test.sol";
import {ZapRouter} from "../../src/ZapRouter.sol";
import {RouteTypes} from "../../src/libraries/RouteTypes.sol";
import {
    ZapMockCode,
    ZapMockFeeCollector,
    ZapMockVault,
    ZapMockMetf,
    ZapMockV2Router,
    ZapMockV3Router,
    ZapMockV2Factory,
    ZapMockV3Factory,
    ZapMockPool
} from "../mocks/ZapRouteMocks.sol";

interface IZapRouterRoutes {
    function setRoute(uint8 index, RouteTypes.Route calldata route) external;
    function finalizeRoutes(bytes32 expectedRouteHash) external;
    function computeRouteHash() external view returns (bytes32);
    function setupAuthority() external view returns (address);
    function routesFinalized() external view returns (bool);
}

contract ZapRouterRoutesTest is Test {
    event RouteSet(
        uint8 indexed index,
        address indexed token,
        RouteTypes.Venue venue,
        address pool,
        uint24 fee,
        bytes32 poolCodehash
    );
    event RoutesFinalized(bytes32 indexed routeHash);

    address internal setup = address(0x5E7A);
    address[5] internal basket;
    RouteTypes.Route[5] internal routeSet;

    ZapMockCode internal weth;
    ZapMockFeeCollector internal feeCollector;
    ZapMockCode internal genesis;
    ZapMockCode internal seed;
    ZapMockV2Factory internal v2Factory;
    ZapMockV3Factory internal v3Factory;
    ZapMockV2Router internal v2Router;
    ZapMockV3Router internal v3Router;
    ZapMockVault internal vault;
    ZapMockMetf internal metf;

    ZapRouter.Config internal config;

    function setUp() public {
        for (uint256 i; i < 5; ++i) {
            basket[i] = address(new ZapMockCode());
        }
        weth = new ZapMockCode();
        feeCollector = new ZapMockFeeCollector();
        genesis = new ZapMockCode();
        seed = new ZapMockCode();
        v2Factory = new ZapMockV2Factory();
        v3Factory = new ZapMockV3Factory();
        v2Router = new ZapMockV2Router(address(v2Factory), address(weth));
        v3Router = new ZapMockV3Router(address(v3Factory), address(weth));
        vault = new ZapMockVault(basket);
        metf = new ZapMockMetf(address(vault));
        vault.configure(address(metf), address(genesis), address(seed));

        for (uint256 i; i < 5; ++i) {
            if (i % 2 == 0) {
                ZapMockPool pool = new ZapMockPool(address(v2Factory), basket[i], address(weth), 0);
                v2Factory.setPair(basket[i], address(weth), address(pool));
                routeSet[i] = RouteTypes.Route(RouteTypes.Venue.V2, address(pool), 0, address(pool).codehash);
            } else {
                uint24 fee = i == 1 ? 500 : 3000;
                ZapMockPool pool = new ZapMockPool(address(v3Factory), basket[i], address(weth), fee);
                v3Factory.setPool(basket[i], address(weth), fee, address(pool));
                routeSet[i] = RouteTypes.Route(RouteTypes.Venue.V3, address(pool), fee, address(pool).codehash);
            }
        }

        config = ZapRouter.Config({
            vault: address(vault),
            metf: address(metf),
            feeCollector: address(feeCollector),
            weth: address(weth),
            v2Router: address(v2Router),
            v2Factory: address(v2Factory),
            v3Router: address(v3Router),
            v3Factory: address(v3Factory),
            genesisEscrow: address(genesis),
            liquiditySeedEscrow: address(seed),
            setupAuthority: setup,
            vaultCodehash: address(vault).codehash,
            metfCodehash: address(metf).codehash,
            feeCollectorCodehash: address(feeCollector).codehash,
            wethCodehash: address(weth).codehash,
            v2RouterCodehash: address(v2Router).codehash,
            v2FactoryCodehash: address(v2Factory).codehash,
            v3RouterCodehash: address(v3Router).codehash,
            v3FactoryCodehash: address(v3Factory).codehash,
            genesisEscrowCodehash: address(genesis).codehash,
            liquiditySeedEscrowCodehash: address(seed).codehash
        });
    }

    function test_finalizeRequiresExactlyFiveConfiguredRoutes() public {
        IZapRouterRoutes router = _deploy(config);
        vm.prank(setup);
        vm.expectRevert();
        router.finalizeRoutes(bytes32(uint256(1)));
    }

    function test_finalizeStoresExpectedHashAndErasesSetupAuthority() public {
        IZapRouterRoutes router = _deploy(config);
        _setAllRoutes(router);
        bytes32 expected = router.computeRouteHash();

        vm.prank(setup);
        router.finalizeRoutes(expected);

        assertTrue(router.routesFinalized());
        assertEq(router.computeRouteHash(), expected);
        assertEq(router.setupAuthority(), address(0));
    }

    function test_finalizeRejectsPoolCodehashChangeAfterConfiguration() public {
        IZapRouterRoutes router = _deploy(config);
        _setAllRoutes(router);
        bytes32 expected = router.computeRouteHash();
        vm.etch(routeSet[0].pool, hex"60006000fd");

        vm.prank(setup);
        vm.expectRevert();
        router.finalizeRoutes(expected);
    }

    function test_finalizeRejectsNoneVenue() public {
        routeSet[0].venue = RouteTypes.Venue.None;
        _expectFinalizeRevert();
    }

    function test_finalizeRejectsV2RouteWithFee() public {
        routeSet[0].fee = 500;
        _expectFinalizeRevert();
    }

    function test_finalizeRejectsRouterWethEndpointMismatch() public {
        IZapRouterRoutes router = _deploy(config);
        _setAllRoutes(router);
        v2Router.setWETH(address(new ZapMockCode()));
        _expectFinalizeRevert(router, router.computeRouteHash());
    }

    function test_finalizeRejectsRouterFactoryEndpointMismatch() public {
        IZapRouterRoutes router = _deploy(config);
        _setAllRoutes(router);
        v3Router.setFactory(address(new ZapMockCode()));
        _expectFinalizeRevert(router, router.computeRouteHash());
    }

    function test_finalizeRejectsFactoryPoolMismatch() public {
        IZapRouterRoutes router = _deploy(config);
        _setAllRoutes(router);
        v2Factory.setPair(basket[0], address(weth), address(0));
        _expectFinalizeRevert(router, router.computeRouteHash());
    }

    function test_finalizeRejectsPoolEndpointMismatch() public {
        IZapRouterRoutes router = _deploy(config);
        _setAllRoutes(router);
        ZapMockPool(routeSet[0].pool).setTokens(basket[1], address(weth));
        _expectFinalizeRevert(router, router.computeRouteHash());
    }

    function test_finalizeRejectsPoolFactoryMismatch() public {
        IZapRouterRoutes router = _deploy(config);
        _setAllRoutes(router);
        ZapMockPool(routeSet[1].pool).setFactory(address(v2Factory));
        _expectFinalizeRevert(router, router.computeRouteHash());
    }

    function test_finalizeRejectsV3PoolFeeMismatch() public {
        IZapRouterRoutes router = _deploy(config);
        _setAllRoutes(router);
        ZapMockPool(routeSet[1].pool).setFee(10_000);
        _expectFinalizeRevert(router, router.computeRouteHash());
    }

    function test_finalizeRejectsDisabledV3FactoryFeeTier() public {
        IZapRouterRoutes router = _deploy(config);
        _setAllRoutes(router);
        v3Factory.setFeeAmountTickSpacing(routeSet[1].fee, 0);
        _expectFinalizeRevert(router, router.computeRouteHash());
    }

    function test_finalizeRejectsInfrastructureCodehashChange() public {
        IZapRouterRoutes router = _deploy(config);
        _setAllRoutes(router);
        vm.etch(address(v3Factory), hex"60006000fd");
        _expectFinalizeRevert(router, router.computeRouteHash());
    }

    function test_finalizeRejectsReciprocalGraphMismatch() public {
        IZapRouterRoutes router = _deploy(config);
        _setAllRoutes(router);
        vault.configure(address(metf), address(new ZapMockCode()), address(seed));
        _expectFinalizeRevert(router, router.computeRouteHash());
    }

    function test_finalizeRejectsUnfinalizedFeeCollector() public {
        IZapRouterRoutes router = _deploy(config);
        _setAllRoutes(router);
        feeCollector.setSetupAuthority(address(1));
        _expectFinalizeRevert(router, router.computeRouteHash());
    }

    function test_routesStayImmutableAfterFinalization() public {
        IZapRouterRoutes router = _deploy(config);
        _setAllRoutes(router);
        bytes32 expected = router.computeRouteHash();
        vm.prank(setup);
        router.finalizeRoutes(expected);

        vm.prank(setup);
        vm.expectRevert();
        router.setRoute(0, routeSet[0]);
        vm.prank(setup);
        vm.expectRevert();
        router.finalizeRoutes(expected);
    }

    function test_nonSetupCallerCannotSetOrFinalize() public {
        IZapRouterRoutes router = _deploy(config);
        vm.expectRevert();
        router.setRoute(0, routeSet[0]);
        vm.expectRevert();
        router.finalizeRoutes(bytes32(0));
    }

    function test_finalizeRejectsUnexpectedRouteHash() public {
        IZapRouterRoutes router = _deploy(config);
        _setAllRoutes(router);
        vm.prank(setup);
        vm.expectRevert();
        router.finalizeRoutes(bytes32(uint256(1)));
    }

    function test_routeHashIsDomainBoundToRouterAddress() public {
        IZapRouterRoutes first = _deploy(config);
        IZapRouterRoutes second = _deploy(config);
        _setAllRoutes(first);
        _setAllRoutes(second);
        assertNotEq(first.computeRouteHash(), second.computeRouteHash());
    }

    function test_routeConfigurationEmitsReceiptEvents() public {
        IZapRouterRoutes router = _deploy(config);
        vm.expectEmit(true, true, false, true, address(router));
        emit RouteSet(0, basket[0], routeSet[0].venue, routeSet[0].pool, routeSet[0].fee, routeSet[0].poolCodehash);
        vm.prank(setup);
        router.setRoute(0, routeSet[0]);
        vm.startPrank(setup);
        for (uint8 i = 1; i < 5; ++i) {
            router.setRoute(i, routeSet[i]);
        }
        vm.stopPrank();
        bytes32 expected = router.computeRouteHash();
        vm.expectEmit(true, false, false, true, address(router));
        emit RoutesFinalized(expected);
        vm.prank(setup);
        router.finalizeRoutes(expected);
    }

    function test_constructorRejectsMetfVaultMismatch() public {
        ZapMockVault otherVault = new ZapMockVault(basket);
        config.metf = address(new ZapMockMetf(address(otherVault)));
        config.metfCodehash = config.metf.codehash;
        assertEq(_tryDeploy(config), address(0));
    }

    function test_constructorRejectsZeroDependencyOrCodehash() public {
        config.v2Router = address(0);
        assertEq(_tryDeploy(config), address(0));
        config.v2Router = address(v2Router);
        config.v2RouterCodehash = bytes32(0);
        assertEq(_tryDeploy(config), address(0));
    }

    function test_constructorRejectsCodeLessDependencyEvenWithMatchingEmptyCodehash() public {
        address codelessWeth = address(0xC0DE1E55);
        vm.deal(codelessWeth, 1);
        v2Router.setWETH(codelessWeth);
        v3Router.setWETH9(codelessWeth);
        config.weth = codelessWeth;
        config.wethCodehash = codelessWeth.codehash;
        assertTrue(config.wethCodehash != bytes32(0));
        assertEq(_tryDeploy(config), address(0));
    }

    function _deploy(ZapRouter.Config memory config_) internal returns (IZapRouterRoutes deployed) {
        address instance = _tryDeploy(config_);
        assertTrue(instance != address(0), "router deployment failed");
        deployed = IZapRouterRoutes(instance);
    }

    function _tryDeploy(ZapRouter.Config memory config_) internal returns (address instance) {
        bytes memory creation = abi.encodePacked(type(ZapRouter).creationCode, abi.encode(config_));
        assembly ("memory-safe") {
            instance := create(0, add(creation, 0x20), mload(creation))
        }
    }

    function _setAllRoutes(IZapRouterRoutes router) internal {
        vm.startPrank(setup);
        for (uint8 i; i < 5; ++i) {
            router.setRoute(i, routeSet[i]);
        }
        vm.stopPrank();
    }

    function _expectFinalizeRevert() internal {
        IZapRouterRoutes router = _deploy(config);
        _setAllRoutes(router);
        _expectFinalizeRevert(router, router.computeRouteHash());
    }

    function _expectFinalizeRevert(IZapRouterRoutes router, bytes32 expected) internal {
        vm.prank(setup);
        vm.expectRevert();
        router.finalizeRoutes(expected);
    }
}
