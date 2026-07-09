// SPDX-License-Identifier: MIT
pragma solidity 0.8.26;

import {Script, console} from "forge-std/Script.sol";
import {BasketVault} from "../src/BasketVault.sol";
import {METF} from "../src/METF.sol";
import {ERC20} from "@openzeppelin/contracts/token/ERC20/ERC20.sol";

/// Test-Memecoin fuers Testnet (auf dem Testnet gibt es keine echten Memes).
contract TestMeme is ERC20 {
    constructor(string memory n, string memory s) ERC20(n, s) {
        _mint(msg.sender, 1_000_000 ether);
    }
}

/// Deploy aufs Robinhood-Testnet (Chain-ID 46630):
///   export PATH="$HOME/.foundry/bin:$PATH"
///   forge script script/DeployTestnet.s.sol --rpc-url robinhood_testnet \
///     --private-key $TESTNET_KEY --broadcast
///
/// Deployt: 5 Test-Memecoins + METF + BasketVault, initialisiert den Korb,
/// macht den Bootstrap-Mint und gibt alle Adressen aus.
contract DeployTestnet is Script {
    function run() external {
        vm.startBroadcast();

        // 1. Test-Korb (Namen wie die echten Kandidaten)
        TestMeme cashcat = new TestMeme("Test CashCat", "CASHCAT");
        TestMeme dih = new TestMeme("Test Dog In Hood", "DIH");
        TestMeme arrow = new TestMeme("Test Arrow", "ARROW");
        TestMeme marian = new TestMeme("Test Lady Marian", "MARIAN");
        TestMeme chain = new TestMeme("Test 4663", "4663");

        // 2. Vault + Token
        BasketVault vault = new BasketVault(msg.sender);
        METF metf = new METF("Meme Index (Testnet)", "mETF", address(vault));

        address[] memory basket = new address[](5);
        basket[0] = address(cashcat);
        basket[1] = address(dih);
        basket[2] = address(arrow);
        basket[3] = address(marian);
        basket[4] = address(chain);
        vault.initBasket(basket);
        vault.setToken(address(metf));

        // 3. Bootstrap: gleichgewichteter Startkorb (Masterplan: 5 x 20 %)
        uint256[] memory amounts = new uint256[](5);
        for (uint256 i; i < 5; ++i) {
            TestMeme(basket[i]).approve(address(vault), 1000 ether);
            amounts[i] = 1000 ether;
        }
        vault.mint(amounts, 0, msg.sender);

        vm.stopBroadcast();

        console.log("=== mETF TESTNET DEPLOYMENT (Chain 46630) ===");
        console.log("METF Token:  ", address(metf));
        console.log("BasketVault: ", address(vault));
        console.log("CASHCAT:     ", address(cashcat));
        console.log("DIH:         ", address(dih));
        console.log("ARROW:       ", address(arrow));
        console.log("MARIAN:      ", address(marian));
        console.log("4663:        ", address(chain));
    }
}
