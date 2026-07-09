// SPDX-License-Identifier: MIT
pragma solidity 0.8.26;

import {BaseHook} from "uniswap-hooks/src/base/BaseHook.sol";
import {Hooks} from "@uniswap/v4-core/src/libraries/Hooks.sol";
import {IPoolManager} from "@uniswap/v4-core/src/interfaces/IPoolManager.sol";
import {PoolKey} from "@uniswap/v4-core/src/types/PoolKey.sol";
import {BeforeSwapDelta, BeforeSwapDeltaLibrary} from "@uniswap/v4-core/src/types/BeforeSwapDelta.sol";
import {SwapParams} from "@uniswap/v4-core/src/types/PoolOperation.sol";
import {LPFeeLibrary} from "@uniswap/v4-core/src/libraries/LPFeeLibrary.sol";
import {Currency} from "@uniswap/v4-core/src/types/Currency.sol";
import {Ownable} from "@openzeppelin/contracts/access/Ownable.sol";

/// @title FeeHook — Sniper-Schutz fuer den mETF/ETH-Pool (Phase 0 / v1)
/// @notice Uniswap-v4-Hook fuer UNSEREN eigenen Pool. Genau zwei Aufgaben, bewusst
///         nicht mehr (Masterplan §4 — keine NAV-Logik in v1, Bunni-Lektion):
///
///         1. SNIPER-DECAY: In den ersten Bloecken nach dem ersten Trade zahlt jeder
///            KAUF eine stark erhoehte Gebuehr, die BLOCK-basiert (nicht Zeit-basiert —
///            die Chain hat ~100-ms-Bloecke) linear auf die Basisgebuehr abfaellt.
///            Bots, die den Launch snipen, finanzieren damit die Liquiditaet aller.
///            Verkaeufe zahlen immer nur die Basisgebuehr (kein Exit-Malus, Ehrlichkeits-
///            Regel: der Ausstieg wird nie bestraft).
///
///         2. CIRCUIT BREAKER: Der Guardian kann die gesamte Sonderlogik auf eine
///            statische Basisgebuehr degradieren (Hooks sind pro Pool unveraenderlich —
///            ein entdeckter Fehler MUSS abschaltbar sein, sonst ist er fuer immer).
///
/// @dev Der Hook nimmt selbst KEINE Gelder (kein take(), keine Deltas) — die Gebuehren
///      gehen als LP-Fee an die Liquiditaetsgeber des Pools. Kleinste moegliche
///      Angriffsflaeche: eine einzige Callback-Funktion, die eine Zahl zurueckgibt.
///
/// @dev ⚠️ UNGEPRUEFTER WORK-IN-PROGRESS. Kein Mainnet ohne Audit.
contract FeeHook is BaseHook, Ownable {
    using LPFeeLibrary for uint24;

    /// @notice Basisgebuehr nach der Decay-Phase (in Hundertstel-Basispunkten: 10000 = 1 %).
    uint24 public constant BASE_FEE = 10_000; // 1 %
    /// @notice Startgebuehr fuer Kaeufe im ersten Block (99 %).
    uint24 public constant MAX_FEE = 990_000;
    /// @notice Laenge der Decay-Phase in Bloecken (~100 ms/Block -> ~60 Sekunden).
    uint256 public constant DECAY_BLOCKS = 600;

    /// @notice Vom Owner gesetzter Launch-Block. Der Sniper-Decay laeuft ab HIER — NICHT ab
    ///         dem ersten beliebigen Swap. Sonst koennte ein Angreifer den permissionlos
    ///         initialisierbaren Pool mit einem Micro-Swap "anzuenden", bevor die Liquiditaet
    ///         steht, und die Decay-Phase verpuffen lassen (Security-Fix). 0 = noch nicht
    ///         gestartet -> keine Sniper-Tax (und kein Timer, den man verbrennen koennte).
    uint256 public launchBlock;

    /// @notice Not-Aus: true = nur noch statische BASE_FEE, keine Sonderlogik.
    bool public breakerOn;

    /// @notice Die mETF-Waehrung (bestimmt, was ein "Kauf" ist: mETF ist Output).
    Currency public immutable metfCurrency;

    event BreakerSet(bool on);
    event Launched(uint256 block);

    error NotDynamicFee();

    constructor(IPoolManager manager_, Currency metfCurrency_, address owner_)
        BaseHook(manager_)
        Ownable(owner_)
    {
        metfCurrency = metfCurrency_;
    }

    function getHookPermissions() public pure override returns (Hooks.Permissions memory p) {
        p.beforeInitialize = true; // erzwingt Dynamic-Fee-Pool
        p.beforeSwap = true;
    }

    /// @notice Startet die Sniper-Decay-Phase. Nur der Owner, einmalig — direkt nachdem der
    ///         Pool initialisiert und die Start-Liquiditaet geseedet ist.
    function arm() external onlyOwner {
        require(launchBlock == 0, "armed");
        launchBlock = block.number;
        emit Launched(block.number);
    }

    /// @notice Not-Aus setzen/loesen. Wirkt sofort, on-chain sichtbar, nimmt niemandem Geld.
    function setBreaker(bool on) external onlyOwner {
        breakerOn = on;
        emit BreakerSet(on);
    }

    /// @notice Aktuelle Kaufgebuehr (fuer Frontends/Bots transparent abfragbar).
    function currentBuyFee(PoolKey calldata) external view returns (uint24) {
        if (breakerOn || launchBlock == 0) return BASE_FEE;
        return _decayedFee(block.number - launchBlock);
    }

    /// @dev Erzwingt, dass der Pool mit dynamischer Gebuehr initialisiert wird — sonst
    ///      wuerde PoolManager den Fee-Override ignorieren und die Sniper-Tax waere wirkungslos
    ///      (Security-Fix). Ein statisch-Fee-Pool mit diesem Hook wird abgelehnt.
    function _beforeInitialize(address, PoolKey calldata key, uint160) internal view override returns (bytes4) {
        if (!LPFeeLibrary.isDynamicFee(key.fee)) revert NotDynamicFee();
        return this.beforeInitialize.selector;
    }

    function _beforeSwap(address, PoolKey calldata key, SwapParams calldata params, bytes calldata)
        internal
        override
        returns (bytes4, BeforeSwapDelta, uint24)
    {
        uint24 fee = BASE_FEE;

        // Sniper-Tax nur wenn scharfgeschaltet (launchBlock gesetzt) und Breaker aus.
        if (!breakerOn && launchBlock != 0) {
            // Kauf = mETF ist die Output-Waehrung des Swaps.
            bool metfIsCurrency0 = key.currency0 == metfCurrency;
            bool isBuy = metfIsCurrency0 ? !params.zeroForOne : params.zeroForOne;
            if (isBuy) {
                fee = _decayedFee(block.number - launchBlock);
            }
        }

        return (this.beforeSwap.selector, BeforeSwapDeltaLibrary.ZERO_DELTA, fee | LPFeeLibrary.OVERRIDE_FEE_FLAG);
    }

    /// @dev Linearer Abfall von MAX_FEE auf BASE_FEE ueber DECAY_BLOCKS.
    function _decayedFee(uint256 blocksSince) internal pure returns (uint24) {
        if (blocksSince >= DECAY_BLOCKS) return BASE_FEE;
        uint256 range = MAX_FEE - BASE_FEE;
        return uint24(MAX_FEE - (range * blocksSince) / DECAY_BLOCKS);
    }
}
