// SPDX-License-Identifier: MIT
pragma solidity 0.8.26;

import {Math} from "@openzeppelin/contracts/utils/math/Math.sol";
import {IV2TwapSource} from "../interfaces/ITwapSource.sol";

/// @notice Uniswap-v2 cumulative-price observations with an explicit, bounded pinned window.
library V2Twap {
    uint32 internal constant MIN_WINDOW = 30 minutes;
    uint32 internal constant MAX_WINDOW = 1 hours;
    uint256 internal constant Q112 = 1 << 112;

    struct Observation {
        uint32 timestamp;
        uint256 price0Cumulative;
        uint256 price1Cumulative;
    }

    error SourceCallFailed();
    error MalformedSourceReturn();
    error InvalidReserves();
    error InvalidWindow();
    error InvalidTokenPair();
    error InvalidCumulativePrice();
    error ZeroRate();

    /// @notice Captures a cumulative observation at the current pinned block timestamp.
    /// @dev Genesis must persist both the pre-window and window-end observations; `rate` never
    ///      reconstructs either boundary from current reserves or current time.
    function checkpoint(address pool) internal view returns (Observation memory observation) {
        uint256 price0Cumulative = _readUint256(pool, IV2TwapSource.price0CumulativeLast.selector);
        uint256 price1Cumulative = _readUint256(pool, IV2TwapSource.price1CumulativeLast.selector);
        (uint112 reserve0, uint112 reserve1, uint32 blockTimestampLast) = _readReserves(pool);
        if (reserve0 == 0 || reserve1 == 0) revert InvalidReserves();

        uint32 blockTimestamp = uint32(block.timestamp);
        uint32 elapsed;
        unchecked {
            elapsed = blockTimestamp - blockTimestampLast;
            if (elapsed != 0) {
                uint256 price0X112 = (uint256(reserve1) << 112) / reserve0;
                uint256 price1X112 = (uint256(reserve0) << 112) / reserve1;
                price0Cumulative += price0X112 * elapsed;
                price1Cumulative += price1X112 * elapsed;
            }
        }

        observation = Observation(blockTimestamp, price0Cumulative, price1Cumulative);
    }

    function rate(address pool, address tokenIn, address tokenOut, Observation memory start, Observation memory end)
        internal
        view
        returns (uint256 rateX18, uint32 elapsed)
    {
        (address token0, address token1) = _tokens(pool);
        bool zeroForOne;
        if (tokenIn == token0 && tokenOut == token1 && token0 != token1) {
            zeroForOne = true;
        } else if (tokenIn == token1 && tokenOut == token0 && token0 != token1) {
            zeroForOne = false;
        } else {
            revert InvalidTokenPair();
        }

        unchecked {
            elapsed = end.timestamp - start.timestamp;
        }
        if (elapsed < MIN_WINDOW || elapsed > MAX_WINDOW) revert InvalidWindow();

        uint256 cumulativeDelta;
        unchecked {
            cumulativeDelta = zeroForOne
                ? end.price0Cumulative - start.price0Cumulative
                : end.price1Cumulative - start.price1Cumulative;
        }
        uint256 averagePriceX112 = cumulativeDelta / elapsed;
        if (averagePriceX112 > type(uint224).max) revert InvalidCumulativePrice();
        rateX18 = Math.mulDiv(averagePriceX112, 1e18, Q112);
        if (rateX18 == 0) revert ZeroRate();
    }

    function _tokens(address pool) private view returns (address token0, address token1) {
        token0 = _readAddress(pool, IV2TwapSource.token0.selector);
        token1 = _readAddress(pool, IV2TwapSource.token1.selector);
        if (token0 == address(0) || token1 == address(0) || token0 == token1) {
            revert InvalidTokenPair();
        }
    }

    function _readAddress(address source, bytes4 selector) private view returns (address value) {
        bytes memory returndata = _staticcallExact(source, abi.encodeWithSelector(selector), 32);
        uint256 word;
        assembly ("memory-safe") {
            word := mload(add(returndata, 0x20))
        }
        if (word > type(uint160).max) revert MalformedSourceReturn();
        value = address(uint160(word));
    }

    function _readUint256(address source, bytes4 selector) private view returns (uint256 value) {
        bytes memory returndata = _staticcallExact(source, abi.encodeWithSelector(selector), 32);
        assembly ("memory-safe") {
            value := mload(add(returndata, 0x20))
        }
    }

    function _readReserves(address source) private view returns (uint112 reserve0, uint112 reserve1, uint32 timestamp) {
        bytes memory returndata =
            _staticcallExact(source, abi.encodeWithSelector(IV2TwapSource.getReserves.selector), 96);
        uint256 reserve0Word;
        uint256 reserve1Word;
        uint256 timestampWord;
        assembly ("memory-safe") {
            reserve0Word := mload(add(returndata, 0x20))
            reserve1Word := mload(add(returndata, 0x40))
            timestampWord := mload(add(returndata, 0x60))
        }
        if (reserve0Word > type(uint112).max || reserve1Word > type(uint112).max || timestampWord > type(uint32).max) {
            revert MalformedSourceReturn();
        }
        reserve0 = uint112(reserve0Word);
        reserve1 = uint112(reserve1Word);
        timestamp = uint32(timestampWord);
    }

    function _staticcallExact(address source, bytes memory callData, uint256 expectedLength)
        private
        view
        returns (bytes memory returndata)
    {
        returndata = new bytes(expectedLength);
        bool success;
        uint256 returnSize;
        assembly ("memory-safe") {
            success := staticcall(
                gas(),
                source,
                add(callData, 0x20),
                mload(callData),
                add(returndata, 0x20),
                expectedLength
            )
            returnSize := returndatasize()
        }
        if (!success) revert SourceCallFailed();
        if (returnSize != expectedLength) revert MalformedSourceReturn();
    }
}
