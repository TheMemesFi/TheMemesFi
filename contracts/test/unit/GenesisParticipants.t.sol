// SPDX-License-Identifier: MIT
pragma solidity 0.8.26;

import {GenesisTestBase, IGenesisEscrow} from "../mocks/GenesisTestBase.sol";
import {ForceETH} from "../mocks/GenesisSystemMocks.sol";

contract GenesisParticipantsTest is GenesisTestBase {
    function testFuzz_everyAcceptedAlignedRaiseHasExactFeeAndFiveDivisibleBudget(uint96 rawTotal) public {
        _configureAndOpen();
        uint256 total = bound(uint256(rawTotal), genesis.minRaise(), 2 ether);
        total -= total % 500;
        address[4] memory users = [alice, bob, carol, address(0xDA7E)];
        vm.deal(users[3], 10 ether);
        uint256 remaining = total;
        uint256 cap = genesis.perWalletCap();
        for (uint256 i; i < 4 && remaining != 0; ++i) {
            uint256 amount = remaining < cap ? remaining : cap;
            vm.prank(users[i]);
            genesis.deposit{value: amount}();
            remaining -= amount;
        }
        assertEq(remaining, 0);

        _commitGenesis();

        assertEq(genesis.reservedFee(), total / 100);
        assertEq(genesis.basketBudget(), total - total / 100);
        assertEq(genesis.basketBudget() % 5, 0);
        assertGe(genesis.basketBudget() / 10, genesis.minExecutableTranche());
    }

    function test_depositWithdrawAreOpenOnlyAlignedAndCapped() public {
        _configureAndOpen();

        vm.prank(alice);
        vm.expectRevert();
        genesis.deposit{value: 499}();
        uint256 walletCap = genesis.perWalletCap();
        vm.prank(alice);
        genesis.deposit{value: walletCap}();
        vm.prank(alice);
        vm.expectRevert();
        genesis.deposit{value: 500}();

        vm.prank(alice);
        vm.expectRevert();
        genesis.withdraw(499);
        uint256 before = alice.balance;
        vm.prank(alice);
        genesis.withdraw(500);
        assertEq(alice.balance, before + 500);
        assertEq(genesis.userCommittedETH(alice), genesis.perWalletCap() - 500);

        vm.warp(genesis.windowEnd());
        vm.prank(alice);
        vm.expectRevert();
        genesis.withdraw(500);
    }

    function test_reservedFeeIsExactOnceAndNetBudgetIsExactlyFiveDivisible() public {
        _configureAndOpen();
        _depositMinimum();
        _commitGenesis();

        assertEq(genesis.reservedFee(), genesis.totalCommittedETH() / 100);
        assertEq(genesis.basketBudget(), genesis.totalCommittedETH() - genesis.reservedFee());
        assertEq(genesis.basketBudget() % 5, 0);
        assertEq(collector.totalProjectFeesReceived(), 0);

        _executeAllTranches();
        assertEq(collector.totalProjectFeesReceived(), 0, "bootstrap does not earn fee");
        _finalize();
        assertEq(collector.totalProjectFeesReceived(), genesis.reservedFee());
    }

    function test_forcedEthNeverCreatesCommitmentFeeRefundOrSweepRights() public {
        _configureAndOpen();
        vm.prank(alice);
        genesis.deposit{value: 500}();
        uint256 tracked = genesis.trackedEthBalance();
        ForceETH force = new ForceETH{value: 3 ether}();
        force.force(payable(address(genesis)));

        assertEq(genesis.totalCommittedETH(), 500);
        assertEq(genesis.trackedEthBalance(), tracked);
        assertEq(address(genesis).balance, tracked + 3 ether);

        vm.warp(genesis.commitDeadline() + 1);
        genesis.enterRefund();
        vm.prank(alice);
        genesis.claimRefundETH(alice);
        assertEq(genesis.trackedEthBalance(), 0);
        assertEq(address(genesis).balance, 3 ether, "forced ETH has no claim or sweep path");
    }

    function test_refundEthUsesLiveRemainingUnitsAndPaysTheTrackedLedgerExactly() public {
        _configureAndOpen();
        _depositMinimum();
        vm.warp(genesis.commitDeadline() + 1);
        genesis.enterRefund();
        uint256 tracked = genesis.trackedEthBalance();
        uint256 aliceBefore = alice.balance;

        vm.prank(alice);
        uint256 alicePaid = genesis.claimRefundETH(alice);
        vm.prank(bob);
        uint256 bobPaid = genesis.claimRefundETH(bob);

        assertEq(alicePaid + bobPaid, tracked);
        assertEq(genesis.refundRemainingUnits(0), 0);
        assertEq(genesis.trackedEthBalance(), 0);
        assertEq(alice.balance, aliceBefore + alicePaid);
        vm.prank(alice);
        vm.expectRevert();
        genesis.claimRefundETH(alice);
    }

    function test_tokenRefundUnitsShareDonationAndRebaseWithoutSeniorClaims() public {
        _enterRefundAfterOneTranche();
        uint256 totalUnits = genesis.totalCommittedETH();
        uint256 aliceUnits = genesis.userCommittedETH(alice);
        uint256 liveBefore = assets[0].balanceOf(address(genesis));
        uint256 expectedAlice = (liveBefore * aliceUnits) / totalUnits;

        vm.prank(alice);
        (uint256 debit, uint256 credit) = genesis.claimRefundToken(0, aliceUnits, alice, expectedAlice);
        assertEq(debit, expectedAlice);
        assertEq(credit, expectedAlice);

        assets[0].mint(address(genesis), 123_456);
        uint256 bobUnits = genesis.userCommittedETH(bob);
        (bool queryable,, uint256 remainingUnits, uint256 bobPreview) = genesis.previewRefundToken(bob, 0, bobUnits);
        assertTrue(queryable);
        assertEq(remainingUnits, bobUnits);
        assertEq(bobPreview, assets[0].balanceOf(address(genesis)));

        vm.prank(bob);
        genesis.claimRefundToken(0, bobUnits, bob, bobPreview);
        assertEq(assets[0].balanceOf(address(genesis)), 0);
    }

    function test_tokenRefundRemainingUnitsShareNegativeRebaseLossProRata() public {
        _enterRefundAfterOneTranche();
        uint256 balanceBefore = assets[0].balanceOf(address(genesis));
        assets[0].burn(address(genesis), balanceBefore / 3);
        uint256 rebasedBalance = assets[0].balanceOf(address(genesis));
        uint256 aliceUnits = genesis.userCommittedETH(alice);
        uint256 expectedAlice = (rebasedBalance * aliceUnits) / genesis.totalCommittedETH();

        vm.prank(alice);
        (uint256 debit, uint256 credit) = genesis.claimRefundToken(0, aliceUnits, alice, expectedAlice);
        assertEq(debit, expectedAlice);
        assertEq(credit, expectedAlice);

        uint256 bobUnits = genesis.userCommittedETH(bob);
        (,,, uint256 bobPayout) = genesis.previewRefundToken(bob, 0, bobUnits);
        assertEq(bobPayout, assets[0].balanceOf(address(genesis)));
        vm.prank(bob);
        genesis.claimRefundToken(0, bobUnits, bob, bobPayout);
        assertEq(assets[0].balanceOf(address(genesis)), 0);
    }

    function test_tokenRefundSupportsSelectedPartialUnitsUnderPermanentTransferCap() public {
        _enterRefundAfterOneTranche();
        uint256 aliceUnits = genesis.userCommittedETH(alice);
        (,,, uint256 fullPayout) = genesis.previewRefundToken(alice, 0, aliceUnits);
        assets[0].setMaxTransfer(fullPayout / 2);

        vm.prank(alice);
        vm.expectRevert();
        genesis.claimRefundToken(0, aliceUnits, alice, 1);
        assertEq(genesis.refundUnitsUsed(alice, 1), 0, "failed push keeps every unit open");

        uint256 partialUnits = aliceUnits / 2;
        (,,, uint256 partialPayout) = genesis.previewRefundToken(alice, 0, partialUnits);
        vm.prank(alice);
        genesis.claimRefundToken(0, partialUnits, alice, partialPayout);
        assertEq(genesis.refundUnitsUsed(alice, 1), partialUnits);
    }

    function test_brokenSiblingBalanceQueryCannotBlockHealthyRefundLeg() public {
        _enterRefundAfterOneTranche();
        vm.mockCall(address(assets[1]), abi.encodeWithSignature("balanceOf(address)", address(genesis)), hex"01");
        uint256 units = genesis.userCommittedETH(alice) / 2;
        (,,, uint256 payout) = genesis.previewRefundToken(alice, 0, units);

        vm.prank(alice);
        genesis.claimRefundToken(0, units, alice, payout);

        assertEq(genesis.refundUnitsUsed(alice, 1), units);
        vm.clearMockedCalls();
    }

    function test_stateSensitiveSiblingCannotBlockHealthySelectedLegAfterEffects() public {
        _enterRefundAfterOneTranche();
        uint256 units = genesis.userCommittedETH(alice) / 2;
        (,,, uint256 payout) = genesis.previewRefundToken(alice, 0, units);
        assets[1].setRefundStateBalanceGuard(address(genesis), alice, 1, units);

        vm.prank(alice);
        genesis.claimRefundToken(0, units, alice, payout);

        assertEq(genesis.refundUnitsUsed(alice, 1), units);
        assertEq(assets[0].balanceOf(alice), payout);
        assets[1].clearRefundStateBalanceGuard();
    }

    function test_feeOnTransferUsesMeasuredNetAndZeroCreditOrSenderSurchargeKeepsUnitsOpen() public {
        _enterRefundAfterOneTranche();
        uint256 units = genesis.userCommittedETH(alice) / 4;
        (,,, uint256 gross) = genesis.previewRefundToken(alice, 0, units);
        assets[0].setTransferFeeBps(1_000);

        vm.prank(alice);
        vm.expectRevert();
        genesis.claimRefundToken(0, units, alice, gross);
        assertEq(genesis.refundUnitsUsed(alice, 1), 0);

        uint256 expectedNet = gross - (gross / 10);
        vm.prank(alice);
        (, uint256 net) = genesis.claimRefundToken(0, units, alice, expectedNet);
        assertEq(net, expectedNet);

        uint256 nextUnits = genesis.userCommittedETH(alice) / 8;
        assets[0].setTransferFeeBps(10_000);
        vm.prank(alice);
        vm.expectRevert();
        genesis.claimRefundToken(0, nextUnits, alice, 0);
        assertEq(genesis.refundUnitsUsed(alice, 1), units);

        assets[0].setTransferFeeBps(0);
        assets[0].setSenderSurchargeBps(100);
        vm.prank(alice);
        vm.expectRevert();
        genesis.claimRefundToken(0, nextUnits, alice, 1);
        assertEq(genesis.refundUnitsUsed(alice, 1), units);
    }

    function test_selectedLegCallbackCannotMakeSiblingStateAClaimDependency() public {
        _enterRefundAfterOneTranche();
        uint256 units = genesis.userCommittedETH(alice) / 4;
        assets[0].setCallback(address(assets[1]), abi.encodeWithSignature("mint(address,uint256)", address(genesis), 1));
        uint256 siblingBefore = assets[1].balanceOf(address(genesis));

        vm.prank(alice);
        genesis.claimRefundToken(0, units, alice, 1);

        assertEq(genesis.refundUnitsUsed(alice, 1), units);
        assertEq(assets[1].balanceOf(address(genesis)), siblingBefore + 1);
    }

    function test_metfClaimsAreBackedInFinalizedAndLastWeightMovesAllDustToLock() public {
        _configureAndOpen();
        uint256 a = 333_333_333_333_333_000;
        uint256 b = 333_333_333_333_333_000;
        uint256 c = genesis.minRaise() - a - b;
        vm.prank(alice);
        genesis.deposit{value: a}();
        vm.prank(bob);
        genesis.deposit{value: b}();
        vm.prank(carol);
        genesis.deposit{value: c}();
        _commitGenesis();
        _executeAllTranches();
        _finalize();

        vm.prank(alice);
        genesis.claimMETF(alice);
        vm.prank(bob);
        genesis.claimMETF(bob);
        uint256 lockBefore = metf.balanceOf(address(lock));
        vm.prank(carol);
        genesis.claimMETF(carol);

        assertEq(genesis.processedMETFCommitmentUnits(), genesis.totalCommittedETH());
        assertEq(metf.balanceOf(address(genesis)), 0);
        assertGe(metf.balanceOf(address(lock)), lockBefore);
        assertEq(
            metf.balanceOf(alice) + metf.balanceOf(bob) + metf.balanceOf(carol) + metf.balanceOf(address(lock)),
            1_000_000_000e18
        );
    }

    function test_recoveryReturnsBackedMetfAndUnearnedReservedFee() public {
        _configureAndOpen();
        _depositMinimum();
        _commitGenesis();
        _executeAllTranches();
        vm.warp(genesis.launchDeadline());
        genesis.enterRecovery();
        uint256 reserved = genesis.reservedFee();

        vm.prank(alice);
        uint256 aliceMetf = genesis.claimMETF(alice);
        vm.prank(alice);
        uint256 aliceFee = genesis.claimRecoveryFee(alice);
        vm.prank(bob);
        uint256 bobFee = genesis.claimRecoveryFee(bob);

        assertGt(aliceMetf, 0);
        assertEq(aliceFee + bobFee, reserved);
        assertEq(collector.totalProjectFeesReceived(), 0);
        uint256 tokenId = 77;
        lock.setLockedTokenId(tokenId);
        positionManager.setOwner(tokenId, address(lock));
        vm.expectRevert();
        seed.callFinalize(tokenId);
    }

    function _enterRefundAfterOneTranche() internal {
        _configureAndOpen();
        _depositMinimum();
        _commitGenesis();
        uint256 amount = (genesis.basketBudget() / 10) - ((genesis.basketBudget() / 10) % 5);
        uint256[5] memory minOut = _minimumOut(amount);
        bytes32 salt = keccak256("partial-refund");
        bytes32 commitment = _trancheCommitment(amount, minOut, salt);
        vm.prank(keeper);
        genesis.commitTranche(commitment);
        vm.roll(genesis.pendingTrancheBlock() + 50);
        vm.prank(keeper);
        genesis.executeTranche(amount, minOut, salt);
        vm.warp(genesis.launchDeadline());
        genesis.enterRefund();
        assertEq(uint256(genesis.state()), uint256(IGenesisEscrow.State.Refund));
    }
}
