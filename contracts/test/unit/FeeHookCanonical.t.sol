// SPDX-License-Identifier: MIT
pragma solidity 0.8.26;

import {Test} from "forge-std/Test.sol";
import {Deployers} from "@uniswap/v4-core/test/utils/Deployers.sol";
import {Hooks} from "@uniswap/v4-core/src/libraries/Hooks.sol";
import {LPFeeLibrary} from "@uniswap/v4-core/src/libraries/LPFeeLibrary.sol";
import {Currency, CurrencyLibrary} from "@uniswap/v4-core/src/types/Currency.sol";
import {IHooks} from "@uniswap/v4-core/src/interfaces/IHooks.sol";
import {PoolKey} from "@uniswap/v4-core/src/types/PoolKey.sol";
import {PoolId} from "@uniswap/v4-core/src/types/PoolId.sol";
import {ModifyLiquidityParams} from "@uniswap/v4-core/src/types/PoolOperation.sol";

import {FeeCollector} from "../../src/FeeCollector.sol";
import {FeeHook} from "../../src/FeeHook.sol";

abstract contract FeeHookTestBase is Test, Deployers {
    uint160 internal constant REQUIRED_FLAGS = Hooks.BEFORE_INITIALIZE_FLAG | Hooks.BEFORE_SWAP_FLAG
        | Hooks.AFTER_SWAP_FLAG | Hooks.BEFORE_SWAP_RETURNS_DELTA_FLAG | Hooks.AFTER_SWAP_RETURNS_DELTA_FLAG;

    FeeCollector internal collector;
    FeeHook internal hook;
    PoolKey internal canonicalKey;
    PoolId internal canonicalId;
    address internal guardian;

    function setUp() public virtual {
        deployFreshManagerAndRouters();
        vm.deal(address(this), 1_000 ether);

        currency0 = CurrencyLibrary.ADDRESS_ZERO;
        currency1 = deployMintAndApproveCurrency();
        guardian = address(this);

        collector = new FeeCollector(makeAddr("fee recipient"), address(this));
        hook = _deployHook(address(this), guardian, 0x4444);
        collector.configureSources(makeAddr("zap"), address(hook), makeAddr("genesis"));
        collector.finalizeSources();

        (canonicalKey, canonicalId) =
            initPool(CurrencyLibrary.ADDRESS_ZERO, currency1, IHooks(address(hook)), 3_000, 60, SQRT_PRICE_1_1);
        modifyLiquidityRouter.modifyLiquidity{value: 100 ether}(
            canonicalKey,
            ModifyLiquidityParams({tickLower: -600, tickUpper: 600, liquidityDelta: 1_000 ether, salt: bytes32(0)}),
            ZERO_BYTES
        );
    }

    function _deployHook(address initializer, address guardian_, uint16 prefix) internal returns (FeeHook deployed) {
        address hookAddress = address(uint160(REQUIRED_FLAGS | (uint160(prefix) << 144)));
        deployCodeTo(
            "FeeHook.sol:FeeHook", abi.encode(manager, currency1, collector, initializer, guardian_), hookAddress
        );
        deployed = FeeHook(hookAddress);
    }

    function _assertSamePoolId(PoolId a, PoolId b) internal pure {
        assertEq(PoolId.unwrap(a), PoolId.unwrap(b));
    }

    function _runConstructorAt(address manager_, uint16 prefix)
        internal
        returns (bool success, bytes memory returnData)
    {
        address hookAddress = address(uint160(REQUIRED_FLAGS | (uint160(prefix) << 144)));
        bytes memory creationCode = vm.getCode("FeeHook.sol:FeeHook");
        bytes memory args = abi.encode(manager_, currency1, collector, address(this), guardian);
        vm.etch(hookAddress, abi.encodePacked(creationCode, args));
        return hookAddress.call("");
    }

    function _revertSelector(bytes memory returnData) internal pure returns (bytes4 selector) {
        if (returnData.length < 4) return bytes4(0);
        assembly ("memory-safe") {
            selector := mload(add(returnData, 0x20))
        }
    }
}

contract FeeHookCanonicalTest is FeeHookTestBase {
    function test_constructorRejectsZeroPoolManager() public {
        (bool success, bytes memory returnData) = _runConstructorAt(address(0), 0x6666);
        assertFalse(success);
        assertEq(_revertSelector(returnData), FeeHook.InvalidPoolManager.selector);
    }

    function test_constructorRejectsPoolManagerWithoutCode() public {
        (bool success, bytes memory returnData) = _runConstructorAt(makeAddr("fake manager"), 0x7777);
        assertFalse(success);
        assertEq(_revertSelector(returnData), FeeHook.InvalidPoolManager.selector);
    }

    function test_canonicalPoolIdAndStaticKeyArePermanent() public view {
        _assertSamePoolId(hook.canonicalPoolId(), canonicalId);
        assertEq(Currency.unwrap(hook.metfCurrency()), Currency.unwrap(currency1));
        assertEq(hook.LP_FEE(), 3_000);
        assertEq(hook.TICK_SPACING(), 60);
    }

    function test_permissionsAreExactlyTheRequiredFiveBits() public view {
        Hooks.Permissions memory permissions = hook.getHookPermissions();
        assertTrue(permissions.beforeInitialize);
        assertTrue(permissions.beforeSwap);
        assertTrue(permissions.afterSwap);
        assertTrue(permissions.beforeSwapReturnDelta);
        assertTrue(permissions.afterSwapReturnDelta);

        assertFalse(permissions.afterInitialize);
        assertFalse(permissions.beforeAddLiquidity);
        assertFalse(permissions.afterAddLiquidity);
        assertFalse(permissions.beforeRemoveLiquidity);
        assertFalse(permissions.afterRemoveLiquidity);
        assertFalse(permissions.beforeDonate);
        assertFalse(permissions.afterDonate);
        assertFalse(permissions.afterAddLiquidityReturnDelta);
        assertFalse(permissions.afterRemoveLiquidityReturnDelta);
    }

    function test_rejectsEveryNonCanonicalKeyUsingThisHook() public {
        Currency anotherToken = deployMintAndApproveCurrency();

        PoolKey memory wrongToken =
            PoolKey(CurrencyLibrary.ADDRESS_ZERO, anotherToken, 3_000, 60, IHooks(address(hook)));
        vm.expectRevert();
        manager.initialize(wrongToken, SQRT_PRICE_1_1);

        PoolKey memory wrongFee = PoolKey(CurrencyLibrary.ADDRESS_ZERO, currency1, 500, 10, IHooks(address(hook)));
        vm.expectRevert();
        manager.initialize(wrongFee, SQRT_PRICE_1_1);

        PoolKey memory wrongSpacing = PoolKey(CurrencyLibrary.ADDRESS_ZERO, currency1, 3_000, 10, IHooks(address(hook)));
        vm.expectRevert();
        manager.initialize(wrongSpacing, SQRT_PRICE_1_1);

        PoolKey memory dynamicFee =
            PoolKey(CurrencyLibrary.ADDRESS_ZERO, currency1, LPFeeLibrary.DYNAMIC_FEE_FLAG, 60, IHooks(address(hook)));
        vm.expectRevert();
        manager.initialize(dynamicFee, SQRT_PRICE_1_1);
    }

    function test_onlyImmutableInitializerCanInitializeCanonicalPool() public {
        FeeHook otherHook = _deployHook(makeAddr("seed escrow"), guardian, 0x5555);
        PoolKey memory otherKey =
            PoolKey(CurrencyLibrary.ADDRESS_ZERO, currency1, 3_000, 60, IHooks(address(otherHook)));

        vm.expectRevert();
        manager.initialize(otherKey, SQRT_PRICE_1_1);
    }

    function test_guardianCanOnlyReduceFeeAndZeroIsTerminal() public {
        assertEq(hook.projectFeeBps(), 100);

        hook.reduceProjectFee(37);
        assertEq(hook.projectFeeBps(), 37);

        vm.expectRevert(FeeHook.FeeNotReduced.selector);
        hook.reduceProjectFee(37);
        vm.expectRevert(FeeHook.FeeNotReduced.selector);
        hook.reduceProjectFee(38);

        hook.reduceProjectFee(0);
        assertEq(hook.projectFeeBps(), 0);
        vm.expectRevert(FeeHook.FeeNotReduced.selector);
        hook.reduceProjectFee(0);
    }

    function test_unauthorizedCannotReduceOrRenounce() public {
        vm.startPrank(makeAddr("attacker"));
        vm.expectRevert(FeeHook.OnlyGuardian.selector);
        hook.reduceProjectFee(0);
        vm.expectRevert(FeeHook.OnlyGuardian.selector);
        hook.renounceGuardian();
        vm.stopPrank();
    }

    function test_renounceGuardianPermanentlyDisablesBreaker() public {
        hook.renounceGuardian();
        assertEq(hook.guardian(), address(0));

        vm.expectRevert(FeeHook.OnlyGuardian.selector);
        hook.reduceProjectFee(0);
        vm.expectRevert(FeeHook.OnlyGuardian.selector);
        hook.renounceGuardian();
    }
}
