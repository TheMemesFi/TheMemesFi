// SPDX-License-Identifier: MIT
pragma solidity 0.8.26;

import {Script, console2} from "forge-std/Script.sol";

import {DirectBatchPayout} from "../src/DirectBatchPayout.sol";

/// @notice Builds deterministic deployment evidence without signing or broadcasting.
/// @dev This script intentionally contains no startBroadcast/broadcast call and reads no key.
contract BuildDeploymentManifest is Script {
    uint256 public constant ROBINHOOD_MAINNET_CHAIN_ID = 4663;
    uint256 public constant ROBINHOOD_TESTNET_CHAIN_ID = 46630;

    string public constant SOURCE_PATH = "src/DirectBatchPayout.sol";
    string public constant CONFIG_PATH = "foundry.toml";
    string public constant ARTIFACT_PATH = "out/DirectBatchPayout.sol/DirectBatchPayout.json";
    string public constant SOLC_FULL_VERSION = "0.8.26+commit.8a97fa7a";
    string public constant FOUNDRY_VERSION = "1.7.1";
    string public constant FOUNDRY_COMMIT = "4072e48705af9d93e3c0f6e29e93b5e9a40caed8";
    string public constant SETTINGS_DESCRIPTOR =
        '{"autoDetectRemappings":false,"bytecodeHash":"ipfs","cborMetadata":true,"evmVersion":"cancun","optimizer":{"enabled":true,"runs":10000},"remappings":["forge-std/=../lib/forge-std/src/"],"useLiteralContent":false,"viaIR":false}';
    string public constant COMPILER_PROFILE_DESCRIPTOR =
        '{"foundry":{"commitSha":"4072e48705af9d93e3c0f6e29e93b5e9a40caed8","version":"1.7.1"},"name":"solc","settings":{"autoDetectRemappings":false,"bytecodeHash":"ipfs","cborMetadata":true,"evmVersion":"cancun","optimizer":{"enabled":true,"runs":10000},"remappings":["forge-std/=../lib/forge-std/src/"],"useLiteralContent":false,"viaIR":false},"version":"0.8.26+commit.8a97fa7a"}';

    error UnsupportedChain(uint256 chainId);

    /// @notice Prints the creation code and one unsigned canonical manifest per supported chain.
    function run() external view {
        bytes32 sourceHash = keccak256(bytes(vm.readFile(SOURCE_PATH)));
        bytes32 configHash = keccak256(bytes(vm.readFile(CONFIG_PATH)));
        bytes32 artifactHash = keccak256(bytes(vm.readFile(ARTIFACT_PATH)));
        bytes memory creationCode = type(DirectBatchPayout).creationCode;

        console2.log("DirectBatchPayout creation bytecode (constructor args: 0x):");
        console2.logBytes(creationCode);
        console2.log("creationCodeKeccak256:");
        console2.logBytes32(keccak256(creationCode));
        console2.log("runtimeCodeKeccak256:");
        console2.logBytes32(keccak256(type(DirectBatchPayout).runtimeCode));
        console2.log("runtimeCodeSize:", type(DirectBatchPayout).runtimeCode.length);
        console2.log("sourceKeccak256:");
        console2.logBytes32(sourceHash);
        console2.log("foundryConfigKeccak256:");
        console2.logBytes32(configHash);
        console2.log("artifactFileKeccak256:");
        console2.logBytes32(artifactHash);

        _printManifest(ROBINHOOD_MAINNET_CHAIN_ID, sourceHash, configHash, artifactHash);
        _printManifest(ROBINHOOD_TESTNET_CHAIN_ID, sourceHash, configHash, artifactHash);
    }

    /// @notice Returns canonical JSON. No machine-local path, signer, nonce or signature is included.
    function buildManifest(uint256 chainId, bytes32 sourceHash, bytes32 configHash, bytes32 artifactFileHash)
        public
        pure
        returns (string memory)
    {
        if (chainId != ROBINHOOD_MAINNET_CHAIN_ID && chainId != ROBINHOOD_TESTNET_CHAIN_ID) {
            revert UnsupportedChain(chainId);
        }

        bytes memory creationCode = type(DirectBatchPayout).creationCode;
        bytes memory runtimeCode = type(DirectBatchPayout).runtimeCode;

        bytes memory source =
            abi.encodePacked('"source":{"keccak256":"', _hex32(sourceHash), '","path":"', SOURCE_PATH, '"}');
        bytes memory buildConfiguration = abi.encodePacked(
            '"buildConfiguration":{"keccak256":"', _hex32(configHash), '","path":"', CONFIG_PATH, '"}'
        );
        bytes memory compiler = abi.encodePacked(
            '"compiler":{"foundry":{"commitSha":"',
            FOUNDRY_COMMIT,
            '","version":"',
            FOUNDRY_VERSION,
            '"},"name":"solc","profileKeccak256":"',
            _hex32(compilerProfileHash()),
            '","settings":',
            SETTINGS_DESCRIPTOR,
            ',"settingsKeccak256":"',
            _hex32(settingsHash()),
            '","version":"',
            SOLC_FULL_VERSION,
            '"}'
        );
        bytes memory artifact = abi.encodePacked(
            '"artifact":{"constructorArgs":"0x","creationCodeKeccak256":"',
            _hex32(keccak256(creationCode)),
            '","fileKeccak256":"',
            _hex32(artifactFileHash),
            '","path":"',
            ARTIFACT_PATH,
            '","runtimeCodeKeccak256":"',
            _hex32(keccak256(runtimeCode)),
            '","runtimeCodeSize":',
            _decimal(runtimeCode.length),
            "}"
        );
        bytes memory unsignedTransaction = abi.encodePacked(
            '"unsignedTransaction":{"chainId":',
            _decimal(chainId),
            ',"data":"',
            _hex(creationCode),
            '","from":null,"to":null,"value":"0x0"}'
        );

        return string(
            abi.encodePacked(
                '{"schemaVersion":2,"contract":"DirectBatchPayout",',
                buildConfiguration,
                ",",
                source,
                ",",
                compiler,
                ",",
                artifact,
                ",",
                unsignedTransaction,
                "}"
            )
        );
    }

    function creationCodeHash() public pure returns (bytes32) {
        return keccak256(type(DirectBatchPayout).creationCode);
    }

    function runtimeCodeHash() public pure returns (bytes32) {
        return keccak256(type(DirectBatchPayout).runtimeCode);
    }

    function runtimeCodeSize() public pure returns (uint256) {
        return type(DirectBatchPayout).runtimeCode.length;
    }

    function settingsHash() public pure returns (bytes32) {
        return keccak256(bytes(SETTINGS_DESCRIPTOR));
    }

    function compilerProfileHash() public pure returns (bytes32) {
        return keccak256(bytes(COMPILER_PROFILE_DESCRIPTOR));
    }

    function _printManifest(uint256 chainId, bytes32 sourceHash, bytes32 configHash, bytes32 artifactFileHash)
        private
        pure
    {
        string memory manifest = buildManifest(chainId, sourceHash, configHash, artifactFileHash);
        console2.log("unsigned deployment manifest for chain", chainId);
        console2.log(manifest);
        console2.log("manifestKeccak256:");
        console2.logBytes32(keccak256(bytes(manifest)));
    }

    function _hex32(bytes32 value) private pure returns (string memory) {
        return _hex(abi.encodePacked(value));
    }

    function _hex(bytes memory data) private pure returns (string memory) {
        bytes16 alphabet = "0123456789abcdef";
        bytes memory encoded = new bytes(2 + data.length * 2);
        encoded[0] = "0";
        encoded[1] = "x";
        for (uint256 i; i < data.length; ++i) {
            encoded[2 + i * 2] = alphabet[uint8(data[i] >> 4)];
            encoded[3 + i * 2] = alphabet[uint8(data[i] & 0x0f)];
        }
        return string(encoded);
    }

    function _decimal(uint256 value) private pure returns (string memory) {
        if (value == 0) return "0";

        uint256 digits;
        uint256 remaining = value;
        while (remaining != 0) {
            ++digits;
            remaining /= 10;
        }

        bytes memory encoded = new bytes(digits);
        remaining = value;
        while (remaining != 0) {
            --digits;
            // The remainder is always in [0, 9], so 48 + remainder always fits uint8.
            // forge-lint: disable-next-line(unsafe-typecast)
            encoded[digits] = bytes1(uint8(48 + remaining % 10));
            remaining /= 10;
        }
        return string(encoded);
    }
}
