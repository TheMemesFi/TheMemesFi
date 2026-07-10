// SPDX-License-Identifier: MIT
pragma solidity 0.8.26;

import {BalanceDelta} from "@uniswap/v4-core/src/types/BalanceDelta.sol";
import {FeeHookTestBase} from "../unit/FeeHookCanonical.t.sol";

contract V4CanonicalPoolTest is FeeHookTestBase {
    function test_exactOutputNativeToMetfReverts() public {
        vm.expectRevert();
        swapNativeInput(canonicalKey, true, 0.01 ether, ZERO_BYTES, 1 ether);
    }

    function test_exactOutputMetfToNativeReverts() public {
        vm.expectRevert();
        swap(canonicalKey, false, 0.01 ether, ZERO_BYTES);
    }

    function test_nativeExactInputChargesOnePercentOfGrossInput() public {
        uint256 grossInput = 1 ether;
        uint256 expectedFee = grossInput * 100 / 10_000;
        uint256 collectorBefore = address(collector).balance;

        BalanceDelta delta = swapNativeInput(canonicalKey, true, -int256(grossInput), ZERO_BYTES, grossInput);

        assertEq(-int256(delta.amount0()), int256(grossInput));
        assertEq(address(collector).balance - collectorBefore, expectedFee);
        assertEq(collector.totalProjectFeesReceived(), expectedFee);
        assertEq(address(hook).balance, 0);
    }

    function test_metfExactInputChargesOnePercentOfActualGrossNativeOutput() public {
        uint256 collectorBefore = address(collector).balance;

        BalanceDelta delta = swap(canonicalKey, false, -1 ether, ZERO_BYTES);

        uint256 fee = address(collector).balance - collectorBefore;
        uint256 netOutput = uint256(uint128(delta.amount0()));
        uint256 grossOutput = netOutput + fee;
        assertEq(fee, grossOutput * 100 / 10_000);
        assertEq(collector.totalProjectFeesReceived(), fee);
        assertEq(address(hook).balance, 0);
    }

    function test_reducedFeeUsesCurrentBpsInBothDirections() public {
        hook.reduceProjectFee(37);

        uint256 firstGross = 0.5 ether;
        swapNativeInput(canonicalKey, true, -int256(firstGross), ZERO_BYTES, firstGross);
        uint256 firstFee = firstGross * 37 / 10_000;
        assertEq(collector.totalProjectFeesReceived(), firstFee);

        uint256 collectorBefore = address(collector).balance;
        BalanceDelta delta = swap(canonicalKey, false, -0.5 ether, ZERO_BYTES);
        uint256 secondFee = address(collector).balance - collectorBefore;
        uint256 secondGross = uint256(uint128(delta.amount0())) + secondFee;
        assertEq(secondFee, secondGross * 37 / 10_000);
        assertEq(collector.totalProjectFeesReceived(), firstFee + secondFee);
    }

    function test_zeroFeeDoesNotRecordOrMoveNative() public {
        hook.reduceProjectFee(0);
        uint256 collectorBefore = address(collector).balance;

        swapNativeInput(canonicalKey, true, -1 ether, ZERO_BYTES, 1 ether);
        swap(canonicalKey, false, -1 ether, ZERO_BYTES);

        assertEq(address(collector).balance, collectorBefore);
        assertEq(collector.totalProjectFeesReceived(), 0);
        assertEq(address(hook).balance, 0);
    }
}
