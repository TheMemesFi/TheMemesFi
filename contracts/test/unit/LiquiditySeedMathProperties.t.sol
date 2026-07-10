// SPDX-License-Identifier: MIT
pragma solidity 0.8.26;

import {Test} from "forge-std/Test.sol";
import {Math} from "@openzeppelin/contracts/utils/math/Math.sol";
import {TickMath} from "@uniswap/v4-core/src/libraries/TickMath.sol";
import {Pool} from "@uniswap/v4-core/src/libraries/Pool.sol";

import {LiquiditySeedValidation} from "../../src/libraries/LiquiditySeedValidation.sol";

contract LiquiditySeedMathPropertiesTest is Test {
    uint256 internal constant Q128 = 1 << 128;
    uint256 internal constant Q192 = 1 << 192;
    uint256 internal constant MIN_OUTPUT_BPS = 9_700;
    uint256 internal constant BPS = 10_000;

    function test_exactTinyBoundaryWouldOvervalueByNinetyFourPercentIfMinimumWereOne() public pure {
        uint256 bootstrapAmount = 1e12;
        uint256 seedLegEth = 400_000;
        uint256 genesisLegEth = 0.2 ether;

        uint256 minimum = LiquiditySeedValidation.minimumSeedOutput(bootstrapAmount, seedLegEth, genesisLegEth);
        uint256 unsafeValueAtOne = Math.mulDiv(Math.mulDiv(bootstrapAmount, seedLegEth, 1), MIN_OUTPUT_BPS, BPS);
        uint256 safeValueAtMinimum = Math.mulDiv(Math.mulDiv(bootstrapAmount, seedLegEth, minimum), MIN_OUTPUT_BPS, BPS);

        assertEq(minimum, 2);
        assertEq(unsafeValueAtOne, 0.388 ether);
        assertGt(unsafeValueAtOne, genesisLegEth);
        assertLe(safeValueAtMinimum, genesisLegEth);
    }

    function test_minimumOutputUsesBothCeilBoundariesAndOverflowSafeMulDiv() public pure {
        assertEq(LiquiditySeedValidation.minimumSeedOutput(1, 2, 3), 1);
        assertEq(LiquiditySeedValidation.minimumSeedOutput(10, 11, 10), 11);

        uint256 large = uint256(type(uint128).max);
        uint256 minimum = LiquiditySeedValidation.minimumSeedOutput(large, large, 1);
        uint256 expectedRate = Math.mulDiv(large, large, 1, Math.Rounding.Ceil);
        uint256 expectedMinimum = Math.mulDiv(expectedRate, MIN_OUTPUT_BPS, BPS, Math.Rounding.Ceil);
        assertEq(minimum, expectedMinimum);
    }

    function testFuzz_minimumOutputConservativelyBoundsGenesisInventoryValue(
        uint256 bootstrapSeed,
        uint256 seedLegSeed,
        uint256 genesisLegSeed,
        uint256 extraOutputSeed
    ) public pure {
        uint256 bootstrapAmount = bound(bootstrapSeed, 1, 1e30);
        uint256 seedLegEth = bound(seedLegSeed, 1, 1e24);
        uint256 genesisLegEth = bound(genesisLegSeed, 1, 1e24);

        uint256 minimum = LiquiditySeedValidation.minimumSeedOutput(bootstrapAmount, seedLegEth, genesisLegEth);
        uint256 expectedRate = Math.mulDiv(bootstrapAmount, seedLegEth, genesisLegEth, Math.Rounding.Ceil);
        assertEq(minimum, Math.mulDiv(expectedRate, MIN_OUTPUT_BPS, BPS, Math.Rounding.Ceil));
        assertGt(minimum, 0);

        uint256 acceptedOutput = minimum + bound(extraOutputSeed, 0, minimum);
        uint256 markedGenesisValue = Math.mulDiv(bootstrapAmount, seedLegEth, acceptedOutput);
        uint256 conservativeGenesisValue = Math.mulDiv(markedGenesisValue, MIN_OUTPUT_BPS, BPS);
        assertLe(conservativeGenesisValue, genesisLegEth);
    }

    function testFuzz_commonRaiseScalingPreservesRatioAndLargerRaiseCannotRaiseMinimum(
        uint256 bootstrapSeed,
        uint256 seedLegSeed,
        uint256 genesisLegSeed,
        uint256 scaleSeed,
        uint256 extraGenesisSeed
    ) public pure {
        uint256 bootstrapAmount = bound(bootstrapSeed, 1, 1e24);
        uint256 seedLegEth = bound(seedLegSeed, 1, 1e24);
        uint256 genesisLegEth = bound(genesisLegSeed, 1, 1e24);
        uint256 scale = bound(scaleSeed, 1, 1e6);
        uint256 largerGenesisLeg = genesisLegEth + bound(extraGenesisSeed, 0, 1e24);

        uint256 minimum = LiquiditySeedValidation.minimumSeedOutput(bootstrapAmount, seedLegEth, genesisLegEth);
        uint256 scaledMinimum =
            LiquiditySeedValidation.minimumSeedOutput(bootstrapAmount * scale, seedLegEth, genesisLegEth * scale);
        uint256 largerRaiseMinimum =
            LiquiditySeedValidation.minimumSeedOutput(bootstrapAmount, seedLegEth, largerGenesisLeg);

        assertEq(scaledMinimum, minimum);
        assertLe(largerRaiseMinimum, minimum);
    }

    function testFuzz_consistentRaiseScalingRaisesNavAndLowersMetfPerNativePrice(
        uint16 bootstrapUnitsSeed,
        uint8 scaleSeed
    ) public pure {
        uint256 bootstrapUnits = bound(uint256(bootstrapUnitsSeed), 100, 5_000);
        uint256 scale = bound(uint256(scaleSeed), 2, 20);
        uint256 genesisSupply = 1_000_000_000e18;
        uint256 acquiredPerLeg = 1_000e18;

        LiquiditySeedValidation.ExecutionInputs memory baseline =
            _raiseInputs(bootstrapUnits * 1e18, genesisSupply, acquiredPerLeg);
        LiquiditySeedValidation.ExecutionInputs memory scaled =
            _raiseInputs(bootstrapUnits * scale * 1e18, genesisSupply, acquiredPerLeg);
        LiquiditySeedValidation.ExecutionResult memory baseResult = LiquiditySeedValidation.deriveExecution(baseline);
        LiquiditySeedValidation.ExecutionResult memory scaledResult = LiquiditySeedValidation.deriveExecution(scaled);

        assertEq(baseResult.conservativeNavX128, _expectedNavX128(baseline));
        assertEq(scaledResult.conservativeNavX128, _expectedNavX128(scaled));
        assertGt(scaledResult.conservativeNavX128, baseResult.conservativeNavX128);
        assertLt(scaledResult.sqrtPriceX96, baseResult.sqrtPriceX96);

        uint256 idealScaledNav = baseResult.conservativeNavX128 * scale;
        uint256 integerRoundingToleranceX128 = scale * 1e15;
        assertApproxEqAbs(scaledResult.conservativeNavX128, idealScaledNav, integerRoundingToleranceX128);
        _assertExecutionBounds(baseResult, baseline);
        _assertExecutionBounds(scaledResult, scaled);
    }

    function testFuzz_executionCapsDonationsAndPreservesPriceOrientationAndLiquidityBounds(
        uint256 bootstrapSeed,
        uint256 acquiredSeed,
        uint256 supplySeed,
        uint256 seedSharesSeed,
        uint256 nativeBudgetSeed,
        uint256 donationSeed
    ) public pure {
        LiquiditySeedValidation.ExecutionInputs memory baseline = _boundedInputs(
            bootstrapSeed, acquiredSeed, supplySeed, seedSharesSeed, nativeBudgetSeed
        );
        uint256 donation = bound(donationSeed, 1, 1_000_000e18);
        LiquiditySeedValidation.ExecutionResult memory baseResult = LiquiditySeedValidation.deriveExecution(baseline);
        _assertExecutionBounds(baseResult, baseline);
        _assertPriceOrientation(baseResult);

        LiquiditySeedValidation.ExecutionInputs memory donated = baseline;
        for (uint256 i; i < 5; ++i) {
            donated.liveVaultBalances[i] += donation;
        }
        LiquiditySeedValidation.ExecutionResult memory donatedResult = LiquiditySeedValidation.deriveExecution(donated);
        assertEq(donatedResult.conservativeNavX128, baseResult.conservativeNavX128);
        assertEq(donatedResult.sqrtPriceX96, baseResult.sqrtPriceX96);
        _assertExecutionBounds(donatedResult, donated);
    }

    function testFuzz_negativeRebaseAndDeferredUnitsAreMonotonic(
        uint256 bootstrapSeed,
        uint256 acquiredSeed,
        uint256 supplySeed,
        uint256 seedSharesSeed,
        uint256 nativeBudgetSeed,
        uint16 rebaseBpsSeed,
        uint256 deferredSeed
    ) public pure {
        LiquiditySeedValidation.ExecutionInputs memory baseline = _boundedInputs(
            bootstrapSeed, acquiredSeed, supplySeed, seedSharesSeed, nativeBudgetSeed
        );
        LiquiditySeedValidation.ExecutionResult memory baseResult = LiquiditySeedValidation.deriveExecution(baseline);
        uint256 rebaseBps = bound(uint256(rebaseBpsSeed), 1_000, 9_999);

        LiquiditySeedValidation.ExecutionInputs memory rebased = baseline;
        for (uint256 i; i < 5; ++i) {
            rebased.liveVaultBalances[i] = Math.mulDiv(baseline.liveVaultBalances[i], rebaseBps, BPS);
        }
        LiquiditySeedValidation.ExecutionResult memory rebasedResult = LiquiditySeedValidation.deriveExecution(rebased);
        assertLe(rebasedResult.conservativeNavX128, baseResult.conservativeNavX128);
        assertGe(rebasedResult.sqrtPriceX96, baseResult.sqrtPriceX96);
        _assertExecutionBounds(rebasedResult, rebased);

        uint256 deferred = bound(deferredSeed, 1, baseline.metfSupply);
        LiquiditySeedValidation.ExecutionInputs memory withDeferred = baseline;
        for (uint256 i; i < 5; ++i) {
            withDeferred.deferredUnits[i] = deferred;
        }
        LiquiditySeedValidation.ExecutionResult memory deferredResult =
            LiquiditySeedValidation.deriveExecution(withDeferred);
        assertLe(deferredResult.conservativeNavX128, baseResult.conservativeNavX128);
        assertGe(deferredResult.sqrtPriceX96, baseResult.sqrtPriceX96);
        _assertExecutionBounds(deferredResult, withDeferred);
    }

    function testFuzz_lopsidedExcessDepositsUseBindingLegSharesAndExactPerLegValuation(
        uint16 bootstrapUnitsSeed,
        uint16 bindingUnitsSeed,
        uint32 supplyUnitsSeed,
        uint16 excessStepSeed
    ) public pure {
        uint256 bootstrapAmount = bound(uint256(bootstrapUnitsSeed), 100, 10_000) * 1e18;
        uint256 bindingAcquired = bound(uint256(bindingUnitsSeed), 100, 10_000) * 1e18;
        uint256 genesisSupply = bound(uint256(supplyUnitsSeed), 100_000, 10_000_000) * 1e18;
        uint256 excessStepBps = bound(uint256(excessStepSeed), 1, 10_000);
        uint256 seedShares = Math.mulDiv(bindingAcquired, genesisSupply + 1, bootstrapAmount + 1);

        LiquiditySeedValidation.ExecutionInputs memory inputs;
        inputs.seedLegEth = 1 ether;
        inputs.lpNativeBudget = 10 ether;
        inputs.seedShares = seedShares;
        inputs.metfSupply = genesisSupply + seedShares;
        for (uint256 i; i < 5; ++i) {
            uint256 acquired = Math.mulDiv(bindingAcquired, BPS + i * excessStepBps, BPS);
            inputs.acquired[i] = acquired;
            inputs.deposited[i] = acquired;
            inputs.liveVaultBalances[i] = bootstrapAmount + acquired;
            inputs.bootstrapReceived[i] = bootstrapAmount;

            uint256 candidate = Math.mulDiv(acquired, genesisSupply + 1, bootstrapAmount + 1);
            uint256 proportionalAmount =
                Math.mulDiv(seedShares, bootstrapAmount + 1, genesisSupply + 1, Math.Rounding.Ceil);
            assertGe(candidate, seedShares);
            assertLe(proportionalAmount, acquired);
            if (i == 0) assertEq(candidate, seedShares);
            else assertGt(acquired, proportionalAmount);
            assertEq(
                Math.min(inputs.liveVaultBalances[i], inputs.bootstrapReceived[i] + inputs.deposited[i]),
                bootstrapAmount + acquired
            );
        }

        LiquiditySeedValidation.ExecutionResult memory result = LiquiditySeedValidation.deriveExecution(inputs);
        assertEq(result.conservativeNavX128, _expectedNavX128(inputs));
        _assertExecutionBounds(result, inputs);

        LiquiditySeedValidation.ExecutionInputs memory donated = inputs;
        for (uint256 i; i < 5; ++i) {
            donated.liveVaultBalances[i] += 1_000_000e18;
        }
        LiquiditySeedValidation.ExecutionResult memory donatedResult = LiquiditySeedValidation.deriveExecution(donated);
        assertEq(donatedResult.conservativeNavX128, result.conservativeNavX128);
        assertEq(donatedResult.sqrtPriceX96, result.sqrtPriceX96);
    }

    function testFuzz_zeroRequiredExecutionFieldIsRejected(uint8 fieldSeed) public {
        LiquiditySeedValidation.ExecutionInputs memory inputs =
            _inputs(1_000e18, 1_000e18, 1_000e18, 1_000_000e18, 1_000_000e18, 10 ether);
        uint8 field = uint8(bound(uint256(fieldSeed), 0, 5));
        if (field == 0) inputs.seedLegEth = 0;
        else if (field == 1) inputs.lpNativeBudget = 0;
        else if (field == 2) inputs.seedShares = 0;
        else if (field == 3) inputs.metfSupply = 0;
        else if (field == 4) inputs.acquired[0] = 0;
        else inputs.bootstrapReceived[0] = 0;

        vm.expectRevert(LiquiditySeedValidation.InvalidSeedConfig.selector);
        LiquiditySeedValidation.deriveExecution(inputs);
    }

    function _inputs(
        uint256 bootstrapAmount,
        uint256 acquiredAmount,
        uint256 depositedAmount,
        uint256 metfSupply,
        uint256 seedShares,
        uint256 nativeBudget
    ) internal pure returns (LiquiditySeedValidation.ExecutionInputs memory inputs) {
        inputs.seedLegEth = 1 ether;
        inputs.lpNativeBudget = nativeBudget;
        inputs.seedShares = seedShares;
        inputs.metfSupply = metfSupply;
        for (uint256 i; i < 5; ++i) {
            inputs.acquired[i] = acquiredAmount;
            inputs.deposited[i] = depositedAmount;
            inputs.liveVaultBalances[i] = bootstrapAmount + depositedAmount;
            inputs.bootstrapReceived[i] = bootstrapAmount;
        }
    }

    function _boundedInputs(
        uint256 bootstrapSeed,
        uint256 acquiredSeed,
        uint256 supplySeed,
        uint256 seedSharesSeed,
        uint256 nativeBudgetSeed
    ) internal pure returns (LiquiditySeedValidation.ExecutionInputs memory) {
        return _inputs(
            bound(bootstrapSeed, 100e18, 100_000e18),
            bound(acquiredSeed, 100e18, 10_000e18),
            bound(acquiredSeed, 100e18, 10_000e18),
            bound(supplySeed, 100_000e18, 10_000_000e18),
            bound(seedSharesSeed, 10_000e18, 10_000_000e18),
            bound(nativeBudgetSeed, 0.001 ether, 100 ether)
        );
    }

    function _raiseInputs(uint256 bootstrapAmount, uint256 genesisSupply, uint256 acquiredPerLeg)
        internal
        pure
        returns (LiquiditySeedValidation.ExecutionInputs memory inputs)
    {
        uint256 shares = Math.mulDiv(acquiredPerLeg, genesisSupply + 1, bootstrapAmount + 1);
        inputs = _inputs(bootstrapAmount, acquiredPerLeg, acquiredPerLeg, genesisSupply + shares, shares, 10 ether);
    }

    function _expectedNavX128(LiquiditySeedValidation.ExecutionInputs memory inputs)
        internal
        pure
        returns (uint256 expected)
    {
        for (uint256 i; i < 5; ++i) {
            uint256 recognized =
                Math.min(inputs.liveVaultBalances[i], inputs.bootstrapReceived[i] + inputs.deposited[i]);
            uint256 freshValue = Math.mulDiv(recognized, inputs.seedLegEth, inputs.acquired[i]);
            uint256 conservativeValue = Math.mulDiv(freshValue, MIN_OUTPUT_BPS, BPS);
            expected += Math.mulDiv(conservativeValue, Q128, inputs.metfSupply + inputs.deferredUnits[i]);
        }
    }

    function _assertExecutionBounds(
        LiquiditySeedValidation.ExecutionResult memory result,
        LiquiditySeedValidation.ExecutionInputs memory inputs
    ) internal pure {
        assertGt(result.conservativeNavX128, 0);
        assertGt(result.sqrtPriceX96, TickMath.getSqrtPriceAtTick(-887_220));
        assertLt(result.sqrtPriceX96, TickMath.getSqrtPriceAtTick(887_220));
        assertGt(result.initialTick, -887_220);
        assertLt(result.initialTick, 887_220);
        assertGt(result.liquidity, 0);
        assertLe(result.liquidity, Pool.tickSpacingToMaxLiquidityPerTick(60));
        assertGt(result.lpNative, 0);
        assertGt(result.lpMetf, 0);
        assertLe(result.lpNative, inputs.lpNativeBudget);
        assertLe(result.lpMetf, inputs.seedShares);
    }

    function _assertPriceOrientation(LiquiditySeedValidation.ExecutionResult memory result) internal pure {
        uint256 priceX192 = Math.mulDiv(Q128, Q192, result.conservativeNavX128);
        uint256 sqrtPrice = result.sqrtPriceX96;
        assertLt(sqrtPrice, type(uint128).max);
        uint256 squared = sqrtPrice * sqrtPrice;
        assertGe(squared, priceX192);
        assertLt((sqrtPrice - 1) * (sqrtPrice - 1), priceX192);

        uint256 impliedNavX128 = Math.mulDiv(Q128, Q192, squared);
        assertLe(impliedNavX128, result.conservativeNavX128);
    }
}
