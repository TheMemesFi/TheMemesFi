// SPDX-License-Identifier: MIT
pragma solidity 0.8.26;

import {Math} from "@openzeppelin/contracts/utils/math/Math.sol";
import {SafeCast} from "@openzeppelin/contracts/utils/math/SafeCast.sol";
import {BaseHook} from "uniswap-hooks/src/base/BaseHook.sol";
import {Hooks} from "@uniswap/v4-core/src/libraries/Hooks.sol";
import {IPoolManager} from "@uniswap/v4-core/src/interfaces/IPoolManager.sol";
import {IHooks} from "@uniswap/v4-core/src/interfaces/IHooks.sol";
import {PoolKey} from "@uniswap/v4-core/src/types/PoolKey.sol";
import {PoolId} from "@uniswap/v4-core/src/types/PoolId.sol";
import {Currency, CurrencyLibrary} from "@uniswap/v4-core/src/types/Currency.sol";
import {BalanceDelta} from "@uniswap/v4-core/src/types/BalanceDelta.sol";
import {
    BeforeSwapDelta,
    BeforeSwapDeltaLibrary,
    toBeforeSwapDelta
} from "@uniswap/v4-core/src/types/BeforeSwapDelta.sol";
import {SwapParams} from "@uniswap/v4-core/src/types/PoolOperation.sol";

import {FeeCollector} from "./FeeCollector.sol";

/// @title FeeHook
/// @notice Permanent project-fee hook for the one canonical native-ETH/mETF Uniswap-v4 pool.
/// @dev The static 0.30% LP fee remains a PoolKey property. This hook only charges the
///      reduce-only project fee on the native side and sends it directly from PoolManager
///      to FeeCollector; the hook never receives ETH or mETF.
contract FeeHook is BaseHook {
    using SafeCast for int256;

    uint24 public constant LP_FEE = 3_000;
    int24 public constant TICK_SPACING = 60;
    uint16 public constant MAX_PROJECT_FEE_BPS = 100;
    uint16 private constant BPS_DENOMINATOR = 10_000;

    Currency public immutable metfCurrency;
    FeeCollector public immutable feeCollector;
    address public immutable initializer;
    PoolId public immutable canonicalPoolId;

    address public guardian;
    uint16 public projectFeeBps;

    event ProjectFeeCharged(
        PoolId indexed poolId, address indexed sender, bool indexed nativeIsInput, uint256 grossNative, uint256 fee
    );
    event ProjectFeeReduced(uint16 previousBps, uint16 newBps);
    event GuardianRenounced(address indexed formerGuardian);

    error ZeroAddress();
    error InvalidPoolManager();
    error InvalidMetfCurrency();
    error NonCanonicalPool();
    error OnlyInitializer();
    error ExactOutputUnsupported();
    error PartialFillUnsupported();
    error OnlyGuardian();
    error FeeNotReduced();

    constructor(
        IPoolManager manager_,
        Currency metfCurrency_,
        FeeCollector feeCollector_,
        address initializer_,
        address guardian_
    ) BaseHook(manager_) {
        if (address(manager_) == address(0) || address(manager_).code.length == 0) {
            revert InvalidPoolManager();
        }
        address metf = Currency.unwrap(metfCurrency_);
        if (metf == address(0) || metf.code.length == 0) revert InvalidMetfCurrency();
        if (address(feeCollector_) == address(0) || address(feeCollector_).code.length == 0) revert ZeroAddress();
        if (initializer_ == address(0) || guardian_ == address(0)) revert ZeroAddress();

        metfCurrency = metfCurrency_;
        feeCollector = feeCollector_;
        initializer = initializer_;
        guardian = guardian_;
        projectFeeBps = MAX_PROJECT_FEE_BPS;

        PoolKey memory canonicalKey = PoolKey({
            currency0: CurrencyLibrary.ADDRESS_ZERO,
            currency1: metfCurrency_,
            fee: LP_FEE,
            tickSpacing: TICK_SPACING,
            hooks: IHooks(address(this))
        });
        canonicalPoolId = canonicalKey.toId();
    }

    function getHookPermissions() public pure override returns (Hooks.Permissions memory permissions) {
        permissions = Hooks.Permissions({
            beforeInitialize: true,
            afterInitialize: false,
            beforeAddLiquidity: false,
            afterAddLiquidity: false,
            beforeRemoveLiquidity: false,
            afterRemoveLiquidity: false,
            beforeSwap: true,
            afterSwap: true,
            beforeDonate: false,
            afterDonate: false,
            beforeSwapReturnDelta: true,
            afterSwapReturnDelta: true,
            afterAddLiquidityReturnDelta: false,
            afterRemoveLiquidityReturnDelta: false
        });
    }

    /// @notice Irreversibly lowers the native-side project fee. Zero is terminal.
    function reduceProjectFee(uint16 newBps) external {
        if (msg.sender != guardian || guardian == address(0)) revert OnlyGuardian();
        uint16 previousBps = projectFeeBps;
        if (newBps >= previousBps) revert FeeNotReduced();

        projectFeeBps = newBps;
        emit ProjectFeeReduced(previousBps, newBps);
    }

    /// @notice Permanently removes the sole fee-reduction authority.
    function renounceGuardian() external {
        address formerGuardian = guardian;
        if (msg.sender != formerGuardian || formerGuardian == address(0)) revert OnlyGuardian();
        guardian = address(0);
        emit GuardianRenounced(formerGuardian);
    }

    function _beforeInitialize(address sender, PoolKey calldata key, uint160) internal view override returns (bytes4) {
        _requireCanonicalKey(key);
        if (sender != initializer) revert OnlyInitializer();
        return this.beforeInitialize.selector;
    }

    function _beforeSwap(address sender, PoolKey calldata key, SwapParams calldata params, bytes calldata)
        internal
        override
        returns (bytes4, BeforeSwapDelta, uint24)
    {
        _requireCanonicalKey(key);
        if (params.amountSpecified >= 0) revert ExactOutputUnsupported();

        // Native ETH is currency0. For native -> mETF exact-input swaps the fee must be
        // removed from the specified input before the AMM swap, then returned as a hook
        // specified delta so the caller still pays exactly the original gross input.
        if (params.zeroForOne) {
            uint256 grossNative = _absoluteInput(params.amountSpecified);
            uint256 fee = _projectFee(grossNative);
            if (fee != 0) _collectNativeFee(sender, true, grossNative, fee);
            return (this.beforeSwap.selector, toBeforeSwapDelta(int256(fee).toInt128(), 0), 0);
        }

        return (this.beforeSwap.selector, BeforeSwapDeltaLibrary.ZERO_DELTA, 0);
    }

    function _afterSwap(
        address sender,
        PoolKey calldata key,
        SwapParams calldata params,
        BalanceDelta delta,
        bytes calldata
    ) internal override returns (bytes4, int128) {
        _requireCanonicalKey(key);
        if (params.amountSpecified >= 0) revert ExactOutputUnsupported();

        if (params.zeroForOne) {
            // Charging specified input in beforeSwap is exact only if v4 consumed the full
            // net amount. A price-limit partial fill therefore reverts instead of overcharging.
            uint256 grossNativeInput = _absoluteInput(params.amountSpecified);
            uint256 expectedPoolInput = grossNativeInput - _projectFee(grossNativeInput);
            int128 nativeDelta = delta.amount0();
            if (nativeDelta >= 0 || uint256(-int256(nativeDelta)) != expectedPoolInput) {
                revert PartialFillUnsupported();
            }
            return (this.afterSwap.selector, 0);
        }

        // mETF -> native exact-input: the gross native output is known only after the swap.
        // Taking that fee and returning it as the unspecified delta reduces user output by
        // the same amount while balancing the Hook's PoolManager delta exactly.
        int128 nativeOutputDelta = delta.amount0();
        if (nativeOutputDelta <= 0) return (this.afterSwap.selector, 0);

        uint256 grossNative = uint256(uint128(nativeOutputDelta));
        uint256 fee = _projectFee(grossNative);
        if (fee != 0) _collectNativeFee(sender, false, grossNative, fee);
        return (this.afterSwap.selector, int256(fee).toInt128());
    }

    function _collectNativeFee(address sender, bool nativeIsInput, uint256 grossNative, uint256 fee) internal {
        poolManager.take(CurrencyLibrary.ADDRESS_ZERO, address(feeCollector), fee);
        feeCollector.recordProjectFee(fee);
        emit ProjectFeeCharged(canonicalPoolId, sender, nativeIsInput, grossNative, fee);
    }

    function _projectFee(uint256 grossNative) internal view returns (uint256) {
        return Math.mulDiv(grossNative, projectFeeBps, BPS_DENOMINATOR);
    }

    function _requireCanonicalKey(PoolKey calldata key) internal view {
        if (
            !key.currency0.isAddressZero() || Currency.unwrap(key.currency1) != Currency.unwrap(metfCurrency)
                || key.fee != LP_FEE || key.tickSpacing != TICK_SPACING || address(key.hooks) != address(this)
        ) revert NonCanonicalPool();
    }

    function _absoluteInput(int256 amountSpecified) internal pure returns (uint256 amount) {
        unchecked {
            amount = uint256(-amountSpecified);
        }
    }
}
