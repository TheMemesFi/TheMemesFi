// SPDX-License-Identifier: MIT
pragma solidity 0.8.26;

import {Test} from "forge-std/Test.sol";
import {BasketVault} from "../src/BasketVault.sol";
import {METF} from "../src/METF.sol";
import {ZapRouter, IV3SwapRouter, IV2Router} from "../src/ZapRouter.sol";
import {ERC20} from "@openzeppelin/contracts/token/ERC20/ERC20.sol";
import {IERC20} from "@openzeppelin/contracts/token/ERC20/IERC20.sol";

contract MockCoin2 is ERC20 {
    constructor(string memory n, string memory s) ERC20(n, s) {}
    function mint(address to, uint256 a) external { _mint(to, a); }
}

contract FreezableCoin2 is ERC20 {
    bool public frozen;
    constructor() ERC20("Freeze", "FRZ") {}
    function mint(address to, uint256 a) external { _mint(to, a); }
    function setFrozen(bool f) external { frozen = f; }
    function _update(address from, address to, uint256 v) internal override {
        require(!frozen, "frozen");
        super._update(from, to, v);
    }
}

contract MockWETH is ERC20 {
    constructor() ERC20("Wrapped Ether", "WETH") {}
    function deposit() external payable { _mint(msg.sender, msg.value); }
    function withdraw(uint256 a) external {
        _burn(msg.sender, a);
        (bool ok,) = msg.sender.call{value: a}("");
        require(ok);
    }
    receive() external payable {}
}

/// Simulierte Boerse mit festen Kursen: rate = Token pro 1 ETH (1e18-skaliert).
/// Implementiert beide Interfaces (v3 exactInputSingle + v2 swaps).
contract MockDex {
    MockWETH public weth;
    mapping(address => uint256) public rate;

    constructor(MockWETH weth_) { weth = weth_; }
    function setRate(address token, uint256 r) external { rate[token] = r; }
    receive() external payable {}

    function exactInputSingle(IV3SwapRouter.ExactInputSingleParams calldata p)
        external
        payable
        returns (uint256 out)
    {
        if (p.tokenIn == address(weth) && msg.value == p.amountIn) {
            // ETH -> Token
            out = (p.amountIn * rate[p.tokenOut]) / 1e18;
            require(out >= p.amountOutMinimum, "slippage");
            MockCoin2(p.tokenOut).mint(p.recipient, out);
        } else {
            // Token -> WETH
            IERC20(p.tokenIn).transferFrom(msg.sender, address(this), p.amountIn);
            out = (p.amountIn * 1e18) / rate[p.tokenIn];
            require(out >= p.amountOutMinimum, "slippage");
            weth.deposit{value: out}();
            weth.transfer(p.recipient, out);
        }
    }

    function swapExactETHForTokens(uint256 minOut, address[] calldata path, address to, uint256)
        external
        payable
        returns (uint256[] memory amounts)
    {
        address token = path[path.length - 1];
        uint256 out = (msg.value * rate[token]) / 1e18;
        require(out >= minOut, "slippage");
        MockCoin2(token).mint(to, out);
        amounts = new uint256[](2);
        amounts[0] = msg.value;
        amounts[1] = out;
    }

    function swapExactTokensForTokens(uint256 amountIn, uint256 minOut, address[] calldata path, address to, uint256)
        external
        returns (uint256[] memory amounts)
    {
        address token = path[0];
        IERC20(token).transferFrom(msg.sender, address(this), amountIn);
        uint256 out = (amountIn * 1e18) / rate[token];
        require(out >= minOut, "slippage");
        weth.deposit{value: out}();
        weth.transfer(to, out);
        amounts = new uint256[](2);
        amounts[0] = amountIn;
        amounts[1] = out;
    }
}

contract ZapRouterTest is Test {
    BasketVault vault;
    METF metf;
    ZapRouter zap;
    MockWETH weth;
    MockDex dex;

    MockCoin2 cashcat; // Route: V3
    MockCoin2 arrow;   // Route: V2
    FreezableCoin2 frz; // Route: V3

    address alice = address(0xA11CE);
    address bob = address(0xB0B);

    function setUp() public {
        vault = new BasketVault(address(this));
        metf = new METF("Meme Index", "mETF", address(vault));
        weth = new MockWETH();
        dex = new MockDex(weth);
        vm.deal(address(dex), 10_000 ether); // Reserven fuer Rueckwechsel

        cashcat = new MockCoin2("CashCat", "CASHCAT");
        arrow = new MockCoin2("Arrow", "ARROW");
        frz = new FreezableCoin2();

        address[] memory t = new address[](3);
        t[0] = address(cashcat);
        t[1] = address(arrow);
        t[2] = address(frz);
        vault.initBasket(t);
        vault.setToken(address(metf));

        zap = new ZapRouter(address(vault), address(dex), address(dex), address(weth), address(this));
        zap.setRoute(address(cashcat), ZapRouter.Venue.V3, 10000);
        zap.setRoute(address(arrow), ZapRouter.Venue.V2, 0);
        zap.setRoute(address(frz), ZapRouter.Venue.V3, 10000);

        // Kurse: 1 ETH = 1000 CASHCAT = 500 ARROW = 2000 FRZ
        dex.setRate(address(cashcat), 1000 ether);
        dex.setRate(address(arrow), 500 ether);
        dex.setRate(address(frz), 2000 ether);

        // Vault bootstrappen — nur der Owner (address(this)) darf das (Security-Fix).
        cashcat.mint(address(this), 1000 ether);
        arrow.mint(address(this), 500 ether);
        frz.mint(address(this), 2000 ether);
        cashcat.approve(address(vault), type(uint256).max);
        arrow.approve(address(vault), type(uint256).max);
        frz.approve(address(vault), type(uint256).max);
        uint256[] memory boot = new uint256[](3);
        boot[0] = 1000 ether; boot[1] = 500 ether; boot[2] = 2000 ether;
        vault.mint(boot, 0, address(this));

        vm.deal(bob, 100 ether);
    }

    function _splits(uint256 a, uint256 b, uint256 c) internal pure returns (uint256[] memory m) {
        m = new uint256[](3);
        m[0] = a; m[1] = b; m[2] = c;
    }

    /// Ein Klick: 3 ETH rein -> alle drei Coins gekauft -> mETF gemintet, Router leer.
    function test_ZapIn() public {
        vm.prank(bob);
        uint256 shares = zap.zapIn{value: 3 ether}(
            _splits(1 ether, 1 ether, 1 ether), _splits(0, 0, 0), 0
        );

        assertGt(shares, 0, "bob got shares");
        assertEq(metf.balanceOf(bob), shares, "shares at bob");
        // Kurs-Verhaeltnis == Vault-Verhaeltnis -> alle Beine binden gleich, ~keine Refunds.
        // Vault-Bestand gewachsen:
        assertEq(cashcat.balanceOf(address(vault)), 2000 ether, "vault cashcat doubled");
        // Router haelt NICHTS zurueck:
        assertEq(address(zap).balance, 0, "no eth stuck");
        assertEq(cashcat.balanceOf(address(zap)), 0, "no cashcat stuck");
        assertEq(arrow.balanceOf(address(zap)), 0, "no arrow stuck");
    }

    /// Falsche Split-Summe fliegt raus.
    function test_ZapIn_BadSplitReverts() public {
        vm.prank(bob);
        vm.expectRevert(ZapRouter.BadSplit.selector);
        zap.zapIn{value: 3 ether}(_splits(1 ether, 1 ether, 0.5 ether), _splits(0, 0, 0), 0);
    }

    /// Unausgewogener Split: Ueberschuss-Coins kommen beim Nutzer an, nicht beim Router.
    function test_ZapIn_ExcessForwarded() public {
        vm.prank(bob);
        zap.zapIn{value: 4 ether}(_splits(2 ether, 1 ether, 1 ether), _splits(0, 0, 0), 0);

        // CASHCAT-Bein war doppelt so gross -> Haelfte davon muss als Coin-Refund bei Bob liegen.
        assertApproxEqRel(cashcat.balanceOf(bob), 1000 ether, 1e15, "excess cashcat to bob");
        assertEq(cashcat.balanceOf(address(zap)), 0, "router empty");
    }

    /// Rueckweg: mETF rein, ETH raus (alle Beine verkauft).
    function test_ZapOut() public {
        vm.startPrank(bob);
        uint256 shares = zap.zapIn{value: 3 ether}(_splits(1 ether, 1 ether, 1 ether), _splits(0, 0, 0), 0);
        metf.approve(address(zap), shares);
        uint256 ethBefore = bob.balance;
        uint256 out = zap.zapOut(shares, 2.9 ether);
        vm.stopPrank();

        assertApproxEqRel(out, 3 ether, 1e15, "eth back ~3");
        assertEq(bob.balance, ethBefore + out, "eth arrived");
        assertEq(metf.balanceOf(bob), 0, "shares burned");
        assertEq(address(zap).balance, 0, "router empty");
    }

    /// zapOut mit eingefrorenem Bein: Rest kommt als ETH, das eingefrorene als Anspruch —
    /// nach dem Auftauen via collectDeferred abholbar.
    function test_ZapOut_FrozenLegDeferred() public {
        vm.startPrank(bob);
        uint256 shares = zap.zapIn{value: 3 ether}(_splits(1 ether, 1 ether, 1 ether), _splits(0, 0, 0), 0);
        vm.stopPrank();

        frz.setFrozen(true);

        vm.startPrank(bob);
        metf.approve(address(zap), shares);
        uint256 out = zap.zapOut(shares, 1.9 ether); // nur 2 von 3 Beinen ergeben ETH
        vm.stopPrank();

        assertApproxEqRel(out, 2 ether, 1e15, "2 eth from healthy legs");
        uint256 owed = zap.deferredOwed(bob, address(frz));
        assertApproxEqRel(owed, 2000 ether, 1e15, "frz share recorded for bob");

        // Auftauen -> abholen.
        frz.setFrozen(false);
        vm.prank(bob);
        zap.collectDeferred(address(frz));
        assertApproxEqRel(frz.balanceOf(bob), 2000 ether, 1e15, "frz collected");
        assertEq(zap.deferredOwed(bob, address(frz)), 0, "owed cleared");
    }

    /// Slippage-Schutz global: zu hohe ETH-Erwartung fliegt raus.
    function test_ZapOut_SlippageReverts() public {
        vm.startPrank(bob);
        uint256 shares = zap.zapIn{value: 3 ether}(_splits(1 ether, 1 ether, 1 ether), _splits(0, 0, 0), 0);
        metf.approve(address(zap), shares);
        vm.expectRevert(ZapRouter.SlippageEthOut.selector);
        zap.zapOut(shares, 100 ether);
        vm.stopPrank();
    }

    /// SECURITY-REGRESSION (HIGH): Zwei Nutzer loesen bei eingefrorenem FRZ aus. Ihre
    /// aufgeschobenen Anteile duerfen sich NICHT vermischen — jeder bekommt exakt seinen
    /// Anteil, und ein zapOut DAZWISCHEN darf die fremde Reserve nicht mitverkaufen.
    function test_CrossUserDeferred_NoTheft() public {
        address carol = address(0xCA401);
        vm.deal(carol, 100 ether);

        // bob und carol kaufen je 3 ETH -> gleiche Shares
        vm.prank(bob);
        uint256 bobShares = zap.zapIn{value: 3 ether}(_splits(1 ether, 1 ether, 1 ether), _splits(0, 0, 0), 0);
        vm.prank(carol);
        uint256 carolShares = zap.zapIn{value: 3 ether}(_splits(1 ether, 1 ether, 1 ether), _splits(0, 0, 0), 0);

        // FRZ friert ein; beide loesen aus -> beide FRZ-Anteile werden aufgeschoben.
        frz.setFrozen(true);
        vm.startPrank(bob);
        metf.approve(address(zap), bobShares);
        zap.zapOut(bobShares, 0);
        vm.stopPrank();
        vm.startPrank(carol);
        metf.approve(address(zap), carolShares);
        zap.zapOut(carolShares, 0);
        vm.stopPrank();

        uint256 bobOwed = zap.deferredOwed(bob, address(frz));
        uint256 carolOwed = zap.deferredOwed(carol, address(frz));
        assertApproxEqRel(bobOwed, 2000 ether, 1e15, "bob owed");
        assertApproxEqRel(carolOwed, 2000 ether, 1e15, "carol owed");

        frz.setFrozen(false);

        // bob holt zuerst ab -> zieht den vollen Aggregat-Betrag in die Reserve, bekommt
        // aber NUR seinen Anteil. Carols Anteil bleibt geschuetzt in der Reserve.
        vm.prank(bob);
        zap.collectDeferred(address(frz));
        assertApproxEqRel(frz.balanceOf(bob), bobOwed, 1e15, "bob got exactly his share");

        // Ein weiterer Nutzer (bob) macht dazwischen einen neuen zapIn+zapOut — die
        // geparkte Carol-Reserve darf dabei NICHT abgegriffen werden.
        vm.startPrank(bob);
        uint256 s2 = zap.zapIn{value: 1 ether}(_splits(0.34 ether, 0.33 ether, 0.33 ether), _splits(0, 0, 0), 0);
        metf.approve(address(zap), s2);
        zap.zapOut(s2, 0);
        vm.stopPrank();

        // Carol kann ihren vollen Anteil trotzdem abholen.
        uint256 carolBefore = frz.balanceOf(carol);
        vm.prank(carol);
        zap.collectDeferred(address(frz));
        assertApproxEqRel(frz.balanceOf(carol) - carolBefore, carolOwed, 1e15, "carol got exactly her share");
        assertEq(zap.deferredInventory(address(frz)), 0, "reserve leer");
    }
}
