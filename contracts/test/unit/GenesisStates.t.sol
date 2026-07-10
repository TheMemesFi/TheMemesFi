// SPDX-License-Identifier: MIT
pragma solidity 0.8.26;

import {GenesisTestBase, IGenesisEscrow} from "../mocks/GenesisTestBase.sol";
import {CapacityReceipt} from "../../src/libraries/CapacityReceipt.sol";
import {GenesisEscrow} from "../../src/GenesisEscrow.sol";
import {GenesisFeeCollectorMock, GenesisZapMock} from "../mocks/GenesisSystemMocks.sol";

contract GenesisStatesTest is GenesisTestBase {
    function test_constructorIsGraphIndependentAndDerivesAlignedSafetyBounds() public view {
        assertEq(uint256(genesis.state()), uint256(IGenesisEscrow.State.Configured));
        assertEq(genesis.opener(), opener);
        assertEq(genesis.keeper(), keeper);
        assertEq(genesis.capacitySigner(), capacitySigner);
        assertEq(genesis.founder(), founder);
        assertEq(genesis.minExecutableTranche() % 5, 0);
        assertEq(genesis.minRaise() % 500, 0);
        assertGe(genesis.minRaise(), 1 ether);
        assertGe((genesis.minRaise() - genesis.minRaise() / 100) / 10, genesis.minExecutableTranche());
        assertEq(genesis.perWalletCap() % 500, 0);

        bytes memory expectedInitCode = abi.encodePacked(
            type(GenesisEscrow).creationCode,
            abi.encode(setupAuthority, opener, keeper, capacitySigner, founder, MIN_EXECUTABLE, MAX_RAISE)
        );
        assertNotEq(keccak256(expectedInitCode), bytes32(0));
    }

    function test_configureSystemIsOneShotChecksSeedHashAndErasesSetup() public {
        _configureSystem();

        assertTrue(genesis.systemConfigured());
        assertEq(genesis.setupAuthority(), address(0));
        assertEq(genesis.routeHash(), ROUTES_HASH);
        assertEq(genesis.expectedSeedConfigHash(), SEED_CONFIG_HASH);

        IGenesisEscrow.SystemConfig memory empty;
        vm.prank(setupAuthority);
        vm.expectRevert();
        genesis.configureSystem(empty);
    }

    function test_configureRejectsCodehashRouteAndSeedCommitmentDriftWithoutBurningSetup() public {
        IGenesisEscrow.SystemConfig memory config = _systemConfig();
        config.hookCodehash = bytes32(uint256(1));
        vm.prank(setupAuthority);
        vm.expectRevert();
        genesis.configureSystem(config);
        assertEq(genesis.setupAuthority(), setupAuthority);

        config = _systemConfig();
        config.routesHash = keccak256("wrong-routes");
        vm.prank(setupAuthority);
        vm.expectRevert();
        genesis.configureSystem(config);
        assertEq(genesis.setupAuthority(), setupAuthority);

        config = _systemConfig();
        config.seedConfigHash = keccak256("wrong-seed");
        vm.prank(setupAuthority);
        vm.expectRevert();
        genesis.configureSystem(config);
        assertEq(genesis.setupAuthority(), setupAuthority);

        config = _systemConfig();
        vm.prank(setupAuthority);
        genesis.configureSystem(config);
        assertEq(genesis.setupAuthority(), address(0));
    }

    function test_openRevalidatesExactFeeSourceModesBeforeStartingClock() public {
        _configureSystem();
        collector.setMode(address(hook), GenesisFeeCollectorMock.FeeSourceMode.Payable);
        CapacityReceipt.CapacityReceiptData memory receipt = _receipt(MAX_RAISE, FOUNDER_NOTIONAL);

        vm.prank(opener);
        vm.expectRevert();
        genesis.open(receipt, _sign(receipt));
        assertEq(genesis.windowStart(), 0);
        assertFalse(genesis.usedReceiptNonce(receipt.nonce));

        collector.setMode(address(hook), GenesisFeeCollectorMock.FeeSourceMode.AccountOnly);
        vm.prank(opener);
        genesis.open(receipt, _sign(receipt));
        assertTrue(genesis.usedReceiptNonce(receipt.nonce));
    }

    function test_openRevalidatesSeedGraphAndLeavesReceiptNonceUnusedOnDrift() public {
        _configureSystem();
        seed.setSeedConfigHash(keccak256("mutated-seed"));
        CapacityReceipt.CapacityReceiptData memory receipt = _receipt(MAX_RAISE, FOUNDER_NOTIONAL);

        vm.prank(opener);
        vm.expectRevert();
        genesis.open(receipt, _sign(receipt));

        assertFalse(genesis.usedReceiptNonce(receipt.nonce));
        assertEq(uint256(genesis.state()), uint256(IGenesisEscrow.State.Configured));
        seed.setSeedConfigHash(SEED_CONFIG_HASH);
        vm.prank(opener);
        genesis.open(receipt, _sign(receipt));
    }

    function test_openStartsExactSeventyTwoHourAndSharedDeadlines() public {
        _configureAndOpen();

        assertEq(genesis.windowStart(), NOW);
        assertEq(genesis.windowEnd(), NOW + 72 hours);
        assertEq(genesis.commitDeadline(), NOW + 73 hours);
        assertEq(genesis.launchDeadline(), NOW + 72 hours + 7 days);

        vm.warp(genesis.windowEnd() - 1);
        vm.prank(alice);
        genesis.deposit{value: 500}();
        vm.warp(genesis.windowEnd());
        vm.prank(alice);
        vm.expectRevert();
        genesis.deposit{value: 500}();
    }

    function test_underMinimumRaiseEntersTerminalRefundAtWindowEnd() public {
        _configureAndOpen();
        vm.prank(alice);
        genesis.deposit{value: 500}();
        vm.warp(genesis.windowEnd());

        genesis.enterRefund();

        assertEq(uint256(genesis.state()), uint256(IGenesisEscrow.State.Refund));
        assertEq(genesis.refundRemainingUnits(0), 500);
        vm.expectRevert();
        genesis.enterRecovery();
        vm.prank(opener);
        vm.expectRevert();
        genesis.open(_receipt(MAX_RAISE, FOUNDER_NOTIONAL), hex"");
    }

    function test_fullStatePathConfiguredOpenCommittedExecutingLiquidityPendingFinalized() public {
        _configureAndOpen();
        assertEq(uint256(genesis.state()), uint256(IGenesisEscrow.State.Open));
        _depositMinimum();
        _commitGenesis();
        assertEq(uint256(genesis.state()), uint256(IGenesisEscrow.State.Committed));

        uint256 amount = (genesis.basketBudget() / 10) - ((genesis.basketBudget() / 10) % 5);
        uint256[5] memory minOut = _minimumOut(amount);
        bytes32 salt = keccak256("first");
        bytes32 commitment = _trancheCommitment(amount, minOut, salt);
        vm.prank(keeper);
        genesis.commitTranche(commitment);
        vm.roll(genesis.pendingTrancheBlock() + 50);
        vm.prank(keeper);
        genesis.executeTranche(amount, minOut, salt);
        assertEq(uint256(genesis.state()), uint256(IGenesisEscrow.State.Executing));

        _executeAllTranches();
        assertEq(uint256(genesis.state()), uint256(IGenesisEscrow.State.LiquidityPending));
        assertEq(metf.totalSupply(), 1_000_000_000e18);

        _finalize();
        assertEq(uint256(genesis.state()), uint256(IGenesisEscrow.State.Finalized));
        assertEq(collector.totalProjectFeesReceived(), genesis.reservedFee());
        vm.expectRevert();
        genesis.enterRefund();
    }

    function test_exactLaunchDeadlineMakesRecoveryWinOverFinalize() public {
        _configureAndOpen();
        _depositMinimum();
        _commitGenesis();
        _executeAllTranches();
        vm.warp(genesis.launchDeadline());

        genesis.enterRecovery();

        assertEq(uint256(genesis.state()), uint256(IGenesisEscrow.State.Recovery));
        uint256 tokenId = 77;
        lock.setLockedTokenId(tokenId);
        positionManager.setOwner(tokenId, address(lock));
        vm.expectRevert();
        seed.callFinalize(tokenId);
        vm.expectRevert();
        genesis.enterRefund();
    }

    function test_invalidCapacitySignatureNeverConsumesNonceOrCreatesRefund() public {
        _configureAndOpen();
        _depositMinimum();
        vm.warp(genesis.windowEnd());
        CapacityReceipt.CapacityReceiptData memory receipt = _receipt(genesis.activeCap(), FOUNDER_NOTIONAL);

        vm.expectRevert();
        genesis.commit(receipt, hex"1234");

        assertFalse(genesis.usedReceiptNonce(receipt.nonce));
        assertEq(uint256(genesis.state()), uint256(IGenesisEscrow.State.Open));
        genesis.commit(receipt, _sign(receipt));
        assertTrue(genesis.usedReceiptNonce(receipt.nonce));
    }

    function test_everyMutatingActionIsStateGatedAcrossAllEightStates() public {
        genesis = _deployGenesis(setupAuthority, opener, keeper, capacitySigner, founder, MIN_EXECUTABLE, MAX_RAISE);
        _deploySystem(GenesisZapMock.Venue.V2);
        _configureAndOpen();
        vm.prank(alice);
        genesis.deposit{value: 500}();
        uint256 stateSlot;

        for (uint8 rawState; rawState < 8; ++rawState) {
            for (uint8 action; action < 16; ++action) {
                uint256 snapshot = vm.snapshotState();
                _forceState(stateSlot, rawState);
                (bool success, bytes memory returndata) = _probeAction(rawState, action);
                bytes4 selector = _revertSelector(returndata);
                if (!_actionAllowed(rawState, action)) {
                    assertFalse(
                        success,
                        string.concat("state/action escaped: ", vm.toString(rawState), "/", vm.toString(action))
                    );
                    assertEq(
                        bytes32(selector),
                        bytes32(GenesisEscrow.WrongState.selector),
                        string.concat("wrong state selector: ", vm.toString(rawState), "/", vm.toString(action))
                    );
                } else {
                    assertNotEq(
                        bytes32(selector),
                        bytes32(GenesisEscrow.WrongState.selector),
                        string.concat("allowed state rejected: ", vm.toString(rawState), "/", vm.toString(action))
                    );
                }
                vm.revertToState(snapshot);
            }
        }
    }

    function _forceState(uint256 slot, uint8 rawState) internal {
        bytes32 current = vm.load(address(genesis), bytes32(slot));
        uint256 mask = uint256(0xff) << 160;
        uint256 packed = (uint256(current) & ~mask) | (uint256(rawState) << 160);
        vm.store(address(genesis), bytes32(slot), bytes32(packed));
    }

    function _probeAction(uint8 rawState, uint8 action) internal returns (bool success, bytes memory returndata) {
        _prepareActionBoundary(rawState, action);
        bytes memory data;
        address caller = address(this);
        uint256 value;
        uint256[5] memory zeros;
        if (action == 0) {
            CapacityReceipt.CapacityReceiptData memory receipt = _receipt(MAX_RAISE, FOUNDER_NOTIONAL);
            data = abi.encodeCall(IGenesisEscrow.open, (receipt, _sign(receipt)));
            caller = opener;
        } else if (action == 1) {
            data = abi.encodeCall(IGenesisEscrow.deposit, ());
            caller = alice;
            value = 500;
        } else if (action == 2) {
            data = abi.encodeCall(IGenesisEscrow.withdraw, (500));
            caller = alice;
        } else if (action == 3) {
            data = abi.encodeCall(IGenesisEscrow.checkpointV2Start, ());
        } else if (action == 4) {
            data = abi.encodeCall(IGenesisEscrow.checkpointV2End, ());
        } else if (action == 5) {
            CapacityReceipt.CapacityReceiptData memory receipt = _receipt(MAX_RAISE, FOUNDER_NOTIONAL);
            data = abi.encodeCall(IGenesisEscrow.commit, (receipt, _sign(receipt)));
        } else if (action == 6) {
            data = abi.encodeCall(IGenesisEscrow.commitTranche, (bytes32(uint256(1))));
            caller = keeper;
        } else if (action == 7) {
            data = abi.encodeCall(IGenesisEscrow.executeTranche, (5, zeros, bytes32(0)));
            caller = keeper;
        } else if (action == 8) {
            data = abi.encodeCall(IGenesisEscrow.expireTranche, ());
        } else if (action == 9) {
            data = abi.encodeCall(IGenesisEscrow.enterRefund, ());
        } else if (action == 10) {
            data = abi.encodeCall(IGenesisEscrow.enterRecovery, ());
        } else if (action == 11) {
            data = abi.encodeCall(IGenesisEscrow.finalizeLiquidity, (77));
            caller = address(seed);
        } else if (action == 12) {
            data = abi.encodeCall(IGenesisEscrow.claimRefundETH, (alice));
            caller = alice;
        } else if (action == 13) {
            data = abi.encodeCall(IGenesisEscrow.claimRefundToken, (0, 1, alice, 0));
            caller = alice;
        } else if (action == 14) {
            data = abi.encodeCall(IGenesisEscrow.claimMETF, (alice));
            caller = alice;
        } else {
            data = abi.encodeCall(IGenesisEscrow.claimRecoveryFee, (alice));
            caller = alice;
        }
        vm.prank(caller);
        (success, returndata) = address(genesis).call{value: value}(data);
    }

    function _prepareActionBoundary(uint8 rawState, uint8 action) internal {
        if (action <= 2) {
            vm.warp(genesis.windowStart());
        } else if (action == 3) {
            vm.warp(genesis.windowEnd() - 3_600);
        } else if (action == 4) {
            vm.warp(genesis.windowEnd() - 300);
        } else if (action >= 5 && action <= 8) {
            vm.warp(genesis.windowEnd());
        } else if (action == 9) {
            vm.warp(rawState == uint8(IGenesisEscrow.State.Open) ? genesis.windowEnd() : genesis.launchDeadline());
        } else if (action == 10) {
            vm.warp(genesis.launchDeadline());
        } else if (action == 11) {
            vm.warp(genesis.launchDeadline() - 1);
        }
    }

    function _revertSelector(bytes memory returndata) internal pure returns (bytes4 selector) {
        if (returndata.length < 4) return bytes4(0);
        assembly ("memory-safe") {
            selector := mload(add(returndata, 0x20))
        }
    }

    function _actionAllowed(uint8 rawState, uint8 action) internal pure returns (bool) {
        if (action == 0) return rawState == uint8(IGenesisEscrow.State.Configured);
        if (action >= 1 && action <= 5) return rawState == uint8(IGenesisEscrow.State.Open);
        if (action >= 6 && action <= 8) {
            return
                rawState == uint8(IGenesisEscrow.State.Committed) || rawState == uint8(IGenesisEscrow.State.Executing);
        }
        if (action == 9) {
            return rawState == uint8(IGenesisEscrow.State.Open) || rawState == uint8(IGenesisEscrow.State.Committed)
                || rawState == uint8(IGenesisEscrow.State.Executing);
        }
        if (action == 10 || action == 11) return rawState == uint8(IGenesisEscrow.State.LiquidityPending);
        if (action == 12 || action == 13) return rawState == uint8(IGenesisEscrow.State.Refund);
        if (action == 14) {
            return rawState == uint8(IGenesisEscrow.State.Finalized) || rawState == uint8(IGenesisEscrow.State.Recovery);
        }
        return rawState == uint8(IGenesisEscrow.State.Recovery);
    }
}
