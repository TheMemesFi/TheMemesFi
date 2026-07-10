// SPDX-License-Identifier: MIT
pragma solidity 0.8.26;

import {Test} from "forge-std/Test.sol";
import {FeeCollector} from "../../src/FeeCollector.sol";

contract RejectingFeeRecipient {
    receive() external payable {
        revert("recipient rejects ETH");
    }
}

contract FeeCollectorTest is Test {
    address internal recipient = makeAddr("recipient");
    address internal setupAuthority = makeAddr("setupAuthority");
    address internal zap = makeAddr("zap");
    address internal hook = makeAddr("hook");
    address internal genesis = makeAddr("genesis");
    address internal outsider = makeAddr("outsider");

    FeeCollector internal collector;

    function setUp() public {
        collector = new FeeCollector(recipient, setupAuthority);
    }

    function test_ConstructorStoresImmutableRecipient() public view {
        assertEq(collector.recipient(), recipient);
    }

    function test_ConstructorRejectsZeroRecipient() public {
        vm.expectRevert(FeeCollector.ZeroAddress.selector);
        new FeeCollector(address(0), setupAuthority);
    }

    function test_ConstructorRejectsZeroSetupAuthority() public {
        vm.expectRevert(FeeCollector.ZeroAddress.selector);
        new FeeCollector(recipient, address(0));
    }

    function test_SourceIntrospectionReportsEmptyPreconfigurationState() public view {
        assertFalse(collector.sourcesConfigured());
        assertFalse(collector.sourcesFinalized());
        assertEq(uint256(collector.sourceMode(zap)), uint256(FeeCollector.FeeSourceMode.None));
        assertEq(uint256(collector.sourceMode(hook)), uint256(FeeCollector.FeeSourceMode.None));
        assertEq(uint256(collector.sourceMode(genesis)), uint256(FeeCollector.FeeSourceMode.None));
    }

    function test_SourceIntrospectionReportsConfiguredModesBeforeFinalization() public {
        vm.prank(setupAuthority);
        collector.configureSources(zap, hook, genesis);

        assertTrue(collector.sourcesConfigured());
        assertFalse(collector.sourcesFinalized());
        assertEq(uint256(collector.sourceMode(zap)), uint256(FeeCollector.FeeSourceMode.Payable));
        assertEq(uint256(collector.sourceMode(hook)), uint256(FeeCollector.FeeSourceMode.AccountOnly));
        assertEq(uint256(collector.sourceMode(genesis)), uint256(FeeCollector.FeeSourceMode.Payable));
    }

    function test_SourceIntrospectionPersistsExactModesAfterFinalization() public {
        _configureAndFinalize(collector);

        assertTrue(collector.sourcesConfigured());
        assertTrue(collector.sourcesFinalized());
        assertEq(uint256(collector.sourceMode(zap)), uint256(FeeCollector.FeeSourceMode.Payable));
        assertEq(uint256(collector.sourceMode(hook)), uint256(FeeCollector.FeeSourceMode.AccountOnly));
        assertEq(uint256(collector.sourceMode(genesis)), uint256(FeeCollector.FeeSourceMode.Payable));
    }

    function test_SourceModeReportsNoneForUnapprovedAddressBeforeAndAfterFinalization() public {
        assertEq(uint256(collector.sourceMode(outsider)), uint256(FeeCollector.FeeSourceMode.None));

        _configureAndFinalize(collector);

        assertEq(uint256(collector.sourceMode(outsider)), uint256(FeeCollector.FeeSourceMode.None));
    }

    function test_SourceIntrospectionDoesNotMutateCollectorState() public {
        vm.prank(setupAuthority);
        collector.configureSources(zap, hook, genesis);

        address authorityBefore = collector.setupAuthority();
        uint256 totalBefore = collector.totalProjectFeesReceived();
        uint256 unflushedBefore = collector.recordedUnflushedFees();
        uint256 balanceBefore = address(collector).balance;

        vm.record();
        collector.sourceMode(zap);
        collector.sourcesConfigured();
        collector.sourcesFinalized();
        (, bytes32[] memory writes) = vm.accesses(address(collector));

        assertEq(writes.length, 0);
        assertEq(collector.setupAuthority(), authorityBefore);
        assertEq(collector.totalProjectFeesReceived(), totalBefore);
        assertEq(collector.recordedUnflushedFees(), unflushedBefore);
        assertEq(address(collector).balance, balanceBefore);
    }

    function test_OnlySetupAuthorityCanConfigureSources() public {
        vm.prank(outsider);
        vm.expectRevert(FeeCollector.OnlySetupAuthority.selector);
        collector.configureSources(zap, hook, genesis);
    }

    function test_ConfigureSourcesRejectsZeroOrDuplicateSources() public {
        vm.startPrank(setupAuthority);

        vm.expectRevert(FeeCollector.ZeroAddress.selector);
        collector.configureSources(address(0), hook, genesis);

        vm.expectRevert(FeeCollector.ZeroAddress.selector);
        collector.configureSources(zap, address(0), genesis);

        vm.expectRevert(FeeCollector.ZeroAddress.selector);
        collector.configureSources(zap, hook, address(0));

        vm.expectRevert(FeeCollector.DuplicateSource.selector);
        collector.configureSources(zap, zap, genesis);

        vm.expectRevert(FeeCollector.DuplicateSource.selector);
        collector.configureSources(zap, hook, zap);

        vm.expectRevert(FeeCollector.DuplicateSource.selector);
        collector.configureSources(zap, hook, hook);

        vm.stopPrank();
    }

    function test_ConfigureSourcesCanRunOnlyOnce() public {
        vm.startPrank(setupAuthority);
        collector.configureSources(zap, hook, genesis);

        vm.expectRevert(FeeCollector.SourcesAlreadyConfigured.selector);
        collector.configureSources(makeAddr("otherZap"), makeAddr("otherHook"), makeAddr("otherGenesis"));
        vm.stopPrank();
    }

    function test_FinalizeRequiresConfigurationAndSetupAuthority() public {
        vm.prank(setupAuthority);
        vm.expectRevert(FeeCollector.SourcesNotConfigured.selector);
        collector.finalizeSources();

        vm.prank(setupAuthority);
        collector.configureSources(zap, hook, genesis);

        vm.prank(outsider);
        vm.expectRevert(FeeCollector.OnlySetupAuthority.selector);
        collector.finalizeSources();
    }

    function test_FinalizeErasesSetupAuthorityAndCannotRunAgain() public {
        _configureAndFinalize(collector);

        assertEq(collector.setupAuthority(), address(0));

        vm.prank(setupAuthority);
        vm.expectRevert(FeeCollector.OnlySetupAuthority.selector);
        collector.finalizeSources();

        vm.prank(setupAuthority);
        vm.expectRevert(FeeCollector.OnlySetupAuthority.selector);
        collector.configureSources(zap, hook, genesis);
    }

    function test_RecordProjectFeeRejectsBeforeFinalization() public {
        vm.prank(setupAuthority);
        collector.configureSources(zap, hook, genesis);

        vm.deal(zap, 1 ether);
        vm.prank(zap);
        vm.expectRevert(FeeCollector.SourcesNotFinalized.selector);
        collector.recordProjectFee{value: 1 ether}(1 ether);
    }

    function test_RecordProjectFeeRejectsFourthSource() public {
        _configureAndFinalize(collector);

        vm.deal(outsider, 1 ether);
        vm.prank(outsider);
        vm.expectRevert(FeeCollector.UnapprovedSource.selector);
        collector.recordProjectFee{value: 1 ether}(1 ether);
    }

    function test_ZapAndGenesisRecordOnlyExactPayableAmounts() public {
        _configureAndFinalize(collector);
        vm.deal(zap, 10 ether);
        vm.deal(genesis, 10 ether);

        vm.prank(zap);
        collector.recordProjectFee{value: 2 ether}(2 ether);

        vm.prank(genesis);
        collector.recordProjectFee{value: 3 ether}(3 ether);

        assertEq(address(collector).balance, 5 ether);
        assertEq(collector.recordedUnflushedFees(), 5 ether);
        assertEq(collector.totalProjectFeesReceived(), 5 ether);

        vm.prank(zap);
        vm.expectRevert(FeeCollector.IncorrectPayment.selector);
        collector.recordProjectFee{value: 1 ether}(2 ether);

        vm.prank(genesis);
        vm.expectRevert(FeeCollector.IncorrectPayment.selector);
        collector.recordProjectFee{value: 2 ether}(1 ether);
    }

    function test_HookRecordsOnlyPrepaidUnrecordedBalanceWithoutValue() public {
        _configureAndFinalize(collector);

        vm.deal(address(this), 4 ether);
        (bool paid,) = address(collector).call{value: 4 ether}("");
        assertTrue(paid);
        assertEq(collector.totalProjectFeesReceived(), 0, "prepayment is not yet earned");

        vm.prank(hook);
        collector.recordProjectFee(3 ether);

        assertEq(address(collector).balance, 4 ether);
        assertEq(collector.recordedUnflushedFees(), 3 ether);
        assertEq(collector.totalProjectFeesReceived(), 3 ether);

        vm.prank(hook);
        vm.expectRevert(FeeCollector.InsufficientUnrecordedBalance.selector);
        collector.recordProjectFee(2 ether);

        vm.deal(hook, 1 ether);
        vm.prank(hook);
        vm.expectRevert(FeeCollector.IncorrectPayment.selector);
        collector.recordProjectFee{value: 1}(1);
    }

    function test_ForcedEthDoesNotIncreaseEarnedCounters() public {
        _configureAndFinalize(collector);

        vm.deal(address(collector), 7 ether);

        assertEq(address(collector).balance, 7 ether);
        assertEq(collector.recordedUnflushedFees(), 0);
        assertEq(collector.totalProjectFeesReceived(), 0);
    }

    function test_AnyoneCanFlushFullBalanceOnlyToRecipient() public {
        _configureAndFinalize(collector);
        vm.deal(zap, 2 ether);

        vm.prank(zap);
        collector.recordProjectFee{value: 2 ether}(2 ether);
        vm.deal(address(collector), 5 ether); // Includes 3 ether that was never recorded as earned.

        uint256 recipientBefore = recipient.balance;
        vm.prank(outsider);
        uint256 flushed = collector.flush();

        assertEq(flushed, 5 ether);
        assertEq(recipient.balance - recipientBefore, 5 ether);
        assertEq(address(collector).balance, 0);
        assertEq(collector.recordedUnflushedFees(), 0);
        assertEq(collector.totalProjectFeesReceived(), 2 ether, "earned counter stays monotonic");
    }

    function test_FailedRecipientRollsBackFlushAccountingAndBalance() public {
        RejectingFeeRecipient rejectingRecipient = new RejectingFeeRecipient();
        FeeCollector rejectingCollector = new FeeCollector(address(rejectingRecipient), setupAuthority);
        _configureAndFinalize(rejectingCollector);
        vm.deal(zap, 2 ether);

        vm.prank(zap);
        rejectingCollector.recordProjectFee{value: 2 ether}(2 ether);

        vm.prank(outsider);
        vm.expectRevert(FeeCollector.TransferFailed.selector);
        rejectingCollector.flush();

        assertEq(address(rejectingCollector).balance, 2 ether);
        assertEq(rejectingCollector.recordedUnflushedFees(), 2 ether);
        assertEq(rejectingCollector.totalProjectFeesReceived(), 2 ether);
    }

    function _configureAndFinalize(FeeCollector target) internal {
        vm.startPrank(setupAuthority);
        target.configureSources(zap, hook, genesis);
        target.finalizeSources();
        vm.stopPrank();
    }
}
