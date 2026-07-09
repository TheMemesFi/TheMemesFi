// SPDX-License-Identifier: MIT
pragma solidity 0.8.26;

import {Script, console} from "forge-std/Script.sol";
import {Ownable} from "@openzeppelin/contracts/access/Ownable.sol";

/// Übergibt die Owner-Rechte von Vault / ZapRouter / FeeHook an eine Multisig.
/// Owner-Rechte sind bewusst NUR Negativ-Rechte (Quarantäne, Pausen, Routen, Breaker) —
/// niemals Geldzugriff. Trotzdem gehören sie nicht in eine einzelne Hand.
///
/// Ablauf laut OPS-RUNBOOK: Launch → Multisig (dieses Skript) → später Timelock → Abgabe.
///
/// Aufruf:
///   MULTISIG=0x... VAULT=0x... [ROUTER=0x...] [FEEHOOK=0x...] \
///   forge script script/TransferOwnership.s.sol --tc TransferOwnership \
///     --rpc-url <rpc> --private-key $OWNER_KEY --broadcast
///
/// Das Skript prüft VOR dem Transfer, dass der aktuelle Broadcaster wirklich Owner ist,
/// und gibt danach den neuen Owner zur Kontrolle aus. Fehlt eine optionale Adresse
/// (ROUTER/FEEHOOK), wird sie übersprungen (Testnet hat z. B. keinen Router).
contract TransferOwnership is Script {
    function run() external {
        address multisig = vm.envAddress("MULTISIG");
        require(multisig != address(0), "MULTISIG fehlt");
        require(multisig.code.length > 0, "MULTISIG ist keine Contract-Adresse (Multisig erwartet)");

        address vault = vm.envAddress("VAULT");
        address router = vm.envOr("ROUTER", address(0));
        address feehook = vm.envOr("FEEHOOK", address(0));

        vm.startBroadcast();
        address me = msg.sender;

        _transfer("BasketVault", vault, me, multisig);
        if (router != address(0)) _transfer("ZapRouter", router, me, multisig);
        if (feehook != address(0)) _transfer("FeeHook", feehook, me, multisig);

        vm.stopBroadcast();

        console.log("=== Ownership uebertragen an Multisig ===");
        console.log("Multisig:", multisig);
        console.log("HINWEIS: Owner-Rechte sind nur Negativ-Rechte (Pause/Quarantaene/Breaker).");
        console.log("Naechster Schritt laut Runbook: Timelock vorschalten, dann schrittweise Abgabe.");
    }

    function _transfer(string memory name, address target, address expectedOwner, address newOwner) internal {
        address current = Ownable(target).owner();
        require(current == expectedOwner, string.concat(name, ": Broadcaster ist nicht der aktuelle Owner"));
        Ownable(target).transferOwnership(newOwner);
        require(Ownable(target).owner() == newOwner, string.concat(name, ": Transfer nicht wirksam"));
        console.log(string.concat(name, " -> Multisig OK:"), target);
    }
}
