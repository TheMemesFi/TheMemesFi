// SPDX-License-Identifier: MIT
pragma solidity 0.8.26;

import {Math} from "@openzeppelin/contracts/utils/math/Math.sol";
import {ReentrancyGuard} from "@openzeppelin/contracts/utils/ReentrancyGuard.sol";
import {METF} from "./METF.sol";
import {MeasuredTransfer} from "./libraries/MeasuredTransfer.sol";

interface IBasketVaultGenesisState {
    function state() external view returns (uint8);
}

/// @title BasketVault
/// @notice Permanent five-asset, in-kind accounting for Phase-0 mETF.
/// @dev There is no owner, upgrade path, rotation, rebalancing, NAV fee or asset rescue surface.
contract BasketVault is ReentrancyGuard {
    struct RedeemState {
        uint8 queryableMask;
        uint256[5] balancesBefore;
        uint256[5] entitlement;
        uint256[5] measuredDebits;
    }

    uint256 public constant GENESIS_TOTAL_SUPPLY = 1_000_000_000e18;
    uint256 public constant LOCKED_BOOTSTRAP_SHARES = 1_000_000;
    uint256 public constant VIRTUAL_ASSET = 1;
    uint256 public constant VIRTUAL_SHARES = 1;
    uint256 public constant MIN_BOOTSTRAP_ASSET = 1e12;
    uint64 public constant MAX_REDEEM_PAUSE = 24 hours;
    uint64 public constant REDEEM_OPEN_COOLDOWN = 7 days;
    bytes32 public constant SYSTEM_COMMITMENT_TYPEHASH = keccak256(
        "SystemCommitment(uint256 chainId,address vault,address metf,bytes32 metfCodehash,address genesisEscrow,bytes32 genesisEscrowCodehash,address liquidityLock,bytes32 liquidityLockCodehash,address positionManager,bytes32 positionManagerCodehash,address liquiditySeedEscrow,bytes32 liquiditySeedEscrowCodehash)"
    );
    bytes32 public constant OPERATION_REDEEM = bytes32("REDEEM");
    uint256 private constant REDEEM_LEG_GAS = 500_000;
    uint256 private constant CLAIM_LEG_GAS = 1_250_000;
    uint256 private constant MIN_REDEEM_GAS = 3_500_000;

    bytes32 public immutable systemCommitment;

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

    /// @notice Burned mETF share units whose token leg could not be paid atomically.
    /// @dev Units keep participating pro rata in both positive and negative balance changes.
    mapping(address user => mapping(address token => uint256 units)) public deferredUnits;
    mapping(address token => uint256 units) public totalDeferredUnits;
    mapping(address token => uint256 amount) public accountedBalance;
    mapping(address token => uint256 amount) public bootstrapReceived;
    bool public seedMinted;

    event SystemConfigured(address indexed metf, address indexed genesisEscrow, address indexed liquidityLock);
    event Bootstrapped(uint256[5] received, uint256 genesisShares, uint256 lockedShares);
    event SeedMinted(uint256 shares, uint256[5] received, uint256[5] proportionalAmounts);
    event Minted(address indexed caller, address indexed receiver, uint256 shares, uint256[5] usedAmounts);
    event Redeemed(
        address indexed caller, address indexed receiver, uint256 shares, uint256[5] paid, uint256[5] deferredUnitsAdded
    );
    event RedeemLegDeferred(address indexed user, address indexed token, uint256 units, uint256 indicativeAmount);
    event BalanceQueryDegraded(address indexed token, bytes32 indexed operation);
    event TransferLoss(address indexed token, address indexed receiver, uint256 debit, uint256 credit);
    event DeferredUnitsClaimed(
        address indexed user,
        address indexed receiver,
        address indexed token,
        uint256 units,
        uint256 debit,
        uint256 credit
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
    error InvalidSystemCommitment();
    error SystemCodehashChanged();
    error InvalidMetfVault();
    error NotConfigured();
    error OnlyGenesis();
    error OnlyLiquiditySeedEscrow();
    error AlreadyBootstrapped();
    error SeedAlreadyMinted();
    error UnexpectedSupply();
    error BootstrapAssetTooSmall();
    error NotBootstrapped();
    error ZeroAmount();
    error ZeroShares();
    error SlippageShares();
    error SlippageAmount();
    error InvalidRefund();
    error BalanceIntegrityCheckFailed();
    error OnlySelf();
    error InsufficientRedeemGas();
    error InvalidReceiver();
    error NothingToClaim();
    error ZeroClaimUnits();
    error InsufficientClaimUnits();
    error NoClaimProgress();
    error IncompleteDebit();
    error ZeroRecipientCredit();
    error OnlyGuardian();
    error UnknownConstituent();
    error MintPaused();
    error RedeemPaused();
    error InvalidPauseDuration();
    error RedeemPauseCooldown();
    error WrongGenesisState();

    modifier onlyGuardian() {
        if (msg.sender != guardian || guardian == address(0)) revert OnlyGuardian();
        _;
    }

    constructor(address[5] memory basket_, address guardian_, address setupAuthority_, bytes32 systemCommitment_) {
        if (guardian_ == address(0) || setupAuthority_ == address(0)) revert ZeroAddress();
        if (systemCommitment_ == bytes32(0)) revert InvalidSystemCommitment();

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
        systemCommitment = systemCommitment_;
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
        _requireDistinctSystemNodes(metf_, genesisEscrow_, liquidityLock_, positionManager_, liquiditySeedEscrow_);
        if (
            _computeSystemCommitment(metf_, genesisEscrow_, liquidityLock_, positionManager_, liquiditySeedEscrow_)
                != systemCommitment
        ) revert InvalidSystemCommitment();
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
        _requireCommittedCodehashes();
        uint256[5] memory balancesBefore = _snapshotBalances();
        if (metf.totalSupply() != 0) revert UnexpectedSupply();

        for (uint256 i; i < 5; ++i) {
            if (maxAmounts[i] == 0) revert ZeroAmount();
            MeasuredTransfer.PullResult memory result = MeasuredTransfer.pull(_basket[i], msg.sender, maxAmounts[i]);
            received[i] = result.received;
            if (received[i] == 0) revert ZeroAmount();
        }

        uint256[5] memory expectedBalances;
        for (uint256 i; i < 5; ++i) {
            expectedBalances[i] = balancesBefore[i] + received[i];
        }
        _requireExactBalances(expectedBalances);
        for (uint256 i; i < 5; ++i) {
            if (expectedBalances[i] < MIN_BOOTSTRAP_ASSET) revert BootstrapAssetTooSmall();
            accountedBalance[_basket[i]] = expectedBalances[i];
            bootstrapReceived[_basket[i]] = received[i];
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
        _requireNormalMintOpen();
        _requireReceiver(receiver);
        if (mintPaused()) revert MintPaused();

        uint256[5] memory balancesBefore = _snapshotBalances();
        uint256[5] memory effectiveSupply;
        uint256[5] memory received;
        uint256 supply = metf.totalSupply();

        for (uint256 i; i < 5; ++i) {
            effectiveSupply[i] = supply + totalDeferredUnits[_basket[i]];
            accountedBalance[_basket[i]] = balancesBefore[i];
        }
        for (uint256 i; i < 5; ++i) {
            if (maxAmounts[i] == 0) revert ZeroAmount();
            received[i] = MeasuredTransfer.pull(_basket[i], msg.sender, maxAmounts[i]).received;
            if (received[i] == 0) revert ZeroAmount();
        }

        (shares, usedAmounts) = _quoteMint(received, balancesBefore, effectiveSupply);
        if (shares < minShares) revert SlippageShares();

        for (uint256 i; i < 5; ++i) {
            uint256 refund = received[i] - usedAmounts[i];
            if (refund == 0) continue;
            MeasuredTransfer.PushResult memory result = MeasuredTransfer.push(_basket[i], msg.sender, refund);
            if (result.debit != refund || result.credit < result.debit) revert InvalidRefund();
        }

        uint256[5] memory expectedBalances;
        for (uint256 i; i < 5; ++i) {
            expectedBalances[i] = balancesBefore[i] + usedAmounts[i];
        }
        _requireExactBalances(expectedBalances);
        for (uint256 i; i < 5; ++i) {
            accountedBalance[_basket[i]] = expectedBalances[i];
        }

        metf.mint(receiver, shares);
        emit Minted(msg.sender, receiver, shares, usedAmounts);
    }

    /// @notice One atomic pre-finalization proportional mint reserved for LiquiditySeedEscrow.
    /// @dev Positive donations are excluded from the pricing balances; every measured seed token remains in the Vault.
    function seedMint(uint256[5] calldata maxAmounts, address receiver)
        external
        nonReentrant
        returns (uint256 shares, uint256[5] memory received, uint256[5] memory proportionalAmounts)
    {
        _requireBootstrapped();
        _requireCommittedCodehashes();
        if (msg.sender != liquiditySeedEscrow || receiver != liquiditySeedEscrow) {
            revert OnlyLiquiditySeedEscrow();
        }
        if (IBasketVaultGenesisState(genesisEscrow).state() != 4) revert WrongGenesisState();
        if (seedMinted) revert SeedAlreadyMinted();
        if (mintPaused()) revert MintPaused();

        uint256[5] memory liveBalances = _snapshotBalances();
        uint256[5] memory pricingBalances;
        uint256[5] memory effectiveSupply;
        uint256 supply = metf.totalSupply();
        for (uint256 i; i < 5; ++i) {
            address token = _basket[i];
            pricingBalances[i] = Math.min(liveBalances[i], bootstrapReceived[token]);
            effectiveSupply[i] = supply + totalDeferredUnits[token];
            accountedBalance[token] = liveBalances[i];
        }

        seedMinted = true;
        for (uint256 i; i < 5; ++i) {
            if (maxAmounts[i] == 0) revert ZeroAmount();
            received[i] = MeasuredTransfer.pull(_basket[i], msg.sender, maxAmounts[i]).received;
            if (received[i] == 0) revert ZeroAmount();
        }
        (shares, proportionalAmounts) = _quoteMint(received, pricingBalances, effectiveSupply);

        uint256[5] memory expectedBalances;
        for (uint256 i; i < 5; ++i) {
            if (proportionalAmounts[i] > received[i]) revert BalanceIntegrityCheckFailed();
            expectedBalances[i] = liveBalances[i] + received[i];
        }
        _requireExactBalances(expectedBalances);
        for (uint256 i; i < 5; ++i) {
            accountedBalance[_basket[i]] = expectedBalances[i];
        }

        metf.mint(receiver, shares);
        emit SeedMinted(shares, received, proportionalAmounts);
    }

    /// @notice Quotes a mint from already-measured receipts and per-token effective supply.
    function previewMint(uint256[5] calldata received)
        external
        view
        returns (uint256 shares, uint256[5] memory usedAmounts)
    {
        _requireBootstrapped();
        _requireNormalMintOpen();
        uint256[5] memory balancesBefore;
        uint256[5] memory effectiveSupply;
        uint256 supply = metf.totalSupply();
        for (uint256 i; i < 5; ++i) {
            balancesBefore[i] = MeasuredTransfer.balanceOf(_basket[i], address(this));
            effectiveSupply[i] = supply + totalDeferredUnits[_basket[i]];
        }
        return _quoteMint(received, balancesBefore, effectiveSupply);
    }

    /// @notice Burns shares, paying each leg atomically or recording the same share units for that token.
    function redeem(uint256 shares, uint256[5] calldata minAmounts, address assetReceiver, address claimOwner)
        external
        nonReentrant
        returns (uint256[5] memory paid, uint256[5] memory deferredUnitsAdded)
    {
        _requireBootstrapped();
        _requireNormalRedeemOpen();
        _requireReceiver(assetReceiver);
        _requireReceiver(claimOwner);
        if (block.timestamp < redeemPausedUntil) revert RedeemPaused();
        if (shares == 0) revert ZeroShares();

        RedeemState memory state = _prepareRedeem(shares);

        if (gasleft() < MIN_REDEEM_GAS) revert InsufficientRedeemGas();
        metf.burn(msg.sender, shares);

        for (uint256 i; i < 5; ++i) {
            uint256 debit;
            uint256 credit;
            bool settled;
            if (state.entitlement[i] != 0 && _isQueryable(state.queryableMask, i)) {
                try this.executeRedeemLeg{gas: REDEEM_LEG_GAS}(
                    _basket[i], assetReceiver, state.entitlement[i]
                ) returns (
                    uint256 measuredDebit, uint256 measuredCredit
                ) {
                    debit = measuredDebit;
                    credit = measuredCredit;
                    settled = true;
                } catch {}
            }
            if (settled && credit < minAmounts[i]) revert SlippageAmount();
            if (credit < debit) emit TransferLoss(_basket[i], assetReceiver, debit, credit);

            paid[i] = credit;
            state.measuredDebits[i] = debit;
            if (!settled) {
                deferredUnitsAdded[i] = shares;
                _deferUnits(claimOwner, _basket[i], shares, state.entitlement[i]);
            }
        }

        _finalizeRedeem(state);

        emit Redeemed(msg.sender, assetReceiver, shares, paid, deferredUnitsAdded);
    }

    /// @dev Gas-bounded self-call boundary used so one hostile token cannot block the other four redeem legs.
    function executeRedeemLeg(address token, address receiver, uint256 requested)
        external
        returns (uint256 debit, uint256 credit)
    {
        if (msg.sender != address(this)) revert OnlySelf();
        MeasuredTransfer.PushResult memory result = MeasuredTransfer.push(token, receiver, requested);
        if (result.debit != requested) revert IncompleteDebit();
        if (result.credit == 0) revert ZeroRecipientCredit();
        return (result.debit, result.credit);
    }

    /// @dev Isolates a claim transfer and verifies every sibling that was queryable before the token call.
    function executeClaimLeg(address token, address receiver, uint256 requested)
        external
        returns (uint256 debit, uint256 credit)
    {
        if (msg.sender != address(this)) revert OnlySelf();

        uint256 tokenIndex = type(uint256).max;
        for (uint256 i; i < 5; ++i) {
            if (_basket[i] == token) {
                tokenIndex = i;
                break;
            }
        }
        if (tokenIndex == type(uint256).max) revert UnknownConstituent();

        (uint8 queryableMask, uint256[5] memory balancesBefore) = _trySnapshotBalances();
        if (!_isQueryable(queryableMask, tokenIndex)) revert MeasuredTransfer.BalanceQueryFailed();

        MeasuredTransfer.PushResult memory result = MeasuredTransfer.push(token, receiver, requested);
        if (result.debit != requested) revert IncompleteDebit();
        if (result.credit == 0) revert ZeroRecipientCredit();
        debit = result.debit;
        credit = result.credit;

        for (uint256 i; i < 5; ++i) {
            if (!_isQueryable(queryableMask, i)) continue;
            uint256 expectedBalance = balancesBefore[i] - (i == tokenIndex ? debit : 0);
            (bool queryable, uint256 finalBalance) = MeasuredTransfer.tryBalanceOf(_basket[i], address(this));
            if (!queryable || finalBalance != expectedBalance) revert BalanceIntegrityCheckFailed();
            accountedBalance[_basket[i]] = finalBalance;
        }
    }

    /// @notice Quotes token amounts at current live balances, or telemetry only while a leg is unqueryable.
    function previewRedeem(uint256 shares) external view returns (uint256[5] memory amounts) {
        _requireBootstrapped();
        _requireNormalRedeemOpen();
        if (shares == 0) return amounts;
        uint256 supply = metf.totalSupply();
        for (uint256 i; i < 5; ++i) {
            uint256 effectiveSupply = supply + totalDeferredUnits[_basket[i]];
            amounts[i] = Math.mulDiv(freeBalance(_basket[i]), shares, effectiveSupply);
        }
    }

    /// @notice Quotes an exact number of a user's deferred units against current live backing.
    function previewClaim(address user, address token, uint256 units)
        external
        view
        returns (bool queryable, uint256 quotedUnits, uint256 effectiveSupply, uint256 payout)
    {
        if (!isConstituent[token]) revert UnknownConstituent();
        if (units == 0) revert ZeroClaimUnits();
        uint256 availableUnits = deferredUnits[user][token];
        if (availableUnits == 0) revert NothingToClaim();
        if (units > availableUnits) revert InsufficientClaimUnits();
        quotedUnits = units;
        effectiveSupply = metf.totalSupply() + totalDeferredUnits[token];
        uint256 balance;
        (queryable, balance) = MeasuredTransfer.tryBalanceOf(token, address(this));
        if (queryable) payout = Math.mulDiv(balance, units, effectiveSupply);
    }

    /// @notice Exchanges an exact number of caller units for their current pro-rata live backing.
    /// @dev A partial Vault debit reverts inside the isolated leg and preserves every unit.
    function claim(address token, uint256 units, address receiver, uint256 minNetAmount)
        external
        nonReentrant
        returns (uint256 debit, uint256 credit)
    {
        _requireReceiver(receiver);
        if (!isConstituent[token]) revert UnknownConstituent();
        if (units == 0) revert ZeroClaimUnits();
        uint256 availableUnits = deferredUnits[msg.sender][token];
        if (availableUnits == 0) revert NothingToClaim();
        if (units > availableUnits) revert InsufficientClaimUnits();

        (bool queryable, uint256 liveBalance) = MeasuredTransfer.tryBalanceOf(token, address(this));
        if (!queryable) revert NoClaimProgress();
        uint256 payout = Math.mulDiv(liveBalance, units, metf.totalSupply() + totalDeferredUnits[token]);
        if (payout == 0) revert NoClaimProgress();

        // Checks-effects-interactions. Any later revert restores the original units atomically.
        deferredUnits[msg.sender][token] = availableUnits - units;
        totalDeferredUnits[token] -= units;
        try this.executeClaimLeg{gas: CLAIM_LEG_GAS}(token, receiver, payout) returns (
            uint256 measuredDebit, uint256 measuredCredit
        ) {
            debit = measuredDebit;
            credit = measuredCredit;
        } catch {
            revert NoClaimProgress();
        }
        if (debit == 0) revert NoClaimProgress();
        if (credit < minNetAmount) revert SlippageAmount();
        if (credit < debit) emit TransferLoss(token, receiver, debit, credit);

        emit DeferredUnitsClaimed(msg.sender, receiver, token, units, debit, credit);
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
        (bool queryable, uint256 balance) = MeasuredTransfer.tryBalanceOf(token, address(this));
        if (!queryable) balance = accountedBalance[token];
        return balance;
    }

    function balanceStatus(address token)
        external
        view
        returns (bool queryable, uint256 liveOrAccounted, uint256 accounted, uint256 deferredUnitSupply)
    {
        (queryable, liveOrAccounted) = MeasuredTransfer.tryBalanceOf(token, address(this));
        accounted = accountedBalance[token];
        deferredUnitSupply = totalDeferredUnits[token];
        if (!queryable) liveOrAccounted = accounted;
    }

    function _quoteMint(uint256[5] memory received, uint256[5] memory balancesBefore, uint256[5] memory effectiveSupply)
        internal
        pure
        returns (uint256 shares, uint256[5] memory usedAmounts)
    {
        shares = type(uint256).max;

        for (uint256 i; i < 5; ++i) {
            if (received[i] == 0) revert ZeroAmount();
            uint256 candidate =
                Math.mulDiv(received[i], effectiveSupply[i] + VIRTUAL_SHARES, balancesBefore[i] + VIRTUAL_ASSET);
            shares = Math.min(shares, candidate);
        }
        if (shares == 0) revert ZeroShares();

        for (uint256 i; i < 5; ++i) {
            usedAmounts[i] = Math.mulDiv(
                shares, balancesBefore[i] + VIRTUAL_ASSET, effectiveSupply[i] + VIRTUAL_SHARES, Math.Rounding.Ceil
            );
            if (usedAmounts[i] == 0) revert ZeroAmount();
        }
    }

    function _deferUnits(address user, address token, uint256 units, uint256 indicativeAmount) internal {
        deferredUnits[user][token] += units;
        totalDeferredUnits[token] += units;
        emit RedeemLegDeferred(user, token, units, indicativeAmount);
    }

    function _requireBootstrapped() internal view {
        if (!bootstrapped) revert NotBootstrapped();
    }

    function _requireNormalMintOpen() internal view {
        _requireCommittedCodehashes();
        if (IBasketVaultGenesisState(genesisEscrow).state() != 5) revert WrongGenesisState();
    }

    function _requireNormalRedeemOpen() internal view {
        _requireCommittedCodehashes();
        uint8 genesisState = IBasketVaultGenesisState(genesisEscrow).state();
        if (genesisState != 5 && genesisState != 7) revert WrongGenesisState();
    }

    function _requireReceiver(address receiver) internal view {
        if (receiver == address(0) || receiver == address(this)) revert InvalidReceiver();
    }

    function _snapshotBalances() internal view returns (uint256[5] memory balances) {
        for (uint256 i; i < 5; ++i) {
            balances[i] = MeasuredTransfer.balanceOf(_basket[i], address(this));
        }
    }

    function _prepareRedeem(uint256 shares) internal returns (RedeemState memory state) {
        (state.queryableMask, state.balancesBefore) = _trySnapshotBalances();
        for (uint256 i; i < 5; ++i) {
            address token = _basket[i];
            if (_isQueryable(state.queryableMask, i)) {
                accountedBalance[token] = state.balancesBefore[i];
            } else {
                state.balancesBefore[i] = accountedBalance[token];
                emit BalanceQueryDegraded(token, OPERATION_REDEEM);
            }
        }

        uint256 supplyBeforeBurn = metf.totalSupply();
        for (uint256 i; i < 5; ++i) {
            uint256 effectiveSupply = supplyBeforeBurn + totalDeferredUnits[_basket[i]];
            state.entitlement[i] = Math.mulDiv(state.balancesBefore[i], shares, effectiveSupply);
        }
    }

    function _finalizeRedeem(RedeemState memory state) internal {
        for (uint256 i; i < 5; ++i) {
            if (!_isQueryable(state.queryableMask, i)) continue;
            (bool queryable, uint256 finalBalance) = MeasuredTransfer.tryBalanceOf(_basket[i], address(this));
            if (!queryable || finalBalance != state.balancesBefore[i] - state.measuredDebits[i]) {
                revert BalanceIntegrityCheckFailed();
            }
            accountedBalance[_basket[i]] = finalBalance;
        }
    }

    function _trySnapshotBalances() internal view returns (uint8 queryableMask, uint256[5] memory balances) {
        for (uint256 i; i < 5; ++i) {
            (bool queryable, uint256 balance) = MeasuredTransfer.tryBalanceOf(_basket[i], address(this));
            if (queryable) {
                // Bit `i` is intentionally selected from the one-bit mask.
                // forge-lint: disable-next-line(incorrect-shift)
                queryableMask |= uint8(1 << i);
                balances[i] = balance;
            }
        }
    }

    function _isQueryable(uint8 queryableMask, uint256 index) internal pure returns (bool) {
        // Bit `index` is intentionally selected from the one-bit mask.
        // forge-lint: disable-next-line(incorrect-shift)
        return queryableMask & uint8(1 << index) != 0;
    }

    function _requireExactBalances(uint256[5] memory expectedBalances) internal view {
        for (uint256 i; i < 5; ++i) {
            if (MeasuredTransfer.balanceOf(_basket[i], address(this)) != expectedBalances[i]) {
                revert BalanceIntegrityCheckFailed();
            }
        }
    }

    function _readAddress(address target, string memory signature) internal view returns (address value) {
        (bool ok, bytes memory data) = target.staticcall(abi.encodeWithSignature(signature));
        if (!ok || data.length != 32) revert InvalidSystemGraph();
        value = abi.decode(data, (address));
        if (value == address(0)) revert InvalidSystemGraph();
    }

    function _requireDistinctSystemNodes(
        address metf_,
        address genesisEscrow_,
        address liquidityLock_,
        address positionManager_,
        address liquiditySeedEscrow_
    ) internal view {
        address[6] memory nodes = [
            address(this), metf_, genesisEscrow_, liquidityLock_, positionManager_, liquiditySeedEscrow_
        ];
        for (uint256 i; i < nodes.length; ++i) {
            if (nodes[i] == address(0)) revert InvalidSystemGraph();
            for (uint256 j; j < i; ++j) {
                if (nodes[i] == nodes[j]) revert InvalidSystemGraph();
            }
        }
    }

    function _computeSystemCommitment(
        address metf_,
        address genesisEscrow_,
        address liquidityLock_,
        address positionManager_,
        address liquiditySeedEscrow_
    ) internal view returns (bytes32) {
        return computeSystemCommitment(
            block.chainid,
            address(this),
            metf_,
            metf_.codehash,
            genesisEscrow_,
            genesisEscrow_.codehash,
            liquidityLock_,
            liquidityLock_.codehash,
            positionManager_,
            positionManager_.codehash,
            liquiditySeedEscrow_,
            liquiditySeedEscrow_.codehash
        );
    }

    function _requireCommittedCodehashes() internal view {
        if (
            _computeSystemCommitment(address(metf), genesisEscrow, liquidityLock, positionManager, liquiditySeedEscrow)
                != systemCommitment
        ) revert SystemCodehashChanged();
    }

    function computeSystemCommitment(
        uint256 chainId_,
        address vault_,
        address metf_,
        bytes32 metfCodehash_,
        address genesisEscrow_,
        bytes32 genesisEscrowCodehash_,
        address liquidityLock_,
        bytes32 liquidityLockCodehash_,
        address positionManager_,
        bytes32 positionManagerCodehash_,
        address liquiditySeedEscrow_,
        bytes32 liquiditySeedEscrowCodehash_
    ) public pure returns (bytes32) {
        return keccak256(
            abi.encode(
                SYSTEM_COMMITMENT_TYPEHASH,
                chainId_,
                vault_,
                metf_,
                metfCodehash_,
                genesisEscrow_,
                genesisEscrowCodehash_,
                liquidityLock_,
                liquidityLockCodehash_,
                positionManager_,
                positionManagerCodehash_,
                liquiditySeedEscrow_,
                liquiditySeedEscrowCodehash_
            )
        );
    }
}
