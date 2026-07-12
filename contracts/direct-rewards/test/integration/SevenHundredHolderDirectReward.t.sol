// SPDX-License-Identifier: MIT
pragma solidity 0.8.26;

import {Test} from "forge-std/Test.sol";

import {DirectBatchPayout} from "../../src/DirectBatchPayout.sol";
import {MockERC20} from "../mocks/TokenMocks.sol";

contract SevenHundredHolderDirectRewardTest is Test {
    uint256 private constant HOLDER_COUNT = 700;
    uint256 private constant TOKEN_COUNT = 10;
    uint256 private constant MAX_BATCH_GAS = 1_200_000;
    address private constant OPERATOR = address(0xA11CE);

    DirectBatchPayout private payout;
    address[] private holders;
    uint256[] private weights;
    uint256 private eligibleSupply;

    function setUp() public {
        payout = new DirectBatchPayout();
        for (uint256 i; i < HOLDER_COUNT; ++i) {
            // Safe: i is bounded by HOLDER_COUNT (700), far below uint160 max.
            // forge-lint: disable-next-line(unsafe-typecast)
            holders.push(address(uint160(0x1000 + i)));
            uint256 weight = i + 1;
            weights.push(weight);
            eligibleSupply += weight;
        }
    }

    function test_sevenHundredHoldersReceiveTenExactDirectRewardsInBoundedBatches() public {
        uint256 totalBatches;
        uint256 totalMeasuredPushGas;

        for (uint256 tokenIndex; tokenIndex < TOKEN_COUNT; ++tokenIndex) {
            (uint256 batches, uint256 measuredGas) = _runToken(tokenIndex);
            totalBatches += batches;
            totalMeasuredPushGas += measuredGas;
        }

        assertEq(totalBatches, 220, "700 holders across ten tokens must produce 220 bounded batches");
        emit log_named_uint("700-holder total push batches", totalBatches);
        emit log_named_uint("700-holder measured push gas", totalMeasuredPushGas);
    }

    function _runToken(uint256 tokenIndex) private returns (uint256 batchCount, uint256 measuredGas) {
        MockERC20 token = new MockERC20();
        uint256 actualOutput = 1_000_000 ether + tokenIndex * 10_000 ether + 12_345;
        token.mint(OPERATOR, actualOutput);
        (uint256[] memory entitlements, uint256 distributed) = _entitlements(actualOutput);
        uint256 dust = actualOutput - distributed;
        assertLt(dust, HOLDER_COUNT, "integer-floor dust bound changed");

        vm.prank(OPERATOR);
        token.approve(address(payout), distributed);
        (batchCount, measuredGas) = _pushAll(tokenIndex + 1, token, entitlements);
        assertEq(batchCount, 22, "unexpected token batch count");
        assertEq(token.balanceOf(OPERATOR), dust, "operator inventory must equal only this token's floor dust");
        assertEq(token.allowance(OPERATOR, address(payout)), 0, "exact cycle allowance must be fully consumed");
        assertEq(token.balanceOf(address(payout)), 0, "batch helper must not custody reward tokens");
        for (uint256 holderIndex; holderIndex < HOLDER_COUNT; ++holderIndex) {
            assertEq(token.balanceOf(holders[holderIndex]), entitlements[holderIndex], "non-pro-rata holder amount");
        }

        (address[] memory firstRecipients, uint256[] memory firstAmounts) = _batch(entitlements, 0);
        bytes32 firstBatchId =
            payout.computeBatchId(OPERATOR, tokenIndex + 1, address(token), firstRecipients, firstAmounts);
        vm.expectRevert(abi.encodeWithSelector(DirectBatchPayout.BatchAlreadyExecuted.selector, firstBatchId));
        vm.prank(OPERATOR);
        payout.pushBatch(tokenIndex + 1, address(token), firstRecipients, firstAmounts);
    }

    function _entitlements(uint256 actualOutput)
        private
        view
        returns (uint256[] memory entitlements, uint256 distributed)
    {
        entitlements = new uint256[](HOLDER_COUNT);
        for (uint256 holderIndex; holderIndex < HOLDER_COUNT; ++holderIndex) {
            uint256 amount = actualOutput * weights[holderIndex] / eligibleSupply;
            assertGt(amount, 0, "fixture must produce a positive entitlement for every holder");
            entitlements[holderIndex] = amount;
            distributed += amount;
        }
    }

    function _pushAll(uint256 cycleId, MockERC20 token, uint256[] memory entitlements)
        private
        returns (uint256 batchCount, uint256 measuredGas)
    {
        for (uint256 offset; offset < HOLDER_COUNT; offset += payout.MAX_RECIPIENTS()) {
            (address[] memory recipients, uint256[] memory amounts) = _batch(entitlements, offset);
            uint256 gasBefore = gasleft();
            vm.prank(OPERATOR);
            payout.pushBatch(cycleId, address(token), recipients, amounts);
            uint256 gasUsed = gasBefore - gasleft();
            assertLt(gasUsed, MAX_BATCH_GAS, "bounded payout batch exceeded the operational gas ceiling");
            measuredGas += gasUsed;
            ++batchCount;
        }
    }

    function _batch(uint256[] memory entitlements, uint256 offset)
        private
        view
        returns (address[] memory recipients, uint256[] memory amounts)
    {
        uint256 count = HOLDER_COUNT - offset;
        if (count > payout.MAX_RECIPIENTS()) count = payout.MAX_RECIPIENTS();
        recipients = new address[](count);
        amounts = new uint256[](count);
        for (uint256 index; index < count; ++index) {
            recipients[index] = holders[offset + index];
            amounts[index] = entitlements[offset + index];
        }
    }
}
