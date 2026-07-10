// SPDX-License-Identifier: MIT
pragma solidity 0.8.26;

import {Math} from "@openzeppelin/contracts/utils/math/Math.sol";
import {MeasuredTransfer} from "../../src/libraries/MeasuredTransfer.sol";
import {BasketVault} from "../../src/BasketVault.sol";
import {BasketVaultTestBase, VaultTestToken} from "./BasketVaultBootstrap.t.sol";

contract BasketVaultMintRedeemTest is BasketVaultTestBase {
    using Math for uint256;

    event TransferLoss(address indexed token, address indexed receiver, uint256 debit, uint256 credit);
    event BalanceQueryDegraded(address indexed token, bytes32 indexed operation);

    function setUp() public override {
        super.setUp();
        _bootstrapDefault();
        _fundAndApprove(alice, 1_000 ether);
    }

    function test_AttackerCannotMintOrRedeemBeforeGenesisFinalized() public {
        genesisEndpoint.setState(4);
        uint256[5] memory offered = _amounts(1 ether, 2 ether, 3 ether, 4 ether, 5 ether);

        vm.prank(alice);
        vm.expectRevert();
        vault.mint(offered, 0, alice);

        vm.prank(address(genesisEndpoint));
        metf.transfer(alice, 1 ether);
        uint256[5] memory minimums;
        vm.prank(alice);
        vm.expectRevert();
        vault.redeem(1 ether, minimums, alice, alice);
    }

    function test_PreviewMintUsesMinimumVirtualRatioAndCeilingNeededAmounts() public view {
        uint256[5] memory received = _amounts(1 ether, 3 ether, 6 ether, 10 ether, 15 ether);
        (uint256 shares, uint256[5] memory used) = vault.previewMint(received);

        uint256 supplyWithVirtual = metf.totalSupply() + vault.VIRTUAL_SHARES();
        uint256 expectedShares = type(uint256).max;
        for (uint256 i; i < 5; ++i) {
            uint256 assetsWithVirtual = vault.freeBalance(address(coins[i])) + vault.VIRTUAL_ASSET();
            uint256 candidate = Math.mulDiv(received[i], supplyWithVirtual, assetsWithVirtual);
            expectedShares = Math.min(expectedShares, candidate);
        }

        assertEq(shares, expectedShares);
        for (uint256 i; i < 5; ++i) {
            uint256 assetsWithVirtual = vault.freeBalance(address(coins[i])) + vault.VIRTUAL_ASSET();
            uint256 expectedUsed = Math.mulDiv(expectedShares, assetsWithVirtual, supplyWithVirtual, Math.Rounding.Ceil);
            assertEq(used[i], expectedUsed);
        }
    }

    function test_EachBasketIndexCanUniquelyBindAMint() public {
        for (uint256 bindingIndex; bindingIndex < 5; ++bindingIndex) {
            uint256 supplyWithVirtual = metf.totalSupply() + vault.VIRTUAL_SHARES();
            uint256[5] memory received;
            uint256 bindingAmount = 1e12;
            received[bindingIndex] = bindingAmount;
            uint256 bindingCandidate = Math.mulDiv(
                bindingAmount,
                supplyWithVirtual,
                vault.freeBalance(address(coins[bindingIndex])) + vault.VIRTUAL_ASSET()
            );
            assertGt(bindingCandidate, 0);

            for (uint256 i; i < 5; ++i) {
                if (i == bindingIndex) continue;
                uint256 assetsWithVirtual = vault.freeBalance(address(coins[i])) + vault.VIRTUAL_ASSET();
                received[i] =
                    Math.mulDiv(bindingCandidate + 1, assetsWithVirtual, supplyWithVirtual, Math.Rounding.Ceil);
                uint256 candidate = Math.mulDiv(received[i], supplyWithVirtual, assetsWithVirtual);
                assertGt(candidate, bindingCandidate);
            }

            (uint256 quotedShares,) = vault.previewMint(received);
            assertEq(quotedShares, bindingCandidate);
            vm.prank(alice);
            (uint256 mintedShares,) = vault.mint(received, bindingCandidate, alice);
            assertEq(mintedShares, bindingCandidate);
        }
    }

    function test_NonzeroLegWhoseCandidateRoundsToZeroRevertsPreviewAndMint() public {
        uint256 supplyWithVirtual = metf.totalSupply() + vault.VIRTUAL_SHARES();
        coins[2].mint(address(vault), supplyWithVirtual * 2);
        uint256[5] memory offered = _amounts(1 ether, 2 ether, 1, 4 ether, 5 ether);
        uint256 supplyBefore = metf.totalSupply();
        uint256[5] memory vaultBefore;
        uint256[5] memory aliceBefore;
        for (uint256 i; i < 5; ++i) {
            vaultBefore[i] = coins[i].balanceOf(address(vault));
            aliceBefore[i] = coins[i].balanceOf(alice);
        }

        vm.expectRevert(BasketVault.ZeroShares.selector);
        vault.previewMint(offered);

        vm.prank(alice);
        vm.expectRevert(BasketVault.ZeroShares.selector);
        vault.mint(offered, 0, alice);

        assertEq(metf.totalSupply(), supplyBefore);
        for (uint256 i; i < 5; ++i) {
            assertEq(coins[i].balanceOf(address(vault)), vaultBefore[i]);
            assertEq(coins[i].balanceOf(alice), aliceBefore[i]);
        }
    }

    function test_MintUsesMeasuredFeeOnTransferReceiptsAndRefundsEveryExcess() public {
        coins[0].setPullFeeBps(100);
        uint256[5] memory offered = _amounts(1 ether, 3 ether, 6 ether, 10 ether, 15 ether);
        uint256[5] memory measured = _amounts(offered[0] * 99 / 100, 3 ether, 6 ether, 10 ether, 15 ether);
        (uint256 expectedShares, uint256[5] memory expectedUsed) = vault.previewMint(measured);

        uint256 supplyBefore = metf.totalSupply();
        uint256[5] memory vaultBefore;
        for (uint256 i; i < 5; ++i) {
            vaultBefore[i] = coins[i].balanceOf(address(vault));
        }

        vm.prank(alice);
        (uint256 shares, uint256[5] memory used) = vault.mint(offered, expectedShares, alice);

        assertEq(shares, expectedShares);
        assertEq(metf.totalSupply(), supplyBefore + expectedShares);
        assertEq(metf.balanceOf(alice), expectedShares);
        for (uint256 i; i < 5; ++i) {
            assertEq(used[i], expectedUsed[i]);
            assertEq(coins[i].balanceOf(address(vault)) - vaultBefore[i], expectedUsed[i]);
            assertEq(vault.accountedBalance(address(coins[i])), coins[i].balanceOf(address(vault)));
        }
    }

    function test_MintReconcilesLiveDonationAndStoresExactFinalBalance() public {
        uint256 accountedBefore = vault.accountedBalance(address(coins[0]));
        coins[0].mint(address(vault), 1 ether);
        assertEq(coins[0].balanceOf(address(vault)), accountedBefore + 1 ether);
        uint256[5] memory offered = _amounts(1.1 ether, 2 ether, 3 ether, 4 ether, 5 ether);

        vm.prank(alice);
        (uint256 shares,) = vault.mint(offered, 1, alice);

        assertGt(shares, 0);
        for (uint256 i; i < 5; ++i) {
            assertEq(vault.accountedBalance(address(coins[i])), coins[i].balanceOf(address(vault)));
        }
        assertGt(vault.accountedBalance(address(coins[0])), accountedBefore);
    }

    function test_MinSharesOneAboveQuoteRevertsSupplyAndAllBalancesAtomically() public {
        uint256[5] memory offered = _amounts(1 ether, 2 ether, 3 ether, 4 ether, 5 ether);
        (uint256 expectedShares,) = vault.previewMint(offered);
        uint256 supplyBefore = metf.totalSupply();
        uint256[5] memory vaultBefore;
        uint256[5] memory aliceBefore;
        for (uint256 i; i < 5; ++i) {
            vaultBefore[i] = coins[i].balanceOf(address(vault));
            aliceBefore[i] = coins[i].balanceOf(alice);
        }

        vm.prank(alice);
        vm.expectRevert(BasketVault.SlippageShares.selector);
        vault.mint(offered, expectedShares + 1, alice);

        assertEq(metf.totalSupply(), supplyBefore);
        assertEq(metf.balanceOf(alice), 0);
        for (uint256 i; i < 5; ++i) {
            assertEq(coins[i].balanceOf(address(vault)), vaultBefore[i]);
            assertEq(coins[i].balanceOf(alice), aliceBefore[i]);
        }
    }

    function test_MintRejectsZeroMeasuredLegWithoutPhantomShares() public {
        uint256[5] memory offered = _amounts(1 ether, 2 ether, 3 ether, 4 ether, 0);
        uint256 supplyBefore = metf.totalSupply();

        vm.prank(alice);
        vm.expectRevert(BasketVault.ZeroAmount.selector);
        vault.mint(offered, 0, alice);

        assertEq(metf.totalSupply(), supplyBefore);
        assertEq(metf.balanceOf(alice), 0);
    }

    function test_MintRejectsTaxedRefundAndRollsBackPullsAndSupply() public {
        coins[1].setPushFeeBps(100);
        uint256[5] memory offered = _amounts(1 ether, 10 ether, 10 ether, 10 ether, 10 ether);
        uint256 supplyBefore = metf.totalSupply();
        uint256 aliceCoin0Before = coins[0].balanceOf(alice);
        uint256 vaultCoin0Before = coins[0].balanceOf(address(vault));

        vm.prank(alice);
        vm.expectRevert(BasketVault.InvalidRefund.selector);
        vault.mint(offered, 0, alice);

        assertEq(metf.totalSupply(), supplyBefore);
        assertEq(metf.balanceOf(alice), 0);
        assertEq(coins[0].balanceOf(alice), aliceCoin0Before);
        assertEq(coins[0].balanceOf(address(vault)), vaultCoin0Before);
    }

    function test_MintRejectsVaultCreditAboveSenderDebitWithoutPhantomShares() public {
        uint256[5] memory offered = _amounts(1 ether, 2 ether, 3 ether, 4 ether, 5 ether);
        coins[0].setCustomPull(true, 0.5 ether, 1 ether, 0);
        uint256 supplyBefore = metf.totalSupply();

        vm.prank(alice);
        vm.expectRevert(MeasuredTransfer.InvalidPull.selector);
        vault.mint(offered, 0, alice);

        assertEq(metf.totalSupply(), supplyBefore);
        assertEq(metf.balanceOf(alice), 0);
    }

    function test_MintRejectsNonzeroPullWithZeroVaultCreditAtomically() public {
        uint256[5] memory offered = _amounts(1 ether, 2 ether, 3 ether, 4 ether, 5 ether);
        coins[0].setCustomPull(true, offered[0], 0, 0);
        uint256 supplyBefore = metf.totalSupply();
        uint256 aliceBefore = coins[0].balanceOf(alice);
        uint256 vaultBefore = coins[0].balanceOf(address(vault));

        vm.prank(alice);
        vm.expectRevert(MeasuredTransfer.InvalidPull.selector);
        vault.mint(offered, 0, alice);

        assertEq(metf.totalSupply(), supplyBefore);
        assertEq(coins[0].balanceOf(alice), aliceBefore);
        assertEq(coins[0].balanceOf(address(vault)), vaultBefore);
    }

    function test_MintRejectsSenderDebitAboveRequestedAtomically() public {
        uint256[5] memory offered = _amounts(1 ether, 2 ether, 3 ether, 4 ether, 5 ether);
        coins[0].setCustomPull(true, offered[0] + 1, offered[0], 0);
        uint256 supplyBefore = metf.totalSupply();
        uint256 aliceBefore = coins[0].balanceOf(alice);
        uint256 vaultBefore = coins[0].balanceOf(address(vault));

        vm.prank(alice);
        vm.expectRevert(MeasuredTransfer.InvalidPull.selector);
        vault.mint(offered, 0, alice);

        assertEq(metf.totalSupply(), supplyBefore);
        assertEq(coins[0].balanceOf(alice), aliceBefore);
        assertEq(coins[0].balanceOf(address(vault)), vaultBefore);
    }

    function test_MintRejectsPartialRefundDebitAtomically() public {
        uint256[5] memory offered = _amounts(1 ether, 10 ether, 10 ether, 10 ether, 10 ether);
        (, uint256[5] memory used) = vault.previewMint(offered);
        uint256 refund = offered[1] - used[1];
        assertGt(refund, 1);
        coins[1].setPushDebitLimit(true, refund - 1);
        uint256 supplyBefore = metf.totalSupply();
        uint256 aliceBefore = coins[1].balanceOf(alice);
        uint256 vaultBefore = coins[1].balanceOf(address(vault));

        vm.prank(alice);
        vm.expectRevert(BasketVault.InvalidRefund.selector);
        vault.mint(offered, 0, alice);

        assertEq(metf.totalSupply(), supplyBefore);
        assertEq(coins[1].balanceOf(alice), aliceBefore);
        assertEq(coins[1].balanceOf(address(vault)), vaultBefore);
    }

    function test_MintGasBurningPullRevertsAtomically() public {
        uint256[5] memory offered = _amounts(1 ether, 2 ether, 3 ether, 4 ether, 5 ether);
        coins[0].setTransferFromGasBurn(true);
        uint256 supplyBefore = metf.totalSupply();
        uint256 aliceBefore = coins[0].balanceOf(alice);
        uint256 vaultBefore = coins[0].balanceOf(address(vault));

        vm.prank(alice);
        vm.expectRevert(MeasuredTransfer.TokenCallFailed.selector);
        vault.mint{gas: 2_000_000}(offered, 0, alice);

        assertEq(metf.totalSupply(), supplyBefore);
        assertEq(coins[0].balanceOf(alice), aliceBefore);
        assertEq(coins[0].balanceOf(address(vault)), vaultBefore);
    }

    function test_MintRejectsOversizedBalanceReturnAtomically() public {
        uint256[5] memory offered = _amounts(1 ether, 2 ether, 3 ether, 4 ether, 5 ether);
        uint256 supplyBefore = metf.totalSupply();
        coins[0].setHugeBalanceReturn(true);

        vm.prank(alice);
        vm.expectRevert(MeasuredTransfer.BalanceQueryFailed.selector);
        vault.mint{gas: 2_000_000}(offered, 0, alice);

        coins[0].setHugeBalanceReturn(false);
        assertEq(metf.totalSupply(), supplyBefore);
        assertEq(metf.balanceOf(alice), 0);
    }

    function test_MintRevertsWhenLaterLegBurnsEarlierConstituent() public {
        uint256[5] memory offered = _amounts(1 ether, 2 ether, 3 ether, 4 ether, 5 ether);
        uint256 supplyBefore = metf.totalSupply();
        uint256[5] memory vaultBefore;
        uint256[5] memory aliceBefore;
        for (uint256 i; i < 5; ++i) {
            vaultBefore[i] = coins[i].balanceOf(address(vault));
            aliceBefore[i] = coins[i].balanceOf(alice);
        }
        coins[4].setCallback(address(coins[0]), abi.encodeCall(coins[0].burn, (address(vault), 1)));

        vm.prank(alice);
        vm.expectRevert();
        vault.mint(offered, 0, alice);

        assertEq(metf.totalSupply(), supplyBefore);
        assertEq(metf.balanceOf(alice), 0);
        for (uint256 i; i < 5; ++i) {
            assertEq(coins[i].balanceOf(address(vault)), vaultBefore[i]);
            assertEq(coins[i].balanceOf(alice), aliceBefore[i]);
        }
    }

    function test_MintAndPreviewMintStayProportionalAfterBackingLossWithDeferredUnits() public {
        _createDeferredClaim(bob);
        uint256 actual = coins[0].balanceOf(address(vault));
        coins[0].burn(address(vault), actual / 2);
        uint256[5] memory amounts = _amounts(1 ether, 2 ether, 3 ether, 4 ether, 5 ether);
        uint256 supplyBefore = metf.totalSupply();

        (uint256 previewed,) = vault.previewMint(amounts);
        assertGt(previewed, 0);

        vm.prank(alice);
        (uint256 minted,) = vault.mint(amounts, previewed, alice);

        assertEq(minted, previewed);
        assertEq(metf.totalSupply(), supplyBefore + minted);
    }

    function test_FalseNoReturnAndMalformedReturnAreAcceptedWhenBalancesMove() public {
        coins[0].setReturnStyle(VaultTestToken.ReturnStyle.False);
        coins[1].setReturnStyle(VaultTestToken.ReturnStyle.None);
        coins[2].setReturnStyle(VaultTestToken.ReturnStyle.Malformed);

        uint256[5] memory offered = _amounts(1 ether, 2 ether, 3 ether, 4 ether, 5 ether);
        vm.prank(alice);
        (uint256 shares,) = vault.mint(offered, 1, alice);

        uint256[5] memory entitlement = vault.previewRedeem(shares);
        uint256[5] memory minimums;
        vm.prank(alice);
        (uint256[5] memory paid, uint256[5] memory deferred) = vault.redeem(shares, minimums, bob, bob);

        for (uint256 i; i < 5; ++i) {
            assertEq(paid[i], entitlement[i]);
            assertEq(deferred[i], 0);
            assertEq(vault.deferredUnits(bob, address(coins[i])), 0);
        }
    }

    function test_PreviewRedeemUsesFreeBalanceSnapshotAndFloorRounding() public view {
        uint256 shares = metf.balanceOf(address(genesisEndpoint)) / 7;
        uint256[5] memory preview = vault.previewRedeem(shares);

        for (uint256 i; i < 5; ++i) {
            uint256 expected = Math.mulDiv(
                vault.freeBalance(address(coins[i])),
                shares,
                metf.totalSupply() + vault.totalDeferredUnits(address(coins[i]))
            );
            assertEq(preview[i], expected);
        }
    }

    function test_RedeemDefersZeroAndPartialDebitLegsAsFullShareUnits() public {
        uint256[5] memory offered = _amounts(1 ether, 2 ether, 3 ether, 4 ether, 5 ether);
        vm.prank(alice);
        (uint256 shares,) = vault.mint(offered, 1, alice);

        uint256[5] memory entitlement = vault.previewRedeem(shares);
        coins[0].setPushDebitLimit(true, 0);
        coins[1].setPushDebitLimit(true, entitlement[1] / 2);
        uint256[5] memory minimums;

        vm.prank(alice);
        (uint256[5] memory paid, uint256[5] memory deferred) = vault.redeem(shares, minimums, bob, bob);

        assertEq(paid[0], 0);
        assertEq(deferred[0], shares);
        assertEq(paid[1], 0);
        assertEq(deferred[1], shares);
        for (uint256 i = 2; i < 5; ++i) {
            assertEq(paid[i], entitlement[i]);
            assertEq(deferred[i], 0);
        }
        assertEq(vault.deferredUnits(bob, address(coins[0])), shares);
        assertEq(vault.totalDeferredUnits(address(coins[0])), shares);
        assertEq(vault.deferredUnits(bob, address(coins[1])), shares);
        assertEq(vault.totalDeferredUnits(address(coins[1])), shares);
        assertEq(metf.balanceOf(alice), 0);
    }

    function test_RevertingConstituentDefersOneLegAndNeverBlocksTheOtherFour() public {
        uint256[5] memory offered = _amounts(1 ether, 2 ether, 3 ether, 4 ether, 5 ether);
        vm.prank(alice);
        (uint256 shares,) = vault.mint(offered, 1, alice);

        uint256[5] memory entitlement = vault.previewRedeem(shares);
        coins[0].setPushReverts(true);
        uint256[5] memory minimums;

        vm.prank(alice);
        (uint256[5] memory paid, uint256[5] memory deferred) = vault.redeem(shares, minimums, bob, bob);

        assertEq(paid[0], 0);
        assertEq(deferred[0], shares);
        assertEq(vault.deferredUnits(bob, address(coins[0])), shares);
        for (uint256 i = 1; i < 5; ++i) {
            assertEq(paid[i], entitlement[i]);
            assertEq(deferred[i], 0);
        }

        coins[0].setPushReverts(false);
        vm.prank(bob);
        vault.claim(address(coins[0]), shares, bob, entitlement[0]);
        assertEq(vault.deferredUnits(bob, address(coins[0])), 0);
    }

    function test_FailedLegDefersDespitePositivePreviewMinimumWhileHealthyLegsHonorMinimums() public {
        uint256[5] memory offered = _amounts(1 ether, 2 ether, 3 ether, 4 ether, 5 ether);
        vm.prank(alice);
        (uint256 shares,) = vault.mint(offered, 1, alice);

        uint256[5] memory minimums = vault.previewRedeem(shares);
        coins[0].setPushReverts(true);

        vm.prank(alice);
        (uint256[5] memory paid, uint256[5] memory deferred) = vault.redeem(shares, minimums, bob, bob);

        assertEq(paid[0], 0);
        assertEq(deferred[0], shares);
        assertEq(vault.deferredUnits(bob, address(coins[0])), shares);
        for (uint256 i = 1; i < 5; ++i) {
            assertGe(paid[i], minimums[i]);
            assertEq(deferred[i], 0);
        }
    }

    function test_RedeemRevertsWhenLaterLegDonatesEarlierConstituent() public {
        uint256[5] memory offered = _amounts(1 ether, 2 ether, 3 ether, 4 ether, 5 ether);
        vm.prank(alice);
        (uint256 shares,) = vault.mint(offered, 1, alice);
        uint256 supplyBefore = metf.totalSupply();
        uint256[5] memory vaultBefore;
        for (uint256 i; i < 5; ++i) {
            vaultBefore[i] = coins[i].balanceOf(address(vault));
        }
        coins[4].setCallback(address(coins[0]), abi.encodeCall(coins[0].mint, (address(vault), 1)));
        uint256[5] memory minimums;

        vm.prank(alice);
        vm.expectRevert();
        vault.redeem(shares, minimums, bob, bob);

        assertEq(metf.totalSupply(), supplyBefore);
        assertEq(metf.balanceOf(alice), shares);
        for (uint256 i; i < 5; ++i) {
            assertEq(coins[i].balanceOf(address(vault)), vaultBefore[i]);
            assertEq(coins[i].balanceOf(bob), 0);
        }
    }

    function test_RedeemDefersGasBurningTransferAndStillPaysOtherLegs() public {
        uint256[5] memory offered = _amounts(1 ether, 2 ether, 3 ether, 4 ether, 5 ether);
        vm.prank(alice);
        (uint256 shares,) = vault.mint(offered, 1, alice);
        uint256[5] memory entitlement = vault.previewRedeem(shares);
        coins[0].setTransferGasBurn(true);
        uint256[5] memory minimums;

        vm.prank(alice);
        (uint256[5] memory paid, uint256[5] memory deferred) = vault.redeem{gas: 6_000_000}(shares, minimums, bob, bob);

        assertEq(paid[0], 0);
        assertEq(deferred[0], shares);
        assertEq(vault.deferredUnits(bob, address(coins[0])), shares);
        for (uint256 i = 1; i < 5; ++i) {
            assertEq(paid[i], entitlement[i]);
            assertEq(deferred[i], 0);
        }
    }

    function test_RedeemDefersLegWhosePostTransferBalanceQueryBurnsGas() public {
        uint256[5] memory offered = _amounts(1 ether, 2 ether, 3 ether, 4 ether, 5 ether);
        vm.prank(alice);
        (uint256 shares,) = vault.mint(offered, 1, alice);
        uint256[5] memory entitlement = vault.previewRedeem(shares);
        coins[0].setBalanceGasBurnAfterTransfer(true);
        uint256[5] memory minimums;

        vm.prank(alice);
        (uint256[5] memory paid, uint256[5] memory deferred) = vault.redeem{gas: 6_000_000}(shares, minimums, bob, bob);

        assertEq(paid[0], 0);
        assertEq(deferred[0], shares);
        assertEq(vault.deferredUnits(bob, address(coins[0])), shares);
        for (uint256 i = 1; i < 5; ++i) {
            assertEq(paid[i], entitlement[i]);
            assertEq(deferred[i], 0);
        }
    }

    function test_RedeemRejectsZeroSharesAndInvalidReceivers() public {
        uint256[5] memory minimums;

        vm.expectRevert(BasketVault.ZeroShares.selector);
        vault.redeem(0, minimums, bob, bob);

        vm.expectRevert(BasketVault.InvalidReceiver.selector);
        vault.redeem(1, minimums, address(0), bob);

        vm.expectRevert(BasketVault.InvalidReceiver.selector);
        vault.redeem(1, minimums, bob, address(0));
    }

    function test_RedeemRequiresEnoughGasBeforeBurnAndLeavesSharesUntouched() public {
        uint256[5] memory offered = _amounts(1 ether, 2 ether, 3 ether, 4 ether, 5 ether);
        vm.prank(alice);
        (uint256 shares,) = vault.mint(offered, 1, alice);
        uint256 supplyBefore = metf.totalSupply();
        uint256[5] memory minimums;

        vm.prank(alice);
        vm.expectRevert(BasketVault.InsufficientRedeemGas.selector);
        vault.redeem{gas: 3_500_000}(shares, minimums, bob, bob);

        assertEq(metf.balanceOf(alice), shares);
        assertEq(metf.totalSupply(), supplyBefore);
    }

    function test_IsolatedLegExecutorsRejectEveryExternalCaller() public {
        vm.prank(outsider);
        vm.expectRevert(BasketVault.OnlySelf.selector);
        vault.executeRedeemLeg(address(coins[0]), outsider, 1);

        vm.prank(outsider);
        vm.expectRevert(BasketVault.OnlySelf.selector);
        vault.executeClaimLeg(address(coins[0]), outsider, 1);
    }

    function test_RedeemMinimumDoesNotBlockIncompleteDebitDeferral() public {
        uint256[5] memory offered = _amounts(1 ether, 2 ether, 3 ether, 4 ether, 5 ether);
        vm.prank(alice);
        (uint256 shares,) = vault.mint(offered, 1, alice);

        uint256[5] memory entitlement = vault.previewRedeem(shares);
        coins[0].setPushDebitLimit(true, 0);
        uint256[5] memory minimums;
        minimums[0] = entitlement[0];

        vm.prank(alice);
        (uint256[5] memory paid, uint256[5] memory deferred) = vault.redeem(shares, minimums, bob, bob);

        assertEq(metf.balanceOf(alice), 0);
        assertEq(paid[0], 0);
        assertEq(deferred[0], shares);
        assertEq(vault.deferredUnits(bob, address(coins[0])), shares);
        assertEq(coins[0].balanceOf(bob), 0);
    }

    function test_RedeemSenderSurchargeDefersFullBadLegAndPaysHealthyLegs() public {
        uint256[5] memory offered = _amounts(1 ether, 2 ether, 3 ether, 4 ether, 5 ether);
        vm.prank(alice);
        (uint256 shares,) = vault.mint(offered, 1, alice);

        uint256[5] memory entitlement = vault.previewRedeem(shares);
        coins[0].setPushExtraDebit(1);
        uint256[5] memory minimums;
        uint256 bobBefore = coins[0].balanceOf(bob);
        uint256 vaultBefore = coins[0].balanceOf(address(vault));

        vm.prank(alice);
        (uint256[5] memory paid, uint256[5] memory deferred) = vault.redeem(shares, minimums, bob, bob);

        assertEq(metf.balanceOf(alice), 0);
        assertEq(coins[0].balanceOf(bob), bobBefore);
        assertEq(coins[0].balanceOf(address(vault)), vaultBefore);
        assertEq(paid[0], 0);
        assertEq(deferred[0], shares);
        assertEq(vault.deferredUnits(bob, address(coins[0])), shares);
        for (uint256 i = 1; i < 5; ++i) {
            assertEq(paid[i], entitlement[i]);
            assertEq(deferred[i], 0);
        }
    }

    function test_RedeemAllowsDisclosedTransferTaxAndUsesNetCreditForMinimum() public {
        uint256[5] memory offered = _amounts(1 ether, 2 ether, 3 ether, 4 ether, 5 ether);
        vm.prank(alice);
        (uint256 shares,) = vault.mint(offered, 1, alice);

        uint256[5] memory entitlement = vault.previewRedeem(shares);
        coins[0].setPushFeeBps(100);
        uint256 expectedCredit = entitlement[0] - Math.mulDiv(entitlement[0], 100, 10_000);
        uint256[5] memory minimums;
        minimums[0] = expectedCredit;

        vm.expectEmit(true, true, false, true, address(vault));
        emit TransferLoss(address(coins[0]), bob, entitlement[0], expectedCredit);
        vm.prank(alice);
        (uint256[5] memory paid, uint256[5] memory deferred) = vault.redeem(shares, minimums, bob, bob);

        assertEq(paid[0], expectedCredit);
        assertEq(deferred[0], 0);
        assertEq(vault.deferredUnits(bob, address(coins[0])), 0);
    }

    function test_RedeemTaxBelowMinimumRevertsBurnAndTransferAtomically() public {
        uint256[5] memory offered = _amounts(1 ether, 2 ether, 3 ether, 4 ether, 5 ether);
        vm.prank(alice);
        (uint256 shares,) = vault.mint(offered, 1, alice);

        uint256[5] memory entitlement = vault.previewRedeem(shares);
        coins[0].setPushFeeBps(100);
        uint256 bobBefore = coins[0].balanceOf(bob);
        uint256[5] memory minimums;
        minimums[0] = entitlement[0];

        vm.prank(alice);
        vm.expectRevert(BasketVault.SlippageAmount.selector);
        vault.redeem(shares, minimums, bob, bob);

        assertEq(metf.balanceOf(alice), shares);
        assertEq(coins[0].balanceOf(bob), bobBefore);
    }

    function test_RedeemSeparatesAssetReceiverFromDeferredClaimOwner() public {
        uint256[5] memory offered = _amounts(1 ether, 2 ether, 3 ether, 4 ether, 5 ether);
        vm.prank(alice);
        (uint256 shares,) = vault.mint(offered, 1, alice);

        coins[0].setPushDebitLimit(true, 0);
        uint256[5] memory minimums;
        vm.prank(alice);
        vault.redeem(shares, minimums, bob, outsider);

        assertEq(vault.deferredUnits(outsider, address(coins[0])), shares);
        assertEq(vault.deferredUnits(bob, address(coins[0])), 0);
        assertGt(coins[1].balanceOf(bob), 0);
    }

    function test_AggregateDeferredUnitsKeepThirdHolderRedeemProRata() public {
        uint256[5] memory offered = _amounts(3 ether, 6 ether, 9 ether, 12 ether, 15 ether);
        vm.prank(alice);
        (uint256 shares,) = vault.mint(offered, 1, alice);
        uint256 bobShares = shares / 3;
        uint256 outsiderShares = shares / 3;
        vm.startPrank(alice);
        assertTrue(metf.transfer(bob, bobShares));
        assertTrue(metf.transfer(outsider, outsiderShares));
        vm.stopPrank();

        coins[0].setPushDebitLimit(true, 0);
        uint256[5] memory minimums;
        vm.prank(bob);
        vault.redeem(bobShares, minimums, bob, bob);
        uint256 bobClaim = vault.deferredUnits(bob, address(coins[0]));
        vm.prank(outsider);
        vault.redeem(outsiderShares, minimums, outsider, outsider);
        uint256 outsiderClaim = vault.deferredUnits(outsider, address(coins[0]));
        assertGt(bobClaim, 0);
        assertGt(outsiderClaim, 0);
        assertEq(vault.totalDeferredUnits(address(coins[0])), bobClaim + outsiderClaim);

        coins[0].setPushDebitLimit(false, 0);
        uint256 aliceShares = metf.balanceOf(alice);
        uint256 expectedThirdPayment = Math.mulDiv(
            coins[0].balanceOf(address(vault)),
            aliceShares,
            metf.totalSupply() + vault.totalDeferredUnits(address(coins[0]))
        );
        uint256[5] memory thirdPreview = vault.previewRedeem(aliceShares);
        assertEq(thirdPreview[0], expectedThirdPayment);
        vm.prank(alice);
        (uint256[5] memory paid,) = vault.redeem(aliceShares, minimums, alice, alice);
        assertEq(paid[0], expectedThirdPayment);
        assertEq(vault.deferredUnits(bob, address(coins[0])), bobClaim);
        assertEq(vault.deferredUnits(outsider, address(coins[0])), outsiderClaim);
        assertEq(vault.totalDeferredUnits(address(coins[0])), bobClaim + outsiderClaim);

        (,,, uint256 bobPayout) = vault.previewClaim(bob, address(coins[0]), bobClaim);
        vm.prank(bob);
        vault.claim(address(coins[0]), bobClaim, bob, bobPayout);
        assertEq(vault.deferredUnits(bob, address(coins[0])), 0);
        assertEq(vault.deferredUnits(outsider, address(coins[0])), outsiderClaim);
        assertEq(vault.totalDeferredUnits(address(coins[0])), outsiderClaim);
    }

    function test_ClaimRejectsPartialDebitThenPaysAllUnitsExactlyOnce() public {
        _createDeferredClaim(bob);
        uint256 units = vault.deferredUnits(bob, address(coins[0]));
        (,,, uint256 owed) = vault.previewClaim(bob, address(coins[0]), units);
        coins[0].setPushDebitLimit(true, owed / 3);
        uint256 aliceBefore = coins[0].balanceOf(alice);

        vm.prank(bob);
        vm.expectRevert(BasketVault.NoClaimProgress.selector);
        vault.claim(address(coins[0]), units, alice, 0);
        assertEq(vault.deferredUnits(bob, address(coins[0])), units);

        coins[0].setPushDebitLimit(false, 0);
        vm.prank(bob);
        (uint256 secondDebit, uint256 secondCredit) = vault.claim(address(coins[0]), units, alice, owed);

        assertEq(secondDebit, owed);
        assertEq(secondCredit, secondDebit);
        assertEq(coins[0].balanceOf(alice) - aliceBefore, secondCredit);
        assertEq(vault.deferredUnits(bob, address(coins[0])), 0);
        assertEq(vault.totalDeferredUnits(address(coins[0])), 0);

        vm.prank(bob);
        vm.expectRevert(BasketVault.NothingToClaim.selector);
        vault.claim(address(coins[0]), units, alice, 0);
    }

    function test_ClaimRequiresProgressAndPreservesClaimOnFailure() public {
        _createDeferredClaim(bob);
        uint256 units = vault.deferredUnits(bob, address(coins[0]));
        coins[0].setPushDebitLimit(true, 0);
        uint256 aliceBefore = coins[0].balanceOf(alice);

        vm.prank(bob);
        vm.expectRevert(BasketVault.NoClaimProgress.selector);
        vault.claim(address(coins[0]), units, alice, 0);

        assertEq(vault.deferredUnits(bob, address(coins[0])), units);
        assertEq(vault.totalDeferredUnits(address(coins[0])), units);
        assertEq(coins[0].balanceOf(alice), aliceBefore);
    }

    function test_ClaimGasBurningTransferPreservesUnits() public {
        _createDeferredClaim(bob);
        uint256 units = vault.deferredUnits(bob, address(coins[0]));
        coins[0].setTransferGasBurn(true);
        uint256 aliceBefore = coins[0].balanceOf(alice);

        vm.prank(bob);
        vm.expectRevert(BasketVault.NoClaimProgress.selector);
        vault.claim{gas: 1_000_000}(address(coins[0]), units, alice, 0);

        assertEq(vault.deferredUnits(bob, address(coins[0])), units);
        assertEq(vault.totalDeferredUnits(address(coins[0])), units);
        assertEq(coins[0].balanceOf(alice), aliceBefore);
    }

    function test_ClaimMinimumAppliesToNetRecipientCreditAndPreservesUnits() public {
        _createDeferredClaim(bob);
        uint256 units = vault.deferredUnits(bob, address(coins[0]));
        (,,, uint256 owed) = vault.previewClaim(bob, address(coins[0]), units);
        coins[0].setPushFeeBps(100);
        uint256 aliceBefore = coins[0].balanceOf(alice);

        vm.prank(bob);
        vm.expectRevert(BasketVault.SlippageAmount.selector);
        vault.claim(address(coins[0]), units, alice, owed);

        assertEq(vault.deferredUnits(bob, address(coins[0])), units);
        assertEq(vault.totalDeferredUnits(address(coins[0])), units);
        assertEq(coins[0].balanceOf(alice), aliceBefore);
    }

    function test_ClaimAllowsDisclosedTransferTaxAndConsumesOnlyVaultDebit() public {
        _createDeferredClaim(bob);
        uint256 units = vault.deferredUnits(bob, address(coins[0]));
        (,,, uint256 owed) = vault.previewClaim(bob, address(coins[0]), units);
        coins[0].setPushFeeBps(100);
        uint256 expectedCredit = owed - Math.mulDiv(owed, 100, 10_000);
        uint256 aliceBefore = coins[0].balanceOf(alice);

        vm.expectEmit(true, true, false, true, address(vault));
        emit TransferLoss(address(coins[0]), alice, owed, expectedCredit);
        vm.prank(bob);
        (uint256 debit, uint256 credit) = vault.claim(address(coins[0]), units, alice, expectedCredit);

        assertEq(debit, owed);
        assertEq(credit, expectedCredit);
        assertEq(coins[0].balanceOf(alice) - aliceBefore, expectedCredit);
        assertEq(vault.deferredUnits(bob, address(coins[0])), 0);
        assertEq(vault.totalDeferredUnits(address(coins[0])), 0);
    }

    function test_ClaimRevertsWhenClaimedLegMutatesAnotherConstituent() public {
        _createDeferredClaim(bob);
        uint256 units = vault.deferredUnits(bob, address(coins[0]));
        uint256 tokenOneBefore = coins[1].balanceOf(address(vault));
        coins[0].setCallback(address(coins[1]), abi.encodeCall(coins[1].burn, (address(vault), 1)));

        vm.prank(bob);
        vm.expectRevert();
        vault.claim(address(coins[0]), units, alice, 0);

        assertEq(vault.deferredUnits(bob, address(coins[0])), units);
        assertEq(vault.totalDeferredUnits(address(coins[0])), units);
        assertEq(coins[1].balanceOf(address(vault)), tokenOneBefore);
    }

    function test_LargeReturnDataIsBoundedAndMeasuredMovementStillSucceeds() public {
        coins[0].setReturnStyle(VaultTestToken.ReturnStyle.Huge);
        uint256[5] memory offered = _amounts(1 ether, 2 ether, 3 ether, 4 ether, 5 ether);

        vm.prank(alice);
        (uint256 shares,) = vault.mint{gas: 3_000_000}(offered, 1, alice);
        assertGt(shares, 0);

        uint256[5] memory entitlement = vault.previewRedeem(shares);
        uint256[5] memory minimums;
        vm.prank(alice);
        (uint256[5] memory paid, uint256[5] memory deferred) = vault.redeem{gas: 6_000_000}(shares, minimums, bob, bob);

        for (uint256 i; i < 5; ++i) {
            assertEq(paid[i], entitlement[i]);
            assertEq(deferred[i], 0);
        }
    }

    function test_MintRedeemAndClaimNestedCallbacksHitSameReentrancyGuard() public {
        uint256[5] memory offered = _amounts(1 ether, 2 ether, 3 ether, 4 ether, 5 ether);
        coins[0].setCallback(address(vault), abi.encodeCall(vault.mint, (offered, 0, alice)));
        vm.prank(alice);
        (uint256 shares,) = vault.mint(offered, 1, alice);
        _assertReentrancyCallback(coins[0]);

        uint256[5] memory minimums;
        coins[0].setCallback(address(vault), abi.encodeCall(vault.redeem, (shares, minimums, bob, bob)));
        vm.prank(alice);
        vault.redeem(shares, minimums, bob, bob);
        _assertReentrancyCallback(coins[0]);

        _createDeferredClaim(bob);
        uint256 units = vault.deferredUnits(bob, address(coins[0]));
        assertGt(units, 0);
        coins[0].setCallback(address(vault), abi.encodeCall(vault.claim, (address(coins[0]), units, bob, 0)));
        vm.prank(bob);
        vault.claim(address(coins[0]), units, bob, 0);
        _assertReentrancyCallback(coins[0]);
    }

    function test_CrossEntryMintRedeemClaimCallbacksHitOneSharedReentrancyGuard() public {
        uint256[5] memory offered = _amounts(1 ether, 2 ether, 3 ether, 4 ether, 5 ether);
        uint256[5] memory minimums;

        coins[0].setCallback(address(vault), abi.encodeCall(vault.redeem, (1, minimums, bob, bob)));
        vm.prank(alice);
        (uint256 shares,) = vault.mint(offered, 1, alice);
        _assertReentrancyCallback(coins[0]);

        coins[0].setCallback(address(vault), abi.encodeCall(vault.claim, (address(coins[0]), 1, bob, 0)));
        vm.prank(alice);
        vault.redeem(shares, minimums, bob, bob);
        _assertReentrancyCallback(coins[0]);

        _createDeferredClaim(bob);
        uint256 units = vault.deferredUnits(bob, address(coins[0]));
        assertGt(units, 0);
        coins[0].setCallback(address(vault), abi.encodeCall(vault.mint, (offered, 0, bob)));
        vm.prank(bob);
        vault.claim(address(coins[0]), units, bob, 0);
        _assertReentrancyCallback(coins[0]);
    }

    function test_BackingLossIsExposedWithoutFreeBalanceUnderflow() public {
        _createDeferredClaim(bob);
        uint256 actual = coins[0].balanceOf(address(vault));
        coins[0].burn(address(vault), actual - 1);

        assertEq(vault.freeBalance(address(coins[0])), 1);
        uint256 units = vault.deferredUnits(bob, address(coins[0]));
        (,,, uint256 payout) = vault.previewClaim(bob, address(coins[0]), units);
        assertLe(payout, 1);
    }

    function test_PermanentlyUnqueryableLegIsFullyDeferredWhileHealthyLegsPay() public {
        uint256[5] memory offered = _amounts(1 ether, 2 ether, 3 ether, 4 ether, 5 ether);
        vm.prank(alice);
        (uint256 shares,) = vault.mint(offered, 1, alice);
        uint256[5] memory entitlement = vault.previewRedeem(shares);
        uint256 accounted = vault.accountedBalance(address(coins[0]));
        coins[0].setBalanceReverts(true);

        (bool queryable, uint256 liveOrAccounted, uint256 recorded, uint256 deferredUnitSupply) =
            vault.balanceStatus(address(coins[0]));
        assertFalse(queryable);
        assertEq(liveOrAccounted, accounted);
        assertEq(recorded, accounted);
        assertEq(deferredUnitSupply, 0);
        assertEq(vault.freeBalance(address(coins[0])), accounted);
        assertEq(vault.previewRedeem(shares)[0], entitlement[0]);

        uint256[5] memory minimums;
        vm.expectEmit(true, true, false, false, address(vault));
        emit BalanceQueryDegraded(address(coins[0]), vault.OPERATION_REDEEM());
        vm.prank(alice);
        (uint256[5] memory paid, uint256[5] memory deferred) = vault.redeem(shares, minimums, bob, bob);

        assertEq(metf.balanceOf(alice), 0);
        assertEq(paid[0], 0);
        assertEq(deferred[0], shares);
        assertEq(vault.deferredUnits(bob, address(coins[0])), shares);
        assertEq(vault.totalDeferredUnits(address(coins[0])), shares);
        assertEq(vault.accountedBalance(address(coins[0])), accounted);
        for (uint256 i = 1; i < 5; ++i) {
            assertEq(paid[i], entitlement[i]);
            assertEq(deferred[i], 0);
        }
        coins[0].setBalanceReverts(false);
        assertEq(coins[0].balanceOf(address(vault)), accounted);
    }

    function test_MalformedBalanceReturnUsesSameDegradedRedeemPath() public {
        uint256[5] memory offered = _amounts(1 ether, 2 ether, 3 ether, 4 ether, 5 ether);
        vm.prank(alice);
        (uint256 shares,) = vault.mint(offered, 1, alice);
        uint256[5] memory entitlement = vault.previewRedeem(shares);
        coins[0].setMalformedBalanceReturn(true);
        uint256[5] memory minimums;

        vm.prank(alice);
        (uint256[5] memory paid, uint256[5] memory deferred) = vault.redeem(shares, minimums, bob, bob);

        assertEq(paid[0], 0);
        assertEq(deferred[0], shares);
        for (uint256 i = 1; i < 5; ++i) {
            assertEq(paid[i], entitlement[i]);
        }
    }

    function test_OverFiftyThousandGasBalanceQueryUsesSameDegradedRedeemPath() public {
        uint256[5] memory offered = _amounts(1 ether, 2 ether, 3 ether, 4 ether, 5 ether);
        vm.prank(alice);
        (uint256 shares,) = vault.mint(offered, 1, alice);
        uint256[5] memory entitlement = vault.previewRedeem(shares);
        coins[0].setBalanceGasWaste(60_000);
        uint256[5] memory minimums;

        vm.prank(alice);
        (uint256[5] memory paid, uint256[5] memory deferred) = vault.redeem(shares, minimums, bob, bob);

        assertEq(paid[0], 0);
        assertEq(deferred[0], shares);
        for (uint256 i = 1; i < 5; ++i) {
            assertEq(paid[i], entitlement[i]);
        }
    }

    function test_SequentialOutageRedeemersPreserveAllBurnedShareUnits() public {
        uint256 initialSupply = metf.totalSupply();
        uint256 genesisShares = metf.balanceOf(address(genesisEndpoint));
        uint256 aliceShares = genesisShares / 2;
        uint256 bobShares = genesisShares - aliceShares;
        vm.startPrank(address(genesisEndpoint));
        assertTrue(metf.transfer(alice, aliceShares));
        assertTrue(metf.transfer(bob, bobShares));
        vm.stopPrank();

        coins[0].setBalanceReverts(true);
        uint256[5] memory minimums;
        vm.prank(alice);
        vault.redeem(aliceShares, minimums, alice, alice);
        vm.prank(bob);
        vault.redeem(bobShares, minimums, bob, bob);

        uint256 totalClaims =
            vault.deferredUnits(alice, address(coins[0])) + vault.deferredUnits(bob, address(coins[0]));
        assertEq(vault.totalDeferredUnits(address(coins[0])), totalClaims);
        assertEq(totalClaims, genesisShares);
        assertEq(metf.totalSupply(), initialSupply - genesisShares);
    }

    function test_HealthyClaimSucceedsWhileUnrelatedConstituentIsUnqueryable() public {
        uint256 owed = _createDeferredClaim(bob);
        uint256 units = vault.deferredUnits(bob, address(coins[0]));
        uint256 accountedBefore = vault.accountedBalance(address(coins[0]));
        coins[4].setBalanceReverts(true);

        vm.prank(bob);
        (uint256 debit, uint256 credit) = vault.claim(address(coins[0]), units, alice, owed);

        assertEq(debit, owed);
        assertEq(credit, owed);
        assertEq(vault.deferredUnits(bob, address(coins[0])), 0);
        assertEq(vault.totalDeferredUnits(address(coins[0])), 0);
        assertEq(vault.accountedBalance(address(coins[0])), accountedBefore - owed);
        (bool siblingQueryable,,,) = vault.balanceStatus(address(coins[4]));
        assertFalse(siblingQueryable);
    }

    function test_ClaimOfUnqueryableTokenPreservesUnitsAndAccountedTelemetry() public {
        _createDeferredClaim(bob);
        uint256 units = vault.deferredUnits(bob, address(coins[0]));
        uint256 accountedBefore = vault.accountedBalance(address(coins[0]));
        coins[0].setBalanceReverts(true);

        vm.prank(bob);
        vm.expectRevert(BasketVault.NoClaimProgress.selector);
        vault.claim(address(coins[0]), units, alice, 0);

        assertEq(vault.deferredUnits(bob, address(coins[0])), units);
        assertEq(vault.totalDeferredUnits(address(coins[0])), units);
        assertEq(vault.accountedBalance(address(coins[0])), accountedBefore);
    }

    function test_QueryabilityRecoveryReconcilesActualBalanceAndPermitsClaim() public {
        _createDeferredClaim(bob);
        uint256 units = vault.deferredUnits(bob, address(coins[0]));
        coins[0].setBalanceReverts(true);
        coins[0].mint(address(vault), 2 ether);
        coins[0].setBalanceReverts(false);
        uint256 liveBefore = coins[0].balanceOf(address(vault));
        (,,, uint256 payout) = vault.previewClaim(bob, address(coins[0]), units);

        vm.prank(bob);
        (uint256 debit,) = vault.claim(address(coins[0]), units, alice, payout);

        assertEq(debit, payout);
        assertEq(vault.accountedBalance(address(coins[0])), liveBefore - payout);
        assertEq(vault.totalDeferredUnits(address(coins[0])), 0);
    }

    function test_NegativeQueryabilityRecoveryHaircutsUnitsAndStillPermitsMinting() public {
        _createDeferredClaim(bob);
        uint256 units = vault.deferredUnits(bob, address(coins[0]));
        uint256 actual = coins[0].balanceOf(address(vault));
        coins[0].setBalanceReverts(true);
        coins[0].burn(address(vault), actual / 2);
        coins[0].setBalanceReverts(false);

        (bool queryable, uint256 live, uint256 accounted, uint256 deferredUnitSupply) =
            vault.balanceStatus(address(coins[0]));
        assertTrue(queryable);
        assertEq(live, actual - actual / 2);
        assertGt(accounted, live);
        assertEq(deferredUnitSupply, units);

        uint256 supplyBefore = metf.totalSupply();
        uint256[5] memory offered = _amounts(1 ether, 2 ether, 3 ether, 4 ether, 5 ether);
        (uint256 previewed,) = vault.previewMint(offered);
        vm.prank(alice);
        (uint256 minted,) = vault.mint(offered, previewed, alice);
        assertEq(minted, previewed);
        assertEq(metf.totalSupply(), supplyBefore + minted);
    }

    function test_MintAndPreviewRemainFailClosedWhenConstituentIsUnqueryable() public {
        uint256 accountedBefore = vault.accountedBalance(address(coins[2]));
        uint256 supplyBefore = metf.totalSupply();
        uint256[5] memory offered = _amounts(1 ether, 2 ether, 3 ether, 4 ether, 5 ether);
        uint256[5] memory vaultBefore;
        uint256[5] memory aliceBefore;
        for (uint256 i; i < 5; ++i) {
            vaultBefore[i] = coins[i].balanceOf(address(vault));
            aliceBefore[i] = coins[i].balanceOf(alice);
        }
        coins[2].setBalanceReverts(true);

        vm.expectRevert(MeasuredTransfer.BalanceQueryFailed.selector);
        vault.previewMint(offered);
        vm.prank(alice);
        vm.expectRevert(MeasuredTransfer.BalanceQueryFailed.selector);
        vault.mint(offered, 0, alice);

        coins[2].setBalanceReverts(false);
        assertEq(metf.totalSupply(), supplyBefore);
        assertEq(vault.accountedBalance(address(coins[2])), accountedBefore);
        for (uint256 i; i < 5; ++i) {
            assertEq(coins[i].balanceOf(address(vault)), vaultBefore[i]);
            assertEq(coins[i].balanceOf(alice), aliceBefore[i]);
        }
    }

    function _createDeferredClaim(address beneficiary) internal returns (uint256 owed) {
        uint256[5] memory offered = _amounts(1 ether, 2 ether, 3 ether, 4 ether, 5 ether);
        vm.prank(alice);
        (uint256 shares,) = vault.mint(offered, 1, alice);

        owed = vault.previewRedeem(shares)[0];
        coins[0].setPushDebitLimit(true, 0);
        uint256[5] memory minimums;
        vm.prank(alice);
        vault.redeem(shares, minimums, beneficiary, beneficiary);
        coins[0].setPushDebitLimit(false, 0);

        assertEq(vault.deferredUnits(beneficiary, address(coins[0])), shares);
        (,,, owed) = vault.previewClaim(beneficiary, address(coins[0]), shares);
    }

    function _assertReentrancyCallback(VaultTestToken token) internal view {
        assertFalse(token.lastCallbackSuccess());
        assertEq(token.lastCallbackError(), bytes4(keccak256("ReentrancyGuardReentrantCall()")));
    }
}
