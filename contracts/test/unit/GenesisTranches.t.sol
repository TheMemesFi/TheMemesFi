// SPDX-License-Identifier: MIT
pragma solidity 0.8.26;

import {GenesisTestBase, IGenesisEscrow} from "../mocks/GenesisTestBase.sol";

contract GenesisTranchesTest is GenesisTestBase {
    function test_commitmentBindsChainGenesisRouteNonceExecutedAmountMinOutAndSalt() public {
        _readyForTranches();
        uint256 amount = _maxTranche();
        uint256[5] memory minOut = _minimumOut(amount);
        bytes32 salt = keccak256("bound-salt");

        bytes32 expected = keccak256(
            abi.encode(
                block.chainid,
                address(genesis),
                ROUTES_HASH,
                genesis.trancheNonce(),
                genesis.totalExecutedETH(),
                amount,
                minOut,
                salt
            )
        );
        assertEq(_trancheCommitment(amount, minOut, salt), expected);

        minOut[4] += 1;
        assertNotEq(_trancheCommitment(amount, minOut, salt), expected);
    }

    function test_revealDelayIsInclusiveAtBlockPlusFifty() public {
        _readyForTranches();
        (uint256 amount, uint256[5] memory minOut, bytes32 salt) = _commitNext("delay");

        vm.roll(block.number + 49);
        vm.prank(keeper);
        vm.expectRevert();
        genesis.executeTranche(amount, minOut, salt);
        vm.roll(block.number + 1);
        vm.prank(keeper);
        genesis.executeTranche(amount, minOut, salt);

        assertEq(genesis.totalExecutedETH(), amount);
    }

    function test_revealExpiryIsExclusiveAtPlusTwelveHundredAndPermissionless() public {
        _readyForTranches();
        (uint256 amount, uint256[5] memory minOut, bytes32 salt) = _commitNext("expiry");
        uint256 commitBlock = genesis.pendingTrancheBlock();
        vm.roll(commitBlock + 1_199);
        vm.prank(keeper);
        genesis.executeTranche(amount, minOut, salt);
        assertEq(genesis.totalExecutedETH(), amount);

        vm.warp(block.timestamp + 12 minutes);
        (, minOut, salt) = _commitNext("expiry-two");
        commitBlock = genesis.pendingTrancheBlock();
        vm.roll(commitBlock + 1_200);
        uint256 beforeExecuted = genesis.totalExecutedETH();
        uint256 beforeCooldown = genesis.lastSuccessfulTrancheAt();
        genesis.expireTranche();
        assertEq(genesis.pendingTrancheCommitment(), bytes32(0));
        assertEq(genesis.totalExecutedETH(), beforeExecuted);
        assertEq(genesis.lastSuccessfulTrancheAt(), beforeCooldown);
    }

    function test_trancheMustBeFiveDivisibleWithinFiveToTenPercentAndMinimum() public {
        _readyForTranches();
        uint256 budget = genesis.basketBudget();
        uint256 belowFivePercent = ((budget * 5) / 100) - 5;
        uint256[5] memory minOut = _minimumOut(belowFivePercent);
        bytes32 salt = keccak256("too-small");
        bytes32 commitment = _trancheCommitment(belowFivePercent, minOut, salt);
        vm.prank(keeper);
        genesis.commitTranche(commitment);
        vm.roll(block.number + 50);
        vm.prank(keeper);
        vm.expectRevert();
        genesis.executeTranche(belowFivePercent, minOut, salt);

        // Expire the failed commitment, then prove an unaligned amount is rejected too.
        vm.roll(genesis.pendingTrancheBlock() + 1_200);
        genesis.expireTranche();
        uint256 unaligned = _maxTranche() - 1;
        minOut = _minimumOut(unaligned - (unaligned % 5));
        salt = keccak256("unaligned");
        commitment = _trancheCommitment(unaligned, minOut, salt);
        vm.prank(keeper);
        genesis.commitTranche(commitment);
        vm.roll(block.number + 50);
        vm.prank(keeper);
        vm.expectRevert();
        genesis.executeTranche(unaligned, minOut, salt);
    }

    function test_minOutUsesExactSingleRoundFloorAndRejectsOneBelow() public {
        _readyForTranches();
        uint256 amount = _maxTranche();
        uint256[5] memory minOut = _minimumOut(amount);
        assertEq(minOut[0], ((amount / 5) * 97) / 100);
        minOut[2] -= 1;
        bytes32 salt = keccak256("below-reference");
        bytes32 commitment = _trancheCommitment(amount, minOut, salt);
        vm.prank(keeper);
        genesis.commitTranche(commitment);
        vm.roll(block.number + 50);

        vm.prank(keeper);
        vm.expectRevert();
        genesis.executeTranche(amount, minOut, salt);
        assertEq(genesis.totalExecutedETH(), 0);
    }

    function test_successCooldownIsTwelveMinutesAndFailedExecutionDoesNotAdvanceIt() public {
        _readyForTranches();
        (uint256 amount, uint256[5] memory minOut, bytes32 salt) = _commitNext("first");
        vm.roll(block.number + 50);
        vm.prank(keeper);
        genesis.executeTranche(amount, minOut, salt);
        uint256 firstAt = block.timestamp;

        (, minOut, salt) = _commitNext("second");
        vm.roll(block.number + 50);
        vm.warp(firstAt + 12 minutes - 1);
        vm.prank(keeper);
        vm.expectRevert();
        genesis.executeTranche(amount, minOut, salt);
        assertEq(genesis.lastSuccessfulTrancheAt(), firstAt);

        vm.warp(firstAt + 12 minutes);
        vm.prank(keeper);
        genesis.executeTranche(amount, minOut, salt);
        assertEq(genesis.lastSuccessfulTrancheAt(), firstAt + 12 minutes);
    }

    function test_trancheMayNotStrandRemainderBelowMinimumExecutable() public {
        _readyForTranches();
        for (uint256 i; i < 9; ++i) {
            _executeSuccessful(_maxTranche(), bytes32(i + 1));
        }
        uint256 remaining = genesis.basketBudget() - genesis.totalExecutedETH();
        uint256 amount = remaining - genesis.minExecutableTranche() + 5;
        uint256[5] memory minOut = _minimumOut(amount);
        bytes32 salt = keccak256("stranded");
        bytes32 commitment = _trancheCommitment(amount, minOut, salt);
        vm.prank(keeper);
        genesis.commitTranche(commitment);
        vm.roll(block.number + 50);
        vm.warp(genesis.lastSuccessfulTrancheAt() + 12 minutes);

        vm.prank(keeper);
        vm.expectRevert();
        genesis.executeTranche(amount, minOut, salt);
        assertEq(genesis.basketBudget() - genesis.totalExecutedETH(), remaining);
    }

    function test_finalRemainderMayBeBelowFivePercentButNotBelowMinimumAndLastWaitsTwoHours() public {
        _readyForTranches();
        uint256 max = _maxTranche();
        for (uint256 i; i < 9; ++i) {
            _executeSuccessful(max, bytes32(i + 1));
        }
        uint256 sixPercent = ((genesis.basketBudget() * 6) / 100);
        sixPercent -= sixPercent % 5;
        _executeSuccessful(sixPercent, bytes32("six-percent"));
        uint256 remainder = genesis.basketBudget() - genesis.totalExecutedETH();
        assertLt(remainder, (genesis.basketBudget() * 5) / 100);
        assertGe(remainder, genesis.minExecutableTranche());

        uint256[5] memory minOut = _minimumOut(remainder);
        bytes32 salt = keccak256("final");
        bytes32 commitment = _trancheCommitment(remainder, minOut, salt);
        vm.prank(keeper);
        genesis.commitTranche(commitment);
        vm.roll(block.number + 50);
        vm.warp(genesis.firstSuccessfulTrancheAt() + 2 hours - 1);
        vm.prank(keeper);
        vm.expectRevert();
        genesis.executeTranche(remainder, minOut, salt);

        vm.warp(genesis.firstSuccessfulTrancheAt() + 2 hours);
        vm.prank(keeper);
        genesis.executeTranche(remainder, minOut, salt);
        assertEq(uint256(genesis.state()), uint256(IGenesisEscrow.State.LiquidityPending));
    }

    function test_failedAtomicZapKeepsCommitmentEthAndCountersForRetry() public {
        _readyForTranches();
        (uint256 amount, uint256[5] memory minOut, bytes32 salt) = _commitNext("atomic-fail");
        vm.roll(block.number + 50);
        uint256 trackedBefore = genesis.trackedEthBalance();
        zap.setFailExecution(true);

        vm.prank(keeper);
        vm.expectRevert();
        genesis.executeTranche(amount, minOut, salt);

        assertEq(genesis.totalExecutedETH(), 0);
        assertEq(genesis.trackedEthBalance(), trackedBefore);
        assertNotEq(genesis.pendingTrancheCommitment(), bytes32(0));
        zap.setFailExecution(false);
        vm.prank(keeper);
        genesis.executeTranche(amount, minOut, salt);
        assertEq(genesis.totalExecutedETH(), amount);
    }

    function _readyForTranches() internal {
        _configureAndOpen();
        _depositMinimum();
        _commitGenesis();
    }

    function _maxTranche() internal view returns (uint256 amount) {
        amount = genesis.basketBudget() / 10;
        amount -= amount % 5;
    }

    function _commitNext(string memory label)
        internal
        returns (uint256 amount, uint256[5] memory minOut, bytes32 salt)
    {
        amount = _maxTranche();
        minOut = _minimumOut(amount);
        salt = keccak256(bytes(label));
        bytes32 commitment = _trancheCommitment(amount, minOut, salt);
        vm.prank(keeper);
        genesis.commitTranche(commitment);
    }

    function _executeSuccessful(uint256 amount, bytes32 salt) internal {
        uint256[5] memory minOut = _minimumOut(amount);
        bytes32 commitment = _trancheCommitment(amount, minOut, salt);
        vm.prank(keeper);
        genesis.commitTranche(commitment);
        vm.roll(block.number + 50);
        uint256 earliest = genesis.lastSuccessfulTrancheAt() + 12 minutes;
        if (block.timestamp < earliest) vm.warp(earliest);
        vm.prank(keeper);
        genesis.executeTranche(amount, minOut, salt);
    }
}
