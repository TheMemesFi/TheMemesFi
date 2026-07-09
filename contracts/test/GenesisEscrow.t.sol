// SPDX-License-Identifier: MIT
pragma solidity 0.8.26;

import {Test} from "forge-std/Test.sol";
import {BasketVault} from "../src/BasketVault.sol";
import {METF} from "../src/METF.sol";
import {ZapRouter} from "../src/ZapRouter.sol";
import {GenesisEscrow} from "../src/GenesisEscrow.sol";
import {MockCoin2, FreezableCoin2, MockWETH, MockDex} from "./ZapRouter.t.sol";

contract GenesisEscrowTest is Test {
    BasketVault vault;
    METF metf;
    ZapRouter zap;
    GenesisEscrow gen;
    MockWETH weth;
    MockDex dex;
    MockCoin2 cashcat;
    MockCoin2 arrow;

    address alice = address(0xA11CE);
    address bob = address(0xB0B);
    address carol = address(0xCA401);

    function setUp() public {
        vault = new BasketVault(address(this));
        metf = new METF("Meme Index", "mETF", address(vault));
        weth = new MockWETH();
        dex = new MockDex(weth);
        vm.deal(address(dex), 10_000 ether);

        cashcat = new MockCoin2("CashCat", "CASHCAT");
        arrow = new MockCoin2("Arrow", "ARROW");
        address[] memory t = new address[](2);
        t[0] = address(cashcat);
        t[1] = address(arrow);
        vault.initBasket(t);
        vault.setToken(address(metf));

        zap = new ZapRouter(address(vault), address(dex), address(dex), address(weth), address(this));
        zap.setRoute(address(cashcat), ZapRouter.Venue.V3, 10000);
        zap.setRoute(address(arrow), ZapRouter.Venue.V2, 0);
        dex.setRate(address(cashcat), 1000 ether);
        dex.setRate(address(arrow), 1000 ether);

        // Vault bootstrappen (1:1-Verhaeltnis)
        cashcat.mint(address(this), 100 ether);
        arrow.mint(address(this), 100 ether);
        cashcat.approve(address(vault), type(uint256).max);
        arrow.approve(address(vault), type(uint256).max);
        uint256[] memory boot = new uint256[](2);
        boot[0] = 100 ether; boot[1] = 100 ether;
        vault.mint(boot, 0, address(this));

        // Fenster: 72h, min 1 ETH, max 100 ETH, 2 ETH pro Wallet; Operator = dieser Test.
        gen = new GenesisEscrow(address(zap), address(this), 72 hours, 1 ether, 100 ether, 2 ether);

        vm.deal(alice, 10 ether);
        vm.deal(bob, 10 ether);
        vm.deal(carol, 10 ether);
    }

    function _sp(uint256 a, uint256 b) internal pure returns (uint256[] memory m) {
        m = new uint256[](2);
        m[0] = a; m[1] = b;
    }

    function _executeAll() internal {
        // 20%-Tranchen mit Cooldown, bis alles ausgefuehrt ist.
        while (!gen.finalized()) {
            uint256 remaining = gen.totalDeposited() - gen.totalExecuted();
            uint256 maxT = (gen.totalDeposited() * 2000) / 10_000;
            uint256 amt = remaining < maxT ? remaining : maxT;
            gen.executeTranche(amt, _sp(amt / 2, amt - amt / 2), _sp(0, 0), 0);
            vm.warp(block.timestamp + 11 minutes);
        }
    }

    /// Happy Path: einzahlen -> Fenster zu -> Tranchen -> alle claimen zum selben Kurs.
    function test_FullGenesisFlow() public {
        vm.prank(alice); gen.deposit{value: 2 ether}();
        vm.prank(bob); gen.deposit{value: 1 ether}();

        vm.warp(block.timestamp + 72 hours + 1);
        _executeAll();

        vm.prank(alice); gen.claimShares();
        vm.prank(bob); gen.claimShares();

        uint256 a = metf.balanceOf(alice);
        uint256 b = metf.balanceOf(bob);
        assertGt(a, 0, "alice shares");
        // Alice hat doppelt eingezahlt -> exakt doppelte Shares (selber Kurs fuer alle).
        assertApproxEqAbs(a, b * 2, 2, "same price for everyone");
        assertEq(address(gen).balance, 0, "escrow empty");
    }

    /// Wallet-Cap und Gesamt-Deckel greifen.
    function test_Caps() public {
        vm.prank(alice);
        vm.expectRevert(GenesisEscrow.CapExceeded.selector);
        gen.deposit{value: 3 ether}();
    }

    /// Rueckzieh-Recht bis Fensterschluss.
    function test_WithdrawDuringWindow() public {
        vm.startPrank(alice);
        gen.deposit{value: 2 ether}();
        gen.withdraw(2 ether);
        vm.stopPrank();
        assertEq(gen.totalDeposited(), 0, "all withdrawn");
        assertEq(alice.balance, 10 ether, "eth back");
    }

    /// Mindestziel verfehlt -> Refund-Modus, jeder holt sein ETH zurueck.
    function test_RefundWhenMinRaiseMissed() public {
        vm.prank(alice); gen.deposit{value: 0.5 ether}(); // min ist 1 ETH

        vm.warp(block.timestamp + 72 hours + 1);
        assertTrue(gen.isRefundMode(), "refund mode");

        vm.prank(alice); gen.refund();
        assertEq(alice.balance, 10 ether, "full refund");

        // Tranchen sind im Refund-Modus blockiert.
        vm.expectRevert(GenesisEscrow.RefundMode.selector);
        gen.executeTranche(0.1 ether, _sp(0.05 ether, 0.05 ether), _sp(0, 0), 0);
    }

    /// Betreiber verschwunden (keine Ausfuehrung binnen Frist) -> Refund-Modus.
    function test_RefundWhenExecutionStalls() public {
        vm.prank(alice); gen.deposit{value: 2 ether}();

        vm.warp(block.timestamp + 72 hours + 7 days + 1);
        assertTrue(gen.isRefundMode(), "stall -> refund");
        vm.prank(alice); gen.refund();
        assertEq(alice.balance, 10 ether, "eth back after stall");
    }

    /// Tranchen-Disziplin: max 20 % und Cooldown.
    function test_TrancheLimits() public {
        vm.prank(alice); gen.deposit{value: 2 ether}();
        vm.warp(block.timestamp + 72 hours + 1);

        vm.expectRevert("bad tranche");
        gen.executeTranche(1 ether, _sp(0.5 ether, 0.5 ether), _sp(0, 0), 0); // > 20%

        gen.executeTranche(0.4 ether, _sp(0.2 ether, 0.2 ether), _sp(0, 0), 0);
        vm.expectRevert(GenesisEscrow.WindowOpen.selector); // Cooldown aktiv
        gen.executeTranche(0.4 ether, _sp(0.2 ether, 0.2 ether), _sp(0, 0), 0);
    }

    /// Doppel-Claim unmoeglich.
    function test_NoDoubleClaim() public {
        vm.prank(alice); gen.deposit{value: 2 ether}();
        vm.warp(block.timestamp + 72 hours + 1);
        _executeAll();

        vm.startPrank(alice);
        gen.claimShares();
        vm.expectRevert(GenesisEscrow.AlreadyClaimed.selector);
        gen.claimShares();
        vm.stopPrank();
    }

    /// Branch-Coverage: diverse Fehlerpfade.
    function test_Reverts_Branches() public {
        // Deckel: > maxRaise (100 ETH) fliegt raus
        vm.deal(alice, 200 ether);
        vm.prank(alice);
        vm.expectRevert(GenesisEscrow.CapExceeded.selector);
        gen.deposit{value: 3 ether}(); // > perWalletCap (2 ETH)

        // Withdraw nach Fensterschluss revertet
        vm.prank(alice); gen.deposit{value: 1 ether}();
        vm.warp(block.timestamp + 72 hours + 1);
        vm.prank(alice);
        vm.expectRevert(GenesisEscrow.WindowClosed.selector);
        gen.withdraw(1 ether);

        // claimShares vor finalize revertet (NothingToDo)
        vm.prank(alice);
        vm.expectRevert(GenesisEscrow.NothingToDo.selector);
        gen.claimShares();

        // refund ausserhalb Refund-Modus revertet (min erreicht, noch nicht ueberfaellig)
        vm.prank(alice);
        vm.expectRevert(GenesisEscrow.NotRefundMode.selector);
        gen.refund();

        // Tranche zu gross (> 20 %) und zu klein (< 2 %, kein Rest)
        vm.expectRevert("bad tranche");
        gen.executeTranche(1 ether, _sp(0.5 ether, 0.5 ether), _sp(0, 0), 0);
        vm.expectRevert("tranche too small");
        gen.executeTranche(0.001 ether, _sp(0.0005 ether, 0.0005 ether), _sp(0, 0), 0);
    }

    /// Branch-Coverage: rescueStrayToken nur Operator, mETF gesperrt, erst nach Abschluss.
    function test_RescueStrayToken_Guards() public {
        vm.prank(alice); gen.deposit{value: 1 ether}();
        // waehrend aktiv (vor Fensterschluss): revert "noch aktiv"
        vm.expectRevert("noch aktiv");
        gen.rescueStrayToken(address(cashcat), address(this));
        // Fremder: OnlyOperator
        vm.prank(bob);
        vm.expectRevert(GenesisEscrow.OnlyOperator.selector);
        gen.rescueStrayToken(address(cashcat), bob);
        // mETF ist gesperrt
        vm.warp(block.timestamp + 72 hours + 7 days + 1); // Refund-Modus (min verfehlt? 1<1 nein -> ueberfaellig)
        vm.expectRevert("metf gesperrt");
        gen.rescueStrayToken(address(metf), address(this));
    }

    /// SECURITY-REGRESSION (HIGH): executeTranche ist NUR fuer den Operator — ein Fremder
    /// kann keine Tranche mit Null-Slippage self-sandwichen.
    function test_ExecuteTranche_OnlyOperator() public {
        vm.prank(alice); gen.deposit{value: 2 ether}();
        vm.warp(block.timestamp + 72 hours + 1);
        vm.prank(bob); // bob ist nicht der Operator
        vm.expectRevert(GenesisEscrow.OnlyOperator.selector);
        gen.executeTranche(0.4 ether, _sp(0.2 ether, 0.2 ether), _sp(0, 0), 0);
    }
}
