// SPDX-License-Identifier: MIT
pragma solidity 0.8.26;

/// @notice Explicitly testnet-only call relay for the Robinhood 46630 rehearsal.
/// @dev It lets one dedicated faucet-funded wallet exercise distinct immutable
///      production roles without adding more private keys. Never use this relay
///      in a Mainnet deployment or as a production role.
contract ControlledTestnetActor {
    address public controller;

    error OnlyController();
    error InvalidTarget();
    error CallFailed(bytes reason);

    constructor(address controller_) {
        if (controller_ == address(0)) revert OnlyController();
        controller = controller_;
    }

    receive() external payable {}

    /// @notice Accepts fresh faucet ETH and/or reuses ETH returned to this actor.
    function execute(address target, uint256 value, bytes calldata data)
        external
        payable
        returns (bytes memory result)
    {
        if (msg.sender != controller) revert OnlyController();
        if (target == address(0) || target == address(this) || value > address(this).balance) {
            revert InvalidTarget();
        }
        (bool ok, bytes memory returned) = target.call{value: value}(data);
        if (!ok) revert CallFailed(returned);
        return returned;
    }
}
