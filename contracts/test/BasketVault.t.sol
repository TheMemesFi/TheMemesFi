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

/// USDT-Style: transfer() gibt KEINEN bool zurueck (non-standard ERC-20).
contract NoReturnCoin {
    string public constant name = "NoReturn";
    string public constant symbol = "NRT";
    uint8 public constant decimals = 18;
    mapping(address => uint256) public balanceOf;
    mapping(address => mapping(address => uint256)) public allowance;

    function mint(address to, uint256 a) external { balanceOf[to] += a; }
    function approve(address s, uint256 a) external returns (bool) { allowance[msg.sender][s] = a; return true; }
    // Kein Rueckgabewert — genau der Fall, der das alte try/catch reverten liess.
    function transfer(address to, uint256 a) external {
        balanceOf[msg.sender] -= a; balanceOf[to] += a;
    }
    function transferFrom(address f, address to, uint256 a) external {
        allowance[f][msg.sender] -= a; balanceOf[f] -= a; balanceOf[to] += a;
    }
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
        // Owner (address(this)) ausstatten — nur der Owner darf den Bootstrap-Mint machen.
        cashcat.mint(owner, 1_000 ether);
        pepe.mint(owner, 1_000 ether);
        frz.mint(owner, 1_000 ether);
        cashcat.approve(address(vault), type(uint256).max);
        pepe.approve(address(vault), type(uint256).max);
        frz.approve(address(vault), type(uint256).max);
    }

    function _amts(uint256 a, uint256 b, uint256 c) internal pure returns (uint256[] memory m) {
        m = new uint256[](3);
        m[0] = a; m[1] = b; m[2] = c;
    }

    /// Bootstrap-Mint durch den Owner (neue Pflicht seit dem Security-Fix).
    function _bootstrap(uint256 a, uint256 b, uint256 c) internal returns (uint256) {
        return vault.mint(_amts(a, b, c), 0, owner);
    }

    /// Bootstrap-Mint (nur Owner): Einzahler bekommt INITIAL_SHARES - DEAD_SHARES, 0xdead hält DEAD_SHARES.
    function test_FirstMint_LocksDeadShares() public {
        uint256 shares = _bootstrap(100 ether, 100 ether, 100 ether);

        assertEq(shares, vault.INITIAL_SHARES() - vault.DEAD_SHARES(), "owner shares");
        assertEq(metf.balanceOf(address(0xdead)), vault.DEAD_SHARES(), "dead shares locked");
        assertEq(metf.balanceOf(owner), shares, "owner balance");
        assertEq(cashcat.balanceOf(address(vault)), 100 ether, "vault got cashcat");
    }

    /// Bootstrap durch Owner ist Pflicht — ein Nicht-Owner kann den ersten Mint nicht machen.
    function test_BootstrapOnlyOwner() public {
        vm.prank(alice);
        vm.expectRevert("bootstrap: owner only");
        vault.mint(_amts(100 ether, 100 ether, 100 ether), 0, alice);
    }

    /// Zweiter Einzahler bekommt Anteile proportional zum Bestand.
    function test_SecondMint_Proportional() public {
        uint256 ownerShares = _bootstrap(100 ether, 100 ether, 100 ether);

        // Bob zahlt den halben Bestand ein → soll ~50% der Owner-Anteile bekommen.
        vm.prank(bob);
        uint256 bobShares = vault.mint(_amts(50 ether, 50 ether, 50 ether), 0, bob);

        assertApproxEqRel(bobShares, ownerShares / 2, 1e12, "bob ~ half of owner");
        assertEq(cashcat.balanceOf(address(vault)), 150 ether, "vault total cashcat");
    }

    /// Voller Roundtrip: einzahlen, dann alles einlösen → Coins kommen zurück.
    function test_RedeemRoundtrip() public {
        uint256 shares = _bootstrap(100 ether, 100 ether, 100 ether);

        uint256 before = cashcat.balanceOf(owner);
        vault.redeem(shares, _amts(0, 0, 0), owner);

        // Owner bekommt seinen Anteil zurück (minus dem winzigen Dead-Share-Anteil).
        uint256 got = cashcat.balanceOf(owner) - before;
        assertApproxEqRel(got, 100 ether, 1e15, "cashcat back ~100");
        assertEq(metf.balanceOf(owner), 0, "shares burned");
    }

    /// Eingefrorener Coin blockiert NICHT das Einlösen — er wird als Anspruch gutgeschrieben.
    function test_FrozenConstituent_DeferredNotBlocked() public {
        uint256 shares = _bootstrap(100 ether, 100 ether, 100 ether);

        frz.setFrozen(true); // FRZ lässt sich nicht mehr transferieren

        uint256 pepeBefore = pepe.balanceOf(owner);
        vault.redeem(shares, _amts(0, 0, 0), owner); // darf NICHT reverten

        // PEPE kam normal zurück ...
        assertApproxEqRel(pepe.balanceOf(owner) - pepeBefore, 100 ether, 1e15, "pepe back");
        // ... FRZ wurde als Anspruch geparkt.
        uint256 owed = vault.claimable(owner, address(frz));
        assertApproxEqRel(owed, 100 ether, 1e15, "frz deferred");
        assertEq(vault.reserved(address(frz)), owed, "frz reserved");

        // Nach dem Auftauen kann der Owner seinen FRZ-Anteil abholen.
        frz.setFrozen(false);
        uint256 frzBefore = frz.balanceOf(owner);
        vault.claim(address(frz));
        assertEq(frz.balanceOf(owner) - frzBefore, owed, "claimed frz");
        assertEq(vault.claimable(owner, address(frz)), 0, "claim cleared");
    }

    /// Quarantäne friert Einzahlungen ein, blockiert aber kein Einlösen.
    function test_Quarantine_BlocksMint_AllowsRedeem() public {
        uint256 shares = _bootstrap(100 ether, 100 ether, 100 ether);

        vault.setQuarantine(address(frz), true);

        // Neuer Mint schlägt fehl, solange FRZ in Quarantäne ist.
        vm.prank(bob);
        vm.expectRevert(BasketVault.Paused.selector);
        vault.mint(_amts(50 ether, 50 ether, 50 ether), 0, bob);

        // Einlösen geht trotzdem.
        vault.redeem(shares, _amts(0, 0, 0), owner);
        assertEq(metf.balanceOf(owner), 0, "redeem worked despite quarantine");
    }

    /// Circuit Breaker stoppt neue Einzahlungen — der Ausstieg bleibt offen.
    function test_MintPause_DoesNotBlockRedeem() public {
        uint256 shares = _bootstrap(100 ether, 100 ether, 100 ether);

        vault.setMintPaused(true);

        vm.prank(bob);
        vm.expectRevert(BasketVault.Paused.selector);
        vault.mint(_amts(1 ether, 1 ether, 1 ether), 0, bob);

        // Ausstieg funktioniert trotz Mint-Pause.
        vault.redeem(shares, _amts(0, 0, 0), owner);
        assertEq(metf.balanceOf(owner), 0, "redeem open during mint pause");
    }

    /// Redeem-Pause ist hart auf 7 Tage begrenzt und laeuft automatisch ab —
    /// der Betreiber kann Nutzer nie dauerhaft einsperren.
    function test_RedeemPause_ExpiresAutomatically() public {
        uint256 shares = _bootstrap(100 ether, 100 ether, 100 ether);

        // Laenger als 7 Tage ist unmoeglich.
        vm.expectRevert("too long");
        vault.pauseRedeem(8 days);

        vault.pauseRedeem(3 days);
        vm.expectRevert(BasketVault.Paused.selector);
        vault.redeem(shares, _amts(0, 0, 0), owner);

        // Nach Ablauf: Ausstieg frei, ohne dass irgendwer etwas tun muss.
        vm.warp(block.timestamp + 3 days + 1);
        vault.redeem(shares, _amts(0, 0, 0), owner);
        assertEq(metf.balanceOf(owner), 0, "redeem free after auto-expiry");
    }

    /// SECURITY-FIX: Redeem-Pausen sind NICHT verkettbar — zwischen zwei Pausen liegt ein
    /// garantiertes offenes Fenster. Der Betreiber kann Nutzer so nie dauerhaft aussperren.
    function test_RedeemPause_NotChainable() public {
        uint256 shares = _bootstrap(100 ether, 100 ether, 100 ether);

        vault.pauseRedeem(7 days);
        // Sofort eine zweite Pause verketten -> revert (cooldown/offenes Fenster).
        vm.expectRevert("active");
        vault.pauseRedeem(7 days);

        // Nach Pausenende ist der Ausstieg zwingend offen; eine neue Pause geht erst nach
        // dem offenen Fenster.
        vm.warp(block.timestamp + 7 days + 1);
        vault.redeem(shares / 2, _amts(0, 0, 0), owner); // Ausstieg funktioniert
        vm.expectRevert("cooldown");
        vault.pauseRedeem(7 days);

        // Erst nach dem offenen Fenster ist erneutes Pausieren erlaubt.
        vm.warp(block.timestamp + 7 days);
        vault.pauseRedeem(1 days); // ok
    }

    /// Slippage-Schutz: zu hohe minShares-Erwartung revertet (Owner-Bootstrap).
    function test_SlippageProtection() public {
        vm.expectRevert(BasketVault.SlippageShares.selector);
        vault.mint(_amts(100 ether, 100 ether, 100 ether), type(uint256).max, owner);
    }

    /// Nur der Vault darf minten/brennen.
    function test_TokenMint_OnlyVault() public {
        vm.prank(alice);
        vm.expectRevert(METF.OnlyVault.selector);
        metf.mint(alice, 1 ether);
    }

    /// Branch-Coverage: Fehlerpfade (Array-Laengen, ZeroShares, NotInit, NothingToClaim).
    function test_Reverts_BadInputs() public {
        _bootstrap(100 ether, 100 ether, 100 ether);
        // Falsche Array-Laenge beim Mint
        uint256[] memory two = new uint256[](2);
        vm.prank(bob);
        vm.expectRevert(BasketVault.BadArrayLength.selector);
        vault.mint(two, 0, bob);
        // Falsche Array-Laenge beim Redeem
        vm.expectRevert(BasketVault.BadArrayLength.selector);
        vault.redeem(1, two, owner);
        // Redeem mit 0 shares
        vm.expectRevert(BasketVault.ZeroShares.selector);
        vault.redeem(0, _amts(0, 0, 0), owner);
        // Claim ohne Anspruch
        vm.prank(bob);
        vm.expectRevert(BasketVault.NothingToClaim.selector);
        vault.claim(address(cashcat));
    }

    /// Branch-Coverage: Mint vor Initialisierung revertet (NotInit).
    function test_Revert_MintBeforeInit() public {
        BasketVault fresh = new BasketVault(owner);
        // initBasket fehlt -> NotInit
        uint256[] memory z = new uint256[](0);
        vm.expectRevert(BasketVault.NotInit.selector);
        fresh.mint(z, 0, owner);
    }

    /// Branch-Coverage: initBasket/setToken sind einmalig (AlreadyInit).
    function test_Revert_DoubleInit() public {
        address[] memory t = new address[](1);
        t[0] = address(cashcat);
        vm.expectRevert(BasketVault.AlreadyInit.selector);
        vault.initBasket(t); // schon in setUp initialisiert
        vm.expectRevert(BasketVault.AlreadyInit.selector);
        vault.setToken(address(metf)); // schon gesetzt
    }

    /// Branch-Coverage: Owner-only-Guards (Quarantaene/Pausen durch Fremden).
    function test_Revert_OnlyOwnerGuards() public {
        vm.startPrank(bob);
        vm.expectRevert();
        vault.setQuarantine(address(cashcat), true);
        vm.expectRevert();
        vault.setMintPaused(true);
        vm.expectRevert();
        vault.pauseRedeem(1 days);
        vm.stopPrank();
    }

    /// SECURITY-REGRESSION (MEDIUM): Ein Korb-Coin OHNE Rueckgabewert (USDT-Style) wird beim
    /// Einloesen korrekt AUSGEZAHLT (nicht faelschlich aufgeschoben) — der Low-Level-Call
    /// behandelt fehlende Rueckgabedaten als Erfolg.
    function test_Redeem_NoReturnValueToken() public {
        // Eigener Vault mit einem No-Return-Coin als Konstituent.
        BasketVault v2 = new BasketVault(owner);
        METF m2 = new METF("MI2", "mETF2", address(v2));
        NoReturnCoin nrt = new NoReturnCoin();
        MockCoin normal = new MockCoin("Norm", "NRM");
        address[] memory t = new address[](2);
        t[0] = address(nrt); t[1] = address(normal);
        v2.initBasket(t);
        v2.setToken(address(m2));

        nrt.mint(owner, 100 ether);
        normal.mint(owner, 100 ether);
        nrt.approve(address(v2), type(uint256).max);
        normal.approve(address(v2), type(uint256).max);
        uint256[] memory boot = new uint256[](2);
        boot[0] = 100 ether; boot[1] = 100 ether;
        uint256 shares = v2.mint(boot, 0, owner);

        uint256 before = nrt.balanceOf(owner);
        uint256[] memory mins = new uint256[](2);
        v2.redeem(shares, mins, owner);
        // NRT wurde direkt ausgezahlt, NICHT aufgeschoben.
        assertApproxEqRel(nrt.balanceOf(owner) - before, 100 ether, 1e15, "NRT ausgezahlt");
        assertEq(v2.claimable(owner, address(nrt)), 0, "kein Aufschub fuer No-Return-Token");
    }

    /// Ungleiche Einzahlung: der Ueberschuss der nicht-bindenden Coins kommt zurueck.
    function test_Mint_RefundsExcess() public {
        _bootstrap(100 ether, 100 ether, 100 ether);

        // Bob bietet 50/80/50 an -> bindend ist 50 (Verhaeltnis 0.5), 30 PEPE muessen zurueck.
        uint256 pepeBefore = pepe.balanceOf(bob);
        vm.prank(bob);
        vault.mint(_amts(50 ether, 80 ether, 50 ether), 0, bob);

        assertEq(pepeBefore - pepe.balanceOf(bob), 50 ether, "nur 50 PEPE effektiv eingezogen");
        assertEq(pepe.balanceOf(address(vault)), 150 ether, "vault haelt exakt 150 PEPE");
    }
}
