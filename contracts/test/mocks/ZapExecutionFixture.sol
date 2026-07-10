// SPDX-License-Identifier: MIT
pragma solidity 0.8.26;

import {Test} from "forge-std/Test.sol";
import {ZapRouter} from "../../src/ZapRouter.sol";
import {FeeCollector} from "../../src/FeeCollector.sol";
import {RouteTypes} from "../../src/libraries/RouteTypes.sol";
import {ZapMockCode, ZapMockV2Factory, ZapMockV3Factory, ZapMockPool} from "./ZapRouteMocks.sol";
import {
    IZapExecutionSurface,
    ZapExecutionToken,
    ZapExecutionWETH,
    ZapExecutionMetf,
    ZapExecutionVault,
    ZapExecutionCaller,
    ZapExecutionV2Router,
    ZapExecutionV3Router
} from "./ZapExecutionMocks.sol";

abstract contract ZapExecutionFixture is Test {
    address internal user = address(0xA11CE);
    address internal receiver = address(0xB0B);
    address[5] internal basket;
    ZapExecutionToken[5] internal tokens;
    RouteTypes.Route[5] internal routeSet;

    ZapExecutionWETH internal weth;
    ZapMockV2Factory internal v2Factory;
    ZapMockV3Factory internal v3Factory;
    ZapExecutionV2Router internal v2Router;
    ZapExecutionV3Router internal v3Router;
    ZapExecutionVault internal vault;
    ZapExecutionMetf internal metf;
    ZapExecutionCaller internal genesis;
    ZapExecutionCaller internal seed;
    ZapMockCode internal hook;
    FeeCollector internal collector;
    ZapRouter internal zap;

    function setUp() public virtual {
        for (uint256 i; i < 5; ++i) {
            tokens[i] =
                new ZapExecutionToken(string.concat("Token", vm.toString(i)), string.concat("T", vm.toString(i)));
            basket[i] = address(tokens[i]);
        }
        weth = new ZapExecutionWETH();
        v2Factory = new ZapMockV2Factory();
        v3Factory = new ZapMockV3Factory();
        v2Router = new ZapExecutionV2Router(address(v2Factory), address(weth));
        v3Router = new ZapExecutionV3Router(address(v3Factory), address(weth));
        genesis = new ZapExecutionCaller();
        seed = new ZapExecutionCaller();
        hook = new ZapMockCode();
        vault = new ZapExecutionVault(basket);
        metf = new ZapExecutionMetf(address(vault));
        vault.configure(address(metf), address(genesis), address(seed));
        collector = new FeeCollector(address(0xFEE), address(this));

        for (uint256 i; i < 5; ++i) {
            tokens[i].mint(address(vault), 1_000 ether);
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
        vault.bootstrap(user, 1_000 ether);

        ZapRouter.Config memory config = ZapRouter.Config({
            vault: address(vault),
            metf: address(metf),
            feeCollector: address(collector),
            weth: address(weth),
            v2Router: address(v2Router),
            v2Factory: address(v2Factory),
            v3Router: address(v3Router),
            v3Factory: address(v3Factory),
            genesisEscrow: address(genesis),
            liquiditySeedEscrow: address(seed),
            setupAuthority: address(this),
            vaultCodehash: address(vault).codehash,
            metfCodehash: address(metf).codehash,
            feeCollectorCodehash: address(collector).codehash,
            wethCodehash: address(weth).codehash,
            v2RouterCodehash: address(v2Router).codehash,
            v2FactoryCodehash: address(v2Factory).codehash,
            v3RouterCodehash: address(v3Router).codehash,
            v3FactoryCodehash: address(v3Factory).codehash,
            genesisEscrowCodehash: address(genesis).codehash,
            liquiditySeedEscrowCodehash: address(seed).codehash
        });
        zap = new ZapRouter(config);

        collector.configureSources(address(zap), address(hook), address(genesis));
        collector.finalizeSources();
        for (uint8 i; i < 5; ++i) {
            zap.setRoute(i, routeSet[i]);
        }
        zap.finalizeRoutes(zap.computeRouteHash());

        vm.deal(address(v2Router), 10_000 ether);
        vm.deal(address(v3Router), 10_000 ether);
        vm.deal(user, 100 ether);
        vm.deal(address(seed), 100 ether);
        vm.deal(address(genesis), 100 ether);
    }

    function _equalSplits(uint256 amount) internal pure returns (uint256[5] memory splits) {
        require(amount % 5 == 0, "not divisible");
        uint256 leg = amount / 5;
        for (uint256 i; i < 5; ++i) {
            splits[i] = leg;
        }
    }

    function _zeros() internal pure returns (uint256[5] memory values) {}

    function _surface() internal view returns (IZapExecutionSurface) {
        return IZapExecutionSurface(address(zap));
    }
}
