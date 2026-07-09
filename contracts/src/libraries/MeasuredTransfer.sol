// SPDX-License-Identifier: MIT
pragma solidity 0.8.26;

import {IERC20} from "@openzeppelin/contracts/token/ERC20/IERC20.sol";

/// @notice ERC-20 transfers whose accounting is derived only from observed balance deltas.
/// @dev Return data is retained as a diagnostic signal, never as proof that value moved.
library MeasuredTransfer {
    struct PullResult {
        uint256 senderDebit;
        uint256 received;
        bool syntacticallyAccepted;
    }

    struct PushResult {
        uint256 debit;
        uint256 credit;
        bool syntacticallyAccepted;
    }

    error InvalidBalanceDirection();
    error InvalidPull();
    error ExcessiveDebit();

    function pull(address token, address from, uint256 requested) internal returns (PullResult memory result) {
        uint256 senderBefore = IERC20(token).balanceOf(from);
        uint256 vaultBefore = IERC20(token).balanceOf(address(this));
        (bool success, bytes memory returnData) =
            token.call(abi.encodeCall(IERC20.transferFrom, (from, address(this), requested)));
        uint256 senderAfter = IERC20(token).balanceOf(from);
        uint256 vaultAfter = IERC20(token).balanceOf(address(this));

        if (senderAfter > senderBefore || vaultAfter < vaultBefore) revert InvalidBalanceDirection();
        result.senderDebit = senderBefore - senderAfter;
        result.received = vaultAfter - vaultBefore;
        result.syntacticallyAccepted = _isSyntacticallyAccepted(success, returnData);
        if (
            result.received == 0 || result.senderDebit == 0 || result.received > result.senderDebit
                || result.senderDebit > requested
        ) revert InvalidPull();
    }

    function push(address token, address receiver, uint256 requested) internal returns (PushResult memory result) {
        uint256 sourceBefore = IERC20(token).balanceOf(address(this));
        uint256 receiverBefore = IERC20(token).balanceOf(receiver);
        (bool success, bytes memory returnData) = token.call(abi.encodeCall(IERC20.transfer, (receiver, requested)));
        uint256 sourceAfter = IERC20(token).balanceOf(address(this));
        uint256 receiverAfter = IERC20(token).balanceOf(receiver);

        if (sourceAfter > sourceBefore || receiverAfter < receiverBefore) revert InvalidBalanceDirection();

        result.debit = sourceBefore - sourceAfter;
        result.credit = receiverAfter - receiverBefore;
        result.syntacticallyAccepted = _isSyntacticallyAccepted(success, returnData);

        if (result.debit > requested) revert ExcessiveDebit();
        if (result.credit > result.debit) revert InvalidBalanceDirection();
    }

    function _isSyntacticallyAccepted(bool success, bytes memory returnData) private pure returns (bool) {
        if (!success) return false;
        if (returnData.length == 0) return true;
        if (returnData.length != 32) return false;

        uint256 word;
        assembly ("memory-safe") {
            word := mload(add(returnData, 0x20))
        }
        return word == 1;
    }
}
