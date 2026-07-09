// SPDX-License-Identifier: MIT
pragma solidity 0.8.26;

/// @notice ERC-20 transfers whose accounting is derived only from observed balance deltas.
/// @dev Return data is retained as a diagnostic signal, never as proof that value moved.
library MeasuredTransfer {
    uint256 internal constant BALANCE_OF_GAS = 50_000;
    uint256 internal constant TRANSFER_GAS = 200_000;
    uint256 internal constant TRANSFER_FROM_GAS = 250_000;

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
    error BalanceQueryFailed();
    error TokenCallFailed();

    function tryBalanceOf(address token, address account) internal view returns (bool queryable, uint256 value) {
        uint256 returnSize;
        assembly ("memory-safe") {
            let ptr := mload(0x40)
            mstore(ptr, shl(224, 0x70a08231))
            mstore(add(ptr, 0x04), account)
            let out := add(ptr, 0x40)
            mstore(out, 0)
            queryable := staticcall(BALANCE_OF_GAS, token, ptr, 0x24, out, 0x20)
            returnSize := returndatasize()
            value := mload(out)
            mstore(0x40, add(ptr, 0x80))
        }
        queryable = queryable && returnSize == 32;
    }

    function balanceOf(address token, address account) internal view returns (uint256 value) {
        (bool queryable, uint256 measured) = tryBalanceOf(token, account);
        if (!queryable) revert BalanceQueryFailed();
        return measured;
    }

    function pull(address token, address from, uint256 requested) internal returns (PullResult memory result) {
        uint256 senderBefore = balanceOf(token, from);
        uint256 vaultBefore = balanceOf(token, address(this));
        (bool success, uint256 returnSize, uint256 returnWord) =
            _callTransferFrom(token, from, address(this), requested);
        if (!success) revert TokenCallFailed();
        uint256 senderAfter = balanceOf(token, from);
        uint256 vaultAfter = balanceOf(token, address(this));

        if (senderAfter > senderBefore || vaultAfter < vaultBefore) revert InvalidBalanceDirection();
        result.senderDebit = senderBefore - senderAfter;
        result.received = vaultAfter - vaultBefore;
        result.syntacticallyAccepted = _isSyntacticallyAccepted(returnSize, returnWord);
        if (
            result.received == 0 || result.senderDebit == 0 || result.received > result.senderDebit
                || result.senderDebit > requested
        ) revert InvalidPull();
    }

    function push(address token, address receiver, uint256 requested) internal returns (PushResult memory result) {
        uint256 sourceBefore = balanceOf(token, address(this));
        uint256 receiverBefore = balanceOf(token, receiver);
        (bool success, uint256 returnSize, uint256 returnWord) = _callTransfer(token, receiver, requested);
        if (!success) revert TokenCallFailed();
        uint256 sourceAfter = balanceOf(token, address(this));
        uint256 receiverAfter = balanceOf(token, receiver);

        if (sourceAfter > sourceBefore || receiverAfter < receiverBefore) revert InvalidBalanceDirection();

        result.debit = sourceBefore - sourceAfter;
        result.credit = receiverAfter - receiverBefore;
        result.syntacticallyAccepted = _isSyntacticallyAccepted(returnSize, returnWord);

        if (result.debit > requested) revert ExcessiveDebit();
        if (result.credit > result.debit) revert InvalidBalanceDirection();
    }

    function _callTransfer(address token, address receiver, uint256 requested)
        private
        returns (bool success, uint256 returnSize, uint256 returnWord)
    {
        assembly ("memory-safe") {
            let ptr := mload(0x40)
            mstore(ptr, shl(224, 0xa9059cbb))
            mstore(add(ptr, 0x04), receiver)
            mstore(add(ptr, 0x24), requested)
            let out := add(ptr, 0x60)
            mstore(out, 0)
            success := call(TRANSFER_GAS, token, 0, ptr, 0x44, out, 0x20)
            returnSize := returndatasize()
            returnWord := mload(out)
            mstore(0x40, add(ptr, 0xa0))
        }
    }

    function _callTransferFrom(address token, address from, address receiver, uint256 requested)
        private
        returns (bool success, uint256 returnSize, uint256 returnWord)
    {
        assembly ("memory-safe") {
            let ptr := mload(0x40)
            mstore(ptr, shl(224, 0x23b872dd))
            mstore(add(ptr, 0x04), from)
            mstore(add(ptr, 0x24), receiver)
            mstore(add(ptr, 0x44), requested)
            let out := add(ptr, 0x80)
            mstore(out, 0)
            success := call(TRANSFER_FROM_GAS, token, 0, ptr, 0x64, out, 0x20)
            returnSize := returndatasize()
            returnWord := mload(out)
            mstore(0x40, add(ptr, 0xc0))
        }
    }

    function _isSyntacticallyAccepted(uint256 returnSize, uint256 returnWord) private pure returns (bool) {
        if (returnSize == 0) return true;
        return returnSize == 32 && returnWord == 1;
    }
}
