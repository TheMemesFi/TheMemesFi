// SPDX-License-Identifier: MIT
pragma solidity 0.8.26;

import {Test} from "forge-std/Test.sol";

import {DirectBatchPayout} from "../src/DirectBatchPayout.sol";
import {
    FalseReturnToken,
    FeeOnTransferToken,
    MalformedReturnToken,
    MockERC20,
    NoReturnToken,
    ReentrantToken,
    RevertingToken,
    SenderFeeToken,
    SelectiveRevertToken
} from "./mocks/TokenMocks.sol";

contract DirectBatchPayoutTest is Test {
    address private constant OPERATOR = address(0xA11CE);
    address private constant HOLDER_A = address(0x1001);
    address private constant HOLDER_B = address(0x1002);
    address private constant HOLDER_C = address(0x1003);

    DirectBatchPayout private payout;
    MockERC20 private token;

    event BatchPushed(
        bytes32 indexed batchId,
        address indexed sender,
        uint256 indexed cycleId,
        address token,
        uint256 recipientCount,
        uint256 totalAmount
    );

    function setUp() public {
        payout = new DirectBatchPayout();
        token = new MockERC20();
        token.mint(OPERATOR, 1_000_000 ether);
        vm.prank(OPERATOR);
        token.approve(address(payout), type(uint256).max);
    }

    function test_pushesExactSortedBatchWithoutCustody() public {
        (address[] memory recipients, uint256[] memory amounts) = _threeHolders();
        bytes32 expectedId = payout.computeBatchId(OPERATOR, 7, address(token), recipients, amounts);

        vm.expectEmit(true, true, true, true, address(payout));
        emit BatchPushed(expectedId, OPERATOR, 7, address(token), 3, 600 ether);
        vm.prank(OPERATOR);
        bytes32 actualId = payout.pushBatch(7, address(token), recipients, amounts);

        assertEq(actualId, expectedId);
        assertTrue(payout.executedBatch(expectedId));
        assertEq(token.balanceOf(HOLDER_A), 100 ether);
        assertEq(token.balanceOf(HOLDER_B), 200 ether);
        assertEq(token.balanceOf(HOLDER_C), 300 ether);
        assertEq(token.balanceOf(address(payout)), 0, "payout contract must never custody the token");
    }

    function test_replayFailsBeforeAnotherTransfer() public {
        (address[] memory recipients, uint256[] memory amounts) = _oneHolder(HOLDER_A, 100 ether);
        vm.prank(OPERATOR);
        bytes32 batchId = payout.pushBatch(1, address(token), recipients, amounts);

        vm.expectRevert(abi.encodeWithSelector(DirectBatchPayout.BatchAlreadyExecuted.selector, batchId));
        vm.prank(OPERATOR);
        payout.pushBatch(1, address(token), recipients, amounts);

        assertEq(token.balanceOf(HOLDER_A), 100 ether);
    }

    function test_domainBindsChainContractSenderCycleTokenAndFullPayload() public {
        (address[] memory recipients, uint256[] memory amounts) = _oneHolder(HOLDER_A, 1 ether);
        bytes32 base = payout.computeBatchId(OPERATOR, 1, address(token), recipients, amounts);

        assertNotEq(base, payout.computeBatchId(address(0xB0B), 1, address(token), recipients, amounts));
        assertNotEq(base, payout.computeBatchId(OPERATOR, 2, address(token), recipients, amounts));
        assertNotEq(base, payout.computeBatchId(OPERATOR, 1, address(0xCAFE), recipients, amounts));

        amounts[0] = 2 ether;
        assertNotEq(base, payout.computeBatchId(OPERATOR, 1, address(token), recipients, amounts));

        amounts[0] = 1 ether;
        vm.chainId(block.chainid + 1);
        assertNotEq(base, payout.computeBatchId(OPERATOR, 1, address(token), recipients, amounts));

        DirectBatchPayout another = new DirectBatchPayout();
        assertNotEq(base, another.computeBatchId(OPERATOR, 1, address(token), recipients, amounts));
    }

    function test_rejectsMalformedBatchShapes() public {
        address[] memory noRecipients = new address[](0);
        uint256[] memory noAmounts = new uint256[](0);
        vm.expectRevert(DirectBatchPayout.ZeroToken.selector);
        payout.pushBatch(1, address(0), noRecipients, noAmounts);

        vm.expectRevert(DirectBatchPayout.EmptyBatch.selector);
        payout.pushBatch(1, address(token), noRecipients, noAmounts);

        address[] memory recipients = new address[](1);
        recipients[0] = HOLDER_A;
        vm.expectRevert(abi.encodeWithSelector(DirectBatchPayout.ArrayLengthMismatch.selector, uint256(1), uint256(0)));
        payout.pushBatch(1, address(token), recipients, noAmounts);

        recipients = new address[](33);
        uint256[] memory amounts = new uint256[](33);
        for (uint256 i; i < 33; ++i) {
            // forge-lint: disable-next-line(unsafe-typecast)
            recipients[i] = address(uint160(0x1000 + i));
            amounts[i] = 1;
        }
        vm.expectRevert(abi.encodeWithSelector(DirectBatchPayout.TooManyRecipients.selector, uint256(33), uint256(32)));
        payout.pushBatch(1, address(token), recipients, amounts);
    }

    function test_rejectsZeroCycleIdAsReservedSentinel() public {
        (address[] memory recipients, uint256[] memory amounts) = _oneHolder(HOLDER_A, 1 ether);

        vm.expectRevert(DirectBatchPayout.ZeroCycleId.selector);
        vm.prank(OPERATOR);
        payout.pushBatch(0, address(token), recipients, amounts);

        bytes32 zeroCycleBatch = payout.computeBatchId(OPERATOR, 0, address(token), recipients, amounts);
        assertFalse(payout.executedBatch(zeroCycleBatch));
        assertEq(token.balanceOf(HOLDER_A), 0);
    }

    function test_rejectsZeroRecipientAndZeroAmount() public {
        address[] memory recipients = new address[](1);
        uint256[] memory amounts = new uint256[](1);
        recipients[0] = address(0);
        amounts[0] = 1;
        vm.expectRevert(abi.encodeWithSelector(DirectBatchPayout.ZeroRecipient.selector, uint256(0)));
        payout.pushBatch(1, address(token), recipients, amounts);

        recipients[0] = HOLDER_A;
        amounts[0] = 0;
        vm.expectRevert(abi.encodeWithSelector(DirectBatchPayout.ZeroAmount.selector, uint256(0)));
        payout.pushBatch(1, address(token), recipients, amounts);
    }

    function test_rejectsPayoutContractAsRecipient() public {
        (address[] memory recipients, uint256[] memory amounts) = _oneHolder(address(payout), 1 ether);
        bytes32 batchId = payout.computeBatchId(OPERATOR, 1, address(token), recipients, amounts);

        vm.expectRevert(abi.encodeWithSelector(DirectBatchPayout.PayoutContractRecipient.selector, uint256(0)));
        vm.prank(OPERATOR);
        payout.pushBatch(1, address(token), recipients, amounts);

        assertFalse(payout.executedBatch(batchId));
        assertEq(token.balanceOf(address(payout)), 0, "payout contract must never receive reward tokens");
        assertEq(token.balanceOf(OPERATOR), 1_000_000 ether);
    }

    function test_rejectsDuplicateAndOutOfOrderRecipients() public {
        address[] memory recipients = new address[](2);
        uint256[] memory amounts = new uint256[](2);
        recipients[0] = HOLDER_A;
        recipients[1] = HOLDER_A;
        amounts[0] = 1;
        amounts[1] = 2;
        vm.expectRevert(
            abi.encodeWithSelector(
                DirectBatchPayout.RecipientsNotStrictlyIncreasing.selector, uint256(1), HOLDER_A, HOLDER_A
            )
        );
        payout.pushBatch(1, address(token), recipients, amounts);

        recipients[0] = HOLDER_B;
        recipients[1] = HOLDER_A;
        vm.expectRevert(
            abi.encodeWithSelector(
                DirectBatchPayout.RecipientsNotStrictlyIncreasing.selector, uint256(1), HOLDER_B, HOLDER_A
            )
        );
        payout.pushBatch(1, address(token), recipients, amounts);
    }

    function test_acceptsStandardNoReturnToken() public {
        NoReturnToken noReturn = new NoReturnToken();
        noReturn.mint(OPERATOR, 100 ether);
        vm.prank(OPERATOR);
        noReturn.approve(address(payout), 100 ether);
        (address[] memory recipients, uint256[] memory amounts) = _oneHolder(HOLDER_A, 100 ether);

        vm.prank(OPERATOR);
        payout.pushBatch(10, address(noReturn), recipients, amounts);

        assertEq(noReturn.balanceOf(HOLDER_A), 100 ether);
        assertEq(noReturn.balanceOf(address(payout)), 0);
    }

    function test_rejectsFalseRevertMalformedAndNonTokenContracts() public {
        (address[] memory recipients, uint256[] memory amounts) = _oneHolder(HOLDER_A, 10 ether);

        FalseReturnToken falseToken = new FalseReturnToken();
        _fundAndApprove(falseToken, 10 ether);
        vm.expectRevert(
            abi.encodeWithSelector(
                DirectBatchPayout.TokenTransferFailed.selector, address(falseToken), OPERATOR, HOLDER_A, 10 ether
            )
        );
        vm.prank(OPERATOR);
        payout.pushBatch(1, address(falseToken), recipients, amounts);

        RevertingToken revertingToken = new RevertingToken();
        _fundAndApprove(revertingToken, 10 ether);
        vm.expectRevert(
            abi.encodeWithSelector(
                DirectBatchPayout.TokenTransferFailed.selector, address(revertingToken), OPERATOR, HOLDER_A, 10 ether
            )
        );
        vm.prank(OPERATOR);
        payout.pushBatch(2, address(revertingToken), recipients, amounts);

        MalformedReturnToken malformedToken = new MalformedReturnToken();
        _fundAndApprove(malformedToken, 10 ether);
        vm.expectRevert(
            abi.encodeWithSelector(
                DirectBatchPayout.TokenTransferFailed.selector, address(malformedToken), OPERATOR, HOLDER_A, 10 ether
            )
        );
        vm.prank(OPERATOR);
        payout.pushBatch(3, address(malformedToken), recipients, amounts);
        assertEq(malformedToken.balanceOf(HOLDER_A), 0, "failed token call must revert its state changes");

        vm.expectRevert(
            abi.encodeWithSelector(DirectBatchPayout.TokenBalanceQueryFailed.selector, address(0xDEAD), OPERATOR)
        );
        vm.prank(OPERATOR);
        payout.pushBatch(4, address(0xDEAD), recipients, amounts);
    }

    function test_rejectsFeeOnTransferAndRollsBackReplayAndBalances() public {
        FeeOnTransferToken feeToken = new FeeOnTransferToken();
        _fundAndApprove(feeToken, 100 ether);
        (address[] memory recipients, uint256[] memory amounts) = _oneHolder(HOLDER_A, 100 ether);
        bytes32 batchId = payout.computeBatchId(OPERATOR, 5, address(feeToken), recipients, amounts);

        vm.expectRevert(
            abi.encodeWithSelector(
                DirectBatchPayout.RecipientBalanceMismatch.selector, address(feeToken), HOLDER_A, 100 ether, 99 ether
            )
        );
        vm.prank(OPERATOR);
        payout.pushBatch(5, address(feeToken), recipients, amounts);

        assertFalse(payout.executedBatch(batchId));
        assertEq(feeToken.balanceOf(OPERATOR), 100 ether);
        assertEq(feeToken.balanceOf(HOLDER_A), 0);
    }

    function test_rejectsSenderFeeEvenWhenRecipientReceivesExactAmount() public {
        SenderFeeToken senderFeeToken = new SenderFeeToken();
        senderFeeToken.mint(OPERATOR, 101 ether);
        vm.prank(OPERATOR);
        senderFeeToken.approve(address(payout), 100 ether);
        (address[] memory recipients, uint256[] memory amounts) = _oneHolder(HOLDER_A, 100 ether);
        bytes32 batchId = payout.computeBatchId(OPERATOR, 6, address(senderFeeToken), recipients, amounts);

        vm.expectRevert(
            abi.encodeWithSelector(
                DirectBatchPayout.SenderBalanceMismatch.selector,
                address(senderFeeToken),
                OPERATOR,
                100 ether,
                101 ether
            )
        );
        vm.prank(OPERATOR);
        payout.pushBatch(6, address(senderFeeToken), recipients, amounts);

        assertFalse(payout.executedBatch(batchId));
        assertEq(senderFeeToken.balanceOf(OPERATOR), 101 ether);
        assertEq(senderFeeToken.balanceOf(HOLDER_A), 0);
        assertEq(senderFeeToken.totalSupply(), 101 ether);
    }

    function test_secondRecipientFailureRollsBackEntireBatch() public {
        SelectiveRevertToken selective = new SelectiveRevertToken();
        selective.setBlockedRecipient(HOLDER_B);
        _fundAndApprove(selective, 300 ether);
        address[] memory recipients = new address[](2);
        recipients[0] = HOLDER_A;
        recipients[1] = HOLDER_B;
        uint256[] memory amounts = new uint256[](2);
        amounts[0] = 100 ether;
        amounts[1] = 200 ether;
        bytes32 batchId = payout.computeBatchId(OPERATOR, 8, address(selective), recipients, amounts);

        vm.expectRevert(
            abi.encodeWithSelector(
                DirectBatchPayout.TokenTransferFailed.selector, address(selective), OPERATOR, HOLDER_B, 200 ether
            )
        );
        vm.prank(OPERATOR);
        payout.pushBatch(8, address(selective), recipients, amounts);

        assertFalse(payout.executedBatch(batchId));
        assertEq(selective.balanceOf(HOLDER_A), 0);
        assertEq(selective.balanceOf(HOLDER_B), 0);
        assertEq(selective.balanceOf(OPERATOR), 300 ether);
    }

    function test_reentrancyAttemptIsBlockedWhileOuterPushSucceeds() public {
        ReentrantToken reentrant = new ReentrantToken();
        reentrant.setPayout(address(payout));
        _fundAndApprove(reentrant, 100 ether);
        (address[] memory recipients, uint256[] memory amounts) = _oneHolder(HOLDER_A, 100 ether);

        vm.prank(OPERATOR);
        payout.pushBatch(22, address(reentrant), recipients, amounts);

        assertTrue(reentrant.callbackAttempted());
        assertFalse(reentrant.callbackSucceeded());
        assertEq(reentrant.balanceOf(HOLDER_A), 100 ether);
    }

    function test_allowanceCanOnlyPullFromCurrentCallerAndDropsByExactTotal() public {
        MockERC20 finiteToken = new MockERC20();
        finiteToken.mint(OPERATOR, 600 ether);
        vm.prank(OPERATOR);
        finiteToken.approve(address(payout), 600 ether);
        (address[] memory recipients, uint256[] memory amounts) = _threeHolders();

        address attacker = address(0xBAD);
        vm.expectRevert(
            abi.encodeWithSelector(
                DirectBatchPayout.TokenTransferFailed.selector, address(finiteToken), attacker, HOLDER_A, 100 ether
            )
        );
        vm.prank(attacker);
        payout.pushBatch(1, address(finiteToken), recipients, amounts);
        assertEq(finiteToken.balanceOf(OPERATOR), 600 ether, "attacker cannot spend operator allowance");
        assertEq(finiteToken.allowance(OPERATOR, address(payout)), 600 ether);

        vm.prank(OPERATOR);
        payout.pushBatch(1, address(finiteToken), recipients, amounts);
        assertEq(finiteToken.allowance(OPERATOR, address(payout)), 0);
        assertEq(finiteToken.balanceOf(address(payout)), 0);
    }

    function test_contractHasNoNativeReceiveOrAssetRecoverySurface() public {
        (bool sent,) = address(payout).call{value: 1}("");
        assertFalse(sent);
        assertEq(address(payout).balance, 0);

        bytes memory code = address(payout).code;
        assertGt(code.length, 0);
        assertEq(token.balanceOf(address(payout)), 0);
    }

    function test_full32RecipientBatchStaysBelowGasCeiling() public {
        uint256 count = payout.MAX_RECIPIENTS();
        uint256 amount = 1 ether;
        MockERC20 gasToken = new MockERC20();
        gasToken.mint(OPERATOR, count * amount);
        vm.prank(OPERATOR);
        gasToken.approve(address(payout), count * amount);

        address[] memory recipients = new address[](count);
        uint256[] memory amounts = new uint256[](count);
        for (uint256 i; i < count; ++i) {
            // forge-lint: disable-next-line(unsafe-typecast)
            recipients[i] = address(uint160(0x2000 + i));
            amounts[i] = amount;
        }

        vm.prank(OPERATOR);
        uint256 gasBefore = gasleft();
        payout.pushBatch(32, address(gasToken), recipients, amounts);
        uint256 gasUsed = gasBefore - gasleft();

        emit log_named_uint("full 32-recipient push gas", gasUsed);
        assertLt(gasUsed, 1_200_000, "full 32-recipient batch exceeds the operational gas ceiling");
        assertEq(gasToken.balanceOf(address(payout)), 0);
    }

    function testFuzz_pushesAnyBoundedSortedBatch(uint8 rawCount, uint96 rawAmount, uint64 rawStart) public {
        uint256 count = bound(uint256(rawCount), 1, payout.MAX_RECIPIENTS());
        uint256 amount = bound(uint256(rawAmount), 1, type(uint96).max);
        uint256 start = bound(uint256(rawStart), 1, type(uint64).max - count);

        MockERC20 fuzzToken = new MockERC20();
        uint256 total = count * amount;
        fuzzToken.mint(OPERATOR, total);
        vm.prank(OPERATOR);
        fuzzToken.approve(address(payout), total);

        address[] memory recipients = new address[](count);
        uint256[] memory amounts = new uint256[](count);
        for (uint256 i; i < count; ++i) {
            // Safe: start is uint64 and count is at most 32.
            // forge-lint: disable-next-line(unsafe-typecast)
            recipients[i] = address(uint160(0x100000 + start + i));
            amounts[i] = amount;
        }

        vm.prank(OPERATOR);
        bytes32 batchId = payout.pushBatch(77, address(fuzzToken), recipients, amounts);

        assertTrue(payout.executedBatch(batchId));
        assertEq(fuzzToken.balanceOf(OPERATOR), 0);
        assertEq(fuzzToken.balanceOf(address(payout)), 0);
        for (uint256 i; i < count; ++i) {
            assertEq(fuzzToken.balanceOf(recipients[i]), amount);
        }
    }

    function testFuzz_differentValidPayloadsHaveDifferentReplayKeys(uint96 amountA, uint96 amountB) public view {
        vm.assume(amountA != amountB);
        vm.assume(amountA != 0 && amountB != 0);
        (address[] memory recipients, uint256[] memory amounts) = _oneHolder(HOLDER_A, amountA);
        bytes32 first = payout.computeBatchId(OPERATOR, 1, address(token), recipients, amounts);
        amounts[0] = amountB;
        bytes32 second = payout.computeBatchId(OPERATOR, 1, address(token), recipients, amounts);
        assertNotEq(first, second);
    }

    function _fundAndApprove(MockERC20 target, uint256 amount) private {
        target.mint(OPERATOR, amount);
        vm.prank(OPERATOR);
        target.approve(address(payout), amount);
    }

    function _oneHolder(address holder, uint256 amount)
        private
        pure
        returns (address[] memory recipients, uint256[] memory amounts)
    {
        recipients = new address[](1);
        amounts = new uint256[](1);
        recipients[0] = holder;
        amounts[0] = amount;
    }

    function _threeHolders() private pure returns (address[] memory recipients, uint256[] memory amounts) {
        recipients = new address[](3);
        amounts = new uint256[](3);
        recipients[0] = HOLDER_A;
        recipients[1] = HOLDER_B;
        recipients[2] = HOLDER_C;
        amounts[0] = 100 ether;
        amounts[1] = 200 ether;
        amounts[2] = 300 ether;
    }
}
