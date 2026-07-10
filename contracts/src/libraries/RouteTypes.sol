// SPDX-License-Identifier: MIT
pragma solidity 0.8.26;

/// @notice Canonical representation of the five immutable Phase-0 swap routes.
library RouteTypes {
    bytes32 internal constant ROUTE_SET_TYPEHASH = keccak256("mETF.RouteSet.v2");

    enum Venue {
        None,
        V2,
        V3
    }

    struct Route {
        Venue venue;
        address pool;
        uint24 fee;
        bytes32 poolCodehash;
    }

    struct Domain {
        uint256 chainId;
        address router;
        address vault;
        address metf;
        address feeCollector;
        address weth;
        address v2Router;
        address v2Factory;
        address v3Router;
        address v3Factory;
        address genesisEscrow;
        address liquiditySeedEscrow;
        bytes32 infrastructureCommitment;
    }

    function hash(Domain memory domain, address[5] memory basket, Route[5] memory routes)
        internal
        pure
        returns (bytes32)
    {
        return keccak256(abi.encode(ROUTE_SET_TYPEHASH, domain, basket, routes));
    }
}
