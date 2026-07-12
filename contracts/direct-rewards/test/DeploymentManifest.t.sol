// SPDX-License-Identifier: MIT
pragma solidity 0.8.26;

import {Test} from "forge-std/Test.sol";

import {BuildDeploymentManifest} from "../script/BuildDeploymentManifest.s.sol";
import {DirectBatchPayout} from "../src/DirectBatchPayout.sol";

contract DeploymentManifestTest is Test {
    BuildDeploymentManifest private builder;

    function setUp() public {
        builder = new BuildDeploymentManifest();
    }

    function test_artifactRuntimeHashSizeAndNoArgsDeploymentMatch() public {
        string memory artifactJson = vm.readFile("out/DirectBatchPayout.sol/DirectBatchPayout.json");
        bytes memory artifactCreationCode = vm.parseJsonBytes(artifactJson, ".bytecode.object");
        bytes memory artifactRuntimeCode = vm.parseJsonBytes(artifactJson, ".deployedBytecode.object");

        assertEq(artifactCreationCode, type(DirectBatchPayout).creationCode);
        assertEq(artifactRuntimeCode, type(DirectBatchPayout).runtimeCode);
        assertEq(builder.creationCodeHash(), keccak256(artifactCreationCode));
        assertEq(builder.runtimeCodeHash(), keccak256(artifactRuntimeCode));
        assertEq(builder.runtimeCodeSize(), artifactRuntimeCode.length);
        assertFalse(_contains(artifactJson, '"type":"constructor"'), "ABI unexpectedly declares a constructor");

        // Exact creation bytecode, with no appended constructor arguments, must deploy the expected runtime.
        address deployed;
        assembly ("memory-safe") {
            deployed := create(0, add(artifactCreationCode, 32), mload(artifactCreationCode))
        }
        assertNotEq(deployed, address(0), "no-args deployment failed");
        assertEq(deployed.codehash, builder.runtimeCodeHash());
        assertEq(deployed.code.length, builder.runtimeCodeSize());
    }

    function test_manifestIsDeterministicChainBoundAndContainsArtifactEvidence() public view {
        bytes32 sourceHash = keccak256(bytes(vm.readFile("src/DirectBatchPayout.sol")));
        bytes32 configHash = keccak256(bytes(vm.readFile("foundry.toml")));
        bytes32 artifactHash = keccak256(bytes(vm.readFile("out/DirectBatchPayout.sol/DirectBatchPayout.json")));
        string memory mainnetA = builder.buildManifest(4663, sourceHash, configHash, artifactHash);
        string memory mainnetB = builder.buildManifest(4663, sourceHash, configHash, artifactHash);
        string memory testnet = builder.buildManifest(46630, sourceHash, configHash, artifactHash);

        assertEq(keccak256(bytes(mainnetA)), keccak256(bytes(mainnetB)));
        assertNotEq(keccak256(bytes(mainnetA)), keccak256(bytes(testnet)));
        assertTrue(_contains(mainnetA, '"schemaVersion":2'));
        assertTrue(_contains(mainnetA, '"chainId":4663'));
        assertTrue(_contains(testnet, '"chainId":46630'));
        assertTrue(_contains(mainnetA, vm.toString(builder.creationCodeHash())));
        assertTrue(_contains(mainnetA, vm.toString(builder.runtimeCodeHash())));
        assertTrue(_contains(mainnetA, vm.toString(sourceHash)));
        assertTrue(_contains(mainnetA, vm.toString(configHash)));
        assertTrue(_contains(mainnetA, vm.toString(artifactHash)));
        assertTrue(_contains(mainnetA, vm.toString(builder.settingsHash())));
        assertTrue(_contains(mainnetA, vm.toString(builder.compilerProfileHash())));
        assertTrue(_contains(mainnetA, '"constructorArgs":"0x"'));
        assertTrue(_contains(mainnetA, '"path":"foundry.toml"'));
        assertTrue(_contains(mainnetA, '"path":"out/DirectBatchPayout.sol/DirectBatchPayout.json"'));
    }

    function test_manifestIsUnsignedAndContainsNoMachineLocalPaths() public view {
        bytes32 sourceHash = keccak256(bytes(vm.readFile("src/DirectBatchPayout.sol")));
        bytes32 configHash = keccak256(bytes(vm.readFile("foundry.toml")));
        bytes32 artifactHash = keccak256(bytes(vm.readFile("out/DirectBatchPayout.sol/DirectBatchPayout.json")));
        string memory manifest = builder.buildManifest(4663, sourceHash, configHash, artifactHash);

        assertTrue(_contains(manifest, '"from":null'));
        assertTrue(_contains(manifest, '"to":null'));
        assertTrue(_contains(manifest, '"value":"0x0"'));
        assertFalse(_contains(manifest, "privateKey"));
        assertFalse(_contains(manifest, "signature"));
        assertFalse(_contains(manifest, '"nonce"'));
        assertFalse(_contains(manifest, vm.projectRoot()));
        assertFalse(_contains(manifest, "/Users/"));
        assertFalse(_contains(manifest, "file://"));
        assertFalse(_contains(manifest, "\\\\"));
        assertTrue(_contains(manifest, '"path":"src/DirectBatchPayout.sol"'));
    }

    function test_manifestCompilerSettingsMatchPinnedFoundryProfile() public view {
        string memory config = vm.readFile("foundry.toml");
        assertTrue(_contains(config, 'solc = "0.8.26"'));
        assertTrue(_contains(config, "optimizer = true"));
        assertTrue(_contains(config, "optimizer_runs = 10000"));
        assertTrue(_contains(config, 'evm_version = "cancun"'));
        assertTrue(_contains(config, "via_ir = false"));
        assertTrue(_contains(config, "auto_detect_remappings = false"));
        assertTrue(_contains(config, 'bytecode_hash = "ipfs"'));
        assertTrue(_contains(config, "cbor_metadata = true"));
        assertTrue(_contains(config, "use_literal_content = false"));
        assertTrue(_contains(config, '"forge-std/=../lib/forge-std/src/"'));
        assertFalse(_contains(config, "/Users/"));

        string memory artifactJson = vm.readFile("out/DirectBatchPayout.sol/DirectBatchPayout.json");
        assertTrue(_contains(artifactJson, '"version":"0.8.26+commit.8a97fa7a"'));
        assertTrue(_contains(artifactJson, '"remappings":["forge-std/=../lib/forge-std/src/"]'));
        assertTrue(_contains(artifactJson, '"metadata":{"bytecodeHash":"ipfs"}'));
        assertFalse(_contains(artifactJson, vm.projectRoot()));
        assertFalse(_contains(artifactJson, "/Users/"));

        string memory manifest =
            builder.buildManifest(4663, bytes32(uint256(1)), bytes32(uint256(2)), bytes32(uint256(3)));
        assertTrue(_contains(manifest, '"version":"0.8.26+commit.8a97fa7a"'));
        assertTrue(_contains(manifest, '"version":"1.7.1"'));
        assertTrue(_contains(manifest, '"commitSha":"4072e48705af9d93e3c0f6e29e93b5e9a40caed8"'));
        assertTrue(
            _contains(
                manifest,
                '"settings":{"autoDetectRemappings":false,"bytecodeHash":"ipfs","cborMetadata":true,"evmVersion":"cancun","optimizer":{"enabled":true,"runs":10000},"remappings":["forge-std/=../lib/forge-std/src/"],"useLiteralContent":false,"viaIR":false}'
            )
        );
    }

    function test_manifestChangesWhenAnyBoundInputHashChanges() public view {
        bytes32 sourceHash = keccak256(bytes(vm.readFile("src/DirectBatchPayout.sol")));
        bytes32 configHash = keccak256(bytes(vm.readFile("foundry.toml")));
        bytes32 artifactHash = keccak256(bytes(vm.readFile("out/DirectBatchPayout.sol/DirectBatchPayout.json")));
        bytes32 baseline = keccak256(bytes(builder.buildManifest(4663, sourceHash, configHash, artifactHash)));

        assertNotEq(
            baseline,
            keccak256(bytes(builder.buildManifest(4663, bytes32(uint256(sourceHash) + 1), configHash, artifactHash)))
        );
        assertNotEq(
            baseline,
            keccak256(bytes(builder.buildManifest(4663, sourceHash, bytes32(uint256(configHash) + 1), artifactHash)))
        );
        assertNotEq(
            baseline,
            keccak256(bytes(builder.buildManifest(4663, sourceHash, configHash, bytes32(uint256(artifactHash) + 1))))
        );
    }

    function test_rejectsUnsupportedChain() public {
        vm.expectRevert(abi.encodeWithSelector(BuildDeploymentManifest.UnsupportedChain.selector, uint256(1)));
        builder.buildManifest(1, bytes32(uint256(1)), bytes32(uint256(2)), bytes32(uint256(3)));
    }

    function _contains(string memory haystack, string memory needle) private pure returns (bool) {
        bytes memory source = bytes(haystack);
        bytes memory target = bytes(needle);
        if (target.length == 0 || target.length > source.length) return false;

        for (uint256 i; i <= source.length - target.length; ++i) {
            bool matchFound = true;
            for (uint256 j; j < target.length; ++j) {
                if (source[i + j] != target[j]) {
                    matchFound = false;
                    break;
                }
            }
            if (matchFound) return true;
        }
        return false;
    }
}
