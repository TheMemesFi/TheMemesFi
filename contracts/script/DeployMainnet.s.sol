// SPDX-License-Identifier: MIT
pragma solidity 0.8.26;

import {Script, console} from "forge-std/Script.sol";
import {BasketVault} from "../src/BasketVault.sol";
import {METF} from "../src/METF.sol";
import {ZapRouter} from "../src/ZapRouter.sol";
import {FeeHook} from "../src/FeeHook.sol";
import {GenesisEscrow} from "../src/GenesisEscrow.sol";
import {Currency} from "@uniswap/v4-core/src/types/Currency.sol";
import {IPoolManager} from "@uniswap/v4-core/src/interfaces/IPoolManager.sol";
import {Hooks} from "@uniswap/v4-core/src/libraries/Hooks.sol";
import {HookMiner} from "@uniswap/v4-periphery/test/shared/HookMiner.sol";

/// ⚠️ MAINNET-DEPLOY — NUR NACH EXTERNEM AUDIT AUSFÜHREN. Bis dahin Referenz/Trockenlauf.
///
/// Orchestriert die komplette Launch-Sequenz auf der Robinhood Chain (4663). Anders als
/// DeployTestnet nutzt dies die ECHTEN Korb-Coins + echten Uniswap-Adressen und schürft
/// die FeeHook-Adresse per HookMiner (v4-Pflicht — Permissions stecken in den Adressbits).
///
/// Konfiguration per ENV (keine Adressen hartkodiert, damit der finale Korb erst am
/// Launch-Tag festgelegt wird — siehe LAUNCH-CHECKLIST):
///   BASKET   = kommaseparierte Token-Adressen (5 native Coins)
///   FEES     = kommaseparierte v3-Fee-Tiers je Coin (z. B. 10000,10000,10000,3000,10000)
///   VENUES   = kommaseparierte Venue je Coin (2=v2, 3=v3)
///   MULTISIG = künftiger Owner (Governance/Multisig)
///
/// CREATE2_DEPLOYER (0x4e59b44847b379578588920cA78FbF26c0B4956C) ist der kanonische,
/// auf jeder EVM-Chain vorhandene deterministische Deployer, gegen den HookMiner schürft.
contract DeployMainnet is Script {
    // Robinhood Chain (4663), verifiziert 2026-07-09
    IPoolManager constant POOL_MANAGER = IPoolManager(0x8366a39CC670B4001A1121B8F6A443A643e40951);
    address constant V3_ROUTER = 0xCaf681a66D020601342297493863E78C959E5cb2;
    address constant V2_ROUTER = 0x89e5DB8B5aA49aA85AC63f691524311AEB649eba;
    address constant WETH = 0x0Bd7D308f8E1639FAb988df18A8011f41EAcAD73;
    address constant CREATE2_DEPLOYER = 0x4e59b44847b379578588920cA78FbF26c0B4956C;

    function run() external {
        address multisig = vm.envAddress("MULTISIG");
        require(multisig != address(0), "MULTISIG fehlt");

        vm.startBroadcast();
        (BasketVault vault, METF metf) = _deployVaultAndToken();
        FeeHook hook = _deployHook(address(metf));
        ZapRouter zap = _deployRouter(address(vault));
        GenesisEscrow escrow = _deployEscrow(address(zap));
        vm.stopBroadcast();

        console.log("=== mETF MAINNET DEPLOYMENT (Chain 4663) ===");
        console.log("METF:         ", address(metf));
        console.log("BasketVault:  ", address(vault));
        console.log("FeeHook:      ", address(hook));
        console.log("ZapRouter:    ", address(zap));
        console.log("GenesisEscrow:", address(escrow));
        console.log("Multisig-Ziel:", multisig);
        console.log("Danach: v4-Pool (DYNAMIC_FEE + Hook) seeden, Ownership uebertragen, Genesis oeffnen.");
    }

    function _deployVaultAndToken() internal returns (BasketVault vault, METF metf) {
        vault = new BasketVault(msg.sender);
        metf = new METF("Meme Index", "mETF", address(vault));
        vault.initBasket(_envAddrs("BASKET"));
        vault.setToken(address(metf));
    }

    function _deployHook(address metf) internal returns (FeeHook hook) {
        uint160 flags = uint160(Hooks.BEFORE_INITIALIZE_FLAG | Hooks.BEFORE_SWAP_FLAG);
        bytes memory args = abi.encode(POOL_MANAGER, Currency.wrap(metf), msg.sender);
        (address hookAddr, bytes32 salt) =
            HookMiner.find(CREATE2_DEPLOYER, flags, type(FeeHook).creationCode, args);
        hook = new FeeHook{salt: salt}(POOL_MANAGER, Currency.wrap(metf), msg.sender);
        require(address(hook) == hookAddr, "Hook-Adresse != geschuerft");
    }

    function _deployRouter(address vault) internal returns (ZapRouter zap) {
        address[] memory basket = _envAddrs("BASKET");
        uint24[] memory fees = _envFees("FEES");
        uint8[] memory venues = _envVenues("VENUES");
        require(basket.length == fees.length && basket.length == venues.length, "Konfig-Laengen");
        zap = new ZapRouter(vault, V3_ROUTER, V2_ROUTER, WETH, msg.sender);
        for (uint256 i; i < basket.length; ++i) {
            zap.setRoute(basket[i], venues[i] == 2 ? ZapRouter.Venue.V2 : ZapRouter.Venue.V3, fees[i]);
        }
    }

    function _deployEscrow(address zap) internal returns (GenesisEscrow escrow) {
        escrow = new GenesisEscrow(
            zap,
            vm.envOr("GENESIS_OPERATOR", msg.sender), // Keeper; verfehlt er -> Refund-Modus
            vm.envOr("GENESIS_WINDOW_HOURS", uint256(72)) * 1 hours,
            vm.envOr("GENESIS_MIN_ETH", uint256(1 ether)),
            vm.envOr("GENESIS_MAX_ETH", uint256(60 ether)),
            vm.envOr("GENESIS_WALLET_CAP", uint256(2 ether))
        );
    }

    // --- ENV-Parser ---

    function _envAddrs(string memory key) internal view returns (address[] memory) {
        return vm.envAddress(key, ",");
    }

    function _envFees(string memory key) internal view returns (uint24[] memory out) {
        uint256[] memory raw = vm.envUint(key, ",");
        out = new uint24[](raw.length);
        for (uint256 i; i < raw.length; ++i) out[i] = uint24(raw[i]);
    }

    function _envVenues(string memory key) internal view returns (uint8[] memory out) {
        uint256[] memory raw = vm.envUint(key, ",");
        out = new uint8[](raw.length);
        for (uint256 i; i < raw.length; ++i) out[i] = uint8(raw[i]);
    }
}
