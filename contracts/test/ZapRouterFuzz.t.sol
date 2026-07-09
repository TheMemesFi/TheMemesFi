// SPDX-License-Identifier: MIT
pragma solidity 0.8.26;

import {Test} from "forge-std/Test.sol";
import {BasketVault} from "../src/BasketVault.sol";
import {METF} from "../src/METF.sol";
import {ZapRouter} from "../src/ZapRouter.sol";
import {IERC20} from "@openzeppelin/contracts/token/ERC20/IERC20.sol";
import {MockCoin2, FreezableCoin2, MockWETH, MockDex} from "./ZapRouter.t.sol";

/// Fuzz + Invariant: egal welche (gueltigen) Betraege und Splits ein Nutzer waehlt,
/// der Router darf NIEMALS Werte zwischen Transaktionen halten (Audit-Prep-Invariante 5:
/// "Router-Nullsaldo"). Deckt zufaellige zapIn/zapOut ab.
contract ZapRouterFuzzTest is Test {
    BasketVault vault;
    METF metf;
    ZapRouter zap;
    MockWETH weth;
    MockDex dex;
    MockCoin2 a;
    MockCoin2 b;
    MockCoin2 c;

    address user = address(0xF002);

    function setUp() public {
        vault = new BasketVault(address(this));
        metf = new METF("Meme Index", "mETF", address(vault));
        weth = new MockWETH();
        dex = new MockDex(weth);
        vm.deal(address(dex), 1_000_000 ether);

        a = new MockCoin2("A", "A");
        b = new MockCoin2("B", "B");
        c = new MockCoin2("C", "C");
        address[] memory t = new address[](3);
        t[0] = address(a); t[1] = address(b); t[2] = address(c);
        vault.initBasket(t);
        vault.setToken(address(metf));

        zap = new ZapRouter(address(vault), address(dex), address(dex), address(weth), address(this));
        zap.setRoute(address(a), ZapRouter.Venue.V3, 10000);
        zap.setRoute(address(b), ZapRouter.Venue.V2, 0);
        zap.setRoute(address(c), ZapRouter.Venue.V3, 3000);
        dex.setRate(address(a), 1000 ether);
        dex.setRate(address(b), 777 ether);
        dex.setRate(address(c), 3333 ether);

        // Bootstrap
        a.mint(address(this), 1000 ether);
        b.mint(address(this), 1000 ether);
        c.mint(address(this), 1000 ether);
        a.approve(address(vault), type(uint256).max);
        b.approve(address(vault), type(uint256).max);
        c.approve(address(vault), type(uint256).max);
        uint256[] memory boot = new uint256[](3);
        boot[0] = 1000 ether; boot[1] = 1000 ether; boot[2] = 1000 ether;
        vault.mint(boot, 0, address(this));
    }

    function _assertRouterDrained() internal view {
        assertEq(address(zap).balance, 0, "router haelt ETH");
        assertEq(a.balanceOf(address(zap)), 0, "router haelt A");
        assertEq(b.balanceOf(address(zap)), 0, "router haelt B");
        assertEq(c.balanceOf(address(zap)), 0, "router haelt C");
    }

    /// Fuzz: beliebiger Gesamtbetrag + beliebige Aufteilung (jedes Bein gross genug, um
    /// >0 Tokens zu kaufen) -> Router bleibt IMMER leer, Shares werden gemintet, und der
    /// Roundtrip gibt nie MEHR ETH zurueck als eingesetzt. (Der genaue Rueckfluss haengt
    /// vom Refund-in-Coins bei schiefen Splits ab und wird nicht als Untergrenze geprueft —
    /// die oekonomische Roundtrip-Treue liegt im Fork-Test mit echten Pools.)
    function testFuzz_ZapInOutDrainsRouter(uint256 s0, uint256 s1, uint256 s2) public {
        // jedes Bein >= 0.01 ETH, damit kein Bein auf 0 Tokens rundet
        s0 = bound(s0, 0.01 ether, 200 ether);
        s1 = bound(s1, 0.01 ether, 200 ether);
        s2 = bound(s2, 0.01 ether, 200 ether);
        uint256 total = s0 + s1 + s2;

        uint256[] memory splits = new uint256[](3);
        splits[0] = s0; splits[1] = s1; splits[2] = s2;
        uint256[] memory minOut = new uint256[](3);

        vm.deal(user, total);
        vm.prank(user);
        uint256 shares = zap.zapIn{value: total}(splits, minOut, 0);
        assertGt(shares, 0, "keine Shares gemintet");
        _assertRouterDrained();

        vm.startPrank(user);
        metf.approve(address(zap), shares);
        uint256 ethOut = zap.zapOut(shares, 0);
        vm.stopPrank();

        _assertRouterDrained();
        assertLe(ethOut, total + 1, "mehr ETH zurueck als rein (unmoeglich)");
    }

    /// Fuzz: bewusst schiefe Splits (Bein A riesig gegenueber den anderen) -> das
    /// ueberproportionale A wird groesstenteils als COIN-Refund an den Nutzer zurueck-
    /// gegeben, nie im Router geparkt.
    function testFuzz_LopsidedSplitRefundsToUser(uint256 big) public {
        big = bound(big, 1 ether, 100 ether);
        uint256 small = 0.05 ether; // gross genug fuer >0 Tokens
        uint256[] memory splits = new uint256[](3);
        splits[0] = big; splits[1] = small; splits[2] = small;
        uint256 total = big + 2 * small;
        uint256[] memory minOut = new uint256[](3);

        vm.deal(user, total);
        uint256 aBefore = a.balanceOf(user);
        vm.prank(user);
        zap.zapIn{value: total}(splits, minOut, 0);

        _assertRouterDrained();
        // Das uebergrosse A-Bein wird groesstenteils als Refund an den Nutzer zurueckgegeben.
        assertGt(a.balanceOf(user), aBefore, "kein A-Refund an Nutzer");
    }
}
