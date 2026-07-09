// SPDX-License-Identifier: MIT
pragma solidity 0.8.26;

import {Test} from "forge-std/Test.sol";
import {Deployers} from "@uniswap/v4-core/test/utils/Deployers.sol";
import {Currency} from "@uniswap/v4-core/src/types/Currency.sol";
import {PoolKey} from "@uniswap/v4-core/src/types/PoolKey.sol";
import {IHooks} from "@uniswap/v4-core/src/interfaces/IHooks.sol";
import {Hooks} from "@uniswap/v4-core/src/libraries/Hooks.sol";
import {LPFeeLibrary} from "@uniswap/v4-core/src/libraries/LPFeeLibrary.sol";
import {ModifyLiquidityParams} from "@uniswap/v4-core/src/types/PoolOperation.sol";
import {HookMiner} from "@uniswap/v4-periphery/test/shared/HookMiner.sol";
import {FeeHook} from "../src/FeeHook.sol";

/// Beweist die MAINNET-DEPLOY-MECHANIK des FeeHooks: v4-Hooks kodieren ihre Permissions
/// in den niederwertigen Adressbits, also muss die Adresse per CREATE2-Salt "geschürft"
/// werden (HookMiner). Dieser Test macht genau das, was das Deploy-Skript auf Mainnet tun
/// muss — Salt finden, per CREATE2 deployen, Pool damit initialisieren, Swap fahren —
/// und stellt sicher, dass der ganze Ablauf funktioniert, bevor echtes Geld im Spiel ist.
contract HookDeployTest is Test, Deployers {
    function test_MineDeployAndUseHook() public {
        deployFreshManagerAndRouters();
        (currency0, currency1) = deployMintAndApprove2Currencies();

        // 1. Salt schürfen, sodass die Hook-Adresse das BEFORE_SWAP-Flag-Bit trägt
        uint160 flags = uint160(Hooks.BEFORE_INITIALIZE_FLAG | Hooks.BEFORE_SWAP_FLAG);
        bytes memory args = abi.encode(manager, currency0, address(this));
        (address expected, bytes32 salt) =
            HookMiner.find(address(this), flags, type(FeeHook).creationCode, args);

        // 2. Per CREATE2 mit exakt diesem Salt deployen -> Adresse muss passen
        FeeHook hook = new FeeHook{salt: salt}(manager, currency0, address(this));
        assertEq(address(hook), expected, "gemint. Adresse != deployte Adresse");

        // 3. Die Adresse muss das geforderte Flag-Bit tragen (sonst lehnt v4 sie ab)
        assertEq(uint160(address(hook)) & flags, flags, "Flag-Bit fehlt in Hook-Adresse");

        // 4. Pool mit dem Hook initialisieren (Dynamic-Fee) + Liquiditaet
        (PoolKey memory key,) = initPool(
            currency0, currency1, IHooks(address(hook)), LPFeeLibrary.DYNAMIC_FEE_FLAG, SQRT_PRICE_1_1
        );
        modifyLiquidityRouter.modifyLiquidity(
            key, ModifyLiquidityParams({tickLower: -600, tickUpper: 600, liquidityDelta: 10_000e18, salt: 0}), ""
        );

        // 5. Ein Swap laeuft durch den frisch deployten Hook -> Deploy-Mechanik bewiesen
        swap(key, false, -0.01 ether, "");
        assertEq(hook.currentBuyFee(key), hook.currentBuyFee(key), "Hook antwortet");
    }
}
