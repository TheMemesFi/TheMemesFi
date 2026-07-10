// SPDX-License-Identifier: MIT
pragma solidity 0.8.26;

import {TickMath} from "@uniswap/v4-core/src/libraries/TickMath.sol";
import {SqrtPriceMath} from "@uniswap/v4-core/src/libraries/SqrtPriceMath.sol";
import {Pool} from "@uniswap/v4-core/src/libraries/Pool.sol";
import {Math} from "@openzeppelin/contracts/utils/math/Math.sol";
import {IHooks} from "@uniswap/v4-core/src/interfaces/IHooks.sol";
import {PoolKey} from "@uniswap/v4-core/src/types/PoolKey.sol";
import {PoolId, PoolIdLibrary} from "@uniswap/v4-core/src/types/PoolId.sol";
import {Currency, CurrencyLibrary} from "@uniswap/v4-core/src/types/Currency.sol";
import {LiquidityAmounts} from "@uniswap/v4-periphery/src/libraries/LiquidityAmounts.sol";

interface ISeedValidationPositionManager {
    function poolManager() external view returns (address);
    function permit2() external view returns (address);
}

interface ISeedValidationVault {
    function configured() external view returns (bool);
    function metf() external view returns (address);
    function genesisEscrow() external view returns (address);
    function liquidityLock() external view returns (address);
    function positionManager() external view returns (address);
    function liquiditySeedEscrow() external view returns (address);
}

interface ISeedValidationMETF {
    function vault() external view returns (address);
}

interface ISeedValidationZap {
    function vault() external view returns (address);
    function metf() external view returns (address);
    function genesisEscrow() external view returns (address);
    function liquiditySeedEscrow() external view returns (address);
    function computeRouteHash() external view returns (bytes32);
    function routeHash() external view returns (bytes32);
    function routesFinalized() external view returns (bool);
}

interface ISeedValidationHook {
    function initializer() external view returns (address);
    function poolManager() external view returns (address);
    function metfCurrency() external view returns (address);
    function canonicalPoolId() external view returns (bytes32);
    function LP_FEE() external view returns (uint24);
    function TICK_SPACING() external view returns (int24);
}

interface ISeedValidationGenesis {
    function state() external view returns (uint8);
    function founder() external view returns (address);
    function vault() external view returns (address);
    function metf() external view returns (address);
    function zap() external view returns (address);
    function liquiditySeedEscrow() external view returns (address);
    function liquidityLock() external view returns (address);
    function positionManager() external view returns (address);
    function expectedSeedConfigHash() external view returns (bytes32);
    function requiredFounderNotional() external view returns (uint256);
}

interface ISeedValidationLock {
    function positionManager() external view returns (address);
    function seedEscrow() external view returns (address);
}

/// @notice Stateless, source-linked seed mathematics kept outside the escrow's EIP-170 runtime.
/// @dev This library owns no storage or authority. Every returned amount is derived from signed inputs.
library LiquiditySeedValidation {
    using PoolIdLibrary for PoolKey;

    uint24 internal constant LP_FEE = 3_000;
    int24 internal constant TICK_SPACING = 60;
    int24 internal constant TICK_LOWER = -887_220;
    int24 internal constant TICK_UPPER = 887_220;
    uint16 internal constant BPS_DENOMINATOR = 10_000;
    uint16 internal constant MIN_SEED_OUTPUT_BPS = 9_700;
    uint16 internal constant CONSERVATIVE_VALUE_BPS = 9_700;
    uint256 private constant Q128 = 1 << 128;
    uint256 private constant Q192 = 1 << 192;

    error InvalidSeedConfig();
    error InvalidSystem();
    error CodehashChanged();

    struct GraphConfig {
        address seed;
        address founder;
        address genesis;
        address vault;
        address metf;
        address zap;
        address hook;
        address positionManager;
        address poolManager;
        address permit2;
        address lock;
        bytes32 genesisCodehash;
        bytes32 vaultCodehash;
        bytes32 metfCodehash;
        bytes32 zapCodehash;
        bytes32 hookCodehash;
        bytes32 positionManagerCodehash;
        bytes32 poolManagerCodehash;
        bytes32 permit2Codehash;
        bytes32 lockCodehash;
        bytes32 routesHash;
        bytes32 seedConfigHash;
        uint256 requiredFounderNotional;
    }

    struct ExecutionInputs {
        uint256 seedLegEth;
        uint256 lpNativeBudget;
        uint256 seedShares;
        uint256 metfSupply;
        uint256[5] acquired;
        uint256[5] deposited;
        uint256[5] liveVaultBalances;
        uint256[5] bootstrapReceived;
        uint256[5] deferredUnits;
    }

    struct ExecutionResult {
        uint256 conservativeNavX128;
        uint160 sqrtPriceX96;
        int24 initialTick;
        uint128 liquidity;
        uint256 lpNative;
        uint256 lpMetf;
    }

    function validateCommitGraph(GraphConfig calldata graph) external view {
        _validateNodes(graph);
        if (
            ISeedValidationGenesis(graph.genesis).state() != 0
                || ISeedValidationGenesis(graph.genesis).founder() != graph.founder
                || ISeedValidationMETF(graph.metf).vault() != graph.vault
                || ISeedValidationZap(graph.zap).vault() != graph.vault
                || ISeedValidationZap(graph.zap).metf() != graph.metf
                || ISeedValidationZap(graph.zap).genesisEscrow() != graph.genesis
                || ISeedValidationZap(graph.zap).liquiditySeedEscrow() != graph.seed
                || ISeedValidationZap(graph.zap).computeRouteHash() != graph.routesHash
        ) revert InvalidSystem();
        _validateHook(graph);
    }

    function validateConfiguredGraph(GraphConfig calldata graph, bool runtimeReady) external view {
        _validateNodes(graph);
        _validateBaseGraph(graph);

        ISeedValidationGenesis genesis = ISeedValidationGenesis(graph.genesis);
        if (
            genesis.liquiditySeedEscrow() != graph.seed || genesis.liquidityLock() != graph.lock
                || genesis.positionManager() != graph.positionManager || genesis.vault() != graph.vault
                || genesis.metf() != graph.metf || genesis.zap() != graph.zap || genesis.founder() != graph.founder
                || genesis.expectedSeedConfigHash() != graph.seedConfigHash
                || genesis.requiredFounderNotional() != graph.requiredFounderNotional
        ) revert InvalidSystem();

        if (!runtimeReady) {
            if (genesis.state() != 0) revert InvalidSystem();
            return;
        }
        if (
            !ISeedValidationVault(graph.vault).configured() || ISeedValidationVault(graph.vault).metf() != graph.metf
                || ISeedValidationVault(graph.vault).genesisEscrow() != graph.genesis
                || ISeedValidationVault(graph.vault).liquidityLock() != graph.lock
                || ISeedValidationVault(graph.vault).positionManager() != graph.positionManager
                || ISeedValidationVault(graph.vault).liquiditySeedEscrow() != graph.seed
                || !ISeedValidationZap(graph.zap).routesFinalized()
                || ISeedValidationZap(graph.zap).routeHash() != graph.routesHash
        ) revert InvalidSystem();
    }

    function validatePolicy(uint256 basketEth, uint256 lpNativeBudget) external pure returns (uint256 founderNotional) {
        uint256 maxSigned = uint256(uint128(type(int128).max));
        if (basketEth == 0 || basketEth % 5 != 0 || lpNativeBudget == 0 || lpNativeBudget > maxSigned) {
            revert InvalidSeedConfig();
        }
        founderNotional = basketEth + lpNativeBudget;
    }

    function minimumSeedOutput(uint256 bootstrapAmount, uint256 seedLegEth, uint256 genesisLegEth)
        external
        pure
        returns (uint256 minimum)
    {
        if (bootstrapAmount == 0 || seedLegEth == 0 || genesisLegEth == 0) revert InvalidSeedConfig();
        uint256 expectedAtGenesisRate = Math.mulDiv(bootstrapAmount, seedLegEth, genesisLegEth, Math.Rounding.Ceil);
        minimum = Math.mulDiv(expectedAtGenesisRate, MIN_SEED_OUTPUT_BPS, BPS_DENOMINATOR, Math.Rounding.Ceil);
        if (minimum == 0) revert InvalidSeedConfig();
    }

    function deriveExecution(ExecutionInputs calldata inputs) external pure returns (ExecutionResult memory result) {
        if (inputs.seedLegEth == 0 || inputs.lpNativeBudget == 0 || inputs.seedShares == 0 || inputs.metfSupply == 0) {
            revert InvalidSeedConfig();
        }
        for (uint256 i; i < 5; ++i) {
            if (inputs.acquired[i] == 0 || inputs.deposited[i] == 0 || inputs.bootstrapReceived[i] == 0) {
                revert InvalidSeedConfig();
            }
            uint256 recognizedCap = inputs.bootstrapReceived[i] + inputs.deposited[i];
            uint256 recognized = Math.min(inputs.liveVaultBalances[i], recognizedCap);
            uint256 effectiveSupply = inputs.metfSupply + inputs.deferredUnits[i];
            uint256 freshExecutionValue = Math.mulDiv(recognized, inputs.seedLegEth, inputs.acquired[i]);
            uint256 conservativeValue = Math.mulDiv(freshExecutionValue, CONSERVATIVE_VALUE_BPS, BPS_DENOMINATOR);
            result.conservativeNavX128 += Math.mulDiv(conservativeValue, Q128, effectiveSupply);
        }
        if (result.conservativeNavX128 == 0) revert InvalidSeedConfig();

        uint256 priceX192 = Math.mulDiv(Q128, Q192, result.conservativeNavX128);
        uint256 sqrtPrice = Math.sqrt(priceX192, Math.Rounding.Ceil);
        if (sqrtPrice > type(uint160).max) revert InvalidSeedConfig();
        result.sqrtPriceX96 = uint160(sqrtPrice);
        uint160 lower = TickMath.getSqrtPriceAtTick(TICK_LOWER);
        uint160 upper = TickMath.getSqrtPriceAtTick(TICK_UPPER);
        if (result.sqrtPriceX96 <= lower || result.sqrtPriceX96 >= upper) revert InvalidSeedConfig();
        result.initialTick = TickMath.getTickAtSqrtPrice(result.sqrtPriceX96);

        uint128 maxLiquidity = Pool.tickSpacingToMaxLiquidityPerTick(TICK_SPACING);
        uint256 maxNative = SqrtPriceMath.getAmount0Delta(result.sqrtPriceX96, upper, maxLiquidity, true);
        uint256 maxMetf = SqrtPriceMath.getAmount1Delta(lower, result.sqrtPriceX96, maxLiquidity, true);
        uint128 nativeLiquidity = inputs.lpNativeBudget >= maxNative
            ? maxLiquidity
            : LiquidityAmounts.getLiquidityForAmount0(result.sqrtPriceX96, upper, inputs.lpNativeBudget);
        uint128 metfLiquidity = inputs.seedShares >= maxMetf
            ? maxLiquidity
            : LiquidityAmounts.getLiquidityForAmount1(lower, result.sqrtPriceX96, inputs.seedShares);
        result.liquidity = nativeLiquidity < metfLiquidity ? nativeLiquidity : metfLiquidity;
        if (result.liquidity == 0) revert InvalidSeedConfig();

        result.lpNative = SqrtPriceMath.getAmount0Delta(result.sqrtPriceX96, upper, result.liquidity, true);
        result.lpMetf = SqrtPriceMath.getAmount1Delta(lower, result.sqrtPriceX96, result.liquidity, true);
        uint256 maxSigned = uint256(uint128(type(int128).max));
        if (
            result.lpNative == 0 || result.lpMetf == 0 || result.lpNative > inputs.lpNativeBudget
                || result.lpMetf > inputs.seedShares || result.lpNative > maxSigned || result.lpMetf > maxSigned
        ) revert InvalidSeedConfig();
    }

    function _validateNodes(GraphConfig calldata graph) private view {
        if (graph.routesHash == bytes32(0)) revert InvalidSystem();
        _requireCodehash(graph.positionManager, graph.positionManagerCodehash);
        _requireCodehash(graph.poolManager, graph.poolManagerCodehash);
        _requireCodehash(graph.permit2, graph.permit2Codehash);
        _requireCodehash(graph.lock, graph.lockCodehash);
        if (
            graph.seed == graph.positionManager || graph.seed == graph.poolManager || graph.seed == graph.permit2
                || graph.seed == graph.lock || graph.positionManager == graph.poolManager
                || graph.positionManager == graph.permit2 || graph.positionManager == graph.lock
                || graph.poolManager == graph.permit2 || graph.poolManager == graph.lock || graph.permit2 == graph.lock
        ) revert InvalidSystem();
        address[5] memory nodes = [graph.genesis, graph.vault, graph.metf, graph.zap, graph.hook];
        bytes32[5] memory hashes =
            [graph.genesisCodehash, graph.vaultCodehash, graph.metfCodehash, graph.zapCodehash, graph.hookCodehash];
        for (uint256 i; i < 5; ++i) {
            _requireCodehash(nodes[i], hashes[i]);
            if (
                nodes[i] == graph.seed || nodes[i] == graph.lock || nodes[i] == graph.positionManager
                    || nodes[i] == graph.poolManager || nodes[i] == graph.permit2
            ) revert InvalidSystem();
            for (uint256 j; j < i; ++j) {
                if (nodes[i] == nodes[j]) revert InvalidSystem();
            }
        }
    }

    function _validateBaseGraph(GraphConfig calldata graph) private view {
        if (
            ISeedValidationMETF(graph.metf).vault() != graph.vault
                || ISeedValidationZap(graph.zap).vault() != graph.vault
                || ISeedValidationZap(graph.zap).metf() != graph.metf
                || ISeedValidationZap(graph.zap).genesisEscrow() != graph.genesis
                || ISeedValidationZap(graph.zap).liquiditySeedEscrow() != graph.seed
                || ISeedValidationZap(graph.zap).computeRouteHash() != graph.routesHash
                || ISeedValidationLock(graph.lock).positionManager() != graph.positionManager
                || ISeedValidationLock(graph.lock).seedEscrow() != graph.seed
                || ISeedValidationPositionManager(graph.positionManager).poolManager() != graph.poolManager
                || ISeedValidationPositionManager(graph.positionManager).permit2() != graph.permit2
        ) revert InvalidSystem();
        _validateHook(graph);
    }

    function _validateHook(GraphConfig calldata graph) private view {
        PoolKey memory key = PoolKey({
            currency0: CurrencyLibrary.ADDRESS_ZERO,
            currency1: Currency.wrap(graph.metf),
            fee: LP_FEE,
            tickSpacing: TICK_SPACING,
            hooks: IHooks(graph.hook)
        });
        if (
            ISeedValidationHook(graph.hook).initializer() != graph.seed
                || ISeedValidationHook(graph.hook).poolManager() != graph.poolManager
                || ISeedValidationHook(graph.hook).metfCurrency() != graph.metf
                || ISeedValidationHook(graph.hook).LP_FEE() != LP_FEE
                || ISeedValidationHook(graph.hook).TICK_SPACING() != TICK_SPACING
                || ISeedValidationHook(graph.hook).canonicalPoolId() != PoolId.unwrap(key.toId())
        ) revert InvalidSystem();
    }

    function _requireCodehash(address target, bytes32 expected) private view {
        if (
            target == address(0) || expected == bytes32(0) || expected == keccak256("") || target.code.length == 0
                || target.codehash != expected
        ) revert CodehashChanged();
    }
}
