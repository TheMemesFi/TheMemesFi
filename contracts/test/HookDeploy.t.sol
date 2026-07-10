// SPDX-License-Identifier: MIT
pragma solidity 0.8.26;

import {Test} from "forge-std/Test.sol";
import {Deployers} from "@uniswap/v4-core/test/utils/Deployers.sol";
import {CurrencyLibrary} from "@uniswap/v4-core/src/types/Currency.sol";
import {IHooks} from "@uniswap/v4-core/src/interfaces/IHooks.sol";
import {PoolKey} from "@uniswap/v4-core/src/types/PoolKey.sol";
import {PoolId} from "@uniswap/v4-core/src/types/PoolId.sol";
import {ModifyLiquidityParams} from "@uniswap/v4-core/src/types/PoolOperation.sol";
import {HookMiner} from "@uniswap/v4-periphery/test/shared/HookMiner.sol";

import {FeeCollector} from "../src/FeeCollector.sol";
import {FeeHook} from "../src/FeeHook.sol";

/// @notice Proves the exact CREATE2 deployment path required by Uniswap-v4 hook address permissions.
contract HookDeployTest is Test, Deployers {
    uint160 private constant REQUIRED_FLAGS = 0x20cc;
    uint160 private constant ALL_HOOK_FLAGS = (1 << 14) - 1;

    function test_mineDeployAndUseCanonicalHook() public {
        deployFreshManagerAndRouters();
        vm.deal(address(this), 1_000 ether);
        currency0 = CurrencyLibrary.ADDRESS_ZERO;
        currency1 = deployMintAndApproveCurrency();

        FeeCollector collector = new FeeCollector(makeAddr("fee recipient"), address(this));
        bytes memory args = abi.encode(manager, currency1, collector, address(this), address(this));
        (address expected, bytes32 salt) =
            HookMiner.find(address(this), REQUIRED_FLAGS, type(FeeHook).creationCode, args);

        FeeHook hook = new FeeHook{salt: salt}(manager, currency1, collector, address(this), address(this));
        assertEq(address(hook), expected);
        assertEq(uint160(address(hook)) & ALL_HOOK_FLAGS, REQUIRED_FLAGS);

        collector.configureSources(makeAddr("zap"), address(hook), makeAddr("genesis"));
        collector.finalizeSources();

        (PoolKey memory key, PoolId poolId) =
            initPool(CurrencyLibrary.ADDRESS_ZERO, currency1, IHooks(address(hook)), 3_000, 60, SQRT_PRICE_1_1);
        assertEq(PoolId.unwrap(hook.canonicalPoolId()), PoolId.unwrap(poolId));

        modifyLiquidityRouter.modifyLiquidity{value: 100 ether}(
            key,
            ModifyLiquidityParams({tickLower: -600, tickUpper: 600, liquidityDelta: 1_000 ether, salt: bytes32(0)}),
            ZERO_BYTES
        );

        swapNativeInput(key, true, -1 ether, ZERO_BYTES, 1 ether);
        swap(key, false, -0.01 ether, ZERO_BYTES);

        assertGt(collector.totalProjectFeesReceived(), 0);
        assertEq(address(hook).balance, 0);
    }
}
