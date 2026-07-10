// SPDX-License-Identifier: MIT
pragma solidity 0.8.26;

import {CapacityReceipt} from "./CapacityReceipt.sol";
import {V2Twap} from "./V2Twap.sol";
import {V3Twap} from "./V3Twap.sol";

/// @notice Stateless, source-linked verification code kept outside Genesis' EIP-170 runtime.
/// @dev This is a Solidity library, not an upgradeable delegate target: its address is linked
///      into Genesis bytecode and it owns no storage or authority.
library GenesisVerification {
    function authenticate(
        CapacityReceipt.CapacityReceiptData calldata receipt,
        bytes calldata signature,
        CapacityReceipt.StaticRules calldata rules,
        bool nonceAlreadyUsed
    ) external view returns (bytes32 digest) {
        return CapacityReceipt.authenticate(receipt, signature, rules, nonceAlreadyUsed);
    }

    function v2Rate(
        address pool,
        address tokenIn,
        address tokenOut,
        V2Twap.Observation calldata start,
        V2Twap.Observation calldata end
    ) external view returns (uint256 rate) {
        (rate,) = V2Twap.rate(pool, tokenIn, tokenOut, start, end);
    }

    function v3Rate(address pool, address tokenIn, address tokenOut, uint32 endSecondsAgo)
        external
        view
        returns (uint256 rate)
    {
        (rate,) = V3Twap.rate(pool, tokenIn, tokenOut, endSecondsAgo);
    }
}
