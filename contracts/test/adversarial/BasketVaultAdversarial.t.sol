// SPDX-License-Identifier: MIT
pragma solidity 0.8.26;

import {Test} from "forge-std/Test.sol";
import {Math} from "@openzeppelin/contracts/utils/math/Math.sol";
import {BasketVault} from "../../src/BasketVault.sol";
import {METF} from "../../src/METF.sol";
import {MeasuredTransfer} from "../../src/libraries/MeasuredTransfer.sol";
import {
    AdversarialToken,
    AdversarialGenesisEndpoint,
    AdversarialPositionManager,
    AdversarialSeedEscrowEndpoint,
    AdversarialLiquidityLockEndpoint
} from "../mocks/AdversarialTokens.sol";

abstract contract AdversarialVaultBase is Test {
    address internal guardian = makeAddr("guardian");
    address internal setupAuthority = makeAddr("setup-authority");
    address internal alice = makeAddr("alice");
    address internal bob = makeAddr("bob");
    address internal carol = makeAddr("carol");
    address internal dave = makeAddr("dave");

    AdversarialToken[5] internal tokens;
    address[5] internal basket;
    METF internal metf;
    BasketVault internal vault;
    AdversarialGenesisEndpoint internal genesis;
    AdversarialPositionManager internal positionManager;
    AdversarialSeedEscrowEndpoint internal seedEscrow;
    AdversarialLiquidityLockEndpoint internal lock;

    function setUp() public virtual {
        for (uint256 i; i < 5; ++i) {
            tokens[i] =
                new AdversarialToken(string.concat("Hostile ", vm.toString(i)), string.concat("H", vm.toString(i)));
            basket[i] = address(tokens[i]);
        }

        uint256 nextNonce = vm.getNonce(address(this));
        address predictedMetf = vm.computeCreateAddress(address(this), nextNonce);
        address predictedGenesis = vm.computeCreateAddress(address(this), nextNonce + 1);
        address predictedPositionManager = vm.computeCreateAddress(address(this), nextNonce + 2);
        address predictedSeedEscrow = vm.computeCreateAddress(address(this), nextNonce + 3);
        address predictedLock = vm.computeCreateAddress(address(this), nextNonce + 4);
        address predictedVault = vm.computeCreateAddress(address(this), nextNonce + 5);

        metf = new METF("Meme ETF", "mETF", predictedVault);
        genesis = new AdversarialGenesisEndpoint(predictedVault, address(metf));
        positionManager = new AdversarialPositionManager();
        seedEscrow = new AdversarialSeedEscrowEndpoint(predictedVault, address(genesis));
        lock = new AdversarialLiquidityLockEndpoint(address(positionManager), address(seedEscrow));
        seedEscrow.setLock(address(lock));
        assertEq(address(metf), predictedMetf);
        assertEq(address(genesis), predictedGenesis);
        assertEq(address(positionManager), predictedPositionManager);
        assertEq(address(seedEscrow), predictedSeedEscrow);
        assertEq(address(lock), predictedLock);

        bytes32 commitment = _systemCommitment(
            predictedVault,
            address(metf),
            address(genesis),
            address(lock),
            address(positionManager),
            address(seedEscrow)
        );
        vault = new BasketVault(basket, guardian, setupAuthority, commitment);
        assertEq(address(vault), predictedVault);

        vm.prank(setupAuthority);
        vault.configureSystem(address(metf), address(genesis), address(lock));

        _fundAndApprove(address(genesis), 1_000_000 ether);
        _fundAndApprove(alice, 1_000_000 ether);
        _fundAndApprove(bob, 1_000_000 ether);
        _fundAndApprove(carol, 1_000_000 ether);
        _fundAndApprove(dave, 1_000_000 ether);

        uint256[5] memory genesisAmounts = _sameAmounts(100 ether);
        vm.prank(address(genesis));
        vault.bootstrap(genesisAmounts);
        genesis.setState(5);
    }

    function _fundAndApprove(address account, uint256 amount) internal {
        for (uint256 i; i < 5; ++i) {
            tokens[i].mint(account, amount);
            vm.prank(account);
            tokens[i].approve(address(vault), type(uint256).max);
        }
    }

    function _giveGenesisShares(address receiver, uint256 amount) internal returns (uint256) {
        vm.prank(address(genesis));
        assertTrue(metf.transfer(receiver, amount));
        return amount;
    }

    function _sameAmounts(uint256 amount) internal pure returns (uint256[5] memory amounts) {
        amounts = [amount, amount, amount, amount, amount];
    }

    function _liveBalances() internal view returns (uint256[5] memory balances) {
        for (uint256 i; i < 5; ++i) {
            balances[i] = tokens[i].rawBalanceOf(address(vault));
        }
    }

    function _effectiveUnits(uint256 index) internal view returns (uint256) {
        return metf.totalSupply() + vault.totalDeferredUnits(address(tokens[index]));
    }

    function _requiredForShares(uint256 shares) internal view returns (uint256[5] memory amounts) {
        for (uint256 i; i < 5; ++i) {
            amounts[i] = Math.mulDiv(
                shares,
                tokens[i].rawBalanceOf(address(vault)) + vault.VIRTUAL_ASSET(),
                _effectiveUnits(i) + vault.VIRTUAL_SHARES(),
                Math.Rounding.Ceil
            );
        }
    }

    function _assertRatioGe(uint256 afterAssets, uint256 afterUnits, uint256 beforeAssets, uint256 beforeUnits)
        internal
        pure
    {
        (uint256 leftHigh, uint256 leftLow) = Math.mul512(afterAssets, beforeUnits);
        (uint256 rightHigh, uint256 rightLow) = Math.mul512(beforeAssets, afterUnits);
        assertTrue(leftHigh > rightHigh || (leftHigh == rightHigh && leftLow >= rightLow), "asset/unit rate fell");
    }

    function _systemCommitment(
        address vault_,
        address metf_,
        address genesis_,
        address lock_,
        address positionManager_,
        address seedEscrow_
    ) internal view returns (bytes32) {
        bytes32 typehash = keccak256(
            "SystemCommitment(uint256 chainId,address vault,address metf,bytes32 metfCodehash,address genesisEscrow,bytes32 genesisEscrowCodehash,address liquidityLock,bytes32 liquidityLockCodehash,address positionManager,bytes32 positionManagerCodehash,address liquiditySeedEscrow,bytes32 liquiditySeedEscrowCodehash)"
        );
        return keccak256(
            abi.encode(
                typehash,
                block.chainid,
                vault_,
                metf_,
                metf_.codehash,
                genesis_,
                genesis_.codehash,
                lock_,
                lock_.codehash,
                positionManager_,
                positionManager_.codehash,
                seedEscrow_,
                seedEscrow_.codehash
            )
        );
    }
}

contract BasketVaultAdversarialTest is AdversarialVaultBase {
    function test_PreFinalPublicMintAndRedeemRemainClosed() public {
        genesis.setState(4);
        uint256[5] memory offered = _sameAmounts(1 ether);
        vm.prank(alice);
        vm.expectRevert(BasketVault.WrongGenesisState.selector);
        vault.mint(offered, 0, alice);

        uint256 shares = _giveGenesisShares(alice, 1 ether);
        uint256[5] memory minimums;
        vm.prank(alice);
        vm.expectRevert(BasketVault.WrongGenesisState.selector);
        vault.redeem(shares, minimums, alice, alice);
    }

    function test_HostileModelPauseSwitchIsObservable() public {
        AdversarialToken token = new AdversarialToken("Observable", "OBS");
        token.mint(address(this), 1 ether);
        token.setPaused(true);

        assertTrue(token.paused());
        (bool success, bytes memory reason) =
            address(token).call(abi.encodeCall(token.transfer, (makeAddr("receiver"), 1 ether)));
        assertFalse(success);
        assertGe(reason.length, 4);
        bytes4 selector;
        assembly ("memory-safe") {
            selector := mload(add(reason, 0x20))
        }
        assertEq(selector, AdversarialToken.TokenPaused.selector);
    }

    function test_QueryableTransferFailureThenFiftyPercentSlashKeepsClaimantAndHolderProRata() public {
        uint256 shares = _giveGenesisShares(alice, 200_000_000e18);
        uint256[5] memory expected = vault.previewRedeem(shares);
        uint256 badBalanceBefore = tokens[0].rawBalanceOf(address(vault));
        uint256 supplyBefore = metf.totalSupply();
        tokens[0].setReceiverBlacklist(alice, true);

        uint256[5] memory minimums;
        vm.prank(alice);
        (uint256[5] memory paid, uint256[5] memory deferred) = vault.redeem(shares, minimums, alice, alice);

        assertEq(paid[0], 0);
        assertEq(deferred[0], shares);
        assertEq(tokens[0].rawBalanceOf(address(vault)), badBalanceBefore);
        assertEq(metf.totalSupply() + vault.totalDeferredUnits(address(tokens[0])), supplyBefore);
        for (uint256 i = 1; i < 5; ++i) {
            assertEq(paid[i], expected[i]);
            assertEq(deferred[i], 0);
        }

        tokens[0].negativeRebase(address(vault), badBalanceBefore / 2);
        assertEq(tokens[0].negativeRebaseHits(), 1);
        tokens[0].setReceiverBlacklist(alice, false);
        (,,, uint256 claimPayout) = vault.previewClaim(alice, address(tokens[0]), shares);
        uint256 holderPayout = vault.previewRedeem(shares)[0];
        assertEq(claimPayout, holderPayout);

        uint256 assetsBeforeClaim = tokens[0].rawBalanceOf(address(vault));
        uint256 unitsBeforeClaim = _effectiveUnits(0);
        vm.prank(alice);
        (uint256 debit,) = vault.claim(address(tokens[0]), shares, alice, claimPayout);
        assertEq(debit, claimPayout);
        _assertRatioGe(tokens[0].rawBalanceOf(address(vault)), _effectiveUnits(0), assetsBeforeClaim, unitsBeforeClaim);
    }

    function test_TwoOutageClaimantsAreOrderIndependentModuloOneBaseUnit() public {
        uint256 shares = 100_000_000e18;
        _giveGenesisShares(alice, shares);
        _giveGenesisShares(bob, shares);
        tokens[0].setBalanceStyle(AdversarialToken.BalanceStyle.Revert);
        uint256[5] memory minimums;
        vm.prank(alice);
        vault.redeem(shares, minimums, alice, alice);
        vm.prank(bob);
        vault.redeem(shares, minimums, bob, bob);
        tokens[0].setBalanceStyle(AdversarialToken.BalanceStyle.Normal);
        uint256 beforeSlash = tokens[0].rawBalanceOf(address(vault));
        tokens[0].negativeRebase(address(vault), beforeSlash / 4);
        assertEq(tokens[0].negativeRebaseHits(), 1);

        uint256 snapshot = vm.snapshotState();
        (uint256 aliceFirst, uint256 bobSecond) = _claimPair(alice, bob, shares);
        assertTrue(vm.revertToState(snapshot));
        (uint256 bobFirst, uint256 aliceSecond) = _claimPair(bob, alice, shares);

        assertApproxEqAbs(aliceFirst, bobFirst, 1);
        assertApproxEqAbs(aliceSecond, bobSecond, 1);
        assertApproxEqAbs(aliceFirst, aliceSecond, 1);
        assertApproxEqAbs(bobFirst, bobSecond, 1);
    }

    function test_PositiveRebaseAndDonationAccrueEquallyToHoldersAndDeferredUnits() public {
        uint256 shares = _giveGenesisShares(alice, 125_000_000e18);
        tokens[0].setPaused(true);
        uint256[5] memory minimums;
        vm.prank(alice);
        vault.redeem(shares, minimums, alice, alice);
        tokens[0].setPaused(false);

        uint256 balanceBefore = tokens[0].rawBalanceOf(address(vault));
        tokens[0].positiveRebase(address(vault), 20 ether);
        vm.prank(dave);
        tokens[0].donate(address(vault), 5 ether);
        assertEq(tokens[0].rawBalanceOf(address(vault)), balanceBefore + 25 ether);
        assertEq(tokens[0].positiveRebaseHits(), 1);
        assertEq(tokens[0].donationHits(), 1);

        (,,, uint256 claimantPayout) = vault.previewClaim(alice, address(tokens[0]), shares);
        uint256 equalHolderPayout = vault.previewRedeem(shares)[0];
        assertEq(claimantPayout, equalHolderPayout);
        assertGt(claimantPayout, Math.mulDiv(balanceBefore, shares, _effectiveUnits(0)));
    }

    function test_DifferentPerTokenDeferredUnitsStillPermitProportionalMint() public {
        uint256 shares = 50_000_000e18;
        _giveGenesisShares(alice, shares);
        _giveGenesisShares(bob, shares);
        tokens[0].setReceiverBlacklist(alice, true);
        tokens[1].setReceiverBlacklist(alice, true);
        uint256[5] memory minimums;
        vm.prank(alice);
        vault.redeem(shares, minimums, alice, alice);
        tokens[0].setReceiverBlacklist(alice, false);
        tokens[1].setReceiverBlacklist(alice, false);

        tokens[0].setReceiverBlacklist(bob, true);
        vm.prank(bob);
        vault.redeem(shares, minimums, bob, bob);
        tokens[0].setReceiverBlacklist(bob, false);

        assertEq(vault.totalDeferredUnits(address(tokens[0])), shares * 2);
        assertEq(vault.totalDeferredUnits(address(tokens[1])), shares);
        assertEq(vault.totalDeferredUnits(address(tokens[2])), 0);

        uint256[5] memory assetsBefore = _liveBalances();
        uint256[5] memory unitsBefore;
        for (uint256 i; i < 5; ++i) {
            unitsBefore[i] = _effectiveUnits(i);
        }
        uint256 targetShares = 1_000_000e18;
        uint256[5] memory offered = _requiredForShares(targetShares);
        vm.prank(carol);
        (uint256 minted,) = vault.mint(offered, targetShares, carol);
        assertGe(minted, targetShares);

        for (uint256 i; i < 5; ++i) {
            _assertRatioGe(
                tokens[i].rawBalanceOf(address(vault)) + vault.VIRTUAL_ASSET(),
                _effectiveUnits(i) + vault.VIRTUAL_SHARES(),
                assetsBefore[i] + vault.VIRTUAL_ASSET(),
                unitsBefore[i] + vault.VIRTUAL_SHARES()
            );
        }
    }

    function test_AbandonedOneBaseUnitClaimsCannotBlockMint() public {
        _giveGenesisShares(alice, 1);
        uint256[5] memory minimums;
        vm.prank(alice);
        vault.redeem(1, minimums, alice, alice);

        for (uint256 i; i < 5; ++i) {
            assertEq(vault.deferredUnits(alice, address(tokens[i])), 1);
            (,,, uint256 payout) = vault.previewClaim(alice, address(tokens[i]), 1);
            assertEq(payout, 0);
        }

        uint256[5] memory offered = _requiredForShares(1_000_000e18);
        vm.prank(bob);
        (uint256 minted,) = vault.mint(offered, 1, bob);
        assertGt(minted, 0);
    }

    function testFuzz_HostilePushRollsBackBadLegAndPaysFourHealthyLegs(uint96 shareSeed, uint8 modeSeed) public {
        uint256 shares = bound(uint256(shareSeed), 1e20, 10_000_000e18);
        uint256 mode = uint256(modeSeed) % 12;
        uint256 badIndex = mode % 5;
        _giveGenesisShares(alice, shares);
        uint256[5] memory expected = vault.previewRedeem(shares);
        uint256[5] memory balancesBefore = _liveBalances();
        _setHostilePush(badIndex, mode, alice);

        uint256[5] memory minimums;
        vm.prank(alice);
        (uint256[5] memory paid, uint256[5] memory deferred) =
            vault.redeem{gas: 7_000_000}(shares, minimums, alice, alice);

        assertEq(paid[badIndex], 0);
        assertEq(deferred[badIndex], shares);
        assertEq(vault.deferredUnits(alice, address(tokens[badIndex])), shares);
        assertEq(tokens[badIndex].rawBalanceOf(address(vault)), balancesBefore[badIndex]);
        for (uint256 i; i < 5; ++i) {
            if (i == badIndex) continue;
            assertEq(paid[i], expected[i]);
            assertEq(deferred[i], 0);
            assertEq(tokens[i].rawBalanceOf(address(vault)), balancesBefore[i] - expected[i]);
        }
    }

    function test_EveryHostilePushModeIsObservedAndStillPaysFourHealthyLegs() public {
        uint256 shares = 100_000e18;
        for (uint256 mode; mode < 12; ++mode) {
            uint256 badIndex = mode % 5;
            _giveGenesisShares(alice, shares);
            uint256[5] memory expected = vault.previewRedeem(shares);
            _setHostilePush(badIndex, mode, alice);
            _assertHostileSwitch(badIndex, mode, alice);

            uint256[5] memory minimums;
            vm.prank(alice);
            (uint256[5] memory paid, uint256[5] memory deferred) =
                vault.redeem{gas: 7_000_000}(shares, minimums, alice, alice);

            assertEq(paid[badIndex], 0);
            assertEq(deferred[badIndex], shares);
            for (uint256 i; i < 5; ++i) {
                if (i == badIndex) continue;
                assertEq(paid[i], expected[i]);
                assertEq(deferred[i], 0);
            }
            _clearHostility(badIndex, alice);
        }
    }

    function test_OversizedBalanceReturnIsObservableAndDefersExactlyOneLeg() public {
        uint256 shares = _giveGenesisShares(alice, 10_000_000e18);
        uint256[5] memory expected = vault.previewRedeem(shares);
        tokens[2].setBalanceStyle(AdversarialToken.BalanceStyle.Huge);
        assertEq(uint256(tokens[2].balanceStyle()), uint256(AdversarialToken.BalanceStyle.Huge));

        uint256[5] memory minimums;
        vm.prank(alice);
        (uint256[5] memory paid, uint256[5] memory deferred) = vault.redeem(shares, minimums, alice, alice);

        assertEq(paid[2], 0);
        assertEq(deferred[2], shares);
        assertEq(vault.deferredUnits(alice, address(tokens[2])), shares);
        for (uint256 i; i < 5; ++i) {
            if (i == 2) continue;
            assertEq(paid[i], expected[i]);
            assertEq(deferred[i], 0);
        }
    }

    function testFuzz_DonorCannotRecoverMoreThanItsProRataDonation(uint96 shareSeed, uint96 donationSeed) public {
        uint256 shares = bound(uint256(shareSeed), 1e20, 400_000_000e18);
        uint256 donation = bound(uint256(donationSeed), 1, 100 ether);
        _giveGenesisShares(alice, shares);
        uint256[5] memory beforeDonation = vault.previewRedeem(shares);

        for (uint256 i; i < 5; ++i) {
            uint256 units = _effectiveUnits(i);
            vm.prank(alice);
            tokens[i].donate(address(vault), donation);
            assertEq(tokens[i].donationHits(), 1);
            uint256 afterDonation = vault.previewRedeem(shares)[i];
            uint256 recoveredDonation = afterDonation - beforeDonation[i];
            uint256 maximumProRataRecovery = Math.mulDiv(donation, shares, units, Math.Rounding.Ceil);
            assertLe(recoveredDonation, maximumProRataRecovery);
            assertLe(recoveredDonation, donation);
        }
    }

    function test_InboundFeeOnTransferUsesMeasuredCreditAndHundredPercentFeeMintsNothing() public {
        tokens[0].setPullBps(10_000, 9_900);
        uint256[5] memory offered = _sameAmounts(2 ether);
        uint256[5] memory measured = _sameAmounts(2 ether);
        measured[0] = Math.mulDiv(offered[0], 9_900, 10_000);
        (uint256 expectedShares,) = vault.previewMint(measured);
        vm.prank(alice);
        (uint256 minted,) = vault.mint(offered, expectedShares, alice);
        assertEq(minted, expectedShares);

        tokens[0].setPullBps(10_000, 0);
        uint256 supplyBefore = metf.totalSupply();
        uint256[5] memory balancesBefore = _liveBalances();
        vm.prank(bob);
        vm.expectRevert(MeasuredTransfer.InvalidPull.selector);
        vault.mint(offered, 0, bob);
        assertEq(metf.totalSupply(), supplyBefore);
        for (uint256 i; i < 5; ++i) {
            assertEq(tokens[i].rawBalanceOf(address(vault)), balancesBefore[i]);
        }
    }

    function test_InboundPartialZeroSurchargeAndGasBurnUseMeasuredPullRules() public {
        uint256[5] memory offered = _sameAmounts(2 ether);
        uint256[5] memory measuredPartial = _sameAmounts(2 ether);
        measuredPartial[0] = 1 ether;
        tokens[0].setPullBps(5_000, 5_000);
        (uint256 expectedShares,) = vault.previewMint(measuredPartial);
        vm.prank(alice);
        (uint256 partialMint,) = vault.mint(offered, expectedShares, alice);
        assertEq(partialMint, expectedShares);

        uint256 supplyBeforeFailures = metf.totalSupply();
        uint256[5] memory balancesBeforeFailures = _liveBalances();

        tokens[0].setPullBps(0, 0);
        vm.prank(bob);
        vm.expectRevert(MeasuredTransfer.InvalidPull.selector);
        vault.mint(offered, 0, bob);

        tokens[0].setPullBps(11_000, 10_000);
        vm.prank(bob);
        vm.expectRevert(MeasuredTransfer.InvalidPull.selector);
        vault.mint(offered, 0, bob);

        tokens[0].setPullBps(10_000, 10_000);
        tokens[0].setReturnStyle(AdversarialToken.ReturnStyle.GasBurn);
        vm.prank(bob);
        vm.expectRevert(MeasuredTransfer.TokenCallFailed.selector);
        vault.mint{gas: 2_000_000}(offered, 0, bob);

        assertEq(metf.totalSupply(), supplyBeforeFailures);
        for (uint256 i; i < 5; ++i) {
            assertEq(tokens[i].rawBalanceOf(address(vault)), balancesBeforeFailures[i]);
        }
    }

    function test_HostileReturnShapesMatchTheirConfiguredABI() public {
        AdversarialToken token = new AdversarialToken("Return Probe", "RET");
        token.mint(address(this), 10);
        address receiver = makeAddr("return-receiver");
        AdversarialToken.ReturnStyle[4] memory styles = [
            AdversarialToken.ReturnStyle.False,
            AdversarialToken.ReturnStyle.Empty,
            AdversarialToken.ReturnStyle.Malformed,
            AdversarialToken.ReturnStyle.Huge
        ];
        uint256[4] memory expectedLengths = [uint256(32), uint256(0), uint256(1), uint256(0x10000)];

        for (uint256 i; i < styles.length; ++i) {
            token.setReturnStyle(styles[i]);
            (bool success, bytes memory data) =
                address(token).call(abi.encodeCall(token.transfer, (receiver, uint256(1))));
            assertTrue(success);
            assertEq(data.length, expectedLengths[i]);
            if (styles[i] == AdversarialToken.ReturnStyle.False) assertEq(abi.decode(data, (bool)), false);
            if (styles[i] == AdversarialToken.ReturnStyle.Malformed) assertEq(uint8(data[0]), 1);
            if (styles[i] == AdversarialToken.ReturnStyle.Huge) assertEq(abi.decode(data, (bool)), true);
        }

        uint256 senderBefore = token.rawBalanceOf(address(this));
        uint256 receiverBefore = token.rawBalanceOf(receiver);
        token.setReturnStyle(AdversarialToken.ReturnStyle.GasBurn);
        (bool gasSuccess,) = address(token).call{gas: 300_000}(abi.encodeCall(token.transfer, (receiver, uint256(1))));
        assertFalse(gasSuccess);
        assertEq(token.rawBalanceOf(address(this)), senderBefore);
        assertEq(token.rawBalanceOf(receiver), receiverBefore);
    }

    function test_FalseEmptyMalformedAndHugeReturnDataCannotFakeOrBlockMeasuredMovement() public {
        AdversarialToken.ReturnStyle[4] memory styles = [
            AdversarialToken.ReturnStyle.False,
            AdversarialToken.ReturnStyle.Empty,
            AdversarialToken.ReturnStyle.Malformed,
            AdversarialToken.ReturnStyle.Huge
        ];
        for (uint256 round; round < styles.length; ++round) {
            tokens[round].setReturnStyle(styles[round]);
            uint256[5] memory offered = _sameAmounts(1 ether);
            vm.prank(alice);
            (uint256 minted,) = vault.mint(offered, 1, alice);
            uint256[5] memory expected = vault.previewRedeem(minted);
            uint256[5] memory minimums;
            vm.prank(alice);
            (uint256[5] memory paid, uint256[5] memory deferred) = vault.redeem(minted, minimums, alice, alice);
            for (uint256 i; i < 5; ++i) {
                assertEq(paid[i], expected[i]);
                assertEq(deferred[i], 0);
            }
        }
    }

    function test_DisclosedNonzeroRecipientFeeSucceedsOnlyWhenMinNetPasses() public {
        uint256 shares = _giveGenesisShares(alice, 10_000_000e18);
        uint256[5] memory entitlement = vault.previewRedeem(shares);
        tokens[0].setPushBps(10_000, 9_900);
        uint256 expectedCredit = Math.mulDiv(entitlement[0], 9_900, 10_000);
        uint256[5] memory minimums;
        minimums[0] = expectedCredit;
        vm.prank(alice);
        (uint256[5] memory paid,) = vault.redeem(shares, minimums, alice, alice);
        assertEq(paid[0], expectedCredit);

        uint256 secondShares = _giveGenesisShares(bob, shares);
        uint256 supplyBefore = metf.totalSupply();
        minimums[0] = vault.previewRedeem(secondShares)[0];
        vm.prank(bob);
        vm.expectRevert(BasketVault.SlippageAmount.selector);
        vault.redeem(secondShares, minimums, bob, bob);
        assertEq(metf.totalSupply(), supplyBefore);
        assertEq(metf.balanceOf(bob), secondShares);
    }

    function test_PartialZeroSurchargeAndZeroCreditClaimsRollBackAndPreserveEveryUnit() public {
        uint256 units = _createDeferredUnits(alice, 100_000_000e18);
        uint256 backingBefore = tokens[0].rawBalanceOf(address(vault));
        uint16[4] memory debits = [uint16(5_000), uint16(0), uint16(11_000), uint16(10_000)];
        uint16[4] memory credits = [uint16(5_000), uint16(0), uint16(10_000), uint16(0)];

        for (uint256 i; i < debits.length; ++i) {
            tokens[0].setPushBps(debits[i], credits[i]);
            vm.prank(alice);
            vm.expectRevert(BasketVault.NoClaimProgress.selector);
            vault.claim(address(tokens[0]), units, alice, 0);
            assertEq(vault.deferredUnits(alice, address(tokens[0])), units);
            assertEq(vault.totalDeferredUnits(address(tokens[0])), units);
            assertEq(tokens[0].rawBalanceOf(address(vault)), backingBefore);
        }
    }

    function test_DeferredClaimWithRecipientFeeUsesMinNetAndCannotDoubleClaim() public {
        uint256 units = _createDeferredUnits(alice, 100_000_000e18);
        (,,, uint256 grossPayout) = vault.previewClaim(alice, address(tokens[0]), units);
        tokens[0].setPushBps(10_000, 9_900);
        uint256 netPayout = Math.mulDiv(grossPayout, 9_900, 10_000);

        vm.prank(alice);
        vm.expectRevert(BasketVault.SlippageAmount.selector);
        vault.claim(address(tokens[0]), units, alice, netPayout + 1);
        assertEq(vault.deferredUnits(alice, address(tokens[0])), units);

        vm.prank(alice);
        (uint256 debit, uint256 credit) = vault.claim(address(tokens[0]), units, alice, netPayout);
        assertEq(debit, grossPayout);
        assertEq(credit, netPayout);
        assertEq(vault.deferredUnits(alice, address(tokens[0])), 0);
        vm.prank(alice);
        vm.expectRevert(BasketVault.NothingToClaim.selector);
        vault.claim(address(tokens[0]), units, alice, 0);
    }

    function test_PermanentTransferMaximumCanBeClearedWithExactPartialUnitClaims() public {
        uint256 units = _createDeferredUnits(alice, 100_000_000e18);
        (,,, uint256 fullPayout) = vault.previewClaim(alice, address(tokens[0]), units);
        uint256 halfUnits = units / 2;
        (,,, uint256 halfPayout) = vault.previewClaim(alice, address(tokens[0]), halfUnits);
        assertGt(fullPayout, halfPayout);
        tokens[0].setPushMaximum(true, halfPayout);

        vm.prank(alice);
        vm.expectRevert(BasketVault.NoClaimProgress.selector);
        vault.claim(address(tokens[0]), units, alice, 0);
        assertEq(vault.deferredUnits(alice, address(tokens[0])), units);

        vm.prank(alice);
        vault.claim(address(tokens[0]), halfUnits, alice, halfPayout);
        assertEq(vault.deferredUnits(alice, address(tokens[0])), units - halfUnits);
        vm.prank(alice);
        vault.claim(address(tokens[0]), units - halfUnits, alice, 1);
        assertEq(vault.deferredUnits(alice, address(tokens[0])), 0);
    }

    function test_NearTotalRedeemAndClaimLeaveOnlyLockedShareFractionAndAssetDust() public {
        uint256 genesisShares = metf.balanceOf(address(genesis));
        _giveGenesisShares(alice, genesisShares);
        tokens[0].setPaused(true);
        uint256[5] memory minimums;
        vm.prank(alice);
        vault.redeem(genesisShares, minimums, alice, alice);

        assertEq(metf.totalSupply(), vault.LOCKED_BOOTSTRAP_SHARES());
        assertEq(metf.balanceOf(address(lock)), vault.LOCKED_BOOTSTRAP_SHARES());
        assertEq(vault.deferredUnits(alice, address(tokens[0])), genesisShares);
        for (uint256 i = 1; i < 5; ++i) {
            assertLe(tokens[i].rawBalanceOf(address(vault)), 1);
        }

        tokens[0].setPaused(false);
        vm.prank(alice);
        vault.claim(address(tokens[0]), genesisShares, alice, 1);
        assertEq(vault.deferredUnits(alice, address(tokens[0])), 0);
        assertEq(vault.totalDeferredUnits(address(tokens[0])), 0);
        assertLe(tokens[0].rawBalanceOf(address(vault)), 1);
    }

    function test_CallbackIntoEveryAssetEntryPointHitsOneGuardWithoutPhantomShares() public {
        uint256[5] memory amounts = _sameAmounts(1 ether);
        uint256[5] memory minimums;
        bytes[4] memory calls = [
            abi.encodeCall(vault.bootstrap, (amounts)),
            abi.encodeCall(vault.mint, (amounts, 0, address(tokens[0]))),
            abi.encodeCall(vault.redeem, (1, minimums, address(tokens[0]), address(tokens[0]))),
            abi.encodeCall(vault.claim, (address(tokens[0]), 1, address(tokens[0]), 0))
        ];
        bytes4 reentrancyError = bytes4(keccak256("ReentrancyGuardReentrantCall()"));

        for (uint256 i; i < calls.length; ++i) {
            uint256 supplyBefore = metf.totalSupply();
            tokens[0].setCallback(address(vault), calls[i]);
            vm.prank(alice);
            (uint256 minted,) = vault.mint(amounts, 1, alice);
            assertGt(minted, 0);
            assertEq(metf.totalSupply(), supplyBefore + minted);
            assertFalse(tokens[0].lastCallbackSuccess());
            assertEq(tokens[0].lastCallbackError(), reentrancyError);
            assertGt(tokens[0].callbackHits(), i);
        }
    }

    function test_CrossTokenCallbackCannotCreateHiddenBalanceDriftOrConsumeShares() public {
        uint256 shares = _giveGenesisShares(alice, 10_000_000e18);
        uint256 supplyBefore = metf.totalSupply();
        uint256[5] memory balancesBefore = _liveBalances();
        tokens[4].setCallback(address(tokens[0]), abi.encodeCall(tokens[0].burn, (address(vault), uint256(1))));
        assertTrue(tokens[4].callbackEnabled());

        uint256[5] memory minimums;
        vm.prank(alice);
        vm.expectRevert(BasketVault.BalanceIntegrityCheckFailed.selector);
        vault.redeem(shares, minimums, alice, alice);

        assertEq(metf.totalSupply(), supplyBefore);
        assertEq(metf.balanceOf(alice), shares);
        for (uint256 i; i < 5; ++i) {
            assertEq(tokens[i].rawBalanceOf(address(vault)), balancesBefore[i]);
        }
    }

    function test_ClaimCrossTokenCallbackPreservesUnitsAndEverySiblingBalance() public {
        uint256 units = _createDeferredUnits(alice, 100_000_000e18);
        uint256[5] memory balancesBefore = _liveBalances();
        uint256 totalUnitsBefore = vault.totalDeferredUnits(address(tokens[0]));
        tokens[0].setCallback(address(tokens[1]), abi.encodeCall(tokens[1].burn, (address(vault), uint256(1))));

        vm.prank(alice);
        vm.expectRevert(BasketVault.NoClaimProgress.selector);
        vault.claim(address(tokens[0]), units, alice, 0);

        assertEq(vault.deferredUnits(alice, address(tokens[0])), units);
        assertEq(vault.totalDeferredUnits(address(tokens[0])), totalUnitsBefore);
        for (uint256 i; i < 5; ++i) {
            assertEq(tokens[i].rawBalanceOf(address(vault)), balancesBefore[i]);
        }
    }

    function _claimPair(address first, address second, uint256 units)
        internal
        returns (uint256 firstCredit, uint256 secondCredit)
    {
        vm.prank(first);
        (, firstCredit) = vault.claim(address(tokens[0]), units, first, 0);
        vm.prank(second);
        (, secondCredit) = vault.claim(address(tokens[0]), units, second, 0);
    }

    function _createDeferredUnits(address owner, uint256 shares) internal returns (uint256) {
        _giveGenesisShares(owner, shares);
        tokens[0].setPaused(true);
        uint256[5] memory minimums;
        vm.prank(owner);
        vault.redeem(shares, minimums, owner, owner);
        tokens[0].setPaused(false);
        assertEq(vault.deferredUnits(owner, address(tokens[0])), shares);
        return shares;
    }

    function _setHostilePush(uint256 index, uint256 mode, address receiver) internal {
        AdversarialToken token = tokens[index];
        if (mode == 0) token.setPushBps(5_000, 5_000);
        else if (mode == 1) token.setPushBps(0, 0);
        else if (mode == 2) token.setPushBps(11_000, 10_000);
        else if (mode == 3) token.setPushBps(10_000, 0);
        else if (mode == 4) token.setPaused(true);
        else if (mode == 5) token.setSenderBlacklist(address(vault), true);
        else if (mode == 6) token.setReceiverBlacklist(receiver, true);
        else if (mode == 7) token.setBalanceStyle(AdversarialToken.BalanceStyle.Revert);
        else if (mode == 8) token.setBalanceStyle(AdversarialToken.BalanceStyle.Malformed);
        else if (mode == 9) token.setBalanceStyle(AdversarialToken.BalanceStyle.Huge);
        else if (mode == 10) token.setBalanceStyle(AdversarialToken.BalanceStyle.GasBurn);
        else token.setReturnStyle(AdversarialToken.ReturnStyle.GasBurn);
    }

    function _assertHostileSwitch(uint256 index, uint256 mode, address receiver) internal view {
        AdversarialToken token = tokens[index];
        if (mode == 0) {
            assertEq(token.pushDebitBps(), 5_000);
        } else if (mode == 1) {
            assertEq(token.pushDebitBps(), 0);
        } else if (mode == 2) {
            assertEq(token.pushDebitBps(), 11_000);
        } else if (mode == 3) {
            assertEq(token.pushCreditBps(), 0);
        } else if (mode == 4) {
            assertTrue(token.paused());
        } else if (mode == 5) {
            assertTrue(token.senderBlacklisted(address(vault)));
        } else if (mode == 6) {
            assertTrue(token.receiverBlacklisted(receiver));
        } else if (mode == 7) {
            assertEq(uint256(token.balanceStyle()), uint256(AdversarialToken.BalanceStyle.Revert));
        } else if (mode == 8) {
            assertEq(uint256(token.balanceStyle()), uint256(AdversarialToken.BalanceStyle.Malformed));
        } else if (mode == 9) {
            assertEq(uint256(token.balanceStyle()), uint256(AdversarialToken.BalanceStyle.Huge));
        } else if (mode == 10) {
            assertEq(uint256(token.balanceStyle()), uint256(AdversarialToken.BalanceStyle.GasBurn));
        } else {
            assertEq(uint256(token.returnStyle()), uint256(AdversarialToken.ReturnStyle.GasBurn));
        }
    }

    function _clearHostility(uint256 index, address receiver) internal {
        AdversarialToken token = tokens[index];
        token.setPushBps(10_000, 10_000);
        token.setPaused(false);
        token.setSenderBlacklist(address(vault), false);
        token.setReceiverBlacklist(receiver, false);
        token.setBalanceStyle(AdversarialToken.BalanceStyle.Normal);
        token.setReturnStyle(AdversarialToken.ReturnStyle.True);
    }
}
