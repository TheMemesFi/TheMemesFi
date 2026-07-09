// SPDX-License-Identifier: MIT
pragma solidity 0.8.26;

import {Test} from "forge-std/Test.sol";
import {BasketVault} from "../src/BasketVault.sol";
import {METF} from "../src/METF.sol";
import {ERC20} from "@openzeppelin/contracts/token/ERC20/ERC20.sol";

/// Einfacher Test-Memecoin.
contract MockCoin is ERC20 {
    constructor(string memory n, string memory s) ERC20(n, s) {}
    function mint(address to, uint256 a) external { _mint(to, a); }
}

/// Coin, der Transfers blockieren kann (simuliert Blacklist/Freeze eines Konstituenten).
contract FreezableCoin is ERC20 {
    bool public frozen;
    constructor() ERC20("Freeze", "FRZ") {}
    function mint(address to, uint256 a) external { _mint(to, a); }
    function setFrozen(bool f) external { frozen = f; }
    function _update(address from, address to, uint256 v) internal override {
        require(!frozen, "frozen");
        super._update(from, to, v);
    }
}

contract BasketVaultTest is Test {
    BasketVault vault;
    METF metf;
    MockCoin cashcat;
    MockCoin pepe;
    FreezableCoin frz;

    address owner = address(this);
    address alice = address(0xA11CE);
    address bob = address(0xB0B);

    function setUp() public {
        vault = new BasketVault(owner);
        metf = new METF("Meme Index", "mETF", address(vault));

        cashcat = new MockCoin("CashCat", "CASHCAT");
        pepe = new MockCoin("Pepe", "PEPE");
        frz = new FreezableCoin();

        address[] memory t = new address[](3);
        t[0] = address(cashcat);
        t[1] = address(pepe);
        t[2] = address(frz);
        vault.initBasket(t);
        vault.setToken(address(metf));

        // Alice und Bob mit allen drei Coins ausstatten.
        for (uint256 i; i < 2; ++i) {
            address u = i == 0 ? alice : bob;
            cashcat.mint(u, 1_000 ether);
            pepe.mint(u, 1_000 ether);
            frz.mint(u, 1_000 ether);
            vm.startPrank(u);
            cashcat.approve(address(vault), type(uint256).max);
            pepe.approve(address(vault), type(uint256).max);
            frz.approve(address(vault), type(uint256).max);
            vm.stopPrank();
        }
    }

    function _amts(uint256 a, uint256 b, uint256 c) internal pure returns (uint256[] memory m) {
        m = new uint256[](3);
        m[0] = a; m[1] = b; m[2] = c;
    }

    /// Bootstrap-Mint: erster Einzahler bekommt INITIAL_SHARES - DEAD_SHARES, 0xdead hält DEAD_SHARES.
    function test_FirstMint_LocksDeadShares() public {
        vm.prank(alice);
        uint256 shares = vault.mint(_amts(100 ether, 100 ether, 100 ether), 0, alice);

        assertEq(shares, vault.INITIAL_SHARES() - vault.DEAD_SHARES(), "alice shares");
        assertEq(metf.balanceOf(address(0xdead)), vault.DEAD_SHARES(), "dead shares locked");
        assertEq(metf.balanceOf(alice), shares, "alice balance");
        assertEq(cashcat.balanceOf(address(vault)), 100 ether, "vault got cashcat");
    }

    /// Zweiter Einzahler bekommt Anteile proportional zum Bestand.
    function test_SecondMint_Proportional() public {
        vm.prank(alice);
        vault.mint(_amts(100 ether, 100 ether, 100 ether), 0, alice);

        // Bob zahlt den halben Bestand ein → soll ~50% von Alices Anteilen bekommen.
        vm.prank(bob);
        uint256 bobShares = vault.mint(_amts(50 ether, 50 ether, 50 ether), 0, bob);

        uint256 aliceShares = metf.balanceOf(alice);
        assertApproxEqRel(bobShares, aliceShares / 2, 1e12, "bob ~ half of alice");
        assertEq(cashcat.balanceOf(address(vault)), 150 ether, "vault total cashcat");
    }

    /// Voller Roundtrip: einzahlen, dann alles einlösen → Coins kommen zurück.
    function test_RedeemRoundtrip() public {
        vm.prank(alice);
        uint256 shares = vault.mint(_amts(100 ether, 100 ether, 100 ether), 0, alice);

        uint256 before = cashcat.balanceOf(alice);
        vm.prank(alice);
        vault.redeem(shares, _amts(0, 0, 0), alice);

        // Alice bekommt ihren Anteil zurück (minus dem winzigen Dead-Share-Anteil).
        uint256 got = cashcat.balanceOf(alice) - before;
        assertApproxEqRel(got, 100 ether, 1e15, "cashcat back ~100");
        assertEq(metf.balanceOf(alice), 0, "shares burned");
    }

    /// Eingefrorener Coin blockiert NICHT das Einlösen — er wird als Anspruch gutgeschrieben.
    function test_FrozenConstituent_DeferredNotBlocked() public {
        vm.prank(alice);
        uint256 shares = vault.mint(_amts(100 ether, 100 ether, 100 ether), 0, alice);

        frz.setFrozen(true); // FRZ lässt sich nicht mehr transferieren

        uint256 pepeBefore = pepe.balanceOf(alice);
        vm.prank(alice);
        vault.redeem(shares, _amts(0, 0, 0), alice); // darf NICHT reverten

        // PEPE kam normal zurück ...
        assertApproxEqRel(pepe.balanceOf(alice) - pepeBefore, 100 ether, 1e15, "pepe back");
        // ... FRZ wurde als Anspruch geparkt.
        uint256 owed = vault.claimable(alice, address(frz));
        assertApproxEqRel(owed, 100 ether, 1e15, "frz deferred");
        assertEq(vault.reserved(address(frz)), owed, "frz reserved");

        // Nach dem Auftauen kann Alice ihren FRZ-Anteil abholen.
        frz.setFrozen(false);
        uint256 frzBefore = frz.balanceOf(alice);
        vm.prank(alice);
        vault.claim(address(frz));
        assertEq(frz.balanceOf(alice) - frzBefore, owed, "claimed frz");
        assertEq(vault.claimable(alice, address(frz)), 0, "claim cleared");
    }

    /// Quarantäne friert Einzahlungen ein, blockiert aber kein Einlösen.
    function test_Quarantine_BlocksMint_AllowsRedeem() public {
        vm.prank(alice);
        uint256 shares = vault.mint(_amts(100 ether, 100 ether, 100 ether), 0, alice);

        vault.setQuarantine(address(frz), true);

        // Neuer Mint schlägt fehl, solange FRZ in Quarantäne ist.
        vm.prank(bob);
        vm.expectRevert(BasketVault.Paused.selector);
        vault.mint(_amts(50 ether, 50 ether, 50 ether), 0, bob);

        // Einlösen geht trotzdem.
        vm.prank(alice);
        vault.redeem(shares, _amts(0, 0, 0), alice);
        assertEq(metf.balanceOf(alice), 0, "redeem worked despite quarantine");
    }

    /// Circuit Breaker stoppt neue Einzahlungen — der Ausstieg bleibt offen.
    function test_MintPause_DoesNotBlockRedeem() public {
        vm.prank(alice);
        uint256 shares = vault.mint(_amts(100 ether, 100 ether, 100 ether), 0, alice);

        vault.setMintPaused(true);

        vm.prank(bob);
        vm.expectRevert(BasketVault.Paused.selector);
        vault.mint(_amts(1 ether, 1 ether, 1 ether), 0, bob);

        // Ausstieg funktioniert trotz Mint-Pause.
        vm.prank(alice);
        vault.redeem(shares, _amts(0, 0, 0), alice);
        assertEq(metf.balanceOf(alice), 0, "redeem open during mint pause");
    }

    /// Redeem-Pause ist hart auf 7 Tage begrenzt und laeuft automatisch ab —
    /// der Betreiber kann Nutzer nie dauerhaft einsperren.
    function test_RedeemPause_ExpiresAutomatically() public {
        vm.prank(alice);
        uint256 shares = vault.mint(_amts(100 ether, 100 ether, 100 ether), 0, alice);

        // Laenger als 7 Tage ist unmoeglich.
        vm.expectRevert("too long");
        vault.pauseRedeem(8 days);

        vault.pauseRedeem(3 days);
        vm.prank(alice);
        vm.expectRevert(BasketVault.Paused.selector);
        vault.redeem(shares, _amts(0, 0, 0), alice);

        // Nach Ablauf: Ausstieg frei, ohne dass irgendwer etwas tun muss.
        vm.warp(block.timestamp + 3 days + 1);
        vm.prank(alice);
        vault.redeem(shares, _amts(0, 0, 0), alice);
        assertEq(metf.balanceOf(alice), 0, "redeem free after auto-expiry");
    }

    /// Slippage-Schutz: zu hohe minShares-Erwartung revertet.
    function test_SlippageProtection() public {
        vm.prank(alice);
        vm.expectRevert(BasketVault.SlippageShares.selector);
        vault.mint(_amts(100 ether, 100 ether, 100 ether), type(uint256).max, alice);
    }

    /// Nur der Vault darf minten/brennen.
    function test_TokenMint_OnlyVault() public {
        vm.prank(alice);
        vm.expectRevert(METF.OnlyVault.selector);
        metf.mint(alice, 1 ether);
    }

    /// Ungleiche Einzahlung: der Ueberschuss der nicht-bindenden Coins kommt zurueck.
    function test_Mint_RefundsExcess() public {
        vm.prank(alice);
        vault.mint(_amts(100 ether, 100 ether, 100 ether), 0, alice);

        // Bob bietet 50/80/50 an -> bindend ist 50 (Verhaeltnis 0.5), 30 PEPE muessen zurueck.
        uint256 pepeBefore = pepe.balanceOf(bob);
        vm.prank(bob);
        vault.mint(_amts(50 ether, 80 ether, 50 ether), 0, bob);

        assertEq(pepeBefore - pepe.balanceOf(bob), 50 ether, "nur 50 PEPE effektiv eingezogen");
        assertEq(pepe.balanceOf(address(vault)), 150 ether, "vault haelt exakt 150 PEPE");
    }
}
