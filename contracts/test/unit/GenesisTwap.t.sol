// SPDX-License-Identifier: MIT
pragma solidity 0.8.26;

import {Test} from "forge-std/Test.sol";
import {IV2TwapSource, IV3TwapSource} from "../../src/interfaces/ITwapSource.sol";
import {V2Twap} from "../../src/libraries/V2Twap.sol";
import {V3Twap} from "../../src/libraries/V3Twap.sol";

contract TwapHarness {
    function checkpointV2(address pool) external view returns (V2Twap.Observation memory) {
        return V2Twap.checkpoint(pool);
    }

    function rateV2(
        address pool,
        address tokenIn,
        address tokenOut,
        V2Twap.Observation calldata start,
        V2Twap.Observation calldata end
    ) external view returns (uint256 rateX18, uint32 elapsed) {
        return V2Twap.rate(pool, tokenIn, tokenOut, start, end);
    }

    function rateV3(address pool, address tokenIn, address tokenOut, uint32 endSecondsAgo)
        external
        view
        returns (uint256 rateX18, int24 arithmeticMeanTick)
    {
        return V3Twap.rate(pool, tokenIn, tokenOut, endSecondsAgo);
    }
}

contract MockV2TwapPool is IV2TwapSource {
    address public immutable override token0;
    address public immutable override token1;
    uint256 public override price0CumulativeLast;
    uint256 public override price1CumulativeLast;
    uint112 internal reserve0;
    uint112 internal reserve1;
    uint32 internal blockTimestampLast;

    constructor(address token0_, address token1_) {
        token0 = token0_;
        token1 = token1_;
    }

    function setState(
        uint256 price0CumulativeLast_,
        uint256 price1CumulativeLast_,
        uint112 reserve0_,
        uint112 reserve1_,
        uint32 blockTimestampLast_
    ) external {
        price0CumulativeLast = price0CumulativeLast_;
        price1CumulativeLast = price1CumulativeLast_;
        reserve0 = reserve0_;
        reserve1 = reserve1_;
        blockTimestampLast = blockTimestampLast_;
    }

    function getReserves() external view override returns (uint112, uint112, uint32) {
        return (reserve0, reserve1, blockTimestampLast);
    }
}

    contract MockV3TwapPool is IV3TwapSource {
        enum Mode {
            Normal,
            RevertObserve,
            ShortTicks,
            ShortLiquidity
        }

        address public immutable override token0;
        address public immutable override token1;
        uint32 public expectedOlderSecondsAgo;
        uint32 public expectedEndSecondsAgo;
        int56 public olderTickCumulative;
        int56 public endTickCumulative;
        Mode public mode;

        constructor(address token0_, address token1_) {
            token0 = token0_;
            token1 = token1_;
        }

        function setObservation(
            uint32 expectedOlderSecondsAgo_,
            uint32 expectedEndSecondsAgo_,
            int56 olderTickCumulative_,
            int56 endTickCumulative_
        ) external {
            expectedOlderSecondsAgo = expectedOlderSecondsAgo_;
            expectedEndSecondsAgo = expectedEndSecondsAgo_;
            olderTickCumulative = olderTickCumulative_;
            endTickCumulative = endTickCumulative_;
        }

        function setMode(Mode mode_) external {
            mode = mode_;
        }

        function observe(uint32[] calldata secondsAgos)
            external
            view
            override
            returns (int56[] memory tickCumulatives, uint160[] memory secondsPerLiquidityCumulativeX128s)
        {
            if (mode == Mode.RevertObserve) revert("observe failed");
            require(secondsAgos.length == 2, "wrong length");
            require(secondsAgos[0] == expectedOlderSecondsAgo, "wrong older pin");
            require(secondsAgos[1] == expectedEndSecondsAgo, "wrong end pin");

            tickCumulatives = new int56[](mode == Mode.ShortTicks ? 1 : 2);
            tickCumulatives[0] = olderTickCumulative;
            if (tickCumulatives.length == 2) tickCumulatives[1] = endTickCumulative;

            secondsPerLiquidityCumulativeX128s = new uint160[](mode == Mode.ShortLiquidity ? 1 : 2);
        }
    }

        contract GenesisTwapTest is Test {
            uint256 internal constant Q112 = 1 << 112;
            uint32 internal constant WINDOW = 30 minutes;

            address internal token0 = address(0x1000);
            address internal token1 = address(0x2000);
            TwapHarness internal harness;
            MockV2TwapPool internal v2Pool;
            MockV3TwapPool internal v3Pool;

            function setUp() public {
                harness = new TwapHarness();
                v2Pool = new MockV2TwapPool(token0, token1);
                v3Pool = new MockV3TwapPool(token0, token1);
            }

            function test_v2CheckpointExtendsBothCumulativesToPinnedBlockTimestamp() public {
                vm.warp(2_800);
                uint256 price0Start = 7;
                uint256 price1Start = 11;
                v2Pool.setState(price0Start, price1Start, 2, 6, 1_000);

                V2Twap.Observation memory observation = harness.checkpointV2(address(v2Pool));

                uint256 price0X112 = (uint256(6) << 112) / 2;
                uint256 price1X112 = (uint256(2) << 112) / 6;
                assertEq(observation.timestamp, 2_800);
                assertEq(observation.price0Cumulative, price0Start + price0X112 * WINDOW);
                assertEq(observation.price1Cumulative, price1Start + price1X112 * WINDOW);
            }

            function test_v2CheckpointUsesUint32TimestampAndCumulativeWraparound() public {
                vm.warp(uint256(type(uint32).max) + 6);
                uint32 lastTimestamp = type(uint32).max - 4;
                uint32 elapsed = 10;
                uint256 increment = Q112 * elapsed;
                uint256 start;
                unchecked {
                    start = type(uint256).max - increment + 5;
                }
                v2Pool.setState(start, start, 1, 1, lastTimestamp);

                V2Twap.Observation memory observation = harness.checkpointV2(address(v2Pool));

                uint256 expected;
                unchecked {
                    expected = start + increment;
                }
                assertEq(observation.timestamp, 5);
                assertEq(observation.price0Cumulative, expected);
                assertEq(observation.price1Cumulative, expected);
            }

            function test_v2CheckpointRejectsZeroReserves() public {
                vm.warp(2_800);
                v2Pool.setState(0, 0, 0, 1, 1_000);

                vm.expectRevert(V2Twap.InvalidReserves.selector);
                harness.checkpointV2(address(v2Pool));
            }

            function test_v2RateUsesPinnedCumulativeWindowAndBothTokenOrientations() public view {
                V2Twap.Observation memory start = _observation(1_000, 17, 23);
                uint256 price0X112 = 3 * Q112;
                uint256 price1X112 = Q112 / 3;
                V2Twap.Observation memory end = _observation(
                    2_800, start.price0Cumulative + price0X112 * WINDOW, start.price1Cumulative + price1X112 * WINDOW
                );

                (uint256 forward, uint32 forwardElapsed) = harness.rateV2(address(v2Pool), token0, token1, start, end);
                (uint256 reverse, uint32 reverseElapsed) = harness.rateV2(address(v2Pool), token1, token0, start, end);

                assertEq(forward, 3e18);
                assertEq(reverse, (price1X112 * 1e18) / Q112);
                assertEq(forwardElapsed, WINDOW);
                assertEq(reverseElapsed, WINDOW);
            }

            function test_v2RateAcceptsMaximumPinnedWindowAndDividesByActualElapsed() public view {
                uint32 actualElapsed = 1 hours;
                uint256 priceX112 = 7 * Q112;
                V2Twap.Observation memory start = _observation(5_000, 100, 200);
                V2Twap.Observation memory end = _observation(
                    start.timestamp + actualElapsed,
                    start.price0Cumulative + priceX112 * actualElapsed,
                    start.price1Cumulative + (Q112 / 7) * actualElapsed
                );

                (uint256 rateX18, uint32 elapsed) = harness.rateV2(address(v2Pool), token0, token1, start, end);

                assertEq(rateX18, 7e18);
                assertEq(elapsed, actualElapsed);
            }

            function test_v2RateRejectsWindowAboveOneHourOrReversedChronology() public {
                V2Twap.Observation memory start = _observation(1_000, 0, 0);
                V2Twap.Observation memory tooLate =
                    _observation(1_000 + 1 hours + 1, Q112 * (1 hours + 1), Q112 * (1 hours + 1));

                vm.expectRevert(V2Twap.InvalidWindow.selector);
                harness.rateV2(address(v2Pool), token0, token1, start, tooLate);

                V2Twap.Observation memory reversed = _observation(999, Q112, Q112);
                vm.expectRevert(V2Twap.InvalidWindow.selector);
                harness.rateV2(address(v2Pool), token0, token1, start, reversed);
            }

            function test_v2RateRejectsWindowOneSecondTooShort() public {
                V2Twap.Observation memory start = _observation(1_000, 0, 0);
                V2Twap.Observation memory end = _observation(2_799, Q112 * 1_799, Q112 * 1_799);

                vm.expectRevert(V2Twap.InvalidWindow.selector);
                harness.rateV2(address(v2Pool), token0, token1, start, end);
            }

            function test_v2RateHandlesTimestampAndCumulativeWraparound() public view {
                uint32 startTimestamp = type(uint32).max - 899;
                uint32 endTimestamp = 900;
                uint256 delta = 2 * Q112 * WINDOW;
                uint256 startCumulative = type(uint256).max - delta + 50;
                uint256 endCumulative;
                unchecked {
                    endCumulative = startCumulative + delta;
                }
                V2Twap.Observation memory start = _observation(startTimestamp, startCumulative, startCumulative);
                V2Twap.Observation memory end = _observation(endTimestamp, endCumulative, endCumulative);

                (uint256 rateX18, uint32 elapsed) = harness.rateV2(address(v2Pool), token0, token1, start, end);

                assertEq(elapsed, WINDOW);
                assertEq(rateX18, 2e18);
            }

            function test_v2RateRoundsDownAndRejectsZeroRoundedRate() public {
                V2Twap.Observation memory start = _observation(1_000, 0, 0);
                V2Twap.Observation memory end = _observation(2_800, WINDOW, WINDOW);

                vm.expectRevert(V2Twap.ZeroRate.selector);
                harness.rateV2(address(v2Pool), token0, token1, start, end);

                end.price0Cumulative = (Q112 / 3) * WINDOW;
                (uint256 rateX18,) = harness.rateV2(address(v2Pool), token0, token1, start, end);
                assertEq(rateX18, 333_333_333_333_333_333);
            }

            function test_v2RejectsAverageOutsideGenuineUq112x112Range() public {
                uint256 invalidAverage = uint256(type(uint224).max) + 1;
                V2Twap.Observation memory start = _observation(1_000, 0, 0);
                V2Twap.Observation memory end = _observation(2_800, invalidAverage * WINDOW, invalidAverage * WINDOW);

                vm.expectRevert(V2Twap.InvalidCumulativePrice.selector);
                harness.rateV2(address(v2Pool), token0, token1, start, end);
            }

            function test_v2RateRejectsTokenOutsidePoolOrSameToken() public {
                V2Twap.Observation memory start = _observation(1_000, 0, 0);
                V2Twap.Observation memory end = _observation(2_800, Q112 * WINDOW, Q112 * WINDOW);

                vm.expectRevert(V2Twap.InvalidTokenPair.selector);
                harness.rateV2(address(v2Pool), token0, address(0xDEAD), start, end);

                vm.expectRevert(V2Twap.InvalidTokenPair.selector);
                harness.rateV2(address(v2Pool), token0, token0, start, end);
            }

            function test_v2RateNeverFallsBackToCurrentReservesOrCurrentTime() public {
                V2Twap.Observation memory start = _observation(1_000, 0, 0);
                V2Twap.Observation memory end = _observation(2_800, 4 * Q112 * WINDOW, (Q112 / 4) * WINDOW);
                v2Pool.setState(0, 0, 1, type(uint112).max, 2_800);
                vm.warp(99_999_999);

                (uint256 rateX18, uint32 elapsed) = harness.rateV2(address(v2Pool), token0, token1, start, end);

                assertEq(rateX18, 4e18);
                assertEq(elapsed, WINDOW);
            }

            function test_v2RejectsMalformedOrRevertingSourceReturns() public {
                address source = address(0xA002);
                _mockValidV2(source);
                vm.mockCall(source, IV2TwapSource.price0CumulativeLast.selector, hex"01");
                vm.expectRevert(V2Twap.MalformedSourceReturn.selector);
                harness.checkpointV2(source);

                vm.clearMockedCalls();
                _mockValidV2(source);
                vm.mockCallRevert(source, IV2TwapSource.getReserves.selector, hex"bad0");
                vm.expectRevert(V2Twap.SourceCallFailed.selector);
                harness.checkpointV2(source);
            }

            function test_v2RejectsOutOfRangeReserveWordsAndMalformedTokenCalls() public {
                address source = address(0xA003);
                _mockValidV2(source);
                vm.mockCall(
                    source,
                    IV2TwapSource.getReserves.selector,
                    abi.encode(uint256(type(uint112).max) + 1, uint256(1), uint256(0))
                );
                vm.expectRevert(V2Twap.MalformedSourceReturn.selector);
                harness.checkpointV2(source);

                vm.clearMockedCalls();
                _mockValidV2(source);
                vm.mockCall(source, IV2TwapSource.token0.selector, hex"01");
                V2Twap.Observation memory start = _observation(1_000, 0, 0);
                V2Twap.Observation memory end = _observation(2_800, Q112 * WINDOW, Q112 * WINDOW);
                vm.expectRevert(V2Twap.MalformedSourceReturn.selector);
                harness.rateV2(source, token0, token1, start, end);

                vm.clearMockedCalls();
                _mockValidV2(source);
                vm.mockCallRevert(source, IV2TwapSource.token1.selector, hex"bad1");
                vm.expectRevert(V2Twap.SourceCallFailed.selector);
                harness.rateV2(source, token0, token1, start, end);
            }

            function test_v2BoundsOversizedReturnDataAndRejectsZeroEndpoints() public {
                address source = address(0xA004);
                _mockValidV2(source);
                bytes memory bomb = new bytes(1 << 20);
                vm.mockCall(source, IV2TwapSource.price0CumulativeLast.selector, bomb);
                vm.expectRevert(V2Twap.MalformedSourceReturn.selector);
                harness.checkpointV2{gas: 150_000}(source);

                vm.clearMockedCalls();
                _mockValidV2(source);
                vm.mockCall(source, IV2TwapSource.token0.selector, abi.encode(address(0)));
                V2Twap.Observation memory start = _observation(1_000, 0, 0);
                V2Twap.Observation memory end = _observation(2_800, Q112 * WINDOW, Q112 * WINDOW);
                vm.expectRevert(V2Twap.InvalidTokenPair.selector);
                harness.rateV2(source, address(0), token1, start, end);
            }

            function test_v3QueriesExactPinnedThirtyMinuteWindow() public {
                uint32 endSecondsAgo = 600;
                v3Pool.setObservation(endSecondsAgo + WINDOW, endSecondsAgo, 100, 1_900);

                (uint256 rateX18, int24 tick) = harness.rateV3(address(v3Pool), token0, token1, endSecondsAgo);

                assertEq(tick, 1);
                assertEq(rateX18, 1_000_100_000_000_000_000);
            }

            function test_v3EndAtNowUsesObserve1800AndZeroWithoutSpotFallback() public {
                v3Pool.setObservation(WINDOW, 0, 0, 0);

                (uint256 rateX18, int24 tick) = harness.rateV3(address(v3Pool), token0, token1, 0);

                assertEq(tick, 0);
                assertEq(rateX18, 1e18);
            }

            function test_v3UsesCanonicalNegativeTickFloorAndReverseOrientation() public {
                v3Pool.setObservation(WINDOW, 0, 0, -1);

                (uint256 forward, int24 tick) = harness.rateV3(address(v3Pool), token0, token1, 0);
                (uint256 reverse,) = harness.rateV3(address(v3Pool), token1, token0, 0);

                assertEq(tick, -1);
                assertEq(forward, 999_900_009_999_000_099);
                assertEq(reverse, 1_000_099_999_999_999_999);
            }

            function test_v3RateIsRawBaseUnitRatioWithoutDecimalRescaling() public {
                v3Pool.setObservation(WINDOW, 0, 77, 77);

                (uint256 rateX18,) = harness.rateV3(address(v3Pool), token0, token1, 0);

                assertEq(rateX18, 1e18, "one raw output unit per raw input unit");
                assertEq((1 ether * rateX18) / 1e18, 1 ether, "libraries do not invent token decimals");
            }

            function test_v3TickCumulativeWraparoundUsesFixedWindowDelta() public {
                int56 older = type(int56).max - 1_000;
                int56 newer;
                unchecked {
                    newer = older + int56(uint56(WINDOW));
                }
                v3Pool.setObservation(WINDOW, 0, older, newer);

                (uint256 rateX18, int24 tick) = harness.rateV3(address(v3Pool), token0, token1, 0);

                assertEq(tick, 1);
                assertEq(rateX18, 1_000_100_000_000_000_000);
            }

            function test_v3RejectsMeanTickOutsideCanonicalTickMathRange() public {
                int56 invalidDelta = int56(int256(887_273) * int256(uint256(WINDOW)));
                v3Pool.setObservation(WINDOW, 0, 0, invalidDelta);

                vm.expectRevert(V3Twap.InvalidMeanTick.selector);
                harness.rateV3(address(v3Pool), token0, token1, 0);
            }

            function test_v3RejectsOrientationThatRoundsExtremeRateToZero() public {
                int56 minTickDelta = int56(int256(-887_272) * int256(uint256(WINDOW)));
                v3Pool.setObservation(WINDOW, 0, 0, minTickDelta);

                vm.expectRevert(V3Twap.ZeroRate.selector);
                harness.rateV3(address(v3Pool), token0, token1, 0);
            }

            function test_v3ExtremeTicksCoverWideRatioBranchAndFiniteReverseBoundary() public {
                int56 maxTickDelta = int56(int256(887_272) * int256(uint256(WINDOW)));
                v3Pool.setObservation(WINDOW, 0, 0, maxTickDelta);

                (uint256 maxForward, int24 maxTick) = harness.rateV3(address(v3Pool), token0, token1, 0);
                assertEq(maxTick, 887_272);
                assertEq(maxForward, 340_256_786_836_388_094_070_642_339_899_681_172_762_184_831_912_720_469_415);

                vm.expectRevert(V3Twap.ZeroRate.selector);
                harness.rateV3(address(v3Pool), token1, token0, 0);

                int56 minTickDelta = int56(int256(-887_272) * int256(uint256(WINDOW)));
                v3Pool.setObservation(WINDOW, 0, 0, minTickDelta);
                (uint256 minReverse, int24 minTick) = harness.rateV3(address(v3Pool), token1, token0, 0);
                assertEq(minTick, -887_272);
                assertEq(minReverse, 340_256_786_698_763_678_858_396_856_460_488_307_819_979_090_561_464_864_775);
            }

            function test_v3RejectsSecondsAgoAdditionOverflow() public {
                vm.expectRevert(V3Twap.WindowOverflow.selector);
                harness.rateV3(address(v3Pool), token0, token1, type(uint32).max - WINDOW + 1);
            }

            function test_v3RejectsTokenOutsidePoolOrSameToken() public {
                v3Pool.setObservation(WINDOW, 0, 0, 0);

                vm.expectRevert(V3Twap.InvalidTokenPair.selector);
                harness.rateV3(address(v3Pool), token0, address(0xDEAD), 0);

                vm.expectRevert(V3Twap.InvalidTokenPair.selector);
                harness.rateV3(address(v3Pool), token0, token0, 0);
            }

            function test_v3RejectsRevertingOrWrongLengthObserveResponses() public {
                v3Pool.setObservation(WINDOW, 0, 0, 0);
                v3Pool.setMode(MockV3TwapPool.Mode.RevertObserve);
                vm.expectRevert(V3Twap.SourceCallFailed.selector);
                harness.rateV3(address(v3Pool), token0, token1, 0);

                v3Pool.setMode(MockV3TwapPool.Mode.ShortTicks);
                vm.expectRevert(V3Twap.MalformedSourceReturn.selector);
                harness.rateV3(address(v3Pool), token0, token1, 0);

                v3Pool.setMode(MockV3TwapPool.Mode.ShortLiquidity);
                vm.expectRevert(V3Twap.MalformedSourceReturn.selector);
                harness.rateV3(address(v3Pool), token0, token1, 0);
            }

            function test_v3RejectsMalformedRawObserveReturn() public {
                v3Pool.setObservation(WINDOW, 0, 0, 0);
                vm.mockCall(address(v3Pool), IV3TwapSource.observe.selector, hex"01");

                vm.expectRevert(V3Twap.MalformedSourceReturn.selector);
                harness.rateV3(address(v3Pool), token0, token1, 0);
            }

            function test_v3RejectsMalformedNarrowWordsAndTokenCalls() public {
                int56[] memory ticks = new int56[](2);
                uint160[] memory liquidities = new uint160[](2);
                bytes memory malformedTicks = abi.encode(ticks, liquidities);
                assembly ("memory-safe") {
                    mstore(add(malformedTicks, 0x80), shl(56, 1))
                }
                vm.mockCall(address(v3Pool), IV3TwapSource.observe.selector, malformedTicks);
                vm.expectRevert(V3Twap.MalformedSourceReturn.selector);
                harness.rateV3(address(v3Pool), token0, token1, 0);

                vm.clearMockedCalls();
                bytes memory malformedLiquidity = abi.encode(ticks, liquidities);
                assembly ("memory-safe") {
                    mstore(add(malformedLiquidity, 0xe0), shl(160, 1))
                }
                vm.mockCall(address(v3Pool), IV3TwapSource.observe.selector, malformedLiquidity);
                vm.expectRevert(V3Twap.MalformedSourceReturn.selector);
                harness.rateV3(address(v3Pool), token0, token1, 0);

                vm.clearMockedCalls();
                vm.mockCall(address(v3Pool), IV3TwapSource.token0.selector, hex"01");
                vm.expectRevert(V3Twap.MalformedSourceReturn.selector);
                harness.rateV3(address(v3Pool), token0, token1, 0);

                vm.clearMockedCalls();
                vm.mockCallRevert(address(v3Pool), IV3TwapSource.token1.selector, hex"bad1");
                vm.expectRevert(V3Twap.SourceCallFailed.selector);
                harness.rateV3(address(v3Pool), token0, token1, 0);
            }

            function test_v3BoundsOversizedReturnDataAndRejectsZeroEndpoints() public {
                bytes memory bomb = new bytes(1 << 20);
                vm.mockCall(address(v3Pool), IV3TwapSource.observe.selector, bomb);
                vm.expectRevert(V3Twap.MalformedSourceReturn.selector);
                harness.rateV3{gas: 200_000}(address(v3Pool), token0, token1, 0);

                vm.clearMockedCalls();
                address source = address(0xA005);
                vm.mockCall(source, IV3TwapSource.token0.selector, abi.encode(address(0)));
                vm.mockCall(source, IV3TwapSource.token1.selector, abi.encode(token1));
                vm.expectRevert(V3Twap.InvalidTokenPair.selector);
                harness.rateV3(source, address(0), token1, 0);
            }

            function _observation(uint32 timestamp, uint256 price0Cumulative, uint256 price1Cumulative)
                internal
                pure
                returns (V2Twap.Observation memory)
            {
                return V2Twap.Observation(timestamp, price0Cumulative, price1Cumulative);
            }

            function _mockValidV2(address source) internal {
                vm.mockCall(source, IV2TwapSource.token0.selector, abi.encode(token0));
                vm.mockCall(source, IV2TwapSource.token1.selector, abi.encode(token1));
                vm.mockCall(source, IV2TwapSource.price0CumulativeLast.selector, abi.encode(uint256(0)));
                vm.mockCall(source, IV2TwapSource.price1CumulativeLast.selector, abi.encode(uint256(0)));
                vm.mockCall(source, IV2TwapSource.getReserves.selector, abi.encode(uint112(1), uint112(1), uint32(0)));
            }
        }
