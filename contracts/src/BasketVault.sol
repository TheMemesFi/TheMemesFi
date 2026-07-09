// SPDX-License-Identifier: MIT
pragma solidity 0.8.26;

import {IERC20} from "@openzeppelin/contracts/token/ERC20/IERC20.sol";
import {Math} from "@openzeppelin/contracts/utils/math/Math.sol";
import {ReentrancyGuard} from "@openzeppelin/contracts/utils/ReentrancyGuard.sol";
import {METF} from "./METF.sol";
import {MeasuredTransfer} from "./libraries/MeasuredTransfer.sol";

/// @title BasketVault
/// @notice Permanent five-asset, in-kind accounting for Phase-0 mETF.
/// @dev There is no owner, upgrade path, rotation, rebalancing, NAV fee or asset rescue surface.
contract BasketVault is ReentrancyGuard {
    uint256 public constant GENESIS_TOTAL_SUPPLY = 1_000_000_000e18;
    uint256 public constant LOCKED_BOOTSTRAP_SHARES = 1_000_000;
    uint256 public constant VIRTUAL_ASSET = 1;
    uint256 public constant VIRTUAL_SHARES = 1;
    uint256 public constant MIN_BOOTSTRAP_ASSET = 1e12;
    uint64 public constant MAX_REDEEM_PAUSE = 24 hours;
    uint64 public constant REDEEM_OPEN_COOLDOWN = 7 days;

    address[5] private _basket;
    mapping(address => bool) public isConstituent;

    METF public metf;
    address public genesisEscrow;
    address public liquidityLock;
    address public positionManager;
    address public liquiditySeedEscrow;
    bytes32 public metfCodehash;
    bytes32 public genesisEscrowCodehash;
    bytes32 public liquidityLockCodehash;
    bytes32 public positionManagerCodehash;
    bytes32 public liquiditySeedEscrowCodehash;
    address public setupAuthority;
    address public guardian;
    bool public configured;
    bool public bootstrapped;

    bool public manualMintPaused;
    mapping(address => bool) public quarantined;
    uint8 private _quarantinedCount;
    uint64 public redeemPausedUntil;
    uint64 public nextRedeemPauseAllowedAt;

    mapping(address user => mapping(address token => uint256 amount)) public claimable;
    mapping(address token => uint256 amount) public reserved;

    event SystemConfigured(address indexed metf, address indexed genesisEscrow, address indexed liquidityLock);
    event Bootstrapped(uint256[5] received, uint256 genesisShares, uint256 lockedShares);
    event Minted(address indexed caller, address indexed receiver, uint256 shares, uint256[5] usedAmounts);
    event Redeemed(
        address indexed caller, address indexed receiver, uint256 shares, uint256[5] paid, uint256[5] deferred
    );
    event RedeemLegDeferred(address indexed user, address indexed token, uint256 amount);
    event TransferLoss(address indexed token, address indexed receiver, uint256 debit, uint256 credit);
    event Claimed(
        address indexed user,
        address indexed receiver,
        address indexed token,
        uint256 debit,
        uint256 credit,
        uint256 remaining
    );
    event MintPauseSet(bool status);
    event QuarantineSet(address indexed token, bool status);
    event RedeemPauseSet(uint64 pausedUntil, uint64 nextPauseAllowedAt);
    event GuardianRenounced(address indexed formerGuardian);

    error ZeroAddress();
    error InvalidConstituent();
    error DuplicateConstituent();
    error OnlySetupAuthority();
    error InvalidSystemContract();
    error InvalidSystemGraph();
    error InvalidMetfVault();
    error NotConfigured();
    error OnlyGenesis();
    error AlreadyBootstrapped();
    error UnexpectedSupply();
    error BootstrapAssetTooSmall();
    error NotBootstrapped();
    error ZeroAmount();
    error ZeroShares();
    error SlippageShares();
    error SlippageAmount();
    error InvalidRefund();
    error ActiveClaimDeficit();
    error InvalidReceiver();
    error NothingToClaim();
    error NoClaimProgress();
    error OnlyGuardian();
    error UnknownConstituent();
    error MintPaused();
    error RedeemPaused();
    error InvalidPauseDuration();
    error RedeemPauseCooldown();

    modifier onlyGuardian() {
        if (msg.sender != guardian || guardian == address(0)) revert OnlyGuardian();
        _;
    }

    constructor(address[5] memory basket_, address guardian_, address setupAuthority_) {
        if (guardian_ == address(0) || setupAuthority_ == address(0)) revert ZeroAddress();

        for (uint256 i; i < 5; ++i) {
            address token = basket_[i];
            if (token == address(0) || token.code.length == 0) revert InvalidConstituent();
            for (uint256 j; j < i; ++j) {
                if (basket_[j] == token) revert DuplicateConstituent();
            }
            _basket[i] = token;
            isConstituent[token] = true;
        }

        guardian = guardian_;
        setupAuthority = setupAuthority_;
    }

    /// @notice Closes the only deployment-time address cycle and erases setup authority atomically.
    function configureSystem(address metf_, address genesisEscrow_, address liquidityLock_) external {
        if (msg.sender != setupAuthority || setupAuthority == address(0)) revert OnlySetupAuthority();
        if (metf_.code.length == 0 || genesisEscrow_.code.length == 0 || liquidityLock_.code.length == 0) {
            revert InvalidSystemContract();
        }

        (bool ok, bytes memory data) = metf_.staticcall(abi.encodeWithSignature("vault()"));
        if (!ok || data.length != 32 || abi.decode(data, (address)) != address(this)) revert InvalidMetfVault();

        if (_readAddress(genesisEscrow_, "vault()") != address(this) || _readAddress(genesisEscrow_, "metf()") != metf_)
        {
            revert InvalidSystemGraph();
        }

        address positionManager_ = _readAddress(liquidityLock_, "positionManager()");
        address liquiditySeedEscrow_ = _readAddress(liquidityLock_, "seedEscrow()");
        if (positionManager_.code.length == 0 || liquiditySeedEscrow_.code.length == 0) {
            revert InvalidSystemGraph();
        }
        if (
            _readAddress(liquiditySeedEscrow_, "vault()") != address(this)
                || _readAddress(liquiditySeedEscrow_, "genesisEscrow()") != genesisEscrow_
                || _readAddress(liquiditySeedEscrow_, "lock()") != liquidityLock_
        ) revert InvalidSystemGraph();

        metf = METF(metf_);
        genesisEscrow = genesisEscrow_;
        liquidityLock = liquidityLock_;
        positionManager = positionManager_;
        liquiditySeedEscrow = liquiditySeedEscrow_;
        metfCodehash = metf_.codehash;
        genesisEscrowCodehash = genesisEscrow_.codehash;
        liquidityLockCodehash = liquidityLock_.codehash;
        positionManagerCodehash = positionManager_.codehash;
        liquiditySeedEscrowCodehash = liquiditySeedEscrow_.codehash;
        configured = true;
        setupAuthority = address(0);

        emit SystemConfigured(metf_, genesisEscrow_, liquidityLock_);
    }

    /// @notice Pulls the finalized Genesis basket once and mints exactly one billion mETF.
    function bootstrap(uint256[5] calldata maxAmounts) external nonReentrant returns (uint256[5] memory received) {
        if (!configured) revert NotConfigured();
        if (msg.sender != genesisEscrow) revert OnlyGenesis();
        if (bootstrapped) revert AlreadyBootstrapped();
        if (metf.totalSupply() != 0) revert UnexpectedSupply();

        for (uint256 i; i < 5; ++i) {
            if (maxAmounts[i] == 0) revert ZeroAmount();
            MeasuredTransfer.PullResult memory result = MeasuredTransfer.pull(_basket[i], msg.sender, maxAmounts[i]);
            received[i] = result.received;
            if (received[i] == 0) revert ZeroAmount();
            if (IERC20(_basket[i]).balanceOf(address(this)) < MIN_BOOTSTRAP_ASSET) {
                revert BootstrapAssetTooSmall();
            }
        }

        bootstrapped = true;
        metf.mint(liquidityLock, LOCKED_BOOTSTRAP_SHARES);
        metf.mint(genesisEscrow, GENESIS_TOTAL_SUPPLY - LOCKED_BOOTSTRAP_SHARES);

        emit Bootstrapped(received, GENESIS_TOTAL_SUPPLY - LOCKED_BOOTSTRAP_SHARES, LOCKED_BOOTSTRAP_SHARES);
    }

    /// @notice Pulls all five legs, refunds every non-binding excess, then mints proportional shares.
    function mint(uint256[5] calldata maxAmounts, uint256 minShares, address receiver)
        external
        nonReentrant
        returns (uint256 shares, uint256[5] memory usedAmounts)
    {
        _requireBootstrapped();
        _requireReceiver(receiver);
        if (mintPaused()) revert MintPaused();

        uint256 supply = metf.totalSupply();
        uint256[5] memory freeBefore;
        uint256[5] memory received;

        for (uint256 i; i < 5; ++i) {
            freeBefore[i] = _solventFreeBalance(_basket[i]);
        }
        for (uint256 i; i < 5; ++i) {
            if (maxAmounts[i] == 0) revert ZeroAmount();
            received[i] = MeasuredTransfer.pull(_basket[i], msg.sender, maxAmounts[i]).received;
            if (received[i] == 0) revert ZeroAmount();
        }

        (shares, usedAmounts) = _quoteMint(received, freeBefore, supply);
        if (shares < minShares) revert SlippageShares();

        for (uint256 i; i < 5; ++i) {
            uint256 refund = received[i] - usedAmounts[i];
            if (refund == 0) continue;
            MeasuredTransfer.PushResult memory result = MeasuredTransfer.push(_basket[i], msg.sender, refund);
            if (result.debit != refund || result.credit < result.debit) revert InvalidRefund();
        }

        metf.mint(receiver, shares);
        emit Minted(msg.sender, receiver, shares, usedAmounts);
    }

    /// @notice Quotes a mint from already-measured Vault receipts at current free balances.
    function previewMint(uint256[5] calldata received)
        external
        view
        returns (uint256 shares, uint256[5] memory usedAmounts)
    {
        _requireBootstrapped();
        uint256[5] memory freeBefore;
        for (uint256 i; i < 5; ++i) {
            freeBefore[i] = _solventFreeBalance(_basket[i]);
        }
        return _quoteMint(received, freeBefore, metf.totalSupply());
    }

    /// @notice Burns shares and pays each snapshotted entitlement or reserves its unpaid debit.
    function redeem(uint256 shares, uint256[5] calldata minAmounts, address assetReceiver, address claimOwner)
        external
        nonReentrant
        returns (uint256[5] memory paid, uint256[5] memory deferred)
    {
        _requireBootstrapped();
        _requireReceiver(assetReceiver);
        _requireReceiver(claimOwner);
        if (block.timestamp < redeemPausedUntil) revert RedeemPaused();
        if (shares == 0) revert ZeroShares();

        uint256 supplyBeforeBurn = metf.totalSupply();
        uint256[5] memory entitlement;
        for (uint256 i; i < 5; ++i) {
            entitlement[i] = Math.mulDiv(freeBalance(_basket[i]), shares, supplyBeforeBurn);
        }

        metf.burn(msg.sender, shares);

        for (uint256 i; i < 5; ++i) {
            uint256 debit;
            uint256 credit;
            if (entitlement[i] != 0) {
                MeasuredTransfer.PushResult memory result =
                    MeasuredTransfer.push(_basket[i], assetReceiver, entitlement[i]);
                debit = result.debit;
                credit = result.credit;
            }
            if (credit < minAmounts[i]) revert SlippageAmount();
            if (credit < debit) emit TransferLoss(_basket[i], assetReceiver, debit, credit);

            paid[i] = credit;
            deferred[i] = entitlement[i] - debit;
            if (deferred[i] != 0) _defer(claimOwner, _basket[i], deferred[i]);
        }

        emit Redeemed(msg.sender, assetReceiver, shares, paid, deferred);
    }

    /// @notice Quotes a redeem from the same pre-burn free-balance formula used by redeem().
    function previewRedeem(uint256 shares) external view returns (uint256[5] memory amounts) {
        _requireBootstrapped();
        if (shares == 0) return amounts;
        uint256 supply = metf.totalSupply();
        for (uint256 i; i < 5; ++i) {
            amounts[i] = Math.mulDiv(freeBalance(_basket[i]), shares, supply);
        }
    }

    /// @notice Pays as much of the caller's reserved leg as measurably leaves the Vault.
    function claim(address token, address receiver, uint256 minNetAmount)
        external
        nonReentrant
        returns (uint256 debit, uint256 credit)
    {
        _requireReceiver(receiver);
        uint256 owed = claimable[msg.sender][token];
        if (owed == 0) revert NothingToClaim();

        // Checks-effects-interactions. Any later revert restores the original claim atomically.
        claimable[msg.sender][token] = 0;
        MeasuredTransfer.PushResult memory result = MeasuredTransfer.push(token, receiver, owed);
        debit = result.debit;
        credit = result.credit;
        if (debit == 0) revert NoClaimProgress();
        if (credit < minNetAmount) revert SlippageAmount();
        if (credit < debit) emit TransferLoss(token, receiver, debit, credit);

        uint256 remaining = owed - debit;
        claimable[msg.sender][token] = remaining;
        reserved[token] -= debit;

        emit Claimed(msg.sender, receiver, token, debit, credit, remaining);
    }

    function setMintPaused(bool status) external onlyGuardian {
        manualMintPaused = status;
        emit MintPauseSet(status);
    }

    function setQuarantine(address token, bool status) external onlyGuardian {
        if (!isConstituent[token]) revert UnknownConstituent();
        if (quarantined[token] == status) return;

        quarantined[token] = status;
        if (status) ++_quarantinedCount;
        else --_quarantinedCount;
        emit QuarantineSet(token, status);
    }

    function pauseRedeem(uint64 duration) external onlyGuardian {
        if (duration == 0 || duration > MAX_REDEEM_PAUSE) revert InvalidPauseDuration();
        if (block.timestamp < nextRedeemPauseAllowedAt) revert RedeemPauseCooldown();

        uint256 pausedUntilValue = block.timestamp + duration;
        if (pausedUntilValue > uint256(type(uint64).max) - REDEEM_OPEN_COOLDOWN) {
            revert InvalidPauseDuration();
        }
        uint64 pausedUntil = uint64(pausedUntilValue);
        redeemPausedUntil = pausedUntil;
        nextRedeemPauseAllowedAt = pausedUntil + REDEEM_OPEN_COOLDOWN;
        emit RedeemPauseSet(pausedUntil, nextRedeemPauseAllowedAt);
    }

    function unpauseRedeem() external onlyGuardian {
        redeemPausedUntil = 0;
        emit RedeemPauseSet(0, nextRedeemPauseAllowedAt);
    }

    /// @notice Clears every restriction before permanently deleting Guardian authority.
    function renounceGuardian() external onlyGuardian {
        address formerGuardian = guardian;
        manualMintPaused = false;
        for (uint256 i; i < 5; ++i) {
            if (quarantined[_basket[i]]) {
                quarantined[_basket[i]] = false;
                emit QuarantineSet(_basket[i], false);
            }
        }
        _quarantinedCount = 0;
        redeemPausedUntil = 0;
        nextRedeemPauseAllowedAt = 0;
        guardian = address(0);

        emit MintPauseSet(false);
        emit RedeemPauseSet(0, 0);
        emit GuardianRenounced(formerGuardian);
    }

    function basket() external view returns (address[5] memory) {
        return _basket;
    }

    function mintPaused() public view returns (bool) {
        return manualMintPaused || _quarantinedCount != 0;
    }

    function freeBalance(address token) public view returns (uint256) {
        uint256 balance = IERC20(token).balanceOf(address(this));
        uint256 reservedAmount = reserved[token];
        return balance > reservedAmount ? balance - reservedAmount : 0;
    }

    function claimDeficit(address token) external view returns (uint256) {
        uint256 balance = IERC20(token).balanceOf(address(this));
        uint256 reservedAmount = reserved[token];
        return reservedAmount > balance ? reservedAmount - balance : 0;
    }

    function _solventFreeBalance(address token) internal view returns (uint256) {
        uint256 balance = IERC20(token).balanceOf(address(this));
        uint256 reservedAmount = reserved[token];
        if (balance < reservedAmount) revert ActiveClaimDeficit();
        return balance - reservedAmount;
    }

    function _quoteMint(uint256[5] memory received, uint256[5] memory freeBefore, uint256 supply)
        internal
        pure
        returns (uint256 shares, uint256[5] memory usedAmounts)
    {
        uint256 supplyWithVirtual = supply + VIRTUAL_SHARES;
        shares = type(uint256).max;

        for (uint256 i; i < 5; ++i) {
            if (received[i] == 0) revert ZeroAmount();
            uint256 candidate = Math.mulDiv(received[i], supplyWithVirtual, freeBefore[i] + VIRTUAL_ASSET);
            shares = Math.min(shares, candidate);
        }
        if (shares == 0) revert ZeroShares();

        for (uint256 i; i < 5; ++i) {
            usedAmounts[i] = Math.mulDiv(shares, freeBefore[i] + VIRTUAL_ASSET, supplyWithVirtual, Math.Rounding.Ceil);
            if (usedAmounts[i] == 0) revert ZeroAmount();
        }
    }

    function _defer(address user, address token, uint256 amount) internal {
        claimable[user][token] += amount;
        reserved[token] += amount;
        emit RedeemLegDeferred(user, token, amount);
    }

    function _requireBootstrapped() internal view {
        if (!bootstrapped) revert NotBootstrapped();
    }

    function _requireReceiver(address receiver) internal view {
        if (receiver == address(0) || receiver == address(this)) revert InvalidReceiver();
    }

    function _readAddress(address target, string memory signature) internal view returns (address value) {
        (bool ok, bytes memory data) = target.staticcall(abi.encodeWithSignature(signature));
        if (!ok || data.length != 32) revert InvalidSystemGraph();
        value = abi.decode(data, (address));
        if (value == address(0)) revert InvalidSystemGraph();
    }
}
