// SPDX-License-Identifier: MIT
pragma solidity 0.8.26;

import {DeploySystem} from "./DeploySystem.s.sol";

/// @notice Mainnet is preparation-only. This script contains no broadcast cheatcode,
///         no key read and no path that can submit a transaction.
contract DeployMainnet is DeploySystem {
    function run() external returns (Result memory result) {
        (, result) = _dryRun(4_663);
    }
}
