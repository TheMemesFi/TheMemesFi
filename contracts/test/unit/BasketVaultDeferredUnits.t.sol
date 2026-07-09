// SPDX-License-Identifier: MIT
pragma solidity 0.8.26;

import {Math} from "@openzeppelin/contracts/utils/math/Math.sol";
import {BasketVault} from "../../src/BasketVault.sol";
import {BasketVaultTestBase} from "./BasketVaultBootstrap.t.sol";

interface IDeferredUnitVault {
    function deferredUnits(address user, address token) external view returns (uint256);
    function totalDeferredUnits(address token) external view returns (uint256);

    function previewClaim(address user, address token, uint256 units)
        external
        view
        returns (bool queryable, uint256 quotedUnits, uint256 effectiveSupply, uint256 payout);
}

contract BasketVaultDeferredUnitsTest is BasketVaultTestBase {
    using Math for uint256;

    IDeferredUnitVault internal unitVault;

    function setUp() public override {
        super.setUp();
        _bootstrapDefault();
        _fundAndApprove(alice, 1_000 ether);
        unitVault = IDeferredUnitVault(address(vault));
    }

    function test_UnqueryableRedeemRecordsBurnedSharesAsUnitsNotFixedAssets() public {
        uint256 shares = _moveGenesisShares(alice, metf.balanceOf(address(genesisEndpoint)) / 2);
        coins[0].setBalanceReverts(true);

        uint256[5] memory minimums;
        vm.prank(alice);
        (uint256[5] memory paid, uint256[5] memory deferredUnitsAdded) = vault.redeem(shares, minimums, alice, alice);

        assertEq(paid[0], 0);
        assertEq(deferredUnitsAdded[0], shares);
        assertEq(unitVault.deferredUnits(alice, address(coins[0])), shares);
        assertEq(unitVault.totalDeferredUnits(address(coins[0])), shares);
    }

    function test_SeventyFivePercentRecoveryPaysEqualOutageClaimantsFairly() public {
        (uint256 aliceUnits, uint256 bobUnits, uint256 liveBefore) = _createTwoEqualOutageClaims();
        coins[0].burn(address(vault), liveBefore / 4);
        coins[0].setBalanceReverts(false);

        (,,, uint256 alicePreview) = unitVault.previewClaim(alice, address(coins[0]), aliceUnits);
        (,,, uint256 bobPreview) = unitVault.previewClaim(bob, address(coins[0]), bobUnits);
        assertEq(aliceUnits, bobUnits);
        assertApproxEqAbs(alicePreview, 3.75 ether, 1);
        assertEq(alicePreview, bobPreview);

        vm.prank(alice);
        (, uint256 aliceCredit) = vault.claim(address(coins[0]), aliceUnits, alice, alicePreview);
        vm.prank(bob);
        (, uint256 bobCredit) = vault.claim(address(coins[0]), bobUnits, bob, bobPreview - 1);

        assertApproxEqAbs(aliceCredit, bobCredit, 1);
        assertApproxEqAbs(aliceCredit + bobCredit, 7.5 ether, 1);
    }

    function test_FiftyPercentRecoveryHasNoFirstClaimerDrain() public {
        (uint256 aliceUnits, uint256 bobUnits, uint256 liveBefore) = _createTwoEqualOutageClaims();
        coins[0].burn(address(vault), liveBefore / 2);
        coins[0].setBalanceReverts(false);

        vm.prank(alice);
        (, uint256 aliceCredit) = vault.claim(address(coins[0]), aliceUnits, alice, 0);
        vm.prank(bob);
        (, uint256 bobCredit) = vault.claim(address(coins[0]), bobUnits, bob, 0);

        assertEq(aliceUnits, bobUnits);
        assertApproxEqAbs(aliceCredit, 2.5 ether, 1);
        assertApproxEqAbs(bobCredit, 2.5 ether, 1);
        assertApproxEqAbs(aliceCredit, bobCredit, 1);
    }

    function test_ClaimOrderIsInvariantModuloFloorDust() public {
        (uint256 aliceUnits, uint256 bobUnits, uint256 liveBefore) = _createTwoEqualOutageClaims();
        coins[0].burn(address(vault), liveBefore / 4);
        coins[0].setBalanceReverts(false);
        uint256 snapshot = vm.snapshotState();

        vm.prank(alice);
        (, uint256 aliceFirst) = vault.claim(address(coins[0]), aliceUnits, alice, 0);
        vm.prank(bob);
        (, uint256 bobSecond) = vault.claim(address(coins[0]), bobUnits, bob, 0);

        assertTrue(vm.revertToState(snapshot));
        vm.prank(bob);
        (, uint256 bobFirst) = vault.claim(address(coins[0]), bobUnits, bob, 0);
        vm.prank(alice);
        (, uint256 aliceSecond) = vault.claim(address(coins[0]), aliceUnits, alice, 0);

        assertEq(aliceFirst, bobFirst);
        assertEq(bobSecond, aliceSecond);
        assertApproxEqAbs(aliceFirst + bobSecond, bobFirst + aliceSecond, 1);
    }

    function test_QueryableTransferFailureAndNegativeRebaseRemainProRata() public {
        uint256 distributable = metf.balanceOf(address(genesisEndpoint));
        uint256 aliceShares = _moveGenesisShares(alice, distributable / 2);
        uint256 bobShares = _moveGenesisShares(bob, distributable - aliceShares);
        uint256 liveBefore = coins[0].balanceOf(address(vault));

        coins[0].setPushDebitLimit(true, 0);
        uint256[5] memory minimums;
        vm.prank(alice);
        vault.redeem(aliceShares, minimums, alice, alice);
        coins[0].setPushDebitLimit(false, 0);

        assertEq(unitVault.deferredUnits(alice, address(coins[0])), aliceShares);
        coins[0].burn(address(vault), liveBefore / 2);

        (,,, uint256 claimantPayout) = unitVault.previewClaim(alice, address(coins[0]), aliceShares);
        uint256 holderPayout = vault.previewRedeem(bobShares)[0];
        assertApproxEqAbs(claimantPayout, 2.5 ether, 1);
        assertApproxEqAbs(holderPayout, 2.5 ether, 1);

        uint256 backingBefore = coins[0].balanceOf(address(vault));
        uint256 effectiveSupplyBefore = metf.totalSupply() + unitVault.totalDeferredUnits(address(coins[0]));
        vm.prank(alice);
        (, uint256 claimantCredit) = vault.claim(address(coins[0]), aliceShares, alice, 0);
        assertApproxEqAbs(claimantCredit, holderPayout, 1);
        uint256 backingAfter = coins[0].balanceOf(address(vault));
        uint256 effectiveSupplyAfter = metf.totalSupply() + unitVault.totalDeferredUnits(address(coins[0]));
        assertGe(backingAfter * effectiveSupplyBefore, backingBefore * effectiveSupplyAfter);
    }

    function test_DeferredUnitsParticipateInPositiveRebaseLikeLiveHolders() public {
        uint256 distributable = metf.balanceOf(address(genesisEndpoint));
        uint256 aliceShares = _moveGenesisShares(alice, distributable / 2);
        uint256 bobShares = _moveGenesisShares(bob, distributable - aliceShares);

        coins[0].setPushDebitLimit(true, 0);
        uint256[5] memory minimums;
        vm.prank(alice);
        vault.redeem(aliceShares, minimums, alice, alice);
        coins[0].setPushDebitLimit(false, 0);
        coins[0].mint(address(vault), coins[0].balanceOf(address(vault)));

        (,,, uint256 claimantPayout) = unitVault.previewClaim(alice, address(coins[0]), aliceShares);
        uint256 holderPayout = vault.previewRedeem(bobShares)[0];
        assertApproxEqAbs(claimantPayout, 10 ether, 1);
        assertApproxEqAbs(holderPayout, 10 ether, 1);
    }

    function test_ClaimantAndRemainingHolderKeepSameBackingPerUnit() public {
        uint256 distributable = metf.balanceOf(address(genesisEndpoint));
        uint256 aliceShares = _moveGenesisShares(alice, distributable / 2);
        uint256 bobShares = _moveGenesisShares(bob, distributable - aliceShares);
        uint256 liveBefore = coins[0].balanceOf(address(vault));
        coins[0].setBalanceReverts(true);

        uint256[5] memory minimums;
        vm.prank(alice);
        vault.redeem(aliceShares, minimums, alice, alice);
        coins[0].burn(address(vault), liveBefore / 4);
        coins[0].setBalanceReverts(false);

        vm.prank(alice);
        (, uint256 claimantCredit) = vault.claim(address(coins[0]), aliceShares, alice, 0);
        uint256 holderBacking = vault.previewRedeem(bobShares)[0];

        assertApproxEqAbs(claimantCredit, holderBacking, 1);
    }

    function test_PartialRedeemDebitRevertsLegAndRecordsFullShareUnits() public {
        uint256 shares = _moveGenesisShares(alice, metf.balanceOf(address(genesisEndpoint)) / 2);
        uint256 requested = vault.previewRedeem(shares)[0];
        uint256 aliceBefore = coins[0].balanceOf(alice);
        coins[0].setPushDebitLimit(true, requested / 2);

        uint256[5] memory minimums;
        vm.prank(alice);
        (uint256[5] memory paid,) = vault.redeem(shares, minimums, alice, alice);

        assertEq(paid[0], 0);
        assertEq(coins[0].balanceOf(alice), aliceBefore);
        assertEq(unitVault.deferredUnits(alice, address(coins[0])), shares);
    }

    function test_ZeroCreditRedeemRollsBackDebitAndRecordsUnits() public {
        uint256 shares = _moveGenesisShares(alice, metf.balanceOf(address(genesisEndpoint)) / 2);
        uint256 vaultBefore = coins[0].balanceOf(address(vault));
        uint256 aliceBefore = coins[0].balanceOf(alice);
        coins[0].setPushFeeBps(10_000);

        uint256[5] memory minimums;
        vm.prank(alice);
        (uint256[5] memory paid,) = vault.redeem(shares, minimums, alice, alice);

        assertEq(paid[0], 0);
        assertEq(coins[0].balanceOf(address(vault)), vaultBefore);
        assertEq(coins[0].balanceOf(alice), aliceBefore);
        assertEq(unitVault.deferredUnits(alice, address(coins[0])), shares);
    }

    function test_PartialClaimDebitRevertsAtomicallyAndPreservesUnits() public {
        uint256 shares = _createQueryableFailedLeg(alice);
        (,,, uint256 payout) = unitVault.previewClaim(alice, address(coins[0]), shares);
        uint256 vaultBefore = coins[0].balanceOf(address(vault));
        uint256 aliceBefore = coins[0].balanceOf(alice);
        coins[0].setPushDebitLimit(true, payout / 2);

        vm.prank(alice);
        vm.expectRevert(BasketVault.NoClaimProgress.selector);
        vault.claim(address(coins[0]), shares, alice, 0);

        assertEq(unitVault.deferredUnits(alice, address(coins[0])), shares);
        assertEq(unitVault.totalDeferredUnits(address(coins[0])), shares);
        assertEq(coins[0].balanceOf(address(vault)), vaultBefore);
        assertEq(coins[0].balanceOf(alice), aliceBefore);
    }

    function test_PermanentTransferCapCanBeSettledByExactUnitChunks() public {
        uint256 totalUnits = _createQueryableFailedLeg(alice);
        address token = address(coins[0]);
        (,,, uint256 allAtOncePayout) = unitVault.previewClaim(alice, token, totalUnits);
        uint256 permanentCap = allAtOncePayout / 3;
        assertGt(permanentCap, 0);
        assertGt(allAtOncePayout, permanentCap);
        coins[0].setPushDebitLimit(true, permanentCap);

        uint256 vaultBeforeFailedClaim = coins[0].balanceOf(address(vault));
        vm.prank(alice);
        vm.expectRevert(BasketVault.NoClaimProgress.selector);
        vault.claim(token, totalUnits, alice, 0);

        assertEq(unitVault.deferredUnits(alice, token), totalUnits);
        assertEq(unitVault.totalDeferredUnits(token), totalUnits);
        assertEq(coins[0].balanceOf(address(vault)), vaultBeforeFailedClaim);

        uint256 remainingUnits = totalUnits;
        uint256 chunkUnits = totalUnits / 4;
        uint256 totalDebit;
        for (uint256 i; i < 4; ++i) {
            uint256 units = i == 3 ? remainingUnits : chunkUnits;
            totalDebit += _claimCappedChunk(units, remainingUnits, permanentCap);
            remainingUnits -= units;
        }

        assertEq(remainingUnits, 0);
        assertEq(unitVault.deferredUnits(alice, token), 0);
        assertEq(unitVault.totalDeferredUnits(token), 0);
        assertLe(totalDebit, allAtOncePayout);
        assertLe(allAtOncePayout - totalDebit, 3);

        vm.prank(alice);
        vm.expectRevert(BasketVault.NothingToClaim.selector);
        vault.claim(token, 1, alice, 0);
    }

    function test_ClaimRejectsZeroUnitsInPreviewAndExecution() public {
        uint256 availableUnits = _createQueryableFailedLeg(alice);
        address token = address(coins[0]);

        vm.expectRevert(BasketVault.ZeroClaimUnits.selector);
        unitVault.previewClaim(alice, token, 0);
        vm.prank(alice);
        vm.expectRevert(BasketVault.ZeroClaimUnits.selector);
        vault.claim(token, 0, alice, 0);

        assertEq(unitVault.deferredUnits(alice, token), availableUnits);
        assertEq(unitVault.totalDeferredUnits(token), availableUnits);
    }

    function test_ClaimRejectsUnitsAboveCallerBalance() public {
        uint256 availableUnits = _createQueryableFailedLeg(alice);
        address token = address(coins[0]);

        vm.expectRevert(BasketVault.InsufficientClaimUnits.selector);
        unitVault.previewClaim(alice, token, availableUnits + 1);
        vm.prank(alice);
        vm.expectRevert(BasketVault.InsufficientClaimUnits.selector);
        vault.claim(token, availableUnits + 1, alice, 0);

        assertEq(unitVault.deferredUnits(alice, token), availableUnits);
        assertEq(unitVault.totalDeferredUnits(token), availableUnits);
    }

    function test_PartialClaimLeavesOnlyUnclaimedUnitsAndCannotDoubleSpend() public {
        uint256 availableUnits = _createQueryableFailedLeg(alice);
        address token = address(coins[0]);
        uint256 firstUnits = availableUnits / 3;
        uint256 remainingUnits = availableUnits - firstUnits;
        (,,, uint256 firstPayout) = unitVault.previewClaim(alice, token, firstUnits);

        vm.prank(alice);
        vault.claim(token, firstUnits, bob, firstPayout);
        assertEq(unitVault.deferredUnits(alice, token), remainingUnits);
        assertEq(unitVault.totalDeferredUnits(token), remainingUnits);
        assertEq(coins[0].balanceOf(bob), firstPayout);

        vm.prank(alice);
        vm.expectRevert(BasketVault.InsufficientClaimUnits.selector);
        vault.claim(token, availableUnits, alice, 0);

        (,,, uint256 finalPayout) = unitVault.previewClaim(alice, token, remainingUnits);
        vm.prank(alice);
        vault.claim(token, remainingUnits, alice, finalPayout);
        assertEq(unitVault.deferredUnits(alice, token), 0);
        assertEq(unitVault.totalDeferredUnits(token), 0);

        vm.prank(alice);
        vm.expectRevert(BasketVault.NothingToClaim.selector);
        vault.claim(token, 1, alice, 0);
    }

    function test_DeferredClaimOwnerCanPartiallyClaimToIndependentReceiver() public {
        uint256 shares = _moveGenesisShares(alice, metf.balanceOf(address(genesisEndpoint)) / 2);
        address token = address(coins[0]);
        coins[0].setPushDebitLimit(true, 0);
        uint256[5] memory minimums;
        vm.prank(alice);
        vault.redeem(shares, minimums, alice, outsider);
        coins[0].setPushDebitLimit(false, 0);

        uint256 claimedUnits = shares / 2;
        (,,, uint256 payout) = unitVault.previewClaim(outsider, token, claimedUnits);
        vm.prank(outsider);
        vault.claim(token, claimedUnits, bob, payout);

        assertEq(unitVault.deferredUnits(outsider, token), shares - claimedUnits);
        assertEq(unitVault.deferredUnits(alice, token), 0);
        assertEq(unitVault.deferredUnits(bob, token), 0);
        assertEq(coins[0].balanceOf(bob), payout);
    }

    function test_ZeroCreditClaimRevertsAtomicallyAndPreservesUnits() public {
        uint256 shares = _createQueryableFailedLeg(alice);
        uint256 vaultBefore = coins[0].balanceOf(address(vault));
        uint256 aliceBefore = coins[0].balanceOf(alice);
        coins[0].setPushFeeBps(10_000);

        vm.prank(alice);
        vm.expectRevert(BasketVault.NoClaimProgress.selector);
        vault.claim(address(coins[0]), shares, alice, 0);

        assertEq(unitVault.deferredUnits(alice, address(coins[0])), shares);
        assertEq(unitVault.totalDeferredUnits(address(coins[0])), shares);
        assertEq(coins[0].balanceOf(address(vault)), vaultBefore);
        assertEq(coins[0].balanceOf(alice), aliceBefore);
    }

    function test_SenderSurchargeClaimRevertsAtomicallyAndPreservesAllUnits() public {
        uint256 availableUnits = _createQueryableFailedLeg(alice);
        uint256 selectedUnits = availableUnits / 2;
        uint256 vaultBefore = coins[0].balanceOf(address(vault));
        uint256 aliceBefore = coins[0].balanceOf(alice);
        coins[0].setPushExtraDebit(1);

        vm.prank(alice);
        vm.expectRevert(BasketVault.NoClaimProgress.selector);
        vault.claim(address(coins[0]), selectedUnits, alice, 0);

        assertEq(unitVault.deferredUnits(alice, address(coins[0])), availableUnits);
        assertEq(unitVault.totalDeferredUnits(address(coins[0])), availableUnits);
        assertEq(coins[0].balanceOf(address(vault)), vaultBefore);
        assertEq(coins[0].balanceOf(alice), aliceBefore);
    }

    function test_ZeroPayoutClaimRevertsAndPreservesDustUnits() public {
        _moveGenesisShares(alice, 1);
        uint256[5] memory minimums;
        vm.prank(alice);
        vault.redeem(1, minimums, alice, alice);

        vm.prank(alice);
        vm.expectRevert(BasketVault.NoClaimProgress.selector);
        vault.claim(address(coins[0]), 1, alice, 0);

        assertEq(unitVault.deferredUnits(alice, address(coins[0])), 1);
        assertEq(unitVault.totalDeferredUnits(address(coins[0])), 1);
    }

    function test_SuccessfulClaimClearsUnitsAndCannotDoubleClaim() public {
        uint256 units = _createQueryableFailedLeg(alice);

        vm.prank(alice);
        vault.claim(address(coins[0]), units, alice, 0);

        assertEq(unitVault.deferredUnits(alice, address(coins[0])), 0);
        assertEq(unitVault.totalDeferredUnits(address(coins[0])), 0);
        vm.prank(alice);
        vm.expectRevert(BasketVault.NothingToClaim.selector);
        vault.claim(address(coins[0]), units, alice, 0);
    }

    function test_ZeroPayoutDustUnitsDoNotBlockProportionalMint() public {
        _moveGenesisShares(alice, 1);
        uint256[5] memory minimums;
        vm.prank(alice);
        vault.redeem(1, minimums, alice, alice);
        assertEq(unitVault.deferredUnits(alice, address(coins[0])), 1);

        uint256[5] memory offered = _amounts(1 ether, 2 ether, 3 ether, 4 ether, 5 ether);
        (uint256 quoted,) = vault.previewMint(offered);
        vm.prank(alice);
        (uint256 minted,) = vault.mint(offered, quoted, alice);

        assertEq(minted, quoted);
        assertGt(minted, 0);
        assertEq(unitVault.deferredUnits(alice, address(coins[0])), 1);
    }

    function test_PreviewMintUsesPerTokenEffectiveSupplyWithOutstandingUnits() public {
        _createQueryableFailedLeg(alice);
        uint256[5] memory received = _amounts(1 ether, 2 ether, 3 ether, 4 ether, 5 ether);
        uint256 supplyBefore = metf.totalSupply();
        uint256[5] memory backingBefore;
        uint256[5] memory effectiveSupplyBefore;
        for (uint256 i; i < 5; ++i) {
            backingBefore[i] = coins[i].balanceOf(address(vault)) + vault.VIRTUAL_ASSET();
            effectiveSupplyBefore[i] =
                supplyBefore + unitVault.totalDeferredUnits(address(coins[i])) + vault.VIRTUAL_SHARES();
        }

        (uint256 shares, uint256[5] memory used) = vault.previewMint(received);
        uint256 expectedShares = type(uint256).max;
        for (uint256 i; i < 5; ++i) {
            uint256 effectiveSupply =
                metf.totalSupply() + unitVault.totalDeferredUnits(address(coins[i])) + vault.VIRTUAL_SHARES();
            uint256 backing = coins[i].balanceOf(address(vault)) + vault.VIRTUAL_ASSET();
            expectedShares = Math.min(expectedShares, Math.mulDiv(received[i], effectiveSupply, backing));
        }
        assertEq(shares, expectedShares);
        for (uint256 i; i < 5; ++i) {
            uint256 effectiveSupply =
                metf.totalSupply() + unitVault.totalDeferredUnits(address(coins[i])) + vault.VIRTUAL_SHARES();
            uint256 backing = coins[i].balanceOf(address(vault)) + vault.VIRTUAL_ASSET();
            assertEq(used[i], Math.mulDiv(shares, backing, effectiveSupply, Math.Rounding.Ceil));
        }

        vm.prank(alice);
        (uint256 minted, uint256[5] memory actualUsed) = vault.mint(received, shares, alice);
        assertEq(minted, shares);
        for (uint256 i; i < 5; ++i) {
            assertEq(actualUsed[i], used[i]);
            uint256 backingAfter = coins[i].balanceOf(address(vault)) + vault.VIRTUAL_ASSET();
            uint256 effectiveSupplyAfter =
                metf.totalSupply() + unitVault.totalDeferredUnits(address(coins[i])) + vault.VIRTUAL_SHARES();
            assertGe(backingAfter * effectiveSupplyBefore[i], backingBefore[i] * effectiveSupplyAfter);
        }
    }

    function _createTwoEqualOutageClaims() internal returns (uint256 aliceUnits, uint256 bobUnits, uint256 liveBefore) {
        uint256 distributable = metf.balanceOf(address(genesisEndpoint));
        aliceUnits = _moveGenesisShares(alice, distributable / 2);
        bobUnits = _moveGenesisShares(bob, distributable - aliceUnits);
        liveBefore = coins[0].balanceOf(address(vault));
        coins[0].setBalanceReverts(true);
        uint256[5] memory minimums;
        vm.prank(alice);
        vault.redeem(aliceUnits, minimums, alice, alice);
        vm.prank(bob);
        vault.redeem(bobUnits, minimums, bob, bob);
        assertEq(metf.totalSupply(), vault.LOCKED_BOOTSTRAP_SHARES());
        assertEq(unitVault.deferredUnits(alice, address(coins[0])), aliceUnits);
        assertEq(unitVault.deferredUnits(bob, address(coins[0])), bobUnits);
    }

    function _createQueryableFailedLeg(address owner) internal returns (uint256 shares) {
        shares = _moveGenesisShares(owner, metf.balanceOf(address(genesisEndpoint)) / 2);
        coins[0].setPushDebitLimit(true, 0);
        uint256[5] memory minimums;
        vm.prank(owner);
        vault.redeem(shares, minimums, owner, owner);
        coins[0].setPushDebitLimit(false, 0);
        assertEq(unitVault.deferredUnits(owner, address(coins[0])), shares);
    }

    function _claimCappedChunk(uint256 units, uint256 unitsBefore, uint256 permanentCap)
        internal
        returns (uint256 debit)
    {
        address token = address(coins[0]);
        uint256 effectiveSupplyBefore;
        uint256 payout;
        (,, effectiveSupplyBefore, payout) = unitVault.previewClaim(alice, token, units);
        assertGt(payout, 0);
        assertLe(payout, permanentCap);

        uint256 backingBefore = coins[0].balanceOf(address(vault));
        vm.prank(alice);
        (debit,) = vault.claim(token, units, alice, payout);
        assertEq(debit, payout);

        uint256 effectiveSupplyAfter = metf.totalSupply() + unitVault.totalDeferredUnits(token);
        uint256 backingAfter = coins[0].balanceOf(address(vault));
        assertEq(unitVault.deferredUnits(alice, token), unitsBefore - units);
        assertEq(effectiveSupplyAfter, effectiveSupplyBefore - units);

        uint256 floorDustNumerator = backingAfter * effectiveSupplyBefore - backingBefore * effectiveSupplyAfter;
        assertLt(floorDustNumerator, effectiveSupplyBefore);
    }

    function _moveGenesisShares(address receiver, uint256 amount) internal returns (uint256) {
        vm.prank(address(genesisEndpoint));
        assertTrue(metf.transfer(receiver, amount));
        return amount;
    }
}
