// SPDX-License-Identifier: MIT
pragma solidity 0.8.26;

import {Test} from "forge-std/Test.sol";
import {Deployers} from "@uniswap/v4-core/test/utils/Deployers.sol";
import {Currency} from "@uniswap/v4-core/src/types/Currency.sol";
import {PoolKey} from "@uniswap/v4-core/src/types/PoolKey.sol";
import {IHooks} from "@uniswap/v4-core/src/interfaces/IHooks.sol";
import {Hooks} from "@uniswap/v4-core/src/libraries/Hooks.sol";
import {LPFeeLibrary} from "@uniswap/v4-core/src/libraries/LPFeeLibrary.sol";
import {BalanceDelta} from "@uniswap/v4-core/src/types/BalanceDelta.sol";
import {ModifyLiquidityParams} from "@uniswap/v4-core/src/types/PoolOperation.sol";
import {FeeHook} from "../src/FeeHook.sol";

contract FeeHookTest is Test, Deployers {
    FeeHook hook;
    PoolKey feeKey;

    function setUp() public {
        deployFreshManagerAndRouters();
        (currency0, currency1) = deployMintAndApprove2Currencies();

        // Hook an Adresse mit beiden Flag-Bits deployen (BEFORE_INITIALIZE + BEFORE_SWAP).
        address hookAddr =
            address(uint160(Hooks.BEFORE_INITIALIZE_FLAG | Hooks.BEFORE_SWAP_FLAG | (0x4444 << 144)));
        deployCodeTo(
            "FeeHook.sol:FeeHook",
            abi.encode(manager, currency0, address(this)), // currency0 spielt "mETF"
            hookAddr
        );
        hook = FeeHook(hookAddr);

        // Pool MIT Dynamic-Fee-Flag + RICHTIG Tiefe (sonst frisst Preis-Impact die Messung)
        (feeKey,) = initPool(currency0, currency1, IHooks(hookAddr), LPFeeLibrary.DYNAMIC_FEE_FLAG, SQRT_PRICE_1_1);
        modifyLiquidityRouter.modifyLiquidity(
            feeKey,
            ModifyLiquidityParams({tickLower: -600, tickUpper: 600, liquidityDelta: 50_000e18, salt: 0}),
            ""
        );
        // Sniper-Decay scharfschalten (neue Pflicht seit dem Security-Fix: nicht vor-startbar).
        hook.arm();
    }

    /// Kauf im ersten Block zahlt ~99 % — der Sniper finanziert die LPs.
    function test_SniperPaysMaxFee() public {
        // "Kauf" = mETF (currency0) ist Output => oneForZero (zeroForOne = false)
        uint256 balBefore = currency0.balanceOfSelf();
        swap(feeKey, false, -1 ether, ""); // exact input: 1e18 currency1 rein
        uint256 got = currency0.balanceOfSelf() - balBefore;

        // Bei 99 % Fee bleibt nur ~1 % Output uebrig.
        assertLt(got, 0.02 ether, "sniper got almost nothing for 1 ether in");
        assertGt(got, 0.005 ether, "but not zero");
    }

    /// Verkauf zahlt IMMER nur die Basisgebuehr — Ausstieg wird nie bestraft.
    function test_SellAlwaysBaseFee() public {
        swap(feeKey, false, -0.001 ether, ""); // erster Trade startet den Decay-Timer

        // Verkauf: mETF (currency0) ist Input => zeroForOne
        uint256 balBefore = currency1.balanceOfSelf();
        swap(feeKey, true, -1 ether, "");
        uint256 got = currency1.balanceOfSelf() - balBefore;

        // ~1 % Fee: Output nahe am Input (grosszuegige Toleranz fuer Preisimpact).
        assertGt(got, 0.95 ether, "sell pays only base fee");
    }

    /// Nach Ablauf der Decay-Bloecke zahlen auch Kaeufe nur noch die Basisgebuehr.
    function test_FeeDecaysToBase() public {
        swap(feeKey, false, -0.001 ether, ""); // Timer starten

        vm.roll(block.number + hook.DECAY_BLOCKS() + 1);
        assertEq(hook.currentBuyFee(feeKey), hook.BASE_FEE(), "decayed to base");

        uint256 balBefore = currency0.balanceOfSelf();
        swap(feeKey, false, -1 ether, "");
        uint256 got = currency0.balanceOfSelf() - balBefore;
        assertGt(got, 0.95 ether, "buy after decay pays ~base fee");
    }

    /// Auf halber Strecke liegt die Gebuehr dazwischen (linear).
    function test_FeeHalfwayBetween() public {
        swap(feeKey, false, -0.001 ether, "");
        vm.roll(block.number + hook.DECAY_BLOCKS() / 2);

        uint24 fee = hook.currentBuyFee(feeKey);
        assertGt(fee, hook.BASE_FEE(), "above base");
        assertLt(fee, hook.MAX_FEE(), "below max");
        // grob in der Mitte (+-2 Prozentpunkte)
        uint24 mid = (hook.MAX_FEE() + hook.BASE_FEE()) / 2;
        assertApproxEqAbs(fee, mid, 20_000, "roughly halfway");
    }

    /// Circuit Breaker: degradiert sofort auf statische Basisgebuehr.
    function test_CircuitBreaker() public {
        hook.setBreaker(true);
        assertEq(hook.currentBuyFee(feeKey), hook.BASE_FEE(), "breaker forces base fee");

        // Selbst der allererste "Sniper"-Kauf zahlt jetzt nur Basis.
        uint256 balBefore = currency0.balanceOfSelf();
        swap(feeKey, false, -1 ether, "");
        uint256 got = currency0.balanceOfSelf() - balBefore;
        assertGt(got, 0.95 ether, "no sniper tax with breaker on");
    }

    /// Nur der Owner darf den Breaker schalten.
    function test_BreakerOnlyOwner() public {
        vm.prank(address(0xBAD));
        vm.expectRevert();
        hook.setBreaker(true);
    }

    /// SECURITY-REGRESSION (HIGH): Vor arm() gibt es keine Sniper-Tax — ein Angreifer kann
    /// den Decay-Timer nicht vorab durch einen Micro-Swap verbrennen. arm() ist einmalig.
    function test_NotArmed_NoSniperTax_ThenArmOnce() public {
        // Frischen Pool ohne arm() aufsetzen
        address hookAddr2 =
            address(uint160(Hooks.BEFORE_INITIALIZE_FLAG | Hooks.BEFORE_SWAP_FLAG | (0x5555 << 144)));
        deployCodeTo("FeeHook.sol:FeeHook", abi.encode(manager, currency0, address(this)), hookAddr2);
        FeeHook h2 = FeeHook(hookAddr2);
        (PoolKey memory k2,) =
            initPool(currency0, currency1, IHooks(hookAddr2), LPFeeLibrary.DYNAMIC_FEE_FLAG, SQRT_PRICE_1_1);
        modifyLiquidityRouter.modifyLiquidity(
            k2, ModifyLiquidityParams({tickLower: -600, tickUpper: 600, liquidityDelta: 50_000e18, salt: 0}), ""
        );

        // Nicht scharfgeschaltet -> Basisgebuehr, kein 99%-Tax-Fenster zu verbrennen.
        assertEq(h2.currentBuyFee(k2), h2.BASE_FEE(), "unarmed = base fee");
        uint256 balBefore = currency0.balanceOfSelf();
        swap(k2, false, -1 ether, "");
        assertGt(currency0.balanceOfSelf() - balBefore, 0.95 ether, "unarmed buy pays ~base");

        // arm() nur einmal
        h2.arm();
        vm.expectRevert("armed");
        h2.arm();
    }

    /// SECURITY-REGRESSION (MEDIUM): Ein statisch-Fee-Pool mit diesem Hook wird bei
    /// Initialisierung abgelehnt (sonst waere der Fee-Override wirkungslos).
    function test_StaticFeePool_Rejected() public {
        address hookAddr3 =
            address(uint160(Hooks.BEFORE_INITIALIZE_FLAG | Hooks.BEFORE_SWAP_FLAG | (0x6666 << 144)));
        deployCodeTo("FeeHook.sol:FeeHook", abi.encode(manager, currency0, address(this)), hookAddr3);
        vm.expectRevert(); // NotDynamicFee (in beforeInitialize)
        initPool(currency0, currency1, IHooks(hookAddr3), 3000, SQRT_PRICE_1_1); // statische 0.3%
    }
}
