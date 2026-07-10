// SPDX-License-Identifier: MIT
pragma solidity 0.8.26;

import {GenesisTestBase, IGenesisEscrow} from "../mocks/GenesisTestBase.sol";
import {GenesisZapMock} from "../mocks/GenesisSystemMocks.sol";
import {GenesisEscrow} from "../../src/GenesisEscrow.sol";
import {Test} from "forge-std/Test.sol";

contract GenesisTrancheValidationHarness is GenesisEscrow {
    constructor(uint256 minExecutable, uint256 maximumRaise)
        GenesisEscrow(address(1), address(2), address(3), address(4), address(5), minExecutable, maximumRaise)
    {}

    function validateSequenceStep(uint256 budget, uint256 amount, uint256 remaining) external {
        basketBudget = budget;
        _validateTranche(amount, remaining);
    }
}

contract GenesisTrancheReachabilityFuzzTest is Test {
    struct SequenceBounds {
        uint256 budget;
        uint256 finalMinimum;
        uint256 normalMinimum;
        uint256 maximum;
        uint256 count;
    }

    GenesisTrancheValidationHarness[] private validators;

    function setUp() public {
        validators.push(new GenesisTrancheValidationHarness(1, 2 ether));
        validators.push(new GenesisTrancheValidationHarness(0.01 ether, 3 ether));
        validators.push(new GenesisTrancheValidationHarness(0.05 ether, 5 ether));
        validators.push(new GenesisTrancheValidationHarness(0.075 ether, 10 ether));
        validators.push(new GenesisTrancheValidationHarness(0.09 ether, 20 ether));
    }

    function testFuzz_everyMathematicallyExecutableSequenceRemainsExecutable(
        uint8 rawValidator,
        uint96 rawTotal,
        bytes32 orderingSeed
    ) public {
        GenesisTrancheValidationHarness validator = validators[uint256(rawValidator) % validators.length];
        uint256 upper = validator.minRaise() + 2 ether;
        if (upper > validator.maxRaise()) upper = validator.maxRaise();
        uint256 total = bound(uint256(rawTotal), validator.minRaise(), upper);
        total -= total % 500;
        SequenceBounds memory bounds = _sequenceBounds(validator, total);
        assertGt(bounds.count, 0, "constructor-derived committed budget must have a complete execution sequence");
        _assertExecutableSequence(validator, bounds, orderingSeed);
    }

    function _assertExecutableSequence(
        GenesisTrancheValidationHarness validator,
        SequenceBounds memory bounds,
        bytes32 orderingSeed
    ) private {
        uint256[20] memory sequence;
        uint256 minimumTotal = bounds.finalMinimum;
        for (uint256 i; i + 1 < bounds.count; ++i) {
            sequence[i] = bounds.normalMinimum;
            minimumTotal += bounds.normalMinimum;
        }
        sequence[bounds.count - 1] = bounds.finalMinimum;

        uint256 slack = bounds.budget - minimumTotal;
        uint256 offset = uint256(orderingSeed) % bounds.count;
        for (uint256 step; step < bounds.count && slack != 0; ++step) {
            uint256 index = (offset + step) % bounds.count;
            uint256 capacity = bounds.maximum - sequence[index];
            uint256 addition = capacity < slack ? capacity : slack;
            sequence[index] += addition;
            slack -= addition;
        }
        assertEq(slack, 0, "reachable interval capacity must absorb every aligned remainder");

        uint256 remaining = bounds.budget;
        for (uint256 i; i < bounds.count; ++i) {
            uint256 amount = sequence[i];
            (bool success, bytes memory reason) = address(validator)
                .call(abi.encodeCall(validator.validateSequenceStep, (bounds.budget, amount, remaining)));
            assertTrue(success, string.concat("executable sequence rejected: ", vm.toString(reason)));
            remaining -= amount;
        }
        assertEq(remaining, 0);
    }

    function _sequenceBounds(GenesisTrancheValidationHarness validator, uint256 total)
        private
        view
        returns (SequenceBounds memory bounds)
    {
        bounds.budget = total - total / 100;
        bounds.finalMinimum = validator.minExecutableTranche();
        bounds.normalMinimum = _alignUp(_ceilDiv(bounds.budget * 5, 100), 5);
        if (bounds.normalMinimum < bounds.finalMinimum) bounds.normalMinimum = bounds.finalMinimum;
        bounds.maximum = _alignDown(bounds.budget / 10, 5);
        bounds.count = _reachableCount(bounds.budget, bounds.finalMinimum, bounds.normalMinimum, bounds.maximum);
    }

    function _reachableCount(uint256 total, uint256 finalMinimum, uint256 normalMinimum, uint256 maximum)
        private
        pure
        returns (uint256)
    {
        for (uint256 count = 1; count <= 20; ++count) {
            uint256 minimum = finalMinimum + (count - 1) * normalMinimum;
            uint256 upper = count * maximum;
            if (minimum <= total && total <= upper) return count;
        }
        return 0;
    }

    function _ceilDiv(uint256 value, uint256 divisor) private pure returns (uint256) {
        return value == 0 ? 0 : (value - 1) / divisor + 1;
    }

    function _alignUp(uint256 value, uint256 unit) private pure returns (uint256) {
        uint256 remainder = value % unit;
        return remainder == 0 ? value : value + unit - remainder;
    }

    function _alignDown(uint256 value, uint256 unit) private pure returns (uint256) {
        return value - value % unit;
    }
}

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
        uint256 commitBlock = genesis.pendingTrancheBlock();

        vm.roll(commitBlock + 49);
        vm.prank(keeper);
        vm.expectRevert();
        genesis.executeTranche(amount, minOut, salt);
        vm.roll(commitBlock + 50);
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

        vm.warp(vm.getBlockTimestamp() + 12 minutes);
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
        vm.roll(genesis.pendingTrancheBlock() + 50);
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
        vm.roll(genesis.pendingTrancheBlock() + 50);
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
        vm.roll(genesis.pendingTrancheBlock() + 50);

        vm.prank(keeper);
        vm.expectRevert();
        genesis.executeTranche(amount, minOut, salt);
        assertEq(genesis.totalExecutedETH(), 0);
    }

    function test_successCooldownIsTwelveMinutesAndFailedExecutionDoesNotAdvanceIt() public {
        _readyForTranches();
        (uint256 amount, uint256[5] memory minOut, bytes32 salt) = _commitNext("first");
        vm.roll(genesis.pendingTrancheBlock() + 50);
        vm.prank(keeper);
        genesis.executeTranche(amount, minOut, salt);
        uint256 firstAt = genesis.lastSuccessfulTrancheAt();

        (, minOut, salt) = _commitNext("second");
        vm.roll(genesis.pendingTrancheBlock() + 50);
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
        vm.roll(genesis.pendingTrancheBlock() + 50);
        vm.warp(genesis.lastSuccessfulTrancheAt() + 12 minutes);

        vm.prank(keeper);
        vm.expectRevert();
        genesis.executeTranche(amount, minOut, salt);
        assertEq(genesis.basketBudget() - genesis.totalExecutedETH(), remaining);
    }

    function test_trancheCannotEnterGapBetweenReachableFutureSequenceIntervals() public {
        genesis = _deployGenesis(setupAuthority, opener, keeper, capacitySigner, founder, 0.09 ether, MAX_RAISE);
        _deploySystem(GenesisZapMock.Venue.V3);
        _configureAndOpen();
        _depositMinimum();
        _commitGenesis();

        assertEq(genesis.basketBudget(), 0.99 ether);
        assertEq(genesis.minExecutableTranche(), 0.09 ether);
        uint256 amount = 0.095 ether;
        uint256 unreachableRemainder = genesis.basketBudget() - amount;
        assertEq(unreachableRemainder, 0.895 ether);

        uint256[5] memory minOut = _minimumOut(amount);
        bytes32 salt = keccak256("unreachable-interval-gap");
        bytes32 commitment = _trancheCommitment(amount, minOut, salt);
        vm.prank(keeper);
        genesis.commitTranche(commitment);
        vm.roll(genesis.pendingTrancheBlock() + 50);

        vm.prank(keeper);
        vm.expectRevert(GenesisEscrow.InvalidTranche.selector);
        genesis.executeTranche(amount, minOut, salt);
        assertEq(genesis.totalExecutedETH(), 0);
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
        vm.roll(genesis.pendingTrancheBlock() + 50);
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
        vm.roll(genesis.pendingTrancheBlock() + 50);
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
        vm.roll(genesis.pendingTrancheBlock() + 50);
        uint256 earliest = genesis.lastSuccessfulTrancheAt() + 12 minutes;
        if (vm.getBlockTimestamp() < earliest) vm.warp(earliest);
        vm.prank(keeper);
        genesis.executeTranche(amount, minOut, salt);
    }
}
