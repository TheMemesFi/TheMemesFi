// SPDX-License-Identifier: MIT
pragma solidity 0.8.26;

import {BasketVault} from "../../src/BasketVault.sol";
import {BasketVaultTestBase} from "./BasketVaultBootstrap.t.sol";

contract BasketVaultGuardianTest is BasketVaultTestBase {
    function setUp() public override {
        super.setUp();
        _bootstrapDefault();
        _fundAndApprove(alice, 1_000 ether);
    }

    function test_OnlyGuardianCanUseEveryGuardianControl() public {
        vm.startPrank(outsider);
        vm.expectRevert(BasketVault.OnlyGuardian.selector);
        vault.setMintPaused(true);
        vm.expectRevert(BasketVault.OnlyGuardian.selector);
        vault.setQuarantine(address(coins[0]), true);
        vm.expectRevert(BasketVault.OnlyGuardian.selector);
        vault.pauseRedeem(1 hours);
        vm.expectRevert(BasketVault.OnlyGuardian.selector);
        vault.unpauseRedeem();
        vm.expectRevert(BasketVault.OnlyGuardian.selector);
        vault.renounceGuardian();
        vm.stopPrank();
    }

    function test_ManualMintPauseIsReversibleAndNeverBlocksRedeem() public {
        vm.prank(guardian);
        vault.setMintPaused(true);
        assertTrue(vault.manualMintPaused());
        assertTrue(vault.mintPaused());

        uint256[5] memory amounts = _amounts(1 ether, 2 ether, 3 ether, 4 ether, 5 ether);
        vm.prank(alice);
        vm.expectRevert(BasketVault.MintPaused.selector);
        vault.mint(amounts, 0, alice);

        uint256 genesisShares = metf.balanceOf(address(genesisEndpoint)) / 100;
        uint256[5] memory minimums;
        vm.prank(address(genesisEndpoint));
        vault.redeem(genesisShares, minimums, address(genesisEndpoint), address(genesisEndpoint));

        vm.prank(guardian);
        vault.setMintPaused(false);
        assertFalse(vault.manualMintPaused());
        assertFalse(vault.mintPaused());

        vm.prank(alice);
        (uint256 minted,) = vault.mint(amounts, 1, alice);
        assertGt(minted, 0);
    }

    function test_QuarantineForcesGlobalMintPauseButNeverRemovesOrSkipsLeg() public {
        address[5] memory beforeBasket = vault.basket();
        vm.prank(guardian);
        vault.setQuarantine(address(coins[2]), true);

        assertTrue(vault.quarantined(address(coins[2])));
        assertTrue(vault.mintPaused());
        address[5] memory afterBasket = vault.basket();
        for (uint256 i; i < 5; ++i) {
            assertEq(afterBasket[i], beforeBasket[i]);
        }

        uint256 genesisShares = metf.balanceOf(address(genesisEndpoint)) / 100;
        uint256[5] memory preview = vault.previewRedeem(genesisShares);
        uint256[5] memory minimums;
        vm.prank(address(genesisEndpoint));
        (uint256[5] memory paid,) =
            vault.redeem(genesisShares, minimums, address(genesisEndpoint), address(genesisEndpoint));
        assertEq(paid[2], preview[2]);

        vm.prank(guardian);
        vault.setQuarantine(address(coins[2]), false);
        assertFalse(vault.quarantined(address(coins[2])));
        assertFalse(vault.mintPaused());
    }

    function test_QuarantineRejectsUnknownToken() public {
        vm.prank(guardian);
        vm.expectRevert(BasketVault.UnknownConstituent.selector);
        vault.setQuarantine(outsider, true);
    }

    function test_RedeemPauseMustBeOneSecondToTwentyFourHoursAndExpiresAutomatically() public {
        vm.startPrank(guardian);
        vm.expectRevert(BasketVault.InvalidPauseDuration.selector);
        vault.pauseRedeem(0);
        vm.expectRevert(BasketVault.InvalidPauseDuration.selector);
        vault.pauseRedeem(24 hours + 1);
        vault.pauseRedeem(24 hours);
        vm.stopPrank();

        uint256 scheduledEnd = block.timestamp + 24 hours;
        assertEq(vault.redeemPausedUntil(), scheduledEnd);
        assertEq(vault.nextRedeemPauseAllowedAt(), scheduledEnd + 7 days);

        uint256[5] memory minimums;
        vm.prank(address(genesisEndpoint));
        vm.expectRevert(BasketVault.RedeemPaused.selector);
        vault.redeem(1, minimums, address(genesisEndpoint), address(genesisEndpoint));

        vm.warp(scheduledEnd);
        vm.prank(address(genesisEndpoint));
        vault.redeem(1, minimums, address(genesisEndpoint), address(genesisEndpoint));
    }

    function test_RedeemPauseRejectsTimestampThatCannotRepresentPauseAndCooldown() public {
        vm.warp(type(uint64).max - 12 hours);

        vm.prank(guardian);
        vm.expectRevert(BasketVault.InvalidPauseDuration.selector);
        vault.pauseRedeem(1 days);
    }

    function test_EarlyUnpauseNeverShortensSevenDayCooldown() public {
        uint256 start = block.timestamp;
        vm.prank(guardian);
        vault.pauseRedeem(12 hours);
        uint256 nextAllowed = vault.nextRedeemPauseAllowedAt();
        assertEq(nextAllowed, start + 12 hours + 7 days);

        vm.warp(start + 1 hours);
        vm.prank(guardian);
        vault.unpauseRedeem();
        assertEq(vault.redeemPausedUntil(), 0);
        assertEq(vault.nextRedeemPauseAllowedAt(), nextAllowed);

        vm.prank(guardian);
        vm.expectRevert(BasketVault.RedeemPauseCooldown.selector);
        vault.pauseRedeem(1 hours);

        vm.warp(nextAllowed);
        vm.prank(guardian);
        vault.pauseRedeem(1 hours);
        assertEq(vault.redeemPausedUntil(), nextAllowed + 1 hours);
    }

    function test_RenounceClearsAllRestrictionsAndPermanentlyDeletesGuardian() public {
        address[5] memory basketBefore = vault.basket();
        address metfBefore = address(vault.metf());
        address genesisBefore = vault.genesisEscrow();
        address lockBefore = vault.liquidityLock();

        vm.startPrank(guardian);
        vault.setMintPaused(true);
        vault.setQuarantine(address(coins[0]), true);
        vault.setQuarantine(address(coins[4]), true);
        vault.pauseRedeem(24 hours);
        vault.renounceGuardian();
        vm.stopPrank();

        assertEq(vault.guardian(), address(0));
        assertFalse(vault.manualMintPaused());
        assertFalse(vault.mintPaused());
        assertEq(vault.redeemPausedUntil(), 0);
        assertEq(vault.nextRedeemPauseAllowedAt(), 0);
        for (uint256 i; i < 5; ++i) {
            assertFalse(vault.quarantined(address(coins[i])));
            assertEq(vault.basket()[i], basketBefore[i]);
        }
        assertEq(address(vault.metf()), metfBefore);
        assertEq(vault.genesisEscrow(), genesisBefore);
        assertEq(vault.liquidityLock(), lockBefore);

        uint256[5] memory amounts = _amounts(1 ether, 2 ether, 3 ether, 4 ether, 5 ether);
        vm.prank(alice);
        (uint256 minted,) = vault.mint(amounts, 1, alice);
        assertGt(minted, 0);

        vm.prank(guardian);
        vm.expectRevert(BasketVault.OnlyGuardian.selector);
        vault.setMintPaused(true);
    }

    function test_AllQuarantinesAreIdempotentAndRenounceRestoresPermanentOpenOperation() public {
        vm.startPrank(guardian);
        for (uint256 i; i < 5; ++i) {
            vault.setQuarantine(address(coins[i]), true);
            vault.setQuarantine(address(coins[i]), true);
            assertTrue(vault.quarantined(address(coins[i])));
        }
        assertTrue(vault.mintPaused());
        vault.setQuarantine(address(coins[2]), false);
        assertFalse(vault.quarantined(address(coins[2])));
        assertTrue(vault.mintPaused());
        vault.pauseRedeem(24 hours);
        vault.renounceGuardian();
        vm.stopPrank();

        assertEq(vault.guardian(), address(0));
        assertFalse(vault.mintPaused());
        assertEq(vault.redeemPausedUntil(), 0);
        assertEq(vault.nextRedeemPauseAllowedAt(), 0);
        for (uint256 i; i < 5; ++i) {
            assertFalse(vault.quarantined(address(coins[i])));
        }

        uint256[5] memory amounts = _amounts(1 ether, 2 ether, 3 ether, 4 ether, 5 ether);
        vm.prank(alice);
        (uint256 minted,) = vault.mint(amounts, 1, alice);
        uint256[5] memory minimums;
        vm.prank(alice);
        vault.redeem(minted, minimums, alice, alice);
        assertEq(metf.balanceOf(alice), 0);

        vm.startPrank(guardian);
        vm.expectRevert(BasketVault.OnlyGuardian.selector);
        vault.setMintPaused(true);
        vm.expectRevert(BasketVault.OnlyGuardian.selector);
        vault.setQuarantine(address(coins[0]), true);
        vm.expectRevert(BasketVault.OnlyGuardian.selector);
        vault.pauseRedeem(1 hours);
        vm.expectRevert(BasketVault.OnlyGuardian.selector);
        vault.unpauseRedeem();
        vm.expectRevert(BasketVault.OnlyGuardian.selector);
        vault.renounceGuardian();
        vm.stopPrank();
    }

    function test_GuardianHasNoCustodyOrGraphMutationSurface() public {
        vm.startPrank(guardian);
        _assertRejected(abi.encodeWithSignature("setBasket(address[5])", basketTokens));
        _assertRejected(abi.encodeWithSignature("setToken(address)", outsider));
        _assertRejected(abi.encodeWithSignature("setGenesisEscrow(address)", outsider));
        _assertRejected(abi.encodeWithSignature("setLiquidityLock(address)", outsider));
        _assertRejected(abi.encodeWithSignature("rescue(address,address,uint256)", address(coins[0]), guardian, 1));
        _assertRejected(abi.encodeWithSignature("execute(address,bytes)", outsider, bytes("")));
        vm.stopPrank();
    }

    function _assertRejected(bytes memory callData) internal {
        (bool success,) = address(vault).call(callData);
        assertFalse(success);
    }
}
