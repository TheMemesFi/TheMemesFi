// SPDX-License-Identifier: MIT
pragma solidity 0.8.26;

import {BaseHook} from "uniswap-hooks/src/base/BaseHook.sol";
import {BalanceDeltaLibrary} from "@uniswap/v4-core/src/types/BalanceDelta.sol";
import {SwapParams} from "@uniswap/v4-core/src/types/PoolOperation.sol";
import {PoolSwapTest} from "@uniswap/v4-core/src/test/PoolSwapTest.sol";
import {FeeHookTestBase} from "../unit/FeeHookCanonical.t.sol";

contract FeeHookCallbackTest is FeeHookTestBase {
    function test_onlyPoolManagerCanEnterCallbacks() public {
        SwapParams memory params =
            SwapParams({zeroForOne: true, amountSpecified: -1 ether, sqrtPriceLimitX96: MIN_PRICE_LIMIT});

        vm.expectRevert(BaseHook.NotPoolManager.selector);
        hook.beforeInitialize(address(this), canonicalKey, SQRT_PRICE_1_1);
        vm.expectRevert(BaseHook.NotPoolManager.selector);
        hook.beforeSwap(address(this), canonicalKey, params, ZERO_BYTES);
        vm.expectRevert(BaseHook.NotPoolManager.selector);
        hook.afterSwap(address(this), canonicalKey, params, BalanceDeltaLibrary.ZERO_DELTA, ZERO_BYTES);
    }

    function test_hookDataCannotRedirectNativeFee() public {
        address attacker = makeAddr("attacker");
        uint256 attackerBefore = attacker.balance;
        uint256 expectedFee = 1 ether * 100 / 10_000;

        swapNativeInput(canonicalKey, true, -1 ether, abi.encode(attacker), 1 ether);

        assertEq(attacker.balance, attackerBefore);
        assertEq(address(collector).balance, expectedFee);
        assertEq(address(hook).balance, 0);
    }

    function test_directNativeTransferIsRejected() public {
        (bool success,) = address(hook).call{value: 1 wei}("");
        assertFalse(success);
        assertEq(address(hook).balance, 0);
    }

    function test_partialNativeExactInputRevertsInsteadOfOvercharging() public {
        vm.expectRevert();
        swapRouter.swap{value: 1 ether}(
            canonicalKey,
            SwapParams({zeroForOne: true, amountSpecified: -1 ether, sqrtPriceLimitX96: SQRT_PRICE_1_1 - 1}),
            PoolSwapTest.TestSettings({takeClaims: false, settleUsingBurn: false}),
            ZERO_BYTES
        );

        assertEq(address(collector).balance, 0);
        assertEq(collector.totalProjectFeesReceived(), 0);
    }
}
