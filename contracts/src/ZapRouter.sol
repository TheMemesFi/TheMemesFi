// SPDX-License-Identifier: MIT
pragma solidity 0.8.26;

import {IERC20} from "@openzeppelin/contracts/token/ERC20/IERC20.sol";
import {SafeERC20} from "@openzeppelin/contracts/token/ERC20/utils/SafeERC20.sol";
import {ReentrancyGuard} from "@openzeppelin/contracts/utils/ReentrancyGuard.sol";
import {Ownable} from "@openzeppelin/contracts/access/Ownable.sol";
import {BasketVault} from "./BasketVault.sol";
import {METF} from "./METF.sol";

/// @dev Uniswap v3 SwapRouter02 (Variante OHNE deadline im Param-Struct).
interface IV3SwapRouter {
    struct ExactInputSingleParams {
        address tokenIn;
        address tokenOut;
        uint24 fee;
        address recipient;
        uint256 amountIn;
        uint256 amountOutMinimum;
        uint160 sqrtPriceLimitX96;
    }

    function exactInputSingle(ExactInputSingleParams calldata params)
        external
        payable
        returns (uint256 amountOut);
}

/// @dev Uniswap v2 Router02 (nur die zwei benoetigten Funktionen).
interface IV2Router {
    function swapExactETHForTokens(uint256 amountOutMin, address[] calldata path, address to, uint256 deadline)
        external
        payable
        returns (uint256[] memory amounts);

    function swapExactTokensForTokens(
        uint256 amountIn,
        uint256 amountOutMin,
        address[] calldata path,
        address to,
        uint256 deadline
    ) external returns (uint256[] memory amounts);
}

interface IWETH9 is IERC20 {
    function deposit() external payable;
    function withdraw(uint256) external;
}

/// @title ZapRouter — der Ein-Klick-Kauf (Phase 0)
/// @notice Macht aus "man muss alle 5 Coins besitzen" den Komfort "ETH rein, mETF raus":
///         zapIn kauft in EINER Transaktion alle Korb-Coins (Uniswap v2/v3 — die realen
///         Pool-Typen der Chain) und mintet mETF direkt an den Kaeufer. zapOut ist der
///         Rueckweg: mETF einloesen, alle Coins verkaufen, ETH an den Nutzer.
///
/// @dev Vertrauens-Design: Der Router VERWAHRT NIE Nutzergelder zwischen Transaktionen —
///      er ist reine Durchleitung innerhalb einer Tx. Der Owner kann nur Handelsrouten
///      konfigurieren (welcher Pool, welche Fee-Stufe), niemals auf Bestaende zugreifen.
///      Wer dem Router nicht traut, kann den Vault jederzeit direkt benutzen — der Router
///      ist Komfort, nicht Pflicht.
///
/// @dev Slippage-Ehrlichkeit (Masterplan §2): Caller uebergibt pro Bein ein Minimum und
///      global minShares/minEthOut. Das Frontend zeigt alle Kosten als eine Zahl VOR dem
///      Kauf; die ETH-Aufteilung pro Bein berechnet das Frontend (Quoter) und uebergibt
///      sie explizit — der Contract bleibt bewusst dumm und pruefbar.
///
/// @dev ⚠️ UNGEPRUEFTER WORK-IN-PROGRESS. Kein Mainnet ohne Audit.
contract ZapRouter is ReentrancyGuard, Ownable {
    using SafeERC20 for IERC20;

    enum Venue {
        NONE,
        V2,
        V3
    }

    struct Route {
        Venue venue;
        uint24 v3Fee; // nur fuer V3 relevant (500 / 3000 / 10000)
    }

    BasketVault public immutable vault;
    METF public immutable metf;
    IV3SwapRouter public immutable v3Router;
    IV2Router public immutable v2Router;
    IWETH9 public immutable weth;

    /// @notice Handelsroute je Korb-Coin. Owner-konfigurierbar (Komfort-Ebene, kein Custody).
    mapping(address => Route) public routes;

    /// @notice Beim zapOut aufgeschobene Coin-Ansprueche (eingefrorener Konstituent):
    ///         Nutzer => Token => Menge. Abholbar via collectDeferred, sobald der Coin
    ///         wieder transferierbar ist.
    mapping(address => mapping(address => uint256)) public deferredOwed;

    /// @notice Coins, die der Router aktuell FUER aufgeschobene Ansprueche verwahrt (via
    ///         collectDeferred aus dem Vault gezogen, aber noch nicht an alle Nutzer
    ///         ausgezahlt). Diese Bestaende werden von zapIn/zapOut NIE mitverkauft/verschickt —
    ///         sonst koennte ein Nutzer den geparkten Anteil eines anderen abgreifen
    ///         (Security-Fix). Reserve, die vom "der Router verwahrt sonst nichts"-Prinzip
    ///         ausgenommen ist.
    mapping(address => uint256) public deferredInventory;

    event ZappedIn(address indexed user, uint256 ethIn, uint256 shares);
    event ZappedOut(address indexed user, uint256 shares, uint256 ethOut);
    event RouteSet(address indexed token, Venue venue, uint24 v3Fee);
    event DeferredRecorded(address indexed user, address indexed token, uint256 amount);
    event DeferredCollected(address indexed user, address indexed token, uint256 amount);

    error BadSplit();
    error NoRoute();
    error SlippageEthOut();
    error NothingDeferred();

    constructor(address vault_, address v3Router_, address v2Router_, address weth_, address owner_)
        Ownable(owner_)
    {
        vault = BasketVault(vault_);
        metf = METF(vault.metf());
        v3Router = IV3SwapRouter(v3Router_);
        v2Router = IV2Router(v2Router_);
        weth = IWETH9(weth_);
    }

    receive() external payable {} // WETH-Unwrap + v2-Router-Rueckzahlungen

    // --- Konfiguration (Owner; betrifft nur den Handelsweg, nie Bestaende) ---

    function setRoute(address token, Venue venue, uint24 v3Fee) external onlyOwner {
        routes[token] = Route(venue, v3Fee);
        emit RouteSet(token, venue, v3Fee);
    }

    // --- Kaufen: ETH rein, mETF raus ---

    /// @param ethSplits ETH-Betrag je Korb-Coin (Summe muss msg.value sein; vom Frontend
    ///        anhand der aktuellen Vault-Verhaeltnisse berechnet).
    /// @param minTokenOut Slippage-Minimum je Bein.
    /// @param minShares globales Minimum an mETF, sonst revert.
    function zapIn(uint256[] calldata ethSplits, uint256[] calldata minTokenOut, uint256 minShares)
        external
        payable
        nonReentrant
        returns (uint256 shares)
    {
        address[] memory tokens = vault.basket();
        uint256 n = tokens.length;
        if (ethSplits.length != n || minTokenOut.length != n) revert BadSplit();

        uint256 total;
        uint256[] memory received = new uint256[](n);
        for (uint256 i; i < n; ++i) {
            total += ethSplits[i];
            received[i] = _swapEthForToken(tokens[i], ethSplits[i], minTokenOut[i]);
            IERC20(tokens[i]).forceApprove(address(vault), received[i]);
        }
        if (total != msg.value) revert BadSplit();

        shares = vault.mint(received, minShares, msg.sender);

        // Vault-Refunds (nicht-bindende Beine) an den Nutzer durchreichen — aber NUR das,
        // was ueber der deferred-Reserve liegt (fremd verwahrte Coins nie mitverschicken).
        for (uint256 i; i < n; ++i) {
            uint256 free = IERC20(tokens[i]).balanceOf(address(this)) - deferredInventory[tokens[i]];
            if (free > 0) IERC20(tokens[i]).safeTransfer(msg.sender, free);
        }
        // KEIN Voll-Balance-ETH-Refund mehr: die Swaps verbrauchen exakt ethSplits (Summe =
        // msg.value), es bleibt kein ETH-Rest. Ein Voll-Balance-Push war per 1-Wei-Spende
        // front-runbar und konnte die Genesis-Ausfuehrung blockieren (Security-Fix).
        emit ZappedIn(msg.sender, msg.value, shares);
    }

    // --- Verkaufen: mETF rein, ETH raus ---

    /// @param shares einzuloesende mETF (Nutzer muss dem Router Approval geben).
    /// @param minEthOut globales Minimum an ETH, sonst revert.
    /// @dev Faellt ein Korb-Coin waehrend des Einloesens aus (eingefroren), wird sein
    ///      Anteil als deferredOwed[nutzer][coin] festgehalten und ist spaeter via
    ///      collectDeferred abholbar — der Rest wird normal zu ETH verkauft.
    function zapOut(uint256 shares, uint256 minEthOut) external nonReentrant returns (uint256 ethOut) {
        address[] memory tokens = vault.basket();
        uint256 n = tokens.length;

        IERC20(address(metf)).safeTransferFrom(msg.sender, address(this), shares);

        // Bestaende VOR dem Redeem merken (Coin-Claims + Token-Balances + WETH), damit wir
        // ausschliesslich das verarbeiten, was DIESER Aufruf erzeugt — und die deferred-
        // Reserve anderer Nutzer nie mitverkaufen (Security-Fix).
        uint256[] memory claimBefore = new uint256[](n);
        uint256[] memory balBefore = new uint256[](n);
        for (uint256 i; i < n; ++i) {
            claimBefore[i] = vault.claimable(address(this), tokens[i]);
            balBefore[i] = IERC20(tokens[i]).balanceOf(address(this));
        }
        uint256 wethBefore = weth.balanceOf(address(this));

        uint256[] memory zeros = new uint256[](n);
        vault.redeem(shares, zeros, address(this));

        for (uint256 i; i < n; ++i) {
            // Aufgeschobene Beine dem Nutzer gutschreiben (bleibt im Vault reserviert).
            uint256 deferredDelta = vault.claimable(address(this), tokens[i]) - claimBefore[i];
            if (deferredDelta > 0) {
                deferredOwed[msg.sender][tokens[i]] += deferredDelta;
                emit DeferredRecorded(msg.sender, tokens[i], deferredDelta);
            }
            // NUR den in diesem Aufruf zugeflossenen Betrag verkaufen (Delta), nicht die
            // gesamte Balance (die fremde deferred-Reserve enthalten kann).
            uint256 gained = IERC20(tokens[i]).balanceOf(address(this)) - balBefore[i];
            if (gained > 0) _swapTokenForWeth(tokens[i], gained);
        }

        // Nur das in diesem Aufruf erzeugte WETH auszahlen.
        uint256 wethGained = weth.balanceOf(address(this)) - wethBefore;
        weth.withdraw(wethGained);
        ethOut = wethGained;
        if (ethOut < minEthOut) revert SlippageEthOut();

        (bool ok,) = msg.sender.call{value: ethOut}("");
        require(ok, "eth send failed");
        emit ZappedOut(msg.sender, shares, ethOut);
    }

    /// @notice Holt einen beim zapOut aufgeschobenen Coin-Anteil ab (z. B. nach Auftauen).
    ///         Liefert die Coins selbst — verkaufen kann der Nutzer sie dann frei.
    function collectDeferred(address token) external nonReentrant {
        uint256 owed = deferredOwed[msg.sender][token];
        if (owed == 0) revert NothingDeferred();

        // Der Vault-Anspruch des Routers aggregiert die aufgeschobenen Anteile ALLER Nutzer.
        // Beim ersten Abholen ziehen wir den vollen Aggregat-Betrag in die deferred-Reserve;
        // ausgezahlt wird pro Nutzer aber NUR sein eigener owed-Betrag (Security-Fix gegen
        // Ueber-Bezug + Diebstahl fremder Anteile).
        // Checks-Effects-Interactions: erst alle Zustandsaenderungen, dann externe Calls.
        uint256 vaultClaim = vault.claimable(address(this), token);
        uint256 newInventory = deferredInventory[token] + vaultClaim;
        require(newInventory >= owed, "not claimable yet");

        deferredOwed[msg.sender][token] = 0; // effect
        deferredInventory[token] = newInventory - owed; // effect

        if (vaultClaim > 0) vault.claim(token); // interaction (eigener Vault)
        IERC20(token).safeTransfer(msg.sender, owed); // interaction
        emit DeferredCollected(msg.sender, token, owed);
    }

    // --- Intern: Handelsbeine ---

    function _swapEthForToken(address token, uint256 ethIn, uint256 minOut) internal returns (uint256 out) {
        Route memory r = routes[token];
        if (r.venue == Venue.V3) {
            out = v3Router.exactInputSingle{value: ethIn}(
                IV3SwapRouter.ExactInputSingleParams({
                    tokenIn: address(weth),
                    tokenOut: token,
                    fee: r.v3Fee,
                    recipient: address(this),
                    amountIn: ethIn,
                    amountOutMinimum: minOut,
                    sqrtPriceLimitX96: 0
                })
            );
        } else if (r.venue == Venue.V2) {
            address[] memory path = new address[](2);
            path[0] = address(weth);
            path[1] = token;
            uint256[] memory amounts =
                v2Router.swapExactETHForTokens{value: ethIn}(minOut, path, address(this), block.timestamp);
            out = amounts[amounts.length - 1];
        } else {
            revert NoRoute();
        }
    }

    function _swapTokenForWeth(address token, uint256 amountIn) internal {
        Route memory r = routes[token];
        if (r.venue == Venue.V3) {
            IERC20(token).forceApprove(address(v3Router), amountIn);
            v3Router.exactInputSingle(
                IV3SwapRouter.ExactInputSingleParams({
                    tokenIn: token,
                    tokenOut: address(weth),
                    fee: r.v3Fee,
                    recipient: address(this),
                    amountIn: amountIn,
                    amountOutMinimum: 0, // globaler Schutz via minEthOut in zapOut
                    sqrtPriceLimitX96: 0
                })
            );
        } else if (r.venue == Venue.V2) {
            IERC20(token).forceApprove(address(v2Router), amountIn);
            address[] memory path = new address[](2);
            path[0] = token;
            path[1] = address(weth);
            v2Router.swapExactTokensForTokens(amountIn, 0, path, address(this), block.timestamp);
        } else {
            revert NoRoute();
        }
    }
}
