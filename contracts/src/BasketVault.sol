// SPDX-License-Identifier: MIT
pragma solidity 0.8.26;

import {IERC20} from "@openzeppelin/contracts/token/ERC20/IERC20.sol";
import {SafeERC20} from "@openzeppelin/contracts/token/ERC20/utils/SafeERC20.sol";
import {ReentrancyGuard} from "@openzeppelin/contracts/utils/ReentrancyGuard.sol";
import {Ownable} from "@openzeppelin/contracts/access/Ownable.sol";
import {METF} from "./METF.sol";

/// @title BasketVault — der Tresor (Phase 0)
/// @notice Hält einen FESTEN Korb aus Memecoins und ist die Buchhaltung hinter dem METF-Token.
///         Phase 0 bewusst OHNE Rotation, OHNE NAV-abhängige Logik, OHNE Manager-Ermessen —
///         das ist die rechtlich sauberste Form (siehe MASTERPLAN.md §5, §7) und die
///         auditierbare Basis. Rotation/Fee-Automatik kommen erst in Phase 1 / v2.
///
/// @dev Mechanik = In-Kind (wie echte ETFs): Man zahlt den Korb anteilig ein und bekommt
///      Anteile; man brennt Anteile und bekommt den Korb anteilig zurück. KEIN Oracle nötig —
///      der Wert eines Anteils IST der anteilige Korb. Der ZapRouter (separater Contract)
///      macht daraus den "mit ETH in einem Klick"-Komfort; der Vault selbst kennt kein ETH.
///
/// @dev Sicherheitsmaßnahmen aus dem Review (MASTERPLAN.md §4):
///      - Virtual/Dead Shares gegen den First-Depositor-Inflationsangriff.
///      - balanceOf-Delta-Messung: es zählt, was WIRKLICH ankommt (Fee-on-Transfer-Schutz).
///      - try/catch beim Einlösen + Claim-Registry: ein eingefrorener Coin blockiert nicht
///        alle anderen; der übersprungene Anteil wird als abrufbarer Anspruch gutgeschrieben.
///      - Quarantäne = nur Einzahlungs-Freeze (KEIN Zwangsverkauf).
///      - Circuit Breaker: Not-Pause für Mint/Redeem.
///
/// @dev ⚠️ UNGEPRÜFTER WORK-IN-PROGRESS. Nicht auf Mainnet, nicht mit echtem Geld, bis auditiert.
contract BasketVault is ReentrancyGuard, Ownable {
    using SafeERC20 for IERC20;

    // --- Konstanten ---

    /// @notice Beim ersten Mint dauerhaft an 0xdead gesperrte Anteile (First-Depositor-Schutz).
    uint256 public constant DEAD_SHARES = 1e3;
    /// @notice Anteile, die der Bootstrap-Einzahler beim allerersten Mint erhält (setzt die
    ///         Start-"Coins pro Anteil"). Rein rechnerischer Startwert.
    uint256 public constant INITIAL_SHARES = 1e18;

    // --- Zustand ---

    METF public metf; // der Token; einmalig via setToken gesetzt
    address[] public tokens; // die Korb-Coins (fest in Phase 0)
    mapping(address => bool) public isToken;

    /// @notice Eingefrorene Coins: kein neuer Mint darf sie verlangen. Redeem liefert sie weiter.
    mapping(address => bool) public quarantined;
    /// @notice Not-Aus für Einzahlungen (unbegrenzt möglich — blockiert nie den Ausstieg).
    bool public mintPaused;
    /// @notice Not-Aus für den Ausstieg: NUR zeitlich begrenzt (Exploit-Reaktion) und läuft
    ///         automatisch ab. Konstruktionsziel: Der Betreiber kann Nutzer nie dauerhaft
    ///         von ihrem Geld trennen — jede Redeem-Pause endet von selbst, UND zwischen
    ///         zwei Pausen liegt ein garantiertes offenes Fenster (Pausen sind nicht
    ///         verkettbar). Maximale zusammenhängende Sperre daher wirklich MAX_REDEEM_PAUSE.
    uint64 public redeemPausedUntil;
    /// @notice Frühester Zeitpunkt, ab dem eine NEUE Redeem-Pause gesetzt werden darf.
    ///         Nach jeder Pause = Pausenende + REDEEM_OPEN_WINDOW (Ausstieg muss offen sein).
    uint64 public redeemPauseCooldownEnd;
    uint64 public constant MAX_REDEEM_PAUSE = 7 days;
    uint64 public constant REDEEM_OPEN_WINDOW = 7 days;

    /// @notice Für einen fehlgeschlagenen Redeem-Transfer gutgeschriebener Anspruch: user => token => Menge.
    mapping(address => mapping(address => uint256)) public claimable;
    /// @notice Für Claims reservierte Token — zählen NICHT mehr als Deckung der übrigen Halter.
    mapping(address => uint256) public reserved;

    // --- Events ---

    event Minted(address indexed to, uint256 shares, uint256[] amounts);
    event Redeemed(address indexed from, uint256 shares, uint256[] amounts);
    event RedeemLegDeferred(address indexed user, address indexed token, uint256 amount);
    event Claimed(address indexed user, address indexed token, uint256 amount);
    event Quarantined(address indexed token, bool status);
    event MintPausedSet(bool status);
    event RedeemPaused(uint64 until);

    error AlreadyInit();
    error NotInit();
    error Paused();
    error BadArrayLength();
    error ZeroShares();
    error SlippageShares();
    error SlippageAmount();
    error NothingToClaim();

    constructor(address owner_) Ownable(owner_) {}

    // --- Einmalige Einrichtung (nur Owner, vor dem Start) ---

    /// @notice Setzt den festen Korb. Nur einmal möglich.
    function initBasket(address[] calldata tokens_) external onlyOwner {
        if (tokens.length != 0) revert AlreadyInit();
        if (tokens_.length == 0) revert BadArrayLength();
        for (uint256 i; i < tokens_.length; ++i) {
            address t = tokens_[i];
            require(t != address(0) && !isToken[t], "bad token");
            isToken[t] = true;
            tokens.push(t);
        }
    }

    /// @notice Verknüpft den METF-Token. Nur einmal möglich.
    function setToken(address metf_) external onlyOwner {
        if (address(metf) != address(0)) revert AlreadyInit();
        require(metf_ != address(0), "metf=0");
        metf = METF(metf_);
    }

    // --- Kernmechanik: Mint (Korb rein → Anteile) ---

    /// @notice Zahlt den Korb anteilig ein und erhält METF-Anteile.
    /// @param maxAmounts Obergrenzen, die der Contract je Coin einziehen darf (msg.sender muss
    ///        sie vorher approven). Gemintet wird nach dem WIRKLICH angekommenen Betrag.
    /// @param minShares Slippage-Schutz: mindestens so viele Anteile, sonst revert.
    /// @dev Erster Mint (Bootstrap): zieht maxAmounts als Startkorb ein, sperrt DEAD_SHARES an
    ///      0xdead und gibt INITIAL_SHARES - DEAD_SHARES an den Einzahler. Danach: Anteile =
    ///      totalSupply * min_i(deltaEingang_i / freierBestand_i). Der limitierende Coin bindet.
    function mint(uint256[] calldata maxAmounts, uint256 minShares, address to)
        external
        nonReentrant
        returns (uint256 shares)
    {
        if (mintPaused) revert Paused();
        uint256 n = tokens.length;
        if (n == 0 || address(metf) == address(0)) revert NotInit();
        if (maxAmounts.length != n) revert BadArrayLength();

        uint256 supply = metf.totalSupply();
        uint256[] memory received = new uint256[](n);

        if (supply == 0) {
            // Bootstrap NUR durch den Owner (Multisig): verhindert, dass ein Angreifer
            // im Zeitfenster vor dem Launch den Vault mit manipulierten Start-Ratios
            // seedet (First-Depositor-/Inflation-Angriff). Der Launch-Ablauf bootstrappt
            // über den Owner, danach minten Router/Escrow ganz normal.
            require(msg.sender == owner(), "bootstrap: owner only");
            // Bootstrap: kompletten angebotenen Korb als Startbestand einziehen.
            for (uint256 i; i < n; ++i) {
                if (quarantined[tokens[i]]) revert Paused();
                received[i] = _pull(tokens[i], msg.sender, maxAmounts[i]);
                require(received[i] > 0, "zero deposit");
            }
            metf.mint(address(0xdead), DEAD_SHARES);
            shares = INITIAL_SHARES - DEAD_SHARES;
        } else {
            // Folge-Mint: bindenden (kleinsten) Anteil über alle Coins finden.
            // Zuerst alles einziehen (Delta-Messung), dann Anteile nach min-Verhältnis.
            uint256 minRatio = type(uint256).max; // skaliert mit 1e18
            uint256[] memory freeBefore = new uint256[](n);
            for (uint256 i; i < n; ++i) {
                address t = tokens[i];
                if (quarantined[t]) revert Paused(); // Freeze: kein Mint verlangt Quarantäne-Coins
                freeBefore[i] = _freeBalance(t);
                require(freeBefore[i] > 0, "empty leg");
                received[i] = _pull(t, msg.sender, maxAmounts[i]);
                uint256 ratio = (received[i] * 1e18) / freeBefore[i];
                if (ratio < minRatio) minRatio = ratio;
            }
            // Überschuss der nicht-bindenden Coins zurückgeben — Einzahler spenden
            // nichts unbemerkt an den Tresor (Review-Fix "Toleranzband").
            for (uint256 i; i < n; ++i) {
                uint256 needed = (freeBefore[i] * minRatio) / 1e18;
                uint256 excess = received[i] - needed;
                if (excess > 0) {
                    received[i] = needed;
                    IERC20(tokens[i]).safeTransfer(msg.sender, excess);
                }
            }
            shares = (supply * minRatio) / 1e18;
        }

        if (shares == 0) revert ZeroShares();
        if (shares < minShares) revert SlippageShares();
        metf.mint(to, shares);
        emit Minted(to, shares, received);
    }

    // --- Kernmechanik: Redeem (Anteile → Korb) ---

    /// @notice Brennt Anteile und erhält den Korb anteilig zurück.
    /// @param minAmounts Slippage-Schutz je Coin.
    /// @dev try/catch pro Coin: schlägt ein Transfer fehl (eingefroren/blacklisted), wird der
    ///      Anteil als claimable[user][token] gutgeschrieben und in reserved[] geparkt, statt
    ///      das ganze Einlösen zu blockieren. Die übrigen Coins gehen normal raus.
    function redeem(uint256 shares, uint256[] calldata minAmounts, address to)
        external
        nonReentrant
        returns (uint256[] memory sent)
    {
        if (block.timestamp < redeemPausedUntil) revert Paused();
        uint256 n = tokens.length;
        if (minAmounts.length != n) revert BadArrayLength();
        if (shares == 0) revert ZeroShares();

        uint256 supply = metf.totalSupply();
        // Erst brennen (Reentrancy-sicher), dann auszahlen.
        metf.burn(msg.sender, shares);

        sent = new uint256[](n);
        for (uint256 i; i < n; ++i) {
            address t = tokens[i];
            uint256 amount = (_freeBalance(t) * shares) / supply;
            if (amount < minAmounts[i]) revert SlippageAmount();
            if (amount == 0) continue;

            // Versuch, den Coin auszuzahlen; bei Fehlschlag als Anspruch parken.
            // Low-Level-Call statt try/catch: fängt sowohl revert (eingefroren) als auch
            // Token OHNE Rückgabewert (USDT-Style) korrekt — ein try mit `returns (bool)`
            // würde bei fehlenden Rückgabedaten selbst reverten und NICHT im catch landen.
            (bool success, bytes memory ret) =
                t.call(abi.encodeWithSelector(IERC20.transfer.selector, to, amount));
            if (success && (ret.length == 0 || abi.decode(ret, (bool)))) {
                sent[i] = amount;
            } else {
                _defer(to, t, amount);
            }
        }
        emit Redeemed(msg.sender, shares, sent);
    }

    /// @notice Holt einen zuvor gutgeschriebenen (übersprungenen) Coin-Anteil ab.
    function claim(address token) external nonReentrant {
        uint256 amount = claimable[msg.sender][token];
        if (amount == 0) revert NothingToClaim();
        claimable[msg.sender][token] = 0;
        reserved[token] -= amount;
        IERC20(token).safeTransfer(msg.sender, amount);
        emit Claimed(msg.sender, token, amount);
    }

    // --- Verwaltung (Phase 0: Owner; später Governance/Timelock) ---

    /// @notice Friert Einzahlungen eines Coins ein (KEIN Verkauf). Redeem liefert ihn weiter aus.
    function setQuarantine(address token, bool status) external onlyOwner {
        require(isToken[token], "unknown token");
        quarantined[token] = status;
        emit Quarantined(token, status);
    }

    /// @notice Stoppt neue Einzahlungen (Circuit Breaker). Betrifft NIE den Ausstieg.
    function setMintPaused(bool status) external onlyOwner {
        mintPaused = status;
        emit MintPausedSet(status);
    }

    /// @notice Pausiert den Ausstieg für maximal 7 Tage (Notfall bei aktivem Exploit).
    ///         Nicht verkettbar: eine neue Pause darf erst nach dem garantierten offenen
    ///         Fenster (REDEEM_OPEN_WINDOW) gesetzt werden, und eine laufende Pause kann
    ///         nicht verlängert werden. Dadurch ist die maximale zusammenhängende Sperre
    ///         wirklich 7 Tage — der Betreiber kann Nutzer konstruktiv nie dauerhaft
    ///         aussperren. `pauseRedeem(0)` hebt sofort auf.
    function pauseRedeem(uint64 duration) external onlyOwner {
        require(duration <= MAX_REDEEM_PAUSE, "too long");
        if (duration > 0) {
            // Nicht verlängern (aktive Pause) und nicht verketten (offenes Fenster muss durch sein).
            require(block.timestamp >= redeemPausedUntil, "active");
            require(block.timestamp >= redeemPauseCooldownEnd, "cooldown");
            redeemPausedUntil = uint64(block.timestamp) + duration;
            redeemPauseCooldownEnd = redeemPausedUntil + REDEEM_OPEN_WINDOW;
        } else {
            redeemPausedUntil = uint64(block.timestamp); // sofort aufheben
        }
        emit RedeemPaused(redeemPausedUntil);
    }

    // --- Views ---

    function basket() external view returns (address[] memory) {
        return tokens;
    }

    function tokenCount() external view returns (uint256) {
        return tokens.length;
    }

    /// @notice Bestand eines Coins, der als Deckung der Halter zählt (ohne reservierte Claims).
    function _freeBalance(address token) internal view returns (uint256) {
        return IERC20(token).balanceOf(address(this)) - reserved[token];
    }

    // --- Intern ---

    /// @dev Zieht bis zu `max` ein und gibt den WIRKLICH angekommenen Betrag zurück
    ///      (balanceOf-Delta) — schützt vor Fee-on-Transfer-Verfälschung.
    function _pull(address token, address from, uint256 max) internal returns (uint256 received) {
        uint256 before = IERC20(token).balanceOf(address(this));
        IERC20(token).safeTransferFrom(from, address(this), max);
        received = IERC20(token).balanceOf(address(this)) - before;
    }

    function _defer(address user, address token, uint256 amount) internal {
        claimable[user][token] += amount;
        reserved[token] += amount;
        emit RedeemLegDeferred(user, token, amount);
    }
}
