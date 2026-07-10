// SPDX-License-Identifier: MIT
pragma solidity 0.8.26;

import {ZapExecutionFixture} from "../mocks/ZapExecutionFixture.sol";
import {ZapRejectEthReceiver} from "../mocks/ZapExecutionMocks.sol";
import {Math} from "@openzeppelin/contracts/utils/math/Math.sol";

contract ZapRouterFailuresTest is ZapExecutionFixture {
    function test_failedSaleAndFailedDirectReturnBooksProRataInventoryUnits() public {
        uint256 shares = 10 ether;
        v2Router.setFailSell(address(tokens[0]), true);
        tokens[0].setBlockedReceiver(user, true);

        vm.startPrank(user);
        metf.approve(address(zap), shares);
        uint256 ethOut = _surface().zapOut(shares, _zeros(), 0, receiver);
        vm.stopPrank();

        uint256 successfulGross = shares * 4;
        assertEq(ethOut, successfulGross * 99 / 100);
        assertEq(tokens[0].balanceOf(address(zap)), shares);
        assertEq(_surface().failedSaleUnits(user, address(tokens[0])), shares * 1e18);
        assertEq(_surface().totalFailedSaleUnits(address(tokens[0])), shares * 1e18);
    }

    function test_failedInventoryClaimSupportsSelectedUnitsAndPreservesRemainder() public {
        uint256 shares = 10 ether;
        _createFailedInventory(shares);
        tokens[0].setBlockedReceiver(user, false);

        uint256 available = _surface().failedSaleUnits(user, address(tokens[0]));
        uint256 selected = available / 2;
        (bool queryable, uint256 quotedAvailable, uint256 totalUnits, uint256 payout) =
            _surface().previewFailedLegClaim(user, address(tokens[0]), selected);
        assertTrue(queryable);
        assertEq(quotedAvailable, available);
        assertEq(totalUnits, available);
        assertGt(payout, 0);
        tokens[0].setMaxTransfer(payout);

        vm.prank(user);
        (uint256 debit, uint256 credit) = _surface().claimFailedLeg(address(tokens[0]), selected, user, payout);

        assertEq(debit, payout);
        assertEq(credit, payout);
        assertEq(tokens[0].balanceOf(user), payout);
        assertEq(_surface().failedSaleUnits(user, address(tokens[0])), available - selected);
        assertEq(_surface().totalFailedSaleUnits(address(tokens[0])), available - selected);
    }

    function test_negativeRebaseHaircutsFailedInventoryClaimProRata() public {
        uint256 shares = 10 ether;
        _createFailedInventory(shares);
        tokens[0].setBlockedReceiver(user, false);
        tokens[0].slash(address(zap), shares / 2);

        uint256 units = _surface().failedSaleUnits(user, address(tokens[0]));
        (,,, uint256 payout) = _surface().previewFailedLegClaim(user, address(tokens[0]), units);
        assertEq(payout, shares / 2);

        vm.prank(user);
        _surface().claimFailedLeg(address(tokens[0]), units, user, payout);
        assertEq(tokens[0].balanceOf(user), shares / 2);
        assertEq(_surface().failedSaleUnits(user, address(tokens[0])), 0);
    }

    function test_firstFailedInventoryClaimCannotCaptureForcedPreexistingBalance() public {
        uint256 forcedBalance = 100 ether;
        uint256 shares = 10 ether;
        tokens[0].mint(address(zap), forcedBalance);
        _createFailedInventory(shares);

        uint256 units = _surface().failedSaleUnits(user, address(tokens[0]));
        (,,, uint256 payout) = _surface().previewFailedLegClaim(user, address(tokens[0]), units);
        assertLe(payout, shares);
        assertGe(tokens[0].balanceOf(address(zap)) - payout, forcedBalance);
    }

    function test_zapInRevertsIfLaterBuyMutatesSiblingInventoryBacking() public {
        uint256 stranded = 10 ether;
        _createFailedInventory(stranded);
        tokens[0].setBlockedReceiver(user, false);
        v3Router.setBuyDonation(address(tokens[1]), address(tokens[0]), 5 ether);

        address buyer = address(0xCA11);
        uint256 gross = 10 ether;
        uint256 fee = gross / 100;
        vm.deal(buyer, gross);
        vm.prank(buyer);
        vm.expectRevert();
        _surface().zapIn{value: gross}(_equalSplits(gross - fee), _zeros(), 0, buyer);

        assertEq(tokens[0].balanceOf(address(zap)), stranded);
    }

    function test_saleSiblingMutationIsIsolatedAndOtherFourLegsProceed() public {
        uint256 siblingInventory = 5 ether;
        uint256 shares = 10 ether;
        tokens[1].mint(address(zap), siblingInventory);
        v2Router.setSellDonation(address(tokens[0]), address(tokens[1]), 5 ether);

        vm.startPrank(user);
        metf.approve(address(zap), shares);
        uint256 out = _surface().zapOut(shares, _zeros(), 0, receiver);
        vm.stopPrank();

        uint256 successfulGross = shares * 4;
        assertEq(out, successfulGross - successfulGross / 100);
        assertEq(tokens[0].balanceOf(user), shares);
        assertEq(tokens[1].balanceOf(address(zap)), siblingInventory);
    }

    function test_returnSiblingMutationRollsBackAndBooksOnlyThatLeg() public {
        uint256 siblingInventory = 5 ether;
        uint256 shares = 10 ether;
        tokens[1].mint(address(zap), siblingInventory);
        v2Router.setFailSell(address(tokens[0]), true);
        tokens[0].setTransferDonation(address(zap), user, address(tokens[1]), address(zap), 1 ether);

        vm.startPrank(user);
        metf.approve(address(zap), shares);
        uint256 out = _surface().zapOut(shares, _zeros(), 0, receiver);
        vm.stopPrank();

        uint256 successfulGross = shares * 4;
        assertEq(out, successfulGross - successfulGross / 100);
        assertEq(tokens[0].balanceOf(user), 0);
        assertEq(tokens[0].balanceOf(address(zap)), shares);
        assertGt(_surface().failedSaleUnits(user, address(tokens[0])), 0);
        assertEq(tokens[1].balanceOf(address(zap)), siblingInventory);
    }

    function test_failedLegClaimRevertsIfTokenCallbackMutatesSiblingInventory() public {
        uint256 shares = 10 ether;
        v2Router.setFailSell(address(tokens[0]), true);
        v3Router.setFailSell(address(tokens[1]), true);
        tokens[0].setBlockedReceiver(user, true);
        tokens[1].setBlockedReceiver(user, true);
        vm.startPrank(user);
        metf.approve(address(zap), shares);
        _surface().zapOut(shares, _zeros(), 0, receiver);
        vm.stopPrank();
        tokens[0].setBlockedReceiver(user, false);
        tokens[1].setBlockedReceiver(user, false);

        uint256 units = _surface().failedSaleUnits(user, address(tokens[0]));
        (,,, uint256 payout) = _surface().previewFailedLegClaim(user, address(tokens[0]), units);
        tokens[0].setTransferDonation(address(zap), user, address(tokens[1]), address(zap), 1 ether);

        vm.prank(user);
        vm.expectRevert();
        _surface().claimFailedLeg(address(tokens[0]), units, user, payout);

        assertEq(_surface().failedSaleUnits(user, address(tokens[0])), units);
        assertEq(tokens[0].balanceOf(address(zap)), shares);
        assertEq(tokens[1].balanceOf(address(zap)), shares);
    }

    function test_taxedDirectFallbackRollsBackAndBooksInventoryUnits() public {
        uint256 shares = 10 ether;
        v2Router.setFailSell(address(tokens[0]), true);
        tokens[0].setSenderFee(address(zap), 9_000);

        vm.startPrank(user);
        metf.approve(address(zap), shares);
        _surface().zapOut(shares, _zeros(), 0, receiver);
        vm.stopPrank();

        assertEq(tokens[0].balanceOf(user), 0);
        assertEq(tokens[0].balanceOf(address(zap)), shares);
        assertGt(_surface().failedSaleUnits(user, address(tokens[0])), 0);
    }

    function test_genesisExecutionRevertsIfLaterBuyMutatesEarlierLeg() public {
        v3Router.setBuyDonation(address(tokens[1]), address(tokens[0]), 5 ether);

        vm.expectRevert();
        genesis.executeGenesis{value: 10 ether}(address(zap), _zeros());

        for (uint256 i; i < 5; ++i) {
            assertEq(tokens[i].balanceOf(address(genesis)), 0);
        }
    }

    function test_taxedNonBindingZapInRefundRevertsInsteadOfSilentlyBurning() public {
        uint256 gross = 10 ether;
        uint256 net = gross - gross / 100;
        uint256[5] memory splits;
        splits[0] = 39 ether / 10;
        for (uint256 i = 1; i < 5; ++i) {
            splits[i] = 15 ether / 10;
        }
        assertEq(splits[0] + splits[1] + splits[2] + splits[3] + splits[4], net);
        tokens[0].setSenderFee(address(zap), 9_000);

        vm.prank(user);
        vm.expectRevert();
        _surface().zapIn{value: gross}(splits, _zeros(), 0, user);

        assertEq(collector.totalProjectFeesReceived(), 0);
        assertEq(tokens[0].balanceOf(user), 0);
    }

    function test_claimMinNetRollbackAndNoDoubleClaim() public {
        uint256 shares = 10 ether;
        _createFailedInventory(shares);
        tokens[0].setBlockedReceiver(user, false);
        uint256 units = _surface().failedSaleUnits(user, address(tokens[0]));
        (,,, uint256 payout) = _surface().previewFailedLegClaim(user, address(tokens[0]), units);

        vm.prank(user);
        vm.expectRevert();
        _surface().claimFailedLeg(address(tokens[0]), units, user, payout + 1);
        assertEq(_surface().failedSaleUnits(user, address(tokens[0])), units);
        assertEq(tokens[0].balanceOf(address(zap)), shares);

        vm.prank(user);
        _surface().claimFailedLeg(address(tokens[0]), units, user, payout);
        assertEq(_surface().failedSaleUnits(user, address(tokens[0])), 0);
        vm.prank(user);
        vm.expectRevert();
        _surface().claimFailedLeg(address(tokens[0]), units, user, 0);
    }

    function test_multiUserBookingAtInventoryPriceAboveOneUsesSameUnitRate() public {
        uint256 assets = 10 ether;
        _createFailedInventoryFor(user, assets);
        uint256 firstUnits = _surface().failedSaleUnits(user, address(tokens[0]));
        tokens[0].mint(address(zap), assets);
        uint256 inventoryBefore = tokens[0].balanceOf(address(zap));

        address second = address(0xBEEF02);
        _createFailedInventoryFor(second, assets);
        uint256 secondUnits = _surface().failedSaleUnits(second, address(tokens[0]));
        uint256 expected = Math.mulDiv(assets, firstUnits + _surface().INVENTORY_UNIT_SCALE(), inventoryBefore + 1);
        assertEq(secondUnits, expected);
        (,,, uint256 firstPayout) = _surface().previewFailedLegClaim(user, address(tokens[0]), firstUnits);
        (,,, uint256 secondPayout) = _surface().previewFailedLegClaim(second, address(tokens[0]), secondUnits);
        assertGt(firstPayout, assets);
        assertLe(secondPayout, assets);
    }

    function test_multiUserBookingAtInventoryPriceBelowOneUsesSameUnitRate() public {
        uint256 assets = 10 ether;
        _createFailedInventoryFor(user, assets);
        uint256 firstUnits = _surface().failedSaleUnits(user, address(tokens[0]));
        tokens[0].slash(address(zap), assets / 2);
        uint256 inventoryBefore = tokens[0].balanceOf(address(zap));

        address second = address(0xBEEF03);
        _createFailedInventoryFor(second, assets);
        uint256 secondUnits = _surface().failedSaleUnits(second, address(tokens[0]));
        uint256 expected = Math.mulDiv(assets, firstUnits + _surface().INVENTORY_UNIT_SCALE(), inventoryBefore + 1);
        assertEq(secondUnits, expected);
        (,,, uint256 secondPayout) = _surface().previewFailedLegClaim(second, address(tokens[0]), secondUnits);
        assertLe(secondPayout, assets);
        assertGt(secondPayout, assets - 2);
    }

    function test_zeroEthPartialExitDoesNotCallRejectingReceiver() public {
        uint256 shares = 10 ether;
        ZapRejectEthReceiver rejecting = new ZapRejectEthReceiver();
        for (uint256 i; i < 5; ++i) {
            if (i % 2 == 0) v2Router.setFailSell(address(tokens[i]), true);
            else v3Router.setFailSell(address(tokens[i]), true);
        }

        vm.startPrank(user);
        metf.approve(address(zap), shares);
        uint256 out = _surface().zapOut(shares, _zeros(), 0, address(rejecting));
        vm.stopPrank();

        assertEq(out, 0);
        assertEq(collector.totalProjectFeesReceived(), 0);
        for (uint256 i; i < 5; ++i) {
            assertEq(tokens[i].balanceOf(user), shares);
        }
    }

    function test_boundedSiblingBalanceGasStillFitsIsolatedSaleCaps() public {
        uint256 shares = 10 ether;
        tokens[4].setBalanceGasWaste(20_000);
        vm.startPrank(user);
        metf.approve(address(zap), shares);
        uint256 out = _surface().zapOut(shares, _zeros(), 0, receiver);
        vm.stopPrank();
        assertEq(out, shares * 5 * 99 / 100);
    }

    function _createFailedInventory(uint256 shares) internal {
        _createFailedInventoryFor(user, shares);
    }

    function _createFailedInventoryFor(address owner, uint256 shares) internal {
        v2Router.setFailSell(address(tokens[0]), true);
        tokens[0].setBlockedReceiver(owner, true);
        if (owner != user) vault.bootstrap(owner, shares);
        vm.startPrank(owner);
        metf.approve(address(zap), shares);
        _surface().zapOut(shares, _zeros(), 0, receiver);
        vm.stopPrank();
    }
}
