// SPDX-License-Identifier: MIT
pragma solidity 0.8.26;

import {IERC20} from "@openzeppelin/contracts/token/ERC20/IERC20.sol";
import {SafeERC20} from "@openzeppelin/contracts/token/ERC20/utils/SafeERC20.sol";
import {ReentrancyGuard} from "@openzeppelin/contracts/utils/ReentrancyGuard.sol";
import {ZapRouter} from "./ZapRouter.sol";
import {BasketVault} from "./BasketVault.sol";
import {METF} from "./METF.sol";

/// @title GenesisEscrow — das faire 72h-Startfenster
/// @notice Sammelt ETH-Einzahlungen fuer den Launch. Nach Fensterschluss kauft das
///         eingesammelte ETH den Startkorb in STUECKELN (TWAP-artig, Masterplan §3 —
///         ein einzelner Riesenkauf wuerde die Preise gegen die Einzahler treiben und
///         waere front-runnbar). Alle Einzahler erhalten mETF zum selben Durchschnittskurs.
///
/// @dev Vertrauens-Design (Review-Fixes eingebaut):
///      - Rueckzieh-Recht: Bis Fensterschluss kann jeder seine Einzahlung vollstaendig
///        zurueckholen. Der Betreiber kann eingezahltes ETH NIE abheben.
///      - Unterzeichnungs-Schutz: Wird das Mindestziel nicht erreicht, schaltet der
///        Escrow auf Refund — jeder holt sein ETH zurueck, Launch findet nicht statt.
///      - Verfalls-Schutz: Wird die Ausfuehrung nicht binnen EXECUTION_DEADLINE nach
///        Fensterschluss abgeschlossen (z. B. Betreiber verschwunden), schaltet der
///        Escrow ebenfalls auf Refund. Niemandes ETH kann im Contract altern.
///      - Ausfuehrung ist permissionless: Nach Fensterschluss kann JEDER die Tranchen
///        ausloesen; der Betreiber steuert nur die Split-Parameter pro Tranche
///        (Slippage-Schutz), nie den Geldfluss.
///
/// @dev ⚠️ UNGEPRUEFTER WORK-IN-PROGRESS. Kein Mainnet ohne Audit.
contract GenesisEscrow is ReentrancyGuard {
    using SafeERC20 for IERC20;

    ZapRouter public immutable zap;
    METF public immutable metf;
    uint256 public immutable windowEnd; // Fensterschluss (Einzahlen/Rueckziehen bis hier)
    uint256 public immutable minRaise; // Mindestziel, sonst Refund
    uint256 public immutable maxRaise; // Deckel (Pool-Tiefen-Rechnung, Masterplan §5)
    uint256 public immutable perWalletCap; // Fairness-Deckel pro Wallet
    uint256 public constant EXECUTION_DEADLINE = 7 days; // nach windowEnd
    uint256 public constant TRANCHE_COOLDOWN = 10 minutes; // Zeitstueckelung
    uint256 public constant MAX_TRANCHE_BPS = 2000; // max. 20 % des Topfes je Tranche

    uint256 public totalDeposited;
    uint256 public totalExecuted; // ETH, das bereits in Tranchen verkauft wurde
    uint256 public sharesBought; // insgesamt gemintete mETF
    uint256 public lastTrancheAt;
    bool public finalized;

    mapping(address => uint256) public deposits;
    mapping(address => bool) public claimed;

    event Deposited(address indexed user, uint256 amount);
    event Withdrawn(address indexed user, uint256 amount);
    event TrancheExecuted(uint256 ethIn, uint256 shares);
    event Finalized(uint256 totalEth, uint256 totalShares);
    event SharesClaimed(address indexed user, uint256 shares);
    event Refunded(address indexed user, uint256 amount);

    error WindowClosed();
    error WindowOpen();
    error CapExceeded();
    error NothingToDo();
    error RefundMode();
    error NotRefundMode();
    error AlreadyClaimed();

    constructor(address zap_, uint256 windowDuration, uint256 minRaise_, uint256 maxRaise_, uint256 perWalletCap_) {
        zap = ZapRouter(payable(zap_));
        metf = zap.metf();
        windowEnd = block.timestamp + windowDuration;
        minRaise = minRaise_;
        maxRaise = maxRaise_;
        perWalletCap = perWalletCap_;
    }

    receive() external payable {
        deposit();
    }

    // --- Fenster: einzahlen und zurueckziehen ---

    function deposit() public payable nonReentrant {
        if (block.timestamp >= windowEnd) revert WindowClosed();
        uint256 newUserTotal = deposits[msg.sender] + msg.value;
        if (newUserTotal > perWalletCap || totalDeposited + msg.value > maxRaise) revert CapExceeded();
        deposits[msg.sender] = newUserTotal;
        totalDeposited += msg.value;
        emit Deposited(msg.sender, msg.value);
    }

    /// @notice Bis Fensterschluss: Einzahlung ganz oder teilweise zurueckholen.
    function withdraw(uint256 amount) external nonReentrant {
        if (block.timestamp >= windowEnd) revert WindowClosed();
        deposits[msg.sender] -= amount; // underflow-revert bei zu viel
        totalDeposited -= amount;
        (bool ok,) = msg.sender.call{value: amount}("");
        require(ok, "eth send failed");
        emit Withdrawn(msg.sender, amount);
    }

    // --- Ausfuehrung: gestueckelt, permissionless ---

    /// @notice Verkauft eine Tranche des Topfes in den Markt (max. 20 %, mit Cooldown).
    ///         Kann nach Fensterschluss von JEDEM aufgerufen werden. Splits/Minima
    ///         kommen vom Aufrufer (wie beim ZapRouter) — der globale Schutz ist
    ///         minShares; eine boese Tranche kann den Topf nicht leeren, nur der
    ///         Slippage-Schutz einer Tranche versagen (gedeckelt durch MAX_TRANCHE_BPS).
    function executeTranche(
        uint256 ethAmount,
        uint256[] calldata ethSplits,
        uint256[] calldata minTokenOut,
        uint256 minShares
    ) external nonReentrant {
        if (block.timestamp < windowEnd) revert WindowOpen();
        if (isRefundMode()) revert RefundMode();
        if (finalized) revert NothingToDo();
        if (block.timestamp < lastTrancheAt + TRANCHE_COOLDOWN) revert WindowOpen();
        uint256 remaining = totalDeposited - totalExecuted;
        uint256 maxTranche = (totalDeposited * MAX_TRANCHE_BPS) / 10_000;
        require(ethAmount > 0 && ethAmount <= remaining && ethAmount <= maxTranche, "bad tranche");

        lastTrancheAt = block.timestamp;
        totalExecuted += ethAmount;
        uint256 shares = zap.zapIn{value: ethAmount}(ethSplits, minTokenOut, minShares);
        sharesBought += shares;
        emit TrancheExecuted(ethAmount, shares);

        if (totalExecuted == totalDeposited) {
            finalized = true;
            emit Finalized(totalDeposited, sharesBought);
        }
    }

    // --- Abholen ---

    /// @notice Nach vollstaendiger Ausfuehrung: mETF anteilig abholen.
    function claimShares() external nonReentrant {
        if (!finalized) revert NothingToDo();
        if (claimed[msg.sender]) revert AlreadyClaimed();
        claimed[msg.sender] = true;
        uint256 shares = (sharesBought * deposits[msg.sender]) / totalDeposited;
        require(shares > 0, "nothing");
        IERC20(address(metf)).safeTransfer(msg.sender, shares);
        emit SharesClaimed(msg.sender, shares);
    }

    /// @notice Refund-Modus: Mindestziel verfehlt ODER Ausfuehrung nicht rechtzeitig
    ///         abgeschlossen. Dann holt jeder sein (nicht ausgefuehrtes) ETH zurueck.
    function isRefundMode() public view returns (bool) {
        if (block.timestamp < windowEnd) return false;
        if (totalDeposited < minRaise) return true;
        if (!finalized && block.timestamp > windowEnd + EXECUTION_DEADLINE) return true;
        return false;
    }

    /// @notice Im Refund-Modus: eingezahltes ETH zurueckholen (anteilig, falls schon
    ///         Tranchen liefen — dann gibt es zusaetzlich die anteiligen mETF).
    function refund() external nonReentrant {
        if (!isRefundMode()) revert NotRefundMode();
        if (claimed[msg.sender]) revert AlreadyClaimed();
        claimed[msg.sender] = true;

        uint256 userDeposit = deposits[msg.sender];
        require(userDeposit > 0, "nothing");
        // Nicht ausgefuehrter ETH-Anteil zurueck ...
        uint256 ethBack = (userDeposit * (totalDeposited - totalExecuted)) / totalDeposited;
        // ... plus anteilige mETF aus bereits gelaufenen Tranchen.
        uint256 shares = (sharesBought * userDeposit) / totalDeposited;

        if (shares > 0) IERC20(address(metf)).safeTransfer(msg.sender, shares);
        if (ethBack > 0) {
            (bool ok,) = msg.sender.call{value: ethBack}("");
            require(ok, "eth send failed");
        }
        emit Refunded(msg.sender, ethBack);
    }
}
