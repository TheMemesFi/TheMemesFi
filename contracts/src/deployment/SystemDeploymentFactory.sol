// SPDX-License-Identifier: MIT
pragma solidity 0.8.26;

/// @notice Minimal one-use factory. It owns no product assets and loses every
///         execution right once the deployment graph has passed verification.
contract SystemDeploymentFactory {
    uint8 public constant DEPLOYMENT_KIND_CREATE = 1;
    uint8 public constant DEPLOYMENT_KIND_CREATE2 = 2;

    address public controller;
    bool public deploymentSealed;
    bytes32 public sealedGraphHash;
    uint64 public deploymentCount;
    bytes32 public deploymentDigest;

    error OnlyController();
    error AlreadySealed();
    error EmptyInitCode();
    error DeploymentFailed();
    error UnexpectedAddress();
    error CallFailed(bytes reason);
    error InvalidGraphHash();

    constructor(address controller_) {
        if (controller_ == address(0)) revert OnlyController();
        controller = controller_;
    }

    modifier onlyController() {
        if (msg.sender != controller || controller == address(0)) revert OnlyController();
        if (deploymentSealed) revert AlreadySealed();
        _;
    }

    function deployCreate(bytes calldata initCode, address expected)
        external
        onlyController
        returns (address deployed)
    {
        if (initCode.length == 0) revert EmptyInitCode();
        uint64 createNonce = deploymentCount + 1;
        bytes32 initCodeHash = keccak256(initCode);
        bytes memory code = initCode;
        assembly ("memory-safe") {
            deployed := create(0, add(code, 0x20), mload(code))
        }
        if (deployed == address(0)) revert DeploymentFailed();
        if (deployed != expected) revert UnexpectedAddress();
        _recordDeployment(DEPLOYMENT_KIND_CREATE, deployed, bytes32(0), initCodeHash, createNonce);
    }

    function deployCreate2(bytes calldata initCode, bytes32 salt, address expected)
        external
        onlyController
        returns (address deployed)
    {
        if (initCode.length == 0) revert EmptyInitCode();
        bytes32 initCodeHash = keccak256(initCode);
        bytes memory code = initCode;
        assembly ("memory-safe") {
            deployed := create2(0, add(code, 0x20), mload(code), salt)
        }
        if (deployed == address(0)) revert DeploymentFailed();
        if (deployed != expected) revert UnexpectedAddress();
        _recordDeployment(DEPLOYMENT_KIND_CREATE2, deployed, salt, initCodeHash, 0);
    }

    function execute(address target, bytes calldata data) external onlyController returns (bytes memory result) {
        (bool ok, bytes memory response) = target.call(data);
        if (!ok) revert CallFailed(response);
        return response;
    }

    function seal(bytes32 graphHash) external onlyController {
        if (graphHash == bytes32(0)) revert InvalidGraphHash();
        sealedGraphHash = graphHash;
        deploymentSealed = true;
        controller = address(0);
    }

    function _recordDeployment(uint8 kind, address deployed, bytes32 salt, bytes32 initCodeHash, uint64 createNonce)
        private
    {
        uint64 nextCount = deploymentCount + 1;
        deploymentDigest = keccak256(
            abi.encodePacked(
                deploymentDigest, bytes1(kind), bytes8(nextCount), deployed, salt, initCodeHash, bytes8(createNonce)
            )
        );
        deploymentCount = nextCount;
    }
}

library DeploymentAddress {
    error UnsupportedNonce();

    /// @dev Canonical RLP address derivation for every EVM uint64 account nonce.
    function computeCreate(address deployer, uint256 nonce) internal pure returns (address predicted) {
        bytes32 digest;
        if (nonce == 0) {
            digest = keccak256(abi.encodePacked(hex"d694", deployer, hex"80"));
        } else if (nonce <= 0x7f) {
            digest = keccak256(abi.encodePacked(hex"d694", deployer, bytes1(uint8(nonce))));
        } else if (nonce <= type(uint8).max) {
            digest = keccak256(abi.encodePacked(hex"d794", deployer, hex"81", bytes1(uint8(nonce))));
        } else if (nonce <= type(uint16).max) {
            digest = keccak256(abi.encodePacked(hex"d894", deployer, hex"82", bytes2(uint16(nonce))));
        } else if (nonce <= type(uint24).max) {
            digest = keccak256(abi.encodePacked(hex"d994", deployer, hex"83", bytes3(uint24(nonce))));
        } else if (nonce <= type(uint32).max) {
            digest = keccak256(abi.encodePacked(hex"da94", deployer, hex"84", bytes4(uint32(nonce))));
        } else if (nonce <= type(uint40).max) {
            digest = keccak256(abi.encodePacked(hex"db94", deployer, hex"85", bytes5(uint40(nonce))));
        } else if (nonce <= type(uint48).max) {
            digest = keccak256(abi.encodePacked(hex"dc94", deployer, hex"86", bytes6(uint48(nonce))));
        } else if (nonce <= type(uint56).max) {
            digest = keccak256(abi.encodePacked(hex"dd94", deployer, hex"87", bytes7(uint56(nonce))));
        } else if (nonce <= type(uint64).max) {
            digest = keccak256(abi.encodePacked(hex"de94", deployer, hex"88", bytes8(uint64(nonce))));
        } else {
            revert UnsupportedNonce();
        }
        predicted = address(uint160(uint256(digest)));
    }

    function computeCreate2(address deployer, bytes32 salt, bytes32 initCodeHash)
        internal
        pure
        returns (address predicted)
    {
        predicted = address(uint160(uint256(keccak256(abi.encodePacked(hex"ff", deployer, salt, initCodeHash)))));
    }
}
