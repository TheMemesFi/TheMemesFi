// SPDX-License-Identifier: MIT
pragma solidity 0.8.26;

import {DeploySystem} from "./DeploySystem.s.sol";

/// @notice Task-10 testnet preparation is also dry-run only. The separately gated
///         Task-18 rehearsal owns any eventual Testnet broadcast.
contract DeployTestnet is DeploySystem {
    function run() external returns (Result memory result) {
        (, result) = _dryRun(46_630);
    }
}
