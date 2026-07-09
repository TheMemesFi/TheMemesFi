// SPDX-License-Identifier: MIT
pragma solidity 0.8.26;

import {Test} from "forge-std/Test.sol";
import {BasketVault} from "../src/BasketVault.sol";
import {METF} from "../src/METF.sol";
import {ZapRouter, IV3SwapRouter} from "../src/ZapRouter.sol";
import {IERC20} from "@openzeppelin/contracts/token/ERC20/IERC20.sol";

/// Fork-Test gegen die ECHTE Robinhood Chain (Mainnet-Zustand, lokal simuliert —
/// es wird nichts deployed und kein echtes Geld bewegt).
/// Ausfuehren mit:  RUN_FORK=true forge test --match-contract ForkTest -vv
contract ForkTest is Test {
    // Offizielle Adressen (developers.uniswap.org + Blockscout, 09.07.2026)
    address constant SWAP_ROUTER_02 = 0xCaf681a66D020601342297493863E78C959E5cb2;
    address constant V2_ROUTER = 0x89e5DB8B5aA49aA85AC63f691524311AEB649eba;
    address constant WETH = 0x0Bd7D308f8E1639FAb988df18A8011f41EAcAD73;
    address constant CASHCAT = 0x020bfC650A365f8BB26819deAAbF3E21291018b4;
    uint24 constant CASHCAT_FEE = 10000; // 1%-Pool

    function test_ZapIn_RealChain_CashcatBasket() public {
        if (!vm.envOr("RUN_FORK", false)) {
            vm.skip(true);
            return;
        }
        vm.createSelectFork(vm.envOr("FORK_URL", string("https://rpc.mainnet.chain.robinhood.com")));

        // System mit 1-Coin-Korb (CASHCAT) aufsetzen
        BasketVault vault = new BasketVault(address(this));
        METF metf = new METF("Meme Index", "mETF", address(vault));
        address[] memory basket = new address[](1);
        basket[0] = CASHCAT;
        vault.initBasket(basket);
        vault.setToken(address(metf));

        ZapRouter zap = new ZapRouter(address(vault), SWAP_ROUTER_02, V2_ROUTER, WETH, address(this));
        zap.setRoute(CASHCAT, ZapRouter.Venue.V3, CASHCAT_FEE);

        // Bootstrap: erst selbst CASHCAT am echten Pool kaufen und einlegen
        vm.deal(address(this), 1 ether);
        uint256 got = IV3SwapRouter(SWAP_ROUTER_02).exactInputSingle{value: 0.05 ether}(
            IV3SwapRouter.ExactInputSingleParams({
                tokenIn: WETH,
                tokenOut: CASHCAT,
                fee: CASHCAT_FEE,
                recipient: address(this),
                amountIn: 0.05 ether,
                amountOutMinimum: 0,
                sqrtPriceLimitX96: 0
            })
        );
        assertGt(got, 0, "real pool swap works");
        emit log_named_uint("CASHCAT je 0.05 ETH (echter Pool)", got);

        IERC20(CASHCAT).approve(address(vault), got);
        uint256[] memory boot = new uint256[](1);
        boot[0] = got;
        vault.mint(boot, 0, address(this));

        // DER eigentliche Test: Ein-Klick-Kauf am echten Markt
        address user = address(0xBEEF);
        vm.deal(user, 1 ether);
        uint256[] memory splits = new uint256[](1);
        splits[0] = 0.1 ether;
        uint256[] memory minOut = new uint256[](1);
        minOut[0] = 0;

        vm.prank(user);
        uint256 shares = zap.zapIn{value: 0.1 ether}(splits, minOut, 0);
        assertGt(shares, 0, "user minted shares via real pool");
        assertEq(metf.balanceOf(user), shares, "shares arrived");
        emit log_named_uint("mETF fuer 0.1 ETH", shares);

        // Rueckweg: mETF -> ETH am echten Pool
        vm.startPrank(user);
        metf.approve(address(zap), shares);
        uint256 ethOut = zap.zapOut(shares, 0);
        vm.stopPrank();
        assertGt(ethOut, 0.09 ether, "roundtrip returns ~0.1 ETH minus fees/slippage");
        emit log_named_uint("ETH zurueck nach Roundtrip", ethOut);
    }
}
