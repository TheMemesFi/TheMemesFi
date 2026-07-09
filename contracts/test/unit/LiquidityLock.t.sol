// SPDX-License-Identifier: MIT
pragma solidity 0.8.26;

import {Test} from "forge-std/Test.sol";
import {ERC721} from "@openzeppelin/contracts/token/ERC721/ERC721.sol";
import {LiquidityLock} from "../../src/LiquidityLock.sol";

contract MockPositionManagerNFT is ERC721 {
    constructor() ERC721("Mock Position", "MPOS") {}

    function mint(address to, uint256 tokenId) external {
        _mint(to, tokenId);
    }
}

contract LiquidityLockTest is Test {
    address internal seedEscrow = makeAddr("seedEscrow");
    address internal attacker = makeAddr("attacker");

    MockPositionManagerNFT internal positionManager;
    LiquidityLock internal lock;

    function setUp() public {
        positionManager = new MockPositionManagerNFT();
        lock = new LiquidityLock(address(positionManager), seedEscrow);
    }

    function test_ConstructorStoresImmutableEndpoints() public view {
        assertEq(lock.positionManager(), address(positionManager));
        assertEq(lock.seedEscrow(), seedEscrow);
    }

    function test_ConstructorRejectsZeroEndpoints() public {
        vm.expectRevert(LiquidityLock.ZeroAddress.selector);
        new LiquidityLock(address(0), seedEscrow);

        vm.expectRevert(LiquidityLock.ZeroAddress.selector);
        new LiquidityLock(address(positionManager), address(0));
    }

    function test_AcceptsAndStoresLegitimatePositionNft() public {
        uint256 tokenId = 42;
        positionManager.mint(seedEscrow, tokenId);

        vm.prank(seedEscrow);
        positionManager.safeTransferFrom(seedEscrow, address(lock), tokenId);

        assertEq(positionManager.ownerOf(tokenId), address(lock));
        assertEq(lock.lockedTokenId(), tokenId);
    }

    function test_RejectsNftFromWrongPositionManagerWithoutConsumingLock() public {
        MockPositionManagerNFT rogueManager = new MockPositionManagerNFT();
        rogueManager.mint(seedEscrow, 7);

        vm.prank(seedEscrow);
        vm.expectRevert(LiquidityLock.OnlyPositionManager.selector);
        rogueManager.safeTransferFrom(seedEscrow, address(lock), 7);

        assertEq(rogueManager.ownerOf(7), seedEscrow);
        _lockLegitimateToken(8);
    }

    function test_RejectsNftWhoseOwnerIsNotSeedEscrowWithoutConsumingLock() public {
        positionManager.mint(attacker, 11);
        vm.prank(attacker);
        positionManager.approve(seedEscrow, 11);

        vm.prank(seedEscrow);
        vm.expectRevert(LiquidityLock.InvalidSeedTransfer.selector);
        positionManager.safeTransferFrom(attacker, address(lock), 11);

        assertEq(positionManager.ownerOf(11), attacker);
        _lockLegitimateToken(12);
    }

    function test_RejectsNftMovedByDifferentOperatorWithoutConsumingLock() public {
        positionManager.mint(seedEscrow, 21);
        vm.prank(seedEscrow);
        positionManager.approve(attacker, 21);

        vm.prank(attacker);
        vm.expectRevert(LiquidityLock.InvalidSeedTransfer.selector);
        positionManager.safeTransferFrom(seedEscrow, address(lock), 21);

        assertEq(positionManager.ownerOf(21), seedEscrow);

        vm.prank(seedEscrow);
        positionManager.safeTransferFrom(seedEscrow, address(lock), 21);
        assertEq(lock.lockedTokenId(), 21);
    }

    function test_RejectsEveryLaterNftEvenWhenFirstTokenIdIsZero() public {
        positionManager.mint(seedEscrow, 0);
        positionManager.mint(seedEscrow, 1);

        vm.startPrank(seedEscrow);
        positionManager.safeTransferFrom(seedEscrow, address(lock), 0);

        vm.expectRevert(LiquidityLock.PositionAlreadyLocked.selector);
        positionManager.safeTransferFrom(seedEscrow, address(lock), 1);
        vm.stopPrank();

        assertEq(lock.lockedTokenId(), 0);
        assertEq(positionManager.ownerOf(0), address(lock));
        assertEq(positionManager.ownerOf(1), seedEscrow);
    }

    function test_RejectsDirectEth() public {
        vm.deal(address(this), 1 ether);
        (bool success,) = address(lock).call{value: 1 ether}("");

        assertFalse(success);
        assertEq(address(lock).balance, 0);
    }

    function test_HasNoOwnerRescueApprovalTransferCollectOrArbitraryCallSurface() public {
        _assertCallRejected(abi.encodeWithSignature("owner()"));
        _assertCallRejected(abi.encodeWithSignature("rescue(address)", attacker));
        _assertCallRejected(abi.encodeWithSignature("rescue(address,uint256)", attacker, 1));
        _assertCallRejected(abi.encodeWithSignature("approve(address,uint256)", attacker, 1));
        _assertCallRejected(abi.encodeWithSignature("setApprovalForAll(address,bool)", attacker, true));
        _assertCallRejected(
            abi.encodeWithSignature("transferFrom(address,address,uint256)", address(lock), attacker, 1)
        );
        _assertCallRejected(
            abi.encodeWithSignature("safeTransferFrom(address,address,uint256)", address(lock), attacker, 1)
        );
        _assertCallRejected(abi.encodeWithSignature("collect(uint256,address)", 1, attacker));
        _assertCallRejected(
            abi.encodeWithSignature(
                "collect(uint256,address,uint128,uint128)", 1, attacker, type(uint128).max, type(uint128).max
            )
        );
        _assertCallRejected(abi.encodeWithSignature("execute(address,uint256,bytes)", attacker, 0, bytes("")));
        _assertCallRejected(abi.encodeWithSignature("delegateCall(address,bytes)", attacker, bytes("")));
        _assertCallRejected(abi.encodeWithSignature("arbitraryCall(address,bytes)", attacker, bytes("")));
    }

    function _lockLegitimateToken(uint256 tokenId) internal {
        positionManager.mint(seedEscrow, tokenId);
        vm.prank(seedEscrow);
        positionManager.safeTransferFrom(seedEscrow, address(lock), tokenId);

        assertEq(positionManager.ownerOf(tokenId), address(lock));
        assertEq(lock.lockedTokenId(), tokenId);
    }

    function _assertCallRejected(bytes memory callData) internal {
        (bool success,) = address(lock).call(callData);
        assertFalse(success);
    }
}
