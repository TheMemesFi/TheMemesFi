// SPDX-License-Identifier: MIT
pragma solidity 0.8.26;

import {StdInvariant} from "forge-std/StdInvariant.sol";
import {Test} from "forge-std/Test.sol";

import {DirectBatchPayout} from "../src/DirectBatchPayout.sol";
import {MockERC20} from "./mocks/TokenMocks.sol";

contract DirectBatchPayoutHandler {
    uint256 public constant INITIAL_FUNDS = type(uint128).max;
    uint256 private constant HOLDER_COUNT = 8;
    uint256 private constant MAX_ACTION_AMOUNT = 1 ether;

    DirectBatchPayout public immutable payout;
    MockERC20 public immutable token;

    uint256 public nextCycleId = 1;
    uint256 public ghostSuccessfulBatches;
    uint256 public ghostPushedTotal;
    uint256 public ghostReplayAttempts;
    uint256 public ghostInvalidAttempts;
    bool public ghostExecutionViolation;
    bool public ghostReplayViolation;

    uint256 private _lastCycleId;
    address[] private _lastRecipients;
    uint256[] private _lastAmounts;

    constructor(DirectBatchPayout payout_, MockERC20 token_) {
        payout = payout_;
        token = token_;
        token_.approve(address(payout_), INITIAL_FUNDS);
    }

    function pushFresh(uint8 rawCount, uint96 rawAmount) external {
        uint256 count = uint256(rawCount) % HOLDER_COUNT + 1;
        uint256 amount = uint256(rawAmount) % MAX_ACTION_AMOUNT + 1;
        uint256 cycleId = nextCycleId++;
        (address[] memory recipients, uint256[] memory amounts) = _payload(count, amount, false);
        bytes32 batchId = payout.computeBatchId(address(this), cycleId, address(token), recipients, amounts);
        bool executedBefore = payout.executedBatch(batchId);
        uint256 balanceBefore = _sumBalances(recipients);

        (bool success,) = address(payout)
            .call(abi.encodeCall(DirectBatchPayout.pushBatch, (cycleId, address(token), recipients, amounts)));

        uint256 balanceAfter = _sumBalances(recipients);
        bool executedAfter = payout.executedBatch(batchId);
        uint256 expectedTotal = count * amount;
        if (
            executedBefore || !success || !executedAfter || balanceAfter < balanceBefore
                || balanceAfter - balanceBefore != expectedTotal
        ) {
            ghostExecutionViolation = true;
            return;
        }

        ghostSuccessfulBatches += 1;
        ghostPushedTotal += expectedTotal;
        _remember(cycleId, recipients, amounts);
    }

    function replayLast() external {
        if (_lastCycleId == 0) return;
        ++ghostReplayAttempts;

        bytes32 batchId =
            payout.computeBatchId(address(this), _lastCycleId, address(token), _lastRecipients, _lastAmounts);
        uint256 balanceBefore = totalRecipientBalances();
        (bool success,) = address(payout)
            .call(
                abi.encodeCall(
                    DirectBatchPayout.pushBatch, (_lastCycleId, address(token), _lastRecipients, _lastAmounts)
                )
            );
        uint256 balanceAfter = totalRecipientBalances();

        if (success || !payout.executedBatch(batchId) || balanceAfter != balanceBefore) {
            ghostReplayViolation = true;
        }
    }

    function attemptInvalid(uint8 rawKind, uint96 rawAmount) external {
        ++ghostInvalidAttempts;
        uint256 kind = uint256(rawKind) % 3;
        uint256 amount = uint256(rawAmount) % MAX_ACTION_AMOUNT + 1;
        uint256 cycleId = kind == 0 ? 0 : nextCycleId++;
        (address[] memory recipients, uint256[] memory amounts) = _payload(2, amount, kind == 1);
        if (kind == 2) amounts[0] = 0;

        bytes32 batchId = payout.computeBatchId(address(this), cycleId, address(token), recipients, amounts);
        bool executedBefore = payout.executedBatch(batchId);
        uint256 balanceBefore = totalRecipientBalances();
        (bool success,) = address(payout)
            .call(abi.encodeCall(DirectBatchPayout.pushBatch, (cycleId, address(token), recipients, amounts)));
        uint256 balanceAfter = totalRecipientBalances();

        if (success || executedBefore || payout.executedBatch(batchId) || balanceAfter != balanceBefore) {
            ghostExecutionViolation = true;
        }
    }

    function totalRecipientBalances() public view returns (uint256 total) {
        for (uint256 i; i < HOLDER_COUNT; ++i) {
            // forge-lint: disable-next-line(unsafe-typecast)
            total += token.balanceOf(address(uint160(0x1000 + i)));
        }
    }

    function _payload(uint256 count, uint256 amount, bool descending)
        private
        pure
        returns (address[] memory recipients, uint256[] memory amounts)
    {
        recipients = new address[](count);
        amounts = new uint256[](count);
        for (uint256 i; i < count; ++i) {
            uint256 index = descending ? count - 1 - i : i;
            // forge-lint: disable-next-line(unsafe-typecast)
            recipients[i] = address(uint160(0x1000 + index));
            amounts[i] = amount;
        }
    }

    function _sumBalances(address[] memory recipients) private view returns (uint256 total) {
        for (uint256 i; i < recipients.length; ++i) {
            total += token.balanceOf(recipients[i]);
        }
    }

    function _remember(uint256 cycleId, address[] memory recipients, uint256[] memory amounts) private {
        _lastCycleId = cycleId;
        delete _lastRecipients;
        delete _lastAmounts;
        for (uint256 i; i < recipients.length; ++i) {
            _lastRecipients.push(recipients[i]);
            _lastAmounts.push(amounts[i]);
        }
    }
}

contract DirectBatchPayoutInvariantTest is StdInvariant, Test {
    DirectBatchPayout private payout;
    MockERC20 private token;
    DirectBatchPayoutHandler private handler;

    function setUp() public {
        payout = new DirectBatchPayout();
        token = new MockERC20();
        handler = new DirectBatchPayoutHandler(payout, token);
        token.mint(address(handler), handler.INITIAL_FUNDS());

        bytes4[] memory selectors = new bytes4[](3);
        selectors[0] = handler.pushFresh.selector;
        selectors[1] = handler.replayLast.selector;
        selectors[2] = handler.attemptInvalid.selector;
        targetSelector(FuzzSelector({addr: address(handler), selectors: selectors}));
        targetContract(address(handler));
    }

    function invariant_exactBatchNeverPaysTwice() public view {
        assertFalse(handler.ghostReplayViolation());
    }

    function invariant_executedTransitionRequiresSuccessfulExactTransfer() public view {
        assertFalse(handler.ghostExecutionViolation());
        assertEq(handler.totalRecipientBalances(), handler.ghostPushedTotal());
    }

    function invariant_payoutContractNeverCustodiesAssets() public view {
        assertEq(token.balanceOf(address(payout)), 0);
        assertEq(address(payout).balance, 0);
    }

    function invariant_recipientDeltasNeverExceedApprovedOrPushedTotals() public view {
        uint256 pushed = handler.ghostPushedTotal();
        uint256 received = handler.totalRecipientBalances();
        assertLe(received, pushed);
        assertLe(pushed, handler.INITIAL_FUNDS());
        assertEq(token.allowance(address(handler), address(payout)) + pushed, handler.INITIAL_FUNDS());
        assertEq(token.balanceOf(address(handler)) + pushed, handler.INITIAL_FUNDS());
    }
}
