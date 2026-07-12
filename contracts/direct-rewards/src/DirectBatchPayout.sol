// SPDX-License-Identifier: MIT
pragma solidity 0.8.26;

/// @title DirectBatchPayout
/// @notice Bounded, non-custodial ERC-20 pushes from the caller to sorted recipients.
/// @dev There is deliberately no owner, admin, proxy, arbitrary call, rescue or sweep.
contract DirectBatchPayout {
    uint256 public constant MAX_RECIPIENTS = 32;

    mapping(bytes32 batchId => bool executed) public executedBatch;

    uint256 private _reentrancyStatus = 1;

    error Reentrancy();
    error ZeroCycleId();
    error ZeroToken();
    error EmptyBatch();
    error ArrayLengthMismatch(uint256 recipientsLength, uint256 amountsLength);
    error TooManyRecipients(uint256 count, uint256 maximum);
    error ZeroRecipient(uint256 index);
    error PayoutContractRecipient(uint256 index);
    error ZeroAmount(uint256 index);
    error RecipientsNotStrictlyIncreasing(uint256 index, address previous, address current);
    error BatchAlreadyExecuted(bytes32 batchId);
    error TokenBalanceQueryFailed(address token, address account);
    error TokenTransferFailed(address token, address sender, address recipient, uint256 amount);
    error RecipientBalanceMismatch(address token, address recipient, uint256 expected, uint256 actual);
    error SenderBalanceMismatch(address token, address sender, uint256 expected, uint256 actual);

    event BatchPushed(
        bytes32 indexed batchId,
        address indexed sender,
        uint256 indexed cycleId,
        address token,
        uint256 recipientCount,
        uint256 totalAmount
    );

    modifier nonReentrant() {
        if (_reentrancyStatus != 1) revert Reentrancy();
        _reentrancyStatus = 2;
        _;
        _reentrancyStatus = 1;
    }

    /// @notice Pushes one reward token directly from the caller to at most 32 holders.
    /// @dev Recipients must be unique and sorted by ascending numeric address.
    function pushBatch(uint256 cycleId, address token, address[] calldata recipients, uint256[] calldata amounts)
        external
        nonReentrant
        returns (bytes32 batchId)
    {
        if (cycleId == 0) revert ZeroCycleId();
        uint256 totalAmount = _validate(token, recipients, amounts);

        batchId = computeBatchId(msg.sender, cycleId, token, recipients, amounts);
        if (executedBatch[batchId]) revert BatchAlreadyExecuted(batchId);

        // Effects precede all token interactions. A later revert rolls this write back.
        executedBatch[batchId] = true;

        uint256 senderBalanceBefore = _balanceOf(token, msg.sender);
        uint256 count = recipients.length;
        for (uint256 i; i < count; ++i) {
            address recipient = recipients[i];
            uint256 amount = amounts[i];
            uint256 balanceBefore = _balanceOf(token, recipient);

            _safeTransferFrom(token, msg.sender, recipient, amount);

            uint256 balanceAfter = _balanceOf(token, recipient);
            uint256 actualDelta = balanceAfter >= balanceBefore ? balanceAfter - balanceBefore : 0;
            if (actualDelta != amount) {
                revert RecipientBalanceMismatch(token, recipient, amount, actualDelta);
            }
        }

        uint256 senderBalanceAfter = _balanceOf(token, msg.sender);
        uint256 actualSenderDelta =
            senderBalanceBefore >= senderBalanceAfter ? senderBalanceBefore - senderBalanceAfter : 0;
        if (actualSenderDelta != totalAmount) {
            revert SenderBalanceMismatch(token, msg.sender, totalAmount, actualSenderDelta);
        }

        emit BatchPushed(batchId, msg.sender, cycleId, token, count, totalAmount);
    }

    /// @notice Reproduces the exact domain-separated replay key used by `pushBatch`.
    function computeBatchId(
        address sender,
        uint256 cycleId,
        address token,
        address[] calldata recipients,
        uint256[] calldata amounts
    ) public view returns (bytes32) {
        return keccak256(abi.encode(block.chainid, address(this), sender, cycleId, token, recipients, amounts));
    }

    function _validate(address token, address[] calldata recipients, uint256[] calldata amounts)
        private
        view
        returns (uint256 totalAmount)
    {
        if (token == address(0)) revert ZeroToken();

        uint256 count = recipients.length;
        if (count == 0) revert EmptyBatch();
        if (count != amounts.length) revert ArrayLengthMismatch(count, amounts.length);
        if (count > MAX_RECIPIENTS) revert TooManyRecipients(count, MAX_RECIPIENTS);

        address previous;
        for (uint256 i; i < count; ++i) {
            address recipient = recipients[i];
            if (recipient == address(0)) revert ZeroRecipient(i);
            if (recipient == address(this)) revert PayoutContractRecipient(i);
            if (amounts[i] == 0) revert ZeroAmount(i);
            if (i != 0 && uint160(recipient) <= uint160(previous)) {
                revert RecipientsNotStrictlyIncreasing(i, previous, recipient);
            }
            previous = recipient;
            totalAmount += amounts[i];
        }
    }

    function _balanceOf(address token, address account) private view returns (uint256 value) {
        bool success;
        uint256 returnSize;
        uint256 selector = 0x70a08231; // balanceOf(address)
        assembly ("memory-safe") {
            let pointer := mload(0x40)
            mstore(pointer, shl(224, selector))
            mstore(add(pointer, 4), account)
            success := staticcall(gas(), token, pointer, 36, pointer, 32)
            returnSize := returndatasize()
            value := mload(pointer)
        }
        if (!success || returnSize < 32) revert TokenBalanceQueryFailed(token, account);
    }

    function _safeTransferFrom(address token, address sender, address recipient, uint256 amount) private {
        bool success;
        uint256 returnSize;
        uint256 returnValue;
        uint256 selector = 0x23b872dd; // transferFrom(address,address,uint256)
        assembly ("memory-safe") {
            let pointer := mload(0x40)
            mstore(pointer, shl(224, selector))
            mstore(add(pointer, 4), sender)
            mstore(add(pointer, 36), recipient)
            mstore(add(pointer, 68), amount)
            success := call(gas(), token, 0, pointer, 100, pointer, 32)
            returnSize := returndatasize()
            returnValue := mload(pointer)
        }

        // A successful no-return call is accepted. Any returned value must be one ABI word equal to true.
        if (!success || (returnSize != 0 && (returnSize < 32 || returnValue != 1))) {
            revert TokenTransferFailed(token, sender, recipient, amount);
        }
    }
}
