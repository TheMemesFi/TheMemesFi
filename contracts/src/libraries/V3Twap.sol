// SPDX-License-Identifier: MIT
pragma solidity 0.8.26;

import {Math} from "@openzeppelin/contracts/utils/math/Math.sol";
import {TickMath} from "@uniswap/v4-core/src/libraries/TickMath.sol";
import {IV3TwapSource} from "../interfaces/ITwapSource.sol";

/// @notice Uniswap-v3 observe adapter for one exact, block-pinned thirty-minute window.
library V3Twap {
    uint32 internal constant WINDOW = 30 minutes;
    int24 internal constant MIN_TICK = -887_272;
    int24 internal constant MAX_TICK = 887_272;

    error SourceCallFailed();
    error MalformedSourceReturn();
    error InvalidTokenPair();
    error WindowOverflow();
    error InvalidMeanTick();
    error ZeroRate();

    function rate(address pool, address tokenIn, address tokenOut, uint32 endSecondsAgo)
        internal
        view
        returns (uint256 rateX18, int24 arithmeticMeanTick)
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

        if (endSecondsAgo > type(uint32).max - WINDOW) revert WindowOverflow();
        uint32[] memory secondsAgos = new uint32[](2);
        secondsAgos[0] = endSecondsAgo + WINDOW;
        secondsAgos[1] = endSecondsAgo;

        (int56 older, int56 newer) = _observe(pool, secondsAgos);
        int56 tickDelta;
        unchecked {
            tickDelta = newer - older;
        }
        int56 divisor = int56(uint56(WINDOW));
        int56 mean = tickDelta / divisor;
        if (tickDelta < 0 && tickDelta % divisor != 0) --mean;
        if (mean < MIN_TICK || mean > MAX_TICK) revert InvalidMeanTick();
        arithmeticMeanTick = int24(mean);

        uint160 sqrtPriceX96 = TickMath.getSqrtPriceAtTick(arithmeticMeanTick);
        if (sqrtPriceX96 <= type(uint128).max) {
            uint256 ratioX192 = uint256(sqrtPriceX96) * sqrtPriceX96;
            rateX18 = zeroForOne
                ? Math.mulDiv(ratioX192, 1e18, uint256(1) << 192)
                : Math.mulDiv(uint256(1) << 192, 1e18, ratioX192);
        } else {
            uint256 ratioX128 = Math.mulDiv(sqrtPriceX96, sqrtPriceX96, uint256(1) << 64);
            rateX18 = zeroForOne
                ? Math.mulDiv(ratioX128, 1e18, uint256(1) << 128)
                : Math.mulDiv(uint256(1) << 128, 1e18, ratioX128);
        }
        if (rateX18 == 0) revert ZeroRate();
    }

    function _tokens(address pool) private view returns (address token0, address token1) {
        token0 = _readAddress(pool, IV3TwapSource.token0.selector);
        token1 = _readAddress(pool, IV3TwapSource.token1.selector);
        if (token0 == address(0) || token1 == address(0) || token0 == token1) {
            revert InvalidTokenPair();
        }
    }

    function _observe(address source, uint32[] memory secondsAgos) private view returns (int56 older, int56 newer) {
        bytes memory returndata = _staticcallExact(source, abi.encodeCall(IV3TwapSource.observe, (secondsAgos)), 256);

        // Canonical ABI for two arrays of exactly two elements is 8 words. Requiring the
        // canonical offsets also rejects aliased, truncated and trailing-data responses.
        if (returndata.length != 256) revert MalformedSourceReturn();
        uint256 ticksOffset;
        uint256 liquidityOffset;
        uint256 ticksLength;
        uint256 liquidityLength;
        int256 olderWord;
        int256 newerWord;
        uint256 liquidity0;
        uint256 liquidity1;
        assembly ("memory-safe") {
            ticksOffset := mload(add(returndata, 0x20))
            liquidityOffset := mload(add(returndata, 0x40))
            ticksLength := mload(add(returndata, 0x60))
            olderWord := mload(add(returndata, 0x80))
            newerWord := mload(add(returndata, 0xa0))
            liquidityLength := mload(add(returndata, 0xc0))
            liquidity0 := mload(add(returndata, 0xe0))
            liquidity1 := mload(add(returndata, 0x100))
        }
        if (
            ticksOffset != 64 || liquidityOffset != 160 || ticksLength != 2 || liquidityLength != 2
                || olderWord != int256(int56(olderWord)) || newerWord != int256(int56(newerWord))
                || liquidity0 > type(uint160).max || liquidity1 > type(uint160).max
        ) revert MalformedSourceReturn();
        older = int56(olderWord);
        newer = int56(newerWord);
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
