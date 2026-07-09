// SPDX-License-Identifier: MIT
pragma solidity 0.8.26;

import {Test} from "forge-std/Test.sol";
import {IV3SwapRouter} from "../src/ZapRouter.sol";
import {IERC20} from "@openzeppelin/contracts/token/ERC20/IERC20.sol";

/// Gold-Standard-Honeypot-Test: echter Kauf -> Transfer -> Verkauf auf einem FORK der
/// echten Robinhood Chain (Mainnet-Zustand, lokal simuliert — nichts wird deployed,
/// kein echtes Geld). Fängt Transfer-Steuern und Sell-Blockaden, die die reine
/// QuoterV2-Prüfung im Scanner NICHT sieht (die Quoter-Simulation durchläuft nicht die
/// echten EOA-Transfer-State-Changes).
///
/// Parametrierbar per ENV, damit Scanner/Ops jeden Kandidaten prüfen können:
///   RUN_FORK=true TOKEN=0x... FEE=10000 \
///   forge test --match-contract HoneypotProbe -vv
///
/// Bewertung (im Log): Roundtrip-Verlust in %. Revert beim Verkauf ODER Transfer =>
/// starker Honeypot-Verdacht. Verlust deutlich über 2x der Poolgebühr => Steuer-Verdacht.
contract HoneypotProbeTest is Test {
    address constant SWAP_ROUTER_02 = 0xCaf681a66D020601342297493863E78C959E5cb2;
    address constant WETH = 0x0Bd7D308f8E1639FAb988df18A8011f41EAcAD73;

    function test_HoneypotProbe() public {
        if (!vm.envOr("RUN_FORK", false)) {
            vm.skip(true);
            return;
        }
        address token = vm.envAddress("TOKEN");
        uint24 fee = uint24(vm.envOr("FEE", uint256(10000)));
        vm.createSelectFork(vm.envOr("FORK_URL", string("https://rpc.mainnet.chain.robinhood.com")));

        address buyer = address(0xB0B1);
        address second = address(0x5EC0); // frische Zieladresse für den Transfer-Test
        vm.deal(buyer, 1 ether);

        // 1. KAUF: 0.02 ETH -> Token
        uint256 ethIn = 0.02 ether;
        vm.startPrank(buyer);
        uint256 bought;
        try IV3SwapRouter(SWAP_ROUTER_02).exactInputSingle{value: ethIn}(
            IV3SwapRouter.ExactInputSingleParams({
                tokenIn: WETH, tokenOut: token, fee: fee, recipient: buyer,
                amountIn: ethIn, amountOutMinimum: 0, sqrtPriceLimitX96: 0
            })
        ) returns (uint256 out) {
            bought = out;
        } catch {
            emit log("KAUF revertet - kein v3-Pool bei dieser Fee-Stufe oder Buy-Block");
            vm.stopPrank();
            fail();
            return;
        }
        emit log_named_uint("gekauft (Token)", bought);
        assertGt(bought, 0, "Kauf ergab 0 Token");

        // 2. TRANSFER an eine frische Adresse — hier schlagen viele Honeypots zu
        bool transferOk = true;
        try IERC20(token).transfer(second, bought / 2) returns (bool ok) {
            transferOk = ok;
        } catch {
            transferOk = false;
        }
        emit log_named_string("Transfer an frische Adresse", transferOk ? "OK" : "REVERT/false");

        // 3. VERKAUF des restlichen Bestands zurück zu WETH
        uint256 sellAmount = IERC20(token).balanceOf(buyer);
        IERC20(token).approve(SWAP_ROUTER_02, sellAmount);
        uint256 ethBack;
        try IV3SwapRouter(SWAP_ROUTER_02).exactInputSingle(
            IV3SwapRouter.ExactInputSingleParams({
                tokenIn: token, tokenOut: WETH, fee: fee, recipient: buyer,
                amountIn: sellAmount, amountOutMinimum: 0, sqrtPriceLimitX96: 0
            })
        ) returns (uint256 out) {
            ethBack = out;
        } catch {
            emit log(unicode"🚨 VERKAUF REVERTET — starker Honeypot-Verdacht");
            vm.stopPrank();
            fail();
            return;
        }
        vm.stopPrank();

        // Nur die Hälfte wurde verkauft (die andere ging in den Transfer), also grob
        // ethBack ~ ethIn/2 minus Slippage/Fees für einen sauberen Token.
        emit log_named_uint("ETH zurueck (fuer halben Bestand)", ethBack);
        uint256 effectiveIn = ethIn / 2;
        if (ethBack >= effectiveIn) {
            emit log("Roundtrip-Verlust ~0% - sauber");
        } else {
            uint256 lossBps = ((effectiveIn - ethBack) * 10000) / effectiveIn;
            emit log_named_uint("Roundtrip-Verlust (bps, halber Bestand)", lossBps);
            if (lossBps > 3000) {
                emit log(unicode"⚠️ Verlust > 30% — Transfer-Steuer/Honeypot-Verdacht");
            }
        }
        // Der Test 'besteht', wenn Kauf, Transfer und Verkauf alle durchliefen — die
        // Höhe des Verlusts steht im Log zur Bewertung durch Scanner/Ops.
        assertTrue(transferOk, "Transfer an frische Adresse blockiert - Honeypot");
    }
}
