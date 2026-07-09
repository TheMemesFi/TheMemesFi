// SPDX-License-Identifier: MIT
pragma solidity 0.8.26;

import {IERC721Receiver} from "@openzeppelin/contracts/token/ERC721/IERC721Receiver.sol";

/// @title LiquidityLock
/// @notice Permanently receives the single canonical launch-position NFT.
/// @dev There is intentionally no owner, approval, transfer, collect or rescue path.
contract LiquidityLock is IERC721Receiver {
    address public immutable positionManager;
    address public immutable seedEscrow;

    uint256 public lockedTokenId;
    bool private _positionLocked;

    error ZeroAddress();
    error OnlyPositionManager();
    error InvalidSeedTransfer();
    error PositionAlreadyLocked();

    constructor(address positionManager_, address seedEscrow_) {
        if (positionManager_ == address(0) || seedEscrow_ == address(0)) revert ZeroAddress();
        positionManager = positionManager_;
        seedEscrow = seedEscrow_;
    }

    function onERC721Received(address operator, address from, uint256 tokenId, bytes calldata)
        external
        returns (bytes4)
    {
        if (msg.sender != positionManager) revert OnlyPositionManager();
        if (operator != seedEscrow || from != seedEscrow) revert InvalidSeedTransfer();
        if (_positionLocked) revert PositionAlreadyLocked();

        _positionLocked = true;
        lockedTokenId = tokenId;
        return IERC721Receiver.onERC721Received.selector;
    }
}
