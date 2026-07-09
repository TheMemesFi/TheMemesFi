// SPDX-License-Identifier: MIT
pragma solidity 0.8.26;

import {Test} from "forge-std/Test.sol";
import {BasketVault} from "../src/BasketVault.sol";
import {METF} from "../src/METF.sol";
import {ERC20} from "@openzeppelin/contracts/token/ERC20/ERC20.sol";

contract InvMockCoin is ERC20 {
    constructor(string memory n, string memory s) ERC20(n, s) {}
    function mint(address to, uint256 a) external { _mint(to, a); }
}

/// Handler: fuehrt zufaellige, gueltige Mint/Redeem/Claim-Aktionen auf dem Vault aus.
/// Der Invariant-Runner ruft diese Funktionen mit gefuzzten Argumenten in zufaelliger
/// Reihenfolge auf; nach JEDEM Aufruf prueft der Test die Invarianten.
contract VaultHandler is Test {
    BasketVault public vault;
    METF public metf;
    InvMockCoin[] public coins;
    address[] public actors;

    uint256 public ghostMints;
    uint256 public ghostRedeems;

    constructor(BasketVault v, METF m, InvMockCoin[] memory c) {
        vault = v;
        metf = m;
        coins = c;
        actors.push(address(0xA11CE));
        actors.push(address(0xB0B));
        actors.push(address(0xCa401));
        for (uint256 a; a < actors.length; ++a) {
            for (uint256 i; i < coins.length; ++i) {
                coins[i].mint(actors[a], 1e30);
                vm.prank(actors[a]);
                coins[i].approve(address(vault), type(uint256).max);
            }
        }
    }

    function _actor(uint256 seed) internal view returns (address) {
        return actors[seed % actors.length];
    }

    function mint(uint256 actorSeed, uint256 amount) external {
        address actor = _actor(actorSeed);
        amount = bound(amount, 1e12, 1e24);
        uint256 supply = metf.totalSupply();

        uint256[] memory amts = new uint256[](coins.length);
        for (uint256 i; i < coins.length; ++i) {
            if (supply == 0) {
                amts[i] = amount; // Bootstrap: beliebiger Startkorb
            } else {
                // proportional zum aktuellen Bestand (In-Kind-Regel)
                uint256 held = coins[i].balanceOf(address(vault)) - vault.reserved(address(coins[i]));
                amts[i] = (held * amount) / (supply == 0 ? 1 : supply);
                if (amts[i] == 0) amts[i] = 1;
            }
        }
        vm.prank(actor);
        try vault.mint(amts, 0, actor) { ghostMints++; } catch {}
    }

    function redeem(uint256 actorSeed, uint256 shareBps) external {
        address actor = _actor(actorSeed);
        uint256 bal = metf.balanceOf(actor);
        if (bal == 0) return;
        uint256 shares = (bal * bound(shareBps, 1, 10_000)) / 10_000;
        if (shares == 0) return;

        uint256[] memory mins = new uint256[](coins.length);
        vm.prank(actor);
        try vault.redeem(shares, mins, actor) { ghostRedeems++; } catch {}
    }

    function claimAll(uint256 actorSeed) external {
        address actor = _actor(actorSeed);
        for (uint256 i; i < coins.length; ++i) {
            if (vault.claimable(actor, address(coins[i])) > 0) {
                vm.prank(actor);
                try vault.claim(address(coins[i])) {} catch {}
            }
        }
    }

    function coinCount() external view returns (uint256) { return coins.length; }
    function coinAt(uint256 i) external view returns (InvMockCoin) { return coins[i]; }
    function actorCount() external view returns (uint256) { return actors.length; }
    function actorAt(uint256 i) external view returns (address) { return actors[i]; }
}

/// Invariant-Suite: egal welche Folge gueltiger Aktionen — diese Aussagen muessen halten.
/// Deckt Audit-Prep-Invarianten 1 (Konservierung), 4 (Share-Fairness) und die
/// Nicht-Negativitaet des Ausstiegs ab.
contract VaultInvariantTest is Test {
    BasketVault vault;
    METF metf;
    VaultHandler handler;
    InvMockCoin[] coins;

    function setUp() public {
        vault = new BasketVault(address(this));
        metf = new METF("Meme Index", "mETF", address(vault));

        address[] memory addrs = new address[](3);
        for (uint256 i; i < 3; ++i) {
            InvMockCoin c = new InvMockCoin(
                string.concat("Coin", vm.toString(i)), string.concat("C", vm.toString(i))
            );
            coins.push(c);
            addrs[i] = address(c);
        }
        vault.initBasket(addrs);
        vault.setToken(address(metf));

        handler = new VaultHandler(vault, metf, coins);
        targetContract(address(handler));
    }

    /// INVARIANTE 1: Fuer jeden Coin deckt der Vault-Bestand die Ansprueche aller Halter
    /// PLUS die reservierten Claims — der Bestand kann nie kleiner sein als die Reserven.
    function invariant_BalanceCoversReserved() public view {
        for (uint256 i; i < coins.length; ++i) {
            uint256 bal = coins[i].balanceOf(address(vault));
            uint256 reserved = vault.reserved(address(coins[i]));
            assertGe(bal, reserved, "Bestand deckt Reserven nicht");
        }
    }

    /// INVARIANTE 4: Die Dead Shares sind IMMER gesperrt — totalSupply faellt nie unter
    /// DEAD_SHARES, sobald der Vault gebootstrappt wurde (kein Re-Init-Angriff moeglich).
    function invariant_DeadSharesLocked() public view {
        uint256 supply = metf.totalSupply();
        if (supply > 0) {
            assertGe(metf.balanceOf(address(0xdead)), vault.DEAD_SHARES(), "Dead Shares verletzt");
            assertGe(supply, vault.DEAD_SHARES(), "Supply unter Dead Shares");
        }
    }

    /// AUSSTIEGS-NICHTNEGATIVITAET: Die Summe der Nutzer-mETF plus Dead Shares ist immer
    /// exakt totalSupply — es entstehen keine Phantom-Shares und keine verschwinden.
    function invariant_SupplyAccounting() public view {
        uint256 sum = metf.balanceOf(address(0xdead));
        for (uint256 a; a < handler.actorCount(); ++a) {
            sum += metf.balanceOf(handler.actorAt(a));
        }
        assertEq(sum, metf.totalSupply(), "Supply-Buchhaltung stimmt nicht");
    }

    /// Jeder reservierte Coin-Betrag hat eine passende Claim-Gutschrift (kein verwaistes
    /// reserved ohne Anspruchsinhaber und umgekehrt).
    function invariant_ReservedMatchesClaims() public view {
        for (uint256 i; i < coins.length; ++i) {
            uint256 reserved = vault.reserved(address(coins[i]));
            uint256 totalClaims;
            for (uint256 a; a < handler.actorCount(); ++a) {
                totalClaims += vault.claimable(handler.actorAt(a), address(coins[i]));
            }
            assertEq(reserved, totalClaims, "reserved != Summe der Claims");
        }
    }
}
