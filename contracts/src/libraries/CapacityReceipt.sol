// SPDX-License-Identifier: MIT
pragma solidity 0.8.26;

import {ECDSA} from "@openzeppelin/contracts/utils/cryptography/ECDSA.sol";

/// @notice Hashing and fail-closed validation for the short-lived Genesis capacity receipt.
library CapacityReceipt {
    uint256 internal constant MAX_RECEIPT_AGE = 1 hours;

    bytes32 internal constant CAPACITY_RECEIPT_TYPEHASH = keccak256(
        "CapacityReceiptData(uint256 chainId,address genesis,bytes32 routesHash,bytes32 seedConfigHash,uint256 snapshotBlock,uint256 snapshotTimestamp,uint256 cap,uint256 founderNotional,uint256 expiresAt,uint256 nonce)"
    );
    bytes32 internal constant EIP712_DOMAIN_TYPEHASH =
        keccak256("EIP712Domain(string name,string version,uint256 chainId,address verifyingContract)");
    bytes32 internal constant NAME_HASH = keccak256("mETF Capacity Receipt");
    bytes32 internal constant VERSION_HASH = keccak256("1");

    struct CapacityReceiptData {
        uint256 chainId;
        address genesis;
        bytes32 routesHash;
        bytes32 seedConfigHash;
        uint256 snapshotBlock;
        uint256 snapshotTimestamp;
        uint256 cap;
        uint256 founderNotional;
        uint256 expiresAt;
        uint256 nonce;
    }

    struct StaticRules {
        address expectedGenesis;
        bytes32 expectedRoutesHash;
        bytes32 expectedSeedConfigHash;
        uint256 expectedFounderNotional;
        address expectedSigner;
        uint256 minRaise;
        uint256 maxRaise;
    }

    struct ValidationRules {
        address expectedGenesis;
        bytes32 expectedRoutesHash;
        bytes32 expectedSeedConfigHash;
        uint256 expectedFounderNotional;
        address expectedSigner;
        uint256 minRaise;
        uint256 maxRaise;
        uint256 totalCommitted;
        uint256 founderPrefunded;
    }

    error WrongChain();
    error WrongGenesis();
    error WrongRoutesHash();
    error WrongSeedConfigHash();
    error WrongFounderNotional();
    error InvalidExpectedGenesis();
    error InvalidExpectedRoutesHash();
    error InvalidExpectedSeedConfigHash();
    error InvalidExpectedFounderNotional();
    error InvalidExpectedSigner();
    error InvalidRaiseBounds();
    error InvalidFounderNotional();
    error InvalidSignature();
    error NonceAlreadyUsed();
    error InvalidSnapshotBlock();
    error SnapshotBlockInFuture();
    error SnapshotTimestampInFuture();
    error SnapshotTooOld();
    error ReceiptExpired();
    error ExpiryBeyondFreshness();
    error CapBelowMinimum();
    error CapAboveMaximum();
    error CommittedAboveCap();
    error FounderNotFullyPrefunded();

    function hashCapacityReceipt(CapacityReceiptData memory data) internal pure returns (bytes32) {
        return keccak256(
            abi.encode(
                CAPACITY_RECEIPT_TYPEHASH,
                data.chainId,
                data.genesis,
                data.routesHash,
                data.seedConfigHash,
                data.snapshotBlock,
                data.snapshotTimestamp,
                data.cap,
                data.founderNotional,
                data.expiresAt,
                data.nonce
            )
        );
    }

    function domainSeparator(uint256 chainId, address genesis) internal pure returns (bytes32) {
        return keccak256(abi.encode(EIP712_DOMAIN_TYPEHASH, NAME_HASH, VERSION_HASH, chainId, genesis));
    }

    function digest(CapacityReceiptData memory data) internal pure returns (bytes32) {
        return
            keccak256(
                abi.encodePacked("\x19\x01", domainSeparator(data.chainId, data.genesis), hashCapacityReceipt(data))
            );
    }

    /// @dev Nonce persistence belongs to Genesis; `nonceAlreadyUsed` is its snapshotted state.
    function authenticate(
        CapacityReceiptData memory data,
        bytes calldata signature,
        StaticRules memory rules,
        bool nonceAlreadyUsed
    ) internal view returns (bytes32 authenticatedDigest) {
        if (rules.expectedGenesis == address(0)) revert InvalidExpectedGenesis();
        if (rules.expectedRoutesHash == bytes32(0)) revert InvalidExpectedRoutesHash();
        if (rules.expectedSeedConfigHash == bytes32(0)) revert InvalidExpectedSeedConfigHash();
        if (rules.expectedFounderNotional == 0) revert InvalidExpectedFounderNotional();
        if (rules.expectedSigner == address(0)) revert InvalidExpectedSigner();
        if (rules.minRaise == 0 || rules.minRaise > rules.maxRaise) revert InvalidRaiseBounds();
        if (data.chainId != block.chainid) revert WrongChain();
        if (data.genesis != rules.expectedGenesis) revert WrongGenesis();
        if (data.routesHash != rules.expectedRoutesHash) revert WrongRoutesHash();
        if (data.seedConfigHash != rules.expectedSeedConfigHash) revert WrongSeedConfigHash();
        if (nonceAlreadyUsed) revert NonceAlreadyUsed();
        if (data.founderNotional == 0) revert InvalidFounderNotional();
        if (data.founderNotional != rules.expectedFounderNotional) revert WrongFounderNotional();

        if (data.snapshotBlock == 0) revert InvalidSnapshotBlock();
        if (data.snapshotBlock > block.number) revert SnapshotBlockInFuture();
        if (data.snapshotTimestamp > block.timestamp) revert SnapshotTimestampInFuture();
        if (block.timestamp - data.snapshotTimestamp > MAX_RECEIPT_AGE) revert SnapshotTooOld();
        if (data.expiresAt < block.timestamp) revert ReceiptExpired();
        if (data.expiresAt - data.snapshotTimestamp > MAX_RECEIPT_AGE) {
            revert ExpiryBeyondFreshness();
        }

        if (data.cap < rules.minRaise) revert CapBelowMinimum();
        if (data.cap > rules.maxRaise) revert CapAboveMaximum();

        authenticatedDigest = digest(data);
        (address recovered, ECDSA.RecoverError recoverError,) = ECDSA.tryRecoverCalldata(authenticatedDigest, signature);
        if (recoverError != ECDSA.RecoverError.NoError || recovered != rules.expectedSigner) {
            revert InvalidSignature();
        }
    }

    /// @notice Authenticates the signed receipt first, then checks live launch state.
    /// @dev Genesis owns nonce consumption and may separately map authenticated live-state
    ///      failures to Refund without ever treating an invalid signature as authentic.
    function validate(
        CapacityReceiptData memory data,
        bytes calldata signature,
        ValidationRules memory rules,
        bool nonceAlreadyUsed
    ) internal view returns (bytes32 validatedDigest) {
        StaticRules memory staticRules = StaticRules({
            expectedGenesis: rules.expectedGenesis,
            expectedRoutesHash: rules.expectedRoutesHash,
            expectedSeedConfigHash: rules.expectedSeedConfigHash,
            expectedFounderNotional: rules.expectedFounderNotional,
            expectedSigner: rules.expectedSigner,
            minRaise: rules.minRaise,
            maxRaise: rules.maxRaise
        });
        validatedDigest = authenticate(data, signature, staticRules, nonceAlreadyUsed);

        if (rules.totalCommitted > data.cap) revert CommittedAboveCap();
        if (rules.founderPrefunded < data.founderNotional) {
            revert FounderNotFullyPrefunded();
        }
    }
}
